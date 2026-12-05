#!/usr/bin/env python3
"""Automatizacion 2 — Eval RAG continuo de Rafita (regresiones invisibles).

Ejecuta el dataset de preguntas canario contra el RAG real (lectura),
compara con el snapshot de la semana anterior y avisa si:
  - alguna pregunta ya no recupera nada,
  - el score top-1 cae mas de un 25% (calidad de recuperacion),
  - el drift de chunks supera el 50% (reindexacion masiva).
El RAG se degrada SIN RUIDO: esto lo hace ruidoso.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import comun  # noqa: E402

SNAPSHOT = Path.home() / "lab-logs" / "eval-rag-snapshot.json"
UMBRAL_SCORE = 0.25  # caida relativa maxima admitida vs el snapshot
UMBRAL_DRIFT = 0.50  # fraccion de preguntas cuyos resultados cambiaron


def correr_runner() -> dict:
    out = subprocess.run(
        [
            "docker",
            "exec",
            "rafita-agent-core",
            "python3",
            "/workspace/scripts/lab/_eval_rag_runner.py",
        ],
        capture_output=True,
        text=True,
        timeout=600,
    )
    if out.returncode != 0:
        raise RuntimeError(f"runner fallo: {(out.stderr or out.stdout)[-400:]}")
    crudo = out.stdout
    if "@@JSON@@" in crudo:
        crudo = crudo.split("@@JSON@@", 1)[1]
    else:
        crudo = crudo.strip().splitlines()[-1]  # fallback: ultima linea
    return json.loads(crudo)


def main() -> int:
    try:
        datos = correr_runner()
    except Exception as e:  # noqa: BLE001
        texto = f"🚨 Eval RAG: no se pudo ejecutar\n{str(e)[:400]}"
        print(texto)
        comun.enviar_aviso(texto)
        return 1

    preguntas = datos["preguntas"]
    vacias = [p["pregunta"] for p in preguntas if p.get("n", 0) == 0]
    errores = [(p["pregunta"], p.get("error", "")) for p in preguntas if p.get("n", -1) == -1]
    con_resultados = [p for p in preguntas if p.get("n", 0) > 0]
    score_medio = (
        sum(p["top1_score"] for p in con_resultados) / len(con_resultados) if con_resultados else 0
    )
    ms_medio = sum(p.get("ms", 0) for p in preguntas) / max(len(preguntas), 1)

    problemas: list[str] = []
    if vacias:
        problemas.append(f"{len(vacias)} preguntas sin recuperar nada: " + "; ".join(vacias[:3]))
    if errores:
        problemas.append(f"{len(errores)} errores: " + errores[0][1][:120])

    # drift vs snapshot previo
    drift: str | None = None
    previo = json.loads(SNAPSHOT.read_text(encoding="utf-8")) if SNAPSHOT.is_file() else None
    if previo:
        cambios = 0
        comparadas = 0
        prev_por_p = {p["pregunta"]: p for p in previo.get("preguntas", [])}
        for p in preguntas:
            viejo = prev_por_p.get(p["pregunta"])
            if not viejo or not viejo.get("ids"):
                continue
            comparadas += 1
            overlap = len(set(viejo["ids"]) & set(p.get("ids", []))) / max(len(viejo["ids"]), 1)
            if overlap < (1 - UMBRAL_DRIFT):
                cambios += 1
        if comparadas:
            frac = cambios / comparadas
            if frac > 0.5:
                problemas.append(
                    f"drift alto: {cambios}/{comparadas} preguntas recuperan otros chunks "
                    "(¿reindexaste o cambiaste embeddings?)"
                )
            drift = f"{frac:.0%}"
        # caida de score
        prev_score = previo.get("score_medio", 0)
        if prev_score and score_medio and score_medio < prev_score * (1 - UMBRAL_SCORE):
            problemas.append(
                f"score top-1 {prev_score:.3f} → {score_medio:.3f} (calidad de recuperacion a la baja)"
            )

    resumen = (
        f"RAG: {len(con_resultados)}/{len(preguntas)} preguntas con resultados · "
        f"score top-1 medio {score_medio:.3f} · {ms_medio:.0f} ms"
        + (f" · drift {drift}" if drift else "")
        + f" · {datos.get('total_chunks', '?')} chunks"
    )

    if problemas:
        texto = (
            "📉 Eval RAG — regresión detectada\n\n- " + "\n- ".join(problemas) + "\n\n" + resumen
        )
        print(texto)
        comun.enviar_aviso(texto)
        # tambien se guarda el snapshot para no repetir el mismo aviso
        SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
        SNAPSHOT.write_text(json.dumps(datos), encoding="utf-8")
        return 1

    print("✅ " + resumen)
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT.write_text(json.dumps(datos), encoding="utf-8")
    if "--ok" in sys.argv:
        comun.enviar_aviso("📉→✅ Eval RAG: " + resumen)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
