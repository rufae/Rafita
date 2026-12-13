# scripts/lab — Automatizaciones del lab

Catorce automatizaciones que vigilan tus servidores, tu código, tus
modelos y tu día a día. Versionadas aquí; en el Dell viven en
`/home/server/proyectos/rafita/scripts/lab/` y se ejecutan por cron.

## Automatizaciones

### Operación del lab

| # | Script | Cuándo | Qué hace |
|---|--------|--------|----------|
| 1 | `barrido-seguridad.sh` | lunes 06:30 | `pip-audit` + `gitleaks` + `npm audit` + puertos vs baseline → informe ✅/❌ |
| 2 | `verificar-backups.sh` | diario 04:05 | Config + BD de Rafita (integridad/edad) + USB. Avisa sólo con ALERTA |
| 3 | `state-of-the-lab.sh` | diario 08:00 | Disco, RAM, Docker, CI de GitHub, certs, backups — un solo mensaje |
| 4 | `aviso-login.sh` | cada login SSH | Quién, desde qué IP, cuándo (requiere `instalar-avisos-login.sh`) |
| 6 | `docker-updates.sh` | jueves 09:00 | Imágenes con update pendiente (digest vs Docker Hub). No actualiza |
| 7 | `n8n-drift.py` | diario 05:30 | Cambios hechos en la UI de n8n que no están en el repo del git |

### Calidad de IA (arquitecto)

| # | Script | Cuándo | Qué hace |
|---|--------|--------|----------|
| 1i | `radar-modelos.py` | lunes 07:15 | Descarga el modelo nuevo del catálogo, lo mide en TU hardware (tok/s, RAM, latencia) +3 canarios de calidad → Telegram. Lo borra después |
| 2i | `eval-rag.py` | domingo 21:00 | 12 preguntas canario contra el RAG real: score, latencia y DRIFT vs la semana anterior. Detecta regresiones silenciosas de recuperación |
| 2j | `rag-gardener.sh` | domingo 20:00 | Jardinero vectorial: detecta notas duplicadas (coseno ≥0.88) y obsoletas, las fusiona en una nota canónica con IA (`--dry-run` para solo analizar), archiva en `_archive/rag_compacted/` (nunca borra) y reindexa. Corre ANTES del eval para que mida un RAG limpio |
| 3i | `smoke-rafita.py` | diario 07:45 | ¿Rafita está competente hoy? `/ready` + chat end-to-end real + TTS. Avisa sólo si falla (`--ok` para el resumen verde) |
| 10 | `radar-ia.py` | diario 07:30 | Novedades de IA de TODO tipo con foco en **tool calls**: HN, arXiv, RSS (OpenAI, HF, Simon Willison, LangChain, Google) + releases → resumen "por qué te importa" con IA local |

### Desarrollo y tu día a día

| # | Script | Cuándo | Qué hace |
|---|--------|--------|----------|
| 5 | `deps-ia.py` | martes 10:00 | Resume con IA los PRs de Dependabot de tus10 repos (riesgo, orden de merge) — un solo mensaje en vez de10 pestañas |
| 6i | `release-train.py` | viernes 17:00 | Commits desde el último tag → propuesta de release con changelog IA. `--publicar <repo>` crea el tag anotado y lo sube por SSH |
| 8 | `meeting_brief.py` *(en el agente)* | cada30 min |1h antes de cada reunión: contexto (asistentes, últimos correos, notas de la bóveda) a Telegram |
| 11 | `build_briefing` *(en el agente)* | briefing 08:00 | Ahora abre con **TU TOP 3 DE HOY** (agenda × tareas × correo) |
| 5i | `mail_followup.py` *(en el agente)* | diario 18:00 | **Promesas sin cumplir** ("te lo paso…" +48h sin respuesta) y bandeja sin leer de +2d → Telegram |

### Vigilancia de la propia vigilancia

