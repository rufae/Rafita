"""Automatizaciones de nivel profesional (punto 1 de docs/automatizaciones.md).

Rafita aporta datos + IA (ya tiene OAuth de Google, vault y LLM local) y n8n
orquesta los disparos y la entrega (Telegram con botones). Los endpoints del
gateway son HMAC y devuelven JSON listo para n8n:

- `build_briefing()`      -> briefing ejecutivo (agenda, tareas, correo,
                             tiempo AEMET, estado del servidor) + botones.
- `scan_inbox()`          -> clasificacion de correo no leido + borradores.
- `capture_to_vault()`    -> nota .md con frontmatter/tags en la boveda.
"""

import json
import time
import unicodedata
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from src.config import settings
from src.logger import logger
from src.utils import severity as sev

# Capitales de provincia -> (codigo INE, zona CAP meteoalerta si conocida).
# La zona CAP se puede cambiar en .env (AEMET_AREA; anexo 2 del Plan
# Meteoalerta). 61 = Andalucia (verificado contra la API de AEMET).
CIUDADES: dict[str, tuple[str, str]] = {
    "sevilla": ("41091", "61"),
    "madrid": ("28079", ""),
    "barcelona": ("08019", ""),
    "valencia": ("46250", ""),
    "zaragoza": ("50297", ""),
    "malaga": ("29067", "61"),
    "murcia": ("30030", ""),
    "alicante": ("03014", ""),
    "cordoba": ("14021", "61"),
    "granada": ("18087", "61"),
    "valladolid": ("47186", ""),
    "bilbao": ("48020", ""),
    "vitoria": ("01059", ""),
    "pamplona": ("31201", ""),
    "santander": ("39075", ""),
    "oviedo": ("33044", ""),
    "a coruna": ("15030", ""),
    "vigo": ("36057", ""),
    "palma": ("07040", ""),
    "las palmas": ("35016", ""),
    "santa cruz de tenerife": ("38038", ""),
    "cadiz": ("11012", "61"),
    "huelva": ("21041", "61"),
    "salamanca": ("37274", ""),
    "toledo": ("45168", ""),
    "badajoz": ("06015", ""),
    "logrono": ("26089", ""),
    "leon": ("24089", ""),
    "burgos": ("09059", ""),
    "albacete": ("02003", ""),
    "jaen": ("23050", "61"),
    "almeria": ("04013", "61"),
    "marbella": ("29069", "61"),
    "jerez": ("11020", "61"),
}


async def _location() -> tuple[str, str, str]:
    """(municipio_ine, zona_cap, nombre) con override en BD si existe."""
    municipio = (settings.briefing_municipio or "").strip()
    area = (settings.aemet_area or "").strip()
    nombre = ""
    try:
        from src.database import db

        stored_m = await db.kv_get("briefing_municipio")
        stored_a = await db.kv_get("aemet_area")
        stored_n = await db.kv_get("ubicacion_nombre")
        if stored_m:
            municipio = str(stored_m).strip()
        if stored_a:
            area = str(stored_a).strip()
        if stored_n:
            nombre = str(stored_n).strip()
    except Exception:
        logger.debug("Fallo esperado e ignorado", exc_info=True)
    return municipio, area, nombre


async def set_location(ciudad: str) -> dict[str, Any]:
    """Guarda la ubicacion (ciudad del mapa o codigo INE de 5 digitos)."""
    from src.database import db

    raw = (ciudad or "").strip()
    if not raw:
        return {
            "success": False,
            "message": (
                "Dime tu ciudad, por ejemplo: /ubicacion Sevilla "
                "(o el codigo INE de 5 digitos, ej: /ubicacion 41091)."
            ),
        }
    key = _normalize_location(raw)
    if key.isdigit() and len(key) == 5:
        municipio, area = key, ""
        nombre = "INE %s" % key
    elif key in CIUDADES:
        municipio, area = CIUDADES[key]
        nombre = raw.title()
    else:
        return {
            "success": False,
            "message": (
                "No tengo '%s' en mi lista de capitales. Busca tu codigo INE "
                "(5 digitos) y usa /ubicacion <codigo>." % raw
            ),
        }
    try:
        await db.kv_set("briefing_municipio", municipio)
        await db.kv_set("ubicacion_nombre", nombre)
        if area:
            await db.kv_set("aemet_area", area)
    except Exception as e:
        return {"success": False, "message": "No pude guardar la ubicacion: %s" % str(e)[:120]}
    extra = (
        " Avisos AEMET activados para la zona %s." % area
        if area
        else " (los avisos CAP usan AEMET_AREA del .env)."
    )
    return {
        "success": True,
        "message": "📍 Ubicación guardada: %s (INE %s).%s" % (nombre, municipio, extra),
    }


def _normalize_location(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c)).strip()


# ---------------------------------------------------------------- tiempo


async def _aemet_forecast(code: str, day_index: int = 0) -> str:
    """Prediccion AEMET para un municipio (dia 0=hoy, 1=mañana)."""
    key = (settings.aemet_api_key or "").strip()
    code = (code or "").strip()
    if not key or not code:
        return ""
    try:
        import httpx

        url = (
            "https://opendata.aemet.es/opendata/api/prediccion/especifica/"
            "municipio/diaria/%s?api_key=%s" % (code, key)
        )
        async with httpx.AsyncClient(timeout=15.0) as client:
            # AEMET sirve ISO-8859-15 (latin-1): decodificar antes de parsear.
            first = json.loads((await client.get(url)).content.decode("latin-1"))
            datos_url = first.get("datos")
            if not datos_url:
                logger.warning(
                    "AEMET: respuesta sin datos (%s) para %s",
                    first.get("descripcion", "?"),
                    code,
                )
                return ""
            payload = json.loads((await client.get(datos_url)).content.decode("latin-1"))
        dias = payload[0]["prediccion"]["dia"]
        dia = dias[min(max(day_index, 0), len(dias) - 1)]
        # AEMET devuelve numeros (no strings) para las temperaturas.
        tmax = str(dia.get("temperatura", {}).get("maxima") or "").strip()
        tmin = str(dia.get("temperatura", {}).get("minima") or "").strip()
        precip = dia.get("probPrecipitacion") or []
        rain = max((int(p.get("value") or 0) for p in precip), default=0)
        parts = []
        if tmax or tmin:
            parts.append("🌡 %s-%s °C" % (tmin or "?", tmax or "?"))
        parts.append("%d%% de lluvia" % rain)
        cielo = dia.get("estadoCielo") or [{}]
        desc = next((c.get("descripcion") for c in cielo if c.get("descripcion")), "")
        if desc:
            parts.append(desc.lower())
        return ", ".join(parts)
    except Exception as e:
        logger.warning("Briefing: AEMET no disponible (%s); uso open-meteo", str(e)[:120])
        return ""


async def _weather() -> str:
    """Tiempo: AEMET si hay clave; si no, open-meteo (sin clave)."""
    code, _area, _nombre = await _location()
    aemet = await _aemet_forecast(code, 0)
    if aemet:
        return "AEMET: " + aemet
    from src.utils.proactive_briefing import _weather_summary

    return await _weather_summary()


# ------------------------------------------------------------------ tiempo
# Cache en memoria (TTL 15 min): AEMET tiene limites de peticiones y el
# briefing ya consume su cuota.
_WEATHER_CACHE: dict[str, tuple[float, str]] = {}
_WEATHER_TTL_S = 900.0

# Codigos WMO de open-meteo -> descripcion en espanol.
_WMO_ES = {
    0: "despejado",
    1: "poco nuboso",
    2: "nubes y claros",
    3: "nublado",
    45: "niebla",
    48: "niebla helada",
    51: "llovizna debil",
    53: "llovizna",
    55: "llovizna fuerte",
    61: "lluvia debil",
    63: "lluvia",
    65: "lluvia fuerte",
    71: "nieve debil",
    73: "nieve",
    75: "nieve fuerte",
    80: "chubascos",
    81: "chubascos moderados",
    82: "chubascos fuertes",
    95: "tormenta",
    96: "tormenta con granizo",
    99: "tormenta fuerte con granizo",
}


def _norm_ciudad(texto: str) -> str:
    decomposed = unicodedata.normalize("NFKD", (texto or "").lower().strip())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


