#!/usr/bin/env python3
"""Smoke test for pricing-index-mcp against the live Data API v1.

Spawns server.py over stdio, runs initialize + tools/list, then calls every
tool once and checks the shape of each response. Requires network access to
the API host. Exit code 0 means every check passed.
"""

from __future__ import annotations

import http.server
import json
import os
import re
import subprocess
import sys
import threading
import unittest
from pathlib import Path

import pricing_index_mcp

SERVER = Path(__file__).with_name("server.py")
EXPECTED_USER_AGENT = (
    f"pricing-index-mcp/{pricing_index_mcp.__version__} "
    "(+https://github.com/gtwangi/pricing-index-mcp)"
)


class Client:
    def __init__(self, env: dict | None = None) -> None:
        child_env = os.environ.copy()
        if env:
            child_env.update(env)
        self.proc = subprocess.Popen(
            [sys.executable, str(SERVER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env=child_env,
        )
        self.next_id = 0

    def call(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        request = {"jsonrpc": "2.0", "id": self.next_id, "method": method}
        if params is not None:
            request["params"] = params
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(request) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError(f"server closed stdout during {method}")
        return json.loads(line)

    def notify(self, method: str) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method}) + "\n")
        self.proc.stdin.flush()

    def tool(self, name: str, arguments: dict) -> dict:
        response = self.call(
            "tools/call", {"name": name, "arguments": arguments}
        )
        result = response.get("result", {})
        if result.get("isError"):
            raise AssertionError(f"{name} returned an error: {result}")
        return result["structuredContent"]

    def tool_error(self, name: str, arguments: dict) -> str:
        """Call a tool expecting an isError result; return its message."""
        response = self.call(
            "tools/call", {"name": name, "arguments": arguments}
        )
        result = response.get("result", {})
        if not result.get("isError"):
            raise AssertionError(f"{name} unexpectedly succeeded: {result}")
        return result["content"][0]["text"]

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        self.proc.wait(timeout=10)


def check(condition: bool, label: str) -> None:
    print(("PASS " if condition else "FAIL ") + label)
    if not condition:
        raise AssertionError(label)


