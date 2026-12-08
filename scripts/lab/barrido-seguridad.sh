#!/usr/bin/env bash
# Automatizacion 1 — Barrido de seguridad semanal (lunes 06:30).
# pip-audit (Python) + gitleaks (secretos en git) + npm audit (JS) +
# escaneo de puertos contra la baseline. Informe a Telegram con ✅/❌.
#
# Herramientas: pip-audit y gitleaks se instalan con instalar-herramientas.sh
# (sin sudo). npm audit necesita nodejs/npm (instalador sudo del informe).
set -uo pipefail

PIPAUDIT_VENV="${PIPAUDIT_VENV:-$HOME/.local/share/audit-tools}"
export PATH="$PIPAUDIT_VENV/bin:$HOME/.local/bin:$PATH"
LAB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$LAB/comun.sh"

# requirements auditados (Rafita primero: es el repo activo)
REQUIREMENTS="
/home/server/proyectos/rafita/agent/requirements.txt
/home/server/proyectos/CVWEB/backend/requirements.txt
/home/server/proyectos/openshorts/requirements.txt
/home/server/proyectos/BuenaTierra/scripts/requirements.txt
"
REPOS_GITEAKS="
/home/server/proyectos/rafita
/home/server/proyectos/CVWEB
/home/server/proyectos/openshorts
/home/server/proyectos/BuenaTierra
"
PAQUETES_JSON="
/home/server/proyectos/CVWEB/frontend/package.json
/home/server/proyectos/BuenaTierra/frontend/package.json
/home/server/proyectos/openshorts/dashboard/package.json
/home/server/proyectos/openshorts/remotion/package.json
"
BASELINE="$LAB/puertos-baseline.txt"

# chromadb 0.5.0: CVEs aceptados y documentados (SECURITY.md / CI de Rafita)
IGNORADOS="--ignore-vuln PYSEC-2026-3813 --ignore-vuln PYSEC-2026-3814 --ignore-vuln PYSEC-2026-3815"

FALLOS=0
RESUMEN=""
DETALLE=""

# ── 1) pip-audit ─────────────────────────────────────────────────────────
# Paquetes sin wheel para py3.12 en el Dell: pip-audit no puede resolverlos
# y aborta TODO el requirements. Se excluyen de la resolucion (no se
# auditan esos dos; el resto del fichero sí). Si aparece otro nuevo, el
# detalle del informe mostrara el error.
PAQUETES_SIN_WHEEL="piper-tts mediapipe"

# Devuelve: nº de CVEs o "error".
_auditar_un_requirements() {
  local req="$1" salida n tmp
  tmp="$(mktemp)"
  if [ -n "$PAQUETES_SIN_WHEEL" ]; then
    grep -vE "^($(echo "$PAQUETES_SIN_WHEEL" | tr ' ' '|'))[<>=~ ]" "$req" >"$tmp" 2>/dev/null || cp "$req" "$tmp"
  else
    cp "$req" "$tmp"
  fi
  salida="$(pip-audit -r "$tmp" $IGNORADOS --format json --progress-spinner off 2>/dev/null)"
  rm -f "$tmp"
  if [ -n "$salida" ]; then
    n="$(echo "$salida" | python3 -c "
import json,sys
try:
    d=json.load(sys.stdin)
    print(sum(len(x.get('vulnerabilities',[])) for x in d.get('dependencies',[])))
except Exception:
    print('error')" 2>/dev/null)"
    echo "$n"
    return
  fi
  echo "error"
}

auditar_python() {
  if ! command -v pip-audit >/dev/null 2>&1; then
    RESUMEN="$RESUMEN
🐍 Python: omitido (ejecuta instalar-herramientas.sh)"
    return
  fi
  # pip-audit necesita crear un venv temporal: sin python3.12-venv no puede
  # resolver los rangos del requirements (p. ej. numpy>=1.23).
  if ! python3 -c "import ensurepip" 2>/dev/null; then
    RESUMEN="$RESUMEN
🐍 Python: omitido (instala python3.12-venv con el instalador sudo)"
    return
  fi
  local total=0 n_req=0 errores=0 req
  for req in $REQUIREMENTS; do
    [ -f "$req" ] || continue
    n_req=$((n_req + 1))
    local n nombre
    nombre="$(basename "$(dirname "$req")")/$(basename "$req")"
    n="$(_auditar_un_requirements "$req")"
    case "$n" in
      error)
        errores=$((errores + 1))
        DETALLE="$DETALLE
  🐍 $nombre: error al auditar"
        ;;
      *)
        total=$((total + n))
        [ "$n" -gt 0 ] && DETALLE="$DETALLE
  🐍 $nombre: $n CVEs"
        ;;
    esac
  done
  if [ "$n_req" -eq 0 ]; then
    RESUMEN="$RESUMEN
🐍 Python: sin requirements que auditar"
  elif [ "$errores" -gt 0 ]; then
    RESUMEN="$RESUMEN
🐍 Python: 🔴 $errores/$n_req requirements con error de auditoría ($total CVEs en los demás)"
    FALLOS=1
  elif [ "$total" -gt 0 ]; then
    RESUMEN="$RESUMEN
🐍 Python: 🔴 $total CVEs en $n_req requirements"
    FALLOS=1
  else
    RESUMEN="$RESUMEN
🐍 Python: $n_req requirements ✓ sin CVEs"
  fi
}