async def _openmeteo_forecast(lat: float, lon: float, day_index: int) -> str:
    import httpx

    url = (
        "https://api.open-meteo.com/v1/forecast"
        "?latitude=%s&longitude=%s"
        "&daily=temperature_2m_max,temperature_2m_min,"
        "precipitation_probability_max,weathercode"
        "&timezone=auto&forecast_days=%d" % (lat, lon, max(1, day_index + 1))
    )
    async with httpx.AsyncClient(timeout=10.0) as client:
        data = (await client.get(url)).json()
    daily = data.get("daily", {}) or {}
    idx = min(day_index, max(0, len(daily.get("time", [])) - 1))
    tmax = (daily.get("temperature_2m_max") or [None])[idx]
    tmin = (daily.get("temperature_2m_min") or [None])[idx]
    rain = (daily.get("precipitation_probability_max") or [None])[idx]
    wmo = (daily.get("weathercode") or [None])[idx]
    if tmax is None:
        return ""
    parts = ["🌡 %.0f-%.0f °C" % (tmin if tmin is not None else tmax, tmax)]
    if rain is not None:
        parts.append("%.0f%% de lluvia" % rain)
    if wmo is not None and wmo in _WMO_ES:
        parts.append(_WMO_ES[wmo])
    return ", ".join(parts)


async def _geocode(ciudad: str) -> tuple[float, float, str] | None:
    import httpx

    url = (
        "https://geocoding-api.open-meteo.com/v1/search"
        "?name=%s&count=1&language=es&format=json" % ciudad
    )
    async with httpx.AsyncClient(timeout=10.0) as client:
        data = (await client.get(url)).json()
    results = data.get("results") or []
    if not results:
        return None
    top = results[0]
    return float(top["latitude"]), float(top["longitude"]), top.get("name", ciudad)


async def weather_report(ciudad: str = "", dia: str = "hoy") -> dict[str, Any]:
    """Tiempo para el chat: AEMET (ciudad conocida y clave) u open-meteo.

    Devuelve {"success", "message"}; nunca lanza (el tool responde honesto).
    """
    import time as _time

    day_index = 1 if _norm_ciudad(dia).startswith("ma") else 0
    cache_key = "%s|%d" % (_norm_ciudad(ciudad), day_index)
    cached = _WEATHER_CACHE.get(cache_key)
    if cached and (_time.monotonic() - cached[0]) < _WEATHER_TTL_S:
        return {"success": True, "message": cached[1]}

    nombre = ""
    code = ""
    if ciudad.strip():
        nombre = ciudad.strip()
        code = CIUDADES.get(_norm_ciudad(nombre), ("", ""))[0]
    else:
        code, _area, nombre = await _location()
        nombre = nombre or "tu zona"

    texto = ""
    if code:
        texto = await _aemet_forecast(code, day_index)
        if texto:
            texto = "AEMET: " + texto
    if not texto:
        try:
            if ciudad.strip():
                geo = await _geocode(nombre)
            elif settings.briefing_lat and settings.briefing_lon:
                geo = (float(settings.briefing_lat), float(settings.briefing_lon), nombre)
            else:
                geo = await _geocode(nombre)
            if geo:
                texto = await _openmeteo_forecast(geo[0], geo[1], day_index)
        except Exception as e:
            logger.warning("Tiempo: open-meteo no disponible (%s)", str(e)[:120])

    if not texto:
        return {
            "success": False,
            "message": "No he podido consultar el tiempo ahora mismo. Intentalo de nuevo en un momento.",
        }
    cuando = "mañana" if day_index else "hoy"
    mensaje = "🌤 En %s %s: %s" % (nombre, cuando, texto)
    _WEATHER_CACHE[cache_key] = (_time.monotonic(), mensaje)
    return {"success": True, "message": mensaje}


# ---------------------------------------------------------------- datos


async def _server_status() -> dict[str, Any]:
    """Estado breve del servidor para el briefing."""
    status: dict[str, Any] = {}
    try:
        from src.ollama_client import llm

        health = await llm.check_health()
        status["ia"] = health.get("status", "?")
    except Exception:
        status["ia"] = "error"
    try:
        from src.utils.vector_manager import vector_db

        vector_health = await vector_db.health()
        status["rag"] = vector_health.get("status", "?")
        status["chunks"] = vector_health.get("chunks")
    except Exception:
        status["rag"] = "error"
    try:
        from src.services.google_services_manager import google_services

        status["google"] = "conectado" if google_services.is_ready else "sin conexion"
    except Exception:
        status["google"] = "?"
    return status


async def _agenda_tasks_mail() -> tuple[list[str], list[str], list[str], list[dict[str, Any]]]:
    """(agenda proximas 24h, tareas pendientes, correo no leido 12h).

    Google opcional: sin Google conectado se usa el almacen local (eventos y
    tareas de la BD), igual de funcional.
    """
    agenda: list[str] = []
    tareas: list[str] = []
    correo: list[str] = []
    events: list[dict[str, Any]] = []
    from src.database import db

    try:
        from src.services.google_services_manager import google_services

        ready = await google_services.initialize() and google_services.is_ready
    except Exception:
        ready = False

    if ready:
        try:
            events = (await google_services.list_calendar_events(days=1, max_results=10)).get(
                "events", []
            )
            for ev in events:
                start = str(ev.get("start", ""))
                try:
                    dt = datetime.fromisoformat(start.replace("Z", "+00:00"))
                    when = dt.strftime("%H:%M")
                except Exception:
                    when = start
                agenda.append("%s — %s" % (when, ev.get("title") or "sin titulo"))
            tasks = (await google_services.list_tasks()).get("tasks", [])
            tareas = [_fmt_task(t.get("title", ""), t.get("due", "")) for t in tasks[:10]]
            mails = (
                await google_services.search_gmail(query="is:unread newer_than:12h", max_results=6)
            ).get("messages", [])
            correo = ["%s (de %s)" % (m.get("subject") or "?", m.get("from") or "?") for m in mails]
            return agenda, tareas, correo, events
        except Exception as e:
            logger.warning("Briefing: datos Google no disponibles: %s", str(e)[:150])

    # Modo local (sin Google): eventos y tareas de la BD
    chat_id = (settings.admin_ids or [0])[0]
    try:
        rows = await db.get_upcoming_events(chat_id, limit=10)
        for r in rows:
            raw_dt = str(r.get("event_datetime", ""))
            events.append({"title": r.get("title") or "", "start": raw_dt.replace(" ", "T")})
            agenda.append("%s — %s" % (raw_dt[11:16], r.get("title") or ""))
    except Exception as e:
        logger.warning("Briefing: eventos locales no disponibles: %s", str(e)[:120])
    try:
        rows = await db.list_tasks(chat_id)
        tareas = [_fmt_task(r.get("title", ""), r.get("due", "")) for r in rows[:10]]
    except Exception as e:
        logger.warning("Briefing: tareas locales no disponibles: %s", str(e)[:120])
    return agenda, tareas, correo, events


