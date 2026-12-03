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
RESTRICTED = "sk-restricted"
seen_auth: list[str] = []
auth_checks: list[str] = []


def _free_port() -> int:
	with socket.socket() as s:
		s.bind(("127.0.0.1", 0))
		return s.getsockname()[1]


async def _auths(request: Request) -> JSONResponse:
	auth_checks.append(request.headers.get("authorization") or "")
	if request.headers.get("authorization") == f"Bearer {RESTRICTED}":
		return JSONResponse({"detail": "endpoint not allowed"}, status_code=403)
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
def mcp_url():
	upstream_port, mcp_port = _free_port(), _free_port()
	upstream = Starlette(routes=[
		Route("/api/v1/auths/", _auths),
		Route("/api/v1/knowledge/", _knowledge),
	])
	_serve(upstream, upstream_port)

	values = {
		"VISION4NX_URL": f"http://127.0.0.1:{upstream_port}",
		"VISION4NX_API_KEY": "service-key-must-not-be-used",
		"MCP_AUTH_MODE": "passthrough",
	}
	saved_env = {name: os.environ.get(name) for name in values}
	os.environ.update(values)  # for a first import of the package (server builds its app then)
	from vision4nx_kb_mcp import auth, vision4nx
	from vision4nx_kb_mcp.config import settings
	from vision4nx_kb_mcp.server import create_app

	# settings may predate this test (imported by another one): set its values directly
	saved_settings = settings.model_dump()
	for name, value in values.items():
		setattr(settings, name.lower(), value)
	auth._cache.clear()
	auth._refused.clear()
	auth._client = vision4nx._client = None
	_serve(create_app(), mcp_port)
	yield f"http://127.0.0.1:{mcp_port}/mcp"

	for name, value in saved_settings.items():
		setattr(settings, name, value)
	auth._client = vision4nx._client = None
	for name, value in saved_env.items():
		if value is None:
			os.environ.pop(name, None)
		else:
			os.environ[name] = value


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


def _list_tools(mcp_url: str, key: str) -> httpx.Response:
	return httpx.post(mcp_url, headers={"Authorization": f"Bearer {key}", "Accept": "application/json, text/event-stream"},
		json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})


def test_endpoint_restriction_is_named(mcp_url: str) -> None:
	response = _list_tools(mcp_url, RESTRICTED)
	assert response.status_code == 403
	assert "/api/v1/auths/" in response.json()["error"]["message"]


def test_rejected_key_is_not_rechecked_at_once(mcp_url: str) -> None:
	auth_checks.clear()
	assert _list_tools(mcp_url, "sk-retry").status_code == 401
	assert _list_tools(mcp_url, "sk-retry").status_code == 401
	assert auth_checks == ["Bearer sk-retry"]


@pytest.mark.asyncio
async def test_non_json_answer_is_a_clear_error() -> None:
	from starlette.datastructures import Headers

	from vision4nx_kb_mcp import auth

	class Html:
		status_code = 200
		is_error = False

		def json(self):
			raise ValueError("not json")

	class Client:
		async def get(self, *args, **kwargs):
			return Html()

	saved_client, saved_mode = auth._client, auth.settings.mcp_auth_mode
	auth._client, auth.settings.mcp_auth_mode = Client(), "passthrough"
	try:
		with pytest.raises(auth.AuthError) as error:
			await auth.verify_request(Headers({"authorization": "Bearer sk-html"}))
		assert error.value.status == 502 and "VISION4NX_URL" in str(error.value)
	finally:
		auth._client, auth.settings.mcp_auth_mode = saved_client, saved_mode
