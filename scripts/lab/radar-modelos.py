#!/usr/bin/env python3
"""Automatizacion1 (evolucion) — Radar de modelos: evaluador comparativo.

Descarga y mide candidatos contra UN backend (Dell por defecto, o la
torre GPU con --host) y genera una TABLA COMPARATIVA con el historial:
latencia, tok/s, RAM y calidad (canarios). Recomienda el mejor para ti.

  radar-modelos.py                     # auto: candidatos sin probar en el Dell
  radar-modelos.py --host http://IP:11434   # probar contra la torre GPU
  radar-modelos.py qwen4:35b-a3b       # uno concreto
  radar-modelos.py --todos             # TODOS los candidatos (una pasada)

Los resultados se acumulan en ~/lab-logs/modelos-historial.json:
la recomendacion cruza todos los hosts y todos los intentos.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import comun  # noqa: E402

HISTORIAL = Path.home() / "lab-logs" / "modelos-historial.json"
CANDIDATOS = Path(__file__).resolve().parent / "modelos-candidatos.txt"

# Candidatos pensados para tu caso: Dell CPU (31GB) y torre GPU (12GB).
CANDIDATOS_DEFAULT = """\
gpt-oss:20b
gemma4:12b
qwen4:35b-a3b
qwen3.5:14b
"""

OLLAMA_BIN = os.environ.get("OLLAMA_BIN", "ollama")
LIMITE_HISTORIAL = 40

CANARIOS = [
    "En una frase, que es un RAG y para que sirve.",
    "Tengo un servidor con12 cores y32 GB de RAM. Que modelo local me "
    "conviene para un chat con herramientas? Responde en2 lineas.",
    "Escribe un comando curl que haga un POST con JSON a una URL. Solo el comando.",
]


def _get(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "rafita-radar/2.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def candidatos() -> list[str]:
    if CANDIDATOS.is_file():
        lineas = [
            ln.strip()
            for ln in CANDIDATOS.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.startswith("#")
        ]
        if lineas:
            return lineas
    return [c for c in CANDIDATOS_DEFAULT.splitlines() if c.strip()]


def memoria_usada_gb() -> float:
    try:
        for linea in Path("/proc/meminfo").read_text().splitlines():
            if linea.startswith("MemAvailable:"):
                return round(31.5 - float(linea.split()[1]) / 1024 / 1024, 1)
    except Exception:  # noqa: BLE001, S110
        pass
    return 0.0


def _chat(host: str, modelo: str, prompt: str, max_tokens: int) -> tuple[str, float, int]:
    """(texto, segundos, tokens) contra host/v1/chat/completions."""
    t0 = time.time()
    req = urllib.request.Request(
        host.rstrip("/") + "/v1/chat/completions",
        data=json.dumps(
            {
                "model": modelo,
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": max_tokens,
                "reasoning_effort": "none",
            }
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=600) as resp:
        datos = json.loads(resp.read())
    seg = time.time() - t0
    texto = (datos["choices"][0]["message"].get("content") or "").strip()
    tokens = datos.get("usage", {}).get("completion_tokens", 0)
    return texto, seg, tokens


def probar(host: str, modelo: str) -> dict:
    print(f"  probando {modelo} contra {host}…")
    resultado: dict = {
        "modelo": modelo,
        "host": host,
        "fecha": time.strftime("%Y-%m-%d %H:%M"),
    }

    es_dell = "127.0.0.1" in host or "192.168.1.121" in host
    # descarga en local; en la torre debe existir ya (si no, error claro)
    try:
        if es_dell:
            pull = subprocess.run(
                [OLLAMA_BIN, "pull", modelo],
                capture_output=True,
                text=True,
                timeout=1800,
            )
            if pull.returncode != 0:
                resultado["error"] = (pull.stderr or pull.stdout)[-300:]
                return resultado
    except Exception as e:  # noqa: BLE001
        resultado["error"] = f"pull: {e}"
        return resultado

    # RAM pico durante la generacion
    pico = {"gb": 0.0}
    parar = threading.Event()

    def vigilar() -> None:
        while not parar.is_set():
            pico["gb"] = max(pico["gb"], memoria_usada_gb())
            time.sleep(1)

    threading.Thread(target=vigilar, daemon=True).start()

    try:
        # 0) precalentar: la PRIMERA llamada paga la carga del modelo (de
        # decenas de segundos) — se descarta para no subestimar la velocidad.
        try:
            _chat(host, modelo, "di OK", 16)
        except Exception:  # noqa: BLE001
            pass

        # 1) latencia + velocidad con el primer canario (ya caliente)
        texto0, seg0, tokens0 = _chat(host, modelo, CANARIOS[0], 200)
        resultado["latencia_s"] = round(seg0, 1)
        resultado["tok_s"] = round(tokens0 / seg0, 2) if seg0 else 0
        resultado["primeras_palabras"] = texto0[:80]

        # 2) calidad: resto de canarios
        respuestas = []
        for canario in CANARIOS[1:]:
            t, _, _ = _chat(host, modelo, canario, 220)
            respuestas.append(t[:250])
        resultado["canarios"] = respuestas
    except Exception as e:  # noqa: BLE001
        parar.set()
        resultado["error"] = str(e)[:300]
        return resultado

    parar.set()
    resultado["ram_pico_gb"] = pico["gb"]
    return resultado


def cargar_historial() -> dict:
    if HISTORIAL.is_file():
        try:
            hist = json.loads(HISTORIAL.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            hist = {}
        if "resultados" not in hist:
            # migracion del formato viejo {"modelos": {nombre: datos}}
            viejos = hist.get("modelos", {})
            hist["resultados"] = list(viejos.values()) if isinstance(viejos, dict) else []
        for r in hist["resultados"]:
            # los resultados viejos se midieron siempre en el Dell
            if "host" not in r:
                r["host"] = "http://127.0.0.1:11434"
        return hist
    return {"resultados": []}


def guardar(resultados: list[dict]) -> None:
    hist = cargar_historial()
    hist["resultados"].extend(resultados)
    hist["resultados"] = hist["resultados"][-LIMITE_HISTORIAL:]
    HISTORIAL.parent.mkdir(parents=True, exist_ok=True)
    HISTORIAL.write_text(json.dumps(hist, ensure_ascii=False, indent=1), encoding="utf-8")


def _host_corto(host: str) -> str:
    if "127.0.0.1" in host or "192.168.1.121" in host:
        return "dell"
    return "torre"


def tabla_comparativa() -> str:
    """Tabla de TODO lo probado (mejor intento por modelo+host)."""
    hist = cargar_historial()
    mejores: dict[tuple[str, str], dict] = {}
    for r in hist.get("resultados", []):
        if r.get("error"):
            continue
        clave = (r.get("modelo", "?"), r.get("host", "?"))
        actual = mejores.get(clave)
        if actual is None or r.get("tok_s", 0) > actual.get("tok_s", 0):
            mejores[clave] = r
    if not mejores:
        return "(sin resultados aún)"

    lineas = [f"{'modelo':22} {'host':16} {'tok/s':>7} {'lat':>6} {'RAM':>6}"]
    for (modelo, host), r in sorted(mejores.items(), key=lambda kv: -kv[1].get("tok_s", 0)):
        corto = _host_corto(host)
        lineas.append(
            f"{modelo:22} {corto:16} {r.get('tok_s', 0):7.1f} "
            f"{r.get('latencia_s', '?')!s:>5}s {r.get('ram_pico_gb', '?')!s:>5}"
        )
    return "\n".join(lineas)


def es_host_dell(host: str) -> bool:
    return "127.0.0.1" in host or "192.168.1.121" in host


def main() -> int:
    args: list[str] = []
    flags: list[str] = []
    host = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
    saltar = False
    for a in sys.argv[1:]:
        if saltar:
            saltar = False
            continue
        if a == "--host":
            saltar = True
            continue
        if a.startswith("--"):
            flags.append(a)
            continue
        args.append(a)

    # recoger el valor de --host si vino como argumento
    for i, a in enumerate(sys.argv):
        if a == "--host" and i + 1 < len(sys.argv):
            host = sys.argv[i + 1]

    if args:
        pendientes = args
    else:
        hist = cargar_historial()
        probados = {
            r.get("modelo")
            for r in hist.get("resultados", [])
            if r.get("host") == host and not r.get("error")
        }
        pendientes = [c for c in candidatos() if c not in probados]
        if "--todos" in flags:
            pendientes = candidatos()

    if not pendientes:
        print(f"todos los candidatos ya probados en {host} ✓")
        print("\n" + tabla_comparativa())
        return 0

    resultados = []
    for modelo in pendientes[:3] if "--todos" not in flags else pendientes:
        r = probar(host, modelo)
        # limpieza: el disco del Dell es oro — se borra lo descargado aqui
        if es_host_dell(host) and not r.get("error"):
            subprocess.run([OLLAMA_BIN, "rm", modelo], capture_output=True, timeout=120)
        resultados.append(r)
        print(
            f"    {'✗ ' + r.get('error', '')[:80] if r.get('error') else '✓ ' + str(r.get('tok_s')) + ' tok/s, ' + str(r.get('latencia_s')) + 's'}"
        )

    guardar(resultados)
    tabla = tabla_comparativa()

    fallos = [r for r in resultados if r.get("error")]
    if fallos and len(fallos) == len(resultados):
        texto = "🏋️ Radar de modelos — FALLÓ la prueba:\n" + "\n".join(
            f"• {r['modelo']}: {r.get('error', '')[:200]}" for r in fallos
        )
        print(texto)
        return 0 if comun.enviar_aviso(texto) else 1

    mejor = None
    for r in resultados:
        if not r.get("error") and (mejor is None or r.get("tok_s", 0) > mejor.get("tok_s", 0)):
            mejor = r
    texto = (
        f"🏋️ Radar de modelos — {datetime_str()}\n"
        f"Host: {host}\n\n"
        f"{'Modelo':22} {'tok/s':>7} {'lat':>6}\n"
        + "\n".join(
            f"{r['modelo']:22} {r.get('tok_s', 0):7.1f} {r.get('latencia_s', '?')!s:>5}s"
            + ("" if not r.get("error") else f"  ✗ {r.get('error', '')[:60]}")
            for r in resultados
        )
        + "\n\n📊 Histórico (mejores por host):\n"
        + tabla
    )
    if mejor:
        texto += (
            f"\n\n🏆 Mejor de esta pasada: {mejor['modelo']} "
            f"({mejor.get('tok_s')} tok/s, {mejor.get('latencia_s')}s)"
        )
        canarios = mejor.get("canarios") or []
        if canarios:
            texto += "\n\n🧪 Calidad (tú juzgas):\n" + "\n".join(
                f"  {i + 1}. {c}" for i, c in enumerate(canarios)
            )
    print(texto)
    return 0 if comun.enviar_aviso(texto) else 1


def datetime_str() -> str:
    from datetime import datetime

    return datetime.now().strftime("%d-%b %H:%M")


if __name__ == "__main__":
    raise SystemExit(main())