def _parse_cap_alerts(blob: bytes, province: str = "") -> list[str]:
    """Extrae avisos activos de un fichero CAP de AEMET (sin dependencias).

    AEMET puede devolver un tar (comprimido o no) con varios XML CAP o un XML
    directo; se aceptan ambos. Con `province` (2 digitos INE, p.ej. '41') solo
    se devuelven los avisos de esa provincia (el codigo de zona es
    [CCAA 2][provincia 2][zona 2], p.ej. 614102 = Sevilla). Devuelve lineas
    tipo '🟠 Severe — Lluvias — Campiña sevillana (hasta 20:00)'.
    """
    import io
    import tarfile
    import xml.etree.ElementTree as ET

    def _tag(elem) -> str:
        return elem.tag.split("}")[-1]

    def _find_all(root, name):
        return [e for e in root.iter() if _tag(e) == name]

    xml_blobs: list[bytes] = []
    try:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:*") as tar:
            for member in tar.getmembers():
                if not member.name.lower().endswith(".xml"):
                    continue
                handle = tar.extractfile(member)
                if handle:
                    xml_blobs.append(handle.read())
    except Exception:
        # No es un tar: puede ser un XML CAP directo.
        xml_blobs = [blob]

    severity_icons = {"Moderate": "🟡", "Severe": "🟠", "Extreme": "🔴"}
    alerts: list[str] = []
    for xml_blob in xml_blobs:
        try:
            root = ET.fromstring(xml_blob)
        except Exception:
            continue
        for info in _find_all(root, "info"):
            # CAP puede traer el mismo aviso en varios idiomas: quedarse con es.
            languages = [(e.text or "").strip() for e in info if _tag(e) == "language"]
            language = languages[0] if languages else ""
            if language and not language.lower().startswith("es"):
                continue
            severity = ""
            event = ""
            expires = ""
            for child in info:
                name = _tag(child)
                text = (child.text or "").strip()
                if name == "severity":
                    severity = text
                elif name == "event":
                    event = text
                elif name == "expires":
                    expires = text
            # areaDesc va anidado en <area><areaDesc>
            areas = [(e.text or "").strip() for e in _find_all(info, "areaDesc")]
            area = areas[0] if areas else ""
            # Codigos de zona (geocode de 6 digitos) para filtrar por provincia.
            geocodes = [
                (e.text or "").strip()
                for e in _find_all(info, "value")
                if (e.text or "").strip().isdigit() and len((e.text or "").strip()) >= 6
            ]
            if province and geocodes and not any(g[2:4] == province for g in geocodes):
                continue
            if severity in severity_icons:
                when = expires[11:16] if len(expires) > 15 else ""
                alerts.append(
                    "%s [%s] %s — %s — %s%s"
                    % (
                        severity_icons[severity],
                        sev.tag(severity),
                        severity,
                        event or "aviso",
                        area or "tu zona",
                        " (hasta %s)" % when if when else "",
                    )
                )
    # Sin duplicados, maximo 3
    unique: list[str] = []
    for alert in alerts:
        if alert not in unique:
            unique.append(alert)
    return unique[:3]


async def _aemet_alerts() -> list[str]:
    """Avisos CAP oficiales de AEMET para la provincia configurada."""
    key = (settings.aemet_api_key or "").strip()
    code, area, _nombre = await _location()
    area = (area or "").strip()
    province = (code or "")[:2] if len(code or "") >= 2 else ""
    if not key or not area:
        return []
    try:
        import httpx

        url = (
            "https://opendata.aemet.es/opendata/api/avisos_cap/"
            "ultimoelaborado/area/%s?api_key=%s" % (area, key)
        )
        async with httpx.AsyncClient(timeout=20.0) as client:
            first = json.loads((await client.get(url)).content.decode("latin-1"))
            datos = first.get("datos")
            if not datos:
                return []
            blob = (await client.get(datos)).content
        return _parse_cap_alerts(blob, province=province)
    except Exception as e:
        logger.warning("AEMET CAP no disponible: %s", str(e)[:120])
        return []


async def _save_briefing_copy(text: str) -> None:
    """Guarda una copia del briefing en la boveda (historico)."""
    try:
        from src.utils.obsidian_manager import overwrite_note

        now = datetime.now(ZoneInfo(settings.timezone))
        await overwrite_note(
            "Briefing %s" % now.strftime("%Y-%m-%d"),
            "# Briefing %s\n\n%s\n" % (now.strftime("%d/%m/%Y"), text),
            folder="Briefings",
        )
    except Exception as e:
        logger.warning("Briefing: no se pudo guardar la copia en el vault: %s", str(e)[:120])


def _is_weekend(now: datetime) -> bool:
    return now.weekday() >= 5


def _urgent_line(events: list[dict[str, Any]], now: datetime) -> str:
    """Si un evento empieza en menos de 2 h, se encabeza el briefing."""
    for ev in events:
        try:
            start = datetime.fromisoformat(str(ev.get("start", "")).replace("Z", "+00:00"))
        except Exception:
            continue
        if start.tzinfo is None and now.tzinfo is not None:
            start = start.replace(tzinfo=now.tzinfo)
        hours = (start - now).total_seconds() / 3600.0
        if 0 <= hours < 2:
            mins = int(hours * 60)
            return "⏰ En %d min: %s (%s)" % (mins, ev.get("title"), start.strftime("%H:%M"))
    return ""


# ---------------------------------------------------------------- briefing


def _fmt_task(title: str, due: str) -> str:
    """Tarea con su vencimiento a la vista (idea 13: 'qué vence próximamente')."""
    if not due:
        return title
    fecha = str(due)[:10]
    try:
        vence = datetime.fromisoformat(fecha).date()
        if vence < datetime.now().date():
            return "%s — ⚠️ VENCIDA (%s)" % (title, fecha)
    except Exception:
        logger.debug("Fallo esperado e ignorado", exc_info=True)
    return "%s (vence %s)" % (title, fecha)


