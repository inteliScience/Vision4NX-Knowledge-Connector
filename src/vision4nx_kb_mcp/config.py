import logging

from pydantic_settings import BaseSettings, SettingsConfigDict

log = logging.getLogger(__name__)


class Settings(BaseSettings):
	model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

	# Vision 4 NX instance the tools talk to
	vision4nx_url: str = ""  # base URL — required at startup
	vision4nx_api_key: str = ""  # service access token — required at startup

	# How many candidate chunks the Vision 4 NX side retrieves before reranking.
	# Wider pool = better reranked results; the caller's max_results still bounds
	# what comes back. Only meaningful on instances with hybrid search + a reranker.
	retrieval_candidate_pool: int = 40

	# MCP server bind
	mcp_host: str = "0.0.0.0"
	mcp_port: int = 8600

	# client auth, see auth.py: passthrough (client's own Vision 4 NX key), static, none
	mcp_auth_mode: str = "passthrough"
	mcp_auth_token: str = ""  # the shared token in static mode
	mcp_auth_cache_seconds: int = 300  # how long a checked passthrough key is trusted

	log_level: str = "INFO"

	def validate_at_startup(self) -> None:
		# fail fast on missing required config instead of erroring on first tool call
		self.mcp_auth_mode = self.mcp_auth_mode.strip().lower()
		if self.mcp_auth_mode not in ("passthrough", "static", "none"):
			raise SystemExit("MCP_AUTH_MODE must be passthrough, static or none")
		required = [("VISION4NX_URL", self.vision4nx_url)]
		if self.mcp_auth_mode != "passthrough":
			# passthrough calls Vision 4 NX with each client's own key, no service key needed
			required.append(("VISION4NX_API_KEY", self.vision4nx_api_key))
		if self.mcp_auth_mode == "static":
			required.append(("MCP_AUTH_TOKEN", self.mcp_auth_token))
		missing = [name for name, value in required if not value.strip()]
		if missing:
			raise SystemExit(f"Missing required environment variables: {', '.join(missing)}")
		if self.mcp_auth_mode == "none":
			log.warning("MCP_AUTH_MODE=none: every client gets the service key's access")
		self.vision4nx_url = self.vision4nx_url.rstrip("/")


settings = Settings()
