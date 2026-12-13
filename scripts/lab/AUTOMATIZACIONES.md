# Autómatas de Rafita — inventario (2026-12-13)

Contexto para IA: ecosistema personal de automatizaciones sobre Dell
(192.168.1.121, Ubuntu, Docker), torre GPU (RTX3060, Ollama) y HP.
Todo avisa por Telegram del usuario. Repos: rufae/Rafita (código) con
`scripts/lab/` (operación) y `agent/src/` (workers del agente).

## A. Vigilancia del lab — crons en el Dell (`scripts/lab/`)

| Automatización | Horario | Qué hace |
|---|---|---|
| `backup_verify.sh` | 04:00 diario | Backup de la BD de Rafita (SQLite + vector DB) con verificación de integridad |
| `verificar-backups.sh` | 04:05 diario | Comprueba snapshot de config + backup de la BD + USB; avisa sólo con ALERTA |
| `n8n-drift.py` | 05:30 diario | Detecta cambios en workflows de n8n hechos por UI que no están versionados en git |
| `radar-ia.py` | 07:30 diario | Recopila novedades de IA (HN, arXiv, RSS, GitHub) con foco en tool-calls; escribe digest para el briefing (no envía mensaje propio) |
| `smoke-rafita.py` | 07:45 diario | ¿Rafita está competente? /ready + modelo + RAG + bot + TTS; avisa sólo si falla |
| `state-of-the-lab.sh` | 08:00 diario | Un mensaje con disco, RAM, Docker, CI de GitHub, certs y backups; modo SOLO-ALERTAS (si todo OK, silencio) |
| `ci-watcher.py` | cada15 min | CI rojo en Rafita/CV-Web → Telegram en minutos (dedup por SHA) |
| `flush-avisos.sh` | cada10 min | Agrupador: si hubo ráfaga de avisos, los envía como un solo mensaje |
| `watchdog.py` | 23:15 diario | Verifica que los cron jobs, workflows de n8n y contenedores siguieron vivos; avisa si algo se apagó en silencio |
| `barrido-seguridad.sh` | lunes 06:30 | pip-audit + gitleaks + npm audit + puertos vs baseline; sólo envía con hallazgos |
| `radar-modelos.py` | lunes 07:15 | Descarga y mide modelos de IA en el Dell o la torre (`--host`): tok/s, latencia, RAM,3 canarios de calidad → recomienda el mejor |
| `deps-ia.py` | martes 10:00 | Resume con IA los PRs abiertos de Dependabot de los10 repos |
| `vault-secrets.sh` | miércoles 05:30 | gitleaks sobre la bóveda Obsidian (detecta tokens pegados en notas) |
| `disk-cleanup.sh` | domingo 03:30 | Limpieza segura: Docker, caches, outputs viejos; informa lo recuperado |
| `docker-updates.sh` | jueves 09:00 | Imágenes Docker con actualización pendiente (digest vs Docker Hub); nunca actualiza solo |
| `errores-agente.py` | viernes 18:30 | Logs de errores de la semana de Rafita agrupados + acción de arreglo con IA |
| `release-train.py` | viernes 17:00 | Commits desde el último tag → propuesta de release con changelog IA (`--publicar` crea tag por SSH) |
| `git-mirror.sh` | jueves 04:30 | Espejo `--mirror` de los11 repos en `~/git-mirror` (backup de código) |
| `rag-gardener.sh` | domingo 20:00 | Jardinero vectorial: fusiona duplicados (coseno ≥0.88) en nota canónica, archiva en `_archive/rag_compacted/` (sin borrado destructivo) y reindexa; `--dry-run` para solo analizar. Va ANTES de eval-rag |
| `eval-rag.py` | domingo 21:00 |12 preguntas canario contra el RAG real: score, latencia y DRIFT vs la semana anterior |
| `meta-auditoria.py` | día1 09:30 | Ejecuciones y alertas de cada automatización en30 días + propuestas de apagar las que nunca aportan |
| `aviso-login.sh` | cada login SSH | Quién, desde qué IP y cuándo (instalado en /etc/profile.d) |

## B. Workers de Rafita (corren dentro del agente, sin cron)

