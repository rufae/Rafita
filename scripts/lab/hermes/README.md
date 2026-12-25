# Hermes — agente local de diagnóstico y reparación

`hermes.py` recoge errores de TODO el servidor y, para cada uno, responde:

1. **Qué es** el error y de dónde viene.
2. **Si lo va a estudiar o no**: reglas conocidas → automático; lo
   desconocido → lo clasifica el LLM local del Dell (`qwen2.5:3b` para
   clasificar, `gemma4:12b-64k` para planes); fuera de alcance → lo dice.
3. **Resultado**: ✅ arreglado (cómo + verificación) · 🔍 estudiado (con
   diagnóstico y propuesta) · 🙋 **necesito de ti** (qué y por qué).

## Uso

```bash
python3 scripts/lab/hermes/hermes.py            # dry-run: informa, no toca
python3 scripts/lab/hermes/hermes.py --auto     # aplica la lista blanca
python3 scripts/lab/hermes/hermes.py --full     # incluye señales info
python3 scripts/lab/hermes/hermes.py --sin-llm  # solo reglas
```

- Informe guardado en `/home/server/lab-logs/hermes/YYYY-MM-DD_HHMM.md`.
- El informe también llega a Telegram por la capa `avisos.py` (noche =
  buffer, día = directo). Si todo está en orden, **no manda nada** (cero ruido).

## Qué vigila

docker (restart-loops, parados, unhealthy) · systemd (`--failed`) ·
sondas de salud (eg2 :11437, Ollama :11434) · recursos (disco/RAM) ·
logs del lab y del agente (con filtro de ruido MCP/polling) · **líneas de
crontab que deben existir** (la clase de bug del dic-2026: se perdieron las
del watchdog de eg2 y nadie se enteró13 días) · alertas de Prometheus
(:9090) si la pila de observabilidad está montada.

## Lista blanca de reparaciones (lo único que toca)

| Señal | Acción | Verificación |
|---|---|---|
| contenedor en restart-loop / parado / unhealthy | `docker restart` | `docker ps` muestra Up |
| idem + `Permission denied` en los logs | `chown` del bind-mount (vía contenedor root) + restart | `ls -ld` + Up |
| eg2 (:11437) caído | `~/eg2/watchdog.sh` | sonda `/health` |
| línea de crontab perdida | la restaura | `crontab -l` |
| disco >85% | `disk-cleanup.sh` (limpieza segura) | exit0 |

Todo lo demás → **estudio** (LLM) o **escalado a ti**. Nada destructivo:
no borra datos, no toca configs, no usa sudo.

## Seguridad y anti-ruido

- Por defecto `--dry-run` (en cron se usa `--auto`, que solo aplica la lista
  blanca de arriba).
- Cooldown de6 h por señal (`HERMES_COOLDOWN_H`): no repite la misma
  reparación cada media hora.
- Máximo3 reparaciones y5 estudios por ejecución.
- Si el LLM no responde, degrada a "revisar a mano" y sigue informando.

## Cron (usuario server)

```
*/30 * * * * python3 /home/server/proyectos/rafita/scripts/lab/hermes/hermes.py --auto >> /home/server/lab-logs/hermes.log 2>&1
```

## Variables de entorno

`HERMES_HABILITADO`, `HERMES_MODO` (dry-run|auto), `HERMES_LLM_URL`,
`HERMES_MODEL_TRIAGE`, `HERMES_MODEL_PLAN`, `HERMES_MAX_FIXES`,
`HERMES_MAX_LLM`, `HERMES_COOLDOWN_H`, `HERMES_REPORT_DIR` — todas con
valores por defecto razonables (ver cabecera de `hermes.py`).
