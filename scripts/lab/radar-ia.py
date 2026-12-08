#!/usr/bin/env python3
"""Automatizacion 10 — Radar de novedades de IA (todo tipo, foco TOOL CALLS).

Fuentes: Hacker News, arXiv, Reddit (LocalLLaMA), feeds RSS de blogs
clave y releases de GitHub de los proyectos que importan. Puntua por
relevancia (con bonus enorme a tool calling / function calling / MCP /
agents) y resume los TOP con IA local por que le importan al usuario.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
import comun  # noqa: E402

UA = {"User-Agent": "rafita-radar/1.0 (personal news aggregator)"}

# Temas del usuario: TODO tipo de IA puntua, tool-calls pesa el doble.
PESOS = {
    "tool calling": 5,
    "function calling": 5,
    "tool use": 5,
    "mcp": 5,
    "model context protocol": 5,
    "tools": 3,
    "agent": 3,
    "agentic": 3,
    "rag": 4,
    "retrieval": 3,
    "embedding": 3,
    "vector": 2,
    "llm": 2,
    "large language model": 2,
    "inference": 2,
    "serving": 2,
    "quantization": 2,
    "gguf": 2,
    "fine-tun": 2,
    "benchmark": 2,
    "multimodal": 2,
    "reasoning": 2,
    "prompt": 2,
    "evaluation": 2,
    "openai": 1,
    "anthropic": 1,
    "claude": 2,
    "gemini": 1,
    "gpt": 1,
    "llama": 1,
    "ollama": 2,
    "vllm": 2,
    "langchain": 1,
    "llamaindex": 1,
    "safety": 1,
    "prompt injection": 4,
    "jailbreak": 2,
}

FEEDS_RSS = [
    ("Simon Willison", "https://simonwillison.net/atom/everything/"),
    ("OpenAI News", "https://openai.com/news/rss.xml"),
    ("LangChain Blog", "https://blog.langchain.dev/rss/"),
    ("HuggingFace Blog", "https://huggingface.co/blog/feed.xml"),
    ("Google AI", "https://blog.google/technology/ai/rss/"),
]

REPOS_GITHUB = [
    "ollama/ollama",
    "vllm-project/vllm",
    "modelcontextprotocol/python-sdk",
    "langchain-ai/langchain",
    "huggingface/transformers",
    "openai/openai-python",
    "run-llama/llama_index",
]


def _get(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except (urllib.error.URLError, TimeoutError) as e:
        print(f"  (fuente no disponible: {url.split('/')[2]}: {e})", file=sys.stderr)
        return b""


def puntuar(texto: str) -> int:
    bajo = texto.lower()
    total = 0
    for tema, peso in PESOS.items():
        if tema in bajo:
            total += peso
    return total


def desde_hn(horas: int = 30) -> list[dict]:
    desde = int((datetime.now(UTC) - timedelta(hours=horas)).timestamp())
    url = "https://hn.algolia.com/api/v1/search?" + urllib.parse.urlencode(
        {
            "query": "AI OR LLM OR agent OR RAG OR MCP",
            "tags": "story",
            "numericFilters": f"created_at_i>{desde},points>25",
        }
    )
    datos = json.loads(_get(url) or b"{}")
    return [
        {
            "titulo": h.get("title", ""),
            "url": h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID')}",
            "fuente": "HN",
            "puntos": h.get("points", 0),
        }
        for h in datos.get("hits", [])
    ]


def desde_arxiv() -> list[dict]:
    consulta = urllib.parse.quote('catid:cs.CL OR catid:cs.AI AND (abs:"tool" OR abs:"agent")')
    url = f"http://export.arxiv.org/api/query?search_query={consulta}&sortBy=submittedDate&sortOrder=descending&max_results=15"
    crudo = _get(url)
    if not crudo:
        return []
    raiz = ET.fromstring(crudo)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    salida = []
    for entry in raiz.findall("a:entry", ns):
        salida.append(
            {
                "titulo": re.sub(r"\s+", " ", entry.findtext("a:title", "", ns)).strip(),
                "url": entry.findtext("a:id", "", ns),
                "fuente": "arXiv",
                "puntos": 0,
            }
        )
    return salida


def desde_reddit(sub: str = "LocalLLaMA") -> list[dict]:
    # la API JSON bloquea scripts; el RSS de old.reddit sigue funcionando
    crudo = _get(f"https://old.reddit.com/r/{sub}/top/.rss")
    if not crudo:
        return []
    try:
        raiz = ET.fromstring(crudo)
    except ET.ParseError:
        return []
    salida = []
    for entry in raiz.iter():
        if entry.tag.split("}")[-1] != "entry":
            continue
        titulo = ""
        enlace = ""
        for hijo in entry:
            tag = hijo.tag.split("}")[-1]
            if tag == "title" and hijo.text:
                titulo = hijo.text.strip()
            if tag == "link":
                enlace = hijo.attrib.get("href", "")
        if titulo:
            salida.append(
                {"titulo": titulo[:140], "url": enlace, "fuente": f"r/{sub}", "puntos": 0}
            )
    return salida


def desde_rss() -> list[dict]:
    salida = []
    for nombre, url in FEEDS_RSS:
        crudo = _get(url)
        if not crudo:
            continue
        try:
            raiz = ET.fromstring(crudo)
        except ET.ParseError:
            continue
        for item in raiz.iter():
            if item.tag.split("}")[-1] not in ("entry", "item"):
                continue
            titulo = ""
            enlace = ""
            for hijo in item:
                tag = hijo.tag.split("}")[-1]
                if tag == "title" and hijo.text:
                    titulo = hijo.text.strip()
                if tag == "link":
                    enlace = hijo.attrib.get("href") or (hijo.text or "").strip()
                if tag == "id" and not enlace and hijo.text:
                    enlace = hijo.text.strip()
            if titulo:
                salida.append(
                    {"titulo": titulo[:140], "url": enlace, "fuente": nombre, "puntos": 0}
                )
    return salida


def desde_releases() -> list[dict]:
    salida = []
    for repo in REPOS_GITHUB:
        datos = json.loads(
            _get(f"https://api.github.com/repos/{repo}/releases?per_page=3") or b"[]"
        )
        if not isinstance(datos, list):
            continue
        for rel in datos[:2]:
            if rel.get("draft") or rel.get("prerelease"):
                continue
            salida.append(
                {
                    "titulo": f"{repo.split('/')[1]} {rel.get('tag_name', '')}: {(rel.get('name') or '')[:80]}",
                    "url": rel.get("html_url", ""),
                    "fuente": "GitHub",
                    "puntos": 0,
                }
            )
    return salida


def resumen_ia(items: list[dict]) -> str:
    """Resumen 'por que te importa' con el LLM local (sin thinking)."""
    listado = "\n".join(f"- [{i['fuente']}] {i['titulo']} {i['url']}" for i in items)
    prompt = (
        "Eres el radar de noticias de un arquitecto de IA. Le interesan SOLO "
        "novedades con impacto practico: tool calling/function calling/MCP, "
        "agentes, RAG, inferencia local, LLMs nuevos y seguridad de IA.\n\n"
        "Estas son las novedades de hoy. Devuelve 3-5 lineas, una por noticia "
        "que VALGA la pena descartar el resto. Formato: '• titulo corto — "
        "por que le importa a el (1 frase)'. Sin saludo, sin relleno.\n\n" + listado
    )
    try:
        req = urllib.request.Request(
            os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
            + "/v1/chat/completions",
            data=json.dumps(
                {
                    "model": "gemma4:12b",
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": 450,
                    "temperature": 0.3,
                    "reasoning_effort": "none",
                }
            ).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=180) as resp:
            datos = json.loads(resp.read())
        texto = (datos["choices"][0]["message"].get("content") or "").strip()
        if texto:
            return texto
    except Exception as e:  # noqa: BLE001 — el radar no debe caerse por el LLM
        print(f"  (resumen IA no disponible: {e})", file=sys.stderr)
    lineas = [f"• {i['titulo'][:90]} — {i['url']}" for i in items[:5]]
    return "\n".join(lineas)


def main() -> int:
    items = desde_hn() + desde_arxiv() + desde_reddit() + desde_rss() + desde_releases()
    for i in items:
        i["score"] = puntuar(i["titulo"])
    # novedades frescas (RSS sin fecha: las tratamos como frescas), top por score
    items = [i for i in items if i["score"] >= 2]
    items.sort(key=lambda i: (i["score"], i["puntos"]), reverse=True)

    # dedupe por titulo similar
    vistos: set[str] = set()
    top: list[dict] = []
    for i in items:
        clave = re.sub(r"\W+", "", i["titulo"].lower())[:60]
        if clave in vistos:
            continue
        vistos.add(clave)
        top.append(i)
        if len(top) >= 8:
            break

    if not top:
        print("radar-ia: sin novedades relevantes hoy (no se envia aviso)")
        return 0

    cuerpo = resumen_ia(top)
    texto = "📡 Radar IA — %s\n(foco: tool calls · todo tipo de IA)\n\n%s\n" % (
        datetime.now().strftime("%d-%b"),
        cuerpo,
    )
    print(texto)

    # Modo digest (2026-12): NO se envia como mensaje propio — se guarda
    # para que el briefing de las08:00 lo incluya como seccion. Un solo
    # mensaje por manana en vez de radar+state+briefing.
    # En el contenedor /data es el montaje; en el host (cron) es <repo>/data
    # (el MISMO directorio montado en /data del agente). radar-ia.py vive en
    # <repo>/scripts/lab/ -> parents[2] es la raiz del repo.
    repo_data = Path(__file__).resolve().parents[2] / "data"
    if repo_data.is_dir():
        digest = repo_data / "radar-ia-ultimo.txt"
    else:
        digest = Path("/data/radar-ia-ultimo.txt")
    try:
        digest.write_text(datetime.now().strftime("%Y-%m-%d") + "\n" + texto, encoding="utf-8")
    except OSError as e:
        print(f"(no pude escribir el digest: {e})", file=sys.stderr)

    if "--enviar" in sys.argv:
        return 0 if comun.enviar_aviso(texto) else 1
    print("digest guardado para el briefing (usa --enviar para probar)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
