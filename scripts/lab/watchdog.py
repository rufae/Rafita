#!/usr/bin/env python3
"""Automatizacion 1 (nueva) — Watchdog: ¿se apago algo en silencio?

Cada noche verifica tres capas y avisa SOLO si algo fallo:
 1. CRON: cada job programado del lab existia y su log se toco cuando
    debia (diario/semanal segun su calendario).
 2. N8N: los workflows con schedule dispararon hace menos de1.5x su
    intervalo (o hoy a su hora, si es diario a hora fija).
 3. DOCKER: los contenedores clave estan corriendo.

Los domingos envia ademas el resumen verde (para saber que este
watchdog esta vivo — silencio absoluto no inspira confianza).

Uso: watchdog.py [--verde]   (--verde fuerza el resumen verde)
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import comun  # noqa: E402

REPO = Path(__file__).resolve().parent.parent.parent
LOGS = Path.home() / "lab-logs"

# job -> (expresion cron-ish, horas de tolerancia). "d"=diario, "lun"=lunes...
JOBS_ESPERADOS: dict[str, str] = {
    "backup-rafita.log": "diario",
    "verificar-backups.log": "diario",
    "n8n-drift.log": "diario",
    "radar-ia.log": "diario",
    "smoke.log": "diario",
    "state-of-the-lab.log": "diario",
    "barrido-seguridad.log": "lun",
    "radar-modelos.log": "lun",
    "deps-ia.log": "mar",
    "docker-updates.log": "jue",
    "release-train.log": "vie",
    "eval-rag.log": "dom",
}

CONTENEDORES_CLAVE = [
    "rafita-agent-core",
    "n8n",
    "openshorts-backend",
    "nginx-proxy-manager",
    "portainer",
]

DIA_ES = ["lun", "mar", "mie", "jue", "vie", "sab", "dom"]


def esperado_hoy(frecuencia: str) -> bool:
    hoy = DIA_ES[datetime.now().weekday()]
    if frecuencia == "diario":
        return True
    return hoy == frecuencia


def revisar_cron() -> list[str]:
    problemas: list[str] = []
    hoy = datetime.now().date()
    for log, frecuencia in JOBS_ESPERADOS.items():
        if not esperado_hoy(frecuencia):
            continue
        ruta = LOGS / log
        if not ruta.is_file():
            problemas.append(f"cron: falta el log {log} (¿job eliminado?)")
            continue
        mtime = datetime.fromtimestamp(ruta.stat().st_mtime)
        if mtime.date() != hoy:
            problemas.append(
                f"cron: {log} no se ejecuto hoy (ultima vez {mtime.strftime('%d-%m %H:%M')})"
            )
            continue
        # el job corrio: ¿fallos dentro?
        try:
            contenido = ruta.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        ultima_linea = contenido.strip().splitlines()[-1] if contenido.strip() else ""
        if re.search(r"\bfallos=1\b|Traceback|FALLA|exit code1", ultima_linea):
            problemas.append(f"cron: {log} termino con error — {ultima_linea[:120]}")
    return problemas


def _intervalo_segundos(params: dict) -> int | None:
    """Segundos entre ejecuciones de un scheduleTrigger de n8n."""
    reglas = params.get("rule", {}).get("interval") or params.get("interval", {})
    if isinstance(reglas, dict):
        reglas = [reglas]
    for regla in reglas or []:
        campo = regla.get("field", "")
        if campo == "minutes":
            return int(regla.get("minutesInterval", 0)) * 60
        if campo == "hours":
            return int(regla.get("hoursInterval", 0)) * 3600
        if campo == "days":
            return int(regla.get("daysInterval", 1)) * 86400
        if campo == "weeks":
            return int(regla.get("weeksInterval", 1)) * 7 * 86400
    return None


def revisar_n8n() -> list[str]:
    problemas: list[str] = []
    try:
        api_key = comun.leer_env("N8N_API_KEY")
        if not api_key:
            return ["n8n: sin N8N_API_KEY para comprobar ejecuciones"]
        req_ok, wfs = _n8n_get("/workflows?limit=100", api_key)
        if not req_ok:
            return ["n8n: la API no responde"]

        ahora = time.time()
        for wf in wfs.get("data", []):
            if not wf.get("active"):
                continue
            if not wf["name"].startswith("Rafita"):
                continue
            # localizar el nodo schedule en los JSONs del repo (la API no
            # trae los parametros de los triggers de forma fiable)
            params = _trigger_schedule_local(wf["name"])
            if params is None:
                continue  # webhook manual: sin expectativa de ejecucion
            intervalo = _intervalo_segundos(params)
            # Una llamada POR workflow: el listado global (limit=100) no
            # alcanza las ejecuciones de hoy cuando el inbox mueve cientos
            # de ejecuciones (falsos positivos el08-dic).
            ok_ex, ex = _n8n_get(f"/executions?workflowId={wf['id']}&limit=1", api_key)
            ejecuciones = (ex.get("data") or []) if ok_ex else []
            ultima = (
                ejecuciones[0].get("stoppedAt") or ejecuciones[0].get("startedAt")
                if ejecuciones
                else None
            )
            if not ultima:
                problemas.append(f"n8n: «{wf['name']}» nunca ha ejecutado")
                continue
            ts_ultima = _a_epoch(ultima)
            if ts_ultima is None:
                continue
            if intervalo:
                tolerancia = intervalo * 1.5
                # los DIARIOS a hora fija: comprobar que hoy ya disparo
                # (los semanales se cubren con la tolerancia de intervalo)
                es_diario = intervalo == 86400
                hora_fija = _hora_fija(params) if es_diario else None
                if hora_fija is not None:
                    # El servidor puede estar en UTC y el schedule de n8n en
                    # GENERIC_TIMEZONE (Madrid): la hora fija se construye en
                    # la TZ de n8n y se compara en epoch.
                    from zoneinfo import ZoneInfo

                    tz_n8n = ZoneInfo(os.environ.get("N8N_TZ", "Europe/Madrid"))
                    hoy_d9 = datetime.now(tz_n8n).replace(
                        hour=hora_fija, minute=0, second=0, microsecond=0
                    )
                    if os.environ.get("WATCHDOG_DEBUG"):
                        print(
                            f"  [debug] {wf['name'][:40]} hora_fija={hora_fija} "
                            f"ts_ultima={ts_ultima:.0f} ({datetime.fromtimestamp(ts_ultima)}) "
                            f"hoy_d9={hoy_d9.timestamp():.0f} ({hoy_d9}) "
                            f"diff_h={(ts_ultima - hoy_d9.timestamp()) / 3600:.2f}h",
                            file=sys.stderr,
                        )
                    if ahora > hoy_d9.timestamp() + 3600 and ts_ultima < hoy_d9.timestamp():
                        problemas.append(
                            f"n8n: «{wf['name']}» debio disparar hoy a las "
                            f"{hora_fija:02d}:00 y no lo hizo"
                        )
                    continue
                if ahora - ts_ultima > tolerancia:
                    minutos = int((ahora - ts_ultima) / 60)
                    problemas.append(
                        f"n8n: «{wf['name']}» sin ejecutar hace {minutos} min "
                        f"(intervalo {int(intervalo / 60)} min)"
                    )
    except Exception as e:  # noqa: BLE001
        problemas.append(f"n8n: error de comprobación: {str(e)[:120]}")
    return problemas


def _hora_fija(params: dict) -> int | None:
    reglas = params.get("rule", {}).get("interval") or []
    if isinstance(reglas, dict):
        reglas = [reglas]
    for regla in reglas:
        if regla.get("triggerAtHour") is not None:
            return int(regla["triggerAtHour"])
    return None


def _trigger_schedule_local(nombre: str) -> dict | None:
    """Devuelve los parameters del nodo schedule del workflow (repo local)."""
    flujo = REPO / "n8n" / "workflows"
    for archivo in flujo.glob("*.json"):
        try:
            datos = json.loads(archivo.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if datos.get("name") != nombre:
            continue
        for nodo in datos.get("nodes", []):
            if nodo.get("type") == "n8n-nodes-base.scheduleTrigger":
                return nodo.get("parameters", {})
        return None  # sin nodo schedule = webhook manual
    return None


def _a_epoch(iso: str) -> float | None:
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            # n8n guarda los stoppedAt en UTC SIN offset; tratarlos como
            # hora local desfasaba la comprobacion1h (falsos positivos).
            dt = dt.replace(tzinfo=UTC)
        return dt.timestamp()
    except ValueError:
        return None


def _n8n_get(ruta: str, api_key: str):
    import urllib.error
    import urllib.request

    req = urllib.request.Request(
        "http://192.168.1.121:5678/api/v1" + ruta,
        headers={"X-N8N-API-KEY": api_key},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return True, json.loads(resp.read() or b"{}")
    except (urllib.error.URLError, TimeoutError, ValueError):
        return False, {}


def revisar_docker() -> list[str]:
    problemas: list[str] = []
    for nombre in CONTENEDORES_CLAVE:
        try:
            out = subprocess.run(
                [
                    "docker",
                    "inspect",
                    "-f",
                    "{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}",
                    nombre,
                ],
                capture_output=True,
                text=True,
                timeout=20,
            )
        except (subprocess.SubprocessError, OSError):
            continue
        if out.returncode != 0:
            problemas.append(f"docker: el contenedor {nombre} NO existe")
            continue
        estado, _, salud = out.stdout.strip().partition(" ")
        if estado != "running":
            problemas.append(f"docker: {nombre} esta {estado}")
        elif salud and salud not in ("healthy", ""):
            problemas.append(f"docker: {nombre} health={salud}")
    return problemas


def main() -> int:
    problemas = revisar_cron() + revisar_n8n() + revisar_docker()

    if problemas:
        texto = (
            "🛡️ Watchdog — algo se apagó en silencio:\n\n- "
            + "\n- ".join(problemas)
            + "\n\nRevisa antes de mañana."
        )
        print(texto)
        comun.enviar_aviso(texto)
        return 1

    # Silencio = bien (2026-12): el "verde" era ruido semanal; se queda
    # en el log. Con --verde se puede forzar para comprobar que vive.
    resumen = (
        "🛡️ Watchdog — todo encendido: "
        f"{len(JOBS_ESPERADOS)} jobs de cron al día, n8n disparando, "
        f"{len(CONTENEDORES_CLAVE)} contenedores OK"
    )
    print(resumen)
    if "--verde" in sys.argv:
        comun.enviar_aviso(resumen)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
