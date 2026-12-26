#!/usr/bin/env python3
"""Offline unit tests for pricing-index-mcp (no live network).

Starts a local stub HTTP server that mimics the index host's responses and
checks how the server maps them: HTTP 404 and the legacy HTTP 200 HTML SPA
fallback on an item path both become "item not found: <canonical_id>", while
other failures and other endpoints keep their own errors.
"""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pricing_index_mcp import server  # noqa: E402

SERVER = ROOT / "server.py"
MISSING_ID = "embedding/openai/no-such-item-xyz"
MISSING_PATH = "/api/v1/items/embedding/openai/no-such-item-xyz.json"
HTML_NOT_FOUND = (
    b"<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
    b"<title>Not found</title></head><body><h1>Not found</h1></body></html>"
)


class StubHandler(http.server.BaseHTTPRequestHandler):
    routes: dict[str, tuple[int, str, bytes]] = {}

    def do_GET(self) -> None:  # noqa: N802
        status, content_type, body = self.routes.get(
            self.path, (500, "text/plain; charset=utf-8", b"unexpected path")
        )
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass


class StubServerTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), StubHandler)
        cls.port = cls.httpd.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self) -> None:
        StubHandler.routes = {}
        server._cache.clear()
        self._old_base_url = server.BASE_URL
        server.BASE_URL = self.base_url

    def tearDown(self) -> None:
        server.BASE_URL = self._old_base_url
        server._cache.clear()

    def assert_item_not_found(self, canonical_id: str, message: str) -> None:
        self.assertEqual(message, f"item not found: {canonical_id}")
        self.assertNotIn("HTTP 404", message)
        self.assertNotIn("invalid JSON", message)


class ItemNotFoundMappingTests(StubServerTestCase):
    def test_http_404_html_body_reports_item_not_found(self) -> None:
        StubHandler.routes[MISSING_PATH] = (
            404,
            "text/html; charset=utf-8",
            HTML_NOT_FOUND,
        )
        with self.assertRaises(server.ApiError) as ctx:
            server.tool_get_item({"canonical_id": MISSING_ID})
        self.assert_item_not_found(MISSING_ID, str(ctx.exception))

    def test_http_404_json_body_reports_item_not_found(self) -> None:
        StubHandler.routes[MISSING_PATH] = (
            404,
            "application/json",
            b'{"error": "not found"}',
        )
        with self.assertRaises(server.ApiError) as ctx:
            server.tool_get_item({"canonical_id": MISSING_ID})
        self.assert_item_not_found(MISSING_ID, str(ctx.exception))

    def test_http_200_html_spa_fallback_still_reports_item_not_found(self) -> None:
        StubHandler.routes[MISSING_PATH] = (
            200,
            "text/html; charset=utf-8",
            HTML_NOT_FOUND,
        )
        with self.assertRaises(server.ApiError) as ctx:
            server.tool_get_item({"canonical_id": MISSING_ID})
        self.assert_item_not_found(MISSING_ID, str(ctx.exception))

    def test_http_500_keeps_status_error_and_is_not_item_not_found(self) -> None:
        StubHandler.routes[MISSING_PATH] = (500, "text/plain", b"boom")
        with self.assertRaises(server.ApiError) as ctx:
            server.tool_get_item({"canonical_id": MISSING_ID})
        self.assertNotIsInstance(ctx.exception, server.ApiNotFoundError)
        self.assertIn("HTTP 500", str(ctx.exception))
        self.assertNotIn("item not found", str(ctx.exception))

    def test_http_404_on_other_endpoint_is_missing_document_not_item(self) -> None:
        StubHandler.routes["/api/v1/changes.json"] = (
            404,
            "text/html; charset=utf-8",
            HTML_NOT_FOUND,
        )
        with self.assertRaises(server.ApiNotFoundError) as ctx:
            server.tool_get_changes({})
        message = str(ctx.exception)
        self.assertIn("HTTP 404", message)
        self.assertIn("does not exist", message)
        self.assertNotIn("item not found", message)

    def test_valid_item_json_passes_through_unchanged(self) -> None:
        document = {
            "schema_version": "1.2.0",
            "canonical_id": MISSING_ID.replace("no-such-item-xyz", "real-item"),
            "listing_count": 1,
            "listings": [{"site": "embedding", "data": {"future_field": True}}],
            "unknown_top_level": {"kept": 1},
        }
        path = "/api/v1/items/" + document["canonical_id"] + ".json"
        StubHandler.routes[path] = (
            200,
            "application/json",
            json.dumps(document).encode("utf-8"),
        )
        result = server.tool_get_item({"canonical_id": document["canonical_id"]})
        self.assertEqual(result, document)


class StdioServerTests(StubServerTestCase):
    def test_404_over_stdio_mcp_returns_item_not_found_tool_error(self) -> None:
        StubHandler.routes[MISSING_PATH] = (
            404,
            "text/html; charset=utf-8",
            HTML_NOT_FOUND,
        )
        env = os.environ.copy()
        env.update(
            {
                "PRICING_INDEX_BASE_URL": self.base_url,
                "PRICING_INDEX_CACHE_TTL": "0",
            }
        )
        proc = subprocess.Popen(
            [sys.executable, str(SERVER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env=env,
        )
        try:
            assert proc.stdin is not None and proc.stdout is not None
            requests = [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "unit-test", "version": "0.1.0"},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "get_item",
                        "arguments": {"canonical_id": MISSING_ID},
                    },
                },
            ]
            for request in requests:
                proc.stdin.write(json.dumps(request) + "\n")
            proc.stdin.close()
            lines = proc.stdout.read().splitlines()
        finally:
            if proc.stdout:
                proc.stdout.close()
            proc.wait(timeout=10)
        self.assertEqual(len(lines), 2)
        response = json.loads(lines[1])
        result = response["result"]
        self.assertTrue(result["isError"])
        self.assert_item_not_found(MISSING_ID, result["content"][0]["text"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
