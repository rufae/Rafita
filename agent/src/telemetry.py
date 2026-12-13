"""Observabilidad LLMOps — trazas por llamada LLM en SQLite (2026-12).

Especificacion senior: trazabilidad granular por llamada para poder
responder "cuanto cuesta, cuanto tarda y que falla" en cualquier
momento, integrada con Meta-auditoria (scripts/lab/meta-auditoria.py)
y con la capa unica de avisos (scripts/lab/avisos.py).

Diseño:
- Tabla ``llm_traces`` en la BD principal de Rafita (WAL): el wrapper
  inserta sin bloquear el flujo principal (thread aparte + timeout).
- ``chat_con_ttft()`` hace la llamada en STREAMING interno para medir
  TTFT real y devuelve la respuesta integra al caller (sin cambios de
  comportamiento para quien llama).
- Agregaciones para la meta-auditoria: top-3 por contexto, caida de
  tok/s >25% vs media movil, tasa de error MCP >10%.
- ``alerta_reintentos_tool_call()``: aviso critico a los3 reintentos
  consecutivos de tool-calling (patron de bucle).

Entorno:
    LLM_TRACES_DB       ruta del SQLite (default: DB_PATH de Rafita)
    LLM_TRACES_ENABLED  "true"|"false" (default true)
    LLM_TRACES_MAX_CONTEXT  tokens de contexto para el ratio (default65536)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger("rafita")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS llm_traces (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    worker_name TEXT,
    host TEXT,                      -- gpu_tower | dell_cpu
    model TEXT,
    prompt_tokens INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    total_context_ratio REAL DEFAULT 0.0,   -- % sobre LLM_TRACES_MAX_CONTEXT
    ttft_ms INTEGER DEFAULT 0,
    total_latency_ms INTEGER DEFAULT 0,
    tokens_per_sec REAL DEFAULT 0.0,
    mcp_tools_called TEXT DEFAULT '[]',     -- JSON list
    tool_call_errors INTEGER DEFAULT 0,
    status TEXT DEFAULT 'ok'                -- ok | timeout | error
);
CREATE INDEX IF NOT EXISTS idx_llm_traces_ts ON llm_traces(timestamp);
CREATE INDEX IF NOT EXISTS idx_llm_traces_worker ON llm_traces(worker_name, timestamp);
CREATE INDEX IF NOT EXISTS idx_llm_traces_status ON llm_traces(status, timestamp);
"""

_max_contexto = int(os.environ.get("LLM_TRACES_MAX_CONTEXT", "65536"))
_habilitado = os.environ.get("LLM_TRACES_ENABLED", "true").lower() != "false"
_lock = asyncio.Lock()
_schema_creado = False


def _db_path() -> Path:
    explicita = os.environ.get("LLM_TRACES_DB", "").strip()
    if explicita:
        return Path(explicita)
    try:
        from src.config import settings

        return Path(settings.db_path)
    except Exception:  # noqa: BLE001 — entornos sin settings (tests)
        return Path("/tmp/llm_traces.db")


def _asegurar_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)


