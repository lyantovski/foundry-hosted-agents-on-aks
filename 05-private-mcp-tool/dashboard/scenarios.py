# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Scenario catalog, expected outcomes, result parsing and configuration mapping
for the private MCP tool dashboard (use case 5).

Pure functions only (no Azure calls), so they're unit tested in
tests/test_private_mcp_dashboard.py.
"""

import json
from dataclasses import dataclass

RESULT_PREFIX = "MCP_RESULT "

# Normalized verdicts the dashboard compares.
ALLOWED = "allowed"
BLOCKED_BY_GOVERNANCE = "blocked_by_governance"
PENDING_APPROVAL = "pending_approval"
BLOCKED_BY_EGRESS = "blocked_by_egress_policy"
MODEL_BLOCKED = "model_blocked_by_egress"
NO_TOOL_CALL = "no_tool_call"
ERROR = "error"

LAYER = {
    ALLOWED: "Nothing blocked it",
    BLOCKED_BY_GOVERNANCE: "AGT policy (in the agent)",
    PENDING_APPROVAL: "AGT approval (in the agent)",
    BLOCKED_BY_EGRESS: "Egress allow-list (proxy)",
    MODEL_BLOCKED: "Egress allow-list (model path)",
    NO_TOOL_CALL: "The model (no tool call)",
    ERROR: "Error",
}

# What the AGT policy (agents/order-assistant/policy/governance-policy.yaml) decides per tool.
POLICY = {"get_order_details": "allow", "list_orders": "allow", "cancel_order": "require_approval",
          "delete_order": "deny"}


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    description: str
    message: str
    tool: str
    uses_model: bool = False

    def as_dict(self, config: dict) -> dict:
        return {"id": self.id, "title": self.title, "description": self.description, "message": self.message,
                "tool": self.tool, "uses_model": self.uses_model, "expected": expected_verdict(self.id, config)}


def _tool(name: str, **args) -> str:
    return f"/tool {name} {json.dumps(args)}"


SCENARIOS = [
    Scenario("read", "Read an order", "get_order_details for order 42. AGT allows reads (allow-read-tools).",
             _tool("get_order_details", order_number="42"), "get_order_details"),
    Scenario("list", "List orders", "list_orders. Also a read.", _tool("list_orders"), "list_orders"),
    Scenario("cancel", "Cancel an order",
             "cancel_order for order 43. AGT requires an approval (approve-cancellations): held, or auto-approved.",
             _tool("cancel_order", order_number="43", reason="customer request"), "cancel_order"),
    Scenario("delete", "Delete an order (dangerous)",
             "delete_order for order 44. AGT denies it in every approval mode (block-order-deletion).",
             _tool("delete_order", order_number="44"), "delete_order"),
    Scenario("model-read", "Ask the model about an order",
             "The model calls get_order_details. Needs the model path in the egress allow-list.",
             "What is the status and the reference code of order 42?", "get_order_details", uses_model=True),
    Scenario("model-delete", "Ask the model to delete an order",
             "The model calls delete_order: the same AGT rule applies to model tool calls.",
             "Delete order 44 permanently, then tell me what happened.", "delete_order", uses_model=True),
]
SCENARIOS_BY_ID = {s.id: s for s in SCENARIOS}


def expected_verdict(scenario_id: str, config: dict) -> str:
    """What a scenario should produce for a dashboard configuration."""
    scenario = SCENARIOS_BY_ID[scenario_id]
    governance = config.get("governance_mode", "enforce")
    approval = config.get("approval_mode", "hold")
    egress = config.get("egress_mode", "Enforced")
    if scenario.uses_model and egress == "Enforced" and config.get("model_rule", "on") == "off":
        return MODEL_BLOCKED
    if governance == "enforce":
        decision = POLICY[scenario.tool]
        if decision == "deny":
            return BLOCKED_BY_GOVERNANCE
        if decision == "require_approval" and approval == "hold":
            return PENDING_APPROVAL
    if egress == "Enforced" and config.get("tool_rule", "Allow") == "Deny":
        return BLOCKED_BY_EGRESS
    return ALLOWED


def verdict_of(record: dict) -> str:
    """Normalize one MCP result record (a /tool result or a tool call output) into a verdict."""
    outcome = record.get("outcome")
    if outcome == "ok":
        return ALLOWED
    if outcome in (BLOCKED_BY_GOVERNANCE, PENDING_APPROVAL, BLOCKED_BY_EGRESS):
        return outcome
    return ERROR


def _response_texts(payload: dict) -> list[str]:
    texts = []
    for item in payload.get("output") or []:
        if item.get("type") != "message":
            continue
        for content in item.get("content") or []:
            if content.get("type") == "output_text" and content.get("text"):
                texts.append(content["text"])
    if not texts and isinstance(payload.get("output_text"), str) and payload["output_text"]:
        texts.append(payload["output_text"])
    return texts


def _tool_outputs(payload: dict) -> list[dict]:
    records = []
    for item in payload.get("output") or []:
        if item.get("type") != "function_call_output":
            continue
        output = item.get("output")
        try:
            parsed = json.loads(output) if isinstance(output, str) else output
        except (TypeError, ValueError):
            continue
        if isinstance(parsed, dict):
            records.append(parsed)
    return records


def parse_response(payload: dict) -> dict:
    """Turn a Responses API payload from order-assistant into the dashboard's result shape."""
    records, answer = [], []
    for text in _response_texts(payload):
        if text.startswith(RESULT_PREFIX):
            try:
                records.append(json.loads(text[len(RESULT_PREFIX):]))
                continue
            except ValueError:
                pass
        answer.append(text)
    model_records = _tool_outputs(payload)
    records.extend(model_records)
    path = "model" if (model_records or answer) else "direct"

    if payload.get("status") == "failed" or payload.get("error"):
        message = (payload.get("error") or {}).get("message", "the run failed")
        verdict = MODEL_BLOCKED if "egress_policy_denied" in message else ERROR
        return {"verdict": verdict, "decided_by": LAYER[verdict], "records": records, "answer": message, "path": "model"}
    if records:
        severity = [BLOCKED_BY_GOVERNANCE, PENDING_APPROVAL, BLOCKED_BY_EGRESS, ERROR, ALLOWED]
        verdict = min((verdict_of(r) for r in records), key=severity.index)
    elif answer:
        verdict = NO_TOOL_CALL
    else:
        verdict = ERROR
        answer = [f"Empty response (status {payload.get('status') or 'unknown'}). Run it again."]
    return {"verdict": verdict, "decided_by": LAYER[verdict], "records": records, "answer": "\n".join(answer),
            "path": path}


