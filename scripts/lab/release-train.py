#!/usr/bin/env python3
"""Automatizacion 6 — Release train: propuestas de release con changelog IA.

Semanal: por cada repo, si hay commits desde el ultimo tag, genera un
changelog resumido con IA local y lo propone en Telegram. Publica solo
cuando se le pide explicitamente:

  release-train.py                 # proponer (cron semanal)
  release-train.py --publicar rufae/Rafita   # crea tag + GitHub Release
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import comun  # noqa: E402

REPOS = [
    "rufae/Rafita",
    "rufae/CV-Web",
    "rufae/Servibot",
    "rufae/J.A.R.V.I.S",
    "rufae/AIO",
    "rufae/BackAIO",
    "rufae/Rag-Evals",
    "rufae/automation-kit",
    "rufae/BuenaTierra",
    "rufae/fidelity-loyalty",
]


def token_github() -> str:
    """PAT desde el credential cache de git; vacio = API anonima (lectura)."""
    try:
        out = subprocess.run(
            ["git", "credential", "fill"],
            input="protocol=https\nhost=github.com\n\n",
            capture_output=True,
            text=True,
            timeout=8,
        )
        for linea in out.stdout.splitlines():
            if linea.startswith("password="):
                return linea.split("=", 1)[1]
    except Exception:  # noqa: BLE001, S110
        pass
    return ""


def gh(metodo: str, ruta: str, cuerpo=None, token: str = "") -> dict:
    cabeceras = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        # sin token NO se envia el header: un Bearer vacio da401
        cabeceras["Authorization"] = "Bearer " + token
    req = urllib.request.Request(
        "https://api.github.com" + ruta,
        data=json.dumps(cuerpo).encode() if cuerpo is not None else None,
        method=metodo,
        headers=cabeceras,
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return {"_error": f"HTTP {e.code}", **json.loads(e.read() or b"{}")}


def commits_desde_ultimo_tag(repo: str, token: str) -> tuple[str | None, list[dict]]:
    tags = gh("GET", f"/repos/{repo}/tags?per_page=5", token=token)
    if isinstance(tags, dict) and tags.get("_error"):
        return None, []
    ultimo_tag = tags[0]["name"] if tags else None
    if ultimo_tag:
        commits = gh(
            "GET",
            f"/repos/{repo}/compare/{ultimo_tag}...HEAD",
            token=token,
        )
        lista = commits.get("commits", [])
    else:
        commits = gh("GET", f"/repos/{repo}/commits?per_page=30", token=token)
        lista = commits if isinstance(commits, list) else []
    return ultimo_tag, lista


def resumen_ia(repo: str, commits: list[dict]) -> str:
    lineas = "- " + "\n- ".join(
        str(c.get("commit", {}).get("message", "")).splitlines()[0][:100] for c in commits[:25]
    )
    prompt = (
        f"Eres release manager. Redacta un changelog en espanol para {repo} "
        "a partir de estos commits (agrupa por area: features, fixes, ci, "
        "docs; maximo8 lineas, tono directo). Sin preambulo:\n\n" + lineas
    )
    try:
        req = urllib.request.Request(
            os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
            + "/v1/chat/completions",
            data=json.dumps(
                {
                    "model": "gemma4:12b",
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": 400,
                    "reasoning_effort": "none",
                }
            ).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=300) as resp:
            datos = json.loads(resp.read())
        texto = (datos["choices"][0]["message"].get("content") or "").strip()
        if texto:
            return texto
    except Exception:  # noqa: BLE001, S110
        pass
    return "\n".join(
        "- " + str(c.get("commit", {}).get("message", "")).splitlines()[0] for c in commits[:15]
    )


def siguiente_tag(ultimo: str | None) -> str:
    if not ultimo:
        return "v1.0.0"
    base = ultimo.lstrip("v")
    partes = base.split(".")
    try:
        partes = [int(p) for p in partes[:3]]
    except ValueError:
        return "v1.0.0"
    while len(partes) < 3:
        partes.append(0)
    partes[-1] += 1
    return "v%d.%d.%d" % (partes[0], partes[1], partes[2])


def proponer() -> int:
    # lectura con API anonima (60 req/h; ~20 para los10 repos) — si hay
    # credencial cacheada mejor, pero no es obligatoria.
    token = token_github()
    propuestas = []
    for repo in REPOS:
        ultimo_tag, commits = commits_desde_ultimo_tag(repo, token)
        if not commits:
            continue
        propuestas.append((repo, ultimo_tag, siguiente_tag(ultimo_tag), len(commits)))

    if not propuestas:
        print("sin cambios desde el ultimo tag en ningun repo ✓")
        return 0

    texto = "🚂 Release train — propuestas pendientes:\n"
    for repo, ultimo, nuevo, n in propuestas:
        texto += f"\n• {repo}: {n} commits desde {ultimo or '(sin tags)'} → {nuevo}"
    texto += "\n\nPide 'publica <repo>' y lo publico con changelog."
    print(texto)
    return 0 if comun.enviar_aviso(texto) else 1


def publicar(repo: str) -> int:
    """Tag anotado con changelog IA + push por SSH (sin API key).

    La autenticacion de escritura va por SSH (el remoto del usuario ya es
    git@github.com), asi que no depende del credential cache de HTTPS.
    """
    token = token_github()  # para lectura (anonima si no hay)
    ultimo_tag, commits = commits_desde_ultimo_tag(repo, token)
    if not commits:
        print(f"{repo}: sin commits desde {ultimo_tag} — nada que publicar")
        return 0
    nuevo = siguiente_tag(ultimo_tag)
    notas = resumen_ia(repo, commits)

    import shutil
    import tempfile

    tmp = Path(tempfile.mkdtemp(prefix="release-"))
    try:
        clone = subprocess.run(
            ["git", "clone", "--depth", "50", f"git@github.com:{repo}.git", str(tmp / "r")],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if clone.returncode != 0:
            print(f"clone fallo: {clone.stderr[-300:]}")
            return 1
        cwd = tmp / "r"
        subprocess.run(
            ["git", "tag", "-a", nuevo, "-m", notas], cwd=cwd, check=True, capture_output=True
        )
        push = subprocess.run(
            ["git", "push", "origin", nuevo], cwd=cwd, capture_output=True, text=True, timeout=120
        )
        if push.returncode != 0:
            print(f"push fallo: {push.stderr[-300:]}")
            return 1
        print(f"✓ {repo} {nuevo} publicado (tag anotado con changelog)")
        comun.enviar_aviso(f"🚂 {repo} publicado: {nuevo}\n\n{notas[:700]}")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--publicar":
        raise SystemExit(publicar(sys.argv[2]))
    raise SystemExit(proponer())
