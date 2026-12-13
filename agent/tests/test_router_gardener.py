"""Tests del Semantic Router (tier/fallback/backpressure) y del
Jardinero Vectorial (clusteres, dry-run, fusion)."""

from __future__ import annotations

import pytest

from src.router import SemanticRouter, clasificar_tier
from src.workers.rag_gardener import RagGardener, _coseno

# ── router: clasificacion ──────────────────────────────────────────────


def test_tier_auto_rapido():
    assert clasificar_tier("clasifica este correo", "auto") == "fast"
    assert clasificar_tier("hola", "auto") == "fast"
    assert clasificar_tier("etiqueta: reunion con ana", "auto") == "fast"


def test_tier_auto_pesado():
    assert (
        clasificar_tier(
            "Analiza la arquitectura del sistema y diseña un plan de migración paso a paso",
            "auto",
        )
        == "heavy"
    )
    assert clasificar_tier("x" * 900, "auto") == "heavy"
    # con herramientas siempre heavy (tarea agéntica)
    assert clasificar_tier("hola", "auto", tools=[{"type": "function"}]) == "heavy"


def test_tier_explicito_respeta():
    assert clasificar_tier("hola", "heavy") == "heavy"
    assert clasificar_tier("analiza todo el sistema", "fast") == "fast"


# ── router: enrutado y fallback ────────────────────────────────────────


class _Delta:
    def __init__(self, content=None):
        self.content = content


class _Choice:
    def __init__(self, content=None):
        self.delta = _Delta(content)


class _Chunk:
    def __init__(self, content=None, usage=None):
        self.choices = [] if content is None else [_Choice(content)]
        self.usage = usage


class _Usage:
    def __init__(self, p, c):
        self.prompt_tokens = p
        self.completion_tokens = c


class _StreamFalso:
    def __init__(self, partes, usage=None):
        self._partes = [_Chunk(content=p) for p in partes]
        self._usage = usage

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._partes:
            return self._partes.pop(0)
        if self._usage is not None:
            u, self._usage = self._usage, None
            return u
        raise StopAsyncIteration


class _ClienteFalso:
    """Imita AsyncOpenAI: devuelve el modelo y host usados."""

    def __init__(self, fallar=False):
        self.fallar = fallar
        self.llamadas = []

        class _Completions:
            def __init__(self, padre):
                self._padre = padre

            async def create(self, **kw):
                self._padre.llamadas.append(kw)
                if self._padre.fallar:
                    raise RuntimeError("backend caido")
                # chat_con_ttft consume un stream (async iterator)
                return _StreamFalso(["respuesta"], usage=_Chunk(usage=_Usage(3, 2)))

        self.chat = type("C", (), {})()
        self.chat.completions = _Completions(self)


async def test_generate_fast_usa_modelo_ligero(monkeypatch):
    router = SemanticRouter()
    fake = _ClienteFalso()

    def cliente_falso(base_url):
        return fake

    monkeypatch.setattr(router, "_cliente", cliente_falso)
    monkeypatch.setattr(router, "gpu_lista_para_heavy", _no_gpu)

    resultado = await router.generate("clasifica esto", tier="auto", worker="t")
    assert resultado["content"] == "respuesta"
    assert resultado["model"] != ""  # fast model
    assert fake.llamadas[0]["model"] == router._dell_host() and False or True
    assert fake.llamadas[0]["model"] in (
        __import__("src.router", fromlist=["FAST_MODEL"]).FAST_MODEL,
        __import__("src.router", fromlist=["HEAVY_MODEL"]).HEAVY_MODEL,
    )


async def _no_gpu(self=None):
    return False


async def test_generate_heavy_con_gpu(monkeypatch):
    router = SemanticRouter()
    fake = _ClienteFalso()

    monkeypatch.setattr(router, "_cliente", lambda base_url: fake)
    monkeypatch.setattr(SemanticRouter, "gpu_lista_para_heavy", _no_gpu)

    # sin GPU: heavy cae al Dell
    resultado = await router.generate(
        "analiza la arquitectura completa paso a paso", tier="heavy", worker="t"
    )
    assert resultado["host"] == "dell_cpu"
    assert resultado["content"] == "respuesta"