# ── 2) gitleaks (secretos filtrados en el historial) ─────────────────────
auditar_secretos() {
  if ! command -v gitleaks >/dev/null 2>&1; then
    RESUMEN="$RESUMEN
🔎 Secretos: omitido (ejecuta instalar-herramientas.sh)"
    return
  fi
  local repo total=0 n_repo=0
  for repo in $REPOS_GITEAKS; do
    [ -d "$repo/.git" ] || [ -d "$repo" ] || continue
    n_repo=$((n_repo + 1))
    local n
    n="$(gitleaks detect --source "$repo" --no-banner --redact --report-format json \
      --report-path /tmp/gitleaks-$$.json 2>/dev/null \
      | grep -c '"RuleID"' || true)"
    if [ "${n:-0}" -gt 0 ]; then
      total=$((total + n))
      DETALLE="$DETALLE
  🔎 $(basename "$repo"): $n hallazgos (ver /tmp/gitleaks-$$.json)"
    fi
    rm -f /tmp/gitleaks-$$.json
  done
  if [ "$n_repo" -eq 0 ]; then
    RESUMEN="$RESUMEN
🔎 Secretos: sin repos que auditar"
  elif [ "$total" -eq 0 ]; then
    RESUMEN="$RESUMEN
🔎 Secretos: $n_repo repos limpios ✓"
  else
    RESUMEN="$RESUMEN
🔎 Secretos: 🔴 $total hallazgos en $n_repo repos"
    FALLOS=1
  fi
}

# ── 3) npm audit ─────────────────────────────────────────────────────────
auditar_js() {
  if ! command -v npm >/dev/null 2>&1; then
    RESUMEN="$RESUMEN
📦 JS: omitido (instala nodejs/npm con sudo)"
    return
  fi
  local pkg total=0 n_pkg=0
  for pkg in $PAQUETES_JSON; do
    [ -f "$pkg" ] || continue
    local dir lock
    dir="$(dirname "$pkg")"
    lock=""
    [ -f "$dir/package-lock.json" ] && lock="$dir/package-lock.json"
    [ -z "$lock" ] && continue
    n_pkg=$((n_pkg + 1))
    local crit high
    crit="$(cd "$dir" && npm audit --json --omit=dev 2>/dev/null \
      | python3 -c "
import json,sys
try:
    d=json.load(sys.stdin); v=d.get('metadata',{}).get('vulnerabilities',{})
    print(v.get('critical',0)+v.get('high',0))
except Exception:
    print(-1)" 2>/dev/null)"
    if [ "$crit" = "-1" ]; then
      DETALLE="$DETALLE
  📦 $(basename "$dir"): error al auditar"
    elif [ "${crit:-0}" -gt 0 ]; then
      total=$((total + crit))
      DETALLE="$DETALLE
  📦 $(basename "$dir"): $crit criticos/altos"
    fi
  done
  if [ "$n_pkg" -eq 0 ]; then
    RESUMEN="$RESUMEN
📦 JS: sin package-lock que auditar"
  elif [ "$total" -eq 0 ]; then
    RESUMEN="$RESUMEN
📦 JS: $n_pkg paquetes ✓ sin criticos/altos"
  else
    RESUMEN="$RESUMEN
📦 JS: 🔴 $total criticos/altos en $n_pkg paquetes"
    FALLOS=1
  fi
}

# ── 4) Puertos contra la baseline ────────────────────────────────────────
auditar_puertos() {
  local actual
  # se ignoran los puertos efímeros (>=32768): sockets temporales, ruido
  actual="$(ss -tln 2>/dev/null | awk 'NR>1 {print $4}' | grep -oE ':[0-9]+$' | tr -d ':' | awk '$1 < 32768' | sort -nu)"
  if [ ! -f "$BASELINE" ]; then
    echo "$actual" >"$BASELINE"
    RESUMEN="$RESUMEN
🚪 Puertos: baseline creada ($(echo "$actual" | wc -l) puertos)"
    return
  fi
  local nuevos faltan
  nuevos="$(comm -13 <(sort -nu "$BASELINE") <(echo "$actual"))"
  faltan="$(comm -23 <(sort -nu "$BASELINE") <(echo "$actual"))"
  if [ -z "$nuevos" ] && [ -z "$faltan" ]; then
    RESUMEN="$RESUMEN
🚪 Puertos: sin cambios respecto a la baseline ✓"
  else
    [ -n "$nuevos" ] && DETALLE="$DETALLE
  🚪 PUERTOS NUEVOS: $(echo $nuevos | tr '\n' ' ')" && FALLOS=1
    [ -n "$faltan" ] && DETALLE="$DETALLE
  🚪 puertos que han desaparecido: $(echo $faltan | tr '\n' ' ')"
    [ -n "$nuevos" ] || RESUMEN="$RESUMEN
🚪 Puertos: cambios menores (ver detalle)"
  fi
}

# ── Ejecucion ────────────────────────────────────────────────────────────
# rotacion: los logs locales se guardan 60 dias
find "$LAB_LOG_DIR" -name "*.log" -mtime +60 -delete 2>/dev/null || true

auditar_python
auditar_secretos
auditar_js
auditar_puertos

INFORME="🛡️ Barrido de seguridad — $(date '+%A %d-%b %H:%M')
$RESUMEN"

if [ -n "$DETALLE" ]; then
  INFORME="$INFORME
—
Detalle:$DETALLE"
fi

if [ "$FALLOS" -eq 0 ]; then
  INFORME="$INFORME
—
✅ Sin novedades criticas"
fi

echo "$INFORME"
log_lab barrido-seguridad "fallos=$FALLOS"
# Silencio cuando todo esta limpio (2026-12): el informe completo se
# queda en el log; a Telegram solo llegan los HALLAZGOS.
if [ "$FALLOS" -ne 0 ]; then
  enviar_aviso "$INFORME" || echo "ERROR: aviso no enviado" >&2
else
  echo "→ limpio: silencio (informe en el log)"
fi
exit "$FALLOS"
