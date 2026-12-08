"""Capa de avisos: modo noche + agrupador (automatizaciones 1 y5).

Reglas:
1. CRITICOS → siempre directo (smoke caido, watchdog, backups, reuniones).
2. De noche (23:00-07:59) → al buffer: se resumen en el briefing de08:00.
3. De dia, si el ultimo directo fue hace <3 min → buffer (agrupa ráfagas).
4. El flush de dia (cada10min) envia el buffer como UN mensaje agrupado.

El buffer vive en <repo>/data/avisos-buffer.txt — el MISMO fichero que
ve el contenedor en /data/avisos-buffer.txt (build_briefing lo lee y
limpia). Sin daemon: todo funciona con ficheros y crons.
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = "Europe/Madrid"
NOCHE_DESDE = 23
NOCHE_HASTA = 8  # hasta las08:00 (el briefing entra a esa hora)
VENTANA_AGRUPAR_S = 180  # 3 min

_REPO_DATA = Path(__file__).resolve().parents[2] / "data"


def _data() -> Path:
    """<repo>/data en el host; /data en el contenedor (mismo montaje)."""
    if _REPO_DATA.is_dir():
        return _REPO_DATA
    return Path("/data")


def BUFFER() -> Path:
    return _data() / "avisos-buffer.txt"


def ULTIMO_DIRECTO() -> Path:
    return _data() / "avisos-ultimo-directo"


def es_critico(texto: str) -> bool:
    """Lo que NUNCA se acumula: fallos duros y reuniones por empezar."""
    marcas = ("🚨", "bot MUDO", "Reunión en", "ALERTA", "🔴 CI rojo")
    return any(m in (texto or "") for m in marcas)


def de_noche(now: datetime | None = None) -> bool:
    hora = (now or datetime.now(ZoneInfo(TZ))).hour
    return hora >= NOCHE_DESDE or hora < NOCHE_HASTA


def decidir(texto: str) -> str:
    """Devuelve 'directo' o 'buffer'."""
    if es_critico(texto):
        return "directo"
    if de_noche():
        return "buffer"
    try:
        ultimo = float(ULTIMO_DIRECTO().read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        ultimo = 0.0
    if time.time() - ultimo < VENTANA_AGRUPAR_S:
        return "buffer"
    return "directo"


def poner_en_buffer(texto: str) -> None:
    ruta = BUFFER()
    try:
        ruta.parent.mkdir(parents=True, exist_ok=True)
        with ruta.open("a", encoding="utf-8") as fh:
            fh.write(f"--- {datetime.now(ZoneInfo(TZ)).strftime('%d-%m %H:%M')}\n")
            fh.write(texto.rstrip() + "\n")
    except OSError:
        pass


def marcar_directo() -> None:
    try:
        ULTIMO_DIRECTO().write_text(str(int(time.time())), encoding="utf-8")
    except OSError:
        pass


def leer_buffer() -> str:
    try:
        return BUFFER().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def limpiar_buffer() -> None:
    try:
        BUFFER().unlink(missing_ok=True)
    except OSError:
        pass


def enviar_o_buffer(texto: str, enviar_fn) -> bool:
    """Punto unico: decide y ejecuta. Devuelve True si salio directo."""
    if decidir(texto) == "buffer":
        poner_en_buffer(texto)
        print(f"[avisos] en buffer (noche/agrupado): {texto[:60]}...")
        return False
    marcar_directo()
    return bool(enviar_fn(texto))


def mensaje_agrupado() -> str | None:
    """Contenido del buffer como UN mensaje, o None si esta vacio."""
    contenido = leer_buffer()
    if not contenido:
        return None
    return "📦 *Avisos agrupados*\n\n" + contenido[:3500]


# ── CLI: la capa de bash (comun.sh) reutiliza esta misma logica ─────────
if __name__ == "__main__":
    import sys

    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "decide":
        print(decidir(sys.argv[2] if len(sys.argv) > 2 else ""))
    elif cmd == "poner":
        poner_en_buffer(sys.argv[2] if len(sys.argv) > 2 else "")
    elif cmd == "marcar":
        marcar_directo()
    elif cmd == "flush":
        if de_noche():
            # de noche no se vacia: el briefing de08:00 lo recoge
            pass
        else:
            msg = mensaje_agrupado()
            if msg:
                print(msg)
                limpiar_buffer()
    elif cmd == "vaciar":
        limpiar_buffer()
    else:
        print("uso: avisos.py decide|poner|marcar|flush|vaciar [texto]", file=sys.stderr)
        sys.exit(2)