| # | Script | Cuándo | Qué hace |
|---|--------|--------|----------|
| 1v | `watchdog.py` | diario 23:15 | Los16 cron jobs + workflows de n8n + contenedores: **¿se apagó algo en silencio?** Alerta si algo no corrió. Los domingos, resumen verde |
| 2v | `ci-watcher.py` | cada15 min | CI rojo en Rafita/CV-Web → Telegram en minutos (dedup por SHA) |
| 4v | `disk-cleanup.sh` | domingo 03:30 | Docker huérfano, caches, outputs viejos — sólo basura segura. Informa lo recuperado |
| 4e | `git-mirror.sh` | jueves 04:30 | Espejo `--mirror` de tus11 repos en `~/git-mirror`: si pierdes la cuenta o GitHub cae, tu código sigue en el Dell |

### Los workers del agente (en el proceso, sin cron)

| Worker | Cuándo | Qué hace |
|---|---|---|
| `mail_attachments` | diario 16:00 | Adjuntos de correo → `inbox/adjuntos/` en la bóveda + nota indexable al RAG |
| `weekly_retro` | domingos 21:30 | **Tu semana en números**: commits, correos, agenda — redactado con IA |
| `mail_followup` | diario 18:00 | Promesas sin cumplir + bandeja sin leer |
| `meeting_brief` | cada30 min | Contexto1h antes de cada reunión |

> **Auto-merge de Dependabot**: `.github/workflows/dependabot-auto-merge.yml`
> en tus10 repos — *patch* + CI verde → merge automático (los minors
> siguen a tu revisión con `deps-ia.py` los martes).

### Meta y seguridad del lab

| # | Script | Cuándo | Qué hace |
|---|--------|--------|----------|
| 6m | `meta-auditoria.py` | día1 09:30 | **¿Cuáles te sirven?** — ejecuciones y alertas de cada automatización en30 días + propuestas de apagar las que nunca aportan |
| 7m | `errores-agente.py` | viernes 18:30 | Diario de errores de la semana de Rafita: se repiten, gravedad y **acción de arreglo** (con IA local) |
| 8m | `vault-secrets.sh` | miércoles 05:30 | `gitleaks` sobre tu bóveda (que crece sola): tokens pegados en notas → aviso con fichero:línea |
| 5v | `flush-avisos.sh` | cada10 min | Agrupador: si hubo ráfaga de avisos, los envía como UN mensaje |

## 📉 Reducción de ruido (2026-12)

Un día normal = **1 mensaje** (el briefing de08:00, que ya incluye el
**radar IA** como sección):

- `radar-ia` deja de enviar: escribe digest → el briefing lo integra.
- `state-of-the-lab`: **sólo alertas** (CI rojo, disco, backups, docker).
- `watchdog`: sin "verde" dominical (silencio = bien).
- `barrido-seguridad`: sólo envía con hallazgos (el informe ✅ va al log).

### Modo noche + agrupador (capa `avisos.py`)

Todos los avisos (scripts Y workers del agente) pasan por UNA capa:

1. **Críticos → siempre directo**:🚨 smoke, watchdog, ALERTA de backups,
   reuniones, CI rojo.
2. **De noche (23:00-08:00) → buffer**: el briefing de08:00 lo recoge
   como sección *📦 Noche* y lo vacía.
3. **Ráfaga de día (<3 min entre avisos) → buffer**; el `flush-avisos`
   (cada10 min) los envía agrupados.

La lógica vive en `avisos.py` (la MISMA para bash y Python — sin
duplicar reglas).

> La **5** depende de `.github/dependabot.yml` (ya instalado en tus10 repos).

## Ficheros

- `comun.sh` / `comun.py` — credenciales de Telegram desde el `.env` de Rafita.
- `backups.sh` — comprobaciones de backup (compartida por la2 y la3).
- `eval-rag-dataset.json` — preguntas canario del eval RAG (edita a mano).
- `puertos-baseline.txt` — puertos esperados (lo crea el barrido).
- `instalar-herramientas.sh` — `pip-audit` + `gitleaks` **sin sudo**.
- `instalar-sudo.sh` — SSH por claves + fail2ban + python3-venv + node (sudo).
- `instalar-avisos-login.sh` — aviso de login SSH (sudo).

## Logs

`~/lab-logs/*.log` en el Dell (rotación a60 días desde el barrido semanal).
Además: `modelos-historial.json` (radar de modelos) y
`eval-rag-snapshot.json` (baseline del eval RAG).
