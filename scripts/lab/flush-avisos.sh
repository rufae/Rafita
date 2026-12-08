#!/usr/bin/env bash
# Automatizacion5 — Agrupador: si hay avisos en el buffer, los envia como
# UN mensaje. Corre cada10 min; de noche no hace nada (el buffer lo
# resumira el briefing de las08:00).
set -uo pipefail

LAB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$LAB/comun.sh"

MENSAJE="$(python3 "$LAB/avisos.py" flush 2>/dev/null || true)"
if [ -z "$MENSAJE" ]; then
  exit 0
fi
echo "$MENSAJE"
enviar_aviso "$MENSAJE"