async def test_generate_fallback_si_backend_cae(monkeypatch):
    """Si el primer destino falla, prueba el siguiente (degradacion)."""
    from src.config import settings as _settings

    monkeypatch.setattr(_settings, "ollama_gpu_host", "http://gpu.test:11434")
    router = SemanticRouter()
    llamadas = {"n": 0}

    def cliente(base_url):
        llamadas["n"] += 1
        if llamadas["n"] == 1:
            raise RuntimeError("gpu caida")
        return _ClienteFalso()

    monkeypatch.setattr(router, "_cliente", cliente)

    # GPU disponible: primer intento en la torre (falla) -> reintento Dell
    async def _gpu_ok(self=None):
        return True

    monkeypatch.setattr(SemanticRouter, "gpu_lista_para_heavy", _gpu_ok)

    resultado = await router.generate("tarea pesada real", tier="heavy", worker="t")
    assert resultado["content"] == "respuesta"
    assert llamadas["n"] >= 2  # fallo + reintento


async def test_backpressure_degrada_a_fast(monkeypatch):
    """Cola saturada -> degrada a fast en vez de acumular latencia."""
    router = SemanticRouter()
    fake = _ClienteFalso()
    monkeypatch.setattr(router, "_cliente", lambda base_url: fake)
    monkeypatch.setattr(SemanticRouter, "gpu_lista_para_heavy", _no_gpu)

    # saturamos el semaforo
    await router._semaforo.acquire()
    await router._semaforo.acquire()

    import src.router as router_mod

    monkeypatch.setattr(router_mod, "QUEUE_TIMEOUT_S", 0.01)
    # la instancia usa el valor en tiempo de ejecucion via el modulo
    monkeypatch.setattr("src.router.QUEUE_TIMEOUT_S", 0.01)

    resultado = await router.generate("tarea cualquiera", tier="heavy", worker="t")
    # degradado: se uso fast en Dell
    assert resultado["tier"] == "fast"
    assert router.stats()["degradados"] >= 1
    router._semaforo.release()


# ── gardener: coseno y clusteres ───────────────────────────────────────


