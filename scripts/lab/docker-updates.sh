#!/usr/bin/env bash
# Automatizacion 6 — Imágenes Docker con actualización pendiente (jueves
# 09:00). Compara el digest local de cada imagen en uso con el de la API
# de Docker Hub. NO actualiza: sólo avisa (para no romper nada).
set -uo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/comun.sh"

if ! command -v docker >/dev/null 2>&1; then
  echo "docker no disponible" >&2
  exit 1
fi

ACTUALIZABLES=""
SIN_COMPARAR=0

mapfile -t IMAGENES < <(docker ps --format '{{.Image}}' 2>/dev/null | sort -u)

for img in "${IMAGENES[@]}"; do
  [ -n "$img" ] || continue

  # sólo imagenes de Docker Hub publicas (sin registry con puerto)
  case "$img" in
    *://*) continue ;;
  esac
  # separar repo y tag: n8nio/n8n:latest -> n8nio/n8n + latest
  nombre="${img%:*}"
  tag="${img##*:}"
  if [ "$nombre" = "$img" ]; then
    nombre="$img"
    tag="latest"
  fi

  local_ns="${img%%/*}"
  if [ "$local_ns" = "$nombre" ]; then
    # sin namespace: library/<nombre>
    hub_repo="library/$nombre"
  else
    case "$local_ns" in
      *:*) continue ;; # registry con puerto (privado): no comparable
    esac
    hub_repo="$local_ns/${nombre#*/}"
  fi
  hub_tag="$tag"
  case "$hub_repo" in
    ghcr.io/* | quay.io/* | registry.*/*) continue ;; # no es Docker Hub
  esac

  local_d="$(docker inspect --format '{{range .RepoDigests}}{{.}}{{println}}{{end}}' "$img" 2>/dev/null | head -1 | cut -d@ -f2)"
  [ -z "$local_d" ] && { SIN_COMPARAR=$((SIN_COMPARAR + 1)); continue; }

  remote_d="$(curl -sS --max-time 15 "https://hub.docker.com/v2/repositories/${hub_repo}/tags/${hub_tag}" 2>/dev/null \
    | python3 -c "
import json,sys
try:
    d=json.load(sys.stdin)
    res=d.get('results') or []
    if res:
        print(res[0].get('digest') or '')
    else:
        # tag concreta: el digest va en la raiz (o en images[])
        print(d.get('digest') or (d.get('images') or [{}])[0].get('digest') or '')
except Exception:
    print('')" 2>/dev/null)"

  if [ -z "$remote_d" ]; then
    SIN_COMPARAR=$((SIN_COMPARAR + 1))
    continue
  fi
  if [ "$local_d" != "$remote_d" ]; then
    ACTUALIZABLES="$ACTUALIZABLES
  • $img"
  fi
done

if [ -n "$ACTUALIZABLES" ]; then
  MSG="🐳 Docker — $(date '+%d-%b')
Imágenes con actualización pendiente:$ACTUALIZABLES
(no he actualizado nada; revisa cuando quieras)"
elif [ "$SIN_COMPARAR" -gt 0 ]; then
  MSG="🐳 Docker — $(date '+%d-%b')
Sin novedades comparables ($SIN_COMPARAR imágenes sin comparar: privadas/locales)"
else
  MSG="🐳 Docker — $(date '+%d-%b')
Todas las imágenes en uso están al día ✓"
fi

echo "$MSG"
log_lab docker-updates "actualizables=$(echo "$ACTUALIZABLES" | grep -c '•' || true) sin_comparar=$SIN_COMPARAR"
enviar_aviso "$MSG" || echo "ERROR: aviso no enviado" >&2
