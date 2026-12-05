#!/usr/bin/env python3
"""Automatizacion 7 — Drift de n8n: cambios en la UI que no estan en el repo.

Exporta los workflows via API, los normaliza (IDs -> nombres, campos
volatiles fuera) y los compara con n8n/workflows/*.json. Si difieren,
avisa a Telegram con un resumen de QUE cambio (nodo anadido/quitado/
modificado). Los cambios hechos en la UI de n8n sin versionar son
silenciosos: esto los hace visibles.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

LAB = Path(__file__).resolve().parent
REPO = LAB.parent.parent  # raiz del repo Rafita
FLUJOS = REPO / "n8n" / "workflows"
MARCADOR = "__SUB__:"

sys.path.insert(0, str(LAB))
import comun  # noqa: E402


def _env(clave: str) -> str:
    for ruta in (REPO / ".env", Path(os.environ.get("RAFITA_ENV", ""))):
        if ruta.is_file():
            for linea in ruta.read_text(encoding="utf-8").splitlines():
                if linea.startswith(clave + "="):
                    return linea.split("=", 1)[1].strip()
    return ""


N8N_URL = os.environ.get("N8N_URL", "http://192.168.1.121:5678").rstrip("/")
API_KEY = _env("N8N_API_KEY")


def api(metodo: str, ruta: str, cuerpo=None):
    req = urllib.request.Request(
        N8N_URL + "/api/v1" + ruta,
        data=json.dumps(cuerpo).encode() if cuerpo is not None else None,
        method=metodo,
        headers={"X-N8N-API-KEY": API_KEY, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{metodo} {ruta} -> HTTP {e.code}") from e


def _nombre_de_id(wfs_por_id: dict[str, str], valor: str) -> str:
    if valor.startswith("sha256:") or len(str(valor)) > 40:
        return str(valor)
    return wfs_por_id.get(str(valor), str(valor))


def normalizar(nodo: dict, wfs_por_id: dict[str, str]) -> dict:
    """Vista estable de un nodo: sin ids de instancia ni campos volatiles."""
    out = {
        "name": nodo.get("name"),
        "type": nodo.get("type"),
        "params": json.loads(json.dumps(nodo.get("parameters", {}), default=str)),
    }
    # referencias a otros workflows -> nombre (los IDs varian por instancia)
    wid = out["params"].get("workflowId")
    if isinstance(wid, dict) and "value" in wid:
        wid["value"] = _nombre_de_id(wfs_por_id, str(wid["value"]))
    cred = nodo.get("credentials") or {}
    if cred:
        out["credentials"] = sorted(cred.keys())
    return out


def comparar(repo: dict, remoto: dict, wfs_por_id: dict[str, str]) -> list[str]:
    """Devuelve lineas de diff resumidas (vacio = identico)."""
    nombres_repo = {n["name"] for n in repo.get("nodes", [])}
    nombres_rem = {n["name"] for n in remoto.get("nodes", [])}
    diferencias: list[str] = []
    for n in sorted(nombres_rem - nombres_repo):
        diferencias.append(f"nodo AÑADIDO en n8n: {n}")
    for n in sorted(nombres_repo - nombres_rem):
        diferencias.append(f"nodo solo en el repo: {n}")
    repo_por_nombre = {n["name"]: n for n in repo.get("nodes", [])}
    rem_por_nombre = {n["name"]: n for n in remoto.get("nodes", [])}
    for n in sorted(nombres_repo & nombres_rem):
        a = json.dumps(normalizar(repo_por_nombre[n], wfs_por_id), sort_keys=True, default=str)
        b = json.dumps(normalizar(rem_por_nombre[n], wfs_por_id), sort_keys=True, default=str)
        if a != b:
            diferencias.append(f"nodo MODIFICADO: {n}")
    # conexiones
    if json.dumps(repo.get("connections", {}), sort_keys=True, default=str) != json.dumps(
        remoto.get("connections", {}), sort_keys=True, default=str
    ):
        diferencias.append("conexiones distintas (grafo cambiado)")
    return diferencias


def main() -> int:
    if not API_KEY:
        print("sin N8N_API_KEY — no puedo exportar")
        return 1

    remotos = api("GET", "/workflows?limit=100").get("data", [])
    por_nombre = {w["name"]: w for w in remotos}
    por_id = {w["id"]: w["name"] for w in remotos}

    informe: list[str] = []
    sin_repo: list[str] = []
    for archivo in sorted(FLUJOS.glob("*.json")):
        local = json.loads(archivo.read_text(encoding="utf-8"))
        nombre = local.get("name")
        remoto = por_nombre.get(nombre)
        if remoto is None:
            sin_repo.append(nombre or archivo.name)
            continue
        # los JSONs del repo usan marcadores __SUB__<nombre>; en n8n estan
        # resueltos a ids -> resolvemos el repo hacia ids para comparar igual
        texto = archivo.read_text(encoding="utf-8")
        for nombre_wf, wf in por_nombre.items():
            texto = texto.replace(MARCADOR + nombre_wf, wf["id"])
        local = json.loads(texto)
        difs = comparar(local, remoto, por_id)
        if difs:
            informe.append(f"📄 {nombre}")
            informe.extend(f"   • {d}" for d in difs[:8])
            if len(difs) > 8:
                informe.append(f"   … y {len(difs) - 8} más")

    nombres_remotos = set(por_nombre)
    nombres_repo = {
        json.loads(a.read_text(encoding="utf-8")).get("name") for a in FLUJOS.glob("*.json")
    }
    en_n8n_sin_repo = sorted(nombres_remotos - nombres_repo - {None})

    if not informe and not sin_repo and not en_n8n_sin_repo:
        print("sin drift: el repo y n8n coinciden ✓")
        return 0

    partes = ["🔍 Drift de n8n — repo vs UI", ""]
    if informe:
        partes.append("\n".join(informe))
    if sin_repo:
        partes.append("⚠ En el repo pero NO en n8n: " + ", ".join(sin_repo))
    if en_n8n_sin_repo:
        partes.append("🆕 En n8n pero sin versionar en el repo: " + ", ".join(en_n8n_sin_repo[:10]))
    texto = "\n".join(partes)[:4000]
    print(texto)
    comun.enviar_aviso(texto)
    return 0


def debug_nodo(nombre: str, flujo: str) -> None:
    """--diff-nodo: imprime la vista normalizada de un nodo en repo vs n8n."""
    remotos = api("GET", "/workflows?limit=100").get("data", [])
    por_id = {w["id"]: w["name"] for w in remotos}
    remoto = next(w for w in remotos if w["name"] == flujo)
    nodo_rem = [n for n in remoto["nodes"] if n["name"] == nombre][0]
    repo = json.loads((FLUJOS / flujo_a_archivo(flujo)).read_text(encoding="utf-8"))
    nodo_repo = [n for n in repo["nodes"] if n["name"] == nombre][0]
    print("REPO:", json.dumps(normalizar(nodo_repo, por_id), sort_keys=True, default=str))
    print("N8N :", json.dumps(normalizar(nodo_rem, por_id), sort_keys=True, default=str))


def flujo_a_archivo(nombre: str) -> str:
    for archivo in FLUJOS.glob("*.json"):
        if json.loads(archivo.read_text(encoding="utf-8")).get("name") == nombre:
            return archivo.name
    raise SystemExit(f"flujo no encontrado: {nombre}")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--diff-nodo":
        debug_nodo(sys.argv[2], sys.argv[3])
        raise SystemExit(0)
    raise SystemExit(main())
