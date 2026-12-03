# vision4nx-kb-mcp

MCP server (streamable HTTP) that exposes the **Vision 4 NX knowledge base** to any MCP client (Claude Code, Claude Desktop, and other MCP-capable clients).

It is a thin wrapper over the Vision 4 NX REST API — embedding, hybrid search and reranking all happen **server-side**, so this server needs no vector-DB access and no embedding model.

## Tools

| Tool | What it does | Vision 4 NX endpoint |
|---|---|---|
| `list_knowledge_bases()` | List accessible KBs (id, name, description) | `GET /api/v1/knowledge/` (paginated) |
| `query_knowledge_base(query, knowledge_base_ids, max_results=8)` | RAG hybrid search; returns reranked chunks with source file info | `POST /api/v1/retrieval/query/collection` |
| `list_knowledge_base_files(knowledge_base_id)` | Files inside one KB | `GET /api/v1/knowledge/{id}` |
| `read_file_content(file_id, max_chars=50000)` | Full extracted text of a file | `GET /api/v1/files/{id}/data/content` |

## Setup

### 0. Prerequisites

Either of:

- **Docker** — Docker Desktop (macOS/Windows) or Docker Engine (Linux) with
  Compose v2. Check with `docker compose version`; if only `docker-compose`
  (with a hyphen) works, the install is too old — upgrade, or substitute
  `docker-compose` in the commands below.
- **Python 3.11+** if you'd rather run it without Docker.

### 1. Get the code

```bash
git clone https://github.com/inteliScience/Vision4NX-Knowledge-Connector.git
cd Vision4NX-Knowledge-Connector
```

Every command in this README is run from that directory — it's the one holding
`docker-compose.yaml`.

### 2. Get your access credentials

The `VISION4NX_URL` and `VISION4NX_API_KEY` for the Vision 4 NX instance are
issued on request. Contact the Inteliscience team at **info@inteliscience.net**
to obtain them.

