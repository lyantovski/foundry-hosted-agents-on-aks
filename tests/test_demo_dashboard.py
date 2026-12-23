# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import importlib.util
import json
import sys
import unittest
from pathlib import Path

DASHBOARD = Path(__file__).resolve().parents[1] / "02-travel-multi-agent" / "dashboard" / "parsing.py"
spec = importlib.util.spec_from_file_location("demo_dashboard_parsing", DASHBOARD)
parsing = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = parsing
spec.loader.exec_module(parsing)

PROJECT = "https://acct.services.ai.azure.com/api/projects/proj"
SUBSCRIPTION = "a303e0dc-f916-4c4a-8af1-e40f6163e1bb"


def _agent(name, tags, env=None):
    return {
        "name": name,
        "state": "enabled",
        "versions": {"latest": {
            "version": "3",
            "status": "active",
            "description": "desc",
            "metadata": {"tags": json.dumps(tags)},
            "definition": {
                "kind": "hosted",
                "cpu": "0.5",
                "memory": "1Gi",
                "environment_variables": env or {},
                "protocol_versions": [{"protocol": "responses", "version": "2.0.0"}],
                "container_configuration": {"image": "acr.io/img:1"},
            },
            "instance_identity": {"principal_id": "pid"},
        }},
    }


class DashboardParsingTests(unittest.TestCase):
    def test_portal_links_use_foundry_subscription_encoding(self):
        url = parsing.playground_url(SUBSCRIPTION, "rg", "acct", "proj", "travel-concierge", "2")
        self.assertEqual(
            url,
            "https://ai.azure.com/nextgen/r/owPg3PkWTEqK8eQPYWPhuw,rg,,acct,proj/build/agents/travel-concierge/build?version=2",
        )
        self.assertIsNone(parsing.project_portal_url("", "rg", "acct", "proj"))

    def test_summarize_agent_classifies_demo_roles_and_sessions(self):
        sessions = [
            {"agent_session_id": "old", "status": "idle", "last_accessed_at": 1, "version_indicator": {"agent_version": "2"}},
            {"agent_session_id": "new", "status": "active", "last_accessed_at": 9, "version_indicator": {"agent_version": "3"}},
        ]
        summary = parsing.summarize_agent(
            _agent("travel-concierge", ["Travel Concierge Demo", "Orchestrator"], {"DEMO_AGENT_ROLE": "concierge"}),
            sessions, project_endpoint=PROJECT,
        )
        self.assertTrue(summary["is_demo"])
        self.assertEqual(summary["role"], "orchestrator")
        self.assertEqual(summary["demo_role"], "concierge")
        self.assertEqual(summary["sessions"]["by_status"], {"idle": 1, "active": 1})
        self.assertEqual([s["id"] for s in summary["sessions"]["recent"]], ["new", "old"])
        self.assertEqual(
            summary["endpoint"],
            f"{PROJECT}/agents/travel-concierge/endpoint/protocols/openai/responses?api-version=v1",
        )

        other = parsing.summarize_agent(_agent("basic", ["BYO AKS"]), None, project_endpoint=PROJECT)
        self.assertFalse(other["is_demo"])
        self.assertEqual(other["role"], "agent")

    def test_pod_agent_info_reads_foundry_sandbox_annotation(self):
        labels = {"agent_name": "travel-city-guide", "agent_version": "1", "session_id": "s1"}
        info = parsing.pod_agent_info({"agents.ai.azure.com/labels": json.dumps(labels)})
        self.assertEqual(info, {"agent_name": "travel-city-guide", "agent_version": "1", "session_id": "s1"})
        self.assertIsNone(parsing.pod_agent_info({"agents.ai.azure.com/labels": "not json"}))
        self.assertIsNone(parsing.pod_agent_info(None))

    def test_summarize_response_extracts_text_tools_session_and_latency(self):
        payload = {
            "id": "resp1",
            "status": "completed",
            "output": [
                {"type": "function_call", "name": "ask_city_guide", "arguments": "{}"},
                {"type": "message", "content": [{"type": "output_text", "text": "Hello"}]},
            ],
            "agent_reference": {"name": "travel-concierge", "version": "2"},
        }
        headers = {"X-Agent-Session-Id": "sess", "x-ms-debug-latency-session-start-type": "cold"}
        result = parsing.summarize_response(payload, headers)
        self.assertEqual(result["text"], "Hello")
        self.assertEqual(result["tool_calls"], [{"name": "ask_city_guide", "arguments": "{}"}])
        self.assertEqual(result["session_id"], "sess")
        self.assertEqual(result["latency"], {"session-start-type": "cold"})
        self.assertEqual(result["agent_version"], "2")


if __name__ == "__main__":
    unittest.main()
