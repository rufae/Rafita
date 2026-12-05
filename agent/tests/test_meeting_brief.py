"""Tests del briefing de reunión (automatización 8)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from src.utils import meeting_brief as mb


def _tz():
    return ZoneInfo("Europe/Madrid")


# ---------------------------------------------------------------------------
# _gmail_query
# ---------------------------------------------------------------------------


def test_gmail_query_prefiere_asistentes():
    q = mb._gmail_query("Comité de arquitectura", ["ana@x.com", "luis@y.com"])
    assert "newer_than:30d" in q
    assert "from:ana@x.com" in q
    assert "from:luis@y.com" in q


def test_gmail_query_usa_palabras_del_titulo():
    q = mb._gmail_query("Revisión RAG producción", [])
    assert "newer_than:30d" in q
    assert "producción" in q  # RAG tiene3 letras: se descarta por el minimo


def test_gmail_query_sin_palabras_validas():
    assert mb._gmail_query("de la y", []) == ""


# ---------------------------------------------------------------------------
# _contexto
# ---------------------------------------------------------------------------


class _VectorFalso:
    async def query(self, texto, top_k=3, apply_threshold=True):
        return {
            "results": [
                {"note_path": "06-Diario/nota.md"},
                {"note_path": "06-Diario/nota.md"},  # duplicado -> se filtra
                {"note_path": "03-Proyectos/otra.md"},
            ]
        }


class _GmailFalso:
    is_ready = True

    async def initialize(self):
        return True

    async def search_gmail(self, query, max_results=3):
        return {
            "messages": [
                {"subject": "Presupuesto RAG", "from": "ana@x.com"},
                {"subject": "Sin asunto", "from": "luis@y.com"},
            ]
        }


async def test_contexto_incluye_titulo_asistentes_correos_y_vault():
    inicio = datetime.now(_tz()) + timedelta(minutes=45)
    ev = {
        "title": "Comité RAG",
        "start": inicio.isoformat(),
        "location": "Sala2",
        "description": "Decisiones de la fase2",
        "attendees": ["ana@x.com", "luis@y.com"],
    }
    texto = await mb.MeetingBriefWorker()._contexto(
        ev, inicio, datetime.now(_tz()), _VectorFalso(), _GmailFalso()
    )
    assert "Comité RAG" in texto
    assert "en 45 min" in texto or "en 44 min" in texto
    assert "Sala2" in texto
    assert "ana" in texto and "luis" in texto
    assert "Presupuesto RAG" in texto
    assert "06-Diario/nota.md" in texto and "03-Proyectos/otra.md" in texto
    assert "Decisiones" in texto


async def test_contexto_sin_nada_opcional_no_revienta():
    inicio = datetime.now(_tz()) + timedelta(minutes=10)
    ev = {"title": "Solo titulo", "start": inicio.isoformat()}

    class _GmailSin:
        async def search_gmail(self, **kw):
            return {"messages": []}

    class _VectorSin:
        async def query(self, *a, **kw):
            return {"results": []}

    texto = await mb.MeetingBriefWorker()._contexto(
        ev, inicio, datetime.now(_tz()), _VectorSin(), _GmailSin()
    )
    assert "Solo titulo" in texto
    assert "📧" not in texto
    assert "📒" not in texto


# ---------------------------------------------------------------------------
# _revisar: ventana, dedup y envio
# ---------------------------------------------------------------------------


async def _revisar_con(monkeypatch, eventos, worker=None):
    """Ejecuta _revisar con calendario/gmail/bot fakes; devuelve lo enviado."""
    enviado: list[tuple[int, str]] = []

    class _Cal:
        async def initialize(self):
            return True

        is_ready = True

        async def list_calendar_events(self, days=1, max_results=20):
            return {"events": eventos}

    monkeypatch.setattr(
        "src.services.google_services_manager.google_services", _Cal(), raising=False
    )

    from src.services.google_services_manager import google_services

    monkeypatch.setattr(google_services, "initialize", _Cal().initialize)
    monkeypatch.setattr(google_services, "is_ready", True, raising=False)
    monkeypatch.setattr(google_services, "list_calendar_events", _Cal().list_calendar_events)

    class _Vector:
        async def query(self, *a, **kw):
            return {"results": []}

    monkeypatch.setattr("src.utils.vector_manager.vector_db", _Vector(), raising=False)

    class _Bot:
        async def send_proactive_message(self, chat_id, texto):
            enviado.append((chat_id, texto))
            return True

    import src.bot as bot_mod

    monkeypatch.setattr(bot_mod, "bot", _Bot(), raising=False)

    async def fake_ids():
        return [7]

    monkeypatch.setattr(mb, "_chat_ids", fake_ids)

    worker = worker or mb.MeetingBriefWorker()
    await worker._revisar()
    return worker, enviado


async def test_revisar_avisa_solo_ventana_y_no_repite(monkeypatch):
    tz = _tz()
    ahora = datetime.now(tz)
    proxima = (ahora + timedelta(minutes=30)).isoformat()
    lejana = (ahora + timedelta(hours=5)).isoformat()
    pasada = (ahora - timedelta(hours=1)).isoformat()

    eventos = [
        {"id": "a", "title": "Cerca", "start": proxima},
        {"id": "b", "title": "Lejana", "start": lejana},
        {"id": "c", "title": "Pasada", "start": pasada},
        {"id": "malformado", "title": "X", "start": "no-fecha"},
    ]
    worker, enviado = await _revisar_con(monkeypatch, eventos)

    assert len(enviado) == 1
    assert "Cerca" in enviado[0][1]
    assert enviado[0][0] == 7
    assert "a" in worker._avisados

    # segunda pasada con el MISMO worker: dedup, no reenvia
    _, enviado2 = await _revisar_con(monkeypatch, eventos, worker)
    assert enviado2 == []


async def test_revisar_sin_calendario_no_revienta(monkeypatch):
    from src.services.google_services_manager import google_services

    async def _fallo():
        raise RuntimeError("api caida")

    async def _init():
        return False

    monkeypatch.setattr(google_services, "initialize", _init)
    worker = mb.MeetingBriefWorker()
    await worker._revisar()  # no debe lanzar
    assert worker._avisados == set()


async def test_contexto_usa_solo_correos_de_asistentes_reales():
    """Sin asistentes y sin palabras validas: no consulta Gmail."""
    llamadas = []

    class _Gmail:
        async def search_gmail(self, query, max_results=3):
            llamadas.append(query)
            return {"messages": []}

    inicio = datetime.now(_tz()) + timedelta(minutes=5)
    ev = {"title": "de la y", "start": inicio.isoformat()}
    await mb.MeetingBriefWorker()._contexto(
        ev, inicio, datetime.now(_tz()), _VectorFalso(), _Gmail()
    )
    assert llamadas == []


# ---------------------------------------------------------------------------
# ciclo de vida del worker y ramas de error
# ---------------------------------------------------------------------------


async def test_start_y_stop_cancelan_limpio():
    shutdown = asyncio.Event()
    worker = mb.MeetingBriefWorker()
    await worker.start(shutdown)
    assert worker._task is not None and not worker._task.done()
    await worker.stop()
    assert worker._task is None


async def test_run_loop_sale_con_shutdown_ya_puesto():
    shutdown = asyncio.Event()
    shutdown.set()
    worker = mb.MeetingBriefWorker()
    worker._shutdown_event = shutdown
    await asyncio.wait_for(worker._run_loop(), timeout=5)  # no debe colgarse


async def test_revisar_captura_excepcion_del_calendario(monkeypatch):
    from src.services.google_services_manager import google_services

    async def _init():
        return True

    async def _revienta(days=1, max_results=20):
        raise RuntimeError("quota del calendario")

    from src.services.google_services_manager import GoogleServicesManager

    monkeypatch.setattr(google_services, "initialize", _init)
    # is_ready es property: se shadowa en la clase
    monkeypatch.setattr(GoogleServicesManager, "is_ready", True)
    monkeypatch.setattr(google_services, "list_calendar_events", _revienta)
    worker = mb.MeetingBriefWorker()
    await worker._revisar()  # no debe lanzar
    assert worker._avisados == set()


async def test_contexto_tolera_fallos_de_gmail_y_vault():
    class _GmailRoto:
        async def search_gmail(self, query, max_results=3):
            raise RuntimeError("api de gmail caida")

    class _VectorRoto:
        async def query(self, *a, **kw):
            raise RuntimeError("chroma caido")

    inicio = datetime.now(_tz()) + timedelta(minutes=20)
    ev = {
        "title": "Comité de arquitectura IA",
        "start": inicio.isoformat(),
        "attendees": ["ana@x.com"],
        "description": "Hola",
    }
    texto = await mb.MeetingBriefWorker()._contexto(
        ev, inicio, datetime.now(_tz()), _VectorRoto(), _GmailRoto()
    )
    assert "Comité de arquitectura IA" in texto
    assert "📧" not in texto
    assert "📒" not in texto
    assert "Hola" in texto


# ---------------------------------------------------------------------------
# loop del worker (con asyncio controlado) y poda del set
# ---------------------------------------------------------------------------


async def test_run_loop_itera_y_sale_por_shutdown(monkeypatch):
    """El loop hace un tick, comprueba, espera el intervalo y repite."""
    shutdown = asyncio.Event()
    ticks = {"n": 0}

    esperas = {"n": 0}

    class _AsyncioFalso:
        CancelledError = asyncio.CancelledError
        TimeoutError = TimeoutError  # el builtin, como en asyncio >=3.11

        async def sleep(self, segundos):
            ticks["n"] += 1

        async def wait_for(self, coro, timeout=None):
            coro.close()  # no esperamos de verdad el evento
            esperas["n"] += 1
            if esperas["n"] >= 2:
                shutdown.set()
                return  # shutdown ya seteado -> el loop hace break
            raise TimeoutError  # primera espera: sigue el ciclo

    worker = mb.MeetingBriefWorker()
    worker._shutdown_event = shutdown

    revisados = {"n": 0}

    async def _revisar_fake():
        revisados["n"] += 1

    monkeypatch.setattr(worker, "_revisar", _revisar_fake)
    monkeypatch.setattr(mb, "asyncio", _AsyncioFalso())

    await asyncio.wait_for(worker._run_loop(), timeout=5)
    assert revisados["n"] == 2
    assert ticks["n"] == 2


async def test_revisar_poda_el_set_de_avisados(monkeypatch):
    """Mas de200 avisos: se poda para no crecer sin limite."""
    tz = _tz()
    ahora = datetime.now(tz)
    eventos = [
        {"id": "nuevo", "title": "Poda", "start": (ahora + timedelta(minutes=10)).isoformat()}
    ]
    worker, enviado = await _revisar_con(monkeypatch, eventos)
    worker._avisados = {f"e{i}" for i in range(201)}
    _, enviado2 = await _revisar_con(monkeypatch, eventos, worker)
    # el set se vacio y el evento "nuevo" vuelve a caber
    assert len(worker._avisados) <= 200