def _conexion() -> sqlite3.Connection:
    conn = sqlite3.connect(_db_path(), timeout=5.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    _asegurar_schema(conn)
    return conn


async def registrar_trace(trace: dict[str, Any]) -> None:
    """Inserta una traza sin bloquear el loop (thread aparte, timeout5s)."""
    if not _habilitado:
        return
    global _schema_creado

    def _insertar() -> None:
        global _schema_creado
        try:
            with _conexion() as conn:
                conn.execute(
                    """
                    INSERT INTO llm_traces (
                        timestamp, worker_name, host, model,
                        prompt_tokens, completion_tokens, total_context_ratio,
                        ttft_ms, total_latency_ms, tokens_per_sec,
                        mcp_tools_called, tool_call_errors, status
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        trace.get("timestamp") or datetime.now(UTC).isoformat(),
                        trace.get("worker_name", "unknown"),
                        trace.get("host", "unknown"),
                        trace.get("model", ""),
                        int(trace.get("prompt_tokens", 0) or 0),
                        int(trace.get("completion_tokens", 0) or 0),
                        round(float(trace.get("total_context_ratio", 0.0) or 0.0), 2),
                        int(trace.get("ttft_ms", 0) or 0),
                        int(trace.get("total_latency_ms", 0) or 0),
                        round(float(trace.get("tokens_per_sec", 0.0) or 0.0), 2),
                        json.dumps(trace.get("mcp_tools_called") or []),
                        int(trace.get("tool_call_errors", 0) or 0),
                        trace.get("status", "ok"),
                    ),
                )
                _schema_creado = True
        except Exception as e:  # noqa: BLE001 — la telemetria nunca rompe el chat
            logger.warning("llm_traces: no se pudo registrar la traza: %s", e)

    try:
        await asyncio.wait_for(asyncio.to_thread(_insertar), timeout=5.0)
    except TimeoutError:
        logger.warning("llm_traces: timeout insertando traza")
    except Exception as e:  # noqa: BLE001
        logger.warning("llm_traces: fallo insertando traza: %s", e)


async def chat_con_ttft(
    *,
    create_fn,
    params: dict[str, Any],
    worker_name: str,
    host: str,
    model: str,
    extra_body: dict[str, Any] | None = None,
    mcp_tools_called: list[str] | None = None,
    tool_call_errors: int = 0,
) -> tuple[str, dict[str, Any]]:
    """Llamada LLM con TTFT real via streaming interno.

    - ``create_fn(**params, stream=True, stream_options=..., extra_body=...)``
      debe devolver el stream (el caller lo inyecta desde su cliente).
    - Se devuelve la respuesta INTEGRA (content + usage) al caller: el
      streaming es un detalle interno de medicion.
    - Registra la traza en SQLite (WAL) sin bloquear.

    Returns:
        (content, trace)
    """
    params_stream = dict(params)
    params_stream["stream"] = True
    stream_options = dict(params_stream.get("stream_options") or {})
    stream_options["include_usage"] = True
    params_stream["stream_options"] = stream_options

    t0 = time.perf_counter()
    ttft_ms = 0
    partes: list[str] = []
    usage: dict[str, int] = {}
    status = "ok"
    primer_token = True

    try:
        stream = await create_fn(**params_stream, extra_body=extra_body)

        # Compatibilidad: si el backend/mock devolvio una respuesta
        # completa (sin streaming), se mide sin TTFT en vez de fallar.
        if not hasattr(stream, "__anext__"):
            content = ""
            choices = getattr(stream, "choices", None) or []
            if choices:
                content = choices[0].message.content or ""
            u = getattr(stream, "usage", None)
            if u is not None:
                usage = {
                    "prompt_tokens": getattr(u, "prompt_tokens", 0) or 0,
                    "completion_tokens": getattr(u, "completion_tokens", 0) or 0,
                }
            partes.append(content)
            total_ms = int((time.perf_counter() - t0) * 1000)
            completion = usage.get("completion_tokens", 0) or 0
            prompt = usage.get("prompt_tokens", 0) or 0
            seg = max(total_ms / 1000.0, 1e-6)
            trace = {
                "timestamp": datetime.now(UTC).isoformat(),
                "worker_name": worker_name,
                "host": host,
                "model": model,
                "prompt_tokens": prompt,
                "completion_tokens": completion,
                "total_context_ratio": round(
                    (prompt + completion) / max(_max_contexto, 1) * 100.0, 2
                ),
                "ttft_ms": 0,
                "total_latency_ms": total_ms,
                "tokens_per_sec": round(completion / seg, 2),
                "mcp_tools_called": mcp_tools_called or [],
                "tool_call_errors": tool_call_errors,
                "status": "ok",
            }
            try:
                asyncio.get_running_loop().create_task(registrar_trace(trace))
            except RuntimeError:
                pass
            return content, trace

        while True:
            try:
                chunk = await stream.__anext__()
            except StopAsyncIteration:
                break
            # usage llega en el ultimo chunk (include_usage)
            u = getattr(chunk, "usage", None)
            if u is not None:
                usage = {
                    "prompt_tokens": getattr(u, "prompt_tokens", 0) or 0,
                    "completion_tokens": getattr(u, "completion_tokens", 0) or 0,
                }
            if not getattr(chunk, "choices", None):
                continue
            delta = chunk.choices[0].delta
            texto = getattr(delta, "content", None) if delta else None
            if texto:
                if primer_token:
                    ttft_ms = int((time.perf_counter() - t0) * 1000)
                    primer_token = False
                partes.append(texto)
    except TimeoutError:
        status = "timeout"
        raise
    except Exception:
        status = "error"
        raise
    finally:
        total_ms = int((time.perf_counter() - t0) * 1000)
        completion = usage.get("completion_tokens", 0) or 0
        prompt = usage.get("prompt_tokens", 0) or 0
        seg = max(total_ms / 1000.0, 1e-6)
        trace = {
            "timestamp": datetime.now(UTC).isoformat(),
            "worker_name": worker_name,
            "host": host,
            "model": model,
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_context_ratio": round((prompt + completion) / max(_max_contexto, 1) * 100.0, 2),
            "ttft_ms": ttft_ms,
            "total_latency_ms": total_ms,
            "tokens_per_sec": round(completion / seg, 2),
            "mcp_tools_called": mcp_tools_called or [],
            "tool_call_errors": tool_call_errors,
            "status": status,
        }
        # fire-and-forget: la traza jamas retrasa la respuesta
        try:
            asyncio.get_running_loop().create_task(registrar_trace(trace))
        except RuntimeError:
            logger.debug("llm_traces: sin loop activo; traza no encolada")

    return "".join(partes), trace


# ── Agregaciones para Meta-auditoria (scripts/lab/meta-auditoria.py) ────


def _consultar(sql: str, params: tuple = ()) -> list[tuple]:
    try:
        with _conexion() as conn:
            return conn.execute(sql, params).fetchall()
    except Exception as e:  # noqa: BLE001
        logger.warning("llm_traces: consulta fallo: %s", e)
        return []


def agregar_meta_auditoria(dias: int = 30) -> dict[str, Any]:
    """Resumen para la meta-auditoria mensual.

    - top3 workers por consumo medio de contexto (%),
    - caidas de tok/s >25% respecto a la media movil por modelo,
    - tasa de errores de tool-calling >10%.
    """
    desde = datetime.now(UTC).timestamp() - dias * 86400
    desde_iso = datetime.fromtimestamp(desde, tz=UTC).isoformat()

    top_contexto = [
        {"worker": w, "contexto_medio": round(r or 0, 1)}
        for w, r in _consultar(
            """
            SELECT worker_name, AVG(total_context_ratio)
            FROM llm_traces WHERE timestamp >= ?
            GROUP BY worker_name ORDER BY 2 DESC LIMIT 3
            """,
            (desde_iso,),
        )
    ]

    caidas: list[dict[str, Any]] = []
    for modelo, actual, media in _consultar(
        """
        SELECT model,
               AVG(tokens_per_sec),
               (SELECT AVG(t2.tokens_per_sec) FROM llm_traces t2
                 WHERE t2.model = t1.model AND t2.status='ok')
        FROM llm_traces t1
        WHERE timestamp >= ? AND status='ok' AND tokens_per_sec > 0
        GROUP BY model
        """,
        (desde_iso,),
    ):
        if media and actual and actual < media * 0.75:
            caidas.append(
                {
                    "modelo": modelo,
                    "actual_tok_s": round(actual, 2),
                    "media_tok_s": round(media, 2),
                    "caida_pct": round((1 - actual / media) * 100, 1),
                }
            )

    errores_tool: list[dict[str, Any]] = []
    for total, errores, modelo in _consultar(
        """
        SELECT COUNT(*), SUM(tool_call_errors), model
        FROM llm_traces WHERE timestamp >= ?
        GROUP BY model HAVING COUNT(*) > 0
        """,
        (desde_iso,),
    ):
        tasa = (errores or 0) / max(total, 1)
        if tasa > 0.10:
            errores_tool.append({"modelo": modelo, "tasa_error_pct": round(tasa * 100, 1)})

    return {
        "top_workers_contexto": top_contexto,
        "caidas_tok_s": caidas,
        "errores_tool_calling": errores_tool,
    }


async def alerta_reintentos_tool_call(worker: str, consecutivos: int, umbral: int = 3) -> bool:
    """Aviso critico si hay >= umbral reintentos consecutivos de tool-call.

    Patron de bucle: el modelo no logra llamar la herramienta y el
    orquestador reintenta — sin alerta, es un silencio caro (minutos de
    latencia y RAM). Se avisa via avisos.py (capa unica).
    """
    if consecutivos < umbral:
        return False
    try:
        sys.path.insert(0, "/workspace/scripts/lab")
        import avisos  # type: ignore

        return bool(
            avisos.enviar_aviso(
                "🔁 *Bucle de tool-calling* — %s: %d reintentos consecutivos sin "
                "resolver. Revisa el modelo o la herramienta." % (worker, consecutivos)
            )
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("llm_traces: no se pudo enviar la alerta: %s", e)
        return False
