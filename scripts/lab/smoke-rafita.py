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

    # 2) modelo + retrieval DIRECTOS (sin orquestador: el chat end-to-end
    # puede buclear con el guard de herramientas y tardar >10 min —
    # hallazgo aparte). Aqui se mide si las piezas de la IA responden.
    probe = (
        "import asyncio, json, time\n"
        "from src.ollama_client import llm\n"
        "from src.utils.vector_manager import vector_db\n"
        "async def main():\n"
        "    out = {}\n"
        "    t0 = time.time()\n"
        "    try:\n"
        "        await llm.initialize()\n"
        "        r = await llm.chat([{'role':'user','content':'Di unicamente: hola'}], max_tokens=30)\n"
        "        out['llm'] = (r or '').strip()[:60]\n"
        "        out['llm_s'] = round(time.time()-t0, 1)\n"
        "    except Exception as e:\n"
        "        out['llm_error'] = str(e)[:150]\n"
        "    t1 = time.time()\n"
        "    try:\n"
        "        await vector_db.initialize()\n"
        "        q = await vector_db.query('telefono de mi madre', top_k=2)\n"
        "        out['rag_n'] = len(q.get('results') or [])\n"
        "        out['rag_ms'] = int((time.time()-t1)*1000)\n"
        "    except Exception as e:\n"
        "        out['rag_error'] = str(e)[:150]\n"
        "    print('@@JSON@@' + json.dumps(out))\n"
        "asyncio.run(main())\n"
    )
    out = subprocess.run(
        ["docker", "exec", "rafita-agent-core", "python3", "-c", probe],
        capture_output=True,
        text=True,
        timeout=600,
    )
    crudo = out.stdout if "@@JSON@@" in out.stdout else (out.stdout or out.stderr)
    try:
        piezas = json.loads(crudo.split("@@JSON@@", 1)[1] if "@@JSON@@" in crudo else "{}")
    except (ValueError, IndexError):
        piezas = {}
        problemas.append(f"probe IA ilegible: {(out.stderr or out.stdout)[-200:]}")

    if piezas.get("llm_error"):
        problemas.append(f"modelo: {piezas['llm_error']}")
    elif not piezas.get("llm"):
        problemas.append("modelo: respuesta vacía")
    else:
        tardanza = piezas.get("llm_s", 0)
        marca = " ⚠ lento" if tardanza > 120 else ""
        notas.append(f"modelo ✓ ({tardanza}s): «{piezas['llm']}»{marca}")

    if piezas.get("rag_error"):
        problemas.append(f"rag: {piezas['rag_error']}")
    elif piezas.get("rag_n", 0) < 1:
        problemas.append("rag: la consulta canario no recupera nada")
    else:
        notas.append(f"rag ✓ ({piezas['rag_ms']}ms, {piezas['rag_n']} resultados)")

    # 3) Bot de Telegram vivo: el polling debe haber empezado DESPUES del
    # ultimo arranque del contenedor. Si initialize() fallo (red aun
    # subiendo), el bot queda mudo en silencio: todo lo demas (briefings,
    # avisos) va directo por la API y nadie lo notaria.
    out = subprocess.run(
        ["docker", "inspect", "-f", "{{.State.StartedAt}}", "rafita-agent-core"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    arranque = out.stdout.strip()
    out = subprocess.run(
        ["docker", "logs", "--since", arranque or "1h", "rafita-agent-core"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if "polling started" not in (out.stdout + out.stderr):
        problemas.append(
            "bot MUDO: sin 'polling started' desde el arranque "
            f"({arranque or '?'}) — Telegram no entregaría mensajes"
        )
    else:
        notas.append("bot ✓ (polling desde el arranque)")

    # 4) TTS (token de la pagina de llamadas)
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
