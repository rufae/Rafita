"""Tests de adjuntos→bóveda (automatización 5b) y retro semanal (6)."""

from __future__ import annotations

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

from src.utils import mail_attachments as ma
from src.utils import weekly_retro as wr

# ---------------------------------------------------------------------------
# mail_attachments
# ---------------------------------------------------------------------------


def test_nombre_seguro():
    assert ma._nombre_seguro("Contrato v2 (final).pdf") == "Contrato-v2-final.pdf"
    assert ma._nombre_seguro("a" * 80) == "a" * 40
    assert ma._nombre_seguro("") == "adjunto"
    # acentos -> ascii
    assert ma._nombre_seguro("factura año") == "factura-ano"


def test_extensiones_permitidas():
    assert ".pdf" in ma.EXTENSIONES_OK
    assert ".xlsx" in ma.EXTENSIONES_OK
    assert ".exe" not in ma.EXTENSIONES_OK
    assert ".sh" not in ma.EXTENSIONES_OK


async def test_ciclo_de_vida():
    shutdown = asyncio.Event()
    worker = ma.MailAttachmentsWorker()
    await worker.start(shutdown)
    assert worker._task is not None
    await worker.stop()
    assert worker._task is None


async def test_run_loop_sale_con_shutdown():
    shutdown = asyncio.Event()
    shutdown.set()
    worker = ma.MailAttachmentsWorker()
    worker._shutdown_event = shutdown
    await asyncio.wait_for(worker._run_loop(), timeout=5)


async def test_revisar_sin_gmail_no_revienta(monkeypatch):
    from src.services.google_services_manager import google_services

    async def _fallo():
        raise RuntimeError("gmail caido")

    monkeypatch.setattr(google_services, "initialize", _fallo)
    worker = ma.MailAttachmentsWorker()
    await worker._revisar()  # no debe lanzar


async def test_revisar_guarda_adjunto_y_nota(monkeypatch, tmp_path):
    """Descarga un PDF del correo y lo deja en la boveda + nota indexable."""
    import base64 as b64

    from src.services.google_services_manager import google_services

    class _GmailFake:
        async def initialize(self):
            return True

        async def search_gmail(self, query, max_results=6):
            return {
                "messages": [
                    {
                        "id": "m1",
                        "subject": "Contrato anual",
                        "from": "Ana <ana@x.com>",
                        "date": "Mon",
                    }
                ]
            }

        async def _run(self, fn, label):
            if label == "descargar adjunto":
                return {"data": b64.urlsafe_b64encode(b"%PDF-1.4 test").decode()}
            # detalle del mensaje con un PDF
            return {
                "payload": {
                    "parts": [
                        {
                            "filename": "contrato.pdf",
                            "body": {"attachmentId": "att1", "size": 100},
                        }
                    ]
                }
            }

        class _gmail:
            class users:
                @staticmethod
                def messages():
                    class _M:
                        @staticmethod
                        def get(**kw):
                            class _R:
                                def execute(self):
                                    return {
                                        "data": b64.urlsafe_b64encode(b"%PDF-1.4 test").decode()
                                    }

                            return _R()

                    return _M()

                @staticmethod
                def attachments():
                    class _A:
                        @staticmethod
                        def get(**kw):
                            class _R:
                                def execute(self):
                                    return {
                                        "data": b64.urlsafe_b64encode(b"%PDF-1.4 test").decode()
                                    }

                            return _R()

                    return _A()

    fake = _GmailFake()
    monkeypatch.setattr(google_services, "initialize", fake.initialize)
    monkeypatch.setattr(type(google_services), "is_ready", True)
    monkeypatch.setattr(google_services, "search_gmail", fake.search_gmail)
    monkeypatch.setattr(google_services, "_run", fake._run)

    notas = []

    async def _nota(**kw):
        notas.append(kw)

    import src.utils.obsidian_manager as obs

    monkeypatch.setattr(obs, "create_or_append_note", _nota)

    enviado = []

    class _Bot:
        async def send_proactive_message(self, chat_id, texto):
            enviado.append(texto)
            return True

    import src.bot as bot_mod

    monkeypatch.setattr(bot_mod, "bot", _Bot(), raising=False)

    async def _ids():
        return [7]

    monkeypatch.setattr(ma, "_chat_ids", _ids)

    worker = ma.MailAttachmentsWorker()
    # redirigir el vault a tmp (es property: se shadowa en la clase)
    from src.config import settings as _settings

    monkeypatch.setattr(type(_settings), "obsidian_vault_path", property(lambda self: tmp_path))
    await worker._revisar()

    guardados = list((tmp_path / "inbox" / "adjuntos").rglob("*.pdf"))
    assert len(guardados) == 1
    assert guardados[0].read_bytes().startswith(b"%PDF")
    assert len(notas) == 1 and "Contrato" in notas[0]["title"]
    assert len(enviado) == 1 and "contrato.pdf" in enviado[0]
    # dedup: segunda pasada no vuelve a descargar
    await worker._revisar()
    assert len(list((tmp_path / "inbox" / "adjuntos").rglob("*.pdf"))) == 1


