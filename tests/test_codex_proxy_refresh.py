"""codex-oauth: its own proxy, and one token refresh for concurrent requests."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from router_mcp.adapters.codex_oauth import CODEX_TOKEN_REFRESH_URL, CodexOAuthAdapter
from router_mcp.domain.errors import ProviderUnavailable


def _adapter(tmp_path, **kw) -> CodexOAuthAdapter:
    auth = tmp_path / "auth.json"
    auth.write_text(json.dumps({"tokens": {"access_token": "old", "refresh_token": "r1"}}))
    return CodexOAuthAdapter(
        auth_path=str(auth),
        base_url="https://codex.test",
        main_model="m",
        image_model="i",
        size="auto",
        quality="auto",
        **kw,
    )


async def test_concurrent_requests_spend_the_refresh_token_once(tmp_path):
    adapter = _adapter(tmp_path)
    spent: list[str] = []

    async def backend(request: httpx.Request) -> httpx.Response:
        if str(request.url) == CODEX_TOKEN_REFRESH_URL:
            spent.append(request.content.decode())
            await asyncio.sleep(0.01)
            return httpx.Response(200, json={"access_token": "new", "refresh_token": "r2"})
        await asyncio.sleep(0)
        ok = request.headers["authorization"] == "Bearer new"
        return httpx.Response(200 if ok else 401, json={"models": []})

    await adapter.close()
    adapter._client = httpx.AsyncClient(transport=httpx.MockTransport(backend))
    await asyncio.gather(*(adapter.list_catalog() for _ in range(5)))
    await adapter.close()

    assert len(spent) == 1
    assert adapter._load_tokens() == {"access_token": "new", "refresh_token": "r2"}


@pytest.mark.parametrize("empty", [None, "", "  "])
async def test_empty_proxy_is_no_proxy(tmp_path, empty):
    await _adapter(tmp_path, proxy_url=empty).close()


async def test_requests_and_refresh_go_through_the_proxy(tmp_path):
    seen: list[str] = []

    async def proxy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        seen.append(head.split(b"\r\n")[0].decode())
        writer.write(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(proxy, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    adapter = _adapter(tmp_path, proxy_url=f"http://127.0.0.1:{port}", retries=0)
    try:
        # A proxy that refuses the tunnel is an outage, not a crash.
        with pytest.raises(ProviderUnavailable):
            await adapter._with_recovery({"model": "m"}, None)
        with pytest.raises(httpx.ProxyError):
            await adapter._refresh_tokens(adapter._load_tokens())
    finally:
        await adapter.close()
        server.close()

    assert seen == [
        "CONNECT codex.test:443 HTTP/1.1",
        "CONNECT auth.openai.com:443 HTTP/1.1",
    ]
