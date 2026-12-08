#!/usr/bin/env bash
# Instalador único con sudo — endurecimiento y herramientas del lab.
# Idempotente: se puede ejecutar varias veces sin romper nada.
#
#   sudo bash scripts/lab/instalar-sudo.sh
#
# Qué instala:
#   1) SSH: sólo por clave (PasswordAuthentication no) + fail2ban
#   2) python3.12-venv  → auditoría Python completa en el barrido semanal
#   3) nodejs + npm      → npm audit en el barrido semanal
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Ejecuta con sudo: sudo $0" >&2
  exit 1
fi

echo "══ 1/3 · SSH + fail2ban ════════════════════════════════════"

# Backup del sshd_config antes de tocar nada
if [ ! -f /etc/ssh/sshd_config.bak-lab ]; then
  cp /etc/ssh/sshd_config /etc/ssh/sshd_config.bak-lab
fi

# Sólo claves (los equipos ya usan claves: se verifica antes de aplicar)
CLAVES="$(find /home/*/.ssh/authorized_keys -size +0 2>/dev/null | wc -l)"
if [ "$CLAVES" -eq 0 ]; then
  echo "✗ Ningún usuario tiene authorized_keys — NO toco el SSH para no dejarlo fuera."
  echo "  (Añade tu clave primero y vuelve a ejecutar.)"
else
  sed -i 's/^#\?PasswordAuthentication.*/PasswordAuthentication no/' /etc/ssh/sshd_config
  sed -i 's/^#\?PermitRootLogin.*/PermitRootLogin prohibit-password/' /etc/ssh/sshd_config
  # quitar overrides que reabran el SSH
  if [ -d /etc/ssh/sshd_config.d ]; then
    grep -rl '^[[:space:]]*PasswordAuthentication[[:space:]]*yes' /etc/ssh/sshd_config.d/ 2>/dev/null | while read -r f; do
      echo "  (quitando PasswordAuthentication yes de $f)"
      sed -i 's/^[[:space:]]*PasswordAuthentication[[:space:]]*yes/PasswordAuthentication no/' "$f"
    done
  fi
  if sshd -t 2>/dev/null; then
    systemctl reload ssh 2>/dev/null || systemctl reload sshd 2>/dev/null || true
    echo "✓ SSH: sólo por clave ($CLAVES usuarios con claves)"
  else
    echo "✗ sshd -t falló — revirtiendo"
    cp /etc/ssh/sshd_config.bak-lab /etc/ssh/sshd_config
    exit 1
  fi
fi

if command -v fail2ban-client >/dev/null 2>&1; then
  echo "✓ fail2ban ya instalado"
else
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q fail2ban
  systemctl enable --now fail2ban
  echo "✓ fail2ban instalado y activo"
fi

echo "══ 2/3 · python3.12-venv (auditoría Python) ══════════════════"
PYVER="$(python3 -c 'import sys; print(f"python3.{sys.version_info.minor}-venv")')"
if python3 -c "import ensurepip" 2>/dev/null; then
  echo "✓ venv disponible"
else
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q "$PYVER"
  echo "✓ $PYVER instalado"
fi

echo "══ 3/3 · nodejs + npm (npm audit) ═══════════════════════════"
if command -v npm >/dev/null 2>&1; then
  echo "✓ npm ya instalado ($(npm --version))"
else
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q nodejs npm
  echo "✓ nodejs $(node --version) + npm $(npm --version) instalados"
fi

echo
echo "══ Listo ═══════════════════════════════════════════════════"
echo "Próximos pasos:"
echo "  · Prueba el barrido:  bash scripts/lab/barrido-seguridad.sh"
echo "  · Aviso de login:     sudo bash scripts/lab/instalar-avisos-login.sh"
echo "  · Valida tu sesión SSH actual antes de cerrarla (el SSH ya no acepta contraseñas)."
