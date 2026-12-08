"""Version Python de comun.sh: credenciales de Telegram + aviso.

Los scripts .sh usan comun.sh; los .py, este modulo. Misma logica:
localizar el .env de Rafita y enviar a TELEGRAM_TOKEN/RAFITA_CHAT_ID.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

LAB = Path(__file__).resolve().parent
REPO = LAB.parent.parent


def ruta_env() -> Path | None:
    candidatos = [
        Path(os.environ["RAFITA_ENV"]) if os.environ.get("RAFITA_ENV") else None,
        Path("/home/server/proyectos/rafita/.env"),
        REPO / ".env",
    ]
    for ruta in candidatos:
        if ruta and ruta.is_file():
            return ruta
    return None


def leer_env(clave: str) -> str:
    ruta = ruta_env()
    if not ruta:
        return ""
    for linea in ruta.read_text(encoding="utf-8").splitlines():
        if linea.startswith(clave + "="):
            return linea.split("=", 1)[1].strip().strip("\"'")
    return ""


def credenciales_telegram() -> tuple[str, str]:
    token = leer_env("TELEGRAM_TOKEN")
    chat = leer_env("RAFITA_CHAT_ID") or (leer_env("ADMIN_IDS").split(",")[0].strip())
    return token, chat


def _enviar_directo(texto: str) -> bool:
    token, chat = credenciales_telegram()
    if not token or not chat:
        print("aviso: sin TELEGRAM_TOKEN/RAFITA_CHAT_ID en el .env", flush=True)
        return False
    datos = urllib.parse.urlencode(
        {
            "chat_id": chat,
            "text": texto[:4000],
            "disable_web_page_preview": "true",
        }
    ).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=datos)
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            return json.loads(resp.read()).get("ok", False)
    except (urllib.error.URLError, TimeoutError) as e:
        print(f"aviso: fallo al enviar ({e})", flush=True)
        return False


def enviar_aviso(texto: str) -> bool:
    """Punto unico de envio: criticos directo; de noche o en ráfaga, al
    buffer (automatizaciones1 y5: modo noche + agrupador)."""
    try:
        import avisos

        return avisos.enviar_o_buffer(texto, _enviar_directo)
    except ImportError:
        return _enviar_directo(texto)
