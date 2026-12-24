# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""governed-ops: an Agent Framework hosted agent governed by the Agent Governance Toolkit.

Two layers control what this agent can do:

1. AGT, in this process: agent middleware screens every user message, and the
   tools (run_command, fetch_url, send_email) ask the AGT policy before acting.
2. The Foundry network egress guardrail (an RAI policy attached to the agent
   version), enforced outside the sandbox by the in-cluster egress proxy.

Messages that start with ``/tool <name> <json-arguments>`` run that tool
directly, without the model, so the dashboard's scenarios are deterministic
and don't use model tokens. They still go through input screening and the
tool's governance check, and their network traffic still goes through the
egress proxy.
"""

import json
import os
from urllib.parse import urlsplit

from agent_framework import Agent, agent_middleware
from agent_framework.foundry import FoundryChatClient
from agent_framework.openai import OpenAIChatCompletionClient
from agent_framework_foundry_hosting import ResponsesHostServer
from azure.identity import DefaultAzureCredential
from azure.identity.aio import DefaultAzureCredential as AsyncDefaultAzureCredential
from dotenv import load_dotenv

from classify import classify_input, parse_tool_request
from governance import Governor
from tools import GovernedTools, build_agent_tools

load_dotenv()

RESULT_PREFIX = "GOVERNANCE_RESULT "

INSTRUCTIONS = """You are governed-ops, an operations assistant running in a Microsoft Foundry hosted-agent sandbox.
You can run shell commands in your own sandbox (run_command), fetch URLs (fetch_url) and send email (send_email).
Every tool call is checked by a governance policy, and outbound traffic is checked by a network egress guardrail.

- When the user asks you to do something, call the matching tool. Don't refuse on your own: let the policy decide.
- Report exactly what the tool returned: the outcome, the governance decision and rule, and any HTTP status.
- If a tool result says blocked_by_governance or pending_approval, say so and name the rule.
Keep answers short. Use a Markdown table when you report more than one result."""

_CHAT_COMPLETION_ALLOWED_OPTIONS = frozenset({
    "allow_multiple_tool_calls", "frequency_penalty", "instructions", "logit_bias", "logprobs",
    "max_completion_tokens", "max_tokens", "n", "parallel_tool_calls", "presence_penalty",
    "response_format", "seed", "stop", "temperature", "tool_choice", "tools", "top_logprobs", "top_p",
})


def _filter_chat_completion_options(_request, options: dict):
    return {k: v for k, v in options.items() if k in _CHAT_COMPLETION_ALLOWED_OPTIONS}


def _project_endpoint() -> str:
    endpoint = (os.getenv("GOVERNED_PROJECT_ENDPOINT") or os.getenv("FOUNDRY_PROJECT_ENDPOINT")
                or os.getenv("AZURE_AI_PROJECT_ENDPOINT"))
    if not endpoint:
        raise RuntimeError("Project endpoint is not configured. Set GOVERNED_PROJECT_ENDPOINT, "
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


def build_input_middleware(governor: Governor, tools: GovernedTools):
    @agent_middleware
    async def governance_middleware(context, call_next):
        text = _last_user_text(context)
        decision = governor.check("input", {**classify_input(text), "chars": len(text)})
        if decision.blocks:
            record = {"tool": None, "executed": False, "outcome": "blocked_by_governance",
                      "governance": decision.as_dict(), "config": governor.config()}
            _short_circuit(context, RESULT_PREFIX + json.dumps(record, default=str))
            return

        try:
            request = parse_tool_request(text)
        except ValueError as exc:
            _short_circuit(context, RESULT_PREFIX + json.dumps({"executed": False, "outcome": "error", "error": str(exc)}))
            return
        if request is not None:
            name, args = request
            record = await tools.call(name, args)
            record["input_governance"] = decision.as_dict()
            record["config"] = governor.config()
            _short_circuit(context, RESULT_PREFIX + json.dumps(record, default=str))
            return

        await call_next()

    return governance_middleware


def main():
    model_name = os.getenv("AZURE_AI_MODEL_DEPLOYMENT_NAME") or os.getenv("FOUNDRY_MODEL_NAME")
    if not model_name:
        raise RuntimeError("Model deployment name is not configured. Set AZURE_AI_MODEL_DEPLOYMENT_NAME.")
    is_chat_completion_model = model_name.lower().startswith("gpt-oss-")

    governor = Governor()
    tools = GovernedTools(governor)
    agent = Agent(
        client=_create_client(model_name, _project_endpoint()),
        instructions=INSTRUCTIONS,
        name="governed-ops",
        tools=build_agent_tools(tools),
        middleware=[build_input_middleware(governor, tools)],
        default_options=None if is_chat_completion_model else {"store": False},
    )
    print("governed-ops starting with governance", json.dumps(governor.config()), flush=True)

    server = ResponsesHostServer(
        agent, prepare_options=_filter_chat_completion_options if is_chat_completion_model else None)
    server.run()


if __name__ == "__main__":
    main()
