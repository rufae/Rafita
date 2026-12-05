"""API de la web SPA (Fase 3, 2026-09-29).

Expone auth (email/clave + Google), chat (mismo Agent Core que Telegram,
con chat_id propio por usuario web), boveda (vista Baul) y el token de
llamada. Telegram sigue funcionando igual: ambos canales comparten cerebro.
"""

import secrets
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse

from src.config import settings
from src.database import db
from src.logger import logger
from src.utils.path_safety import resolve_within
from src.utils.web_auth import (
    create_token,
    decode_token,
    exchange_google_code,
    google_auth_url,
    google_configured,
    google_device_poll,
    google_device_start,
    hash_password,
    verify_password,
)

router = APIRouter(prefix="/api")

# Espacio de chat_id propio para la web (no colisiona con los de Telegram).
WEB_CHAT_BASE = 900_000_000
# Estados OAuth en memoria (un solo proceso) con caducidad.
_GOOGLE_STATES: dict[str, float] = {}
# Sesiones del flujo de dispositivo: state -> {device_code, exp}
_DEVICE_SESSIONS: dict[str, dict[str, Any]] = {}
_STATE_TTL_S = 600
_MAX_NOTE_BYTES = 512_000


def _podar_estados_auth() -> None:
    """Limpia estados OAuth caducados.

    Fuga detectada en la revisión 2026-10-28: los estados/sesiones de flujo
    abandonados (el usuario cancela el consentimiento) se quedaban en memoria
    para siempre. Poda oportunista al insertar.
    """
    ahora = time.time()
    caducados = [k for k, exp in _GOOGLE_STATES.items() if ahora > exp]
    for k in caducados:
        _GOOGLE_STATES.pop(k, None)
    caducados = [k for k, s in _DEVICE_SESSIONS.items() if ahora > s.get("exp", 0.0)]
    for k in caducados:
        _DEVICE_SESSIONS.pop(k, None)


def _vault_root() -> Path:
    return settings.obsidian_vault_path


def _web_dir() -> Path:
    for candidate in (
        Path("/workspace/web/app"),
        Path(__file__).resolve().parents[3] / "web" / "app",
    ):
        if candidate.exists():
            return candidate
    return Path("/workspace/web/app")


