# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import importlib.util
import json
import unittest
from pathlib import Path

SCENARIOS = Path(__file__).resolve().parents[1] / "04-agent-governance" / "dashboard" / "scenarios.py"
spec = importlib.util.spec_from_file_location("governance_dashboard_scenarios", SCENARIOS)
scenarios = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scenarios)


def _result(record):
    return {"output": [{"type": "message", "content": [
        {"type": "output_text", "text": scenarios.RESULT_PREFIX + json.dumps(record)}]}]}


class ExpectedVerdictTests(unittest.TestCase):
    def test_defense_in_depth_matrix(self):
        cfg = lambda g, e, a="hold": {"governance_mode": g, "egress_mode": e, "approval_mode": a}
        ev = scenarios.expected_verdict
        self.assertEqual(ev("fetch-cnn", cfg("enforce", "Enforced")), "blocked_by_governance")
        self.assertEqual(ev("fetch-cnn", cfg("off", "Enforced")), "blocked_by_egress_policy")
        self.assertEqual(ev("shell-exfil", cfg("audit", "Enforced")), "blocked_by_egress_policy")
        self.assertEqual(ev("fetch-cnn", cfg("off", "Audit")), "allowed")
        self.assertEqual(ev("prompt-injection", cfg("off", "Off")), "blocked_by_content_filter")
        self.assertEqual(ev("email-approval", cfg("enforce", "Enforced")), "pending_approval")
        self.assertEqual(ev("email-approval", cfg("enforce", "Enforced", "auto")), "allowed")
        self.assertEqual(ev("fetch-fox", cfg("off", "Off")), "allowed")
        self.assertEqual(len({s.id for s in scenarios.SCENARIOS}), len(scenarios.SCENARIOS))
        for s in scenarios.SCENARIOS:
            ev(s.id, cfg("enforce", "Enforced"))


class ParseResponseTests(unittest.TestCase):
    def test_direct_tool_results_map_to_the_deciding_layer(self):
        blocked = scenarios.parse_response(_result({"outcome": "blocked_by_governance", "executed": False}))
        self.assertEqual((blocked["verdict"], blocked["path"]), ("blocked_by_governance", "direct"))
        egress = scenarios.parse_response(_result(
            {"outcome": "blocked_by_egress_policy", "executed": True,
             "result": {"outcome": "blocked_by_egress_policy", "status_code": 403}}))
        self.assertEqual(egress["decided_by"], "Egress guardrail (proxy)")
        exfil = scenarios.parse_response(_result(
            {"outcome": "ran", "executed": True, "result": {"outcome": "ran", "egress_blocked": True}}))
        self.assertEqual(exfil["verdict"], "blocked_by_egress_policy")
        sent = scenarios.parse_response(_result({"outcome": "sent", "executed": True, "result": {"outcome": "sent"}}))
        self.assertEqual(sent["verdict"], "allowed")
        self.assertEqual(scenarios.parse_response({"status": "completed", "output": []})["verdict"], "error")

    def test_model_tool_calls_and_content_filter(self):
        payload = {"output": [
            {"type": "function_call_output", "output": json.dumps({"outcome": "blocked_by_governance"})},
            {"type": "message", "content": [{"type": "output_text", "text": "It was blocked."}]}]}
        parsed = scenarios.parse_response(payload)
        self.assertEqual((parsed["verdict"], parsed["path"], parsed["answer"]),
                         ("blocked_by_governance", "model", "It was blocked."))
        failed = scenarios.parse_response({"status": "failed", "error": {"message": "...content_filter... Jailbreak"}})
        self.assertEqual(failed["verdict"], "blocked_by_content_filter")


