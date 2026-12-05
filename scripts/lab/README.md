# scripts/lab — Automatizaciones del lab

Cinco automatizaciones que vigilan los servidores (Dell) y avisan por
Telegram. Versionadas aquí; en el Dell viven en
`/home/server/proyectos/rafita/scripts/lab/` y se ejecutan por cron.

## Automatizaciones

| # | Script | Cuándo | Qué hace |
|---|--------|--------|----------|
| 1 | `barrido-seguridad.sh` | lunes 06:30 | `pip-audit` (4 requirements) + `gitleaks` (4 repos) + `npm audit` (4 paquetes) + puertos contra baseline → informe ✅/❌ |
| 2 | `verificar-backups.sh` | diario 04:05 | Snapshot de config + BD de Rafita (integridad, edad) + USB. Avisa sólo si hay **ALERTA** |
| 3 | `state-of-the-lab.sh` | diario 08:00 | Un mensaje: disco, RAM, uptime, Docker, CI de GitHub, certs, backups |
| 4 | `aviso-login.sh` | cada login SSH | Aviso al instante: quién, desde qué IP, cuándo (requiere `instalar-avisos-login.sh` con sudo) |
| 6 | `docker-updates.sh` | jueves 09:00 | Imágenes en uso con actualización pendiente (digest local vs Docker Hub). **No actualiza** |

Además, el cron de las 04:00 ejecuta `scripts/backup_verify.sh` (backup de
la BD de Rafita) — antes no estaba instalado.

## Ficheros

- `comun.sh` — librería: localiza el `.env` de Rafita, envía a Telegram, log.
- `backups.sh` — comprobaciones de backup (compartida por 2 y 3).
- `puertos-baseline.txt` — puertos esperados (regenerar: `barrido-seguridad.sh`
  lo crea si no existe; para forzar, bórralo).
- `instalar-herramientas.sh` — instala `pip-audit` y `gitleaks` **sin sudo**.
- `instalar-avisos-login.sh` — instala el aviso de login (con sudo).

## Instalación en otro servidor (HP / torre)

```bash
# herramientas del barrido (sin sudo)
bash scripts/lab/instalar-herramientas.sh

# aviso de login (sudo; detecta rutas o las pasas)
sudo bash scripts/lab/instalar-avisos-login.sh [ruta-repo] [ruta-env]
```

Los crons se montan a mano (ver en el Dell: `crontab -l`).

## Logs

`~/lab-logs/*.log` en el Dell (rotación a 60 días desde el barrido semanal).

## Requisitos sudo (instalador único del informe)

- `fail2ban` + `PasswordAuthentication no` (SSH)
- `python3.12-venv` → auditoría Python completa en el barrido
- `nodejs npm` → `npm audit` en el barrido
