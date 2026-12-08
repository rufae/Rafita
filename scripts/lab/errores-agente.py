#!/usr/bin/env python3
"""Automatizacion 7 (nueva) — Diario de errores del agente (auto-mejora).

Cada viernes: baja los errores de los logs de Rafita de la semana,
los agrupa por tipo y los resume con IA local: que falla, cuantas
veces y que se podria arreglar. Nadie mira los logs a mano — esto
los mira por ti y propone el fix.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import comun  # noqa: E402

CONTENEDOR = "rafita-agent-core"
MAX_LINEAS = 40000


def recolectar() -> list[str]:
    out = subprocess.run(
        ["docker", "logs", "--since", "168h", CONTENEDOR],
        capture_output=True,
        text=True,
        timeout=120,
    )
    crudo = (out.stdout or "") + (out.stderr or "")
    lineas = crudo.splitlines()[-MAX_LINEAS:]
    errores = []
    for linea in lineas:
        if not re.search(r"\bERROR\b|Traceback|tool.*fail|timeout|Exception", linea, re.IGNORECASE):
            continue
        # ruido conocido e inofensivo (SSE de MCP al reiniciar)
        if "CancelledError" in linea or "standalone_sse" in linea:
            continue
        errores.append(linea)
    return errores


def agrupar(errores: list[str]) -> Counter:
    cuentas: Counter = Counter()
    for linea in errores:
        # quitar fechas/ids para agrupar por "tipo"
        clave = re.sub(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}", "", linea)
        clave = re.sub(r"0x[0-9a-f]+|\b\d{4,}\b", "N", clave)
        clave = re.sub(r"\s+", " ", clave).strip()[:110]
        cuentas[clave] += 1
    return cuentas


def resumen_ia(cuentas: Counter) -> str:
    listado = "\n".join(f"- [{n} veces] {c}" for c, n in cuentas.most_common(12))
    prompt = (
        "Eres el ingeniero de un asistente IA personal. Estos son los "
        "errores de sus logs esta semana. Redacta en espanol maximo8 "
        "lineas:1) que se repite (agrupa);2) gravedad (critico/medio/"
        "ruido);3) UNA accion concreta de arreglo por lo mas importante. "
        "Directo, sin relleno:\n\n" + listado
    )
    try:
        req = __import__("urllib.request", fromlist=["Request"]).Request(
            os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
            + "/v1/chat/completions",
            data=json.dumps(
                {
                    "model": "gemma4:12b",
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": 450,
                    "reasoning_effort": "none",
                }
            ).encode(),
            headers={"Content-Type": "application/json"},
        )
        import urllib.request

        with urllib.request.urlopen(req, timeout=300) as resp:
            datos = json.loads(resp.read())
        texto = (datos["choices"][0]["message"].get("content") or "").strip()
        if texto:
            return texto
    except Exception as e:  # noqa: BLE001
        print(f"(ia no disponible: {e})", file=sys.stderr)
    return "\n".join(f"- [{n}x] {c}" for c, n in cuentas.most_common(8))


def main() -> int:
    errores = recolectar()
    if not errores:
        print("sin errores en7 dias 🎉")
        return 0
    cuentas = agrupar(errores)
    cuerpo = resumen_ia(cuentas)
    texto = (
        "🧠 Diario de errores de Rafita — semana\n\n"
        f"({len(errores)} líneas de error agrupadas en {len(cuentas)} tipos)\n\n" + cuerpo
    )
    print(texto)
    return 0 if comun.enviar_aviso(texto) else 1


if __name__ == "__main__":
    raise SystemExit(main())