async def _desde_ayer() -> str:
    """Resumen de lo ocurrido desde la ultima noche (idea 13: 'qué ha ocurrido').

    Best-effort: cualquier fallo devuelve "" y el briefing sigue funcionando.
    """
    partes: list[str] = []
    # SQLite datetime('now') = 'YYYY-MM-DD HH:MM:SS' (UTC): mismo formato para comparar.
    desde = (datetime.now(UTC) - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    try:
        from src.database import db

        row = await db.fetchone(
            "SELECT COUNT(*) AS n FROM chat_history WHERE created_at > ?", (desde,)
        )
        n = int((row or {}).get("n", 0))
        if n:
            partes.append("%d mensajes de chat" % n)
    except Exception as e:
        logger.debug("Briefing: chat desde ayer no disponible: %s", str(e)[:80])
    try:
        from src.database import db

        rows = await db.fetchall(
            "SELECT status FROM automation_runs WHERE created_at > ?", (desde,)
        )
        if rows:
            ok = sum(1 for r in rows if r.get("status") == "ok")
            partes.append("automatizaciones %d ok / %d fallo" % (ok, len(rows) - ok))
    except Exception as e:
        logger.debug("Briefing: automatizaciones desde ayer no disponibles: %s", str(e)[:80])
    try:
        limite = time.time() - 86400
        nuevas = sum(
            1 for f in settings.obsidian_vault_path.rglob("*.md") if f.stat().st_mtime > limite
        )
        if nuevas:
            partes.append("%d notas nuevas en la boveda" % nuevas)
    except Exception as e:
        logger.debug("Briefing: notas desde ayer no disponibles: %s", str(e)[:80])
    if not partes:
        return ""
    return "DESDE AYER: " + ", ".join(partes) + "."


BRIEFING_PROMPT = (
    "Eres %s, el asistente personal del usuario (arquitecto de IA). Redacta "
    "su BRIEFING MATUTINO en espanol, breve y jerarquizado por prioridad. "
    "Estructura: 1) TU TOP 3 DE HOY — exactamente3 acciones concretas a "
    "ejecutar hoy, ordenadas por impacto (cruza agenda, tareas vencidas, "
    "correos que esperan respuesta y todo lo que vence HOY); es lo primero "
    "que debe leer; 2) una linea de resumen del dia; 3) QUÉ HA OCURRIDO "
    "DESDE AYER (solo si te paso datos); 4) Agenda (con horas); 5) Tareas "
    "pendientes (marca los vencimientos); 6) QUÉ PUEDE ESPERAR (lo que no "
    "vence hoy y no es urgente, para cerrar la seccion); 7) Correo "
    "destacado; 8) Tiempo y estado del servidor si aportan algo. Usa "
    "negritas de Telegram (*texto*) para los titulos de seccion. Nada de "
    "Markdown de tablas. Maximo 22 lineas."
)


def _avisos_noche(ruta=None) -> str:
    """Buffer de avisos de la noche (automatizaciones1 y5): lo vacia
    el briefing para que nada se quede sin ver."""
    candidatas = (
        [ruta]
        if ruta is not None
        else [
            Path("/data") / "avisos-buffer.txt",
            Path(__file__).resolve().parents[3] / "data" / "avisos-buffer.txt",
        ]
    )
    try:
        for cand in candidatas:
            if cand.is_file():
                contenido = cand.read_text(encoding="utf-8").strip()
                if contenido:
                    cand.unlink(missing_ok=True)
                    return contenido
        return ""
    except (OSError, ValueError):
        return ""


def _radar_ia_hoy() -> str:
    """Digest que escribe scripts/lab/radar-ia.py si es de hoy (2026-12).

    El radar deja de ser un mensaje propio: sus novedades van como
    seccion del briefing para que la manana sea UN solo mensaje.
    """
    try:
        ruta = Path("/data/radar-ia-ultimo.txt")
        if not ruta.is_file():
            return ""
        lineas = ruta.read_text(encoding="utf-8").splitlines()
        if not lineas or lineas[0] != datetime.now(ZoneInfo(settings.timezone)).date().isoformat():
            return ""
        return "\n".join(lineas[1:]).strip()
    except (OSError, ValueError):
        return ""


async def build_briefing() -> dict[str, Any]:
    """Briefing ejecutivo listo para n8n (texto + botones URL/callback)."""
    agenda, tareas, correo, events = await _agenda_tasks_mail()
    weather = await _weather()
    alerts = await _aemet_alerts()
    server = await _server_status()
    now = datetime.now(ZoneInfo(settings.timezone))
    weekend = _is_weekend(now)
    urgent = _urgent_line(events, now)

    raw = (
        "AGENDA (proximas 24h):\n%s\n\nTAREAS PENDIENTES:\n%s\n\n"
        "CORREO SIN LEER (12h):\n%s\n\nTIEMPO: %s\n\nESTADO DEL SERVIDOR: %s"
        % (
            "\n".join("- " + a for a in agenda) or "(nada)",
            "\n".join("- " + t for t in tareas) or "(ninguna)",
            "\n".join("- " + c for c in correo) or "(nada)",
            weather or "(sin datos)",
            json.dumps(server, ensure_ascii=False),
        )
    )
    if alerts:
        raw = "AVISOS AEMET (prioridad alta):\n%s\n\n%s" % (
            "\n".join("- " + a for a in alerts),
            raw,
        )
    desde_ayer = await _desde_ayer()
    if desde_ayer:
        raw = "%s\n\n%s" % (desde_ayer, raw)
    radar_ia = _radar_ia_hoy()
    if radar_ia:
        raw = "%s\n\nNOVEDADES DE IA DEL RADAR:\n%s" % (raw, radar_ia)

    # Escudo anti-prompt-injection: correo, agenda y radar son datos
    # EXTERNOS. Se sanea y se delimitan con <untrusted_data> (nonce
    # por ejecucion) + politica anti-indirect-injection.
    from src.security.input_guard import proteger as _proteger

    protegido = _proteger(raw, origen="briefing:correo-agenda-radar")
    raw = protegido["envuelto"]
    avisos_noche = _avisos_noche()
    if avisos_noche:
        raw = (
            "%s\n\nAVISOS ACUMULADOS DE NOCHE (resume lo importante en una seccion *📦 Noche*):\n%s"
            % (
                raw,
                avisos_noche,
            )
        )
    prompt = BRIEFING_PROMPT % settings.assistant_name
    if radar_ia:
        prompt += (
            " Ademas te doy NOVEDADES DE IA DEL RADAR: incluye las2-3 mas "
            "relevantes en una seccion *📡 IA*,1 linea cada una con su enlace."
        )
    if avisos_noche:
        prompt += (
            " Tambien te doy AVISOS ACUMULADOS DE NOCHE: si hay, incluye "
            "UNA seccion *📦 Noche* con lo mas relevante (maximo4 lineas); "
            "si no aportan nada, omite la seccion."
        )
    if weekend:
        prompt += (
            " Es FIN DE SEMANA: modo resumen (maximo 8 lineas; omite el listado "
            "de correo salvo que sea urgente)."
        )
    text = ""
    try:
        from src.ollama_client import llm

        text = (
            await llm.chat(
                messages=[
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": raw},
                ],
                max_tokens=400,
            )
        ).strip()
    except Exception as e:
        logger.warning("Briefing: LLM no disponible (%s); uso texto crudo", str(e)[:120])
    if not text:
        text = "☀️ *Briefing de hoy*\n\n" + raw
    if urgent:
        text = urgent + "\n\n" + text
    if alerts:
        text = "🚨 *Avisos AEMET:*\n" + "\n".join("- " + a for a in alerts) + "\n\n" + text

    # Primera vez: pedir la ubicacion para el tiempo y los avisos.
    try:
        from src.database import db

        configured = (await db.kv_get("briefing_municipio")) or (
            settings.briefing_municipio or ""
        ).strip()
    except Exception:
        configured = None
    if not configured:
        text += (
            "\n\n📍 _Configura tu ubicación con /ubicacion <ciudad> para el "
            "tiempo y los avisos (ej: /ubicacion Sevilla)._"
        )

    await _save_briefing_copy(text)

    # PWA (mejora 6): el briefing tambien llega como notificacion web push.
    try:
        from src.services.push_service import send_web_push

        preview = " ".join(text.split())[:180]
        await send_web_push("Briefing de hoy", preview or "Resumen del dia")
    except Exception:
        logger.debug("Briefing: web push omitido", exc_info=True)

    return {
        "success": True,
        "text": text,
        "counts": {
            "agenda": len(agenda),
            "tareas": len(tareas),
            "correo": len(correo),
            "avisos": len(alerts),
            "finde": weekend,
        },
        "buttons": [
            {"text": "✅ Ver tareas", "url": "https://tasks.google.com/"},
            {"text": "📅 Ver calendario", "url": "https://calendar.google.com/"},
            {"text": "⏰ Reagendar evento", "callback": "brief_reagendar"},
        ],
    }


# ---------------------------------------------------------------- inbox


INBOX_PROMPT = (
    "Clasifica estos correos y responde SOLO con un JSON array, un objeto por "
    "correo, con las claves: id (el numero), categoria (una de: urgente, "
    "cliente, factura, personal, informativo, sin_accion), resumen (max 12 "
    "palabras) y borrador (solo si categoria es urgente o cliente: respuesta "
    "breve y educada en espanol; si no, cadena vacia). sin_accion = automatico "
    "o informativo que NO requiere respuesta (newsletter, promocion, aviso de "
    "sistema, no-reply). personal = persona conocida, fuera del ambito "
    "laboral. No inventes datos."
)

# Taxonomia unica (idea 14) y prioridad de orden: el briefing/n8n prioriza
# lo accionable y los borradores primero.
INBOX_CATEGORIES = ("urgente", "cliente", "factura", "personal", "informativo", "sin_accion")
_INBOX_ALIASES = {
    "sin_accion": "sin_accion",
    "sin_acción": "sin_accion",
    "sin-accion": "sin_accion",
    "sinaccion": "sin_accion",
    "automatico": "sin_accion",
    "otro": "informativo",
    "otros": "informativo",
    "newsletter": "sin_accion",
    "promo": "sin_accion",
    "promocion": "sin_accion",
}
_INBOX_PRIORITY = {
    "urgente": 0,
    "cliente": 1,
    "factura": 2,
    "personal": 3,
    "informativo": 4,
    "sin_accion": 5,
}


def _norm_cat(value: Any) -> str:
    """Normaliza la categoria del LLM a nuestra taxonomia (fallback: informativo)."""
    cat = str(value or "").strip().lower().replace(" ", "_").replace("-", "_")
    if cat in _INBOX_PRIORITY:
        return cat
    if cat in _INBOX_ALIASES:
        return _INBOX_ALIASES[cat]
    return "informativo"


async def scan_inbox(hours: int = 2, max_results: int = 8) -> dict[str, Any]:
    """Clasifica el correo no leido reciente y propone borradores."""
    try:
        from src.services.google_services_manager import google_services

        if not await google_services.initialize() or not google_services.is_ready:
            return {"success": False, "message": "Google no conectado"}
        mails = (
            await google_services.search_gmail(
                query="is:unread newer_than:%dh" % max(1, int(hours)),
                max_results=max(1, min(int(max_results), 15)),
            )
        ).get("messages", [])
    except Exception as e:
        return {"success": False, "message": "No pude leer el correo: %s" % str(e)[:150]}

    if not mails:
        return {"success": True, "scanned": 0, "items": []}

    raw = "\n".join(
        "%d) De: %s | Asunto: %s | Extracto: %s"
        % (i, m.get("from", "?"), m.get("subject", "?"), (m.get("snippet") or "")[:200])
        for i, m in enumerate(mails)
    )
    classified: list[dict[str, Any]] = []
    try:
        from src.ollama_client import llm

        out = await llm.chat(
            messages=[
                {"role": "system", "content": INBOX_PROMPT},
                {"role": "user", "content": raw},
            ],
            max_tokens=700,
        )
        start, end = out.find("["), out.rfind("]")
        parsed = json.loads(out[start : end + 1]) if start >= 0 and end > start else []
        for item in parsed:
            idx = int(item.get("id", -1))
            if 0 <= idx < len(mails):
                mail = mails[idx]
                classified.append(
                    {
                        "id": mail.get("id", ""),
                        "from": mail.get("from", ""),
                        "subject": mail.get("subject", ""),
                        "categoria": _norm_cat(item.get("categoria", "informativo")),
                        "resumen": item.get("resumen", ""),
                        "borrador": item.get("borrador", ""),
                    }
                )
    except Exception as e:
        logger.warning("Inbox: clasificacion con LLM fallo (%s); devuelvo crudo", str(e)[:120])
    if not classified:
        # Sin clasificacion valida (o JSON vacio): devolver los correos crudos.
        classified = [
            {
                "id": m.get("id", ""),
                "from": m.get("from", ""),
                "subject": m.get("subject", ""),
                "categoria": "informativo",
                "resumen": (m.get("snippet") or "")[:80],
                "borrador": "",
            }
            for m in mails
        ]

    # Prioridad (idea 14): lo accionable primero y, a igual categoria, los
    # correos con borrador listo antes que los que aun no lo tienen.
    classified.sort(
        key=lambda i: (
            _INBOX_PRIORITY.get(i["categoria"], 9),
            0 if i.get("borrador") else 1,
        )
    )

    # Deduplicacion (2026-09-28): el flujo corre cada 30 min y el correo sigue
    # sin leer; sin esto se avisaria del mismo correo una y otra vez.
    from src.database import db

    urgent: list[dict[str, Any]] = []
    for item in classified:
        if item["categoria"] not in ("urgente", "cliente"):
            continue
        key = "inbox:alerted:%s" % (item.get("id") or item.get("subject", ""))
        try:
            already = await db.kv_get(key)
        except Exception:
            already = None
        if already:
            continue
        # Boton "Enviar respuesta" (2026-09-28): guardamos el borrador con un
        # token para que el callback del bot lo recupere y lo envie por Gmail.
        if item.get("borrador"):
            token = "%s-%s" % (
                datetime.now().strftime("%H%M%S"),
                abs(hash(item.get("id") or item.get("subject", ""))) % 100000,
            )
            try:
                await db.kv_set(
                    "inbox:draft:%s" % token,
                    json.dumps(
                        {
                            "from": item.get("from", ""),
                            "subject": item.get("subject", ""),
                            "borrador": item["borrador"],
                        },
                        ensure_ascii=False,
                    ),
                )
                item["token"] = token
            except Exception:
                item["token"] = ""
        urgent.append(item)
        try:
            await db.kv_set(key, "1")
        except Exception:
            logger.warning("Inbox: no pude registrar el aviso %s", key[:40])

    return {
        "success": True,
        "scanned": len(mails),
        "urgent_count": len(urgent),
        "items": classified,
    }


# ---------------------------------------------------------------- radar IA

RADAR_DEFAULT_FEEDS = (
    "https://huggingface.co/blog/feed.xml",
    "https://realpython.com/atom.xml",
    "https://blog.n8n.io/rss/",
)

RADAR_PROMPT = (
    "Eres un filtro tecnologico para un desarrollador con este stack: Python, "
    "IA local (Ollama), RAG, automatizacion (n8n), Docker y .NET. Recibes "
    "titulares de repositorios y feeds. Devuelve SOLO un JSON array con "
    'maximo 3 objetos {"titulo": "...", "por_que": "...", '
    '"enlace": "..."} con lo mas relevante y PRACTICO. Descarta ruido, '
    "politica, marketing y noticias sin utilidad practica."
)


def _parse_rss_titles(xml_bytes: bytes, limit: int = 5) -> list[tuple[str, str]]:
    """Titulos+enlaces de un RSS/Atom (sin dependencias)."""
    import xml.etree.ElementTree as ET

    out: list[tuple[str, str]] = []
    try:
        root = ET.fromstring(xml_bytes)
    except Exception:
        return out
    for entry in root.iter():
        tag = entry.tag.split("}")[-1]
        if tag not in ("item", "entry"):
            continue
        title = ""
        link = ""
        for child in entry:
            name = child.tag.split("}")[-1]
            if name == "title":
                title = (child.text or "").strip()
            elif name == "link":
                link = (child.get("href") or child.text or "").strip()
        if title:
            out.append((title, link))
        if len(out) >= limit:
            break
    return out


async def radar() -> dict[str, Any]:
    """Radar de IA/software: GitHub + feeds RSS filtrados por el LLM."""
    import httpx

    raw_lines: list[str] = []
    try:
        since = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
        url = (
            "https://api.github.com/search/repositories?q=created:>%s+language:python"
            "&sort=stars&order=desc&per_page=10" % since
        )
        async with httpx.AsyncClient(
            timeout=20.0, headers={"Accept": "application/vnd.github+json"}
        ) as client:
            data = (await client.get(url)).json()
        for repo in data.get("items", [])[:10]:
            raw_lines.append(
                "- [GitHub] %s (%s stars): %s — %s"
                % (
                    repo.get("full_name", "?"),
                    repo.get("stargazers_count", 0),
                    (repo.get("description") or "")[:120],
                    repo.get("html_url", ""),
                )
            )
    except Exception as e:
        logger.warning("Radar: GitHub no disponible: %s", str(e)[:120])

    feeds = (settings.radar_feeds or "").strip()
    feed_list = (
        [f.strip() for f in feeds.split(",") if f.strip()] if feeds else list(RADAR_DEFAULT_FEEDS)
    )
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            for feed in feed_list[:6]:
                try:
                    xml = (await client.get(feed)).content
                    for title, link in _parse_rss_titles(xml):
                        raw_lines.append("- [RSS] %s — %s" % (title, link))
                except Exception as e:
                    logger.info("Radar: feed %s fallo (%s)", feed, str(e)[:80])
    except Exception as e:
        logger.warning("Radar: feeds no disponibles: %s", str(e)[:120])

    if not raw_lines:
        return {"success": False, "message": "No pude obtener fuentes para el radar."}

    text = ""
    items: list[dict[str, str]] = []
    try:
        from src.ollama_client import llm

        out = await llm.chat(
            messages=[
                {"role": "system", "content": RADAR_PROMPT},
                {"role": "user", "content": "\n".join(raw_lines[:30])},
            ],
            max_tokens=500,
        )
        start, end = out.find("["), out.rfind("]")
        if start >= 0 and end > start:
            items = json.loads(out[start : end + 1])[:3]
    except Exception as e:
        logger.warning("Radar: filtro LLM fallo (%s)", str(e)[:120])

    if items:
        lines = ["🛰 *Radar de IA — lo relevante de hoy*", ""]
        for item in items:
            lines.append("*%s*" % item.get("titulo", "?"))
            if item.get("por_que"):
                lines.append("_%s_" % item["por_que"])
            if item.get("enlace"):
                lines.append(item["enlace"])
            lines.append("")
        text = "\n".join(lines).strip()
    else:
        text = "🛰 *Radar de IA (sin filtro)*\n\n" + "\n".join(raw_lines[:6])

    await _save_vault_note("Radar IA %s" % datetime.now().strftime("%Y-%m-%d"), text, "Radar")
    return {"success": True, "text": text, "items": items, "sources": len(raw_lines)}


# ---------------------------------------------------------------- infra


def _read_status_file(name: str) -> dict[str, Any]:
    from pathlib import Path

    path = Path(settings.data_dir) / name
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _notas_nueva_semana(limite_dias: int = 7, max_n: int = 15) -> list[dict[str, Any]]:
    """Notas de la boveda modificadas en los ultimos N dias (idea 21).

    Devuelve titulo, ruta, carpeta, fecha y primer resumen util (sin
    frontmatter ni titulos). Best-effort: cualquier fallo -> lista vacia.
    """
    from pathlib import Path

    out: list[dict[str, Any]] = []
    try:
        raiz = Path(settings.obsidian_vault_path)
        limite = time.time() - limite_dias * 86400
        candidatos = [f for f in raiz.rglob("*.md") if f.stat().st_mtime > limite]
        candidatos.sort(key=lambda f: f.stat().st_mtime, reverse=True)
        for f in candidatos[:max_n]:
            try:
                texto = f.read_text(encoding="utf-8", errors="replace")
            except Exception:
                texto = ""
            resumen = ""
            lineas = texto.splitlines()
            if lineas and lineas[0].strip() == "---":
                cierre = next(
                    (i for i, ln in enumerate(lineas[1:], 1) if ln.strip() == "---"), None
                )
                lineas = lineas[cierre + 1 :] if cierre else []
            for linea in lineas:
                s = linea.strip()
                if not s or s.startswith("#") or s.startswith("[") or s.startswith("!"):
                    continue
                resumen = s[:120]
                break
            rel = f.relative_to(raiz)
            out.append(
                {
                    "titulo": f.stem,
                    "ruta": str(rel),
                    "carpeta": str(rel.parent) if str(rel.parent) != "." else "",
                    "fecha": datetime.fromtimestamp(f.stat().st_mtime).strftime("%d/%m"),
                    "resumen": resumen,
                }
            )
    except Exception as e:
        logger.debug("Digest: boveda no disponible (%s)", str(e)[:80])
    return out


def _bloque_conocimiento(notas: list[dict[str, Any]]) -> str:
    """Bloque con enlaces para Telegram (deep link a la PWA si esta configurada)."""
    from urllib.parse import quote

    base = (settings.pwa_base_url or "").rstrip("/")
    lineas: list[str] = []
    for n in notas:
        if base:
            enlace = "[%s](%s/app/#vault=%s)" % (n["titulo"], base, quote(n["titulo"]))
        else:
            enlace = "*%s*" % n["titulo"]
        parte = "- %s" % enlace
        if n.get("carpeta") or n.get("fecha"):
            parte += " _(%s%s)_" % (
                n.get("carpeta") or "sin carpeta",
                " · " + n["fecha"] if n.get("fecha") else "",
            )
        if n.get("resumen"):
            parte += ": %s" % n["resumen"]
        lineas.append(parte)
    return "📚 *Conocimiento nuevo esta semana (%d notas):*\n%s" % (
        len(notas),
        "\n".join(lineas),
    )


async def infra_report() -> dict[str, Any]:
    """Informe de infraestructura: backups, disco, BD, RAG, IA (domingos)."""
    import shutil
    from pathlib import Path

    backup = _read_status_file("backup-status.json")
    drill = _read_status_file("restore-drill-status.json")

    disk = {}
    try:
        usage = shutil.disk_usage("/data")
        disk = {
            "total_gb": round(usage.total / 1e9, 1),
            "usado_gb": round(usage.used / 1e9, 1),
            "libre_gb": round(usage.free / 1e9, 1),
            "pct": round(usage.used * 100 / usage.total, 1),
        }
    except Exception:
        logger.debug("Fallo esperado e ignorado", exc_info=True)

    db_size = ""
    try:
        db_size = "%.1f MB" % (Path(settings.db_path).stat().st_size / 1e6)
    except Exception:
        logger.debug("Fallo esperado e ignorado", exc_info=True)

    server = await _server_status()
    checks: list[dict[str, Any]] = []
    try:
        from src.utils.infra_monitor import run_infra_checks

        checks = await run_infra_checks()
    except Exception as e:
        logger.warning("Infra report: comprobaciones no disponibles (%s)", str(e)[:80])
    checks_txt = (
        "\n\nCOMPROBACIONES:\n"
        + "\n".join("- %s: %s" % (c.get("name", "?"), c.get("detail", "")) for c in checks)
        if checks
        else ""
    )
    raw = (
        "BACKUP:\n%s\n\nRESTORE-DRILL:\n%s\n\nDISCO (/data):\n%s\n\n"
        "TAMANO BD: %s\n\nSERVICIOS:\n%s%s"
        % (
            json.dumps(backup, ensure_ascii=False) or "(sin datos)",
            json.dumps(drill, ensure_ascii=False) or "(sin datos)",
            json.dumps(disk, ensure_ascii=False),
            db_size or "?",
            json.dumps(server, ensure_ascii=False),
            checks_txt,
        )
    )
    notas = _notas_nueva_semana()
    if notas:
        raw += "\n\nCONOCIMIENTO NUEVO (ultimos 7 dias, %d notas):\n%s" % (
            len(notas),
            "\n".join("- %s (%s)" % (n["titulo"], n["carpeta"] or "raiz") for n in notas),
        )
    text = ""
    try:
        from src.ollama_client import llm

        text = (
            await llm.chat(
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Eres el asistente de operaciones. Redacta un INFORME "
                            "SEMANAL DE INFRAESTRUCTURA en espanol, en 6-10 lineas, "
                            "con negritas de Telegram (*texto*). Incluye: estado de "
                            "los backups (fecha del ultimo snapshot y resultado de "
                            "la copia a Drive), resultado del restore-drill, disco "
                            "libre y servicios (IA/RAG/Google). Si aparece "
                            "CONOCIMIENTO NUEVO, cierra con 1-2 lineas mencionando "
                            "cuantas notas se añadieron y de que tratan (usa los "
                            "titulos tal cual). Si algo falta o "
                            "fallo, destacalo como ALERTA al principio. HONESTIDAD: "
                            "si un dato no aparece o pone '(sin datos)', di "
                            "claramente que no hay datos; NUNCA inventes resultados "
                            "ni afirmes que algo fue bien sin evidencia."
                        ),
                    },
                    {"role": "user", "content": raw},
                ],
                max_tokens=400,
            )
        ).strip()
    except Exception as e:
        logger.warning("Infra: LLM no disponible (%s)", str(e)[:120])
    if not text:
        text = "🖥 *Informe de infraestructura*\n\n" + raw

    # Alertas primero (sin depender del LLM), con la taxonomia unica:
    # cada linea lleva [NIVEL] y el titular el peor nivel del bloque.
    alertas: list[tuple[str, str]] = []
    if not backup:
        alertas.append((sev.WARNING, "No hay datos de backup (¿ha corrido el backup alguna vez?)"))
    if disk and disk.get("pct", 0) > 85:
        nivel_disco = sev.CRITICAL if float(disk.get("pct", 0)) >= 90 else sev.WARNING
        alertas.append((nivel_disco, "Disco /data al %s%%" % disk.get("pct")))
    if drill.get("integrity") not in (None, "", "ok"):
        alertas.append((sev.ERROR, "Restore-drill con integridad '%s'" % drill.get("integrity")))
    # Comprobaciones nuevas (las de backup/disco/drill ya tienen mensaje propio)
    for c in checks:
        if c.get("ok") or c.get("alertable") is False:
            continue
        if c.get("name") in ("backup", "disco", "restore-drill"):
            continue
        alertas.append(
            (sev.normalize(c.get("severity")), "%s: %s" % (c.get("name", "?"), c.get("detail", "")))
        )
    if alertas:
        peor = sev.worst(*(nivel for nivel, _texto in alertas))
        lineas = "\n".join("- [%s] %s" % (sev.tag(nivel), texto) for nivel, texto in alertas)
        text = "%s *ALERTAS [%s]:*\n%s\n\n" % (sev.emoji(peor), sev.tag(peor), lineas) + text

    if notas:
        text = text.rstrip() + "\n\n" + _bloque_conocimiento(notas)

    return {
        "success": True,
        "text": text,
        "backup": backup,
        "drill": drill,
        "disk": disk,
        "checks": checks,
        "notas_semana": len(notas),
    }


