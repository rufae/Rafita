"""El radar-ia pasa a seccion del briefing (reduccion de ruido 2026-12)."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from src.services import automation_service as auto


def test_radar_sin_fichero_devuelve_vacio(monkeypatch):
    class _SinFichero:
        def __init__(self, *a):
            pass

        def is_file(self):
            return False

    monkeypatch.setattr(auto, "Path", _SinFichero)
    assert auto._radar_ia_hoy() == ""


def test_radar_de_hoy_se_lee(monkeypatch):
    hoy = datetime.now(ZoneInfo("Europe/Madrid")).date().isoformat()

    class _Fichero:
        def __init__(self, *a):
            pass

        def is_file(self):
            return True

        def read_text(self, encoding="utf-8"):
            return f"{hoy}\n📡 Radar IA — test\n• noticia tool calling"

    monkeypatch.setattr(auto, "Path", _Fichero)
    texto = auto._radar_ia_hoy()
    assert "Radar IA" in texto and "tool calling" in texto


def test_radar_de_otro_dia_se_ignora(monkeypatch):
    class _Fichero:
        def __init__(self, *a):
            pass

        def is_file(self):
            return True

        def read_text(self, encoding="utf-8"):
            return "2020-01-01\n📡 Radar viejo"

    monkeypatch.setattr(auto, "Path", _Fichero)
    assert auto._radar_ia_hoy() == ""
