#!/usr/bin/env bash
# Automatizacion 4 (nueva) — Espejo de tus repos en el disco local.
#
# clones bare (mirror) de todos tus repos en /home/server/backups/git-mirror
# y fetch diario: si pierdes la cuenta, GitHub cae o alguien borra un repo,
# tu codigo sigue estando en el Dell (y viaja con el backup de config).
#
# Solo AVISA si algo falla (repo inaccesible, disco lleno...).
set -uo pipefail

LAB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$LAB/comun.sh"

# /home/server/backups es de root (sin sudo): el espejo vive en el home
# del usuario y viaja con cualquier backup que hagas de /home/server.
MIRROR_DIR="${MIRROR_DIR:-/home/server/git-mirror}"
REPOS="
rufae/Rafita
rufae/CV-Web
rufae/Servibot
rufae/J.A.R.V.I.S
rufae/AIO
rufae/BackAIO
rufae/Rag-Evals
rufae/automation-kit
rufae/BuenaTierra
rufae/fidelity-loyalty
mutonby/openshorts
"

mkdir -p "$MIRROR_DIR"
FALLOS=""

for repo in $REPOS; do
  destino="$MIRROR_DIR/$(echo "$repo" | tr '/' '_').git"
  if [ -d "$destino" ]; then
    if ! git -C "$destino" fetch --prune --quiet origin 2>/dev/null; then
      FALLOS="$FALLOS\n  ✗ $repo (fetch fallo)"
    fi
  else
    if ! git clone --mirror --quiet "git@github.com:${repo}.git" "$destino" 2>/dev/null; then
      FALLOS="$FALLOS\n  ✗ $repo (clone fallo)"
    else
      echo "  ✓ $repo espejado"
    fi
  fi
done

TOTAL=$(find "$MIRROR_DIR" -maxdepth 1 -name "*.git" | wc -l)
echo "espejo: $TOTAL repos en $MIRROR_DIR"
log_lab git-mirror "repos=$TOTAL fallos=$(echo -e "$FALLOS" | grep -c '✗' || true)"

if [ -n "$FALLOS" ]; then
  echo -e "🪞 Espejo de repos — fallos:$FALLOS"
  enviar_aviso "🪞 Espejo de repos — fallos:$(echo -e "$FALLOS")"
  exit 1
fi
