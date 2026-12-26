#!/usr/bin/env python3
"""pricing-index-mcp: a read-only MCP server for the AI & Dev Pricing Index API.

Standard library only. Speaks MCP over stdio (newline-delimited JSON-RPC 2.0)
and reads the unified Data API v1 (schema_version 1.2.0) served by every
index host:

    GET /api/v1/all.json                     site metadata + canonical index
    GET /api/v1/changes.json                 merged change feed
    GET /api/v1/mcp/servers.json             MCP server directory
    GET /api/v1/items/{canonical_id}.json    one item, all site listings

Unknown fields in API responses are passed through unchanged. All timestamps
are UTC. Configuration via environment variables:

    PRICING_INDEX_BASE_URL   default https://dev-pricing-index.pages.dev
    PRICING_INDEX_CACHE_TTL  cache lifetime in seconds (default 300)
    PRICING_INDEX_TIMEOUT    HTTP timeout in seconds (default 20)
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from . import __version__

BASE_URL = os.environ.get(
    "PRICING_INDEX_BASE_URL", "https://dev-pricing-index.pages.dev"
).rstrip("/")
CACHE_TTL = float(os.environ.get("PRICING_INDEX_CACHE_TTL", "300"))
TIMEOUT = float(os.environ.get("PRICING_INDEX_TIMEOUT", "20"))
USER_AGENT = (
    f"pricing-index-mcp/{__version__} "
    "(+https://github.com/gtwangi/pricing-index-mcp)"
)
SERVER_INFO = {"name": "pricing-index-mcp", "version": __version__}
DEFAULT_PROTOCOL = "2025-06-18"
SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
CANONICAL_ID_RE = re.compile(r"^[a-z0-9-]+/[a-z0-9-]+/[a-z0-9.-]+$")

_cache: dict[str, tuple[float, object]] = {}


class ApiError(Exception):
    """Raised when the upstream API cannot be read."""


class ApiNotFoundError(ApiError):
    """Raised when the upstream host reports that a document does not exist.

    The index hosts answer unknown paths either with HTTP 404 or with HTTP
    200 and an HTML SPA page instead of a JSON body; both mean the requested
    document does not exist. Callers translate this into a domain-level
    message (for example "item not found"); other endpoints surface it
    as a missing-document error, never as an item error.
    """


def fetch_json(path: str) -> object:
    """GET a JSON document from the API, with a small TTL cache."""
    now = time.monotonic()
    hit = _cache.get(path)
    if hit is not None and now - hit[0] < CACHE_TTL:
        return hit[1]
    url = BASE_URL + path
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            content_type = response.headers.get_content_type()
            payload = response.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise ApiNotFoundError(
                f"GET {url} failed with HTTP 404; the requested document "
                "does not exist"
            ) from exc
        raise ApiError(f"GET {url} failed with HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ApiError(f"GET {url} failed: {exc}") from exc
    body = payload.decode("utf-8", errors="replace")
    looks_like_html = body.lstrip().startswith("<")
    if content_type != "application/json" and looks_like_html:
        raise ApiNotFoundError(
            f"GET {url} returned an HTML page (Content-Type: "
            f"{content_type}) instead of JSON; the requested document "
            "does not exist"
        )
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        if looks_like_html:
            raise ApiNotFoundError(
                f"GET {url} returned an HTML page instead of JSON; "
                "the requested document does not exist"
            ) from exc
        raise ApiError(f"GET {url} returned invalid JSON: {exc}") from exc
    _cache[path] = (now, data)
    return data


def clamp_limit(value: object, default: int, maximum: int = 100) -> int:
    try:
        limit = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(1, min(limit, maximum))


def parse_bool(value: object, default: bool = False) -> bool:
    """Parse a boolean argument strictly.

    Accepts real booleans and the strings "true"/"false" (any case).
    Anything else raises ApiError, so a string like "false" can never
    be silently treated as truthy.
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
    raise ApiError(f"expected a boolean or \"true\"/\"false\", got {value!r}")


def text_matches(query: str, *fields: object) -> bool:
    """Case-insensitive substring match across the given fields."""
    needle = query.strip().lower()
    if not needle:
        return True
    haystack = " ".join(str(f) for f in fields if f is not None).lower()
    return all(token in haystack for token in needle.split())


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

def tool_list_sites(_args: dict) -> dict:
    data = fetch_json("/api/v1/all.json")
    summaries = data.get("site_summaries", {})
    sites = []
    for site in data.get("sites", []):
        entry = dict(site)
        summary = summaries.get(site.get("key"))
        if summary is not None:
            entry["summary"] = summary
        sites.append(entry)
    return {
        "schema_version": data.get("schema_version"),
        "generated_at": data.get("generated_at"),
        "last_checked_at": data.get("last_checked_at"),
        "site_count": data.get("site_count", len(sites)),
        "canonical_stats": data.get("canonical_stats"),
        "sites": sites,
    }


