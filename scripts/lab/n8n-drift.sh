#!/usr/bin/env bash
# Automatizacion 7 — Drift de n8n (cambios en la UI sin versionar).
# Corre de madrugada (05:30): si alguien toca un workflow desde la UI,
# se entera en Telegram por la mañana.
set -uo pipefail

LAB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$LAB/comun.sh"

log_lab n8n-drift "run"
python3 "$LAB/n8n-drift.py"
