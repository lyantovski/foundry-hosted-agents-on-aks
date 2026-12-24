# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Agent Governance Toolkit (AGT) enforcement for the governed-ops agent.

Every action (user input, shell command, fetch, email) goes through
:meth:`Governor.check`, which evaluates the AGT policy with ``govern()`` before
the action runs, then:

- ``GOVERNANCE_MODE=enforce``: a denied action is not executed.
- ``GOVERNANCE_MODE=audit``: the decision is recorded but the action runs anyway.
- ``GOVERNANCE_MODE=off``: no evaluation; the action runs (baseline).

``require_approval`` decisions go to an approval handler: ``APPROVAL_MODE=hold``
keeps the action pending (it's denied), ``APPROVAL_MODE=auto`` approves it.

Each decision is written to the AGT audit log (hash-chained), logged as one
JSON line and emitted as a "Governance decision" OpenTelemetry span, so it
appears in the Foundry trace next to the egress proxy's "Network egress
decision" spans.
"""

import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

logger = logging.getLogger("governed_ops.governance")

MODES = ("enforce", "audit", "off")
APPROVAL_MODES = ("hold", "auto")
DEFAULT_POLICY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "policy", "governance-policy.yaml")


def _env_choice(name: str, choices: tuple[str, ...], default: str) -> str:
    value = (os.getenv(name) or default).strip().lower()
    return value if value in choices else default


@dataclass
class Decision:
    stage: str
    action: dict
    mode: str
    decision: str = "not_evaluated"
    rule: str = ""
    reason: str = ""
    approval: str = ""
    audit_entry: str = ""
    elapsed_ms: float = 0.0

    @property
    def denied(self) -> bool:
        return self.decision in ("deny", "require_approval")

    @property
    def blocks(self) -> bool:
        return self.mode == "enforce" and self.denied

    def as_dict(self) -> dict:
        return {
            "stage": self.stage,
            "mode": self.mode,
            "decision": self.decision,
            "rule": self.rule,
            "reason": self.reason,
            "approval": self.approval,
            "enforced": self.blocks,
            "action": _redact(self.action),
            "audit_entry": self.audit_entry,
            "elapsed_ms": round(self.elapsed_ms, 2),
        }


def _redact(action: dict) -> dict:
    redacted = dict(action)
    for key in ("command", "matched"):
        if isinstance(redacted.get(key), str) and len(redacted[key]) > 300:
            redacted[key] = redacted[key][:300] + "..."
    return redacted


@dataclass
class _ApprovalState:
    mode: str
    last: str = ""
    pending: list = field(default_factory=list)


def _make_approval_handler(state: _ApprovalState):
    from agentmesh.governance.approval import ApprovalDecision, ApprovalHandler

    class DemoApprovalHandler(ApprovalHandler):
        """Holds every approval request (hold) or approves it (auto). Never blocks a thread."""

        def request_approval(self, request):
            if state.mode == "auto":
                state.last = "approved"
                return ApprovalDecision(approved=True, approver="demo-auto-approver",
                                        reason="APPROVAL_MODE=auto approves every request")
            state.last = "pending"
            state.pending.append({"rule": request.rule_name, "action": request.action,
                                  "approvers": list(request.approvers or [])})
            return ApprovalDecision(approved=False, approver="pending:" + ",".join(request.approvers or ["approver"]),
                                    reason="Held for human approval (APPROVAL_MODE=hold)")

    return DemoApprovalHandler()


class Governor:
    def __init__(self, policy_path: str | None = None, mode: str | None = None, approval_mode: str | None = None,
                 tracer=None):
        self.mode = mode or _env_choice("GOVERNANCE_MODE", MODES, "enforce")
        self.policy_path = policy_path or os.getenv("GOVERNANCE_POLICY") or DEFAULT_POLICY
        self._approval = _ApprovalState(approval_mode or _env_choice("APPROVAL_MODE", APPROVAL_MODES, "hold"))
        self._tracer = tracer if tracer is not None else _default_tracer()
        self._governed = None
        self.engine = "disabled"
        if self.mode != "off":
            from agentmesh.governance.govern import govern

            self._governed = govern(
                lambda **_: "allow",
                policy=self.policy_path,
                agent_id="governed-ops",
                on_deny=lambda decision: decision,
                approval_handler=_make_approval_handler(self._approval),
            )
            self.engine = "agent-governance-toolkit " + _agt_version()

    @property
    def approval_mode(self) -> str:
        return self._approval.mode

    def config(self) -> dict:
        return {"mode": self.mode, "approval_mode": self.approval_mode, "engine": self.engine,
                "policy": os.path.basename(self.policy_path)}

    def check(self, stage: str, action: dict) -> Decision:
        decision = Decision(stage=stage, action=action, mode=self.mode)
        if self._governed is None:
            return self._record(decision)

        self._approval.last = ""
        started = time.monotonic()
        outcome = self._governed(action=action)
        decision.elapsed_ms = (time.monotonic() - started) * 1000
        entries = self._governed.audit_log.query() if self._governed.audit_log else []
        policy_entry = next((e for e in reversed(entries) if e.event_type == "policy_evaluation"), None)
        if policy_entry is not None:
            decision.audit_entry = policy_entry.entry_hash or policy_entry.entry_id

        if outcome == "allow":
            decision.decision = "allow"
            decision.rule = (policy_entry.data or {}).get("rule", "") if policy_entry else ""
            decision.reason = (policy_entry.data or {}).get("reason", "") if policy_entry else ""
            if self._approval.last == "approved":
                decision.approval = "approved"
        else:
            decision.rule = outcome.matched_rule or "default_action"
            decision.reason = outcome.reason or ""
            if self._approval.last == "pending":
                decision.decision = "require_approval"
                decision.approval = "pending"
            else:
                decision.decision = "deny"
        return self._record(decision)

    async def run(self, stage: str, action: dict, execute: Callable[[], Awaitable[Any]]) -> dict:
        """Check the action, then execute it unless governance blocks it. Returns a JSON-safe record."""
        decision = self.check(stage, action)
        record: dict[str, Any] = {"governance": decision.as_dict()}
        if decision.blocks:
            record["executed"] = False
            record["outcome"] = "pending_approval" if decision.decision == "require_approval" else "blocked_by_governance"
            return record
        record["executed"] = True
        result = await execute()
        record["result"] = result
        record["outcome"] = result.get("outcome", "done") if isinstance(result, dict) else "done"
        return record

    def _record(self, decision: Decision) -> Decision:
        data = decision.as_dict()
        logger.info("governance_decision %s", json.dumps(data, default=str))
        if self._tracer:
            name = f"Governance decision: {decision.decision} {decision.action.get('type', 'unknown')}"
            with self._tracer.start_as_current_span(name) as span:
                span.set_attribute("governance.stage", decision.stage)
                span.set_attribute("governance.mode", decision.mode)
                span.set_attribute("governance.decision", decision.decision)
                span.set_attribute("governance.rule", decision.rule)
                span.set_attribute("governance.reason", decision.reason)
                span.set_attribute("governance.enforced", decision.blocks)
                span.set_attribute("governance.approval", decision.approval)
                span.set_attribute("governance.action_type", str(decision.action.get("type", "")))
                span.set_attribute("governance.action", json.dumps(_redact(decision.action), default=str)[:1000])
                span.set_attribute("governance.audit_entry", decision.audit_entry)
        return decision


def _default_tracer():
    try:
        from opentelemetry import trace
    except ImportError:
        return None
    return trace.get_tracer("governed_ops.governance")


def _agt_version() -> str:
    try:
        from importlib.metadata import version

        return version("agent-governance-toolkit")
    except Exception:
        return "unknown"
