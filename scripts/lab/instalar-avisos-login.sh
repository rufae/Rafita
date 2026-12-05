#!/usr/bin/env bash
# Automatizacion 4 — Instalador del aviso de login SSH (requiere sudo).
#
# Uso:
#   sudo ./instalar-avisos-login.sh                 # autodeteccion
#   sudo ./instalar-avisos-login.sh <repo> <env>    # rutas explicitas
#
# Instala:
#   /usr/local/bin/rafita-aviso-login               (el script)
#   /etc/profile.d/99-rafita-aviso-login.sh          (lo dispara en login SSH)
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Ejecuta con sudo: sudo $0" >&2
  exit 1
fi

LAB_ORIGEN="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="${1:-}"
ENVF="${2:-}"

# ── Autodeteccion de rutas en este equipo ────────────────────────────────
if [ -z "$REPO" ]; then
  for candidato in /home/server/proyectos/rafita "$HOME/proyectos/rafita" /opt/rafita; do
    [ -f "$candidato/scripts/lab/aviso-login.sh" ] && REPO="$candidato" && break
  done
fi
if [ -z "$REPO" ]; then
  # sin repo en el host: se usa el script del equipo donde se instala
  REPO="$LAB_ORIGEN/../.."
  REPO="$(cd "$REPO" && pwd)"
fi

if [ -z "$ENVF" ]; then
  for candidato in "$REPO/.env" /home/server/proyectos/rafita/.env /etc/rafita.env; do
    [ -f "$candidato" ] && ENVF="$candidato" && break
  done
fi

LAB_DIR="$REPO/scripts/lab"
[ -f "$LAB_DIR/aviso-login.sh" ] || {
  echo "No encuentro aviso-login.sh en $LAB_DIR" >&2
  exit 1
}

# ── Instalacion ──────────────────────────────────────────────────────────
install -m 755 "$LAB_DIR/aviso-login.sh" /usr/local/bin/rafita-aviso-login
install -m 644 "$LAB_DIR/comun.sh" /usr/local/bin/rafita-aviso-login.comun.sh

cat >/etc/profile.d/99-rafita-aviso-login.sh <<EOF
# Aviso de login SSH a Telegram (Rafita lab) — instalado por instalar-avisos-login.sh
export RAFITA_LAB_DIR="$LAB_DIR"
[ -n "\${RAFITA_ENV:-}" ] || export RAFITA_ENV="$ENVF"
if [ -n "\${SSH_CONNECTION:-}" ] && [ -t 0 ]; then
  /usr/local/bin/rafita-aviso-login >/dev/null 2>&1 || true
fi
EOF
chmod 644 /etc/profile.d/99-rafita-aviso-login.sh

echo "✓ Aviso de login instalado"
echo "  script : /usr/local/bin/rafita-aviso-login"
echo "  trigger: /etc/profile.d/99-rafita-aviso-login.sh"
echo "  repo   : $LAB_DIR"
echo "  env    : ${ENVF:-NO ENCONTRADO (configura RAFITA_ENV)}"
echo
echo "Prueba: abre una sesion SSH nueva desde otro equipo y mira Telegram."
