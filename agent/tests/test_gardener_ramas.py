"""Ramas restantes del Jardinero: _chunks, _fusionar tempranos, run real."""

from __future__ import annotations

# ── _chunks con vector DB real (falsa) ──────────────────────────────────


class _ColeccionFalsa:
    def __init__(self, datos=None):
        self._datos = datos or {
            "ids": ["a"],
            "embeddings": [[1.0]],
            "metadatas": [{"note_path": "x.md"}],
            "documents": ["hola"],
        }

    def get(self, include=None):
        return self._datos


class _VectorFalso:
    def __init__(self, inicializado=True, con_coleccion=True):
        self._initialized = inicializado
        self._collection = _ColeccionFalsa() if con_coleccion else None
        self.inicializadas = 0

    async def initialize(self):
        self.inicializadas += 1
        self._initialized = True
        self._collection = _ColeccionFalsa()


async def test_chunks_inicializa_si_hace_falta(monkeypatch):
    import src.utils.vector_manager as vm
    from src.workers.rag_gardener import RagGardener

    falso = _VectorFalso(inicializado=False)
    monkeypatch.setattr(vm, "vector_db", falso)

    datos = await RagGardener()._chunks()
    assert falso.inicializadas == 1
    assert datos["ids"] == ["a"]


async def test_chunks_sin_coleccion_devuelve_vacio(monkeypatch):
    import src.utils.vector_manager as vm
    from src.workers.rag_gardener import RagGardener

    falso = _VectorFalso(con_coleccion=False)
    monkeypatch.setattr(vm, "vector_db", falso)

    assert await RagGardener()._chunks() == {}


# ── run SIN dry-run: el camino completo de fusion ──────────────────────


async def test_run_real_fusiona_y_suma(tmp_path, monkeypatch):
    from src.workers.rag_gardener import RagGardener

    vault = tmp_path / "vault"
    (vault / "p").mkdir(parents=True)
    (vault / "p" / "a.md").write_text("# a", encoding="utf-8")

    g = RagGardener()
    monkeypatch.setattr(g, "vault", vault)

    datos = {
        "ids": ["a0", "b0"],
        "embeddings": [[1.0, 0.0], [0.99, 0.01]],
        "metadatas": [
            {"note_path": "p/a.md", "indexed_at": "2026-01-01T00:00:00"},
            {"note_path": "p/b.md", "indexed_at": "2026-01-01T00:00:00"},
        ],
        "documents": ["a", "b"],
    }

    async def chunks_ok():
        return datos

    aplicados = []

    async def fusion_ok(cl):
        return {
            "ok": True,
            "principal": "p/a.md",
            "originales": ["p/a.md", "p/b.md"],
            "front": {"tags": []},
            "cuerpo": "# consolidada",
            "destino": vault / "p" / "a.md",
        }

    async def aplicar_ok(resultado):
        aplicados.append(resultado["principal"])

    monkeypatch.setattr(g, "_chunks", chunks_ok)
    monkeypatch.setattr(g, "_fusionar", fusion_ok)
    monkeypatch.setattr(g, "_aplicar", aplicar_ok)

    resumen = await g.run(dry_run=False, max_merges=1)
    assert resumen["ok"] is True
    assert resumen["fusionalas"] == 1
    assert aplicados == ["p/a.md"]
    assert any("a.md" in d for d in resumen["detalle"])
    # el resumen de texto funciona con fusión real
    assert "1 fusiones" in g.texto_resumen(resumen)


