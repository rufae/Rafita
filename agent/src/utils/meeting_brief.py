"""Briefing de reunion — automatizacion 8 (auditoria de tiempo 2026-12).

1h antes de cada evento del calendario, envia a Telegram el contexto
para NO llegar en frio: titulos, asistentes, ultimos correos de esas
personas y notas de la boveda relacionadas. Cada reunion sin preparar
son 30-45 minutos perdidos en la llamada.

Se revisa cada30 minutos (no depende de n8n ni del briefing matutino:
si Rafita esta caido, el ProactiveWorker es quien mas falla, pero este
worker es independiente por diseno).
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from src.config import settings

logger = logging.getLogger("rafita")

INTERVALO_S = 1800  # cada30 min
LEAD_MIN = 90  # avisa cuando faltan <=90 minutos
_MAX_DESCRIPCION = 240
_STOPWORDS = {
    "de",
    "la",
    "el",
    "los",
    "las",
    "un",
    "una",
    "con",
    "para",
    "por",
    "y",
    "o",
    "del",
    "en",
    "re",
    "sobre",
    "meeting",
    "call",
}


class MeetingBriefWorker:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._shutdown_event: asyncio.Event | None = None
        self._avisados: set[str] = set()

    async def start(self, shutdown_event: asyncio.Event) -> None:
        self._shutdown_event = shutdown_event
        self._task = asyncio.create_task(self._run_loop())
        logger.info("MeetingBriefWorker started (cada %ds, lead %d min)", INTERVALO_S, LEAD_MIN)

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _run_loop(self) -> None:
        # primer check poco despues de arrancar (cubre reuniones de la
        # mañana cuando el contenedor se reinicia de madrugada)
        while True:
            if self._shutdown_event and self._shutdown_event.is_set():
                break
            try:
                await asyncio.sleep(45)
                if self._shutdown_event and self._shutdown_event.is_set():
                    break
                await self._revisar()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — el loop nunca muere
                logger.exception("MeetingBrief check fallo: %s", e)
            # espera del intervalo
            if self._shutdown_event:
                try:
                    await asyncio.wait_for(self._shutdown_event.wait(), timeout=INTERVALO_S)
                    break
                except TimeoutError:
                    pass
            else:
                await asyncio.sleep(INTERVALO_S)

    # ── nucleo ────────────────────────────────────────────────────────

    async def _revisar(self) -> None:
        from src.services.google_services_manager import google_services
        from src.utils.vector_manager import vector_db

        try:
            if not await google_services.initialize() or not google_services.is_ready:
                return
            resultado = await google_services.list_calendar_events(days=1, max_results=20)
        except Exception as e:  # noqa: BLE001
            logger.warning("MeetingBrief: calendario no disponible: %s", e)
            return

        tz = ZoneInfo(settings.timezone)
        ahora = datetime.now(tz)
        for ev in resultado.get("events", []):
            ev_id = ev.get("id") or ev.get("title", "")
            if ev_id in self._avisados:
                continue
            try:
                inicio = datetime.fromisoformat(ev["start"].replace("Z", "+00:00"))
                if inicio.tzinfo is None:
                    inicio = inicio.replace(tzinfo=tz)
                inicio = inicio.astimezone(tz)
            except Exception:  # noqa: BLE001
                continue
            minutos = (inicio - ahora).total_seconds() / 60
            if minutos <= 0 or minutos > LEAD_MIN:
                continue

            self._avisados.add(ev_id)
            if len(self._avisados) > 200:
                self._avisados.clear()

            texto = await self._contexto(ev, inicio, ahora, vector_db, google_services)
            try:
                from src.bot import bot as bot_ref

                for chat_id in await _chat_ids():
                    await bot_ref.send_proactive_message(chat_id, texto)
                logger.info(
                    "MeetingBrief: aviso enviado para «%s» (en %d min)",
                    ev.get("title", "")[:40],
                    int(minutos),
                )
            except Exception as e:  # noqa: BLE001
                logger.warning("MeetingBrief: no pude enviar: %s", e)

    async def _contexto(
        self, ev: dict, inicio: datetime, ahora: datetime, vector_db, google_services
    ) -> str:
        titulo = (ev.get("title") or "Sin titulo").strip()
        faltan = int((inicio - ahora).total_seconds() / 60)
        when = inicio.strftime("%H:%M")
        lineas = [f"🤝 *Reunión en {faltan} min* — {when}: {titulo}"]

        if ev.get("location"):
            lineas.append(f"📍 {ev['location'][:80]}")
        asistentes = [a for a in (ev.get("attendees") or []) if a][:6]
        if asistentes:
            lineas.append("👥 " + ", ".join(a.split("@")[0] for a in asistentes))

        # ultimos correos con esas personas (o sobre el titulo)
        try:
            consulta = _gmail_query(titulo, asistentes)
            if consulta:
                res = await google_services.search_gmail(query=consulta, max_results=3)
                mensajes = res.get("messages") or []
                if mensajes:
                    lineas.append("📧 Últimos correos:")
                    for m in mensajes:
                        lineas.append(
                            f"   • {str(m.get('subject') or 'sin asunto')[:70]} ({m.get('from', '?')[:30]})"
                        )
        except Exception as e:  # noqa: BLE001
            logger.debug("MeetingBrief: correo no disponible: %s", e)

        # notas de la boveda relacionadas
        try:
            res = await vector_db.query(titulo, top_k=3, apply_threshold=True)
            rutas = []
            for r in res.get("results") or []:
                ruta = r.get("note_path") or r.get("source") or ""
                if ruta and ruta not in rutas:
                    rutas.append(ruta)
            if rutas:
                lineas.append("📒 En tu bóveda: " + " · ".join(rutas[:3]))
        except Exception as e:  # noqa: BLE001
            logger.debug("MeetingBrief: vault no disponible: %s", e)

        descripcion = (ev.get("description") or "").strip()
        if descripcion:
            lineas.append("📝 " + descripcion[:_MAX_DESCRIPCION].replace("\n", " "))

        return "\n".join(lineas)


def _gmail_query(titulo: str, asistentes: list[str]) -> str:
    """Consulta Gmail: primero por asistentes; si no, por palabras del titulo."""
    if asistentes:
        partes = " OR ".join(f"from:{a}" for a in asistentes[:3])
        return f"newer_than:30d ({partes})"
    palabras = [
        p for p in re.findall(r"[A-Za-zÁÉÍÓÚáéíóúñÑ0-9]{4,}", titulo) if p.lower() not in _STOPWORDS
    ][:3]
    if not palabras:
        return ""
    return "newer_than:30d " + " ".join(palabras)


async def _chat_ids() -> list[int]:
    from src.database import db

    try:
        ids = await db.get_all_chat_ids()
        return ids or []
    except Exception:  # noqa: BLE001
        return []
