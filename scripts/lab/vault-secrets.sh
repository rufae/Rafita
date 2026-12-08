#!/usr/bin/env bash
# Automatizacion 8 (nueva) — Secretos pegados en tu boveda Obsidian.
#
# La boveda crece sola (adjuntos, correos, capturas): tambien puede
# crecer con un token pegado a mano. gitleaks semanal sobre el vault
# y aviso con el detalle (fichero + linea, sin volcar el secreto).
set -uo pipefail

export PATH="$HOME/.local/bin:$PATH"
LAB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$LAB/comun.sh"

VAULT="${VAULT_DIR:-/home/server/proyectos/rafita/mi_boveda_obsidian}"

if ! command -v gitleaks >/dev/null 2>&1; then
  echo "gitleaks no instalado (instalar-herramientas.sh)" >&2
  exit 1
fi
if [ ! -d "$VAULT" ]; then
  echo "vault no encontrado: $VAULT" >&2
  exit 1
fi

INFORME="$(mktemp)"
if gitleaks detect --source "$VAULT" --no-banner --report-format json \
    --report-path "$INFORME" >/dev/null 2>&1; then
  echo "vault: sin secretos detectados ✓"
  rm -f "$INFORME"
  exit 0
fi

CONTENIDO="$(python3 - "$INFORME" <<'PYEOF'
import json, sys
try:
    hallazgos = json.load(open(sys.argv[1]))
except Exception:
    print("0"); raise SystemExit
print(len(hallazgos))
for h in hallazgos[:6]:
    print(f"- {h.get('File','?')}:{h.get('StartLine','?')} — {h.get('RuleID','?')}")
PYEOF
)"
N="$(echo "$CONTENIDO" | head -1)"
rm -f "$INFORME"

if [ "${N:-0}" -eq 0 ]; then
  echo "vault: informe vacio (falso positivo de gitleaks)"
  exit 0
fi

TEXTO="🔐 Secretos en tu bóveda — $N hallazgos (revisa y borra):
$(echo "$CONTENIDO" | tail -n +2)"
echo "$TEXTO"
log_lab vault-secrets "hallazgos=$N"
enviar_aviso "$TEXTO"