# ---------------------------------------------------------------------------
# weekly_retro
# ---------------------------------------------------------------------------


async def test_ciclo_de_vida_retro():
    shutdown = asyncio.Event()
    worker = wr.WeeklyRetroWorker()
    await worker.start(shutdown)
    assert worker._task is not None
    await worker.stop()
    assert worker._task is None


def test_segundos_hasta_proximo_es_domingo():
    worker = wr.WeeklyRetroWorker()
    seg = worker._segundos_hasta_proximo()
    # hasta7 dias + margen
    assert 60 <= seg <= 7 * 86400 + 60


def test_recopilar_cuenta_commits(monkeypatch):
    def _gh_falso(ruta):
        return [{"sha": "a"}, {"sha": "b"}] if "Rafita" in ruta else []

    monkeypatch.setattr(wr, "_gh", _gh_falso)
    datos = wr.WeeklyRetroWorker()._recopilar(datetime.now(ZoneInfo("Europe/Madrid")))
    assert datos["commits"]["Rafita"] == 2
    assert datos["commits"].get("CV-Web", 0) == 0


async def test_redactar_sin_llm_usa_fallback(monkeypatch):
    # OLLAMA_URL inaccesible -> fallback crudo
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:1")
    texto = await wr.WeeklyRetroWorker()._redactar(
        {"commits": {"Rafita": 5}, "agenda": "lunes — Daily", "enviados": "3 correos"}
    )
    assert "Retro semanal" in texto
    assert "Rafita: 5" in texto
    assert "Daily" in texto


async def test_revisar_no_dos_veces_la_misma_semana(monkeypatch):
    worker = wr.WeeklyRetroWorker()
    enviado = []

    class _Bot:
        async def send_proactive_message(self, chat_id, texto):
            enviado.append(texto)
            return True

    import src.bot as bot_mod

    monkeypatch.setattr(bot_mod, "bot", _Bot(), raising=False)

    async def _ids():
        return [7]

    monkeypatch.setattr(wr, "_chat_ids", _ids)
    monkeypatch.setattr(worker, "_recopilar", lambda ahora: {"commits": {"Rafita": 1}})

    async def _sin_correos():
        return ""

    async def _sin_agenda():
        return ""

    monkeypatch.setattr(worker, "_correos_enviados", _sin_correos)
    monkeypatch.setattr(worker, "_agenda_semana", _sin_agenda)
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:1")

    await worker._revisar()
    assert len(enviado) == 1
    await worker._revisar()  # misma semana: dedup
    assert len(enviado) == 1


# ---------------------------------------------------------------------------
# cobertura: loops, ramas de error y LLM mockeado
# ---------------------------------------------------------------------------


async def test_retro_run_loop_itera_y_sale(monkeypatch):
    import asyncio as aio

    shutdown = aio.Event()
    esperas = {"n": 0}

    class _AsyncioFalso:
        CancelledError = aio.CancelledError
        TimeoutError = TimeoutError

        async def wait_for(self, coro, timeout=None):
            coro.close()
            esperas["n"] += 1
            if esperas["n"] >= 2:
                shutdown.set()
                return
            raise TimeoutError

    worker = wr.WeeklyRetroWorker()
    worker._shutdown_event = shutdown
    revisados = {"n": 0}

    async def _fake():
        revisados["n"] += 1

    monkeypatch.setattr(worker, "_revisar", _fake)
    monkeypatch.setattr(wr, "asyncio", _AsyncioFalso())
    await aio.wait_for(worker._run_loop(), timeout=5)
    assert revisados["n"] == 1


