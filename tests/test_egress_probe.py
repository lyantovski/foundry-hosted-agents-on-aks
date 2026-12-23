# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import asyncio
import importlib.util
import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

PROBE = Path(__file__).resolve().parents[1] / "03-egress-guardrail" / "agents" / "egress-probe" / "probe.py"


class _HTTPError(Exception):
    pass


class _Response:
    def __init__(self, status_code, text="", headers=None):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}


def _load():
    httpx = types.ModuleType("httpx")
    httpx.AsyncClient = object
    httpx.HTTPError = _HTTPError
    httpx.Timeout = lambda *a, **k: None
    agent_framework = types.ModuleType("agent_framework")
    agent_framework.tool = lambda **kwargs: (lambda fn: fn)
    pydantic = types.ModuleType("pydantic")
    pydantic.Field = lambda **kwargs: None
    spec = importlib.util.spec_from_file_location("egress_probe", PROBE)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"httpx": httpx, "agent_framework": agent_framework, "pydantic": pydantic}):
        spec.loader.exec_module(module)
    return module


probe = _load()


def _probe(response=None, error=None, url="https://www.cnn.com"):
    client = types.SimpleNamespace(get=AsyncMock(return_value=response, side_effect=error))
    return asyncio.run(probe.probe_url(url, client)), client


class EgressProbeTests(unittest.TestCase):
    def test_proxy_denial_is_reported_as_blocked_and_carries_trace_context(self):
        body = ('{"title":"BYO AKS Egress Proxy policy denied the request","status":403,'
                '"code":"egress_policy_denied","source":"BYO AKS Egress Proxy"}')
        propagate = types.ModuleType("opentelemetry.propagate")
        propagate.inject = lambda carrier: carrier.update(traceparent="00-abc-def-01")
        with patch.dict(sys.modules, {"opentelemetry": types.ModuleType("opentelemetry"),
                                      "opentelemetry.propagate": propagate}):
            result, client = _probe(_Response(403, body))
        self.assertEqual(result["outcome"], "blocked_by_egress_policy")
        self.assertEqual(result["status_code"], 403)
        self.assertEqual(result["body_snippet"], body)
        client.get.assert_awaited_once_with("https://www.cnn.com", headers={"traceparent": "00-abc-def-01"})

    def test_site_responses_and_connection_failures(self):
        redirect, _ = _probe(_Response(301, headers={"location": "https://www.fox.com/", "set-cookie": "x"}), url="fox.com")
        self.assertEqual(
            (redirect["url"], redirect["host"], redirect["outcome"], redirect["headers"]),
            ("https://fox.com", "fox.com", "reachable", {"location": "https://www.fox.com/"}),
        )
        self.assertNotIn("body_snippet", redirect)
        self.assertEqual(_probe(_Response(403, "Access denied for bots"))[0]["outcome"], "forbidden")

        failed, _ = _probe(error=_HTTPError("TLS handshake failed"))
        self.assertEqual((failed["outcome"], failed["status_code"]), ("error", None))
        self.assertEqual(failed["error"], "_HTTPError: TLS handshake failed")

    def test_rejects_non_http_urls_without_a_request(self):
        result, client = _probe(url="ftp://cnn.com/file")
        self.assertEqual(result["outcome"], "error")
        client.get.assert_not_awaited()

    def test_test_urls_come_from_the_environment_with_a_default(self):
        with patch.dict(os.environ, {"EGRESS_TEST_URLS": " https://a.com ,, https://b.com "}):
            self.assertEqual(probe.configured_test_urls(), ["https://a.com", "https://b.com"])
        with patch.dict(os.environ, {"EGRESS_TEST_URLS": ""}):
            self.assertEqual(probe.configured_test_urls(), list(probe.DEFAULT_TEST_URLS))


if __name__ == "__main__":
    unittest.main()