def tool_search_items(args: dict) -> dict:
    query = str(args.get("query", ""))
    site_filter = str(args.get("site", "")).strip().lower()
    namespace_filter = str(args.get("namespace", "")).strip().lower()
    status_filter = str(args.get("status", "")).strip().lower()
    limit = clamp_limit(args.get("limit"), default=20)
    data = fetch_json("/api/v1/all.json")
    index = data.get("canonical_index", {})
    results = []
    for canonical_id, listings in index.items():
        namespace = canonical_id.split("/", 1)[0]
        if namespace_filter and namespace.lower() != namespace_filter:
            continue
        matched = []
        for listing in listings:
            if site_filter and str(listing.get("site", "")).lower() != site_filter:
                continue
            if status_filter and str(listing.get("status", "")).lower() != status_filter:
                continue
            if text_matches(
                query,
                canonical_id,
                listing.get("name"),
                listing.get("provider"),
                listing.get("collection"),
                listing.get("id"),
            ):
                matched.append(listing)
        if matched:
            results.append(
                {"canonical_id": canonical_id, "listings": matched}
            )
    total = len(results)
    return {
        "schema_version": data.get("schema_version"),
        "last_checked_at": data.get("last_checked_at"),
        "query": query,
        "site": site_filter or None,
        "namespace": namespace_filter or None,
        "total_matches": total,
        "returned": min(total, limit),
        "items": results[:limit],
    }


def tool_get_item(args: dict) -> dict:
    canonical_id = str(args.get("canonical_id", "")).strip().strip("/")
    # Strict segment validation also blocks path traversal ("..", extra
    # slashes, backslashes, percent-escapes) before any request is made.
    if not CANONICAL_ID_RE.match(canonical_id) or ".." in canonical_id:
        raise ApiError(
            "invalid canonical_id: must match "
            "<namespace>/<vendor>/<item-slug> using lowercase letters, "
            "digits, hyphens and dots, for example "
            "embedding/openai/text-embedding-3-small"
        )
    path = "/api/v1/items/" + urllib.parse.quote(canonical_id, safe="/") + ".json"
    try:
        # Pass the upstream document through unchanged, unknown fields included.
        return fetch_json(path)  # type: ignore[return-value]
    except ApiNotFoundError as exc:
        raise ApiError(f"item not found: {canonical_id}") from exc


def tool_get_changes(args: dict) -> dict:
    limit = clamp_limit(args.get("limit"), default=10)
    site_filter = str(args.get("site", "")).strip().lower()
    type_filter = str(args.get("type", "")).strip().lower()
    data = fetch_json("/api/v1/changes.json")
    changes = data.get("changes", [])
    # The feed is oldest first; recent changes are at the end.
    filtered = [
        change
        for change in changes
        if (not site_filter or str(change.get("site", "")).lower() == site_filter)
        and (not type_filter or str(change.get("type", "")).lower() == type_filter)
    ]
    recent = list(reversed(filtered))[:limit]
    return {
        "schema_version": data.get("schema_version"),
        "generated_at": data.get("generated_at"),
        "last_checked_at": data.get("last_checked_at"),
        "change_count": data.get("change_count"),
        "counts_by_type": data.get("counts_by_type"),
        "counts_by_site": data.get("counts_by_site"),
        "total_matches": len(filtered),
        "returned": len(recent),
        "changes": recent,
    }


def tool_search_mcp_servers(args: dict) -> dict:
    query = str(args.get("query", ""))
    category = str(args.get("category", "")).strip().lower()
    auth = str(args.get("auth", "")).strip().lower()
    transport = str(args.get("transport", "")).strip().lower()
    stage = str(args.get("verification_stage", "")).strip().lower()
    include_evidence = parse_bool(args.get("include_evidence"), default=False)
    limit = clamp_limit(args.get("limit"), default=20)
    data = fetch_json("/api/v1/mcp/servers.json")
    results = []
    for server in data.get("servers", []):
        if category and str(server.get("category", "")).lower() != category:
            continue
        if auth and str(server.get("auth", "")).lower() != auth:
            continue
        if transport and transport not in [
            str(t).lower() for t in server.get("transport", [])
        ]:
            continue
        if stage and str(server.get("verification_stage", "")).lower() != stage:
            continue
        if not text_matches(
            query,
            server.get("search_text"),
            server.get("name"),
            server.get("vendor"),
            server.get("canonical_id"),
            server.get("summary"),
        ):
            continue
        entry = dict(server)
        if not include_evidence:
            # Evidence blobs are large; omit unless explicitly requested.
            entry.pop("verification_evidence", None)
        results.append(entry)
    total = len(results)
    return {
        "schema_version": data.get("schema_version"),
        "last_checked_at": data.get("last_checked_at"),
        "server_count": data.get("server_count"),
        "facets": data.get("facets"),
        "total_matches": total,
        "returned": min(total, limit),
        "servers": results[:limit],
    }


