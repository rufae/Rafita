"""Adjuntos de correo → bóveda — automatizacion5 (2026-12).

Cada dia a las16:00 baja los adjuntos recientes del correo (PDF, docs,
hojas de calculo, imagenes) a la bóveda Obsidian en `inbox/adjuntos/`
y crea una nota .md con los metadatos (de quien, asunto, fecha) — así
el VaultIndexer la indexa al RAG y el documento queda a mano desde
Telegram/voz: "busca el contrato de X".

Dedup por message id (en memoria + el fichero de proceso). Solo
adjuntos de la bandeja principal, max10MB por fichero.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import unicodedata
from datetime import datetime
from zoneinfo import ZoneInfo

from src.config import settings

logger = logging.getLogger("rafita")

ADJUNTOS_DIR = "inbox/adjuntos"
EXTENSIONES_OK = {
    ".pdf",
    ".docx",
    ".doc",
    ".xlsx",
    ".xls",
    ".csv",
    ".png",
    ".jpg",
    ".jpeg",
    ".txt",
    ".md",
}
MAX_ARCHIVO = 10 * 1024 * 1024  # 10MB
MAX_CORREOS = 6


def _nombre_seguro(texto: str, max_len: int = 40) -> str:
    texto = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode()
    texto = re.sub(r"[^A-Za-z0-9._-]+", "-", texto)
    texto = re.sub(r"-{2,}", "-", texto).replace("-.", ".")
    texto = texto.strip("-.")
    return (texto or "adjunto")[:max_len]


class MailAttachmentsWorker:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._shutdown_event: asyncio.Event | None = None
        self._procesados: set[str] = set()

    async def start(self, shutdown_event: asyncio.Event) -> None:
        self._shutdown_event = shutdown_event
        self._task = asyncio.create_task(self._run_loop())
        logger.info(
            "MailAttachmentsWorker started (cada dia a las %s)", settings.mail_attachments_time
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
            except Exception as e:  # noqa: BLE001
                logger.exception("MailAttachments check fallo: %s", e)

    def _segundos_hasta_proximo(self) -> float:
        tz = ZoneInfo(settings.timezone)
        ahora = datetime.now(tz)
        hh, mm = (settings.mail_attachments_time or "16:00").split(":")[:2]
        proximo = ahora.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
        if proximo <= ahora:
            proximo = proximo + __import__("datetime").timedelta(days=1)
        return max(60.0, (proximo - ahora).total_seconds())

    # ── nucleo ────────────────────────────────────────────────────────

    async def _revisar(self) -> None:
        from src.services.google_services_manager import google_services
        from src.utils.obsidian_manager import create_or_append_note

        try:
            if not await google_services.initialize() or not google_services.is_ready:
                return
            res = await google_services.search_gmail(
                query="in:inbox category:primary has:attachment newer_than:2d",
                max_results=MAX_CORREOS,
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("MailAttachments: Gmail no disponible: %s", e)
            return

        from pathlib import Path

        vault = Path(settings.obsidian_vault_path)
        guardados: list[str] = []
        for msg in res.get("messages") or []:
            mid = msg.get("id", "")
            if not mid or mid in self._procesados:
                continue
            try:
                detalle = await self._detalle(google_services, mid)
            except Exception as e:  # noqa: BLE001
                logger.warning("MailAttachments: detalle %s fallo: %s", mid[:8], e)
                continue
            asunto = _nombre_seguro(msg.get("subject", "sin-asunto"))
            dia = datetime.now(ZoneInfo(settings.timezone)).strftime("%Y-%m-%d")
            carpeta = vault / ADJUNTOS_DIR / f"{dia}-{asunto}"
            for adjunto in detalle:
                nombre = _nombre_seguro(adjunto["filename"])
                if Path(nombre).suffix.lower() not in EXTENSIONES_OK:
                    continue
                destino = carpeta / nombre
                if destino.exists():
                    continue
                try:
                    carpeta.mkdir(parents=True, exist_ok=True)
                    destino.write_bytes(adjunto["bytes"])
                    guardados.append(nombre)
                except OSError as e:
                    logger.warning("MailAttachments: no pude guardar %s: %s", nombre, e)

            if guardados:
                self._procesados.add(mid)
                quien = (msg.get("from") or "?").split("<")[0].strip()
                try:
                    await create_or_append_note(
                        title=f"Adjunto: {asunto}",
                        content=(
                            "# Adjunto de correo\n\n"
                            f"- De: {quien}\n"
                            f"- Fecha: {msg.get('date', '')}\n"
                            f"- Archivos: {', '.join(guardados)}\n"
                            f"- Carpeta: {ADJUNTOS_DIR}/{dia}-{asunto}/\n"
                        ),
                        folder="inbox",
                    )
                except Exception as e:  # noqa: BLE001
                    logger.warning("MailAttachments: nota no creada: %s", e)

        if len(self._procesados) > 500:
            self._procesados.clear()
        if guardados:
            logger.info("MailAttachments: %d adjuntos guardados en la boveda", len(guardados))
            try:
                from src.bot import bot as bot_ref

                for chat_id in await _chat_ids():
                    await bot_ref.send_proactive_message(
                        chat_id,
                        "📎 Guardé en tu bóveda (%s): %s"
                        % (ADJUNTOS_DIR, ", ".join(guardados[:5])),
                    )
            except Exception as e:  # noqa: BLE001
                logger.warning("MailAttachments: aviso no enviado: %s", e)

    async def _detalle(self, gmail, message_id: str) -> list[dict]:
        """Descarga los adjuntos de un mensaje via la API de Gmail."""
        meta = await gmail._run(
            lambda: gmail.gmail.users().messages().get(userId="me", id=message_id, format="full"),
            "leer adjuntos",
        )
        salida: list[dict] = []

        async def recorrer(partes: list[dict]) -> None:
            for parte in partes:
                cuerpo = parte.get("body") or {}
                adj = parte.get("filename") or ""
                att_id = cuerpo.get("attachmentId")
                if adj and att_id and cuerpo.get("size", 0) <= MAX_ARCHIVO:
                    try:
                        # via _run como el resto del servicio (asincrono y
                        # con su control de errores)
                        descarga = await gmail._run(
                            lambda att_id=att_id: (
                                gmail.gmail.users()
                                .messages()
                                .attachments()
                                .get(userId="me", messageId=message_id, id=att_id)
                                .execute()
                            ),
                            "descargar adjunto",
                        )
                        data = base64.urlsafe_b64decode(descarga.get("data", ""))
                        salida.append({"filename": adj, "bytes": data})
                    except Exception as e:  # noqa: BLE001
                        logger.warning("MailAttachments: descarga fallo: %s", e)
                await recorrer(parte.get("parts") or [])

        await recorrer((meta.get("payload") or {}).get("parts") or [])
        return salida


async def _chat_ids() -> list[int]:
    from src.database import db

    try:
        return await db.get_all_chat_ids() or []
    except Exception:  # noqa: BLE001
        return []