async def _save_vault_note(title: str, text: str, folder: str) -> None:
    try:
        from src.utils.obsidian_manager import overwrite_note

        await overwrite_note(title, text, folder=folder)
    except Exception as e:
        logger.warning("No se pudo guardar la nota '%s': %s", title, str(e)[:120])


# ---------------------------------------------------------------- captura


async def capture_to_vault(
    text: str,
    title: str = "",
    tags: list[str] | None = None,
    source: str = "n8n",
) -> dict[str, Any]:
    """Crea una nota .md con frontmatter y etiquetas en la boveda."""
    content = (text or "").strip()
    if not content:
        return {"success": False, "message": "Texto vacio"}
    now = datetime.now(ZoneInfo(settings.timezone))
    clean_title = (title or "").strip() or "Captura %s" % now.strftime("%Y-%m-%d %H%M")
    tag_list = [t.strip().lstrip("#") for t in (tags or []) if t and t.strip()]
    frontmatter = [
        "---",
        "title: %s" % clean_title,
        "created: %s" % now.strftime("%Y-%m-%d %H:%M"),
        "source: %s" % source,
        "tags: [%s]" % ", ".join(tag_list + ["captura"]),
        "---",
        "",
    ]
    body = "\n".join(frontmatter) + content + "\n"
    try:
        from src.utils.obsidian_manager import overwrite_note

        result = await overwrite_note(clean_title, body, folder="00-Inbox")
    except Exception as e:
        return {"success": False, "message": "No pude escribir en la boveda: %s" % str(e)[:150]}
    logger.info("Captura a boveda desde %s: %s", source, result.get("filepath"))
    return {
        "success": bool(result.get("success")),
        "message": result.get("message", ""),
        "filepath": result.get("filepath", ""),
        "title": clean_title,
    }