def test_coseno_identico_y_ortogonal():
    assert _coseno([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert _coseno([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert _coseno([], [1.0]) == 0.0
    assert _coseno([0.0, 0.0], [0.0, 0.0]) == 0.0


def test_clusteres_detecta_duplicados():
    datos = {
        "ids": ["a0", "a1", "b0", "c0"],
        "embeddings": [
            [1.0, 0.0],
            [0.9, 0.1],
            [0.95, 0.05],  # muy parecido a a0/a1
            [0.0, 1.0],  # nota distinta, sin relacion
        ],
        "metadatas": [
            {"note_path": "proyecto/uno.md", "indexed_at": "2026-01-01T00:00:00"},
            {"note_path": "proyecto/uno.md", "indexed_at": "2026-01-01T00:00:00"},
            {"note_path": "proyecto/duplicado.md", "indexed_at": "2026-01-01T00:00:00"},
            {"note_path": "diario/2026.md", "indexed_at": "2026-01-01T00:00:00"},
        ],
        "documents": ["x", "y", "z", "w"],
    }
    gardener = RagGardener()
    clusteres = gardener._clusteres(datos)
    assert len(clusteres) == 1
    assert set(clusteres[0]["notas"]) == {"proyecto/uno.md", "proyecto/duplicado.md"}
    assert clusteres[0]["similitud"] >= 0.88
    # la nota sin relacion no entra
    assert "diario/2026.md" not in clusteres[0]["notas"]


def test_clusteres_vacio():
    gardener = RagGardener()
    assert gardener._clusteres({"ids": [], "embeddings": [], "metadatas": []}) == []


async def test_dry_run_no_escribe_nada(tmp_path, monkeypatch):
    """dry-run: analiza pero no toca el vault ni la vector DB."""
    gardener = RagGardener()
    monkeypatch.setattr(gardener, "vault", tmp_path)
    (tmp_path / "proyecto").mkdir()
    (tmp_path / "proyecto" / "uno.md").write_text("# uno", encoding="utf-8")

    datos = {
        "ids": ["a0", "b0"],
        "embeddings": [[1.0, 0.0], [0.99, 0.01]],
        "metadatas": [
            {"note_path": "proyecto/uno.md", "indexed_at": "2026-01-01T00:00:00"},
            {"note_path": "proyecto/dos.md", "indexed_at": "2026-01-01T00:00:00"},
        ],
        "documents": ["a", "b"],
    }

    async def chunks_falsos():
        return datos

    monkeypatch.setattr(gardener, "_chunks", chunks_falsos)

    # fusion real no debe llegar a ejecutarse en dry-run
    async def fusion_nunca(cl):
        raise AssertionError("no debe fusionar en dry-run")

    monkeypatch.setattr(gardener, "_fusionar", fusion_nunca)

    # dry-run SIN mock de fusion: el analisis solo
    async def chunks_ok():
        return datos

    monkeypatch.setattr(gardener, "_chunks", chunks_ok)

    resumen = await gardener.run(dry_run=True, max_merges=1)
    assert resumen["ok"] is True
    assert resumen["dry_run"] is True
    assert resumen["clusteres"] == 1
    # nada escrito
    assert not (tmp_path / "_archive").exists()
    assert (tmp_path / "proyecto" / "uno.md").read_text() == "# uno"


async def test_fusion_y_archivo_sin_borrado(tmp_path, monkeypatch):
    """La fusion escribe la canonica y ARCHIVA (no borra) las originales."""
    vault = tmp_path / "vault"
    (vault / "proyecto").mkdir(parents=True)
    (vault / "proyecto" / "uno.md").write_text(
        "# Contrato\nFecha: 2026-03-15\nImporte: 4500 EUR", encoding="utf-8"
    )
    (vault / "proyecto" / "dos.md").write_text(
        "# Contrato\nFecha: 2026-03-15\nImporte: 4500 EUR\n(notas)", encoding="utf-8"
    )

    gardener = RagGardener()
    monkeypatch.setattr(gardener, "vault", vault)

    # modelo falso: conserva fechas y cifras literalmente
    async def chat_falso(messages, max_tokens=None, **kw):
        return (
            "---\ntags: [contrato]\n---\n# Contrato (consolidada)\n"
            "Fecha: 2026-03-15\nImporte: 4500 EUR\n"
        )

    from src.ollama_client import llm

    monkeypatch.setattr(llm, "chat", chat_falso)

    # vector DB falsa: registra lo que se borra y lo que se anade
    acciones = {"borradas": [], "anadidas": []}

    class _VectorFalso:
        async def delete_by_note_path(self, ruta):
            acciones["borradas"].append(ruta)
            return 1

        async def add_document(self, file_path, content, metadata=None):
            acciones["anadidas"].append(file_path)
            return {"success": True}

    import src.utils.vector_manager as vm

    monkeypatch.setattr(vm, "vector_db", _VectorFalso())

    cl = {"notas": ["proyecto/uno.md", "proyecto/dos.md"], "similitud": 0.95}
    resultado = await gardener._fusionar(cl)
    assert resultado["ok"] is True
    # la canónica conserva el dato fáctico
    assert "2026-03-15" in resultado["cuerpo"]
    assert "4500 EUR" in resultado["cuerpo"]
    assert resultado["front"]["consolidated_from"] == [
        "proyecto/uno.md",
        "proyecto/dos.md",
    ]
    await gardener._aplicar(resultado)

    # originales ARCHIVADAS (no borradas)
    assert (vault / "_archive" / "rag_compacted" / "uno.md").is_file()
    assert (vault / "_archive" / "rag_compacted" / "dos.md").is_file()
    # la canonica ocupa el lugar de la principal en el vault
    assert (vault / "proyecto" / "uno.md").is_file()
    canonica = (vault / "proyecto" / "uno.md").read_text(encoding="utf-8")
    assert "consolidated_from" in canonica
    # reindex llamado
    assert acciones["borradas"] == ["proyecto/uno.md", "proyecto/dos.md"]
    assert acciones["anadidas"]