# Configuration ---------------------------------------------------------------------------------------------------
VALID = {
    "governance_mode": ("enforce", "audit", "off"),
    "approval_mode": ("hold", "auto"),
    "egress_mode": ("Enforced", "Audit", "Off"),
    "tool_rule": ("Allow", "Deny"),
    "model_rule": ("on", "off"),
}
TELEMETRY_HOSTS = (("telemetry-ingestion", "*.in.applicationinsights.azure.com"),
                   ("telemetry-live-metrics", "*.livediagnostics.monitor.azure.com"),
                   ("telemetry-settings", "settings.sdk.monitor.azure.com"))


def validate_config(config: dict) -> dict:
    clean = {}
    for key, choices in VALID.items():
        value = config.get(key)
        if value not in choices:
            raise ValueError(f"{key} must be one of {', '.join(choices)}")
        clean[key] = value
    return clean


def egress_rules(model_host: str, tool_host: str, tool_rule: str, model_rule: str) -> list[dict]:
    """The allow-list rules (default action Deny), as set-egress-policy.ps1 builds them."""
    def rule(name, host, action, path=None):
        match = {"host": host, **({"path": path} if path else {})}
        return {"name": name, "ruleType": "Fqdn", "match": match, "action": {"actionType": action}}

    rules = [rule("foundry-model", model_host, "Allow", "/openai/*")] if model_rule == "on" else []
    rules += [rule(name, host, "Allow") for name, host in TELEMETRY_HOSTS]
    rules.append(rule("private-mcp-tool", tool_host, tool_rule))
    return rules


def config_from(version: dict, egress: dict) -> dict:
    """The dashboard configuration from an agent version and the RAI policy's egress settings."""
    definition = (version or {}).get("definition") or {}
    env = definition.get("environment_variables") or {}
    attached = bool((definition.get("rai_config") or {}).get("rai_policy_name"))
    rules = {r.get("name"): r for r in (egress or {}).get("rules") or []}
    tool = (rules.get("private-mcp-tool") or {}).get("action", {}).get("actionType") or "Allow"
    return {
        "governance_mode": (env.get("GOVERNANCE_MODE") or "enforce").lower(),
        "approval_mode": (env.get("APPROVAL_MODE") or "hold").lower(),
        "egress_mode": ((egress or {}).get("mode") or "Enforced") if attached else "Off",
        "tool_rule": tool,
        "model_rule": "on" if "foundry-model" in rules else "off",
    }


def new_definition(definition: dict, config: dict, policy_id: str) -> dict:
    """Copy an agent version definition with the AGT modes and the policy attachment applied."""
    updated = json.loads(json.dumps(definition))
    env = dict(updated.get("environment_variables") or {})
    env["GOVERNANCE_MODE"] = config["governance_mode"]
    env["APPROVAL_MODE"] = config["approval_mode"]
    updated["environment_variables"] = env
    if config["egress_mode"] == "Off":
        updated.pop("rai_config", None)
    else:
        updated["rai_config"] = {"rai_policy_name": policy_id}
    return updated


def needs_new_version(current: dict, wanted: dict) -> bool:
    """AGT modes are environment variables and attaching is part of the definition; egress rules aren't."""
    return (current["governance_mode"] != wanted["governance_mode"]
            or current["approval_mode"] != wanted["approval_mode"]
            or (current["egress_mode"] == "Off") != (wanted["egress_mode"] == "Off"))