# --------------- Deteccion autonoma de tareas y compromisos (tareas 6/7) ---


async def detect_commitments(force: bool = False) -> dict[str, Any]:
    """Pasada autónoma sobre conversaciones y correo: detecta tareas y
    compromisos explícitos y los crea (tareas.md ítems 6 y 7).

    Honestidad: solo crea lo que el LLM marca como confianza «alta» con
    evidencia textual (fecha o compromiso citado); dedup por hash en KV,
    una vez al día (salvo `force`), y si el LLM o el correo fallan lo dice
    en vez de inventar. Sin Google, las tareas van a la BD local.
    """
    import re
    from datetime import UTC

    from src.database import db

    hoy = datetime.now(UTC).strftime("%Y-%m-%d")
    if not force and (await db.kv_get("commitments:last")) == hoy:
        return {"success": True, "skipped": "ya ejecutado hoy", "creadas": []}

    lineas: list[str] = []
    fuentes: dict[str, int] = {"chats": 0, "correos": 0, "notas": 0}

    # -- conversaciones: mensajes del usuario de las últimas 48 h --
    try:
        limite = (datetime.now(UTC) - timedelta(hours=48)).strftime("%Y-%m-%d %H:%M:%S")
        for cid in (await db.get_all_chat_ids())[:8]:
            for msg in await db.get_chat_history(cid, limit=40):
                if msg.get("role") != "user":
                    continue
                if str(msg.get("created_at") or "") < limite:
                    continue
                texto = str(msg.get("content") or "").strip()[:400]
                if texto:
                    lineas.append("[chat] %s" % texto)
                    fuentes["chats"] += 1
            if len(lineas) >= 40:
                break
    except Exception as e:
        logger.warning("Compromisos: historial de chat no disponible (%s)", str(e)[:80])

    # -- correo de las últimas 48 h --
    try:
        from src.services.google_services_manager import google_services

        if await google_services.initialize() and google_services.is_ready:
            resp = await google_services.search_gmail("newer_than:2d", max_results=10)
            for m in resp.get("messages", []) or []:
                lineas.append(
                    "[correo] De: %s | Asunto: %s | %s"
                    % (
                        str(m.get("from") or "")[:80],
                        str(m.get("subject") or "")[:100],
                        str(m.get("snippet") or "")[:200],
                    )
                )
                fuentes["correos"] += 1
    except Exception as e:
        logger.warning("Compromisos: correo no disponible (%s)", str(e)[:80])

    # -- notas de la boveda modificadas en las ultimas 48 h (fila 6) --
    try:
        from pathlib import Path

        limite_ts = time.time() - 48 * 3600
        raiz = Path(settings.obsidian_vault_path)
        candidatas = sorted(
            (f for f in raiz.rglob("*.md") if f.stat().st_mtime > limite_ts),
            key=lambda f: f.stat().st_mtime,
            reverse=True,
        )
        for f in candidatas[:8]:
            texto_nota = f.read_text(encoding="utf-8", errors="replace").strip()[:500]
            if not texto_nota:
                continue
            rel = f.relative_to(raiz)
            lineas.append("[nota] %s: %s" % (str(rel), texto_nota.replace("\n", " ")))
            fuentes["notas"] += 1
    except Exception as e:
        logger.warning("Compromisos: notas de la boveda no disponibles (%s)", str(e)[:80])

    if not lineas:
        try:
            await db.kv_set("commitments:last", hoy)
        except Exception as e:
            logger.warning("Compromisos: no se pudo guardar el gate (%s)", str(e)[:80])
        return {
            "success": True,
            "creadas": [],
            "fuentes": fuentes,
            "nota": "sin mensajes nuevos que analizar",
        }

    # -- análisis con el LLM (solo compromisos explícitos) --
    try:
        from src.ollama_client import llm

        if not getattr(llm, "_ready", False):
            await llm.initialize()
        respuesta = await llm.chat(
            messages=[
                {
                    "role": "system",
                    "content": (
                        "Detectas tareas y compromisos en mensajes personales. "
                        "Respondes SOLO con JSON."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        "Analiza estos mensajes (chats, correo y notas de la boveda) y detecta solo "
                        "COMPROMISOS EXPLICITOS del usuario o hacia el usuario:\n"
                        "- tareas: cosas que el usuario debe hacer (con fecha si la menciona)\n"
                        "- recordatorios: seguimientos a terceros (p. ej. «me lo envía el viernes»)\n"
                        "- oportunidades: proyectos, presupuestos, necesidades, ampliaciones "
                        "o problemas recurrentes que alguien plantea (nuevos, sin empezar)\n"
                        "Reglas de HONESTIDAD: confianza «alta» SOLO si el mensaje lo dice "
                        "textualmente; no infieras ni deduzcas; máximo 5; si no hay nada "
                        "claro, lista vacía.\n\n"
                        "Responde SOLO con JSON:\n"
                        '{"detecciones": [{"tipo": "tarea|recordatorio|oportunidad", '
                        '"titulo": "...", "empresa": "nombre si se menciona o null", '
                        '"fecha": "YYYY-MM-DD o null", "fuente": "chat|correo|nota", '
                        '"confianza": "alta|baja", "evidencia": "cita breve"}]}\n\n'
                        "Mensajes:\n%s" % "\n".join(lineas)[:8000]
                    ),
                },
            ],
            temperature=0.1,
            max_tokens=600,
        )
    except Exception as e:
        logger.warning("Compromisos: LLM no disponible (%s)", str(e)[:80])
        return {"success": False, "error": "LLM no disponible: %s" % str(e)[:120], "creadas": []}

    datos: dict[str, Any] = {}
    match = re.search(r"\{.*\}", respuesta or "", re.DOTALL)
    if match:
        try:
            cargado = json.loads(match.group())
            if isinstance(cargado, dict):
                datos = cargado
        except (json.JSONDecodeError, ValueError):
            datos = {}
    detecciones = datos.get("detecciones") if isinstance(datos.get("detecciones"), list) else []

    try:
        vistas = json.loads(await db.kv_get("commitments:seen") or "[]")
        if not isinstance(vistas, list):
            vistas = []
    except (json.JSONDecodeError, ValueError):
        vistas = []
    vistas = [str(v) for v in vistas]

    try:
        chat_ids = await db.get_all_chat_ids()
        chat_objetivo = chat_ids[0] if chat_ids else int((settings.admin_ids or [0])[0])
    except Exception:
        chat_objetivo = 0

    creadas: list[dict[str, Any]] = []
    fallidas: list[dict[str, Any]] = []
    omitidas = 0
    for d in detecciones:
        if not isinstance(d, dict) or str(d.get("confianza") or "").lower() != "alta":
            if isinstance(d, dict) and d.get("titulo"):
                omitidas += 1
            continue
        titulo = str(d.get("titulo") or "").strip()[:120]
        if not titulo:
            continue
        fecha = str(d.get("fecha") or "").strip() or None
        if fecha and not re.match(r"^\d{4}-\d{2}-\d{2}$", str(fecha)):
            fecha = None
        clave = "%s|%s" % (titulo.lower(), fecha or "")
        if clave in vistas:
            continue
        crudo = str(d.get("tipo") or "").strip().lower()
        tipo = crudo if crudo in ("recordatorio", "oportunidad") else "tarea"
        try:
            if tipo == "recordatorio":
                await db.add_alert(
                    chat_id=chat_objetivo,
                    message="Seguimiento: %s" % titulo,
                    alert_type="warning",
                    expires_at=fecha,
                )
            elif tipo == "oportunidad":
                # Idea 17: al CRM como lead con el siguiente paso a la vista.
                from src.services import crm_service

                nombre = str(d.get("empresa") or "").strip()[:60] or (
                    "Oportunidad — %s" % titulo[:60]
                )
                guardada = await crm_service.crear_o_actualizar(
                    nombre,
                    estado="lead",
                    proximo_paso=titulo[:160],
                    nota="Oportunidad detectada (2026-10-04): %s%s"
                    % (
                        titulo,
                        " — evidencia: %s" % str(d.get("evidencia") or "")[:120]
                        if d.get("evidencia")
                        else "",
                    ),
                )
                if not guardada.get("success"):
                    raise RuntimeError(str(guardada.get("message") or "CRM rechazo"))
            else:
                guardada = False
                try:
                    from src.services.google_services_manager import google_services

                    if google_services.is_ready:
                        r = await google_services.create_task(titulo, due=fecha)
                        guardada = bool(r.get("success"))
                except Exception:
                    guardada = False
                if not guardada:
                    await db.add_task(chat_objetivo, titulo, fecha)
            vistas.append(clave)
            creadas.append(
                {
                    "tipo": tipo,
                    "titulo": titulo,
                    "fecha": fecha,
                    "fuente": str(d.get("fuente") or ""),
                    "evidencia": str(d.get("evidencia") or "")[:120],
                }
            )
        except Exception as e:
            fallidas.append({"titulo": titulo, "error": str(e)[:80]})

    try:
        await db.kv_set("commitments:seen", json.dumps(vistas[-200:], ensure_ascii=False))
        await db.kv_set("commitments:last", hoy)
    except Exception as e:
        logger.warning("Compromisos: no se pudo guardar el estado (%s)", str(e)[:80])

    if creadas:
        texto = "📝 *Detección automática de compromisos*\n" + "\n".join(
            "- [%s] %s%s (fuente: %s)"
            % (
                c["tipo"],
                c["titulo"],
                " — vence %s" % c["fecha"] if c["fecha"] else "",
                c["fuente"] or "chat",
            )
            for c in creadas
        )
        try:
            from src.bot import bot

            for cid in settings.admin_ids or []:
                await bot.send_proactive_message(cid, texto)
        except Exception as e:
            logger.warning("Compromisos: aviso no enviado (%s)", str(e)[:80])

    logger.info(
        "Compromisos: %d creadas, %d omitidas por baja confianza, %d fallidas (fuentes: %s)",
        len(creadas),
        omitidas,
        len(fallidas),
        fuentes,
    )
    return {
        "success": True,
        "creadas": creadas,
        "fallidas": fallidas,
        "omitidas_baja_confianza": omitidas,
        "fuentes": fuentes,
    }


