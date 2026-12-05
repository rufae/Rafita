#!/usr/bin/env python3
"""Automatizacion 3 — Smoke test: ¿Rafita esta HOY competente? (no solo vivo)

Prueba de verdad: /ready con detalle, chat end-to-end (JWT real +
pipeline completo) y TTS. Avisa por Telegram SOLO si algo falla;
con --ok tambien envia el resumen verde (para verlo en el state).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import comun  # noqa: E402

GATEWAY = os.environ.get("RAFITA_GATEWAY", "http://127.0.0.1:8010")


def _req(metodo: str, url: str, cuerpo=None, headers=None, timeout: int = 120):
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    req = urllib.request.Request(
        url,
        data=datos,
        method=metodo,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    inicio = time.time()

    def _parsear(resp):
        crudo = resp.read() or b""
        if not crudo:
            return {}
        try:
            return json.loads(crudo)
        except (ValueError, UnicodeDecodeError):
            # audio binario (TTS), texto plano, etc.
            return {"_binario": len(crudo), "tipo": resp.headers.get("Content-Type", "")}

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, _parsear(resp), time.time() - inicio
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}"), time.time() - inicio
        except Exception:  # noqa: BLE001
            return e.code, {}, time.time() - inicio
    except Exception as e:  # noqa: BLE001 — timeout, conexion...
        return 0, {"error": f"{type(e).__name__}: {e}"}, time.time() - inicio


def jwt_smoke() -> str:
    """JWT de prueba de vida corta generado DENTRO del contenedor."""
    out = subprocess.run(
        [
            "docker",
            "exec",
            "rafita-agent-core",
            "python3",
            "-c",
            "from src.utils.web_auth import create_token; "
            "print(create_token({'id':1,'email':'smoke','is_admin':True}, ttl_s=300))",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    return out.stdout.strip()


def main() -> int:
    problemas: list[str] = []
    notas: list[str] = []

    # 1) /ready con detalle (token del gateway)
    token_gw = comun.leer_env("WEBHOOK_SECRET")
    status, ready, _ = _req("GET", f"{GATEWAY}/ready", headers={"X-Webhook-Token": token_gw})
    if status != 200 or not ready.get("ready"):
        problemas.append(f"ready={status} ({ready.get('status', '?')})")
    else:
        malos = [
            f"{n}:{c.get('status')}"
            for n, c in (ready.get("checks") or {}).items()
            if c.get("status") != "ok"
        ]
        if malos:
            problemas.append("checks: " + ", ".join(malos))
        else:
            notas.append("ready ✓ (IA, RAG, vault, Telegram)")

    # 2) chat end-to-end: pipeline real con herramientas
    jwt = jwt_smoke()
    if not jwt:
        problemas.append("no pude generar el JWT de prueba")
    else:
        status, cuerpo, tardanza = _req(
            "POST",
            f"{GATEWAY}/api/chat",
            cuerpo={"message": "Responde unicamente con la palabra: hola"},
            headers={"Authorization": "Bearer " + jwt},
            timeout=180,
        )
        respuesta = str(cuerpo.get("reply") or cuerpo.get("detail") or "")[:120]
        if status != 200 or not respuesta or "error" in respuesta.lower():
            problemas.append(f"chat HTTP {status}: {respuesta or '(vacio)'}")
        else:
            notas.append(f"chat ✓ ({tardanza:.1f}s): «{respuesta}»")

    # 3) TTS (token de la pagina de llamadas)
    token_llamada = comun.leer_env("VOICE_CALL_TOKEN")
    if token_llamada:
        status, cuerpo, _ = _req(
            "GET",
            f"{GATEWAY.replace(':8010', ':8001')}/call/test_tts?token={token_llamada}",
            timeout=120,
        )
        if status != 200:
            problemas.append(f"tts HTTP {status}: {cuerpo}")
        else:
            notas.append("tts ✓")
    else:
        problemas.append("VOICE_CALL_TOKEN no esta en el .env")

    if problemas:
        texto = "🚨 Smoke test de Rafita — FALLA\n\n- " + "\n- ".join(problemas)
        if notas:
            texto += "\n\n(ok: " + " · ".join(notas) + ")"
        print(texto)
        comun.enviar_aviso(texto)
        return 1

    resumen = "✅ Rafita OK — " + " · ".join(notas)
    print(resumen)
    if "--ok" in sys.argv:
        comun.enviar_aviso("🧪 " + resumen)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