| Worker | Horario | Qué hace |
|---|---|---|
| `MeetingBriefWorker` | cada30 min |1h antes de cada reunión: contexto (asistentes, últimos correos, notas de la bóveda) a Telegram |
| `MailFollowupWorker` | 18:00 diario | Promesas sin cumplir ("te lo paso…" +48h sin respuesta) y bandeja sin leer de+2d |
| `MailAttachmentsWorker` | 16:00 diario | Adjuntos de correo → `inbox/adjuntos/` en la bóveda + nota indexable al RAG |
| `WeeklyRetroWorker` | domingo 21:30 | Tu semana en números (commits, correos, agenda) redactada con IA |
| `ProactiveWorker` | diario | Recordatorios proactivos: eventos que expiran, alertas recurrentes, GC de la bóveda |
| `BriefingWorker` | diario | Briefing matutino proactivo (el briefing principal lo dispara n8n) |
| `InfraWorker` | cada60 min | Monitoreo de infraestructura (certs, servicios, discos) |
| `HeartbeatWorker` | — | Latido del agente |
| `GPU probe` | cada60 s | Elige backend del LLM: torre GPU si responde con el modelo, si no Dell CPU (automático) |

## C. Flujos de n8n (18 workflows, en `n8n/workflows/`, con auth HMAC)

| Workflow | Disparador | Qué hace |
|---|---|---|
|1 Briefing contextual | 08:00 diario | Llama a Rafita (`/automation/briefing`) y envía el briefing (top3, agenda, correo, radar IA) a Telegram con voz sintetizada |
|2 Correo Inbox Zero | cada30 min | Clasifica y ordena la bandeja de entrada |
|3 Captura bóveda | webhook | Crea nota .md en Obsidian con frontmatter |
|4 Sync Google↔bóveda | cada hora | Sincroniza Calendar con notas de la bóveda |
|5 Infra informe semanal | domingo 23:00 | Resumen semanal de infraestructura y actividad |
|6 Radar IA | 09:00 diario | Radar de novedades de IA a Telegram |
|7 Ejecutable desde chat/voz | webhook | Ejecuta automatizaciones desde el chat |
|8 Plantillas aviso | webhook (ejemplo) | Plantilla de avisos programados |
|9 CRM seguimiento | lunes 09:00 | Seguimiento de clientes |
|10 Secuencias email | 09:30 diario | Secuencias de email de seguimiento |
|11 OpenShorts clips | webhook | Pipeline de clips: descarga, recorte, aprobación en Telegram y subida a redes |
|12 OpenShorts aprobación | sub | Envía el clip a Telegram con botones ✅/❌ y sube/borra según respuesta |
| Subs (6) | invocados | Autenticación (HMAC), Logs, Telegram, Errores, IA, Validación |
| MPT subida | sub | Subida de vídeos a redes (MoneyPrinterTurbo) |

## D. CI / GitHub (10 repos)

- **CI por repo** (GitHub Actions): tests, ruff, mypy, pip-audit, e2e, Lighthouse
- **Dependabot** (semanal, lunes): PRs de pip/npm/actions + **auto-merge de patches** con CI verde (`dependabot-auto-merge.yml`)
- **Tags `vX.Y.Z`** con changelog generado por IA (release-train, ver arriba)

## E. Sistema y seguridad (Dell)

- `fail2ban` + SSH sólo por claves + permisos600 en `.env`
- `unattended-upgrades` (actualizaciones de seguridad automáticas)
- Backup de config del Dell: `dell-config-snapshot.sh` (03:00 diario, root)
- Renovación semanal del certificado de Tailscale (HP, lunes04:30)
- `eg2 watchdog` (cada5 min) para el servicio de embeddings

## F. Infraestructura de IA

- **Modelo único**: `gemma4:12b-64k` (contexto64k para Nod) en Dell y torre
- **GPU automático**: torre encendida con el modelo → Rafita usa la GPU (51 tok/s); apagada → Dell CPU (fallback automático)
- **Whisper en la torre**: STT de la voz con descarga en idle (libera3.7GB de VRAM a los5 min sin uso)
- **Servidor MCP de Rafita**:7 tools (vault RAG, notas, historial, web, skills) en `172.28.0.2:8020`, con Bearer; conectado a Nod
- **Nod** (agente personal de n8n): self-host en el Dell, con `gemma4:12b-64k`, conectado por MCP a Rafita y a n8n
- **Vaultwarden**: gestor de contraseñas self-host (v1.37.5 fijado) en `vaultwarden.home:8222`

## G. Mensajería y avisos (capa común `avisos.py`)

Todos los avisos pasan por una capa única: críticos (🚨 smoke, ALERTA de backups, reuniones, CI rojo) → directo; de noche (23:00-08:00) o en ráfaga (<3 min) → buffer que se resumen en el briefing de las08:00 o se envían agrupados cada10 min.