TOOLS = [
    {
        "name": "list_sites",
        "description": (
            "List the AI & Dev Pricing Index sites with metadata, "
            "endpoints, last_checked_at (UTC) and per-site summaries."
        ),
        "inputSchema": {"type": "object", "properties": {}},
        "handler": tool_list_sites,
    },
    {
        "name": "search_items",
        "description": (
            "Search the cross-site canonical_id index by keyword, with "
            "optional site, namespace and status filters. Returns matching "
            "canonical_ids and their site listings (name, provider, status, "
            "price fields when present, source_url)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Keyword(s) matched against canonical_id, name, provider, collection and id."},
                "site": {"type": "string", "description": "Site key filter: dev, gpu, mcp, rag, llm, searchapi, embedding or imagegen."},
                "namespace": {"type": "string", "description": "canonical_id namespace filter, e.g. llm, embedding, gpu, mcp."},
                "status": {"type": "string", "description": "Listing status filter, e.g. active, deprecated, legacy, archived."},
                "limit": {"type": "integer", "description": "Maximum items to return (default 20, max 100)."},
            },
        },
        "handler": tool_search_items,
    },
    {
        "name": "get_item",
        "description": (
            "Fetch one item by canonical_id (<namespace>/<vendor>/<item-slug>) "
            "with every site listing and its full data row, passed through "
            "unchanged from /api/v1/items/{canonical_id}.json."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "canonical_id": {"type": "string", "description": "For example embedding/openai/text-embedding-3-small."},
            },
            "required": ["canonical_id"],
        },
        "handler": tool_get_item,
    },
    {
        "name": "get_changes",
        "description": (
            "Recent entries from the merged change feed (newest first), with "
            "optional site and type filters. Types: verification, "
            "correction, update, schema."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "Maximum changes to return (default 10, max 100)."},
                "site": {"type": "string", "description": "Site key filter."},
                "type": {"type": "string", "description": "Change type filter."},
            },
        },
        "handler": tool_get_changes,
    },
    {
        "name": "search_mcp_servers",
        "description": (
            "Search the MCPTool Index directory by keyword, "
            "with optional category, auth, transport and verification_stage "
            "filters. Returns install command, transport, auth, version, "
            "repo health and verification status per server."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Keyword(s) matched against search_text, name, vendor, canonical_id and summary."},
                "category": {"type": "string", "description": "Category filter: search, browser, dev, work, cloud, ai, data or saas."},
                "auth": {"type": "string", "description": "Auth filter: none, api_key, oauth or local."},
                "transport": {"type": "string", "description": "Transport filter: stdio, streamable-http or sse."},
                "verification_stage": {"type": "string", "description": "Furthest verification stage, e.g. install_verified, tools_list_verified, tool_call_verified."},
                "include_evidence": {"type": "boolean", "description": "Include the large verification_evidence object (default false)."},
                "limit": {"type": "integer", "description": "Maximum servers to return (default 20, max 100)."},
            },
        },
        "handler": tool_search_mcp_servers,
    },
]

HANDLERS = {tool["name"]: tool["handler"] for tool in TOOLS}


# ---------------------------------------------------------------------------
# MCP over stdio (newline-delimited JSON-RPC 2.0)
# ---------------------------------------------------------------------------

def send(message: dict) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def reply(request_id: object, result: object) -> None:
    send({"jsonrpc": "2.0", "id": request_id, "result": result})


def reply_error(request_id: object, code: int, message: str) -> None:
    send(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": code, "message": message},
        }
    )


def handle(request: dict) -> None:
    method = request.get("method", "")
    request_id = request.get("id")
    params = request.get("params") or {}

    if method == "initialize":
        reply(
            request_id,
            {
                "protocolVersion": (
                    params.get("protocolVersion")
                    if params.get("protocolVersion") in SUPPORTED_PROTOCOLS
                    else DEFAULT_PROTOCOL
                ),
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        )
    elif method.startswith("notifications/"):
        return  # Notifications need no response.
    elif method == "ping":
        reply(request_id, {})
    elif method == "tools/list":
        reply(
            request_id,
            {
                "tools": [
                    {key: tool[key] for key in ("name", "description", "inputSchema")}
                    for tool in TOOLS
                ]
            },
        )
    elif method == "tools/call":
        name = params.get("name", "")
        handler = HANDLERS.get(name)
        if handler is None:
            reply_error(request_id, -32602, f"Unknown tool: {name}")
            return
        try:
            result = handler(params.get("arguments") or {})
        except ApiError as exc:
            reply(
                request_id,
                {
                    "content": [{"type": "text", "text": str(exc)}],
                    "isError": True,
                },
            )
            return
        reply(
            request_id,
            {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(result, ensure_ascii=False, indent=2),
                    }
                ],
                "structuredContent": result,
                "isError": False,
            },
        )
    elif request_id is not None:
        reply_error(request_id, -32601, f"Method not found: {method}")


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError:
            continue
        try:
            handle(request)
        except Exception as exc:  # Keep the server alive on handler bugs.
            if request.get("id") is not None:
                reply_error(request["id"], -32603, f"Internal error: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
