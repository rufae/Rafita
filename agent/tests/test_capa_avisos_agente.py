"""La capa de avisos dentro del agente (bot + briefing)."""

from __future__ import annotations

import sys
from pathlib import Path

from src.bot import RafitaBot

LAB = Path(__file__).resolve().parents[2] / "scripts" / "lab"


def test_en_buffer_bufferiza(monkeypatch):
    sys.path.insert(0, str(LAB))
    sys.modules.pop("avisos", None)
    import avisos

    bufferizados = []
    monkeypatch.setattr(avisos, "decidir", lambda t: "buffer")
    monkeypatch.setattr(avisos, "poner_en_buffer", bufferizados.append)
    assert RafitaBot._en_buffer_si_corresponde("📡 hola") is True
    assert bufferizados == ["📡 hola"]


def test_en_buffer_directo_si_no_corresponde(monkeypatch):
    sys.path.insert(0, str(LAB))
    sys.modules.pop("avisos", None)
    import avisos

    monkeypatch.setattr(avisos, "decidir", lambda t: "directo")
    assert RafitaBot._en_buffer_si_corresponde("📡 hola") is False


def test_avisos_noche_del_briefing_vacia_el_buffer(tmp_path):
    """El briefing recoge y VACIA el buffer de la noche."""
    from src.services.automation_service import _avisos_noche

    buffer = tmp_path / "avisos-buffer.txt"
    buffer.write_text("aviso nocturno", encoding="utf-8")

    texto = _avisos_noche(ruta=buffer)
    assert texto == "aviso nocturno"
    assert not buffer.exists()  # vaciado


def test_avisos_noche_vacio_o_roto():
    from src.services.automation_service import _avisos_noche

    assert _avisos_noche(ruta=Path("/no/existe/buffer.txt")) == ""


def test_avisos_noche_sin_ruta_prueba_las_candidatas():
    """Rama ruta=None: prueba /data y <repo>/data (sin fichero -> "")."""
    from src.services.automation_service import _avisos_noche

    assert _avisos_noche() == ""


def test_avisos_noche_buffer_roto_devuelve_vacio():
    """Rama except (OSError): un buffer ilegible no rompe el briefing."""
    from src.services.automation_service import _avisos_noche

    class _RutaRota:
        def is_file(self):
            return True

        def read_text(self, encoding="utf-8"):
            raise OSError("disco roto")

        def unlink(self, missing_ok=False):
            pass

    assert _avisos_noche(ruta=_RutaRota()) == ""
