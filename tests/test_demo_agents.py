# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

AGENT_DIR = Path(__file__).resolve().parents[1] / "02-travel-multi-agent" / "agents" / "travel-concierge"


class _Response:
    def __init__(self, status_code, payload=None, headers=None, text=""):
        self.status_code = status_code
        self._payload = payload or {}
        self.headers = headers or {}
        self.text = text

    def json(self):
        return self._payload


def _load(name):
    httpx = types.ModuleType("httpx")
    httpx.AsyncClient = object
    httpx.Response = _Response
    httpx.HTTPError = Exception
    httpx.Timeout = lambda *a, **k: None
    agent_framework = types.ModuleType("agent_framework")
    agent_framework.tool = lambda **kwargs: (lambda fn: fn)
    pydantic = types.ModuleType("pydantic")
    pydantic.Field = lambda **kwargs: None
    spec = importlib.util.spec_from_file_location(name, AGENT_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"httpx": httpx, "agent_framework": agent_framework, "pydantic": pydantic}):
        spec.loader.exec_module(module)
    return module


specialists = _load("specialists")
roles = _load("roles")


class SpecialistClientTests(unittest.TestCase):
    def _client(self, responses, retry_delays=()):
        credential = types.SimpleNamespace(get_token=AsyncMock(return_value=types.SimpleNamespace(token="t")))
        http = types.SimpleNamespace(post=AsyncMock(side_effect=responses))
        return specialists.SpecialistClient("https://acct/api/projects/p/", credential, http, retry_delays), http

    def test_retries_throttled_calls_but_not_a_full_sandbox_pool(self):
        client, http = self._client(
            [_Response(429, text="rate limit"), _Response(200, {"output_text": "ok"}),
             _Response(429), _Response(429), _Response(429, text="aks_quota_exceeded")],
            retry_delays=(0,),
        )
        self.assertEqual(asyncio.run(client.ask("travel-city-guide", "Q?")), "ok")
        self.assertIn("unavailable (HTTP 429)", asyncio.run(client.ask("travel-city-guide", "Q?")))
        self.assertIn("unavailable (HTTP 429)", asyncio.run(client.ask("travel-budget-advisor", "Q?")))
        self.assertEqual(http.post.await_count, 5)

    def test_retries_failed_runs_in_the_same_session(self):
        failed = {"status": "failed", "error": {"message": "missing call ID"}, "agent_session_id": "s1"}
        client, http = self._client(
            [_Response(200, failed), _Response(200, {"status": "completed", "output_text": "ok"}),
             _Response(200, failed), _Response(200, failed)],
            retry_delays=(0,),
        )
        self.assertEqual(asyncio.run(client.ask("travel-budget-advisor", "Q?")), "ok")
        self.assertEqual(http.post.await_args_list[1].kwargs["json"], {"input": "Q?", "agent_session_id": "s1"})
        self.assertEqual(
            asyncio.run(client.ask("travel-budget-advisor", "Q?")),
            "[The travel-budget-advisor agent failed: missing call ID]",
        )
        self.assertEqual(http.post.await_count, 4)

    def test_reuses_specialist_session_for_follow_up_calls(self):
        message = {"type": "message", "content": [{"type": "output_text", "text": "Try Carmel Market."}]}
        client, http = self._client([
            _Response(200, {"output": [message], "agent_session_id": "s1"}),
            _Response(200, {"output": [message], "agent_session_id": "s1"}),
        ])
        self.assertEqual(asyncio.run(client.ask("travel-city-guide", "Food?")), "Try Carmel Market.")
        asyncio.run(client.ask("travel-city-guide", "More?"))

        first, second = http.post.await_args_list
        self.assertEqual(
            first.args[0],
            "https://acct/api/projects/p/agents/travel-city-guide/endpoint/protocols/openai/responses?api-version=v1",
        )
        self.assertEqual(first.kwargs["json"], {"input": "Food?"})
        self.assertEqual(second.kwargs["json"], {"input": "More?", "agent_session_id": "s1"})
        self.assertEqual(first.kwargs["headers"], {"Authorization": "Bearer t"})

    def test_forwards_the_platform_call_id_to_specialists(self):
        context = types.SimpleNamespace(platform_headers=lambda: {"x-agent-foundry-call-id": "call-1"})
        core = types.ModuleType("azure.ai.agentserver.core")
        core.get_request_context = lambda: context
        client, http = self._client([_Response(200, {"output_text": "ok"})])
        with patch.dict(sys.modules, {"azure.ai.agentserver.core": core}):
            asyncio.run(client.ask("travel-city-guide", "Q?"))
        self.assertEqual(
            http.post.await_args.kwargs["headers"],
            {"Authorization": "Bearer t", "x-agent-foundry-call-id": "call-1"},
        )

    def test_retries_without_expired_session_and_reports_failures(self):
        client, http = self._client([
            _Response(404, text="gone"),
            _Response(200, {"output_text": "fresh", "agent_session_id": "s2"}),
            _Response(500, text="boom"),
        ])
        client._sessions["travel-budget-advisor"] = "expired"
        self.assertEqual(asyncio.run(client.ask("travel-budget-advisor", "Cost?")), "fresh")
        self.assertEqual(http.post.await_args_list[1].kwargs["json"], {"input": "Cost?"})
        self.assertEqual(client._sessions["travel-budget-advisor"], "s2")

        client._sessions.clear()
        self.assertIn("unavailable (HTTP 500)", asyncio.run(client.ask("travel-budget-advisor", "Cost?")))


class RoleTests(unittest.TestCase):
    def test_only_concierge_is_orchestrator_and_unknown_roles_fail(self):
        self.assertTrue(roles.get_role(" Concierge ").orchestrator)
        self.assertFalse(roles.get_role("city-guide").orchestrator)
        with self.assertRaisesRegex(RuntimeError, "Unknown DEMO_AGENT_ROLE"):
            roles.get_role("pilot")


if __name__ == "__main__":
    unittest.main()
