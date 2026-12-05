"""Bloqueo de SSRF (auditoria A2 de seguridad, 2026-12).

Las tools de lectura de URL (fetch_pagina, web_search) y los webhooks
salientes no deben poder alcanzar servicios internos del usuario: loopback,
RFC1918, link-local, la red CGNAT de Tailscale (100.64/10) ni metadata
cloud (169.254.169.254). Sin esto, un prompt inyectado (o una URL en una
nota) podia mapear la red interna, golpear /ready del propio gateway o
quemar Ollama/n8n.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlparse


def es_interna(ip: str) -> bool:
    """True para cualquier direccion no global (privada, loopback,
    link-local, CGNAT/Tailscale, reserved)."""
    try:
        addr = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return True
    return not addr.is_global


async def host_interno(host: str) -> bool:
    """Resuelve el host y comprueba si CUALQUIER IP es interna.

    Si no resuelve, no bloquea: la propia peticion fallara al conectar.
    """
    literal = host.strip("[]")
    try:
        ipaddress.ip_address(literal)
        return es_interna(literal)
    except ValueError:
        pass
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, OSError):
        return False
    # str(): getaddrinfo puede devolver scope-id int en IPv6
    return any(es_interna(str(info[4][0])) for info in infos)


async def url_interna(url: str) -> bool:
    """¿Esta URL apunta (o redirige) a algo interno?"""
    try:
        parsed = urlparse(url)
    except ValueError:
        return True
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return True
    return await host_interno(parsed.hostname)


async def get_seguro(client, url: str, **kwargs):
    """GET con doble validacion: URL inicial + cada salto de redirect.

    httpx ejecuta el hook 'request' en cada peticion de la cadena, asi que
    un redirect publico -> interno tambien queda bloqueado.
    """

    async def _validar(request):
        if await url_interna(str(request.url)):
            raise RuntimeError("URL interna bloqueada (SSRF): %s" % request.url)

    client.event_hooks = {"request": [_validar]}
    return await client.get(url, **kwargs)
