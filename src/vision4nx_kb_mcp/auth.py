"""Client-facing authentication for the MCP server.

Three modes (MCP_AUTH_MODE; empty = static when tokens are configured, else none):

- ``passthrough``: the client sends its own Vision 4 NX API key
  (``Authorization: Bearer sk-...``) or a session token. The key is checked
  against the instance (GET /api/v1/auths/) and then used for every upstream
  call of that request, so each client only sees the knowledge bases its
  Vision 4 NX user may read, and revoking the key in Vision 4 NX locks it out.
  No service key is needed. This is also what Open WebUI sends for an MCP
  connection with "Session" auth.
- ``static``: fixed bearer tokens, MCP_AUTH_TOKENS (comma-separated, one per
  customer, as the Vision4NX Platform licence carries them in kbConnector.token)
  plus the older single MCP_AUTH_TOKEN; compared in constant time, the principal
  carries the token's index, never the token. Upstream calls use the service
  key VISION4NX_API_KEY, so every customer sees what that key may read.
- ``none``: no client check, upstream calls use the service key. The server
  logs a warning; only for a server nobody else can reach.

/health stays open in every mode.
"""

import hmac
import json
import logging
import time
from contextvars import ContextVar
from typing import Any

import httpx
from starlette.datastructures import Headers

from .config import settings

log = logging.getLogger(__name__)

# the upstream token for the request being served; None = the service key
upstream_token: ContextVar[str | None] = ContextVar("upstream_token", default=None)

_OPEN_PATHS = {"/health"}

# token -> (expires_at, principal): one key check per client and TTL, not per MCP message
_cache: dict[str, tuple[float, dict[str, Any]]] = {}
# token -> (expires_at, error) for rejected keys
_refused: dict[str, tuple[float, "AuthError"]] = {}
_CACHE_MAX = 1000
_REFUSED_SECONDS = 30.0

_client: httpx.AsyncClient | None = None


class AuthError(Exception):
	def __init__(self, message: str, status: int = 401) -> None:
		super().__init__(message)
		self.status = status


def _bearer(headers: Headers) -> str:
	scheme, _, token = (headers.get("authorization") or "").partition(" ")
	if scheme.lower() != "bearer" or not token.strip():
		raise AuthError(
			"Missing bearer token. Send 'Authorization: Bearer <key>' with your Vision 4 NX "
			"API key (Settings > Account > API Keys), or request one from Inteliscience "
			"(info@inteliscience.net)."
		)
	return token.strip()


def _remember(cache: dict, token: str, until: float, value: Any) -> None:
	if len(cache) >= _CACHE_MAX:
		cache.clear()
	cache[token] = (until, value)


def _check_client() -> httpx.AsyncClient:
	global _client
	if _client is None:
		_client = httpx.AsyncClient(base_url=settings.vision4nx_url, timeout=15.0)
	return _client


async def _check_upstream(token: str) -> dict[str, Any]:
	now = time.monotonic()
	hit = _cache.get(token)
	if hit and hit[0] > now:
		return hit[1]
	refused = _refused.get(token)
	if refused and refused[0] > now:
		# a rejected key is answered from here for a while, so retrying it does not hit the instance
		raise AuthError(str(refused[1]), refused[1].status)
	try:
		response = await _check_client().get("/api/v1/auths/", headers={"Authorization": f"Bearer {token}"})
	except httpx.HTTPError as e:
		raise AuthError(f"Cannot reach Vision 4 NX to check the key: {e}", status=503) from e
	if response.status_code in (401, 403):
		error = AuthError(
			"Key rejected by Vision 4 NX. Check the key and that API keys are enabled for the "
			"account; a revoked key has to be replaced."
			if response.status_code == 401
			else "Vision 4 NX refused this key for /api/v1/auths/. If API key endpoint restrictions "
			"are on, the admin has to allow /api/v1/auths/, /api/v1/knowledge, "
			"/api/v1/retrieval/query/collection and /api/v1/files.",
			status=401 if response.status_code == 401 else 403,
		)
		_remember(_refused, token, now + _REFUSED_SECONDS, error)
		raise error
	if response.is_error:
		raise AuthError(f"Vision 4 NX answered {response.status_code} while checking the key.", status=502)
	try:
		user = response.json()
	except ValueError:
		user = None
	if not isinstance(user, dict):
		raise AuthError(
			f"{settings.vision4nx_url} did not answer like a Vision 4 NX instance while checking the key; "
			"check VISION4NX_URL.",
			status=502,
		)
	principal = {"sub": user.get("id"), "email": user.get("email"), "authenticated": True}
	_remember(_cache, token, now + settings.mcp_auth_cache_seconds, principal)
	return principal


async def verify_request(headers: Headers) -> tuple[dict[str, Any], str | None]:
	"""The request's principal and its upstream token (None = use the service key)."""
	mode = settings.auth_mode()
	if mode == "none":
		return {"sub": "anonymous", "authenticated": False}, None
	token = _bearer(headers)
	if mode == "static":
		# compare against every token, so the time does not tell which one matched
		matched = 0
		for index, expected in enumerate(settings.static_tokens(), start=1):
			if hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8")):
				matched = matched or index
		if not matched:
			raise AuthError("Invalid bearer token.")
		return {"sub": f"token-{matched}", "authenticated": True}, None
	return await _check_upstream(token), token


class ClientAuthMiddleware:
	"""Pure-ASGI middleware: checks the client, then serves the request with its upstream token."""

	def __init__(self, app: Any) -> None:
		self.app = app

	async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
		if scope["type"] != "http" or scope.get("path") in _OPEN_PATHS:
			await self.app(scope, receive, send)
			return
		try:
			principal, token = await verify_request(Headers(scope=scope))
		except AuthError as e:
			log.info("auth rejected %s %s: %s", scope.get("method"), scope.get("path"), e)
			await _reject(send, e)
			return
		scope.setdefault("state", {})["principal"] = principal
		reset = upstream_token.set(token)
		try:
			await self.app(scope, receive, send)
		finally:
			upstream_token.reset(reset)


async def _reject(send: Any, error: AuthError) -> None:
	body = json.dumps(
		{"jsonrpc": "2.0", "id": None, "error": {"code": -32001, "message": str(error)}}
	).encode()
	headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
	if error.status == 401:
		headers.append((b"www-authenticate", b'Bearer realm="vision4nx-kb"'))
	await send({"type": "http.response.start", "status": error.status, "headers": headers})
	await send({"type": "http.response.body", "body": body})


def log_auth_mode() -> None:
	mode = settings.auth_mode()
	if mode == "static":
		log.info("client auth: static, %d bearer token(s) configured", len(settings.static_tokens()))
	elif mode == "passthrough":
		log.info("client auth: passthrough, clients send their own Vision 4 NX key")
	else:
		log.warning("client auth: none; the server accepts every client with the service key's access")