# --------------- Seguimiento generico de correo enviado sin respuesta -----


def _primer_email(cabecera: str) -> str:
    """Extrae el primer email de una cabecera To: 'Nombre <a@b>' o lista."""
    import re

    encontrado = re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", cabecera or "")
    return encontrado.group(0).lower() if encontrado else ""


async def check_unanswered_sent(
    dias: int = 3, max_scan: int = 8, force: bool = False
) -> dict[str, Any]:
    """Idea 15: avisa de correos enviados hace >= `dias` sin respuesta.

    Rastreador generico (no hay que crear una secuencia a mano): busca en
    `in:sent`, comprueba si el destinatario ha respondido (`from:`), excluye
    los destinatarios que ya tienen secuencia activa (esos ya tienen su
    propio flujo) y deduplica por id en KV. Un aviso por correo, una vez.
    Honestidad: sin Google o si algo falla, se devuelve el motivo en claro.
    """
    import email.utils
    from datetime import UTC

    from src.database import db

    hoy = datetime.now(UTC).strftime("%Y-%m-%d")
    if not force and (await db.kv_get("unanswered:last")) == hoy:
        return {"success": True, "skipped": "ya ejecutado hoy", "avisos": []}

    try:
        from src.services.google_services_manager import google_services

        if not (await google_services.initialize()) or not google_services.is_ready:
            try:
                await db.kv_set("unanswered:last", hoy)
            except Exception:
                logger.debug("Fallo esperado e ignorado", exc_info=True)
            return {"success": False, "message": "Google no conectado", "avisos": []}

        # Destinatarios con secuencia propia: no se duplica el aviso.
        excluidos: set[str] = set()
        try:
            for seq in await db.list_sequences():
                if str(seq.get("status") or "") == "active":
                    correo = str(seq.get("contact_email") or "").strip().lower()
                    if correo:
                        excluidos.add(correo)
        except Exception:
            logger.debug("Fallo esperado e ignorado", exc_info=True)

        enviados = (
            await google_services.search_gmail(
                "in:sent newer_than:%dd" % (dias + 4), max_results=max_scan
            )
        ).get("messages", [])

        avisos: list[dict[str, Any]] = []
        for m in enviados:
            subject = str(m.get("subject") or "(sin asunto)")
            if subject.lower().startswith("re:"):
                continue  # es un hilo de una conversacion existente
            destinatario = _primer_email(str(m.get("to") or ""))
            if not destinatario or destinatario in excluidos:
                continue
            try:
                enviado = email.utils.parsedate_to_datetime(str(m.get("date") or ""))
                if enviado.tzinfo is None:
                    enviado = enviado.replace(tzinfo=UTC)
                antiguedad = (datetime.now(UTC) - enviado).days
            except Exception:
                continue
            if antiguedad < max(1, int(dias)):
                continue
            # ¿Ha respondido el destinatario desde que se envio?
            respuestas = (
                await google_services.search_gmail(
                    "from:%s newer_than:%dd" % (destinatario, antiguedad + 1),
                    max_results=1,
                )
            ).get("messages", [])
            if respuestas:
                continue
            clave = "unanswered:seen:%s" % (m.get("id") or subject)
            if await db.kv_get(clave):
                continue
            try:
                await db.add_alert(
                    chat_id=int((settings.admin_ids or [0])[0]),
                    message="✉️ Sin respuesta (%d d): «%s» → %s"
                    % (antiguedad, subject[:80], destinatario),
                    alert_type="warning",
                    expires_at=hoy,
                )
            except Exception as e:
                logger.warning("Sin respuesta: alerta no creada (%s)", str(e)[:80])
            await db.kv_set(clave, "1")
            avisos.append(
                {
                    "asunto": subject,
                    "destinatario": destinatario,
                    "dias": antiguedad,
                }
            )

        try:
            await db.kv_set("unanswered:last", hoy)
        except Exception as e:
            logger.warning("Sin respuesta: no se pudo guardar el gate (%s)", str(e)[:80])

        if avisos:
            texto = "📮 *Correos enviados sin respuesta:*\n" + "\n".join(
                "- «%s» → %s (hace %d d)" % (a["asunto"][:60], a["destinatario"], a["dias"])
                for a in avisos
            )
            try:
                from src.bot import bot

                for cid in settings.admin_ids or []:
                    await bot.send_proactive_message(cid, texto)
            except Exception as e:
                logger.warning("Sin respuesta: aviso no enviado (%s)", str(e)[:80])

        logger.info("Sin respuesta: %d avisos de %d enviados", len(avisos), len(enviados))
        return {
            "success": True,
            "avisos": avisos,
            "escaneados": len(enviados),
            "excluidos_secuencias": len(excluidos),
        }
    except Exception as e:
        logger.warning("Sin respuesta: fallo (%s)", str(e)[:120])
        return {"success": False, "error": str(e)[:150], "avisos": []}
