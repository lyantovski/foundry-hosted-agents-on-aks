# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Pure helpers that shape Foundry, ARM and Kubernetes payloads for the UI."""

import base64
import json
import uuid
from typing import Any
from urllib.parse import quote

DEMO_TAG = "Travel Concierge Demo"
LATENCY_HEADER_PREFIX = "x-ms-debug-latency-"


def encode_subscription(subscription_id: str) -> str:
    """Encode a subscription ID the way Foundry portal deep links expect."""
    raw = uuid.UUID(subscription_id).bytes
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def project_portal_url(subscription_id: str, resource_group: str, account: str, project: str) -> str | None:
    """Foundry portal link to the project's agent list."""
    if not all((subscription_id, resource_group, account, project)):
        return None
    scope = f"{encode_subscription(subscription_id)},{resource_group},,{account},{project}"
    return f"https://ai.azure.com/nextgen/r/{scope}/build/agents"


def playground_url(subscription_id: str, resource_group: str, account: str, project: str,
                   agent_name: str, version: str | None) -> str | None:
    base = project_portal_url(subscription_id, resource_group, account, project)
    if not base:
        return None
    url = f"{base}/{quote(agent_name, safe='')}/build"
    return f"{url}?version={version}" if version else url


def responses_url(project_endpoint: str, agent_name: str) -> str:
    return (
        f"{project_endpoint.rstrip('/')}/agents/{quote(agent_name, safe='')}"
        "/endpoint/protocols/openai/responses?api-version=v1"
    )


def parse_tags(metadata: dict[str, Any] | None) -> list[str]:
    tags = (metadata or {}).get("tags")
    if isinstance(tags, list):
        return [str(t) for t in tags]
    if isinstance(tags, str) and tags:
        try:
            parsed = json.loads(tags)
        except json.JSONDecodeError:
            return [t.strip() for t in tags.split(",") if t.strip()]
        if isinstance(parsed, list):
            return [str(t) for t in parsed]
    return []


def summarize_sessions(sessions: list[dict[str, Any]]) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for session in sessions:
        status = session.get("status") or "unknown"
        counts[status] = counts.get(status, 0) + 1
    recent = sorted(sessions, key=lambda s: s.get("last_accessed_at") or 0, reverse=True)
    return {
        "total": len(sessions),
        "by_status": counts,
        "recent": [
            {
                "id": s.get("agent_session_id"),
                "status": s.get("status"),
                "version": (s.get("version_indicator") or {}).get("agent_version"),
                "created_at": s.get("created_at"),
                "last_accessed_at": s.get("last_accessed_at"),
                "expires_at": s.get("expires_at"),
            }
            for s in recent[:10]
        ],
    }


def summarize_agent(agent: dict[str, Any], sessions: list[dict[str, Any]] | None, *,
                    project_endpoint: str, subscription_id: str = "", resource_group: str = "",
                    account: str = "", project: str = "") -> dict[str, Any]:
    latest = (agent.get("versions") or {}).get("latest") or {}
    definition = latest.get("definition") or {}
    name = agent.get("name") or agent.get("id") or ""
    version = latest.get("version")
    tags = parse_tags(latest.get("metadata"))
    env = definition.get("environment_variables") or {}
    if "Orchestrator" in tags:
        role = "orchestrator"
    elif "Specialist" in tags:
        role = "specialist"
    else:
        role = "agent"
    return {
        "name": name,
        "description": latest.get("description") or "",
        "version": version,
        "status": latest.get("status") or agent.get("state"),
        "state": agent.get("state"),
        "kind": definition.get("kind"),
        "created_at": latest.get("created_at"),
        "tags": tags,
        "is_demo": DEMO_TAG in tags,
        "role": role,
        "demo_role": env.get("DEMO_AGENT_ROLE"),
        "image": (definition.get("container_configuration") or {}).get("image"),
        "cpu": definition.get("cpu"),
        "memory": definition.get("memory"),
        "protocols": [
            f"{p.get('protocol')} {p.get('version')}".strip()
            for p in definition.get("protocol_versions") or []
        ],
        "environment": env,
        "instance_identity": (latest.get("instance_identity") or {}).get("principal_id"),
        "blueprint": (latest.get("blueprint_reference") or {}).get("blueprint_id"),
        "endpoint": responses_url(project_endpoint, name),
        "playground_url": playground_url(subscription_id, resource_group, account, project, name, version),
        "sessions": summarize_sessions(sessions or []),
    }


def pod_agent_info(annotations: dict[str, str] | None) -> dict[str, Any] | None:
    """Return the agent that a Foundry sandbox pod runs, from its annotations."""
    raw = (annotations or {}).get("agents.ai.azure.com/labels")
    if not raw:
        return None
    try:
        labels = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(labels, dict) or not labels.get("agent_name"):
        return None
    return {
        "agent_name": labels.get("agent_name"),
        "agent_version": labels.get("agent_version"),
        "session_id": labels.get("session_id"),
    }


def summarize_response(payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    texts, tool_calls = [], []
    for item in payload.get("output") or []:
        kind = item.get("type")
        if kind == "message":
            texts.extend(
                c.get("text", "") for c in item.get("content") or [] if c.get("type") == "output_text"
            )
        elif kind == "function_call":
            tool_calls.append({"name": item.get("name"), "arguments": item.get("arguments")})
    if not texts and isinstance(payload.get("output_text"), str):
        texts.append(payload["output_text"])
    lowered = {k.lower(): v for k, v in headers.items()}
    latency = {
        k[len(LATENCY_HEADER_PREFIX):]: v for k, v in lowered.items() if k.startswith(LATENCY_HEADER_PREFIX)
    }
    return {
        "text": "\n".join(t for t in texts if t),
        "tool_calls": tool_calls,
        "response_id": payload.get("id"),
        "session_id": payload.get("agent_session_id") or lowered.get("x-agent-session-id"),
        "status": payload.get("status"),
        "usage": payload.get("usage") or {},
        "agent": (payload.get("agent_reference") or {}).get("name"),
        "agent_version": (payload.get("agent_reference") or {}).get("version"),
        "latency": latency,
    }


def summarize_node_pools(cluster: dict[str, Any]) -> list[dict[str, Any]]:
    pools = []
    for pool in (cluster.get("properties") or {}).get("agentPoolProfiles") or []:
        pools.append({
            "name": pool.get("name"),
            "mode": pool.get("mode"),
            "vm_size": pool.get("vmSize"),
            "count": pool.get("count"),
            "os_sku": pool.get("osSKU"),
            "workload_runtime": pool.get("workloadRuntime"),
            "sandbox": (pool.get("nodeLabels") or {}).get("agents.ai.azure.com/sandbox-node") == "true",
            "state": (pool.get("powerState") or {}).get("code"),
            "provisioning_state": pool.get("provisioningState"),
        })
    return pools
