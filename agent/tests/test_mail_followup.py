"""Tests del seguimiento de correo (automatización 5)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from src.utils import mail_followup as mf

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def test_parsear_fecha_rfc2822():
    d = mf._parsear_fecha("Mon, 05 Dec 2026 10:00:00 +0100")
    assert d is not None and d.year == 2026
    assert mf._parsear_fecha("no es fecha") is None
    assert mf._parsear_fecha("") is None


def test_limpiar_asunto():
    assert mf._limpiar_asunto("Re: Presupuesto") == "Presupuesto"
    assert mf._limpiar_asunto("RE:  hola") == "hola"
    assert mf._limpiar_asunto("Fwd: nota") == "nota"
    assert mf._limpiar_asunto("Asunto normal") == "Asunto normal"


# ---------------------------------------------------------------------------
# _promesas_pendientes
# ---------------------------------------------------------------------------


class _GmailFalso:
    def __init__(self, enviados, respuestas):
        self._enviados = enviados
        self._respuestas = respuestas
        self.consultas = []

    async def search_gmail(self, query, max_results=5):
        self.consultas.append(query)
        if "in:sent" in query:
            return {"messages": self._enviados}
        return {"messages": self._respuestas}


def _enviado(days: int, mid="e1", asunto="Presupuesto CV"):
    fecha = datetime.now(UTC) - timedelta(days=days)
    return {
        "id": mid,
        "subject": asunto,
        "to": "cliente@x.com",
        "date": fecha.strftime("%a, %d %b %Y %H:%M:%S +0000"),
        "snippet": "te lo paso en breve",
    }


async def test_promesa_sin_respuesta_es_pendiente():
    gmail = _GmailFalso([_enviado(3)], respuestas=[])
    worker = mf.MailFollowupWorker()
    pend = await worker._promesas_pendientes(gmail)
    assert len(pend) == 1
    assert "Presupuesto" in pend[0]
    assert "cliente@x.com" in pend[0]


async def test_promesa_con_respuesta_no_alerta():
    gmail = _GmailFalso([_enviado(3)], respuestas=[{"id": "r1", "subject": "Re: Presupuesto"}])
    worker = mf.MailFollowupWorker()
    assert await worker._promesas_pendientes(gmail) == []


async def test_enviado_sin_formula_de_promesa_aun_se_consulta():
    """El 'pass' del filtro: sin formula clara, aun asi se mira el hilo."""
    enviado = dict(_enviado(3))
    enviado["snippet"] = "un saludo cordial, sin compromiso"
    gmail = _GmailFalso([enviado], respuestas=[])
    worker = mf.MailFollowupWorker()
    # sin respuesta en el hilo -> sigue siendo pendiente (conservador)
    assert len(await worker._promesas_pendientes(gmail)) == 1


async def test_promesa_reciente_no_alerta_aun():
    gmail = _GmailFalso([_enviado(1)], respuestas=[])
    worker = mf.MailFollowupWorker()
    assert await worker._promesas_pendientes(gmail) == []


async def test_promesa_no_se_repite_dos_veces():
    gmail = _GmailFalso([_enviado(3)], respuestas=[])
    worker = mf.MailFollowupWorker()
    assert len(await worker._promesas_pendientes(gmail)) == 1
    # segunda pasada: dedup
    assert await worker._promesas_pendientes(gmail) == []


# ---------------------------------------------------------------------------
# _sin_leer y _revisar
# ---------------------------------------------------------------------------


async def test_sin_leer_lista_asunto_y_remitente():
    gmail = _GmailFalso(
        [], respuestas=[{"id": "u1", "subject": "Contrato pendiente", "from": "Ana <ana@x.com>"}]
    )
    worker = mf.MailFollowupWorker()
    salida = await worker._sin_leer(gmail)
    assert len(salida) == 1
    assert "Contrato" in salida[0] and "Ana" in salida[0]


async def test_revisar_no_envia_si_todo_limpio(monkeypatch):
    from src.services.google_services_manager import google_services

    async def _init():
        return True

    async def _search(query, max_results=5):
        return {"messages": []}

    monkeypatch.setattr(google_services, "initialize", _init)
    monkeypatch.setattr(type(google_services), "is_ready", True)
    monkeypatch.setattr(google_services, "search_gmail", _search)

    enviado = []

    class _Bot:
        async def send_proactive_message(self, chat_id, texto):
            enviado.append(texto)
            return True

    import src.bot as bot_mod

    monkeypatch.setattr(bot_mod, "bot", _Bot(), raising=False)

    async def _ids():
        return [7]

    monkeypatch.setattr(mf, "_chat_ids", _ids)

    worker = mf.MailFollowupWorker()
    await worker._revisar()
    assert enviado == []
    # y no vuelve a correr el mismo dia
    await worker._revisar()
    assert worker._ultimo_dia is not None


async def test_segundos_hasta_proximo_es_positivo():
    worker = mf.MailFollowupWorker()
    seg = worker._segundos_hasta_proximo()
    assert 60 <= seg <= 86400 + 60


# ---------------------------------------------------------------------------
# ciclo de vida del worker y ramas de error
# ---------------------------------------------------------------------------


async def test_start_y_stop_limpio():
    shutdown = __import__("asyncio").Event()
    worker = mf.MailFollowupWorker()
    await worker.start(shutdown)
    assert worker._task is not None
    await worker.stop()
    assert worker._task is None


async def test_run_loop_sale_con_shutdown():
    import asyncio

    shutdown = asyncio.Event()
    shutdown.set()
    worker = mf.MailFollowupWorker()
    worker._shutdown_event = shutdown
    await asyncio.wait_for(worker._run_loop(), timeout=5)


async def test_revisar_sin_gmail_no_revienta(monkeypatch):
    from src.services.google_services_manager import google_services

    async def _fallo():
        raise RuntimeError("gmail api caida")

    monkeypatch.setattr(google_services, "initialize", _fallo)
    worker = mf.MailFollowupWorker()
    await worker._revisar()  # no debe lanzar
    assert worker._ultimo_dia is None  # ni siquiera marco el dia


async def test_revisar_envia_cuando_hay_promesas(monkeypatch):
    from src.services.google_services_manager import google_services

    async def _init():
        return True

    async def _search(query, max_results=5):
        if "in:sent" in query:
            return {"messages": [_enviado(3)]}
        return {"messages": []}

    monkeypatch.setattr(google_services, "initialize", _init)
    monkeypatch.setattr(type(google_services), "is_ready", True)
    monkeypatch.setattr(google_services, "search_gmail", _search)

    enviado = []

    class _Bot:
        async def send_proactive_message(self, chat_id, texto):
            enviado.append(texto)
            return True

    import src.bot as bot_mod

    monkeypatch.setattr(bot_mod, "bot", _Bot(), raising=False)

    async def _ids():
        return [7]

    monkeypatch.setattr(mf, "_chat_ids", _ids)

    worker = mf.MailFollowupWorker()
    await worker._revisar()
    assert len(enviado) == 1
    assert "Promesas sin cumplir" in enviado[0]
    assert "Presupuesto" in enviado[0]


async def test_run_loop_itera_y_sale_por_shutdown(monkeypatch):
    """El loop espera al proximo tick, revisa y repite hasta el shutdown."""
    import asyncio

    shutdown = asyncio.Event()
    esperas = {"n": 0}

    class _AsyncioFalso:
        CancelledError = asyncio.CancelledError
        TimeoutError = TimeoutError

        async def wait_for(self, coro, timeout=None):
            coro.close()
            esperas["n"] += 1
            if esperas["n"] >= 2:
                shutdown.set()
                return
            raise TimeoutError

    worker = mf.MailFollowupWorker()
    worker._shutdown_event = shutdown

    revisados = {"n": 0}

    async def _revisar_fake():
        revisados["n"] += 1

    monkeypatch.setattr(worker, "_revisar", _revisar_fake)
    monkeypatch.setattr(mf, "asyncio", _AsyncioFalso())

    await asyncio.wait_for(worker._run_loop(), timeout=5)
    assert revisados["n"] == 1
    assert esperas["n"] == 2


async def test_revisar_si_gmail_no_listo_no_hace_nada(monkeypatch):
    from src.services.google_services_manager import google_services

    async def _init():
        return False

    monkeypatch.setattr(google_services, "initialize", _init)
    worker = mf.MailFollowupWorker()
    await worker._revisar()
    # ni marca el dia: la proxima pasada podra reintentar
    assert worker._ultimo_dia is None


async def test_chat_ids_devuelve_vacio_si_falla(monkeypatch):
    from src.database import db

    async def _fallo():
        raise RuntimeError("bd caida")

    monkeypatch.setattr(db, "get_all_chat_ids", _fallo)
    assert await mf._chat_ids() == []
