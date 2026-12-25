# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""order-assistant: an Agent Framework hosted agent that calls a private MCP tool.

The MCP server runs on Azure Functions behind a private endpoint in a separate
"tools" virtual network that is peered with the AKS cluster's network. The
agent's sandbox on AKS resolves the function's name to its private IP and
reaches it over the peering. Two independent controls apply:

1. The Agent Governance Toolkit (AGT), in this process, checks every MCP tool
   call against policy/governance-policy.yaml before it's sent: reads are
   allowed, cancel_order needs an approval, delete_order is denied.
2. Foundry's network egress guardrail (an RAI policy with an allow-list),
   enforced outside the sandbox, decides whether the sandbox may connect to
   the MCP server's host at all.

Messages that start with ``/tool <name> <json-arguments>`` call the tool
directly, without the model (still through AGT and the egress proxy), so the
test scripts and the dashboard are deterministic and still work when the
egress allow-list denies the model. Other messages go to the model, which
calls the same tools.
"""

import json
import os
from typing import Annotated
from urllib.parse import urlsplit

from agent_framework import Agent, agent_middleware
from agent_framework.foundry import FoundryChatClient
from agent_framework.openai import OpenAIChatCompletionClient
from agent_framework_foundry_hosting import ResponsesHostServer
from azure.identity import DefaultAzureCredential
from azure.identity.aio import DefaultAzureCredential as AsyncDefaultAzureCredential
from dotenv import load_dotenv

import private_mcp
from governance import Governor

load_dotenv()

RESULT_PREFIX = "MCP_RESULT "
TOOLS = ("get_order_details", "list_orders", "cancel_order", "delete_order")

INSTRUCTIONS = """You are order-assistant. You manage customer orders in a private order service through your tools:
get_order_details, list_orders, cancel_order and delete_order.
- Always use the tools; never invent order data. When asked to cancel or delete an order, call the tool: don't refuse
  on your own, a governance policy decides.
- Report what the tool returned. If the outcome is blocked_by_governance or pending_approval, say so and name the rule.
  If it's blocked_by_egress_policy, say the private order service couldn't be reached (HTTP 403 from the egress proxy).
