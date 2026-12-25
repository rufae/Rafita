# Informe de estado del servidor — 25-dic-2026

> Auditoría completa del ecosistema (Dell + servicios + CI + avisos) tras
> recibir a diario errores de `openshorts-backend` y otros en Telegram.
> **Ambas causas raíz del ruido están arregladas hoy** (ver §2).

##1. Resumen ejecutivo

| Área | Estado | Detalle |
|---|---|---|
| Contenedores (18) | 🟢 todos Up | tras reparar `openshorts-backend` |
| Disco / RAM | 🟢 holgura |14% de935G ·10 GB RAM libres de31 GB |
| Rafita agent | 🟢 healthy |11d up, telemetría `llm_traces` activa |
| RAG / embeddings | 🟢 reparado | servicio eg2 (:11437) caído desde12-dic → restaurado |
| n8n | 🟢 |0 errores en24h |
| Backups | 🟡 parcial | BD diaria OK (89 MB) + config OK · **USB sin conectar** |
| CI GitHub (Rafita master) | 🟢 verde | #256 |
| CI (PRs / otros repos) | 🟡 atascado |5 PRs Dependabot · CV-Web y BackAIO con jobs Dependabot rojos |
| Torre GPU (.110) | 🟡 apagada | todo degrada a CPU del Dell (funciona, más lento) |
| Certificado TLS | 🟢 | vence en56d (~19-feb-2027) |
| Ruido en Telegram | 🟢 reducido | ~26 avisos/semana eliminados (eran2 causas) |

##2. Averías encontradas y reparadas hoy

###2.1 `openshorts-backend` en crash loop —18.371 reinicios en12 días

- **Síntoma**: Telegram recibía a diario `❌ Infraestructura: docker — restart-loop:
  openshorts-backend` (infra_monitor) y `🛡️ Watchdog — algo se apagó en
  silencio` (watchdog nocturno). ~26 avisos/semana.
- **Causa**: el directorio `output/` del proyecto (bind-mount `→ /app/output`)
  era `root:root` (recreado el20-dic 03:30 por algún proceso root, posiblemente
  una purga) mientras el contenedor corre como `appuser` (uid999):
  `os.makedirs("output/thumbnails")` → `PermissionError` → exit1 → restart.
- **Reparación**: `chown -R999:999` + `chmod775` sobre `output/` (vía contenedor
  root de la propia imagen, sin sudo). Estado: `Up (healthy)`, responde
  `/health/ready`.
- **Pendiente de decisión**: el cron `disk-cleanup.sh` borra archivos vacíos
  dentro de `output/`; si algún día recrea el directorio como root, el problema
  volvería. Mitigación recomendada en §4.

###2.2 Servicio de embeddings eg2 (:11437) caído desde el12-dic

- **Síntoma**: ~1570 líneas/semana de
  `Embedding note 'Google/*.md' FAILED after3 attempts: [Errno111] Connection
  refused` en los logs del agente (errores-agente.py las agrupaba cada semana).
  Las notas de Google (Correo, Calendario, Drive, Contactos, Tareas) no se
  indexaban en el RAG.
- **Causa**: las líneas de crontab del watchdog de `~/eg2/` (`*/5 * * * *` y
  `@reboot`) **habían desaparecido** (solo quedaba el comentario huérfano).
  Tras el reboot del13-dic el servicio no resucitó.
- **Reparación**: restauradas las2 líneas de crontab + arranque manual.
  Verificado end-to-end: `POST /api/embed` → HTTP200, dim768 (el vault usa
  `embeddinggemma-2`,768d). **0 errores de embeddings desde el arranque**.
