"""Jardinero Vectorial — mantenimiento semanal de la memoria RAG (2026-12).

El RAG de Obsidian crece solo (capturas, adjuntos, diarios): con el
tiempo aparecen notas duplicadas o casi duplicadas y chunks obsoletos.
Esto degrada la recuperacion silenciosamente (ruido en el top-k).

Este worker (domingos, antes de Eval RAG a las21:00):
1. Lee todos los chunks de la vector DB con sus embeddings.
2. Detecta clusteres de chunks con similitud coseno >= umbral (0.88)
   pertenecientes a NOTAS DISTINTAS (duplicados reales cross-nota) y
   notas sin recuperaciones recientes (usa last_retrieved_at /
   retrieval_count si existen; si no, indexed_at antiguo).
3. Fusiona cada clustere en una nota CANONICA con el modelo
   (gemma4:12b-64k) con instrucciones anti-alucinacion: conserva
   fechas, cifras y nombres literales; solo elimina redundancia.
4. Mueve las originales a `_archive/rag_compacted/` (NUNCA borra) y
   reindexa: borra sus chunks y anade la nota canonica.
5. Resumen por avisos.py.

Modos:
    --dry-run     analiza y reporta sin escribir ni mover nada
    --max N       limite de consolidaciones en esta ejecucion
    (las variables RAG_GARDENER_* configuran sin tocar codigo)

Entorno:
    RAG_GARDENER_ENABLED       default true
    RAG_GARDENER_SIM_THRESHOLD default0.88
    RAG_GARDENER_MAX_MERGES    default3   (protege CPU si GPU apagada)
    RAG_GARDENER_AGE_DAYS      default90  (notas sin uso desde hace X dias)
    RAG_GARDENER_MAX_CLUSTER   default6   (>= notas en un cluster = serie
                                            temporal, NO se fusiona)
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from src.config import settings

logger = logging.getLogger("rafita")

HABILITADO = os.environ.get("RAG_GARDENER_ENABLED", "true").lower() != "false"
UMBRAL_Coseno = float(os.environ.get("RAG_GARDENER_SIM_THRESHOLD", "0.88"))
MAX_MERGES_DEFECTO = int(os.environ.get("RAG_GARDENER_MAX_MERGES", "3"))
EDAD_DIAS = int(os.environ.get("RAG_GARDENER_AGE_DAYS", "90"))
# Un cluster con MAS notas que esto es una SERIE temporal (Radar IA
# diario, Briefings...), no duplicados: fusionarla destruiria el archivo.
MAX_CLUSTER_NOTAS = int(os.environ.get("RAG_GARDENER_MAX_CLUSTER", "6"))

ARCHIVO_DIR = "_archive/rag_compacted"

PROMPT_FUSION = (
    "Eres un archivista tecno. Fusiona las notas aportadas en UNA sola nota "
    "en espanol. Reglas estrictas:\n"
    "1. Conserva LITERALMENTE todas las fechas, cifras, nombres propios, "
    "rutas, enlaces y codigos. Nada de redondeos ni reinterpretaciones.\n"
    "2. NO inventes informacion que no este en las notas; si algo es "
    "ambiguo, mantenlo tal cual.\n"
    "3. Elimina SOLO redundancia (frases repetidas, solapes).\n"
    "4. Conserva el frontmatter YAML: unifica tags (sin duplicados) y "
    "anade `consolidated_from` (lista de rutas origen) y `updated_at`.\n"
    "5. Devuelve SOLO el markdown de la nota, sin comentarios."
)


def _coseno(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    punto = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(x * x for x in b) ** 0.5
    if na == 0 or nb == 0:
        return 0.0
    return float(punto / (na * nb))


_FECHA_RE = re.compile(r"(20\d{2}-\d{2}-\d{2})|(20\d{2}\d{2}\d{2})")


def _motivo_serie(cl: dict[str, Any]) -> str | None:
    """¿El cluster es una serie temporal en vez de duplicados?

    Dos señales: demasiadas notas, o nombres con FECHAS DISTINTAS
    (diarios/briefings/reports de dias distintos: registros distintos
    aunque el texto se parezca por la plantilla).
    """
    if len(cl["notas"]) > MAX_CLUSTER_NOTAS:
        return "demasiadas notas"
    fechas = set()
    for nota in cl["notas"]:
        for m in _FECHA_RE.finditer(Path(nota).name):
            fechas.add(m.group(1) or m.group(2))
    if len(fechas) >= 2:
        return "fechas distintas en los nombres"
    return None


def _frontmatter(ruta: Path) -> dict[str, Any]:
    """Extrae el frontmatter YAML basico (tags, title) sin dependencias."""
    try:
        texto = ruta.read_text(encoding="utf-8")
    except OSError:
        return {}
    if not texto.startswith("---"):
        return {}
    fin = texto.find("\n---", 3)
    if fin < 0:
        return {}
    bloque = texto[3:fin]
    meta: dict[str, Any] = {}
    tags: list[str] = []
    for linea in bloque.splitlines():
        if linea.startswith("tags:"):
            resto = linea[5:].strip()
            if resto.startswith("["):
                tags = [t.strip().strip("\"'") for t in resto[1:-1].split(",") if t.strip()]
            else:
                tags = [resto] if resto else []
        elif ":" in linea and not linea.startswith((" ", "\t")):
            clave, valor = linea.split(":", 1)
            meta[clave.strip()] = valor.strip().strip("\"'")
    if tags:
        meta["tags"] = tags
    return meta


def _escribir_nota(ruta: Path, front: dict[str, Any], cuerpo: str) -> None:
    lineas = ["---"]
    for clave, valor in front.items():
        if isinstance(valor, list):
            lineas.append(f"{clave}: [{', '.join(str(v) for v in valor)}]")
        else:
            lineas.append(f"{clave}: {valor}")
    lineas.append("---")
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text("\n".join(lineas) + "\n\n" + cuerpo.strip() + "\n", encoding="utf-8")


class RagGardener:
    """Analiza, fusiona y archiva con protecciones (dry-run y limites)."""

    def __init__(self) -> None:
        self.vault = Path(settings.obsidian_vault_path)

    # ── analisis ─────────────────────────────────────────────────────

    async def _chunks(self) -> dict[str, Any]:
        from src.utils.vector_manager import vector_db

        if not vector_db._initialized:
            await vector_db.initialize()
        coleccion = vector_db._collection
        if coleccion is None:
            return {}
        loop = asyncio.get_running_loop()
        resultado = await loop.run_in_executor(
            None, lambda: coleccion.get(include=["embeddings", "metadatas", "documents"])
        )
        return dict(resultado) if resultado else {}

    def _clusteres(self, datos: dict[str, Any]) -> list[dict[str, Any]]:
        """Pares de notas con chunks de alta similitud (duplicados)."""
        ids = datos.get("ids") or []
        embs = datos.get("embeddings") or []
        metas = datos.get("metadatas") or []
        if not ids or len(embs) != len(ids):
            return []

        # chunk -> nota
        notas: dict[str, list[int]] = {}
        for i, meta in enumerate(metas):
            nota = (meta or {}).get("note_path") or (meta or {}).get("filename") or ""
            if nota:
                notas.setdefault(nota, []).append(i)

        # similitud maxima entre cada par de notas (muestra acotada)
        nombres: list[str] = list(notas)
        pares: list[tuple[float, str, str]] = []
        for i in range(len(nombres)):
            for j in range(i + 1, len(nombres)):
                mejor = 0.0
                for a_idx in notas[nombres[i]][:12]:
                    for b_idx in notas[nombres[j]][:12]:
                        c = _coseno(embs[a_idx], embs[b_idx])
                        if c > mejor:
                            mejor = c
                if mejor >= UMBRAL_Coseno:
                    pares.append((mejor, nombres[i], nombres[j]))
        pares.sort(reverse=True)

        # agrupar en clusteres (union simple)
        clusteres: list[dict[str, Any]] = []
        padre: dict[str, str] = {n: n for n in nombres}

        def raiz(x: str) -> str:
            while padre[x] != x:
                padre[x] = padre[padre[x]]
                x = padre[x]
            return x

        for _sim, a, b in pares:
            ra, rb = raiz(a), raiz(b)
            if ra != rb:
                padre[rb] = ra
        grupos: dict[str, list[tuple[float, str]]] = {}
        for sim, a, b in pares:
            grupos.setdefault(raiz(a), []).append((sim, b))
        for raiz_grupo, miembros in grupos.items():
            integrantes = sorted({raiz_grupo} | {m[1] for m in miembros})
            mejor_sim = max(m[0] for m in miembros)
            clusteres.append({"notas": integrantes, "similitud": round(mejor_sim, 3)})
        clusteres.sort(key=lambda c: -c["similitud"])

        # anadir metadatos de uso si existen
        for cl in clusteres:
            usos = []
            for nota in cl["notas"]:
                idx = notas.get(nota) or []
                meta = metas[idx[0]] if idx else {}
                usos.append(
                    {
                        "nota": nota,
                        "retrieval_count": meta.get("retrieval_count"),
                        "last_retrieved_at": meta.get("last_retrieved_at"),
                        "indexed_at": meta.get("indexed_at"),
                    }
                )
            cl["uso"] = usos
            # obsolescencia: sin recuperaciones registradas y antigua
            obsoletas = []
            limite = datetime.now() - timedelta(days=EDAD_DIAS)
            for u in usos:
                if u["retrieval_count"] is None and u["indexed_at"]:
                    try:
                        if datetime.fromisoformat(str(u["indexed_at"])) < limite:
                            obsoletas.append(u["nota"])
                    except ValueError:
                        pass
            cl["obsoletas"] = obsoletas
        return clusteres

    # ── fusion ───────────────────────────────────────────────────────

    async def _fusionar(self, cl: dict[str, Any]) -> dict[str, Any]:
        from src.ollama_client import llm

        partes: list[str] = []
        front: dict[str, Any] = {}
        for nota in cl["notas"]:
            ruta = self.vault / nota
            if not ruta.is_file():
                continue
            texto = ruta.read_text(encoding="utf-8")
            partes.append(f"### NOTA {nota}\n{texto}")
            if not front:
                front = _frontmatter(ruta)
        if not partes:
            return {"ok": False, "motivo": "sin ficheros legibles"}

        fuente = "\n\n".join(partes)
        # limite de contexto prudente (GPU puede estar apagada)
        contenido = await llm.chat(
            messages=[
                {"role": "system", "content": PROMPT_FUSION},
                {"role": "user", "content": fuente[:60000]},
            ],
            max_tokens=3000,
        )
        if not contenido or not contenido.strip():
            return {"ok": False, "motivo": "el modelo devolvio vacio"}

        # extraer cuerpo sin frontmatter duplicado (el modelo lo regenera)
        cuerpo = contenido
        if cuerpo.startswith("---"):
            fin = cuerpo.find("\n---", 3)
            if fin > 0:
                cuerpo = cuerpo[fin + 4 :]

        consolidadas = [n for n in cl["notas"] if (self.vault / n).is_file()]
        principal = consolidadas[0]
        front["consolidated_from"] = consolidadas
        front["updated_at"] = datetime.now().isoformat(timespec="seconds")
        front["tags"] = sorted(set(front.get("tags") or []) | {"consolidated"})

        destino = self.vault / principal
        return {
            "ok": True,
            "principal": principal,
            "originales": consolidadas,
            "front": front,
            "cuerpo": cuerpo,
            "destino": destino,
        }

    async def _aplicar(self, resultado: dict[str, Any]) -> None:
        from src.utils.vector_manager import vector_db

        archivo = self.vault / ARCHIVO_DIR
        archivo.mkdir(parents=True, exist_ok=True)

        # 1) mover originales al archivo (sin borrado destructivo)
        movidas: list[str] = []
        for nota in resultado["originales"]:
            origen = self.vault / nota
            if not origen.is_file():
                continue
            destino_arch = archivo / Path(nota).name
            if destino_arch.exists():
                destino_arch = archivo / (
                    Path(nota).stem + f"_{int(datetime.now().timestamp())}" + Path(nota).suffix
                )
            shutil.move(str(origen), str(destino_arch))
            movidas.append(str(Path(nota)))

        # 2) escribir la nota canonica
        _escribir_nota(resultado["destino"], resultado["front"], resultado["cuerpo"])

        # 3) reindexar: chunks viejos fuera, nota canonica dentro
        for nota in movidas:
            try:
                await vector_db.delete_by_note_path(nota)
            except Exception as e:  # noqa: BLE001
                logger.warning("gardener: delete %s fallo: %s", nota, e)
        try:
            await vector_db.add_document(
                file_path=str(resultado["destino"].relative_to(self.vault)),
                content=resultado["cuerpo"],
                metadata={"consolidated": True},
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("gardener: reindex fallo: %s", e)

    # ── orquestacion ─────────────────────────────────────────────────

    async def run(self, dry_run: bool = False, max_merges: int | None = None) -> dict[str, Any]:
        if not HABILITADO:
            return {"ok": False, "motivo": "RAG_GARDENER_ENABLED=false"}
        limite = max_merges or MAX_MERGES_DEFECTO
        try:
            datos = await self._chunks()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "motivo": f"vector DB: {e}"}

        clusteres = self._clusteres(datos)
        # Duplicados REALES: pocas notas y sin fechas distintas en el
        # nombre. Series temporales (Radar IA, diarios, Briefings) nunca
        # se fusionan: solo se reportan.
        fusionables: list[dict[str, Any]] = []
        series: list[tuple[dict[str, Any], str]] = []
        for c in clusteres:
            motivo = _motivo_serie(c)
            if motivo:
                series.append((c, motivo))
            else:
                fusionables.append(c)
        resumen: dict[str, Any] = {
            "ok": True,
            "dry_run": dry_run,
            "chunks_total": len(datos.get("ids") or []),
            "clusteres": len(clusteres),
            "series_omitidas": len(series),
            "fusionalas": 0,
            "fallos": [],
            "detalle": [],
        }
        for serie, motivo in series:
            resumen["detalle"].append(
                f"[serie·{motivo}] {len(serie['notas'])} notas NO fusionadas "
                f"(sim {serie['similitud']}): "
                + ", ".join(Path(n).name for n in serie["notas"][:3])
                + "…"
            )
        for cl in fusionables[:limite]:
            if dry_run:
                # dry-run NO toca el modelo ni el vault: solo reporta el plan
                resumen["detalle"].append(
                    f"[dry-run] fusionaria {len(cl['notas'])} notas "
                    f"(sim {cl['similitud']}): " + ", ".join(Path(n).name for n in cl["notas"])
                )
                continue
            try:
                resultado = await self._fusionar(cl)
            except Exception as e:  # noqa: BLE001
                resumen["fallos"].append(str(e)[:120])
                continue
            if not resultado.get("ok"):
                resumen["fallos"].append(resultado.get("motivo", "fallo"))
                continue
            try:
                await self._aplicar(resultado)
                resumen["fusionalas"] += 1
                resumen["detalle"].append(
                    f"{Path(resultado['principal']).name} ← "
                    + ", ".join(Path(n).name for n in resultado["originales"])
                )
            except Exception as e:  # noqa: BLE001
                resumen["fallos"].append(str(e)[:120])

        return resumen

    def texto_resumen(self, resumen: dict[str, Any]) -> str:
        if not resumen.get("ok"):
            return f"🌱 Jardinero RAG — no se pudo ejecutar: {resumen.get('motivo')}"
        modo = "DRY-RUN " if resumen["dry_run"] else ""
        lineas = [
            f"🌱 Jardinero RAG — {modo}{resumen['fusionalas']} fusiones "
            f"(de {resumen['clusteres']} clústeres, {resumen['chunks_total']} chunks)"
        ]
        lineas += [f"  • {d}" for d in resumen["detalle"][:6]]
        if resumen.get("series_omitidas"):
            lineas.append(
                f"  ↷ {resumen['series_omitidas']} series temporales omitidas (no son duplicados)"
            )
        if resumen["fallos"]:
            lineas.append("  ⚠ " + "; ".join(resumen["fallos"][:3]))
        if not resumen["detalle"] and not resumen["fallos"]:
            lineas.append("  ✓ sin duplicados relevantes")
        return "\n".join(lineas)


async def main_cli() -> int:
    parser = argparse.ArgumentParser(description="Jardinero vectorial RAG")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--max", type=int, default=None)
    args = parser.parse_args()

    gardener = RagGardener()
    resumen = await gardener.run(dry_run=args.dry_run, max_merges=args.max)
    texto = gardener.texto_resumen(resumen)
    print(texto)
    try:
        sys.path.insert(0, "/workspace/scripts/lab")
        import avisos  # type: ignore

        # en dry-run solo log; el resumen real se envia (evita ruido)
        if not resumen.get("dry_run"):
            avisos.enviar_aviso(texto)
    except Exception as e:  # noqa: BLE001
        logger.warning("gardener: aviso no enviado: %s", e)
    return 0 if resumen.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main_cli()))
