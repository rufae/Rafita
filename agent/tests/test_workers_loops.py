"""Todos los workers del lab: el camino del loop SIN shutdown_event.

Cubre la rama `else: await asyncio.sleep(...)` de los cuatro workers
(asyncio simulado; el CancelledError propaga y sale del loop).
"""

from __future__ import annotations

import asyncio

import pytest

from src.utils import mail_attachments as ma
from src.utils import mail_followup as mf
from src.utils import meeting_brief as mb
from src.utils import weekly_retro as wr

WORKERS = [
    (mf.MailFollowupWorker, mf),
    (mb.MeetingBriefWorker, mb),
    (ma.MailAttachmentsWorker, ma),
    (wr.WeeklyRetroWorker, wr),
]


@pytest.mark.parametrize("clase,modulo", WORKERS)
async def test_loop_sin_shutdown_duerme_y_propaga(clase, modulo, monkeypatch):
    worker = clase()
    worker._shutdown_event = None  # sin evento: rama del else

    class _AsyncioFalso:
        CancelledError = asyncio.CancelledError
        TimeoutError = TimeoutError

        async def sleep(self, segundos):
            assert segundos >= 60  # espera razonable hacia el proximo tick
            raise asyncio.CancelledError

        async def wait_for(self, coro, timeout=None):
            coro.close()
            raise TimeoutError

    monkeypatch.setattr(modulo, "asyncio", _AsyncioFalso())
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(worker._run_loop(), timeout=5)