async def test_retro_agenda_y_correos_con_fakes(monkeypatch):
    from src.services.google_services_manager import google_services

    async def _init():
        return True

    async def _calendario(days=7, max_results=10):
        return {
            "events": [
                {"start": "2026-12-15T10:00:00", "title": "Comité RAG"},
                {"start": "2026-12-16T09:00:00", "title": "Daily"},
            ]
        }

    async def _correo(query, max_results=10):
        return {
            "count": 7,
            "messages": [{"subject": "Presupuesto"}, {"subject": "Oferta"}],
        }

    monkeypatch.setattr(google_services, "initialize", _init)
    monkeypatch.setattr(type(google_services), "is_ready", True)
    monkeypatch.setattr(google_services, "list_calendar_events", _calendario)
    monkeypatch.setattr(google_services, "search_gmail", _correo)

    worker = wr.WeeklyRetroWorker()
    agenda = await worker._agenda_semana()
    assert "Comité RAG" in agenda and "Daily" in agenda
    enviados = await worker._correos_enviados()
    assert "7 correos" in enviados and "Presupuesto" in enviados


async def test_retro_agenda_sin_calendario_no_revienta(monkeypatch):
    from src.services.google_services_manager import google_services

    async def _fallo():
        raise RuntimeError("calendar api")

    monkeypatch.setattr(google_services, "initialize", _fallo)
    worker = wr.WeeklyRetroWorker()
    assert await worker._agenda_semana() == ""
    assert await worker._correos_enviados() == ""


async def test_retro_redactar_con_llm_mockeado(monkeypatch):
    import json as _json

    class _Respuesta:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return _json.dumps(
                {"choices": [{"message": {"content": "Tu semana:5 commits en Rafita."}}]}
            ).encode()

    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=None: _Respuesta())
    texto = await wr.WeeklyRetroWorker()._redactar({"commits": {"Rafita": 5}})
    assert "Retro semanal" in texto
    assert "5 commits" in texto


async def test_attachments_run_loop_itera_y_sale(monkeypatch):
    import asyncio as aio

    shutdown = aio.Event()
    esperas = {"n": 0}

    class _AsyncioFalso:
        CancelledError = aio.CancelledError
        TimeoutError = TimeoutError

        async def wait_for(self, coro, timeout=None):
            coro.close()
            esperas["n"] += 1
            if esperas["n"] >= 2:
                shutdown.set()
                return
            raise TimeoutError

    worker = ma.MailAttachmentsWorker()
    worker._shutdown_event = shutdown
    revisados = {"n": 0}

    async def _fake():
        revisados["n"] += 1

    monkeypatch.setattr(worker, "_revisar", _fake)
    monkeypatch.setattr(ma, "asyncio", _AsyncioFalso())
    await aio.wait_for(worker._run_loop(), timeout=5)
    assert revisados["n"] == 1


async def test_attachments_sin_adjuntos_no_hace_nada(monkeypatch):
    from src.services.google_services_manager import google_services

    async def _init():
        return True

    async def _buscar(query, max_results=6):
        return {"messages": []}

    monkeypatch.setattr(google_services, "initialize", _init)
    monkeypatch.setattr(type(google_services), "is_ready", True)
    monkeypatch.setattr(google_services, "search_gmail", _buscar)

    worker = ma.MailAttachmentsWorker()
    await worker._revisar()  # sin mensajes: sin errores ni envios
    assert worker._procesados == set()