async def test_run_con_fusion_fallida(tmp_path, monkeypatch):
    from src.workers.rag_gardener import RagGardener

    g = RagGardener()
    monkeypatch.setattr(g, "vault", tmp_path)

    datos = {
        "ids": ["a0", "b0"],
        "embeddings": [[1.0, 0.0], [1.0, 0.0]],
        "metadatas": [
            {"note_path": "x.md", "indexed_at": "2026-01-01T00:00:00"},
            {"note_path": "y.md", "indexed_at": "2026-01-01T00:00:00"},
        ],
        "documents": ["a", "b"],
    }

    async def chunks_ok():
        return datos

    # 1) el modelo lanza excepción -> fallo registrado
    async def fusion_excepcion(cl):
        raise RuntimeError("gpu apagada")

    monkeypatch.setattr(g, "_chunks", chunks_ok)
    monkeypatch.setattr(g, "_fusionar", fusion_excepcion)
    resumen = await g.run(max_merges=1)
    assert resumen["ok"] is True
    assert resumen["fusionalas"] == 0
    assert any("gpu apagada" in f for f in resumen["fallos"])

    # 2) el modelo devuelve no-ok -> fallo con motivo
    async def fusion_no_ok(cl):
        return {"ok": False, "motivo": "el modelo devolvio vacio"}

    monkeypatch.setattr(g, "_fusionar", fusion_no_ok)
    resumen = await g.run(max_merges=1)
    assert any("vacio" in f for f in resumen["fallos"])

    # 3) _aplicar falla -> fallo registrado, no lanza
    async def fusion_ok(cl):
        return {
            "ok": True,
            "principal": "x.md",
            "originales": ["x.md"],
            "front": {},
            "cuerpo": "c",
            "destino": tmp_path / "x.md",
        }

    async def aplicar_rota(resultado):
        raise OSError("disco lleno")

    monkeypatch.setattr(g, "_fusionar", fusion_ok)
    monkeypatch.setattr(g, "_aplicar", aplicar_rota)
    resumen = await g.run(max_merges=1)
    assert any("disco lleno" in f for f in resumen["fallos"])


async def test_run_vector_db_rota(tmp_path, monkeypatch):
    from src.workers.rag_gardener import RagGardener

    g = RagGardener()

    async def chunks_rota():
        raise RuntimeError("chroma caida")

    monkeypatch.setattr(g, "_chunks", chunks_rota)
    resumen = await g.run()
    assert resumen["ok"] is False
    assert "chroma caida" in resumen["motivo"]


# ── _fusionar: salidas tempranas ───────────────────────────────────────


async def test_fusionar_sin_ficheros_legibles(tmp_path, monkeypatch):
    from src.workers.rag_gardener import RagGardener

    g = RagGardener()
    monkeypatch.setattr(g, "vault", tmp_path)  # vault vacío

    resultado = await g._fusionar({"notas": ["no-existe.md"], "similitud": 0.9})
    assert resultado["ok"] is False
    assert "legibles" in resultado["motivo"]


async def test_fusionar_modelo_vacio(tmp_path, monkeypatch):
    from src.ollama_client import llm
    from src.workers.rag_gardener import RagGardener

    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "n.md").write_text("# nota", encoding="utf-8")

    g = RagGardener()
    monkeypatch.setattr(g, "vault", vault)

    async def chat_vacio(messages, max_tokens=None, **kw):
        return ""

    monkeypatch.setattr(llm, "chat", chat_vacio)
    resultado = await g._fusionar({"notas": ["n.md"], "similitud": 0.9})
    assert resultado["ok"] is False
    assert "vacio" in resultado["motivo"]


async def test_fusionar_quita_frontmatter_del_modelo(tmp_path, monkeypatch):
    """Si el modelo devuelve frontmatter, no se duplica en el cuerpo."""
    from src.ollama_client import llm
    from src.workers.rag_gardener import RagGardener

    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "n.md").write_text("---\ntags: [x]\n---\n# nota", encoding="utf-8")

    g = RagGardener()
    monkeypatch.setattr(g, "vault", vault)

    async def chat_con_fm(messages, max_tokens=None, **kw):
        return "---\ntags: [x, y]\n---\n# Cuerpo sin fm\nFecha: 2026-03-15"

    monkeypatch.setattr(llm, "chat", chat_con_fm)
    resultado = await g._fusionar({"notas": ["n.md"], "similitud": 0.9})
    assert resultado["ok"] is True
    assert not resultado["cuerpo"].startswith("---")
    assert "Fecha: 2026-03-15" in resultado["cuerpo"]
    assert resultado["front"]["consolidated_from"] == ["n.md"]


