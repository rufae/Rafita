#!/usr/bin/env python3
"""Automatizacion 2 (nueva) — CI rojo al instante.

Cada15 min mira los ultimos Actions de los repos ACTIVOS (los que tu
tocas a diario; el resto los cubre el state of the lab) y avisa por
Telegram en cuanto un run falla — sin esperar al briefing de las08:00.

Dedup: cada SHA fallido se avisa UNA sola vez (estado en
~/lab-logs/ci-watcher-state.json).

Uso: ci-watcher.py            (cron cada15 min)
     ci-watcher.py --estado   (fuerza el resumen de estado)
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import comun  # noqa: E402

# Repos que tocas a diario. Los demas (AIO, BackAIO...) ya los vigila el
# state-of-the-lab por la manana: no spamear cada15 min con repos que
# solo rompes al tocarlos.
REPOS_ACTIVOS = ["rufae/Rafita", "rufae/CV-Web"]

ESTADO = Path.home() / "lab-logs" / "ci-watcher-state.json"


def _gh(ruta: str) -> dict | list:
    req = urllib.request.Request(
        "https://api.github.com" + ruta,
        headers={"Accept": "application/vnd.github+json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        if e.code == 403:  # rate limit: no alertar, esperar al siguiente tick
            return {"_rate_limit": True}
        return {"_error": e.code}
    except (urllib.error.URLError, TimeoutError, ValueError):
        return {"_error": "red"}


def cargar_estado() -> dict:
    if ESTADO.is_file():
        try:
            return json.loads(ESTADO.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return {"reportados": {}}


def guardar_estado(estado: dict) -> None:
    ESTADO.parent.mkdir(parents=True, exist_ok=True)
    ESTADO.write_text(json.dumps(estado, indent=1), encoding="utf-8")


def main() -> int:
    estado = cargar_estado()
    reportados: dict[str, str] = estado.setdefault("reportados", {})
    rojos: list[str] = []

    for repo in REPOS_ACTIVOS:
        datos = _gh(f"/repos/{repo}/actions/runs?per_page=5")
        if not isinstance(datos, list) and (datos.get("_error") or datos.get("_rate_limit")):
            print(f"ci-watcher: {repo} no consultado ({datos})")
            continue
        for run in datos.get("workflow_runs", []):
            sha = run.get("head_sha", "")[:12]
            conclusion = run.get("conclusion")
            if conclusion != "failure":
                continue
            clave = f"{repo}#{sha}"
            if reportados.get(clave):
                continue  # ya avise de este SHA
            reportados[clave] = run.get("head_sha", "")
            rojos.append(f"• {repo} · {run.get('name', '?')} · {sha}\n   {run.get('html_url', '')}")

    # poda: conservar solo los ultimos30 reportados
    if len(reportados) > 60:
        for clave in list(reportados)[: len(reportados) - 60]:
            reportados.pop(clave, None)
    guardar_estado(estado)

    if rojos:
        texto = (
            "🔴 CI rojo — tus repos:\n\n"
            + "\n".join(rojos)
            + "\n\n(Revisa: el state de las08:00 sólo lo confirma, esto avisa ya)."
        )
        print(texto)
        return 0 if comun.enviar_aviso(texto) else 1

    if "--estado" in sys.argv:
        print(f"✅ CI: sin fallos nuevos en {', '.join(REPOS_ACTIVOS)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
