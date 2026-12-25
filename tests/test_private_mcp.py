# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import asyncio
import importlib.util
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "05-private-mcp-tool"
AGENT_DIR = ROOT / "agents" / "order-assistant"
SERVER = ROOT / "tools" / "private-mcp" / "mcp_server.py"

try:
    import httpx
except ImportError:  # pragma: no cover - httpx is a test dependency of the other suites too
    httpx = None


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipIf(httpx is None, "httpx is not installed")
class ClassificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mcp = _load("private_mcp_client", AGENT_DIR / "private_mcp.py")

    def test_http_403_is_attributed_to_the_right_layer(self):
        self.assertEqual(self.mcp.classify_http(403, '{"error":{"code":"egress_policy_denied"}}'),
                         "blocked_by_egress_policy")
        self.assertEqual(self.mcp.classify_http(403, "<h1>Ip Forbidden</h1>"), "forbidden")
        self.assertEqual(self.mcp.classify_http(500, ""), "error")

    def test_exception_groups_are_unwrapped(self):
        request = httpx.Request("POST", "https://func-mcp-x.azurewebsites.net/mcp")
        status_error = httpx.HTTPStatusError("403", request=request, response=httpx.Response(403, request=request))
        group = ExceptionGroup("task group", [ExceptionGroup("inner", [status_error])])
        self.assertEqual(self.mcp.classify_exception(group)[::2], ("http", 403))
        connect = ExceptionGroup("task group", [httpx.ConnectError("Name or service not known", request=request)])
        self.assertEqual(self.mcp.classify_exception(connect)[0], "unreachable")

    def test_parse_direct_tool_requests(self):
        tools = ("get_order_details", "list_orders")
        self.assertIsNone(self.mcp.parse_tool_request("What about order 42?", tools))
        self.assertEqual(self.mcp.parse_tool_request('/tool get_order_details {"order_number": "42"}', tools),
                         ("get_order_details", {"order_number": "42"}))
        self.assertEqual(self.mcp.parse_tool_request("/tool list_orders", tools), ("list_orders", {}))
        for bad in ("/tool delete_order {}", "/tool list_orders [1]", "/tool list_orders {oops"):
            with self.assertRaises(ValueError):
                self.mcp.parse_tool_request(bad, tools)

    def test_missing_server_url_is_an_error_outcome(self):
        record = asyncio.run(self.mcp.call_tool("list_orders", {}, url=""))
        self.assertEqual(record["outcome"], "error")
        json.loads(self.mcp.summarize(record))


@unittest.skipIf(importlib.util.find_spec("mcp") is None or importlib.util.find_spec("uvicorn") is None,
                 "the MCP server SDK (mcp 2.x) and uvicorn aren't installed")
class ServerTests(unittest.TestCase):
    def test_order_details(self):
        try:
            server = _load("private_mcp_server", SERVER)
        except ImportError as exc:  # mcp 1.x has no mcp.server.mcpserver
            self.skipTest(f"MCP server SDK 2.x not available: {exc}")
        self.assertIn("PELICAN-4410", server.order_details("42"))
        self.assertIn("PELICAN-4410", server.order_details(" #42 "))
        self.assertEqual(server.order_details("99"), "Order 99 does not exist.")
        self.assertIn("cancelled", server.cancel("43", "customer request"))
        self.assertIn("cancelled (customer request)", server.order_details("43"))
        self.assertEqual(server.cancel("43"), "Order 43 is already cancelled.")
        self.assertIn("permanently deleted", server.delete("44"))
        self.assertEqual(server.order_details("44"), "Order 44 does not exist.")
        self.assertNotIn("44", server.list_orders())
        server.RESET_SECONDS = -1  # changes expire: the demo data comes back
        self.assertIn("OSPREY-9031", server.order_details("44"))


if __name__ == "__main__":
    sys.exit(unittest.main())
