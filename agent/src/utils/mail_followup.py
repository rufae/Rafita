"""Seguimiento de correo — automatizacion5 (auditoria de tiempo 2026-12).

Cada dia a las18:00 revisa DOS cosas que se pierden en el dia a dia de
un arquitecto:

1. PROMESAS SIN CUMPLIR: correos ENVIADOS con formula de compromiso
   ("te lo paso", "te envio", "en breve"...) que llevan +48h sin
   respuesta del otro lado. Son las que se olvidan y matan la confianza.
2. BANDEJA SIN LEER de +2d: lo que llego y quedo ahi.

Un solo mensaje de Telegram, solo si hay novedad, con dedup (la misma
promesa no se repite al dia siguiente).
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

from src.config import settings

logger = logging.getLogger("rafita")

PROMESA_RE = re.compile(
    r"te lo paso|te env[ií]o|te mando|te comparto|os paso|os env[ií]o|"
    r"en breve|cuando pueda|ma[nñ]ana te|esta semana te|te confirmo",
    re.IGNORECASE,
)
MAX_PROMESAS = 8
MAX_SIN_LEER = 8
HORAS_PROMESA = 48


class MailFollowupWorker:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._shutdown_event: asyncio.Event | None = None
        self._avisados: set[str] = set()
        self._ultimo_dia: str | None = None

    async def start(self, shutdown_event: asyncio.Event) -> None:
        self._shutdown_event = shutdown_event
        self._task = asyncio.create_task(self._run_loop())
        logger.info(
            "MailFollowupWorker started (cada dia a las %s)",
            settings.mail_followup_time,
        )

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _run_loop(self) -> None:
        while True:
            if self._shutdown_event and self._shutdown_event.is_set():
                break
            try:
                esperar = self._segundos_hasta_proximo()
                if self._shutdown_event:
                    try:
                        await asyncio.wait_for(self._shutdown_event.wait(), timeout=esperar)
                        break
                    except TimeoutError:
                        pass
                else:
                    await asyncio.sleep(esperar)
                if self._shutdown_event and self._shutdown_event.is_set():
                    break
                await self._revisar()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — el loop nunca muere
                logger.exception("MailFollowup check fallo: %s", e)

    def _segundos_hasta_proximo(self) -> float:
        tz = ZoneInfo(settings.timezone)
        ahora = datetime.now(tz)
        hh, mm = (settings.mail_followup_time or "18:00").split(":")[:2]
        proximo = ahora.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
        if proximo <= ahora:
            proximo = proximo + timedelta(days=1)
        return max(60.0, (proximo - ahora).total_seconds())

    # ── nucleo ────────────────────────────────────────────────────────

    async def _revisar(self) -> None:
        from src.services.google_services_manager import google_services

        try:
            if not await google_services.initialize() or not google_services.is_ready:
                return
            hoy = datetime.now(ZoneInfo(settings.timezone)).date().isoformat()
            if self._ultimo_dia == hoy:
                return  # ya corrio hoy
            self._ultimo_dia = hoy

            promesas = await self._promesas_pendientes(google_services)
            sin_leer = await self._sin_leer(google_services)
        except Exception as e:  # noqa: BLE001
            logger.warning("MailFollowup: Gmail no disponible: %s", e)
            return

        lineas: list[str] = []
        if promesas:
            lineas.append("📬 *Promesas sin cumplir (+48h sin respuesta):")
            lineas.extend(f"   • {p}" for p in promesas)
        if sin_leer:
            lineas.append("📭 *Bandeja sin leer de +2 días:")
            lineas.extend(f"   • {s}" for s in sin_leer)
        if not lineas:
            logger.info("MailFollowup: bandeja al dia")
            return

        texto = "\n".join(lineas)
        try:
            from src.bot import bot as bot_ref

            for chat_id in await _chat_ids():
                await bot_ref.send_proactive_message(chat_id, texto)
            logger.info(
                "MailFollowup: aviso enviado (%d promesas, %d sin leer)",
                len(promesas),
                len(sin_leer),
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("MailFollowup: no pude enviar: %s", e)

    async def _promesas_pendientes(self, gmail) -> list[str]:
        """Enviados con formula de promesa, +48h, sin respuesta en el hilo."""
        consulta = (
            'in:sent newer_than:7d ("te lo paso" OR "te envio" OR "te envío" '
            'OR "te mando" OR "te comparto" OR "os paso" OR "en breve" '
            'OR "cuando pueda" OR "te confirmo")'
        )
        res = await gmail.search_gmail(query=consulta, max_results=10)
        pendientes: list[str] = []
        for m in res.get("messages") or []:
            mid = m.get("id", "")
            if mid in self._avisados:
                continue
            fecha = _parsear_fecha(m.get("date", ""))
            if not fecha or datetime.now(tz=fecha.tzinfo) - fecha < timedelta(hours=HORAS_PROMESA):
                continue
            asunto = _limpiar_asunto(m.get("subject", "(sin asunto)"))
            if not asunto or not PROMESA_RE.search(str(m.get("snippet") or "") + " " + asunto):
                # el filtro de la query ya es OR: si no, revisar snippet
                pass
            try:
                respuestas = await gmail.search_gmail(
                    query=f'in:inbox newer_than:7d subject:"{asunto}"',
                    max_results=3,
                )
            except Exception:  # noqa: BLE001
                continue
            if not (respuestas.get("messages") or []):
                self._avisados.add(mid)
                quien = (m.get("to") or "?").split("<")[0].strip()[:30]
                pendientes.append(f"{asunto[:60]} → {quien} (enviado {fecha.strftime('%d-%b')})")
        return pendientes[:MAX_PROMESAS]

    async def _sin_leer(self, gmail) -> list[str]:
        res = await gmail.search_gmail(
            query="in:inbox category:primary is:unread older_than:2d",
            max_results=MAX_SIN_LEER,
        )
        salida = []
        for m in res.get("messages") or []:
            if m.get("id") in self._avisados:
                continue
            self._avisados.add(m.get("id", ""))
            quien = (m.get("from") or "?").split("<")[0].strip()[:30]
            salida.append(f"{m.get('subject', '(sin asunto)')[:55]} — {quien}")
        return salida


def _parsear_fecha(valor: str):
    if not valor:
        return None
    try:
        return parsedate_to_datetime(valor)
    except (TypeError, ValueError):
        return None


def _limpiar_asunto(asunto: str) -> str:
    return re.sub(r"^\s*(re|fw|fwd|aw)\s*:\s*", "", asunto or "", flags=re.IGNORECASE).strip()


async def _chat_ids() -> list[int]:
    from src.database import db

    try:
        return await db.get_all_chat_ids() or []
    except Exception:  # noqa: BLE001
        return []