async def require_user(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    token = ""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    payload = decode_token(token)
    if not payload:
        raise HTTPException(status_code=401, detail="No autenticado")
    user = await db.get_web_user(int(payload.get("sub", 0)))
    if not user:
        raise HTTPException(status_code=401, detail="Usuario no encontrado")
    return user


async def require_admin(user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
    if not user.get("is_admin"):
        raise HTTPException(status_code=403, detail="Solo administradores")
    return user


def _user_public(user: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": user["id"],
        "email": user["email"],
        "is_admin": bool(user.get("is_admin")),
    }


# ---------- auth ----------


# Auditoria M1 (2026-12): fuerza bruta contra /api/auth/login — 10 fallos
# por email en 15 min -> 429, y el password se valida SIEMPRE contra un hash
# (aunque el usuario no exista) para no permitir enumerar emails por timing.
_LOGIN_FALLOS: dict[str, list[float]] = {}
_LOGIN_VENTANA_S = 900
_LOGIN_MAX = 10
_HASH_DUMMY = ""


def _login_hash_dummy() -> str:
    global _HASH_DUMMY
    if not _HASH_DUMMY:
        import secrets as _secrets

        from src.utils.web_auth import hash_password as _hp

        _HASH_DUMMY = _hp(_secrets.token_hex(16))
    return _HASH_DUMMY


def _login_bloqueado(email: str) -> bool:
    import time as _time

    ahora = _time.time()
    ts = [t for t in _LOGIN_FALLOS.get(email, []) if ahora - t < _LOGIN_VENTANA_S]
    _LOGIN_FALLOS[email] = ts
    return len(ts) >= _LOGIN_MAX


def _login_registra_fallo(email: str) -> None:
    import time as _time

    if len(_LOGIN_FALLOS) > 1000:
        _LOGIN_FALLOS.clear()
    _LOGIN_FALLOS.setdefault(email, []).append(_time.time())


@router.post("/auth/login")
async def auth_login(request: Request):
    body = await request.json()
    email = str(body.get("email", "")).strip().lower()
    password = str(body.get("password", ""))
    if _login_bloqueado(email):
        raise HTTPException(status_code=429, detail="Demasiados intentos. Espera unos minutos.")
    user = await db.get_web_user_by_email(email)
    objetivo = user.get("password_hash", "") if user else _login_hash_dummy()
    if not user or not verify_password(password, objetivo):
        _login_registra_fallo(email)
        raise HTTPException(status_code=401, detail="Email o contraseña incorrectos")
    if not (settings.web_auth_secret or "").strip():
        raise HTTPException(status_code=503, detail="Login web deshabilitado (WEB_AUTH_SECRET)")
    return {"token": create_token(user), "user": _user_public(user)}


@router.post("/auth/register")
async def auth_register(request: Request):
    if not settings.web_allow_registration:
        raise HTTPException(
            status_code=403,
            detail="Registro deshabilitado (WEB_ALLOW_REGISTRATION=false)",
        )
    body = await request.json()
    email = str(body.get("email", "")).strip().lower()
    password = str(body.get("password", ""))
    if "@" not in email or len(email) < 5:
        raise HTTPException(status_code=400, detail="Email invalido")
    if len(password) < 8:
        raise HTTPException(status_code=400, detail="La contraseña debe tener 8+ caracteres")
    if await db.get_web_user_by_email(email):
        raise HTTPException(status_code=409, detail="Ese email ya esta registrado")
    user_id = await db.create_web_user(email, hash_password(password), is_admin=False)
    user = await db.get_web_user(user_id)
    if not user:
        raise HTTPException(status_code=500, detail="No se pudo crear el usuario")
    logger.info("Web: usuario registrado (%s)", email)
    return {"token": create_token(user), "user": _user_public(user)}


@router.get("/auth/me")
async def auth_me(user: dict[str, Any] = Depends(require_admin)):
    return {"user": _user_public(user)}


@router.get("/auth/google/status")
async def auth_google_status():
    """La SPA consulta esto para saber si ofrecer el boton de Google."""
    return {
        "configured": google_configured(),
        "login_ready": bool((settings.web_auth_secret or "").strip()),
    }


@router.get("/auth/google/start")
async def auth_google_start(request: Request):
    if not google_configured():
        # Nunca un JSON crudo en el navegador: se vuelve a la SPA con el aviso.
        return RedirectResponse("/app/#google-error=no_config")
    base = str(request.base_url)
    state = secrets.token_urlsafe(24)
    _podar_estados_auth()
    _GOOGLE_STATES[state] = time.time() + _STATE_TTL_S
    return RedirectResponse(google_auth_url(state, base))


@router.get("/auth/google/callback")
async def auth_google_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    # Cualquier fallo vuelve a la SPA con un aviso amigable (nunca JSON).
    if error:
        return RedirectResponse("/app/#google-error=denied")
    expira = _GOOGLE_STATES.pop(state, 0.0)
    if not state or expira < time.time():
        return RedirectResponse("/app/#google-error=state")
    info = await exchange_google_code(code, str(request.base_url))
    if not info or not info.get("email"):
        return RedirectResponse("/app/#google-error=google")
    user = await _upsert_google_user(str(info["email"]))
    if not (settings.web_auth_secret or "").strip():
        raise HTTPException(status_code=503, detail="Login web deshabilitado (WEB_AUTH_SECRET)")
    return RedirectResponse("/app/#token=%s" % create_token(user))


def _email_web_permitido(email: str) -> bool:
    """Whitelist WEB_ALLOWED_EMAILS (auditoria C2). Vacio = sin altas nuevas."""
    permitidos = {
        item.strip().lower()
        for item in (settings.web_allowed_emails or "").split(",")
        if item.strip()
    }
    return email.strip().lower() in permitidos


async def _upsert_google_user(email: str) -> dict[str, Any]:
    """Login o alta del usuario de Google (el primero es admin)."""
    email = email.strip().lower()
    user = await db.get_web_user_by_email(email)
    if user:
        return user
    # Alta nueva: sólo emails de la whitelist (auditoria C2). Sin lista
    # configurada no se crea NADIE nuevo (fail-closed).
    if not _email_web_permitido(email):
        logger.warning("Web: login Google rechazado (no whitelist): %s", email)
        raise HTTPException(
            status_code=403,
            detail="Cuenta no autorizada. Anade tu email a WEB_ALLOWED_EMAILS.",
        )
    sin_usuarios = await db.count_web_users() == 0
    es_admin = sin_usuarios or email == (settings.web_admin_email or "").strip().lower()
    user_id = await db.create_web_user(email, "", is_admin=es_admin)
    creado = await db.get_web_user(user_id)
    if not creado:
        raise HTTPException(status_code=500, detail="No se pudo crear el usuario")
    logger.info("Web: usuario creado via Google (%s)", email)
    return creado


@router.post("/auth/google/device/start")
async def auth_google_device_start():
    """Inicia Sign in with Google por flujo de dispositivo (ideal para LAN)."""
    if not google_configured():
        return JSONResponse(
            status_code=503,
            content={
                "error": "Google no configurado para la web",
                "hint": (
                    "Crea un cliente OAuth de tipo 'TVs and Limited Input devices' en "
                    "Google Cloud Console y define GOOGLE_WEB_CLIENT_ID y "
                    "GOOGLE_WEB_CLIENT_SECRET en el .env (no necesita redirect URI)."
                ),
            },
        )
    datos = await google_device_start()
    if not datos or not datos.get("device_code"):
        raise HTTPException(status_code=502, detail="Google no respondio al iniciar el flujo")
    state = secrets.token_urlsafe(16)
    _podar_estados_auth()
    _DEVICE_SESSIONS[state] = {
        "device_code": datos["device_code"],
        "exp": time.time() + int(datos.get("expires_in", 1800) or 1800),
    }
    return {
        "state": state,
        "user_code": datos.get("user_code", ""),
        "verification_url": datos.get("verification_url") or datos.get("verification_uri", ""),
        "interval": int(datos.get("interval", 5) or 5),
        "expires_in": int(datos.get("expires_in", 1800) or 1800),
    }


@router.get("/auth/google/device/poll")
async def auth_google_device_poll(state: str):
    sesion = _DEVICE_SESSIONS.get(state)
    if not sesion:
        raise HTTPException(status_code=404, detail="Sesion de dispositivo no encontrada")
    if float(sesion.get("exp", 0)) < time.time():
        _DEVICE_SESSIONS.pop(state, None)
        raise HTTPException(status_code=410, detail="Codigo caducado; vuelve a intentarlo")
    resultado = await google_device_poll(str(sesion["device_code"]))
    if resultado.get("status") == "pending":
        return {"status": "pending"}
    if resultado.get("status") != "ok":
        _DEVICE_SESSIONS.pop(state, None)
        raise HTTPException(
            status_code=401,
            detail="No se pudo validar la cuenta (%s)" % resultado.get("detail", "?"),
        )
    _DEVICE_SESSIONS.pop(state, None)
    user = await _upsert_google_user(str(resultado.get("email", "")))
    if not (settings.web_auth_secret or "").strip():
        raise HTTPException(status_code=503, detail="Login web deshabilitado (WEB_AUTH_SECRET)")
    return {"status": "ok", "token": create_token(user), "user": _user_public(user)}


@router.get("/auth/users")
async def auth_users(_admin: dict[str, Any] = Depends(require_admin)):
    return {"users": await db.list_web_users()}


# ---------- chat (mismo cerebro que Telegram) ----------


@router.post("/chat")
async def web_chat(request: Request, user: dict[str, Any] = Depends(require_admin)):
    body = await request.json()
    message = str(body.get("message", "")).strip()
    if not message:
        raise HTTPException(status_code=400, detail="Mensaje vacio")
    chat_id = WEB_CHAT_BASE + int(user["id"])

    # Comandos tipo Telegram también en el chat web (mejora demo 2026-10-03):
    # '/demo' y '/ayuda' ejecutan lo mismo que en Telegram en vez de caer en
    # el modelo como texto libre.
    if message.startswith("/"):
        comando = message.split()[0].lstrip("/").lower()
        if comando == "demo":
            from src.handlers.demo import build_demo_text

            return {"reply": (await build_demo_text(chat_id))[:4000], "chat_id": chat_id}
        if comando == "confirmar":
            from src.handlers.chat import ejecutar_pendiente

            return {"reply": await ejecutar_pendiente(chat_id), "chat_id": chat_id}
        if comando in ("ayuda", "help", "start"):
            from src.handlers.chat import build_ayuda_text

            return {"reply": build_ayuda_text(), "chat_id": chat_id}
        if comando == "backup":
            from src.utils.backup import trigger_system_backup

            return {"reply": trigger_system_backup("web").get("message", ""), "chat_id": chat_id}
        if comando == "backup_zip":
            return {
                "reply": (
                    "El respaldo ZIP de datos (BD + excels) se genera en "
                    "Telegram con /backup_zip. Desde aqui pide la copia "
                    "completa con /backup."
                ),
                "chat_id": chat_id,
            }
        if comando == "sync_google":
            # Mismo cerebro que Telegram (/sync_google): antes caia en el
            # modelo, que respondia con un enlace de enlace en vez de sincronizar.
            from src.utils.google_brain_sync import sync_google_to_vault

            try:
                result = await sync_google_to_vault()
                reply = str(result.get("message", "Resultado desconocido."))
            except Exception as e:  # noqa: BLE001 - honestidad ante fallos
                logger.warning("Web /sync_google fallo: %s", str(e)[:200])
                reply = (
                    "No pude sincronizar Google (%s). Revisa la conexión "
                    "con /setup_google." % str(e)[:150]
                )
            return {"reply": reply, "chat_id": chat_id}

    from src.core import generate_response

    reply = await generate_response(message, chat_id)
    return {"reply": reply, "chat_id": chat_id}


@router.get("/chat/history")
async def web_chat_history(
    limit: int = 30,
    offset: int = 0,
    user: dict[str, Any] = Depends(require_user),
):
    chat_id = WEB_CHAT_BASE + int(user["id"])
    rows = await db.get_chat_history(chat_id, limit=max(1, min(100, limit)), offset=max(0, offset))
    return {"messages": list(reversed(rows)), "offset": max(0, offset)}


# ---------- llamada ----------


@router.get("/call/token")
async def call_token(_user: dict[str, Any] = Depends(require_admin)):
    from src.utils.security_manager import get_or_create_voice_call_token

    return {"token": get_or_create_voice_call_token()}


# ---------- boveda (vista Baul) ----------


def _note_entry(ruta: Path, root: Path) -> dict[str, Any]:
    stat = ruta.stat()
    return {
        "path": str(ruta.relative_to(root)),
        "title": ruta.stem,
        "folder": str(ruta.parent.relative_to(root)) if ruta.parent != root else "",
        "modified": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M"),
        "size": stat.st_size,
    }


@router.get("/vault/notes")
async def vault_notes(
    query: str = "",
    folder: str = "",
    limit: int = 100,
    offset: int = 0,
    _user: dict[str, Any] = Depends(require_user),
):
    """Lista notas con paginacion real (Fase 4.3): `total` es el total de
    coincidencias y `notes` es la pagina [offset, offset+limit)."""
    root = _vault_root()
    if not root.exists():
        return {"notes": [], "total": 0}
    query_lower = query.strip().lower()
    folder_lower = folder.strip().strip("/").lower()
    pagina = max(1, min(300, limit))
    salto = max(0, offset)
    notas: list[dict[str, Any]] = []
    total = 0
    for ruta in sorted(root.rglob("*.md")):
        rel = ruta.relative_to(root)
        if any(part.startswith(".") for part in rel.parts):
            continue
        if folder_lower and not str(rel).lower().startswith(folder_lower):
            continue
        if query_lower:
            nombre = str(rel).lower()
            coincide = query_lower in nombre
            if not coincide:
                try:
                    contenido = ruta.read_text(encoding="utf-8", errors="ignore")[:4096]
                    coincide = query_lower in contenido.lower()
                except OSError:
                    coincide = False
            if not coincide:
                continue
        if total >= salto and len(notas) < pagina:
            notas.append(_note_entry(ruta, root))
        total += 1
    return {"notes": notas, "total": total, "offset": salto}


@router.get("/vault/note")
async def vault_read(path: str, _user: dict[str, Any] = Depends(require_admin)):
    root = _vault_root()
    try:
        destino = resolve_within(root, root / path)
    except ValueError:
        raise HTTPException(status_code=400, detail="Ruta fuera de la boveda")
    if not destino.exists() or not destino.is_file():
        raise HTTPException(status_code=404, detail="Nota no encontrada")
    return {"path": path, "content": destino.read_text(encoding="utf-8", errors="ignore")}


@router.post("/vault/note")
async def vault_write(request: Request, _user: dict[str, Any] = Depends(require_admin)):
    body = await request.json()
    path = str(body.get("path", "")).strip()
    content = str(body.get("content", ""))
    if not path.endswith(".md"):
        raise HTTPException(status_code=400, detail="Solo se permiten notas .md")
    if len(content.encode("utf-8")) > _MAX_NOTE_BYTES:
        raise HTTPException(status_code=413, detail="Nota demasiado grande")
    root = _vault_root()
    try:
        destino = resolve_within(root, root / path)
    except ValueError:
        raise HTTPException(status_code=400, detail="Ruta fuera de la boveda")
    if any(part.startswith(".") for part in destino.relative_to(root).parts):
        raise HTTPException(status_code=400, detail="Ruta no permitida")
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(content, encoding="utf-8")
    logger.info("Web: nota guardada %s", destino.name)
    return {"success": True, "path": str(destino.relative_to(root))}


@router.delete("/vault/note")
async def vault_delete(path: str, _user: dict[str, Any] = Depends(require_admin)):
    root = _vault_root()
    if not path.endswith(".md"):
        raise HTTPException(status_code=400, detail="Solo se pueden borrar notas .md")
    try:
        destino = resolve_within(root, root / path)
    except ValueError:
        raise HTTPException(status_code=400, detail="Ruta fuera de la boveda")
    if destino == root or not destino.exists():
        raise HTTPException(status_code=404, detail="Nota no encontrada")
    destino.unlink()
    logger.info("Web: nota borrada %s", destino.name)
    return {"success": True}


# ---------- reuniones (Fase 4) ----------


@router.post("/meetings")
async def meetings_create(
    file: UploadFile = File(...),
    title: str = Form(""),
    user: dict[str, Any] = Depends(require_user),
):
    from src.services import meeting_service

    # Limite antes de leer: antes se hacia await file.read() completo y el
    # limite de 200 MB se comprobaba despues, asi que un audio enorme podia
    # agotar la RAM del proceso.
    datos = await file.read(meeting_service.MAX_AUDIO_BYTES + 1)
    if not datos:
        raise HTTPException(status_code=400, detail="Audio vacio")
    if len(datos) > meeting_service.MAX_AUDIO_BYTES:
        raise HTTPException(
            status_code=413,
            detail="Audio demasiado grande (max %d MB)"
            % (meeting_service.MAX_AUDIO_BYTES // 1024 // 1024),
        )
    try:
        resultado = await meeting_service.crear_desde_subida(
            int(user["id"]), title, file.filename or "audio.webm", datos
        )
    except ValueError as e:
        raise HTTPException(status_code=413, detail=str(e))
    return resultado


@router.get("/meetings")
async def meetings_list(user: dict[str, Any] = Depends(require_admin)):
    from src.services import meeting_service

    return {"meetings": await meeting_service.listar(int(user["id"]))}


@router.get("/meetings/{meeting_id}")
async def meetings_detail(meeting_id: int, user: dict[str, Any] = Depends(require_admin)):
    from src.services import meeting_service

    detalle = await meeting_service.detalle(meeting_id, int(user["id"]))
    if not detalle:
        raise HTTPException(status_code=404, detail="Reunion no encontrada")
    return detalle


@router.patch("/meetings/{meeting_id}")
async def meetings_update(
    meeting_id: int, request: Request, user: dict[str, Any] = Depends(require_user)
):
    """Edita titulo y/o transcripcion (el acta del Baul se actualiza)."""
    from src.services import meeting_service

    body = await request.json()
    actualizada = await meeting_service.editar(
        meeting_id,
        int(user["id"]),
        titulo=body.get("title"),
        transcripcion=body.get("transcript"),
    )
    if not actualizada:
        raise HTTPException(status_code=404, detail="Reunion no encontrada")
    return {
        "success": True,
        "meeting": {
            "id": actualizada["id"],
            "title": actualizada["title"],
            "transcript": actualizada["transcript"],
        },
    }


@router.delete("/meetings/{meeting_id}")
async def meetings_delete(
    meeting_id: int,
    borrar_nota: bool = True,
    user: dict[str, Any] = Depends(require_user),
):
    from src.services import meeting_service

    if not await meeting_service.borrar(meeting_id, int(user["id"]), borrar_nota=borrar_nota):
        raise HTTPException(status_code=404, detail="Reunion no encontrada")
    return {"success": True}


# ---------- RGPD (mejora 7): exportar y borrar datos ----------


@router.get("/gdpr/export")
async def gdpr_export(user: dict[str, Any] = Depends(require_admin)):
    """Derecho de acceso: exporta todos los datos del usuario en JSON."""
    uid = int(user["id"])
    # Los datos web viven en dos espacios de id: el chat en WEB_CHAT_BASE+id
    # (web_api) y las reuniones en user_id.
    data = await db.export_user_data(WEB_CHAT_BASE + uid, uid)
    return data


@router.post("/gdpr/delete")
async def gdpr_delete(request: Request, user: dict[str, Any] = Depends(require_admin)):
    """Derecho de supresión: borra todos los datos del usuario (confirm=true)."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    if body.get("confirm") is not True:
        raise HTTPException(
            status_code=400,
            detail="Esta accion borra todos tus datos de forma irreversible; envia confirm=true",
        )
    uid = int(user["id"])
    deleted = await db.delete_user_data(WEB_CHAT_BASE + uid, uid)
    return {"success": True, "deleted": deleted}


# ---------- Notificaciones web push (PWA, mejora 6) ----------


@router.get("/push/config")
async def push_public_config() -> dict[str, Any]:
    """Clave publica VAPID y estado del push (no sensible; sin auth)."""
    from src.services.push_service import push_config

    return await push_config()


@router.post("/push/subscribe")
async def push_subscribe(request: Request, user: dict[str, Any] = Depends(require_admin)):
    """Guarda la suscripcion push del navegador (PushSubscription.toJSON())."""
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="JSON invalido")
    from src.services.push_service import subscribe

    return await subscribe(payload, int(user["id"]))


@router.post("/push/unsubscribe")
async def push_unsubscribe(request: Request, user: dict[str, Any] = Depends(require_admin)):
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="JSON invalido")
    from src.services.push_service import unsubscribe

    return await unsubscribe(payload)