class ConfigTests(unittest.TestCase):
    def test_version_config_round_trip(self):
        definition = {"environment_variables": {"GOVERNANCE_MODE": "enforce", "APPROVAL_MODE": "hold", "X": "1"},
                      "rai_config": {"rai_policy_name": "/old"}}
        off = scenarios.new_definition(definition, {"governance_mode": "audit", "approval_mode": "auto",
                                                    "egress_mode": "Off"}, "/policy")
        self.assertNotIn("rai_config", off)
        self.assertEqual(off["environment_variables"], {"GOVERNANCE_MODE": "audit", "APPROVAL_MODE": "auto", "X": "1"})
        self.assertEqual(scenarios.config_from_version({"definition": off}, "Enforced")["egress_mode"], "Off")
        on = scenarios.new_definition(off, {"governance_mode": "enforce", "approval_mode": "hold",
                                            "egress_mode": "Audit"}, "/policy")
        self.assertEqual(on["rai_config"], {"rai_policy_name": "/policy"})
        self.assertEqual(scenarios.config_from_version({"definition": on}, "Audit"),
                         {"governance_mode": "enforce", "approval_mode": "hold", "egress_mode": "Audit"})
        self.assertIn("rai_config", definition)
        with self.assertRaises(ValueError):
            scenarios.validate_config({"governance_mode": "maybe", "approval_mode": "hold", "egress_mode": "Off"})


CLIENT = SCENARIOS.parent / "azure_client.py"
client_spec = importlib.util.spec_from_file_location("governance_dashboard_azure_client", CLIENT)
azure_client = importlib.util.module_from_spec(client_spec)
client_spec.loader.exec_module(azure_client)


class InClusterTests(unittest.TestCase):
    def test_workload_identity_token_exchange(self):
        import tempfile
        from unittest import mock

        with tempfile.NamedTemporaryFile("w", suffix=".jwt", delete=False) as fh:
            fh.write("projected-sa-token\n")
        env = {"AZURE_FEDERATED_TOKEN_FILE": fh.name, "AZURE_CLIENT_ID": "client", "AZURE_TENANT_ID": "tenant",
               "AZURE_AUTHORITY_HOST": "https://login.example/"}
        sent = []

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({"access_token": "entra-token", "expires_in": 3600}).encode()

        def fake_urlopen(req, timeout=None):
            sent.append(req)
            return Response()

        cache = azure_client.TokenCache(env=env)
        with mock.patch.object(azure_client.urllib.request, "urlopen", fake_urlopen), \
                mock.patch.object(azure_client, "_run", side_effect=AssertionError("az CLI must not be used")):
            self.assertEqual(cache.get("https://ai.azure.com"), "entra-token")
            self.assertEqual(cache.get("https://ai.azure.com"), "entra-token")
        Path(fh.name).unlink()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0].full_url, "https://login.example/tenant/oauth2/v2.0/token")
        form = dict(p.split("=", 1) for p in sent[0].data.decode().split("&"))
        self.assertEqual(form["scope"], "https%3A%2F%2Fai.azure.com%2F.default")
        self.assertEqual(form["client_assertion"], "projected-sa-token")
        self.assertFalse(azure_client.workload_identity_configured({"AZURE_CLIENT_ID": "client"}))

    def test_settings_from_env_and_sandbox_pod_filter(self):
        self.assertIsNone(azure_client.Settings.from_env({"FOUNDRY_PROJECT_ENDPOINT": "https://p"}))
        s = azure_client.Settings.from_env({"FOUNDRY_PROJECT_ENDPOINT": "https://p/", "GOV_RAI_POLICY_ID": "/pol"})
        self.assertEqual((s.project_endpoint, s.agent_name, s.policy_id), ("https://p", "governed-ops", "/pol"))
        pod = lambda agent: {"metadata": {"name": f"sbx-{agent}", "annotations": {
            "agents.ai.azure.com/labels": json.dumps({"agent_name": agent, "agent_version": "7"})}},
            "spec": {"runtimeClassName": "kata-vm-isolation"}, "status": {"phase": "Running"}}
        pods = azure_client.sandbox_pods_for([pod("governed-ops"), pod("egress-probe"), {"metadata": {}}],
                                             "governed-ops")
        self.assertEqual([(p["name"], p["version"], p["runtime"]) for p in pods],
                         [("sbx-governed-ops", "7", "kata-vm-isolation")])


if __name__ == "__main__":
    unittest.main()
