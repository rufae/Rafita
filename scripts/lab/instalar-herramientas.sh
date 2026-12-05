#!/usr/bin/env bash
# Instala las herramientas del barrido semanal SIN sudo:
#   - pip-audit  (pip --user)   → CVEs en requirements Python
#   - gitleaks   (binario)      → secretos filtrados en git
# npm audit necesita nodejs/npm: eso va en el instalador sudo del informe.
set -euo pipefail

export PATH="$HOME/.local/bin:$PATH"
mkdir -p "$HOME/.local/bin"

# ── pip-audit (venv fijo: el sistema es PEP 668, sin tocarlo) ────────────
PIPAUDIT_VENV="${PIPAUDIT_VENV:-$HOME/.local/share/audit-tools}"
if [ -x "$PIPAUDIT_VENV/bin/pip-audit" ]; then
  echo "✓ pip-audit ya instalado en $PIPAUDIT_VENV"
else
  if python3 -m venv "$PIPAUDIT_VENV" 2>/dev/null; then
    "$PIPAUDIT_VENV/bin/pip" install --quiet --upgrade pip
    "$PIPAUDIT_VENV/bin/pip" install --quiet pip-audit
    echo "✓ pip-audit instalado (venv: $PIPAUDIT_VENV)"
  else
    # sin python3-venv: fallback a usuario con la excepcion de PEP 668
    python3 -m pip install --user --quiet --break-system-packages pip-audit
    echo "✓ pip-audit instalado (--user)"
  fi
fi

# ── gitleaks ─────────────────────────────────────────────────────────────
if command -v gitleaks >/dev/null 2>&1; then
  echo "✓ gitleaks ya instalado ($(gitleaks version 2>/dev/null))"
else
  TMP="$(mktemp -d)"
  trap 'rm -rf "$TMP"' EXIT
  TAG="$(curl -sS --max-time 20 https://api.github.com/repos/gitleaks/gitleaks/releases/latest \
    | python3 -c "import json,sys; print(json.load(sys.stdin).get('tag_name',''))" 2>/dev/null)"
  if [ -z "$TAG" ]; then
    echo "✗ No se pudo obtener la última versión de gitleaks" >&2
    exit 1
  fi
  ASSET="gitleaks_${TAG#v}_linux_x64.tar.gz"
  curl -sSL --max-time 60 \
    "https://github.com/gitleaks/gitleaks/releases/download/${TAG}/${ASSET}" \
    -o "$TMP/gitleaks.tar.gz"
  tar -xzf "$TMP/gitleaks.tar.gz" -C "$TMP" gitleaks
  install -m 755 "$TMP/gitleaks" "$HOME/.local/bin/gitleaks"
  echo "✓ gitleaks ${TAG} instalado en ~/.local/bin"
fi

echo
echo "Listo. Verifica con: pip-audit --version && gitleaks version"
