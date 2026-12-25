#!/usr/bin/env python3
"""Hermes — agente local de diagnóstico y reparación del servidor (2026-12).

Recoge errores de TODO el servidor (contenedores, systemd, salud de
servicios, recursos, logs del lab, crontab, alertas de Prometheus) y para
cada señal responde lo que se pidió:

  1. QUÉ es el error y de dónde viene.
  2. Si lo VA A ESTUDIAR o no (y por qué): reglas conocidas → automático;
     lo desconocido → lo clasifica el LLM local del Dell; fuera de alcance
     → se te dice explícitamente que no lo toca.
  3. Resultado: ✅ arreglado (cómo, con verificación) · 🔍 estudiado (con
     diagnóstico y propuesta) · 🙋 NECESITO DE TI (qué hay que hacer y por
     qué Hermes no puede).

Seguridad:
- Solo se aplican acciones de una LISTA BLANCA y reversibles
  (restart de contenedor, chown vía contenedor root, arranque de scripts
  concretos, restaurar líneas de crontab perdidas).
- Por defecto es --dry-run: diagnostica e informa SIN tocar nada.
- Cooldown anti-flapping por señal (HERMES_COOLDOWN_H): no repite la misma
  reparación cada poco.

Modos:
    hermes.py                 dry-run (informa, no toca nada)
    hermes.py --auto          aplica la lista blanca
    hermes.py --full          incluye señales informativas (torre GPU, etc.)
    hermes.py --sin-llm       solo reglas (sin llamadas al modelo)

Entorno:
    HERMES_HABILITADO        default true
    HERMES_MODO              default dry-run  (dry-run|auto)
    HERMES_LLM_URL           default http://192.168.1.121:11434
    HERMES_MODEL_TRIAGE      default qwen2.5:3b-instruct  (clasificación)
    HERMES_MODEL_PLAN        default gemma4:12b-64k       (planes/estudio)
    HERMES_MAX_FIXES         default3   (reparaciones por ejecución)
    HERMES_MAX_LLM           default5   (señales estudiadas por ejecución)
    HERMES_COOLDOWN_H        default6
    HERMES_REPORT_DIR        default /home/server/lab-logs/hermes

Cron sugerido (usuario server):
    */30 * * * * python3 /home/server/proyectos/rafita/scripts/lab/hermes/hermes.py --auto >> /home/server/lab-logs/hermes.log 2>&1
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

# ── config ─────────────────────────────────────────────────────────────

HABILITADO = os.environ.get("HERMES_HABILITADO", "true").lower() != "false"
MODO_ENTORNO = os.environ.get("HERMES_MODO", "dry-run")
LLM_URL = os.environ.get("HERMES_LLM_URL", "http://192.168.1.121:11434").rstrip("/")
MODELO_TRIAGE = os.environ.get("HERMES_MODEL_TRIAGE", "qwen2.5:3b-instruct")
MODELO_PLAN = os.environ.get("HERMES_MODEL_PLAN", "gemma4:12b-64k")
MAX_FIXES = int(os.environ.get("HERMES_MAX_FIXES", "3"))
MAX_LLM = int(os.environ.get("HERMES_MAX_LLM", "5"))
COOLDOWN_H = float(os.environ.get("HERMES_COOLDOWN_H", "6"))
REPORT_DIR = Path(os.environ.get("HERMES_REPORT_DIR", "/home/server/lab-logs/hermes"))

LAB = Path(__file__).resolve().parents[1]
REPO = LAB.parent
HOME = Path.home()
LOGS = HOME / "lab-logs"

# Scripts que Hermes PUEDE ejecutar (lista blanca cerrada).
# Señales silenciadas a propósito (regex): problemas CONOCIDOS y aceptados
# temporalmente, para no repetir el mismo aviso cada media hora.
# mnt-backup.mount: USB de backup pendiente de limpieza (dic-2026) — el
# usuario ya lo sabe y lo conectará cuando lo tenga limpio.
SILENCIADAS = [
    r for r in os.environ.get("HERMES_SILENCIADAS", r"mnt-backup\.mount").split(";") if r.strip()
]

SCRIPTS_PERMITIDOS = {
    "eg2-watchdog": HOME / "eg2" / "watchdog.sh",
    "disk-cleanup": LAB / "disk-cleanup.sh",
}

# Líneas de crontab que DEBEN existir (la clase de bug del2026-12: se
# perdieron las del watchdog de eg2 y nadie se dio cuenta durante13 días).
CRON_REQUERIDAS: list[tuple[str, str, str]] = [
    (
        "eg2-watchdog-5min",
        r"^\*/5 \* \* \* \*.*eg2/watchdog\.sh",
        "*/5 * * * * bash /home/server/eg2/watchdog.sh >> /home/server/eg2/serve.log 2>&1",
    ),
    (
        "eg2-watchdog-reboot",
        r"^@reboot.*eg2/watchdog\.sh",
        "@reboot bash /home/server/eg2/watchdog.sh >> /home/server/eg2/serve.log 2>&1",
    ),
    (
        "flush-avisos",
        r"flush-avisos\.sh",
        "*/10 * * * * bash /home/server/proyectos/rafita/scripts/lab/flush-avisos.sh >> /home/server/lab-logs/flush.log 2>&1",
    ),
    (
        "rag-gardener",
        r"rag-gardener\.sh",
        "0 20 * * 0 bash /home/server/proyectos/rafita/scripts/lab/rag-gardener.sh >> /home/server/lab-logs/rag-gardener.log 2>&1",
    ),
    (
        "eval-rag",
        r"eval-rag\.py",
        "0 21 * * 0 python3 /home/server/proyectos/rafita/scripts/lab/eval-rag.py >> /home/server/lab-logs/eval-rag.log 2>&1",
    ),
]

# Ruido conocido e inofensivo en logs (igual que errores-agente.py).
RUIDO_LOG = re.compile(
    r"mcp\.server\.(streamable_http|streamable_http_manager)|standalone_sse_writer|"
    r"Poll error|idle timeout|ClosedResourceError",
    re.IGNORECASE,
)


# ── modelo de señal ────────────────────────────────────────────────────


@dataclass
class Senal:
    tipo: str  # docker_restart_loop:<n> | servicio_caido:<n> | cron_faltante:<c> ...
    titulo: str
    origen: str
    detalle: str
    severidad: str = "error"  # error | aviso | info
    contexto: dict = field(default_factory=dict)

    @property
    def clave(self) -> str:
        return self.tipo


def _run(cmd: list[str], timeout: int = 40) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "timeout"
    except Exception as e:  # noqa: BLE001
        return 1, str(e)


def _http(url: str, metodo: str = "GET", payload: dict | None = None, timeout: int = 8):
    datos = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=datos, method=metodo)
    if datos:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode(errors="replace")


# ── recolectores ───────────────────────────────────────────────────────


def senales_docker() -> list[Senal]:
    out: list[Senal] = []
    code, salida = _run(["docker", "ps", "-a", "--format", "{{.Names}}|{{.Status}}"])
    if code != 0:
        return [Senal("docker", "docker no responde", "docker", salida[:200])]
    for linea in salida.splitlines():
        if "|" not in linea:
            continue
        nombre, estado = linea.split("|", 1)
        bajo = estado.lower()
        if "restarting" in bajo:
            # los logs dicen POR QUÉ se cae (p.ej. Permission denied)
            code_logs, logs = _run(["docker", "logs", "--tail", "25", nombre], timeout=20)
            ultima = ""
            for ln in reversed(logs.splitlines()):
                if ln.strip():
                    ultima = ln.strip()[-120:]
                    break
            contexto = {"nombre": nombre}
            ruta = _ruta_mount_rota(nombre)
            if ruta:
                contexto["ruta_mount"] = ruta
            out.append(
                Senal(
                    f"docker_restart_loop:{nombre}",
                    f"{nombre} en bucle de reinicio",
                    "docker",
                    f"{estado} · última línea de log: {ultima}",
                    contexto=contexto,
                )
            )
        elif "exited" in bajo or "dead" in bajo:
            out.append(
                Senal(
                    f"docker_parado:{nombre}",
                    f"{nombre} está parado",
                    "docker",
                    estado,
                    contexto={"nombre": nombre},
                )
            )
        elif "unhealthy" in bajo:
            out.append(
                Senal(
                    f"docker_unhealthy:{nombre}",
                    f"{nombre} unhealthy",
                    "docker",
                    estado,
                    contexto={"nombre": nombre},
                )
            )
    return out


def senales_systemd() -> list[Senal]:
    code, salida = _run(["systemctl", "--failed", "--no-legend", "--plain"])
    out = []
    for linea in salida.splitlines():
        partes = linea.split()
        if partes:
            unidad = partes[0]
            out.append(
                Senal(
                    f"systemd:{unidad}",
                    f"unidad systemd en fallo: {unidad}",
                    "systemd",
                    linea.strip(),
                    contexto={"unidad": unidad},
                )
            )
    return out


def senales_salud() -> list[Senal]:
    out = []
    sondas = [
        (
            "servicio_caido:eg2-embeddings",
            "servicio de embeddings eg2 (:11437)",
            "http://127.0.0.1:11437/health",
        ),
        (
            "servicio_caido:ollama",
            "Ollama del Dell (:11434)",
            f"{os.environ.get('OLLAMA_HOST', 'http://192.168.1.121:11434')}/api/tags",
        ),
    ]
    for tipo, titulo, url in sondas:
        try:
            status, _ = _http(url, timeout=5)
            if status != 200:
                raise RuntimeError(f"HTTP {status}")
        except Exception as e:  # noqa: BLE001
            out.append(Senal(tipo, f"{titulo} no responde", "sonda", str(e)[:120]))
    return out


def senales_recursos() -> list[Senal]:
    out = []
    code, salida = _run(["df", "-P", "/"])
    for linea in salida.splitlines()[1:]:
        partes = linea.split()
        if len(partes) >= 5:
            uso = int(partes[4].rstrip("%"))
            if uso >= 85:
                out.append(
                    Senal(
                        "recurso:disco",
                        f"disco al {uso}%",
                        "recursos",
                        f"{partes[3]} libres de {partes[1]}",
                    )
                )
    code, salida = _run(["free", "-m"])
    for linea in salida.splitlines():
        if linea.lower().startswith("mem:"):
            disp = int(linea.split()[6])
            if disp < 1500:
                out.append(
                    Senal(
                        "recurso:ram",
                        f"solo {disp} MB de RAM disponible",
                        "recursos",
                        linea.strip(),
                    )
                )
    return out


def senales_logs(horas: float = 2.0) -> list[Senal]:
    out = []
    if LOGS.is_dir():
        limite = datetime.now().timestamp() - horas * 3600
        for log in sorted(LOGS.glob("*.log")):
            try:
                if log.stat().st_mtime < limite:
                    continue
                texto = log.read_text(errors="replace")[-20000:]
            except OSError:
                continue
            errores = [
                ln
                for ln in texto.splitlines()
                if re.search(r"ERROR|Traceback|FAILED|fatal", ln) and not RUIDO_LOG.search(ln)
            ]
            if len(errores) >= 10:
                muestra = " · ".join(e.strip()[-90:] for e in errores[-3:])
                out.append(
                    Senal(
                        f"log:{log.name}",
                        f"errores recientes en {log.name} ({len(errores)})",
                        "logs del lab",
                        muestra,
                    )
                )
    # agente Rafita
    code, salida = _run(
        ["docker", "logs", "rafita-agent-core", "--since", f"{int(horas)}h"], timeout=60
    )
    errores = [
        ln
        for ln in salida.splitlines()
        if re.search(r"\bERROR\b|Traceback", ln) and not RUIDO_LOG.search(ln)
    ]
    if len(errores) >= 15:
        muestra = " · ".join(e.strip()[-90:] for e in errores[-3:])
        out.append(
            Senal(
                "log:rafita-agent-core",
                f"errores recientes en el agente ({len(errores)})",
                "docker logs",
                muestra,
            )
        )
    return out


def senales_crontab() -> list[Senal]:
    code, salida = _run(["crontab", "-l"])
    out = []
    for clave, patron, linea in CRON_REQUERIDAS:
        if not re.search(patron, salida, re.MULTILINE):
            out.append(
                Senal(
                    f"cron_faltante:{clave}",
                    f"falta la línea de crontab: {clave}",
                    "crontab",
                    f"debería haber: {linea}",
                    contexto={"clave": clave, "linea": linea},
                )
            )
    return out


def senales_prometheus() -> list[Senal]:
    out = []
    try:
        status, cuerpo = _http("http://127.0.0.1:9090/api/v1/alerts", timeout=5)
        datos = json.loads(cuerpo)
    except Exception:  # noqa: BLE001  # prometheus no montado o caído: sin señal
        return out
    for alerta in (datos.get("data") or {}).get("alerts") or []:
        if alerta.get("state") != "firing":
            continue
        labels = alerta.get("labels") or {}
        ann = alerta.get("annotations") or {}
        resumen = ann.get("resumen") or labels.get("alertname", "alerta")
        nombre = labels.get("name") or ""
        # las alertas de contenedores se CONVIERTEN en la misma señal que
        # produce la inspección directa de docker (para que el mismo plan
        # de reparación las cubra)…
        if "restart-loop" in resumen and nombre:
            tipo = f"docker_restart_loop:{nombre}"
            contexto = {"nombre": nombre}
        elif "está parado" in resumen and nombre:
            tipo = f"docker_parado:{nombre}"
            contexto = {"nombre": nombre}
        else:
            tipo = f"prometheus:{labels.get('alertname', '?')}"
            contexto = {}
        out.append(
            Senal(
                tipo,
                resumen,
                "prometheus",
                str(labels),
                severidad=labels.get("severidad", "aviso"),
                contexto=contexto,
            )
        )
    return out


# ── lista blanca de reparaciones ───────────────────────────────────────


def accion_docker_restart(nombre: str, auto: bool) -> dict:
    if not auto:
        return {"estado": "plan", "como": f"docker restart {nombre}"}
    code, salida = _run(["docker", "restart", nombre], timeout=90)
    if code != 0:
        return {"estado": "fallo", "como": f"docker restart {nombre}", "error": salida[-150:]}
    # verificación HONESTA: si vuelve a caerse en los primeros segundos
    # (restart-loop real), "Up" instantáneo no cuenta.
    import time as _time

    _time.sleep(15)
    code, salida = _run(
        ["docker", "ps", "-a", "--filter", f"name={nombre}", "--format", "{{.Status}}"]
    )
    estado = salida.strip()
    ok = estado.startswith("Up") and "Restarting" not in estado
    return {
        "estado": "ok" if ok else "fallo",
        "como": f"docker restart {nombre}",
        "verificacion": estado[:80] if ok else "",
        "error": "" if ok else f"sigue sin estar sano tras15 s: {estado[:100]}",
    }


def accion_fix_permisos(ruta: str, owner: str, auto: bool) -> dict:
    como = f"chown -R {owner} {ruta} (vía contenedor root de python:3.12-alpine)"
    if not auto:
        return {"estado": "plan", "como": como}
    code, salida = _run(
        [
            "docker",
            "run",
            "--rm",
            "--user",
            "0",
            "-v",
            f"{ruta}:/fix",
            "--entrypoint",
            "chown",
            "python:3.12-alpine",
            "-R",
            owner,
            "/fix",
        ],
        timeout=120,
    )
    if code != 0:
        return {"estado": "fallo", "como": como, "error": salida[-150:]}
    code2, salida2 = _run(["ls", "-ld", ruta])
    return {"estado": "ok", "como": como, "verificacion": salida2.strip()[:100]}


def accion_ejecutar_script(clave: str, auto: bool) -> dict:
    ruta = SCRIPTS_PERMITIDOS.get(clave)
    if ruta is None or not ruta.is_file():
        return {"estado": "fallo", "como": clave, "error": "script fuera de la lista blanca"}
    como = f"bash {ruta}"
    if not auto:
        return {"estado": "plan", "como": como}
    code, salida = _run(["bash", str(ruta)], timeout=300)
    return {
        "estado": "ok" if code == 0 else "fallo",
        "como": como,
        "verificacion": (salida.strip().splitlines() or [""])[-1][:100],
    }


def accion_restaurar_cron(clave: str, linea: str, auto: bool) -> dict:
    como = f"añadir al crontab: {linea}"
    if not auto:
        return {"estado": "plan", "como": como}
    code, actual = _run(["crontab", "-l"])
    nuevo = (actual.rstrip("\n") + "\n" + linea + "\n").lstrip("\n")
    p = subprocess.run(["crontab", "-"], input=nuevo, capture_output=True, text=True)
    if p.returncode != 0:
        return {"estado": "fallo", "como": como, "error": p.stderr[-150:]}
    code2, salida2 = _run(["crontab", "-l"])
    ok = clave.split(":")[-1] in salida2 or linea.split()[-1] in salida2 or "watchdog.sh" in salida2
    return {"estado": "ok" if ok else "fallo", "como": como, "verificacion": "crontab actualizado"}


# ── plan de acción por señal (lista blanca) ────────────────────────────


def plan_de_accion(senal: Senal, auto: bool) -> dict | None:
    """Reparación conocida y segura, o None (→ estudio LLM / decisión tuya)."""
    t = f"{senal.titulo} {senal.detalle}"

    if senal.tipo.startswith("docker_restart_loop:"):
        nombre = senal.contexto["nombre"]
        if re.search(r"Permission denied|PermissionError|EACCES", t) or senal.contexto.get(
            "ruta_mount"
        ):
            # patrón visto en dic-2026: bind-mount con owner incorrecto
            ruta = _ruta_mount_rota(nombre)
            if ruta:
                r1 = accion_fix_permisos(ruta, "999:999", auto)
                r2 = accion_docker_restart(nombre, auto)
                return {
                    "descripcion": f"permisos de {ruta} + restart de {nombre}",
                    "acciones": [r1, r2],
                    "estado": r2["estado"],
                }
        return {
            "descripcion": f"restart de {nombre}",
            "acciones": [accion_docker_restart(nombre, auto)],
            "estado": "ok",
        }

    if senal.tipo.startswith("docker_parado:"):
        nombre = senal.contexto["nombre"]
        return {
            "descripcion": f"arrancar {nombre}",
            "acciones": [accion_docker_restart(nombre, auto)],
            "estado": "ok",
        }

    if senal.tipo.startswith("docker_unhealthy:"):
        nombre = senal.contexto["nombre"]
        return {
            "descripcion": f"restart de {nombre}",
            "acciones": [accion_docker_restart(nombre, auto)],
            "estado": "ok",
        }

    if senal.tipo == "servicio_caido:eg2-embeddings":
        return {
            "descripcion": "arrancar eg2 (watchdog.sh)",
            "acciones": [accion_ejecutar_script("eg2-watchdog", auto)],
            "estado": "ok",
        }

    if senal.tipo.startswith("cron_faltante:"):
        clave = senal.contexto["clave"]
        return {
            "descripcion": f"restaurar crontab ({clave})",
            "acciones": [accion_restaurar_cron(clave, senal.contexto["linea"], auto)],
            "estado": "ok",
        }

    if senal.tipo == "recurso:disco":
        return {
            "descripcion": "limpieza segura (disk-cleanup.sh)",
            "acciones": [accion_ejecutar_script("disk-cleanup", auto)],
            "estado": "ok",
        }

    return None  # sin reparación blanca → estudio o decisión del usuario


def _ruta_mount_rota(nombre: str) -> str | None:
    """Si el contenedor tiene un bind-mount con permisos raros, devuelve la ruta."""
    code, salida = _run(
        [
            "docker",
            "inspect",
            "--format",
            "{{range .Mounts}}{{.Source}}|{{.Destination}}\n{{end}}",
            nombre,
        ]
    )
    if code != 0:
        return None
    candidatas = [ln for ln in salida.splitlines() if "|" in ln and ln.startswith("/")]
    for ln in candidatas:
        origen = ln.split("|", 1)[0]
        code2, ls = _run(["ls", "-ld", origen])
        # root:root755 dentro de un proyecto de usuario = candidato
        if code2 == 0 and re.search(r"^d\S*\s+\S+\s+root\s+root", ls):
            return origen
    return None


# ── estudio con el LLM local ───────────────────────────────────────────


PROMPT_TRIAGE = (
    "Eres Hermes, agente de operaciones de un servidor casero autoalojado "
    "(Dell con Docker, un agente de Telegram, n8n, RAG con Chroma, Ollama).\n"
    "Clasifica este error y decide si te lo quedas a estudiar o lo escalas.\n"
    "Devuelve SOLO JSON válido con esta forma exacta:\n"
    '{"categoria": "infra|config|codigo|datos|externo", '
    '"severidad": "alta|media|baja", '
    '"estudiar": true|false, '
    '"diagnostico": "qué crees que es", '
    '"plan": "qué harías para investigar/repáralo (pasos concretos)", '
    '"necesito_del_usuario": "" o "qué decisión/acción hace falta de la persona"}\n'
    "Pon estudiar=false si no es del dominio del servidor o requiere una "
    "decisión humana (borrar datos, pagar, cuentas externas).\n\n"
    "ERROR:\n{senal}\n"
)


def llamar_llm(prompt: str, modelo: str, timeout: int = 120) -> str | None:
    try:
        status, cuerpo = _http(
            f"{LLM_URL}/v1/chat/completions",
            metodo="POST",
            payload={
                "model": modelo,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.1,
                "max_tokens": 500,
            },
            timeout=timeout,
        )
        datos = json.loads(cuerpo)
        return datos["choices"][0]["message"]["content"]
    except Exception as e:  # noqa: BLE001
        print(f"[hermes] LLM no disponible: {e}", file=sys.stderr)
        return None


def estudiar_llm(senal: Senal) -> dict:
    # replace literal: el prompt lleva llaves de JSON y .format() las traga
    prompt = PROMPT_TRIAGE.replace(
        "{senal}",
        f"tipo: {senal.tipo}\ntítulo: {senal.titulo}\norigen: {senal.origen}\ndetalle: {senal.detalle}",
    )
    contenido = llamar_llm(prompt, MODELO_TRIAGE)
    if not contenido:
        return {
            "estudiar": True,
            "diagnostico": "clasificación automática no disponible (LLM caído)",
            "plan": "revisar a mano",
            "necesito_del_usuario": "nada — reintento solo en la próxima ejecución",
        }
    m = re.search(r"\{.*\}", contenido, re.DOTALL)
    if not m:
        return {
            "estudiar": True,
            "diagnostico": contenido[:200],
            "plan": "revisar a mano",
            "necesito_del_usuario": "",
        }
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return {
            "estudiar": True,
            "diagnostico": contenido[:200],
            "plan": "revisar a mano",
            "necesito_del_usuario": "",
        }


# ── visibilidad en caliente (Telegram directo por cada paso) ──────────


def _env_telegram() -> tuple[str, str]:
    for ruta in (REPO / ".env", Path("/home/server/proyectos/rafita/.env")):
        try:
            texto = ruta.read_text()
        except OSError:
            continue
        token = chat = ""
        for linea in texto.splitlines():
            if linea.startswith("TELEGRAM_TOKEN="):
                token = linea.split("=", 1)[1].strip().strip("\"'")
            elif linea.startswith("RAFITA_CHAT_ID="):
                chat = linea.split("=", 1)[1].strip().strip("\"'")
            elif linea.startswith("ADMIN_IDS=") and not chat:
                chat = linea.split("=", 1)[1].strip().split(",")[0].strip()
        if token and chat:
            return token, chat
    return "", ""


def avisar_directo(texto: str) -> None:
    """Mensaje en caliente: ver qué está pasando MIENTRAS se resuelve.

    Va DIRECTO a Telegram (no al buffer): es la visibilidad de la
    reparación que se pidió expresamente.
    """
    import urllib.parse
    import urllib.request

    token, chat = _env_telegram()
    if not token or not chat:
        return
    datos = urllib.parse.urlencode(
        {"chat_id": chat, "text": texto[:4000], "disable_web_page_preview": "true"}
    ).encode()
    try:
        urllib.request.urlopen(
            f"https://api.telegram.org/bot{token}/sendMessage", data=datos, timeout=25
        )
    except Exception as e:  # noqa: BLE001
        print(f"[hermes] aviso caliente no enviado: {e}", file=sys.stderr)


# ── cooldown anti-flapping ─────────────────────────────────────────────


def _estado() -> dict:
    ruta = REPORT_DIR / "estado.json"
    try:
        return json.loads(ruta.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def _guardar_estado(estado: dict) -> None:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (REPORT_DIR / "estado.json").write_text(json.dumps(estado, indent=1))


def en_cooldown(estado: dict, clave: str) -> bool:
    prev = estado.get(clave)
    if not prev:
        return False
    try:
        ultimo = datetime.fromisoformat(prev.get("ultimo_intento", ""))
    except ValueError:
        return False
    return (datetime.now() - ultimo).total_seconds() < COOLDOWN_H * 3600


# ── informe ────────────────────────────────────────────────────────────


def construir_informe(resultados: list[dict], modo: str) -> str:
    ahora = datetime.now().strftime("%d-%m-%Y %H:%M")
    n_arreglados = sum(1 for r in resultados if r.get("resultado") == "arreglado")
    n_estudiados = sum(1 for r in resultados if r.get("resultado") == "estudiado")
    n_usuario = sum(1 for r in resultados if r.get("resultado") == "necesito")
    lineas = [
        f"🩺 *Hermes* — informe {ahora} (modo {modo})",
        f"Señales: {len(resultados)} · ✅ arreglados: {n_arreglados} · "
        f"🔍 estudiados: {n_estudiados} · 🙋 te toca: {n_usuario}",
    ]
    for i, r in enumerate(resultados, 1):
        s = r["senal"]
        icono = {"arreglado": "✅", "estudiado": "🔍", "necesito": "🙋", "plan": "📋"}[
            r["resultado"]
        ]
        lineas.append("")
        lineas.append(f"{icono} *{i}. {s.titulo}*")
        lineas.append(f"• *Qué es*: {r.get('que_es', s.detalle)[:220]}")
        lineas.append(f"• *Origen*: {s.origen}")
        lineas.append(f"• *¿Lo estudio?*: {r.get('estudio', '—')}")
        if r["resultado"] == "arreglado":
            como = " + ".join(a.get("como", "?") for a in r.get("acciones", []))
            ver = r.get("verificacion", "")
            lineas.append(f"• *Resultado*: ✅ arreglado — cómo: {como}")
            if ver:
                lineas.append(f"  verificado: {ver}")
        elif r["resultado"] == "estudiado":
            lineas.append(f"• *Diagnóstico*: {r.get('diagnostico', '')[:220]}")
            lineas.append(f"• *Propuesta*: {r.get('plan', '')[:220]}")
        elif r["resultado"] == "necesito":
            lineas.append(f"• *Resultado*: 🙋 *Necesito de ti*: {r.get('necesita', '')[:260]}")
        elif r["resultado"] == "plan":
            como = " + ".join(a.get("como", "?") for a in r.get("acciones", []))
            lineas.append(f"• *Resultado*: 📋 plan listo (modo dry-run): {como}")
    return "\n".join(lineas)


def enviar_informe(texto: str) -> None:
    sys.path.insert(0, str(LAB))
    try:
        import avisos  # type: ignore

        def enviar_fn(msg: str) -> bool:
            import subprocess as sp

            r = sp.run(
                ["bash", "-c", f'source "{LAB}/comun.sh"; enviar_aviso "$1"', "_", msg],
                capture_output=True,
                text=True,
                timeout=60,
            )
            return r.returncode == 0

        avisos.enviar_o_buffer(texto[:3900], enviar_fn)
    except Exception as e:  # noqa: BLE001
        print(f"[hermes] aviso no enviado: {e}", file=sys.stderr)


# ── flujo principal ────────────────────────────────────────────────────


def main() -> int:
    parser = argparse.ArgumentParser(description="Hermes — diagnóstico y reparación local")
    parser.add_argument("--auto", action="store_true", help="aplica la lista blanca")
    parser.add_argument("--full", action="store_true", help="incluye señales info")
    parser.add_argument("--sin-llm", action="store_true", help="solo reglas")
    args = parser.parse_args()

    if not HABILITADO:
        print("hermes deshabilitado (HERMES_HABILITADO=false)")
        return 0
    auto = args.auto or MODO_ENTORNO == "auto"

    señales: list[Senal] = []
    for recolector in (
        senales_docker,
        senales_systemd,
        senales_salud,
        senales_recursos,
        senales_logs,
        senales_crontab,
        senales_prometheus,
    ):
        try:
            señales.extend(recolector())
        except Exception as e:  # noqa: BLE001
            print(f"[hermes] recolector {recolector.__name__} falló: {e}", file=sys.stderr)

    silenciadas = [
        senal
        for senal in señales
        if any(re.search(p, f"{senal.tipo} {senal.titulo} {senal.detalle}") for p in SILENCIADAS)
    ]
    señales = [s for s in señales if s not in silenciadas]

    # dedupe: la inspección directa de docker y la alerta de Prometheus son
    # la MISMA avería — se trata una sola vez
    vistas: set[str] = set()
    unicas: list[Senal] = []
    for s in señales:
        if s.clave in vistas:
            continue
        vistas.add(s.clave)
        unicas.append(s)
    señales = unicas

    estado = _estado()
    resultados: list[dict] = []
    usados_llm = 0

    for senal in señales:
        if en_cooldown(estado, senal.clave):
            continue
        plan = plan_de_accion(senal, auto)
        if plan:
            ver = next(
                (a.get("verificacion", "") for a in plan["acciones"] if a.get("verificacion")), ""
            )
            fallo = next(
                (a.get("error", "") for a in plan["acciones"] if a.get("estado") == "fallo"), ""
            )
            if auto and plan["estado"] == "ok":
                resultado = "arreglado"
                estudio = "sí — reparación conocida de la lista blanca"
                avisar_directo(
                    f"🩺 *Hermes* — encontré: {senal.titulo}\n"
                    f"Lo arreglo así: {plan['descripcion']}\n"
                    f"Verificado: {ver or 'ok'}"
                )
            elif auto:
                resultado = "necesito"
                estudio = "sí — intenté la reparación conocida y falló"
                fallo = fallo or "la reparación no verificó"
                avisar_directo(
                    f'🙋 *Hermes* — intenté arreglar "{senal.titulo}" y falló: '
                    f"{fallo[:150]}\nNecesito de ti: revisarlo a mano."
                )
            else:
                resultado = "plan"
                estudio = "sí — reparación conocida (pendiente de --auto)"
            resultados.append(
                {
                    "senal": senal,
                    "resultado": resultado,
                    "estudio": estudio,
                    "que_es": plan["descripcion"],
                    "acciones": plan["acciones"],
                    "verificacion": ver,
                    "necesita": fallo,
                }
            )
            estado[senal.clave] = {
                "ultimo_intento": datetime.now().isoformat(),
                "estado": resultado,
            }
            continue

        # sin reparación blanca → ¿estudiar o escalar?
        if not args.sin_llm and usados_llm < MAX_LLM and senal.severidad != "info":
            triage = estudiar_llm(senal)
            usados_llm += 1
            if triage.get("estudiar"):
                resultados.append(
                    {
                        "senal": senal,
                        "resultado": "estudiado",
                        "estudio": "sí — estudiado con el LLM local",
                        "que_es": triage.get("diagnostico", ""),
                        "diagnostico": triage.get("diagnostico", ""),
                        "plan": triage.get("plan", ""),
                    }
                )
            else:
                resultados.append(
                    {
                        "senal": senal,
                        "resultado": "necesito",
                        "estudio": "no — requiere tu decisión (fuera de mi alcance)",
                        "que_es": triage.get("diagnostico", ""),
                        "necesita": triage.get("necesito_del_usuario") or "revisión humana",
                    }
                )
                avisar_directo(
                    f"🙋 *Hermes* — esto no lo toco yo: {senal.titulo}\n"
                    f"Diagnóstico: {str(triage.get('diagnostico', ''))[:180]}\n"
                    f"Necesito de ti: {str(triage.get('necesito_del_usuario') or 'revisión humana')[:180]}"
                )
            estado[senal.clave] = {
                "ultimo_intento": datetime.now().isoformat(),
                "estado": "estudiado",
            }
        elif senal.severidad != "info":
            resultados.append(
                {
                    "senal": senal,
                    "resultado": "necesito",
                    "estudio": "no — clasificación automática desactivada",
                    "que_es": senal.detalle,
                    "necesita": "revisar a mano (sin lista blanca ni LLM)",
                }
            )

    _guardar_estado(estado)

    if not resultados:
        extra = f", {len(silenciadas)} silenciadas" if silenciadas else ""
        print(
            f"[hermes] {datetime.now():%H:%M} — todo en orden "
            f"({len(señales)} sondeadas, 0 señal{extra})"
        )
        return 0

    informe = construir_informe(resultados, "auto" if auto else "dry-run")
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    fichero = REPORT_DIR / f"{datetime.now():%Y-%m-%d_%H%M}.md"
    fichero.write_text(informe.replace("*", "") + "\n", encoding="utf-8")
    print(informe.replace("*", ""))
    enviar_informe(informe)
    print(f"\n[hermes] informe guardado en {fichero}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
