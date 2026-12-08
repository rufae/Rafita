#!/usr/bin/env python3
"""Automatizacion 6 (nueva) — Meta-auditoria de tus automatizaciones.

Dia1 de cada mes: revisa los logs de TODO el lab y responde a la
pregunta que importa — "¿cuáles de estas automatizaciones me sirven?".

Por cada log: ejecuciones del mes y cuantas terminaron en alerta.
Las que NUNCA han alertado en30 dias son candidatas a apagar (ruido
que cuesta mantener). Telegram con la tabla y las propuestas.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import comun  # noqa: E402

LOGS = Path.home() / "lab-logs"
PATRON_ALERTA = re.compile(
    r"fallos=1|Traceback|FALLA|ALERTA|ROJOS|regresión|FALLÓ|error al auditar|✗|🆕|nuevo",
    re.IGNORECASE,
)
PATRON_EJECUCION = re.compile(r"^\[?\d{4}-\d{2}-\d{2}|^\[?\d{2}:\d{2}:\d{2}|run ok|repos=")


def analizar() -> list[dict]:
    filas: list[dict] = []
    for log in sorted(LOGS.glob("*.log")):
        try:
            contenido = log.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        lineas = [ln for ln in contenido.splitlines() if ln.strip()]
        if not lineas:
            continue
        # lineas "de ejecucion" (con fecha) vs contenido
        ejecuciones = sum(1 for linea in lineas if PATRON_EJECUCION.search(linea))
        alertas = sum(1 for linea in lineas if PATRON_ALERTA.search(linea))
        filas.append(
            {
                "nombre": log.stem,
                "ejecuciones": max(ejecuciones, 1),
                "alertas": alertas,
            }
        )
    return filas


def main() -> int:
    filas = analizar()
    if not filas:
        print("sin logs para auditar")
        return 0

    filas.sort(key=lambda f: f["alertas"], reverse=True)
    lineas = ["📊 Meta-auditoría del lab (30 días)", ""]
    silenciosos = []
    for f in filas:
        marca = "🟢" if f["alertas"] else "⚪"
        lineas.append(
            f"{marca} {f['nombre']}: {f['ejecuciones']} ejecuciones, {f['alertas']} alertas"
        )
        if f["alertas"] == 0 and f["nombre"] not in ("state-of-the-lab", "watchdog", "smoke"):
            silenciosos.append(f["nombre"])

    lineas.append("")
    if silenciosos:
        lineas.append(
            "💡 Nunca han alertado en30 días (¿se usan o sobran?): " + ", ".join(silenciosos)
        )
    lineas.append("Apagar una: quita su cron con `crontab -e` (y su línea del README).")

    texto = "\n".join(lineas)
    print(texto)
    return 0 if comun.enviar_aviso(texto) else 1


if __name__ == "__main__":
    raise SystemExit(main())
