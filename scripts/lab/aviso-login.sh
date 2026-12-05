#!/usr/bin/env bash
# Automatizacion 4 — Aviso de login SSH a Telegram.
# Se instala en /etc/profile.d/99-rafita-aviso-login.sh por
# instalar-avisos-login.sh (sudo). Sólo avisa en sesiones SSH con TTY real
# (no en comandos remotos, para no generar spam).
set -uo pipefail

# Sólo login por SSH...
[ -n "${SSH_CONNECTION:-}" ] || exit 0
# ...con terminal interactiva (los comandos `ssh host cmd` no tienen TTY)
[ -t 0 ] || exit 0

# Origen de la libreria: RAFITA_LAB_DIR (lo exporta profile.d al instalar),
# luego la ruta por defecto del Dell, luego junto al propio script.
LAB_DIR="${RAFITA_LAB_DIR:-/home/server/proyectos/rafita/scripts/lab}"
[ -f "$LAB_DIR/comun.sh" ] || LAB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# shellcheck source=comun.sh
source "$LAB_DIR/comun.sh"

IP_ORIGEN="$(echo "${SSH_CONNECTION:-}" | awk '{print $1}')"
MENSAJE="🔐 Login SSH en $(hostname)
👤 $(id -un) desde ${IP_ORIGEN:-desconocida}
🕐 $(date '+%d-%b %Y %H:%M:%S')"

enviar_aviso "$MENSAJE" >/dev/null 2>&1 || true
exit 0
