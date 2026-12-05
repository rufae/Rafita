#!/usr/bin/env bash
# Comprobacion de backups del lab (automatizacion 2).
# Se usa con `source` desde verificar-backups.sh y state-of-the-lab.sh.
#
# Imprime lineas con el formato: "OK|AVISO|ALERTA|INFO  detalle"

BACKUP_CONFIG_DIR="${BACKUP_CONFIG_DIR:-/home/server/backups}"
BACKUP_RAFA_DIR="${BACKUP_RAFA_DIR:-/home/server/proyectos/rafita/data/backups}"
BACKUP_EDAD_MAX_H="${BACKUP_EDAD_MAX_H:-36}"  # tolerancia horaria

comprobar_backups() {
  local hoy f ultimo

  # 1) Snapshot diario de config del Dell (cron.d/dell-config-snapshot, 03:00)
  hoy="$(date +%Y%m%d)"
  f="$BACKUP_CONFIG_DIR/dell-config-$hoy.tar.gz"
  if [ -f "$f" ]; then
    if tar -tzf "$f" >/dev/null 2>&1; then
      echo "OK     config Dell de hoy ($(du -h "$f" | cut -f1))"
    else
      echo "ALERTA snapshot config CORRUPTO: $(basename "$f")"
    fi
  else
    ultimo="$(ls -1t "$BACKUP_CONFIG_DIR"/dell-config-*.tar.gz 2>/dev/null | head -1)"
    if [ -n "$ultimo" ]; then
      echo "ALERTA sin snapshot de hoy; el ultimo es de hace $(edad_horas "$ultimo")h ($(basename "$ultimo"))"
    else
      echo "ALERTA NO hay snapshots de config en $BACKUP_CONFIG_DIR"
    fi
  fi

  # 2) Backup de la BD de Rafita (scripts/backup_verify.sh, cron 04:00)
  ultimo="$(ls -1t "$BACKUP_RAFA_DIR"/rafita_backup_*.tar.gz 2>/dev/null | head -1)"
  if [ -z "$ultimo" ]; then
    echo "ALERTA NO hay backups de la BD de Rafita ($BACKUP_RAFA_DIR)"
  else
    local edad
    edad="$(edad_horas "$ultimo")"
    if [ "$edad" -gt "$BACKUP_EDAD_MAX_H" ]; then
      echo "ALERTA ultimo backup de Rafita tiene ${edad}h (limite ${BACKUP_EDAD_MAX_H}h)"
    elif ! tar -tzf "$ultimo" >/dev/null 2>&1; then
      echo "ALERTA backup de Rafita CORRUPTO: $(basename "$ultimo")"
    else
      echo "OK     BD Rafita: $(basename "$ultimo") hace ${edad}h ($(du -h "$ultimo" | cut -f1))"
    fi
  fi

  # 3) USB de backup (detectado por TRAN=usb en lsblk)
  if command -v lsblk >/dev/null 2>&1; then
    local n_usb montado
    n_usb="$(lsblk -dn -o TRAN 2>/dev/null | grep -cw usb || true)"
    if [ "${n_usb:-0}" -eq 0 ]; then
      echo "AVISO  USB de backup: ninguno conectado"
    else
      montado="$(lsblk -dn -o TRAN,MOUNTPOINT 2>/dev/null | awk '$1=="usb" && $2!=""' | head -1)"
      if [ -n "$montado" ]; then
        echo "OK     USB conectado y montado en $(echo "$montado" | awk '{print $2}')"
      else
        echo "ALERTA USB conectado pero NO montado (¿sin copiar?)"
      fi
    fi
  fi
}

# resumen_backups_telegram — bloque compacto para el state (una sola pasada).
resumen_backups_telegram() {
  local lineas ok av al
  lineas="$(comprobar_backups)"
  ok="$(echo "$lineas" | grep -c '^OK' || true)"
  av="$(echo "$lineas" | grep -c '^AVISO' || true)"
  al="$(echo "$lineas" | grep -c '^ALERTA' || true)"
  echo "📦 Backups: $ok ok, $av avisos, $al alertas"
  echo "$lineas" | grep -E '^(AVISO|ALERTA)' | sed 's/^/   ⚠ /' || true
}
