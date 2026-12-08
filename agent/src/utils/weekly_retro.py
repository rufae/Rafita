"""Retro semanal de productividad — automatizacion6 (2026-12).

Domingos a las21:30: un mensaje con TU semana en numeros — commits
por repo, correos que salieron, agenda de la semana entrante —
redactado por IA local. El informe semanal de n8n es de INFRAESTRUCTURA;
esto es de TI.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from src.config import settings

logger = logging.getLogger("rafita")

REPOS_ACTIVOS = ["Rafita", "CV-Web", "BuenaTierra", "Servibot", "J.A.R.V.I.S"]


def _gh(ruta: str) -> dict | list:
    req = urllib.request.Request(
        "https://api.github.com" + ruta,
        headers={"Accept": "application/vnd.github+json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            datos = json.loads(resp.read() or b"{}")
    except (urllib.error.URLError, TimeoutError, ValueError):
        return {}
    return datos if isinstance(datos, (dict, list)) else {}


class WeeklyRetroWorker:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._shutdown_event: asyncio.Event | None = None
        self._semana_enviada: str | None = None

    async def start(self, shutdown_event: asyncio.Event) -> None:
        self._shutdown_event = shutdown_event
        self._task = asyncio.create_task(self._run_loop())
        logger.info("WeeklyRetroWorker started (domingos a las %s)", settings.weekly_retro_time)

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
                logger.exception("WeeklyRetro check fallo: %s", e)

    def _segundos_hasta_proximo(self) -> float:
        tz = ZoneInfo(settings.timezone)
        ahora = datetime.now(tz)
        hh, mm = (settings.weekly_retro_time or "21:30").split(":")[:2]
        proximo = ahora.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
        # es semanal: al proximo domingo
        dias = (6 - proximo.weekday()) % 7
        proximo = proximo + timedelta(days=dias)
        if proximo <= ahora:
            proximo = proximo + timedelta(days=7)
        return max(60.0, (proximo - ahora).total_seconds())

    # ── nucleo ────────────────────────────────────────────────────────

    async def _revisar(self) -> None:
        tz = ZoneInfo(settings.timezone)
        ahora = datetime.now(tz)
        iso = ahora.isocalendar()
        clave = f"{iso[0]}-W{iso[1]:02d}"
        if self._semana_enviada == clave:
            return
        self._semana_enviada = clave

        datos = self._recopilar(ahora)
        enviados = await self._correos_enviados()
        if enviados:
            datos["enviados"] = enviados
        agenda = await self._agenda_semana()
        if agenda:
            datos["agenda"] = agenda

        texto = await self._redactar(datos)
        try:
            from src.bot import bot as bot_ref

            for chat_id in await _chat_ids():
                await bot_ref.send_proactive_message(chat_id, texto)
            logger.info("WeeklyRetro: retro enviado")
        except Exception as e:  # noqa: BLE001
            logger.warning("WeeklyRetro: no pude enviar: %s", e)

    def _recopilar(self, ahora: datetime) -> dict:
        desde = (ahora - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
        commits: dict[str, int] = {}
        for repo in REPOS_ACTIVOS:
            datos = _gh(f"/repos/rufae/{repo}/commits?since={desde}&per_page=100")
            if isinstance(datos, list):
                commits[repo] = len(datos)
        return {"commits": commits, "desde": desde}

    async def _correos_enviados(self) -> str:
        try:
            from src.services.google_services_manager import google_services

            if not await google_services.initialize() or not google_services.is_ready:
                return ""
            res = await google_services.search_gmail(query="in:sent newer_than:7d", max_results=10)
            n = res.get("count") or len(res.get("messages") or [])
            if not n:
                return ""
            primeros = [str(m.get("subject", ""))[:45] for m in (res.get("messages") or [])[:4]]
            return f"{n} correos enviados — destacan: {', '.join(primeros)}"
        except Exception as e:  # noqa: BLE001
            logger.debug("WeeklyRetro: correo no disponible: %s", e)
            return ""

    async def _agenda_semana(self) -> str:
        try:
            from src.services.google_services_manager import google_services

            if not await google_services.initialize() or not google_services.is_ready:
                return ""
            res = await google_services.list_calendar_events(days=7, max_results=10)
            eventos = res.get("events") or []
            if not eventos:
                return ""
            lineas = [
                "%s — %s"
                % (
                    (e.get("start", "") or "")[5:16].replace("T", " "),
                    (e.get("title") or "")[:60],
                )
                for e in eventos[:8]
            ]
            return "\n".join(lineas)
        except Exception as e:  # noqa: BLE001
            logger.warning("WeeklyRetro: agenda no disponible: %s", e)
            return ""

    async def _redactar(self, datos: dict) -> str:
        lineas_commits = (
            ", ".join(f"{r}: {n}" for r, n in datos.get("commits", {}).items() if n)
            or "sin commits"
        )
        resumen_crudo = f"COMMITS (7 dias): {lineas_commits}"
        if datos.get("enviados"):
            resumen_crudo += "\nCORREO: " + datos["enviados"]
        if datos.get("agenda"):
            resumen_crudo += "\n\nAGENDA DE LA SEMANA ENTRANTE:\n" + datos["agenda"]

        prompt = (
            "Eres el asistente de un arquitecto de IA. Redacta su RETRO "
            "SEMANAL en espanol: maximo10 lineas, tono directo. Estructura: "
            "1) *Tu semana* (commits, con el repo mas activo); "
            "2) *Lo que viene* (agenda, priorizando lo importante); "
            "3) UNA sola frase de consejo para la semana entrante. "
            "Sin relleno, sin felicitar por nada automaticamente.\n\n" + resumen_crudo
        )
        try:
            req = urllib.request.Request(
                os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
                + "/v1/chat/completions",
                data=json.dumps(
                    {
                        "model": "gemma4:12b",
                        "messages": [{"role": "user", "content": prompt}],
                        "max_tokens": 450,
                        "reasoning_effort": "none",
                    }
                ).encode(),
                headers={"Content-Type": "application/json"},
            )

            def _llamar():
                with urllib.request.urlopen(req, timeout=300) as resp:
                    return json.loads(resp.read())

            datos_llm = await asyncio.to_thread(_llamar)
            texto = (datos_llm["choices"][0]["message"].get("content") or "").strip()
            if texto:
                return "📈 *Retro semanal*\n\n" + texto
        except Exception as e:  # noqa: BLE001
            logger.warning("WeeklyRetro: LLM no disponible: %s", e)
        return "📈 *Retro semanal*\n\n" + resumen_crudo


async def _chat_ids() -> list[int]:
    from src.database import db

    try:
        return await db.get_all_chat_ids() or []
    except Exception:  # noqa: BLE001
        return []