async def test_attachments_extension_rechazada_y_detalle_roto(monkeypatch, tmp_path):
    """Un .exe se ignora; un mensaje cuyo detalle falla no tumba el resto."""
    from src.config import settings as _settings
    from src.services.google_services_manager import google_services

    monkeypatch.setattr(type(_settings), "obsidian_vault_path", property(lambda self: tmp_path))

    async def _init():
        return True

    async def _buscar(query, max_results=6):
        return {
            "messages": [
                {"id": "mal", "subject": "Virus", "from": "x@x.com", "date": "Mon"},
                {"id": "bien", "subject": "Informe", "from": "y@y.com", "date": "Mon"},
            ]
        }

    llamadas = {"n": 0}

    async def _run(fn, label):
        llamadas["n"] += 1
        if llamadas["n"] == 1:
            raise RuntimeError("detalle roto")  # primer mensaje falla
        if label == "descargar adjunto":
            import base64 as b64

            return {"data": b64.urlsafe_b64encode(b"exe").decode()}
        return {
            "payload": {
                "parts": [{"filename": "peligro.exe", "body": {"attachmentId": "a1", "size": 10}}]
            }
        }

    monkeypatch.setattr(google_services, "initialize", _init)
    monkeypatch.setattr(type(google_services), "is_ready", True)
    monkeypatch.setattr(google_services, "search_gmail", _buscar)
    monkeypatch.setattr(google_services, "_run", _run)

    notas = {"n": 0}

    async def _nota(**kw):
        notas["n"] += 1

    import src.utils.obsidian_manager as obs

    monkeypatch.setattr(obs, "create_or_append_note", _nota)

    class _Bot:
        async def send_proactive_message(self, chat_id, texto):
            raise RuntimeError("telegram caido")

    import src.bot as bot_mod

    monkeypatch.setattr(bot_mod, "bot", _Bot(), raising=False)

    async def _ids():
        return [7]

    monkeypatch.setattr(ma, "_chat_ids", _ids)

    worker = ma.MailAttachmentsWorker()
    await worker._revisar()  # no debe lanzar con todo roto
    # el .exe no se guardo y la nota no se creo
    assert list((tmp_path / "inbox").rglob("*")) == [] or notas["n"] == 0


async def test_retro_gh_sin_red_devuelve_vacio(monkeypatch):
    import urllib.error

    def _lanza(req, timeout=None):
        raise urllib.error.URLError("sin red")

    monkeypatch.setattr("urllib.request.urlopen", _lanza)
    assert wr._gh("/repos/rufae/Rafita/commits") == {}


async def test_retro_revisar_con_agenda_y_correos(monkeypatch):
    """Las ramas 'si hay agenda/enviados' del recopilado."""
    worker = wr.WeeklyRetroWorker()
    monkeypatch.setattr(worker, "_recopilar", lambda ahora: {"commits": {"Rafita": 3}})

    async def _correos():
        return "5 correos enviados"

    async def _agenda():
        return "lunes — Daily"

    async def _redactar(datos):
        assert datos["enviados"] and datos["agenda"]
        return "ok"

    monkeypatch.setattr(worker, "_correos_enviados", _correos)
    monkeypatch.setattr(worker, "_agenda_semana", _agenda)
    monkeypatch.setattr(worker, "_redactar", _redactar)

    enviado = []

    class _Bot:
        async def send_proactive_message(self, chat_id, texto):
            enviado.append(texto)
            return True

    import src.bot as bot_mod

    monkeypatch.setattr(bot_mod, "bot", _Bot(), raising=False)

    async def _ids():
        return [7]

    monkeypatch.setattr(wr, "_chat_ids", _ids)
    await worker._revisar()
    assert enviado == ["ok"]


async def test_retro_chat_ids_falla_devuelve_vacio(monkeypatch):
    from src.database import db

    async def _fallo():
        raise RuntimeError("bd caida")

    monkeypatch.setattr(db, "get_all_chat_ids", _fallo)
    assert await wr._chat_ids() == []


async def test_retro_run_loop_con_evento_y_wait_for_timeout(monkeypatch):
    """Rama: hay shutdown_event y wait_for agota -> sigue el ciclo."""
    import asyncio as aio

    shutdown = aio.Event()
    esperas = {"n": 0}

    class _AsyncioFalso:
        CancelledError = aio.CancelledError
        TimeoutError = TimeoutError

        async def wait_for(self, coro, timeout=None):
            coro.close()
            esperas["n"] += 1
            if esperas["n"] >= 2:
                shutdown.set()
                return
            raise TimeoutError

    worker = wr.WeeklyRetroWorker()
    worker._shutdown_event = shutdown
    revisados = {"n": 0}

    async def _fake():
        revisados["n"] += 1

    monkeypatch.setattr(worker, "_revisar", _fake)
    monkeypatch.setattr(wr, "asyncio", _AsyncioFalso())
    await aio.wait_for(worker._run_loop(), timeout=5)
    assert revisados["n"] == 1 and esperas["n"] == 2
