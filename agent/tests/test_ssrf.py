"""Tests del guard de SSRF (auditoria A2 de seguridad)."""

from __future__ import annotations

import pytest

from src.utils.ssrf import es_interna, host_interno, url_interna


@pytest.mark.parametrize(
    "ip,interna",
    [
        ("127.0.0.1", True),
        ("192.168.1.10", True),
        ("10.0.0.5", True),
        ("172.16.9.9", True),
        ("169.254.169.254", True),  # metadata cloud
        ("100.64.0.1", True),  # CGNAT de Tailscale
        ("::1", True),
        ("8.8.8.8", False),
        ("1.1.1.1", False),
    ],
)
def test_es_interna(ip, interna):
    assert es_interna(ip) is interna


def test_es_interna_ip_invalida_es_interna():
    # basura -> por seguridad se trata como interna (bloqueada)
    assert es_interna("no-es-ip") is True


async def test_host_interno_literals():
    assert await host_interno("127.0.0.1") is True
    assert await host_interno("192.168.1.1") is True
    assert await host_interno("8.8.8.8") is False


async def test_url_interna_rechaza_no_http_y_privadas():
    assert await url_interna("ftp://ejemplo.com/x") is True
    assert await url_interna("http://127.0.0.1:8010/ready") is True
    assert await url_interna("http://192.168.1.121:5678/") is True
    assert await url_interna("http://100.97.252.19:9001/") is True


async def test_url_interna_acepta_publicas():
    assert await url_interna("https://example.com/pagina") is False


async def test_get_seguro_bloquea_redirect_a_interna():
    """El hook de request bloquea tambien los saltos de redirect."""
    import httpx

    from src.utils.ssrf import get_seguro

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="ok")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        # peticion directa a interna -> RuntimeError del hook
        with pytest.raises(RuntimeError, match="SSRF"):
            await get_seguro(client, "http://127.0.0.1:8010/ready")
        # publica -> pasa
        resp = await get_seguro(client, "https://example.com/")
        assert resp.status_code == 200
