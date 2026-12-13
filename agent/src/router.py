"""Semantic Router + Backpressure — enrutamiento por complejidad (2026-12).

En vez de mandar TUDO al modelo grande (o todo al pequeño), clasifica
cada tarea y la enruta:

    TIER_FAST  -> modelo ligero del Dell (clasificar, etiquetas de
                  Inbox Zero, resumenes cortos)
    TIER_HEAVY -> gemma4:12b-64k en la GPU de la torre (razonamiento,
                  MCP, Meeting brief, Retro semanal, contextos amplios)
                  con fallback automatico a Dell CPU

Ademas:
- **Backpressure**: un semaforo con timeout absorbe las ráfagas de n8n
  (si la cola supera ROUTER_QUEUE_TIMEOUT_S, degrada a FAST en vez de
  acumular latencia).
- **VRAM awareness**: antes de mandar carga pesada a la GPU consulta
  `/api/ps` (modelos residentes) y si no queda VRAM libre para el
  modelo pesado (p. ej. Whisper ocupando3.7GB), lo manda al Dell.
- **Trazas**: cada generate() pasa por telemetry.chat_con_ttft() con
  el host etiquetado (gpu_tower | dell_cpu) para la meta-auditoria.

Entorno:
    ROUTER_FAST_MODEL       default qwen2.5:3b-instruct
    ROUTER_HEAVY_MODEL      default gemma4:12b-64k
    ROUTER_MAX_CONCURRENCY  default2
    ROUTER_QUEUE_TIMEOUT_S  default60
    ROUTER_GPU_VRAM_TOTAL_GB default12
    ROUTER_GPU_VRAM_MIN_GB  default9  (VRAM libre minima para heavy en GPU)
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from typing import Any

from src.config import settings

logger = logging.getLogger("rafita")

FAST_MODEL = os.environ.get("ROUTER_FAST_MODEL", "qwen2.5:3b-instruct")
HEAVY_MODEL = os.environ.get("ROUTER_HEAVY_MODEL", "gemma4:12b-64k")
MAX_CONCURRENCY = int(os.environ.get("ROUTER_MAX_CONCURRENCY", "2"))
QUEUE_TIMEOUT_S = float(os.environ.get("ROUTER_QUEUE_TIMEOUT_S", "60"))
GPU_VRAM_TOTAL_GB = float(os.environ.get("ROUTER_GPU_VRAM_TOTAL_GB", "12"))
GPU_VRAM_MIN_GB = float(os.environ.get("ROUTER_GPU_VRAM_MIN_GB", "9"))

# Frases que delatan tarea pesada cuando tier="auto".
_PESADO_RE = re.compile(
    r"(razon|razona|analiz|compar|dis[eñ]a|planifica|arquitect|estrateg|"
    r"por que|explica a fondo|paso a paso|escribe el c[oó]digo|refactor|"
    r"diagnostica|revisa el |meeting|retro|briefing)",
    re.IGNORECASE,
)


def clasificar_tier(prompt: str, tier: str = "auto", tools: list | None = None) -> str:
    """Devuelve 'fast' | 'heavy'."""
    if tier in ("fast", "heavy"):
        return tier
    # Con herramientas o system prompt largo, la tarea es agéntica.
    if tools:
        return "heavy"
    texto = prompt or ""
    if len(texto) > 700 or _PESADO_RE.search(texto):
        return "heavy"
    return "fast"


class SemanticRouter:
    """Enrutador hibrido Dell CPU <-> Torre GPU con backpressure."""

    def __init__(self, llm: Any | None = None) -> None:
        self._llm = llm
        self._semaforo = asyncio.Semaphore(MAX_CONCURRENCY)
        self._clientes: dict[str, Any] = {}
        self._stats = {"fast": 0, "heavy_gpu": 0, "heavy_cpu": 0, "degradados": 0}

    # ── estado de la GPU ─────────────────────────────────────────────

    def _gpu_host(self) -> str:
        return (settings.ollama_gpu_host or "").strip().rstrip("/")

    async def vram_libre_gb(self) -> float | None:
        """VRAM libre de la torre via /api/ps (None = torre no disponible)."""
        host = self._gpu_host()
        if not host:
            return None
        try:
            import httpx

            async with httpx.AsyncClient(timeout=4.0) as hc:
                resp = await hc.get(f"{host}/api/ps")
                resp.raise_for_status()
                datos = resp.json()
            ocupado = sum(float(m.get("size_vram") or 0) for m in datos.get("models", [])) / (
                1024**3
            )
            return max(GPU_VRAM_TOTAL_GB - ocupado, 0.0)
        except Exception as e:  # noqa: BLE001
            logger.debug("router: /api/ps no disponible: %s", e)
            return None

    async def gpu_lista_para_heavy(self) -> bool:
        libre = await self.vram_libre_gb()
        if libre is None:
            return False
        return libre >= GPU_VRAM_MIN_GB

    # ── cliente por host ─────────────────────────────────────────────

    def _cliente(self, base_url: str) -> Any:
        if base_url not in self._clientes:
            from openai import AsyncOpenAI

            # Ollama no valida la clave; cualquier valor sirve.
            self._clientes[base_url] = AsyncOpenAI(
                base_url=f"{base_url}/v1", api_key="ollama", timeout=600.0
            )
        return self._clientes[base_url]

    def _dell_host(self) -> str:
        # OLLAMA_HOST del agente (http://x:11434) o el local por defecto.
        return (settings.ollama_host or "http://127.0.0.1:11434").rstrip("/")

    # ── llamada ──────────────────────────────────────────────────────

    async def generate(
        self,
        prompt: str,
        tier: str = "auto",
        tools: list[dict] | None = None,
        system: str | None = None,
        max_tokens: int | None = None,
        worker: str = "router",
    ) -> dict[str, Any]:
        """Enruta y genera. Devuelve {content, tier, host, model, trace}.

        Degradacion:
        - GPU sin VRAM suficiente -> heavy cae al Dell.
        - Cola saturada (timeout) -> degrada a fast en el Dell.
        - Fallo del modelo pesado -> reintenta en Dell con el mismo.
        """
        tier_final = clasificar_tier(prompt, tier, tools)
        mensajes: list[dict[str, str]] = []
        if system:
            mensajes.append({"role": "system", "content": system})
        mensajes.append({"role": "user", "content": prompt})

        # backpressure: espera corta; si no hay hueco, degrada a fast
        try:
            await asyncio.wait_for(self._semaforo.acquire(), timeout=QUEUE_TIMEOUT_S)
        except TimeoutError:
            self._stats["degradados"] += 1
            logger.warning("router: cola saturada — degradando a FAST")
            tier_final = "fast"
        try:
            return await self._generar(tier_final, mensajes, tools, max_tokens, worker)
        finally:
            self._semaforo.release()

    async def _generar(
        self,
        tier_final: str,
        mensajes: list[dict[str, str]],
        tools: list[dict] | None,
        max_tokens: int | None,
        worker: str,
    ) -> dict[str, Any]:
        from src.telemetry import chat_con_ttft

        intentos: list[tuple[str, str, str]] = []  # (host, modelo, etiqueta)
        if tier_final == "heavy" and await self.gpu_lista_para_heavy():
            intentos.append((self._gpu_host(), HEAVY_MODEL, "gpu_tower"))
            intentos.append((self._dell_host(), HEAVY_MODEL, "dell_cpu"))
        elif tier_final == "heavy":
            intentos.append((self._dell_host(), HEAVY_MODEL, "dell_cpu"))
        else:
            intentos.append((self._dell_host(), FAST_MODEL, "dell_cpu"))
            # si el rapido falla, degradacion al modelo ya probado
            intentos.append((self._dell_host(), HEAVY_MODEL, "dell_cpu"))

        ultimo_error: Exception | None = None
        for host, modelo, etiqueta in intentos:
            if not host:
                continue
            try:
                cliente = self._cliente(host)

                async def _create(_c=cliente, **kw):
                    return await _c.chat.completions.create(**kw)

                content, trace = await chat_con_ttft(
                    create_fn=_create,
                    params={
                        "model": modelo,
                        "messages": mensajes,
                        "max_tokens": max_tokens or settings.llm_max_tokens,
                        "temperature": settings.llm_temperature,
                        **({"tools": tools} if tools else {}),
                    },
                    worker_name=worker,
                    host=etiqueta,
                    model=modelo,
                )
                clave_stat = (
                    "heavy_gpu"
                    if etiqueta == "gpu_tower"
                    else ("heavy_cpu" if modelo == HEAVY_MODEL else "fast")
                )
                self._stats[clave_stat] = self._stats.get(clave_stat, 0) + 1
                return {
                    "content": content,
                    "tier": tier_final,
                    "host": etiqueta,
                    "model": modelo,
                    "trace": trace,
                }
            except Exception as e:  # noqa: BLE001
                ultimo_error = e
                logger.warning(
                    "router: %s/%s fallo (%s) — probando siguiente destino",
                    etiqueta,
                    modelo,
                    str(e)[:80],
                )
                continue

        raise RuntimeError(f"router: todos los destinos fallaron ({ultimo_error})")

    def stats(self) -> dict[str, Any]:
        return dict(self._stats)


# Instancia unica (se inyecta donde se necesite).
router = SemanticRouter()