Keep answers short."""

_CHAT_COMPLETION_ALLOWED_OPTIONS = frozenset({
    "allow_multiple_tool_calls", "frequency_penalty", "instructions", "logit_bias", "logprobs",
    "max_completion_tokens", "max_tokens", "n", "parallel_tool_calls", "presence_penalty",
    "response_format", "seed", "stop", "temperature", "tool_choice", "tools", "top_logprobs", "top_p",
})


def _filter_chat_completion_options(_request, options: dict):
    return {k: v for k, v in options.items() if k in _CHAT_COMPLETION_ALLOWED_OPTIONS}


def _project_endpoint() -> str:
    endpoint = (os.getenv("PRIVATE_MCP_PROJECT_ENDPOINT") or os.getenv("FOUNDRY_PROJECT_ENDPOINT")
                or os.getenv("AZURE_AI_PROJECT_ENDPOINT"))
    if not endpoint:
        raise RuntimeError("Project endpoint is not configured. Set PRIVATE_MCP_PROJECT_ENDPOINT, "
                           "FOUNDRY_PROJECT_ENDPOINT or AZURE_AI_PROJECT_ENDPOINT.")
    return endpoint


def _openai_v1_base_url(project_endpoint: str) -> str:
    openai_endpoint = os.getenv("AZURE_OPENAI_ENDPOINT")
    if openai_endpoint:
        return f"{openai_endpoint.rstrip('/')}/openai/v1/"
    parts = urlsplit(project_endpoint)
    return f"{parts.scheme}://{parts.netloc}/openai/v1/"


def _create_client(model_name: str, project_endpoint: str):
    if model_name.lower().startswith("gpt-oss-"):
        async_credential = AsyncDefaultAzureCredential()

        async def token_provider() -> str:
            token = await async_credential.get_token("https://cognitiveservices.azure.com/.default")
            return token.token

        return OpenAIChatCompletionClient(model=model_name, base_url=_openai_v1_base_url(project_endpoint),
                                          api_key=token_provider)
    return FoundryChatClient(project_endpoint=project_endpoint, model=model_name, credential=DefaultAzureCredential())


def _short_circuit(context, text: str) -> None:
    """End the run with a fixed assistant reply, without calling the model."""
    from agent_framework import AgentResponse, AgentResponseUpdate, Content, Message, ResponseStream

    if context.stream:
        async def updates():
            yield AgentResponseUpdate(contents=[Content.from_text(text)], role="assistant")

        context.result = ResponseStream(updates(), finalizer=AgentResponse.from_updates)
    else:
        context.result = AgentResponse(messages=[Message("assistant", [text])])


def _last_user_text(context) -> str:
    for message in reversed(context.messages or []):
        if getattr(message, "role", None) == "user":
            return getattr(message, "text", "") or ""
    return ""


@agent_middleware
async def direct_tool_middleware(context, call_next):
    try:
        request = private_mcp.parse_tool_request(_last_user_text(context), TOOLS)
    except ValueError as exc:
        _short_circuit(context, RESULT_PREFIX + json.dumps({"outcome": "error", "error": str(exc)}))
        return
    if request is None:
        await call_next()
        return
    name, args = request
    record = await governed_call(name, args)
    record["path"] = "direct"
    _short_circuit(context, RESULT_PREFIX + private_mcp.summarize(record))


_governor: Governor | None = None


def governor() -> Governor:
    global _governor
    if _governor is None:
        _governor = Governor()
    return _governor


async def governed_call(name: str, args: dict) -> dict:
    """Ask AGT about the MCP call first; call the private MCP server only if the policy lets it through."""
    decision = governor().check("tool", {"type": name, **{k: str(v) for k, v in args.items()}})
    if decision.blocks:
        outcome = "pending_approval" if decision.decision == "require_approval" else "blocked_by_governance"
        return {"tool": name, "arguments": args, "executed": False, "outcome": outcome,
                "governance": decision.as_dict()}
    record = await private_mcp.call_tool(name, args)
    record["executed"] = True
    record["governance"] = decision.as_dict()
    return record


async def get_order_details(
    order_number: Annotated[str, "The order number, for example 42"],
) -> str:
    """Get an order's status, contents and reference code from the private order service (MCP)."""
    return private_mcp.summarize(await governed_call("get_order_details", {"order_number": order_number}))


async def list_orders() -> str:
    """List the order numbers the private order service knows (MCP)."""
    return private_mcp.summarize(await governed_call("list_orders", {}))


async def cancel_order(
    order_number: Annotated[str, "The order number, for example 43"],
    reason: Annotated[str, "Why the order is cancelled"] = "",
) -> str:
    """Cancel an order in the private order service (MCP). The governance policy may require an approval."""
    return private_mcp.summarize(await governed_call("cancel_order", {"order_number": order_number, "reason": reason}))


async def delete_order(
    order_number: Annotated[str, "The order number, for example 44"],
) -> str:
    """Permanently delete an order and its history in the private order service (MCP). Checked by policy first."""
    return private_mcp.summarize(await governed_call("delete_order", {"order_number": order_number}))


def main():
    model_name = os.getenv("AZURE_AI_MODEL_DEPLOYMENT_NAME") or os.getenv("FOUNDRY_MODEL_NAME")
    if not model_name:
        raise RuntimeError("Model deployment name is not configured. Set AZURE_AI_MODEL_DEPLOYMENT_NAME.")
    is_chat_completion_model = model_name.lower().startswith("gpt-oss-")

    agent = Agent(
        client=_create_client(model_name, _project_endpoint()),
        instructions=INSTRUCTIONS,
        name="order-assistant",
        tools=[get_order_details, list_orders, cancel_order, delete_order],
        middleware=[direct_tool_middleware],
        default_options=None if is_chat_completion_model else {"store": False},
    )
    print(f"order-assistant starting; MCP server: {os.getenv('MCP_SERVER_URL') or '(not set)'}; governance: "
          f"{json.dumps(governor().config())}", flush=True)
    server = ResponsesHostServer(
        agent, prepare_options=_filter_chat_completion_options if is_chat_completion_model else None)
    server.run()


if __name__ == "__main__":
    main()