def check_user_agent() -> None:
    """Verify upstream HTTP requests carry the static, version-only User-Agent."""
    captured: list[tuple[str, str | None]] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            captured.append((self.path, self.headers.get("User-Agent")))
            body = json.dumps(
                {
                    "schema_version": "1.2.0",
                    "generated_at": "2026-01-01T00:00:00Z",
                    "last_checked_at": "2026-01-01T00:00:00Z",
                    "site_count": 0,
                    "sites": [],
                    "site_summaries": {},
                    "canonical_index": {},
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        client = Client(
            env={
                "PRICING_INDEX_BASE_URL": f"http://127.0.0.1:{port}",
                "PRICING_INDEX_CACHE_TTL": "0",
            }
        )
        try:
            client.call(
                "initialize",
                {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "smoke-test", "version": "0.1.0"},
                },
            )
            client.notify("notifications/initialized")
            client.tool("list_sites", {})
        finally:
            client.close()
    finally:
        httpd.shutdown()
        httpd.server_close()

    check(len(captured) >= 1, "upstream HTTP request observed for User-Agent check")
    for path, agent in captured:
        check(
            agent == EXPECTED_USER_AGENT,
            f"upstream User-Agent is {EXPECTED_USER_AGENT!r} for {path}",
        )
    pyproject = Path(__file__).with_name("pyproject.toml").read_text(
        encoding="utf-8"
    )
    match = re.search(r'^version = "([^"]+)"', pyproject, re.MULTILINE)
    check(
        match is not None
        and match.group(1) == pricing_index_mcp.__version__,
        "User-Agent version matches the package version in pyproject.toml",
    )


def check_offline_unit_tests() -> None:
    """Run the offline unit tests (test_unit.py) against a local stub server."""
    suite = unittest.defaultTestLoader.loadTestsFromName("test_unit")
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    check(
        result.wasSuccessful() and result.testsRun > 0,
        f"offline unit tests pass ({result.testsRun} tests)",
    )


def main() -> int:
    check_user_agent()
    check_offline_unit_tests()
    client = Client()
    try:
        init = client.call(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "smoke-test", "version": "0.1.0"},
            },
        )
        check(
            init["result"]["serverInfo"]["name"] == "pricing-index-mcp",
            "initialize returns serverInfo",
        )
        client.notify("notifications/initialized")

        tools = client.call("tools/list")["result"]["tools"]
        names = [tool["name"] for tool in tools]
        check(
            names
            == [
                "list_sites",
                "search_items",
                "get_item",
                "get_changes",
                "search_mcp_servers",
            ],
            f"tools/list returns the five tools: {names}",
        )

        sites = client.tool("list_sites", {})
        check(sites["schema_version"] == "1.2.0", "list_sites schema_version 1.2.0")
        check(sites["site_count"] == 8 and len(sites["sites"]) == 8, "list_sites returns 8 sites")
        check(
            all("summary" in site for site in sites["sites"]),
            "list_sites attaches per-site summaries",
        )

        found = client.tool(
            "search_items", {"query": "text-embedding-3-small", "limit": 5}
        )
        check(found["total_matches"] >= 1, "search_items finds text-embedding-3-small")
        canonical_id = found["items"][0]["canonical_id"]
        check(
            canonical_id == "embedding/openai/text-embedding-3-small",
            f"search_items canonical_id is {canonical_id}",
        )

        filtered = client.tool(
            "search_items", {"query": "", "site": "llm", "limit": 3}
        )
        check(
            filtered["returned"] == 3
            and all(
                listing["site"] == "llm"
                for item in filtered["items"]
                for listing in item["listings"]
            ),
            "search_items site filter works",
        )

        item = client.tool("get_item", {"canonical_id": canonical_id})
        check(item["canonical_id"] == canonical_id, "get_item echoes canonical_id")
        check(item["listing_count"] >= 1, "get_item returns listings")
        check(
            all("data" in listing for listing in item["listings"]),
            "get_item listings carry full data rows",
        )

        changes = client.tool("get_changes", {"limit": 5})
        check(changes["returned"] == 5, "get_changes honours limit")
        dates = [change["date"] for change in changes["changes"]]
        check(dates == sorted(dates, reverse=True), "get_changes is newest first")

        servers = client.tool(
            "search_mcp_servers", {"query": "context7", "limit": 5}
        )
        check(servers["total_matches"] >= 1, "search_mcp_servers finds Context7")
        check(
            "verification_evidence" not in servers["servers"][0],
            "search_mcp_servers omits evidence by default",
        )

        by_category = client.tool(
            "search_mcp_servers", {"category": "browser", "limit": 3}
        )
        check(
            all(s["category"] == "browser" for s in by_category["servers"]),
            "search_mcp_servers category filter works",
        )
        # --- protocol version negotiation ---
        bad_proto = client.call(
            "initialize",
            {
                "protocolVersion": "1999-01-01",
                "capabilities": {},
                "clientInfo": {"name": "smoke-test", "version": "0.1.0"},
            },
        )
        check(
            bad_proto["result"]["protocolVersion"] == "2025-06-18",
            "unsupported protocolVersion falls back to 2025-06-18",
        )
        old_proto = client.call(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "smoke-test", "version": "0.1.0"},
            },
        )
        check(
            old_proto["result"]["protocolVersion"] == "2024-11-05",
            "supported protocolVersion is echoed",
        )

        # --- missing item: HTTP 404 or HTML SPA fallback becomes "item not found" ---
        missing = client.tool_error(
            "get_item",
            {"canonical_id": "embedding/openai/no-such-item-xyz"},
        )
        check(
            "item not found" in missing
            and "HTTP 404" not in missing
            and "invalid JSON" not in missing,
            f"missing canonical_id reports item not found: {missing}",
        )

        # --- canonical_id validation ---
        for bad_id in (
            "../openai/text-embedding-3-small",
            "embedding/../../etc/passwd",
            "embedding/openai/..",
            "Embedding/OpenAI/Text-Embedding-3-Small",
            "embedding/openai/text_embedding_3_small",
            "embedding/openai",
            "embedding/openai/extra/segment",
        ):
            message = client.tool_error("get_item", {"canonical_id": bad_id})
            check(
                "invalid canonical_id" in message,
                f"invalid canonical_id rejected: {bad_id}",
            )

        # --- include_evidence strict boolean parsing ---
        evidence_false = client.tool(
            "search_mcp_servers",
            {"query": "context7", "limit": 1, "include_evidence": "false"},
        )
        check(
            "verification_evidence" not in evidence_false["servers"][0],
            'include_evidence="false" omits evidence',
        )
        evidence_true = client.tool(
            "search_mcp_servers",
            {"query": "context7", "limit": 1, "include_evidence": "true"},
        )
        check(
            "verification_evidence" in evidence_true["servers"][0],
            'include_evidence="true" includes evidence',
        )
        bad_bool = client.tool_error(
            "search_mcp_servers",
            {"query": "context7", "limit": 1, "include_evidence": "yes"},
        )
        check(
            "boolean" in bad_bool,
            f"include_evidence invalid value rejected: {bad_bool}",
        )
    finally:
        client.close()
    print("All smoke checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
