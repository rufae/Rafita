#!/usr/bin/env bash
# Jardinero Vectorial — mantenimiento semanal de la memoria RAG.
# Domingos a las20:00, ANTES de Eval RAG (21:00): primero se ordena,
# luego se mide.
#
#   rag-gardener.sh              # ejecucion real (fusiona y archiva)
#   rag-gardener.sh --dry-run    # solo analiza, no toca nada
set -uo pipefail

LAB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$LAB/comun.sh"

MODO=""
[ "${1:-}" = "--dry-run" ] && MODO="--dry-run"

SALIDA="$(docker exec rafita-agent-core python -m src.workers.rag_gardener $MODO 2>&1)"
echo "$SALIDA"
log_lab rag-gardener "$(echo "$SALIDA" | head -1)"

# el CLI ya envia resumen en ejecucion real; en dry-run solo log
if echo "$SALIDA" | grep -q "no se pudo ejecutar"; then
  enviar_aviso "$SALIDA" || true
  exit 1
fi