- **Nota**: `embeddinggemma-2` no puede servirse por Ollama en Linux CPU
  (issue ollama/ollama#18825 abierto) — la arquitectura correcta es este
  FastAPI+sentence-transformers documentada en `deploy/dell/README-memoria.md`.

##3. Estado por sistema

###3.1 Servicios Docker (18/18 Up)

| Servicio | Rol | Estado |
|---|---|---|
| rafita-agent-core | agente Telegram + RAG + MCP | 🟢 healthy |
| n8n | automatizaciones (18 workflows, HMAC) | 🟢0 errores24h |
| openshorts-backend/frontend | generación de vídeo | 🟢 reparado hoy |
| cvweb_api | CV-Web | 🟢 healthy |
| buenatierra_* (api, db, nginx, collabora) | gestión | 🟢 |
| nod-* (runtime, workspace, browser, postgres) | Nod / MCP consumer | 🟢 |
| omnivoice | voz | 🟢 healthy |
| vaultwarden, adguardhome, nginx-proxy-manager, portainer | infra | 🟢 |

###3.2 Modelos / IA

- **Dell (.121:11434)**, systemd `ollama.service`: `gemma4:12b-64k` (chat),
  `qwen2.5:3b-instruct` (tareas ligeras), `bge-m3` (CV-Web).
- **Embeddings**: `google/embeddinggemma-2` via `~/eg2` en :11437 (768d,
  con prefijos de tarea). Vault:256 chunks indexados.
- **Torre GPU (.110)**: **apagada**. El router (`src/router.py`) hace fallback
  a CPU del Dell automáticamente. Sin wake automático configurado.
- Telemetría LLMOps (`llm_traces`): activa, alimenta meta-auditoría.

###3.3 Automatizaciones (21 crons) y avisos

- Crons del lab: funcionando (state-of-the-lab08:00, verificar-backups04:05,
  flush-avisos cada10min, watchdog23:30, rag-gardener dom20:00, eval-rag dom21:00, …).
- **Inventario del ruido de Telegram (7 días)**:
  - `13×` watchdog "openshorts restarting" → **eliminado** (§2.1)
  - `13×` infra_monitor "restart-loop openshorts" → **eliminado** (§2.1)
  - `2×` barrido de seguridad JS (CVEs npm reales, lunes) → pendiente §4.5
  - `1×/día` state-of-the-lab: "CI GitHub 🔴 ROJOS en CV-Web Rafita BackAIO" + "USB de backup no conectado" → §4.4
  - `1×` warning conectividad (puntual)

###3.4 CI / código

- **Rafita master: verde** (#256). Pipeline completo: ruff+mypy,2176 tests
  (cobertura90%), pip-audit, gitleaks, build Docker.
- **PR #52 (pypdf6→7)**: rojo por pip-audit — pypdf7 trae `pillow13.0.0` con
  `CVE-2026-137940` (sin fix upstream). El gate funciona como debe.
- **PRs51,50,49,48**: pendientes de revisión/merge.
- **CV-Web y BackAIO**: rojos por el job "Run Dependabot" (npm), no por tests.

###3.3 Backups

- BD Rafita: diaria OK (89 MB, `rafita_backup_20261225_040001.tar.gz`).
- Config Dell: diaria OK.
- **USB de backup: ninguno conectado** → aviso diario. Sin copia off-machine
  verificada de los últimos días.

##4. Plan de profesionalización (bajo consumo)

Prioridad **P0** (esta semana):

1. **Anti-flapping en avisos** — avisar solo en *cambio de estado* (rojo→verde
   y verde→rojo), no repetir el mismo error cada día. El buffer nocturno ya
   agrupa; falta dedupe por identidad de señal. Coste:0 recursos.
2. **Guard de permisos en `disk-cleanup.sh`** — no dejar que purgas recreen
   `output/` como root; comprobar owner al final del script y avisar si el
   servicio de eg2 (:11437) no responde (hoy ya hay watchdog `*/5`; añadir
   comprobación al state-of-the-lab para que salga en el resumen diario).
3. **Decisión sobre backups USB** — conectar el disco y automatizar, o cambiar
   la política a "copia diaria a la torre/ubicación remota por Tailscale" y
   quitar el aviso. Validar una restauración real (no solo que el .tar.gz exista).

P1 (este mes):

4. **Observabilidad tipo Grafana** (ya montada en esta tanda, ver
   `deploy/observability/`): Prometheus + node_exporter + cAdvisor + Grafana +
   alertas que caen en la capa `avisos.py`. ~450 MB de RAM en total.
5. **Agente de reparación local "Hermes"** (ya montado en esta tanda, ver
   `scripts/lab/hermes/`): recoge errores, los clasifica con el LLM del Dell,
   aplica reparaciones de una lista blanca, y te manda un informe con: qué era,
   si lo estudió, si lo arregló (cómo) o qué necesita de ti.
6. **Dependabot**: decidir `pillow13` (pin a `<13` o aceptar el CVE con
   documentación) y mergear los5 PRs; arreglar el job de Dependabot en CV-Web
   y BackAIO (rojo desde hace semanas y ensucia el estado diario).
7. **Torre GPU**: configurar wake-on-LAN + cron de encendido en horas de uso,
   o documentar explícitamente que se enciende a mano (y que el fallback CPU
   es el modo normal fuera de horas).

P2 (cuando haya tiempo):

8. Runbook de recuperación (`docs/RUNBOOK.md`): lo hecho hoy (chown vía
   contenedor, restauración de crontab perdido) son las dos jugadas que más
   rápido habrían cerrado la avería.
9. Validación trimestral de restore de BD + revisión de meta-auditoría mensual
   (ya existe) para apagar automatizaciones que no aportan.
10. Limpieza de `data/vector_db` y política de retención de `llm_traces`
    (crecen ~1 fila por llamada LLM; podar >90 días en el próximo mantenimiento).

##5. Cómo se reparó lo urgente (para el runbook)

```bash
#1) Permisos sin sudo (el daemon docker corre como root):
docker run --rm --user 0 -v /home/server/proyectos/openshorts/output:/o \
  --entrypoint chown openshorts-backend -R 999:999 /o

#2) Restaurar crontab perdido (usuario server):
crontab -l | grep eg2   # si no hay entradas → recrear:
(crontab -l; echo '*/5 * * * * bash /home/server/eg2/watchdog.sh >> /home/server/eg2/serve.log 2>&1';
 echo '@reboot bash /home/server/eg2/watchdog.sh >> /home/server/eg2/serve.log 2>&1') | crontab -
```