# ── _aplicar: colisiones de nombre y fallos de reindex ─────────────────


async def test_aplicar_colision_nombre_archivado(tmp_path, monkeypatch):
    """Si en el archivo ya existe el nombre, no sobreescribe."""
    import src.utils.vector_manager as vm
    from src.workers.rag_gardener import RagGardener

    vault = tmp_path / "vault"
    (vault / "p").mkdir(parents=True)
    (vault / "p" / "a.md").write_text("# orig", encoding="utf-8")
    archivo = vault / "_archive" / "rag_compacted"
    archivo.mkdir(parents=True)
    (archivo / "a.md").write_text("# ya archivada", encoding="utf-8")

    g = RagGardener()
    monkeypatch.setattr(g, "vault", vault)

    acciones = {"borradas": [], "anadidas": []}

    class _V:
        async def delete_by_note_path(self, ruta):
            acciones["borradas"].append(ruta)

        async def add_document(self, file_path, content, metadata=None):
            acciones["anadidas"].append(file_path)
            return {"success": True}

    monkeypatch.setattr(vm, "vector_db", _V())

    resultado = {
        "ok": True,
        "principal": "p/a.md",
        "originales": ["p/a.md"],
        "front": {"tags": []},
        "cuerpo": "# consolidada",
        "destino": vault / "p" / "a.md",
    }
    await g._aplicar(resultado)

    # la preexistente NO se pisa
    assert (archivo / "a.md").read_text(encoding="utf-8") == "# ya archivada"
    # pero hay otra con timestamp
    otros = [f for f in archivo.iterdir() if f.name != "a.md"]
    assert len(otros) == 1
    assert "consolidada" in (vault / "p" / "a.md").read_text(encoding="utf-8")


async def test_aplicar_reindex_falla_sin_romper(tmp_path, monkeypatch):
    import src.utils.vector_manager as vm
    from src.workers.rag_gardener import RagGardener

    vault = tmp_path / "vault"
    (vault / "p").mkdir(parents=True)
    (vault / "p" / "a.md").write_text("# orig", encoding="utf-8")

    g = RagGardener()
    monkeypatch.setattr(g, "vault", vault)

    class _V:
        async def delete_by_note_path(self, ruta):
            raise RuntimeError("chroma roto")

        async def add_document(self, file_path, content, metadata=None):
            raise RuntimeError("chroma roto")

    monkeypatch.setattr(vm, "vector_db", _V())

    resultado = {
        "ok": True,
        "principal": "p/a.md",
        "originales": ["p/a.md"],
        "front": {"tags": []},
        "cuerpo": "# consolidada",
        "destino": vault / "p" / "a.md",
    }
    # no lanza: los fallos de reindex se loguean
    await g._aplicar(resultado)
    assert "consolidada" in (vault / "p" / "a.md").read_text(encoding="utf-8")


# ── _frontmatter: casos raros ──────────────────────────────────────────


def test_frontmatter_roto_o_inexistente(tmp_path):
    from src.workers.rag_gardener import _frontmatter

    # archivo inexistente (OSError)
    assert _frontmatter(tmp_path / "no.md") == {}
    # sin cierre de frontmatter
    roto = tmp_path / "roto.md"
    roto.write_text("---\ntags: [a]\n# cuerpo sin cerrar", encoding="utf-8")
    assert _frontmatter(roto) == {}
    # tags en formato lista simple (sin corchetes)
    plano = tmp_path / "plano.md"
    plano.write_text("---\ntitle: x\ntags: simple\n---\n# c", encoding="utf-8")
    assert _frontmatter(plano)["tags"] == ["simple"]


# ── guard de series temporales (nunca fusionar) ────────────────────────


