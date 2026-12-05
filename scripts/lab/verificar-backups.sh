#!/usr/bin/env bash
# Automatizacion 2 — Verificacion de backups.
# Tras el backup diario (04:00): comprueba config del Dell, BD de Rafita y
# USB. Avisa por Telegram SOLO si hay problema (sin spam diario; el resumen
# diario lo da state-of-the-lab.sh).
#
# Uso: verificar-backups.sh [--forzar-aviso]   (con --forzar-aviso avisa
#      siempre, para probar a mano).
set -uo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/comun.sh"
source "$(dirname "${BASH_SOURCE[0]}")/backups.sh"

SALIDA="$(comprobar_backups)"
# Sólo ALERTA dispara aviso: los AVISOs (p. ej. USB desconectado) los lleva
# el state-of-the-lab diario, para no spamear cada madrugada.
PROBLEMAS="$(echo "$SALIDA" | grep '^ALERTA' || true)"

echo "$SALIDA"
log_lab verificar-backups "$(echo "$SALIDA" | tr '\n' ';')"

if [ -n "$PROBLEMAS" ] || [ "${1:-}" = "--forzar-aviso" ]; then
  if enviar_aviso "⚠️ Verificación de backups — $(date '+%d-%b %H:%M')

$SALIDA"; then
    echo "Aviso enviado a Telegram"
  fi
  [ -n "$PROBLEMAS" ] && exit 1
  exit 0
fi

echo "Todo OK — sin aviso enviado:"
echo "$SALIDA"
