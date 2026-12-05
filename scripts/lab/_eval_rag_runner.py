#!/usr/bin/env python3
"""Runner del eval RAG — corre DENTRO del contenedor (repo en /workspace).

Para cada pregunta del dataset: recuperacion real contra Chroma via
vector_db.query(). Devuelve JSON por stdout. Solo LECTURA.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path


async def main() -> None:
    dataset_path = Path("/workspace/scripts/lab/eval-rag-dataset.json")
    preguntas = json.loads(dataset_path.read_text(encoding="utf-8"))

    from src.utils.vector_manager import vector_db

    await vector_db.initialize()

    salida = {"total_chunks": vector_db._collection.count(), "preguntas": []}
    for pregunta in preguntas:
        t0 = time.perf_counter()
        try:
            res = await vector_db.query(pregunta, top_k=3, apply_threshold=False)
            latencia = round((time.perf_counter() - t0) * 1000)
            resultados = res.get("results") or []

            def _clave(r: dict) -> str:
                return f"{r.get('note_path') or r.get('source') or ''}#{r.get('heading') or ''}"

            def _rel(r: dict) -> float:
                try:
                    return float(r.get("relevance") or r.get("score") or 0)
                except (TypeError, ValueError):
                    return 0.0

            salida["preguntas"].append(
                {
                    "pregunta": pregunta,
                    "n": len(resultados),
                    "top1_score": round(_rel(resultados[0]), 4) if resultados else 0.0,
                    "ids": [_clave(r) for r in resultados if _clave(r)],
                    "ms": latencia,
                }
            )
        except Exception as e:  # noqa: BLE001 — un fallo por pregunta no tumba el run
            salida["preguntas"].append(
                {"pregunta": pregunta, "n": -1, "top1_score": 0, "ids": [], "error": str(e)[:120]}
            )
    # marcador: el logging de src.* escribe antes en stdout
    print("@@JSON@@" + json.dumps(salida, ensure_ascii=False))


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
