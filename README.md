# pricing-index-mcp — RateCanon

**RateCanon — the canonical rate index for AI agents.**

A standalone, read-only [MCP](https://modelcontextprotocol.io) server for the
RateCanon AI & Dev Pricing Index unified Data API v1 (`schema_version: 1.2.0`).
It lets an agent query the eight RateCanon index sites — DevPrice, GPUPrice,
MCPTool, RAGPrice, LLMPrice, SearchAPI, Embedding and ImageGen — through five
tools, without fetching whole `data.json` files.

Python 3.10+ standard library only: no dependencies to install. Transport is MCP over
stdio (newline-delimited JSON-RPC 2.0). All timestamps are UTC.

## Glama listing

[![gtwangi/pricing-index-mcp MCP server](https://glama.ai/mcp/servers/gtwangi/pricing-index-mcp/badges/score.svg)](https://glama.ai/mcp/servers/gtwangi/pricing-index-mcp)

Browse the server's tools and quality score on Glama, or test it online with the [Glama MCP Inspector](https://glama.ai/mcp/inspector).

## Upstream API

Served identically on every RateCanon index host; the hub is the default base URL.

| Endpoint | Contents |
| --- | --- |
| `GET /api/v1/all.json` | Site metadata and endpoints, `site_summaries`, `canonical_stats`, and `canonical_index`: every canonical_id mapped to its site listings (name, provider, status, price fields when present, `source_url`). |
| `GET /api/v1/changes.json` | Every site's `change_history` merged oldest-first: `date`, `type` (verification / correction / update / schema), `site`, `summary`, plus counts by type and site. |
| `GET /api/v1/mcp/servers.json` | The MCPTool server directory: install command, transport, auth, package/version, repo health, 7-stage verification status, and filter `facets`. |
| `GET /api/v1/items/{canonical_id}.json` | One item by `canonical_id` (`<namespace>/<vendor>/<item-slug>`), with every site listing and its full `data` row. |

Responses are passed through with unknown fields intact, so new fields added
under schema 1.2.0 reach the agent without a server update. The only field
dropped by default is the large `verification_evidence` blob in MCP server
search results (opt back in with `include_evidence: true`).

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `list_sites` | — | The index sites with metadata, endpoints, `last_checked_at`, per-site summaries and `canonical_stats`. |
| `search_items` | `query`, `site`, `namespace`, `status`, `limit` (default 20, max 100) | Matching canonical_ids and their site listings from `canonical_index`. Keyword match is case-insensitive, all tokens must match. |
| `get_item` | `canonical_id` (required) | The full item document: namespace, vendor, sites, listings with complete `data` rows. |
| `get_changes` | `limit` (default 10), `site`, `type` | Recent change-feed entries, newest first, with counts by type and site. |
| `search_mcp_servers` | `query`, `category`, `auth`, `transport`, `verification_stage`, `include_evidence`, `limit` (default 20) | Matching MCP servers with install command, transport, auth, version and verification status, plus directory facets. |

Site keys: `dev`, `gpu`, `mcp`, `rag`, `llm`, `searchapi`, `embedding`,
`imagegen`. MCP categories: `search`, `browser`, `dev`, `work`, `cloud`,
`ai`, `data`, `saas`.

## Quick Start

### Run with uvx (no clone, no install)

```sh
uvx --from git+https://github.com/gtwangi/pricing-index-mcp.git pricing-index-mcp
```

### Install with pip

```sh
pip install git+https://github.com/gtwangi/pricing-index-mcp.git
pricing-index-mcp
```

### Run from a checkout

The legacy script entry point still works from a git clone:

```sh
git clone https://github.com/gtwangi/pricing-index-mcp.git
cd pricing-index-mcp
python3 server.py
```

The server reads JSON-RPC requests on stdin and writes responses on stdout.

### Smoke test

`test_smoke.py` runs the offline unit tests (`test_unit.py`, a local stub
server) first, then checks the server against the live API:

```sh
python3 test_smoke.py
```

Run the offline unit tests alone with `python3 test_unit.py`.

## Client configuration

### Claude Desktop

Add this to `claude_desktop_config.json` (macOS:
`~/Library/Application Support/Claude/claude_desktop_config.json`, Windows:
`%APPDATA%\Claude\claude_desktop_config.json`), then restart Claude Desktop:

```json
{
  "mcpServers": {
    "pricing-index": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/gtwangi/pricing-index-mcp.git",
        "pricing-index-mcp"
      ],
      "env": {
        "PRICING_INDEX_BASE_URL": "https://dev-pricing-index.pages.dev",
        "PRICING_INDEX_CACHE_TTL": "300",
        "PRICING_INDEX_TIMEOUT": "20"
      }
    }
  }
}
```

### Cursor

Add the same `mcpServers` block to `~/.cursor/mcp.json` (global) or
`.cursor/mcp.json` (project):

```json
{
  "mcpServers": {
    "pricing-index": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/gtwangi/pricing-index-mcp.git",
        "pricing-index-mcp"
      ]
    }
  }
}
```

### From a local checkout

```json
{
  "mcpServers": {
    "pricing-index": {
      "command": "python3",
      "args": ["/absolute/path/to/pricing-index-mcp/server.py"],
      "env": {
        "PRICING_INDEX_BASE_URL": "https://dev-pricing-index.pages.dev",
        "PRICING_INDEX_CACHE_TTL": "300",
        "PRICING_INDEX_TIMEOUT": "20"
      }
    }
  }
}
```

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `PRICING_INDEX_BASE_URL` | `https://dev-pricing-index.pages.dev` | Any index host works; the API is identical on every index host. |
| `PRICING_INDEX_CACHE_TTL` | `300` | In-memory cache lifetime per endpoint, in seconds. |
| `PRICING_INDEX_TIMEOUT` | `20` | HTTP timeout per request, in seconds. |

## Design notes

- Read-only: the server issues GET requests only and never writes upstream.
- `search_items` runs over the `canonical_index` in `all.json`, so one cached
  fetch answers every search; `get_item` fetches the single-item document for
  full data rows.
- HTTP uses `urllib` with an explicit timeout; upstream failures are returned
  as MCP tool errors (`isError: true`) with the failing URL and status. Every
  upstream request sends the static header
  `User-Agent: pricing-index-mcp/<version> (+https://github.com/gtwangi/pricing-index-mcp)`,
  where `<version>` is the package version. It carries no user identifier,
  no telemetry payload and no opt-in tracking.
- The index hosts answer unknown paths with HTTP 404, or with HTTP 200 and
  an HTML SPA fallback instead of a JSON body. The server treats both as a
  missing document (non-JSON Content-Type or an HTML body) and reports
  `item not found: <canonical_id>` from `get_item`, rather than an invalid-JSON
  or bare HTTP status error.
- `canonical_id` is validated against
  `^[a-z0-9-]+/[a-z0-9-]+/[a-z0-9.-]+$` before any request, which also
  blocks path traversal. `include_evidence` accepts only a boolean or the
  strings `"true"`/`"false"`.
- Protocol negotiation: if the client requests a protocol version the
  server does not support, the server answers with its default supported
  version (`2025-06-18`) instead of echoing the client's value.
- Tool results include both a text block (pretty-printed JSON) and
  `structuredContent` with the same payload.
- Data license: CC BY 4.0, per the upstream documents. Cite `source_url` and
  `last_checked_at` when quoting prices.
- Brand: part of **RateCanon** — the canonical rate index for AI agents
  (https://dev-pricing-index.pages.dev/).