By default (`MCP_AUTH_MODE=passthrough`) the server does not use the service key
for tool calls: every client sends its own Vision 4 NX API key as a bearer token
and sees what that key may read (see [Authentication](#authentication)). The key
issued to you works for that too. For a purely local setup where clients send no
key, set `MCP_AUTH_MODE=none` in `.env`; then all clients share the service key.

If tools return **403** or **404** errors, the access token may be missing
permissions for a knowledge base — contact Inteliscience to have it adjusted.

### 3. Configure

```bash
cp .env.example .env   # set VISION4NX_URL and VISION4NX_API_KEY (from Inteliscience)
```

`VISION4NX_URL` is always required, `VISION4NX_API_KEY` for the modes `static`
and `none`. The server refuses to start without them, and Compose won't even
build if `.env` is missing entirely.

**Upgrading an existing setup:** a `.env` without `MCP_AUTH_MODE` now means
`passthrough`, so clients without a bearer key get 401. Add the header to your
clients, or set `MCP_AUTH_MODE=none` to keep the old open behaviour.

### 4. Run

**Docker (recommended)** — from the repo root:
```bash
docker compose up -d --build
docker compose logs -f    # first run: confirm it actually came up
```

**Plain Python (>=3.11):**
```bash
python3.12 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/vision4nx-kb-mcp
# or: .venv/bin/uvicorn vision4nx_kb_mcp.server:app --host 0.0.0.0 --port 8600
```

Health check: `curl http://localhost:8600/health`
MCP endpoint: `http://localhost:8600/mcp`

### Troubleshooting

`docker compose up -d` reports success even when the container crashes a second
later, so check the logs before anything else:

```bash
docker compose ps        # STATUS "Restarting" = it's crash-looping
docker compose logs -f
```

| Symptom | Cause |
|---|---|
| `env file .../.env not found` | Step 3 was skipped — `cp .env.example .env` |
| Container restarts forever, log says `Missing required environment variables: ...` | `VISION4NX_URL` / `VISION4NX_API_KEY` are empty in `.env`. `restart: unless-stopped` retries the crash, so `up -d` looks like it worked |
| `docker: 'compose' is not a docker command` | Compose v1 — use `docker-compose up -d --build` or upgrade Docker |
| Connection refused on `localhost:8600` | Server isn't up; see the two rows above |
| Tools return 403 / 404 | Token lacks permissions for that KB — contact Inteliscience |

After editing `.env`, restart to pick it up: `docker compose up -d`
(`--build` is only needed when the code changes).

## Connecting clients

This server speaks **streamable HTTP** at `http://localhost:8600/mcp`. Clients
that support HTTP/remote MCP connect to that URL directly; stdio-only clients
need the `mcp-remote` bridge (shown below).

**Hosted:** Inteliscience runs this server next to Vision 4 NX at
`https://vision4nx.inteliscience.net/kb/mcp`. Use that URL instead of
`http://localhost:8600/mcp` in the examples below, and send your Vision 4 NX
API key as a bearer token.

### Authentication

By default (`MCP_AUTH_MODE=passthrough`) every request needs
`Authorization: Bearer <key>`, where `<key>` is your own Vision 4 NX API key
(Vision 4 NX → Settings → Account → API Keys; the admin has to allow API keys
for your user). The server checks the key against Vision 4 NX and runs each
tool call with it, so you only see the knowledge bases your Vision 4 NX
account may read, and a revoked key stops working within
`MCP_AUTH_CACHE_SECONDS`. `/health` is open. If the Vision 4 NX admin restricts
the endpoints API keys may call, allow `/api/v1/auths/`, `/api/v1/knowledge`,
`/api/v1/retrieval/query/collection` and `/api/v1/files`.

Other modes: `static` (one shared `MCP_AUTH_TOKEN` for all clients, tool calls
use `VISION4NX_API_KEY`) and `none` (no check, tool calls use
`VISION4NX_API_KEY`; only for a server that nobody else can reach).

**Claude Code:**
```bash
claude mcp add --transport http vision4nx-kb http://localhost:8600/mcp \
  --header "Authorization: Bearer sk-..."
```

**Claude Desktop:** two ways, depending on your version.

- *Custom connector:* only with `MCP_AUTH_MODE=none`, because Claude's custom
  connectors sign in with OAuth and cannot send a fixed bearer key. Use the
  config file below for a server that checks keys.
- *Config file (works everywhere, needs Node.js):* the desktop config only
  launches stdio commands, so bridge the HTTP endpoint with `mcp-remote`. Edit
  `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS) or
  `%APPDATA%\Claude\claude_desktop_config.json` (Windows):
  ```json
  {
    "mcpServers": {
      "vision4nx-kb": {
        "command": "npx",
        "args": ["-y", "mcp-remote", "http://localhost:8600/mcp",
                 "--header", "Authorization:Bearer sk-..."]
      }
    }
  }
  ```
  Then fully quit and reopen Claude Desktop (Cmd+Q / quit from the tray — closing
  the window is not enough).

**Vision 4 NX itself** (use the KB tools from chats): Admin Settings → External Tools → add a tool server of type **MCP** with URL `http://localhost:8600/mcp` (from inside the compose stack: `http://kb-mcp:8600/mcp`) and auth **Session**, so each chat searches with the signed-in user's own rights.

**Any other MCP client:** point it at `http://localhost:8600/mcp` with transport
**Streamable HTTP**. If the client only supports stdio, wrap it the same way
Claude Desktop's config file does:
`npx -y mcp-remote http://localhost:8600/mcp`.

**MCP Inspector** (debugging):
```bash
npx @modelcontextprotocol/inspector
# transport: "Streamable HTTP", URL: http://localhost:8600/mcp
```

## Deploying next to the Vision 4 NX stack

The production setup lives in the `visionChatbot` repo: `docker-compose.prod.yaml`
builds this repo as service `kb-mcp` (no published port, `VISION4NX_URL=http://vision4nx:8080`,
`MCP_AUTH_MODE=passthrough`), and nginx serves it at `/kb/` on the Vision 4 NX
domain. Passthrough needs no service key on the server.

For a local stack instead: uncomment the `networks` block in `docker-compose.yaml`,
verify the network name (`docker network ls`), and point `VISION4NX_URL` at the
app container (`http://vision4nx:8080`).

## Environment variables

| Var | Default | Purpose |
|---|---|---|
| `VISION4NX_URL` | — (required) | Base URL of the Vision 4 NX instance (issued by Inteliscience) |
| `VISION4NX_API_KEY` | — (required unless passthrough) | Service access token for modes `static` and `none` (issued by Inteliscience — info@inteliscience.net) |
| `RETRIEVAL_CANDIDATE_POOL` | `40` | Chunks retrieved per collection before reranking. Sent as the API's `k`; `max_results` is sent as `k_reranker` and bounds what comes back. Only bites on instances with hybrid search + a reranker configured |
| `MCP_HOST` / `MCP_PORT` | `0.0.0.0` / `8600` | Server bind |
| `MCP_AUTH_MODE` | `passthrough` | Client auth: `passthrough` (client's own Vision 4 NX key), `static` (shared `MCP_AUTH_TOKEN`), `none` |
| `MCP_AUTH_TOKEN` | empty | The shared bearer token in `static` mode |
| `MCP_AUTH_CACHE_SECONDS` | `300` | How long a checked passthrough key is trusted before it is checked again |
| `LOG_LEVEL` | `INFO` | Logging level |

## Tests

Opt-in e2e test against a running server:
```bash
pip install -e '.[dev]'
MCP_SERVER_URL=http://localhost:8600/mcp pytest tests/test_e2e.py
```

## Compatibility

Built against the Vision 4 NX backend, which paginates `GET /api/v1/knowledge/` and pins `mcp==1.26.0`. The paginated-list handling falls back to an unpaginated response shape automatically.
