"""Offline check of client auth: a fake Vision 4 NX instance and the real MCP server,
both served over HTTP, driven by the real MCP client.

    pytest tests/test_auth.py
"""

import os
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

GOOD = "sk-good"
seen_auth: list[str] = []


def _free_port() -> int:
	with socket.socket() as s:
		s.bind(("127.0.0.1", 0))
		return s.getsockname()[1]


async def _auths(request: Request) -> JSONResponse:
	if request.headers.get("authorization") != f"Bearer {GOOD}":
		return JSONResponse({"detail": "invalid"}, status_code=401)
	return JSONResponse({"id": "u1", "email": "customer@example.com"})


async def _knowledge(request: Request) -> JSONResponse:
	seen_auth.append(request.headers.get("authorization") or "")
	return JSONResponse({"items": [{"id": "kb1", "name": "NX", "description": ""}], "total": 1})


def _serve(app, port: int) -> None:
	server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
	threading.Thread(target=server.run, daemon=True).start()
	for _ in range(100):
		try:
			socket.create_connection(("127.0.0.1", port), timeout=0.1).close()
			return
		except OSError:
			time.sleep(0.05)
	raise RuntimeError(f"server on {port} did not start")


@pytest.fixture(scope="module")
def mcp_url() -> str:
	upstream_port, mcp_port = _free_port(), _free_port()
	upstream = Starlette(routes=[
		Route("/api/v1/auths/", _auths),
		Route("/api/v1/knowledge/", _knowledge),
	])
	_serve(upstream, upstream_port)
	os.environ.update({
		"VISION4NX_URL": f"http://127.0.0.1:{upstream_port}",
		"VISION4NX_API_KEY": "service-key-must-not-be-used",
		"MCP_AUTH_MODE": "passthrough",
	})
	from vision4nx_kb_mcp.server import app  # reads the environment above

	_serve(app, mcp_port)
	return f"http://127.0.0.1:{mcp_port}/mcp"


def test_health_is_open(mcp_url: str) -> None:
	assert httpx.get(mcp_url.replace("/mcp", "/health")).status_code == 200


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer sk-wrong"}, {"Authorization": "Basic x"}])
def test_rejects_missing_or_wrong_key(mcp_url: str, headers: dict) -> None:
	response = httpx.post(mcp_url, headers={**headers, "Accept": "application/json, text/event-stream"},
		json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
	assert response.status_code == 401
	assert response.headers["www-authenticate"].startswith("Bearer")


@pytest.mark.asyncio
async def test_tool_calls_upstream_with_the_clients_key(mcp_url: str) -> None:
	from mcp import ClientSession
	from mcp.client.streamable_http import streamablehttp_client

	seen_auth.clear()
	async with streamablehttp_client(mcp_url, headers={"Authorization": f"Bearer {GOOD}"}) as (read, write, _):
		async with ClientSession(read, write) as session:
			await session.initialize()
			result = await session.call_tool("list_knowledge_bases", {})
			assert not result.isError, result
	assert seen_auth == [f"Bearer {GOOD}"]
