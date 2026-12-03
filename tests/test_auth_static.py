"""Client auth without a Vision 4 NX instance: modes static (token list) and none,
and how an empty MCP_AUTH_MODE picks between them. /health is always open.

    python -m pytest tests/test_auth_static.py
"""

import asyncio
import os

import pytest

os.environ.setdefault("VISION4NX_URL", "https://example.invalid")
os.environ.setdefault("VISION4NX_API_KEY", "service-key-for-tests")

from starlette.datastructures import Headers  # noqa: E402

from vision4nx_kb_mcp import auth  # noqa: E402
from vision4nx_kb_mcp.config import settings  # noqa: E402


def _headers(**kw):
	return Headers({k.replace("_", "-"): v for k, v in kw.items()})


def _verify(**kw):
	return asyncio.run(auth.verify_request(_headers(**kw)))


def _run(path, authorization=None):
	sent = []
	scope = {"type": "http", "path": path, "headers": [(b"authorization", authorization.encode())] if authorization else []}

	async def inner(scope, receive, send):
		await send({"type": "http.response.start", "status": 200, "headers": []})
		await send({"type": "http.response.body", "body": b"ok"})

	async def send(message):
		sent.append(message)

	asyncio.run(auth.ClientAuthMiddleware(inner)(scope, None, send))
	return sent[0]["status"], scope.get("state", {}).get("principal")


@pytest.fixture(autouse=True)
def _auto_mode(monkeypatch):
	monkeypatch.setattr(settings, "mcp_auth_mode", "")
	monkeypatch.setattr(settings, "mcp_auth_tokens", "")
	monkeypatch.setattr(settings, "mcp_auth_token", "")


def test_open_without_tokens():
	assert settings.auth_mode() == "none"
	assert _verify() == ({"sub": "anonymous", "authenticated": False}, None)
	status, principal = _run("/mcp")
	assert status == 200 and principal["authenticated"] is False


def test_tokens_required(monkeypatch):
	monkeypatch.setattr(settings, "mcp_auth_tokens", "kunde-a-token, kunde-b-token")
	assert settings.auth_mode() == "static"
	for bad in ({}, {"authorization": "Bearer wrong"}, {"authorization": "Basic kunde-a-token"}):
		with pytest.raises(auth.AuthError):
			_verify(**bad)
	# static mode calls Vision 4 NX with the service key (None = service key)
	assert _verify(authorization="Bearer kunde-b-token") == ({"sub": "token-2", "authenticated": True}, None)
	assert _run("/mcp")[0] == 401
	assert _run("/mcp", "Bearer nope")[0] == 401
	status, principal = _run("/mcp", "Bearer kunde-a-token")
	assert status == 200 and principal == {"sub": "token-1", "authenticated": True}
	assert _run("/health")[0] == 200


def test_single_token_form(monkeypatch):
	monkeypatch.setattr(settings, "mcp_auth_token", "legacy")
	assert _verify(authorization="bearer legacy") == ({"sub": "token-1", "authenticated": True}, None)
	with pytest.raises(auth.AuthError):
		_verify(authorization="Bearer other")


def test_explicit_mode_wins(monkeypatch):
	monkeypatch.setattr(settings, "mcp_auth_tokens", "kunde-a-token")
	monkeypatch.setattr(settings, "mcp_auth_mode", "none")
	assert settings.auth_mode() == "none"
	monkeypatch.setattr(settings, "mcp_auth_mode", "Passthrough")
	assert settings.auth_mode() == "passthrough"
