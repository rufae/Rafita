"""Guard de mensajes triviales en el orquestador (auditoria 2026-12).

Sin este guard, 'Responde unicamente con la palabra: hola' disparaba la
cadena de reintentos por embeddings (score0.69 con listar_skills) y el
orquestador forzaba la ejecucion de una tool que nadie pidio.
"""

from __future__ import annotations

from src.core.orchestrator import _mensaje_trivial


def test_saludos_son_triviales():
    for mensaje in ("hola", "Hola!", "buenas tardes", "Buenos dias.", "ok", "gracias", "hey"):
        assert _mensaje_trivial(mensaje), mensaje


def test_respuestas_meta_son_triviales():
    # el caso real que bucleo >10 min (2026-12-05)
    assert _mensaje_trivial("Responde unicamente con la palabra: hola")
    assert _mensaje_trivial("Responde la palabra: hola")
    assert _mensaje_trivial("contesta con una palabra: si")


def test_peticiones_reales_NO_son_triviales():
    for mensaje in (
        "apunta una tarea: comprar baterias",
        "busca en mi boveda el presupuesto de BuenaTierra",
        "resumen de mi dia por favor con todos los detalles de la agenda",
        "¿que tengo que hacer hoy? necesito la lista completa",
        "hola, ¿podrias enviarme el informe de ayer? gracias",
        "dime que tengo pendiente en el proyecto CV-Web de este mes",
    ):
        assert not _mensaje_trivial(mensaje), mensaje


def test_mensajes_vacios_o_largos_no_son_triviales():
    assert not _mensaje_trivial("")
    assert not _mensaje_trivial("   ")
    assert not _mensaje_trivial("hola " * 20)
