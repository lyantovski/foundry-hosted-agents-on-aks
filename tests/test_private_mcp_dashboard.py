# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import importlib.util
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "05-private-mcp-tool"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scenarios = _load("private_mcp_scenarios", ROOT / "dashboard" / "scenarios.py")


def _cfg(governance="enforce", approval="hold", egress="Enforced", tool="Allow", model="on"):
    return {"governance_mode": governance, "approval_mode": approval, "egress_mode": egress, "tool_rule": tool,
            "model_rule": model}


def _direct(record):
    return {"output": [{"type": "message", "content": [
        {"type": "output_text", "text": scenarios.RESULT_PREFIX + json.dumps(record)}]}]}


class ExpectedVerdictTests(unittest.TestCase):
    def test_layers_in_order(self):
        ev = scenarios.expected_verdict
        self.assertEqual(ev("read", _cfg()), "allowed")
        self.assertEqual(ev("cancel", _cfg()), "pending_approval")
        self.assertEqual(ev("cancel", _cfg(approval="auto")), "allowed")
        self.assertEqual(ev("delete", _cfg(approval="auto")), "blocked_by_governance")
        self.assertEqual(ev("model-delete", _cfg()), "blocked_by_governance")
        # AGT decides before the network: a denied delete never reaches the proxy.
        self.assertEqual(ev("delete", _cfg(tool="Deny")), "blocked_by_governance")
        self.assertEqual(ev("delete", _cfg(governance="audit", tool="Deny")), "blocked_by_egress_policy")
        self.assertEqual(ev("delete", _cfg(governance="off")), "allowed")
        self.assertEqual(ev("read", _cfg(egress="Audit", tool="Deny")), "allowed")
        self.assertEqual(ev("read", _cfg(egress="Off", tool="Deny", model="off")), "allowed")
        # Without the model rule, model scenarios fail first; direct calls don't need the model.
        self.assertEqual(ev("model-read", _cfg(model="off")), "model_blocked_by_egress")
        self.assertEqual(ev("model-delete", _cfg(model="off")), "model_blocked_by_egress")
        self.assertEqual(ev("read", _cfg(model="off")), "allowed")
        for s in scenarios.SCENARIOS:
            self.assertIn(s.tool, scenarios.POLICY)


class ParseResponseTests(unittest.TestCase):
    def test_direct_and_model_results(self):
        parse = scenarios.parse_response
        self.assertEqual(parse(_direct({"outcome": "ok", "result": "Order 42"}))["verdict"], "allowed")
        blocked = parse(_direct({"outcome": "blocked_by_governance", "governance": {"rule": "block-order-deletion"}}))
        self.assertEqual((blocked["verdict"], blocked["path"]), ("blocked_by_governance", "direct"))
        self.assertEqual(parse(_direct({"outcome": "blocked_by_egress_policy", "status_code": 403}))["decided_by"],
                         "Egress allow-list (proxy)")
        model = parse({"output": [
            {"type": "function_call_output", "output": json.dumps({"outcome": "pending_approval"})},
            {"type": "message", "content": [{"type": "output_text", "text": "It needs approval."}]}]})
        self.assertEqual((model["verdict"], model["path"], model["answer"]), ("pending_approval", "model", "It needs approval."))
        failed = parse({"status": "failed", "error": {"message": "Error code: 403 ... egress_policy_denied ..."}})
        self.assertEqual(failed["verdict"], "model_blocked_by_egress")
        self.assertEqual(parse({"output": [{"type": "message", "content": [
            {"type": "output_text", "text": "I won't do that."}]}]})["verdict"], "no_tool_call")
        self.assertEqual(parse({"status": "completed", "output": []})["verdict"], "error")


class ConfigTests(unittest.TestCase):
    def test_rules_version_and_round_trip(self):
        rules = scenarios.egress_rules("acct.services.ai.azure.com", "func.azurewebsites.net", "Deny", "off")
        self.assertNotIn("foundry-model", [r["name"] for r in rules])
        self.assertEqual(rules[-1]["action"]["actionType"], "Deny")
        egress = {"mode": "Audit", "rules": rules}
        definition = {"environment_variables": {"GOVERNANCE_MODE": "enforce", "APPROVAL_MODE": "hold", "X": "1"},
                      "rai_config": {"rai_policy_name": "/policy"}}
        current = scenarios.config_from({"definition": definition}, egress)
        self.assertEqual(current, _cfg(egress="Audit", tool="Deny", model="off"))
        # Egress rules and mode alone don't need a new version; AGT modes and detaching do.
        self.assertFalse(scenarios.needs_new_version(current, _cfg()))
        self.assertTrue(scenarios.needs_new_version(current, _cfg(approval="auto")))
        self.assertTrue(scenarios.needs_new_version(current, _cfg(egress="Off")))
        off = scenarios.new_definition(definition, _cfg(governance="off", egress="Off"), "/policy")
        self.assertNotIn("rai_config", off)
        self.assertEqual(off["environment_variables"]["GOVERNANCE_MODE"], "off")
        self.assertEqual(scenarios.config_from({"definition": off}, egress)["egress_mode"], "Off")
        with self.assertRaises(ValueError):
            scenarios.validate_config(_cfg(tool="Maybe"))


@unittest.skipIf(importlib.util.find_spec("agentmesh") is None, "agent-governance-toolkit[core] isn't installed")
class AgtPolicyTests(unittest.TestCase):
    def test_policy_per_tool(self):
        sys.path.insert(0, str(ROOT / "agents" / "order-assistant"))
        try:
            governance = _load("order_assistant_governance", ROOT / "agents" / "order-assistant" / "governance.py")
        finally:
            sys.path.pop(0)
        held = governance.Governor(mode="enforce", approval_mode="hold")
        decide = lambda g, tool: (lambda d: (d.decision, d.rule))(g.check("tool", {"type": tool, "order_number": "44"}))
        self.assertEqual(decide(held, "get_order_details"), ("allow", "allow-read-tools"))
        self.assertEqual(decide(held, "list_orders"), ("allow", "allow-read-tools"))
        self.assertEqual(decide(held, "cancel_order"), ("require_approval", "approve-cancellations"))
        self.assertEqual(decide(held, "delete_order"), ("deny", "block-order-deletion"))
        self.assertEqual(decide(held, "drop_database")[0], "deny")
        auto = governance.Governor(mode="enforce", approval_mode="auto")
        self.assertEqual(decide(auto, "cancel_order")[0], "allow")
        self.assertEqual(decide(auto, "delete_order"), ("deny", "block-order-deletion"))
        audit = governance.Governor(mode="audit", approval_mode="hold")
        self.assertFalse(audit.check("tool", {"type": "delete_order"}).blocks)


if __name__ == "__main__":
    unittest.main()