async def test_series_temporales_no_se_fusionan(tmp_path, monkeypatch):
    """Un clúster de70 notas diarias es una serie, no duplicados."""
    from src.workers.rag_gardener import RagGardener

    g = RagGardener()
    monkeypatch.setattr(g, "vault", tmp_path)

    # serie de30 notas diarias (todas muy similares entre sí)
    n = 30
    datos = {
        "ids": [f"n{i}" for i in range(n)],
        "embeddings": [[1.0, 0.0] for _ in range(n)],
        "metadatas": [
            {
                "note_path": f"Radar IA 2026-10-{i + 1:02d}.md",
                "indexed_at": "2026-01-01T00:00:00",
            }
            for i in range(n)
        ],
        "documents": ["x"] * n,
    }

    async def chunks_ok():
        return datos

    llamado = {"fusion": False}

    async def fusion_nunca(cl):
        llamado["fusion"] = True
        raise AssertionError("no debe fusionar series")

    monkeypatch.setattr(g, "_chunks", chunks_ok)
    monkeypatch.setattr(g, "_fusionar", fusion_nunca)

    resumen = await g.run(dry_run=False, max_merges=3)
    assert resumen["ok"] is True
    assert resumen["fusionalas"] == 0
    assert resumen["series_omitidas"] == 1
    assert llamado["fusion"] is False
    assert any("[serie" in d for d in resumen["detalle"])
    # el resumen lo comunica
    assert "series temporales omitidas" in g.texto_resumen(resumen)


async def test_cluster_pequeno_si_se_fusiona(tmp_path, monkeypatch):
    """Un clúster de2-3 notas (duplicado real) SÍ entra en la cola."""
    from src.workers.rag_gardener import RagGardener

    g = RagGardener()
    monkeypatch.setattr(g, "vault", tmp_path)

    datos = {
        "ids": ["a", "b"],
        "embeddings": [[1.0, 0.0], [1.0, 0.0]],
        "metadatas": [
            {"note_path": "Captura 1651.md", "indexed_at": "2026-01-01T00:00:00"},
            {"note_path": "Captura 1653.md", "indexed_at": "2026-01-01T00:00:00"},
        ],
        "documents": ["x", "y"],
    }

    async def chunks_ok():
        return datos

    async def fusion_ok(cl):
        return {
            "ok": True,
            "principal": "Captura 1651.md",
            "originales": ["Captura 1651.md", "Captura 1653.md"],
            "front": {"tags": []},
            "cuerpo": "# c",
            "destino": tmp_path / "Captura 1651.md",
        }

    aplicados = []

    async def aplicar_ok(r):
        aplicados.append(r["principal"])

    monkeypatch.setattr(g, "_chunks", chunks_ok)
    monkeypatch.setattr(g, "_fusionar", fusion_ok)
    monkeypatch.setattr(g, "_aplicar", aplicar_ok)

    resumen = await g.run(dry_run=False)
    assert resumen["fusionalas"] == 1
    assert resumen["series_omitidas"] == 0
    assert aplicados == ["Captura 1651.md"]


def test_motivo_serie_por_fechas_distintas():
    """Diarios con fechas distintas NO son duplicados (guard de fechas)."""
    from src.workers.rag_gardener import _motivo_serie

    diarios = {
        "notas": ["2026-09-26.md", "2026-09-27.md", "2026-10-19.md"],
        "similitud": 0.94,
    }
    assert _motivo_serie(diarios) == "fechas distintas en los nombres"

    # misma fecha (capturas duplicadas del mismo dia): SÍ fusionable
    capturas = {
        "notas": ["Captura 2026-10-05 1651.md", "Captura 2026-10-05 1653.md"],
        "similitud": 0.97,
    }
    assert _motivo_serie(capturas) is None

    # sin fechas en el nombre: fusionable
    sin_fecha = {"notas": ["Contrato.md", "Contrato (copia).md"], "similitud": 0.9}
    assert _motivo_serie(sin_fecha) is None

    # demasiadas notas aunque tengan la misma fecha
    grande = {"notas": ["Radar IA 2026-10-01.md"] * 7, "similitud": 0.99}
    # (lista de rutas repetidas: el tamano dispara el primer guard)
    grande = {"notas": [f"Radar {i}.md" for i in range(7)], "similitud": 0.99}
    assert _motivo_serie(grande) == "demasiadas notas"
