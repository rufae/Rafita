#!/usr/bin/env python3
"""Automatizacion 5 — Dependabot: resumen inteligente de los PRs pendientes.

Dependabot abre los PRs; este script los resume con IA local (que cambia,
cual es el riesgo, si hay que tener cuidado) y manda a Telegram un unico
mensaje para decidir sin abrir diez pestanas.
"""

from __future__ import annotations

import json
import os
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


def gh(ruta: str) -> list | dict:
    req = urllib.request.Request(
        "https://api.github.com" + ruta,
        headers={"Accept": "application/vnd.github+json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read() or b"[]")
    except (urllib.error.URLError, TimeoutError) as e:
        print(f"  (api {ruta.split('/')[2]}: {e})", file=sys.stderr)
        return []


def resumen_ia(prs: list[dict]) -> str:
    listado = "\n".join(f"- {p['repo']} #{p['num']} {p['titulo']}" for p in prs)
    prompt = (
        "Eres el asistente de un arquitecto de IA. Dependabot ha abierto "
        "estos PRs de dependencias. Resume en maximo6 lineas: agrupa por "
        "riesgo (bajo/medio/alto), senala si alguno puede romper algo "
        "(breaking changes, CI) y sugiere orden de merge. Directo, sin relleno:\n\n" + listado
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
    except Exception as e:  # noqa: BLE001
        print(f"  (ia no disponible: {e})", file=sys.stderr)
    return "\n".join(f"• {p['repo']} #{p['num']} {p['titulo']}" for p in prs)


def main() -> int:
    prs: list[dict] = []
    for repo in REPOS:
        abiertos = gh(f"/repos/{repo}/pulls?state=open&per_page=20")
        if not isinstance(abiertos, list):
            continue
        for p in abiertos:
            autor = (p.get("user") or {}).get("login", "")
            if "dependabot" not in autor:
                continue
            prs.append(
                {
                    "repo": repo,
                    "num": p.get("number"),
                    "titulo": (p.get("title") or "")[:110],
                    "url": p.get("html_url", ""),
                    "creado": (p.get("created_at") or "")[:10],
                }
            )

    if not prs:
        print("dependabot: sin PRs pendientes ✓")
        return 0

    texto_ia = resumen_ia(prs)
    mensaje = f"🤖 Dependabot — {len(prs)} PRs pendientes\n\n{texto_ia}\n"
    for p in prs[:10]:
        mensaje += f"\n• {p['repo'].split('/')[1]} #{p['num']}: {p['titulo'][:80]}"
    print(mensaje)
    return 0 if comun.enviar_aviso(mensaje) else 1


if __name__ == "__main__":
    raise SystemExit(main())
