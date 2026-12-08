#!/usr/bin/env bash
# Automatizacion 3 — "State of the lab": un solo mensaje de Telegram a las
# 08:00 con disco, RAM, uptime, Docker, CI de GitHub, certificados y backups.
set -uo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/comun.sh"
source "$(dirname "${BASH_SOURCE[0]}")/backups.sh"

REPOS_GITHUB="${REPOS_GITHUB:-CV-Web Rafita Rag-Evals BuenaTierra Servibot automation-kit fidelity-loyalty J.A.R.V.I.S BackAIO AIO}"
GH_USUARIO="${GH_USUARIO:-rufae}"

# ── Disco ────────────────────────────────────────────────────────────────
disco_linea() {
  df -Ph / 2>/dev/null | awk 'NR==2 {print $5 " usado (" $3 "/" $2 ")"}' | sed 's/%/ %/'
}

disco_alertas() {
  df -Ph 2>/dev/null | awk 'NR>1 && $6 !~ /tmpfs|udev|loop|efivar/ {
    gsub("%","",$5); if ($5+0 >= 85) print "  🔴 " $6 " al " $5 "% (" $3 "/" $2 ")"
  }'
}

# ── RAM / uptime ─────────────────────────────────────────────────────────
ram_linea() {
  free -m 2>/dev/null | awk '/^Mem:/{printf "%.1f GB libres de %.0f GB", $7/1024, $2/1024}'
}

uptime_linea() {
  local d
  d="$(awk '{print int($1/86400)}' /proc/uptime 2>/dev/null || echo 0)"
  echo "${d}d de uptime"
}

# ── Docker ───────────────────────────────────────────────────────────────
docker_resumen() {
  if ! command -v docker >/dev/null 2>&1; then
    echo "🐳 Docker: no disponible"
    return
  fi
  local total corriendo malos
  total="$(docker ps -a --format '{{.Names}}' 2>/dev/null | wc -l)"
  corriendo="$(docker ps --format '{{.Names}}' 2>/dev/null | wc -l)"
  malos="$(docker ps -a --filter 'status=exited' --filter 'status=restarting' --format '{{.Names}}' 2>/dev/null | tr '\n' ',' | sed 's/,$//')"
  if [ "$corriendo" -eq "$total" ]; then
    echo "🐳 Docker: $corriendo/$total corriendo ✓"
  else
    echo "🐳 Docker: $corriendo/$total — parados: ${malos:-?}"
  fi
  # contenedores clave con healthcheck
  local clave
  for clave in rafita-agent-core n8n; do
    local st
    st="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$clave" 2>/dev/null || echo ausente)"
    case "$st" in
      healthy | running) ;;
      *) echo "   🔴 $clave: $st" ;;
    esac
  done
}

# ── CI de GitHub (API anonima: 10 peticiones) ────────────────────────────
ci_github_resumen() {
  local verdes rojos pendientes sin_ci detallado=""
  verdes=0; rojos=0; pendientes=0; sin_ci=0
  for repo in $REPOS_GITHUB; do
    local json concl
    json="$(curl -sS --max-time 15 "https://api.github.com/repos/${GH_USUARIO}/${repo}/actions/runs?per_page=1" 2>/dev/null)"
    if echo "$json" | grep -q '"API rate limit exceeded"'; then
      echo "🐙 CI GitHub: límite de la API alcanzado (se omite)"
      return
    fi
    concl="$(echo "$json" | python3 -c "
import json,sys
try:
    d=json.load(sys.stdin)
    runs=d.get('workflow_runs') or []
    if not runs: print('none')
    else:
        r=runs[0]
        print(r.get('conclusion') or r.get('status') or 'unknown')
except Exception: print('error')" 2>/dev/null)"
    case "$concl" in
      success) verdes=$((verdes + 1)) ;;
      failure | timed_out | action_required | startup_failure)
        rojos=$((rojos + 1)); detallado="$detallado$repo " ;;
      queued | in_progress | waiting | pending) pendientes=$((pendientes + 1)) ;;
      none) sin_ci=$((sin_ci + 1)) ;;
      *) rojos=$((rojos + 1)); detallado="$detallado$repo " ;;
    esac
  done
  if [ "$rojos" -eq 0 ]; then
    echo "🐙 CI GitHub: $verdes verdes ✓${pendientes:+ ($pendientes en curso)}"
  else
    echo "🐙 CI GitHub: 🔴 ROJOS en: $detallado"
  fi
  [ "$sin_ci" -gt 0 ] && echo "   (sin CI: $sin_ci repos)"
}

# ── Certificados ─────────────────────────────────────────────────────────
certs_resumen() {
  local dir="${CERT_DIR:-$HOME/certs/tailscale}" min_dias="${CERT_MIN_DAYS:-30}" mejor="" mejor_dias=99999 n=0
  [ -d "$dir" ] || { echo "🔐 Certs: (sin directorio $dir)"; return; }
  local crt
  for crt in "$dir"/*.crt "$dir"/*.pem; do
    [ -f "$crt" ] || continue
    n=$((n + 1))
    local fin dias
    fin="$(openssl x509 -enddate -noout -in "$crt" 2>/dev/null | cut -d= -f2)"
    [ -n "$fin" ] || continue
    dias=$(( ($(date -d "$fin" +%s 2>/dev/null || echo 0) - $(date +%s)) / 86400 ))
    if [ "$dias" -lt "$mejor_dias" ]; then mejor_dias="$dias"; mejor="$(basename "$crt")"; fi
    if [ "$dias" -lt "$min_dias" ]; then
      echo "🔐 Certs: 🔴 $mejor vence en ${dias}d"
      return
    fi
  done
  if [ "$n" -eq 0 ]; then
    echo "🔐 Certs: (ninguno en $dir)"
  else
    echo "🔐 Certs: $mejor vence en ${mejor_dias}d ✓"
  fi
}

# ── Ensamblaje ───────────────────────────────────────────────────────────
MENSAJE="🌅 State of the lab — $(date '+%d-%b %Y %H:%M')
💾 Disco: $(disco_linea) · $(uptime_linea)
🧠 RAM: $(ram_linea)
$(docker_resumen)
$(ci_github_resumen)
$(certs_resumen)
$(resumen_backups_telegram)"

ALERTAS_DISCO="$(disco_alertas)"
if [ -n "$ALERTAS_DISCO" ]; then
  MENSAJE="$MENSAJE
$ALERTAS_DISCO"
fi

echo "$MENSAJE"
log_lab state-of-the-lab "run ok"

# Modo alertas (2026-12): sin novedades NO se envia — el briefing de las
# 08:00 ya es el unico mensaje de manana. Aqui solo entran LOS PROBLEMAS
# (CI rojo, disco lleno, backups, docker, certs).
if echo "$MENSAJE" | grep -qE "🔴|ALERTA|⚠ AVISO|ROJOS"; then
  if enviar_aviso "$MENSAJE"; then
    echo "→ alerta enviada a Telegram"
  else
    echo "→ ERROR al enviar" >&2
    exit 1
  fi
else
  echo "→ sin alertas: silencio (el briefing cubre la manana)"
fi
