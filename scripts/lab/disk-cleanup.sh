#!/usr/bin/env bash
# Automatizacion 4 (nueva) — Limpieza de disco (semanal, domingo 03:30).
#
# Solo basura SEGURO: imagenes colgadas, contenedores parados, caches de
# build de Docker, cache de pip, outputs de OpenShorts antiguos y logs
# podados. NUNCA toca backups, la BD ni el vault. Informa lo recuperado.
set -uo pipefail

LAB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$LAB/comun.sh"

OUTPUT_OPENSHORTS="/home/server/proyectos/openshorts/output"
DIAS_OUTPUT=30

libre_antes=$(df -Pk / | awk 'NR==2 {print $4}')

# ── Docker: basura segura ───────────────────────────────────────────────
if command -v docker >/dev/null 2>&1; then
  docker image prune -f >/dev/null 2>&1 || true
  docker container prune -f >/dev/null 2>&1 || true
  docker builder prune -f --keep-storage 2GB >/dev/null 2>&1 || true
  docker network prune -f >/dev/null 2>&1 || true
fi

# ── Caches de usuario ───────────────────────────────────────────────────
rm -rf "$HOME/.cache/pip" 2>/dev/null || true
[ -d "$HOME/.npm" ] && npm cache clean --force >/dev/null 2>&1 || true
rm -rf "$HOME/.cache/uv" 2>/dev/null || true

# ── Outputs de OpenShorts antiguos (clips ya procesados) ────────────────
if [ -d "$OUTPUT_OPENSHORTS" ]; then
  find "$OUTPUT_OPENSHORTS" -type f -mtime +"$DIAS_OUTPUT" -delete 2>/dev/null || true
  find "$OUTPUT_OPENSHORTS" -type d -empty -delete 2>/dev/null || true
fi

# ── Logs podados (los .log del lab los gestiona ya el barrido) ──────────
find /tmp -maxdepth 1 -name "*.tmp" -mtime +7 -delete 2>/dev/null || true
find "$HOME" -maxdepth 1 -name "*.log" -size +100M -exec truncate -s 10M {} \; 2>/dev/null || true

# ── /var/log del sistema (rotacion basica, sin sudo: solo los accesibles) ─
journalctl --vacuum-time=14d >/dev/null 2>&1 || true

libre_despues=$(df -Pk / | awk 'NR==2 {print $4}')
recuperado_kb=$((libre_despues - libre_antes))
recuperado_mb=$((recuperado_kb / 1024))

# espacio libre total en GB
libre_gb=$((libre_despues / 1024 / 1024))
docker_info=""
if command -v docker >/dev/null 2>&1; then
  docker_info="$(docker system df 2>/dev/null | awk 'NR==2 {print " · Docker: " $4 " usado (" $1 ")"}')"
fi

TEXTO="🧹 Limpieza semanal — recuperado ${recuperado_mb} MB · libre ${libre_gb} GB${docker_info}"
echo "$TEXTO"
log_lab disk-cleanup "recuperado=${recuperado_mb}MB libre=${libre_gb}GB"

# Se envia solo si se recupero algo relevante o el disco aprieta (<100GB)
if [ "$recuperado_mb" -ge 100 ] || [ "$libre_gb" -lt 100 ]; then
  enviar_aviso "$TEXTO"
fi
