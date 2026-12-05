#!/usr/bin/env python3
"""Automatizacion 1 — Radar semanal de modelos para tu hardware.

1. Lee el catalogo de Ollama y elige el modelo NO probado mas reciente
   (o uno de la lista de candidatos si la hay).
2. Lo descarga en el Dell, lo mide de verdad: latencia, tok/s, RAM pico
   y 3 respuestas canario (para que el usuario juzgue la calidad).
3. Lo borra y anade el resultado al historial. Informe a Telegram.

Uso:
  radar-modelos.py            # auto: elige candidato
  radar-modelos.py <nombre>   # prueba un modelo concreto
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import comun  # noqa: E402

HISTORIAL = Path.home() / "lab-logs" / "modelos-historial.json"
OLLAMA = os.environ.get("OLLAMA_BIN", "ollama")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
LIMITE_HISTORIAL = 30

CANARIOS = [
    "En una frase, que es un RAG y para que sirve.",
    "Tengo un servidor con12 cores y32 GB de RAM. Que modelo local de8B o menos me conviene para un chat con herramientas? Responde en2 lineas.",
    "Escribe un comando curl que haga un POST con JSON a una URL. Solo el comando.",
]


def _get(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "rafita-radar-modelos/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def modelos_catalogo() -> list[str]:
    """Nombres del catalogo publico de Ollama (orden: mas destacados)."""
    try:
        html = _get("https://ollama.com/library").decode("utf-8", "ignore")
    except Exception as e:  # noqa: BLE001
        print(f"catalogo no disponible: {e}", file=sys.stderr)
        return []
    vistos: list[str] = []
    for nombre in re.findall(r'href="/library/([a-z0-9.\-]+)"', html):
        if nombre not in vistos and not nombre.startswith("library"):
            vistos.append(nombre)
    return vistos


def elegir_candidato(historial: dict) -> str | None:
    probados = set(historial.get("modelos", {}).keys())
    for nombre in modelos_catalogo():
        if nombre in probados:
            continue
        # descartar variantes raras
        if any(x in nombre for x in ("embedding", "guard", "embed")):
            continue
        return nombre
    return None


def memoria_usada_gb() -> float:
    try:
        for linea in Path("/proc/meminfo").read_text().splitlines():
            if linea.startswith("MemAvailable:"):
                total = float(linea.split()[1]) / 1024 / 1024
                return round(32 - total if total < 32 else 0, 1)
    except Exception:  # noqa: BLE001, S110
        pass
    return 0.0


def probar_modelo(modelo: str) -> dict:
    resultado: dict = {"modelo": modelo, "fecha": time.strftime("%Y-%m-%d")}

    print(f"descargando {modelo}…")
    pull = subprocess.run([OLLAMA, "pull", modelo], capture_output=True, text=True, timeout=1800)
    if pull.returncode != 0:
        resultado["error"] = (pull.stderr or pull.stdout)[-300:]
        return resultado

    # RAM pico durante la generacion
    pico = {"mb": 0.0}
    parar = threading.Event()

    def vigilar() -> None:
        while not parar.is_set():
            pico["mb"] = max(pico["mb"], memoria_usada_gb())
            time.sleep(1)

    hilo = threading.Thread(target=vigilar, daemon=True)
    hilo.start()

    # latencia + tok/s con la primera pregunta
    t0 = time.time()
    try:
        req = urllib.request.Request(
            f"{OLLAMA_URL}/v1/chat/completions",
            data=json.dumps(
                {
                    "model": modelo,
                    "messages": [{"role": "user", "content": CANARIOS[0]}],
                    "max_tokens": 200,
                    "reasoning_effort": "none",
                }
            ).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=600) as resp:
            datos = json.loads(resp.read())
        latencia = time.time() - t0
        uso = datos.get("usage", {})
        tokens = uso.get("completion_tokens", 0)
        texto = (datos["choices"][0]["message"].get("content") or "").strip()
        resultado["carga_s"] = round(latencia, 1)
        resultado["tok_s"] = round(tokens / latencia, 2) if latencia else 0
        resultado["primeras_palabras"] = texto[:80]
    except Exception as e:  # noqa: BLE001
        parar.set()
        resultado["error"] = f"generacion: {e}"
        return resultado

    # canarios (calidad: el usuario juzga las respuestas)
    respuestas = []
    for canario in CANARIOS[1:]:
        try:
            req = urllib.request.Request(
                f"{OLLAMA_URL}/v1/chat/completions",
                data=json.dumps(
                    {
                        "model": modelo,
                        "messages": [{"role": "user", "content": canario}],
                        "max_tokens": 220,
                        "reasoning_effort": "none",
                    }
                ).encode(),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=600) as resp:
                datos = json.loads(resp.read())
            respuestas.append((datos["choices"][0]["message"].get("content") or "").strip()[:250])
        except Exception as e:  # noqa: BLE001
            respuestas.append(f"(error: {e})")
    parar.set()
    resultado["canarios"] = respuestas

    # RAM pico
    subprocess.run([OLLAMA, "stop", modelo], capture_output=True, timeout=120)
    resultado["ram_pico_estimada_gb"] = pico["mb"]
    return resultado


def main() -> int:
    modelo = sys.argv[1] if len(sys.argv) > 1 else None
    historial = json.loads(HISTORIAL.read_text()) if HISTORIAL.is_file() else {"modelos": {}}

    if not modelo:
        modelo = elegir_candidato(historial)
        if not modelo:
            print("sin candidatos nuevos en el catalogo")
            return 0

    ya_probado = historial["modelos"].get(modelo)
    if ya_probado and "--force" not in sys.argv:
        print(f"{modelo} ya esta probado ({ya_probado.get('fecha')}); usa --force para repetir")
        return 0

    try:
        resultado = probar_modelo(modelo)
    except Exception as e:  # noqa: BLE001
        resultado = {"modelo": modelo, "fecha": time.strftime("%Y-%m-%d"), "error": str(e)[:300]}

    # limpieza: el disco del Dell es oro
    subprocess.run([OLLAMA, "rm", modelo], capture_output=True, timeout=120)

    historial["modelos"][modelo] = resultado
    # poda
    ordenados = sorted(
        historial["modelos"].items(), key=lambda kv: kv[1].get("fecha", ""), reverse=True
    )
    historial["modelos"] = dict(ordenados[:LIMITE_HISTORIAL])
    HISTORIAL.parent.mkdir(parents=True, exist_ok=True)
    HISTORIAL.write_text(json.dumps(historial, ensure_ascii=False, indent=1), encoding="utf-8")

    if resultado.get("error"):
        texto = f"🏋️ Radar de modelos — {modelo} FALLÓ\n{resultado['error'][:300]}"
        print(texto)
        comun.enviar_aviso(texto)
        return 1

    texto = (
        f"🏋️ Radar de modelos — {modelo}\n"
        f"· carga {resultado.get('carga_s')}s · {resultado.get('tok_s')} tok/s · "
        f"RAM pico ~{resultado.get('ram_pico_estimada_gb')} GB\n"
        f"· primeras palabras: {resultado.get('primeras_palabras')}\n\n"
        "🧪 Calidad (tú juzgas):\n"
        + "\n".join(f"  {i + 1}. {r}" for i, r in enumerate(resultado.get("canarios", [])))
    )
    print(texto)
    return 0 if comun.enviar_aviso(texto) else 1


if __name__ == "__main__":
    raise SystemExit(main())
