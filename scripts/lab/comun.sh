#!/usr/bin/env bash
# Biblioteca común de las automatizaciones del lab (scripts/lab/*).
# Se usa con `source`; no se ejecuta sola.
#
# Responsabilidades: localizar el .env de Rafita, extraer las credenciales
# de Telegram y ofrecer enviar_aviso + log local en ~/lab-logs.

LAB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAB_LOG_DIR="${LAB_LOG_DIR:-$HOME/lab-logs}"

_ruta_env() {
  # 1) variable explicita; 2) instalacion Dell; 3) repo local (desarrollo)
  if [ -n "${RAFITA_ENV:-}" ] && [ -f "$RAFITA_ENV" ]; then
    echo "$RAFITA_ENV"
    return
  fi
  if [ -f "/home/server/proyectos/rafita/.env" ]; then
    echo "/home/server/proyectos/rafita/.env"
    return
  fi
  if [ -f "$LAB_DIR/../../.env" ]; then
    echo "$LAB_DIR/../../.env"
  fi
}

_env_de_telegram() {
  local f
  f="$(_ruta_env)"
  [ -n "$f" ] || return 1
  TG_TOKEN="$(grep -E '^TELEGRAM_TOKEN=' "$f" | head -1 | cut -d= -f2- | tr -d "\"'")"
  TG_CHAT="$(grep -E '^RAFITA_CHAT_ID=' "$f" | head -1 | cut -d= -f2- | tr -d "\"'")"
  if [ -z "$TG_CHAT" ]; then
    # sin chat explicito: primer id de la whitelist de admin
    TG_CHAT="$(grep -E '^ADMIN_IDS=' "$f" | head -1 | cut -d= -f2- | cut -d, -f1 | tr -d ' ')"
  fi
  [ -n "${TG_TOKEN:-}" ] && [ -n "${TG_CHAT:-}" ]
}

# enviar_aviso <texto> — capa unica: criticos directo; de noche o en
# ráfaga, al buffer (automatizaciones1 y5). La logica vive en avisos.py
# (la MISMA para bash y python — sin duplicar reglas).
enviar_aviso() {
  local texto="$1" destino
  destino="$(python3 "$LAB_DIR/avisos.py" decide "$texto" 2>/dev/null || echo directo)"
  if [ "$destino" = "buffer" ]; then
    python3 "$LAB_DIR/avisos.py" poner "$texto" 2>/dev/null || true
    return 0
  fi
  if [ -z "${TG_TOKEN:-}" ] || [ -z "${TG_CHAT:-}" ]; then
    if ! _env_de_telegram; then
      echo "aviso: sin TELEGRAM_TOKEN/RAFITA_CHAT_ID en el .env" >&2
      return 1
    fi
  fi
  texto="${texto:0:4000}"
  if curl -sS --max-time 25 -X POST "https://api.telegram.org/bot${TG_TOKEN}/sendMessage" \
    --data-urlencode "chat_id=${TG_CHAT}" \
    --data-urlencode "text=${texto}" \
    --data-urlencode "disable_web_page_preview=true" >/dev/null; then
    python3 "$LAB_DIR/avisos.py" marcar 2>/dev/null || true
  fi
}

# log_lab <nombre> <mensaje> — log local rotable a mano (sin crecer mucho).
log_lab() {
  local nombre="$1"
  shift
  mkdir -p "$LAB_LOG_DIR" 2>/dev/null || true
  echo "[$(date '+%F %T')] $*" >>"$LAB_LOG_DIR/$nombre.log" 2>/dev/null || true
}

# edad_horas <fichero> — horas desde su mtime.
edad_horas() {
  echo $((($(date +%s) - $(stat -c %Y "$1" 2>/dev/null || echo 0)) / 3600))
}
