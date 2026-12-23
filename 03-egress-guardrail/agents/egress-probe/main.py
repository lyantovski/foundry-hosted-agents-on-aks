# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Egress probe hosted agent.

An LLM agent with two tools, fetch_url and run_egress_test, that make outbound
HTTP requests from the hosted-agent sandbox. Attach a network egress guardrail
(RAI policy) to the agent and ask it to reach fox.com and cnn.com sites to see
which requests the policy allows, audits or blocks.
"""

import os
from urllib.parse import urlsplit

from agent_framework import Agent
from agent_framework.foundry import FoundryChatClient
from agent_framework.openai import OpenAIChatCompletionClient
from agent_framework_foundry_hosting import ResponsesHostServer
from azure.identity import DefaultAzureCredential
from azure.identity.aio import DefaultAzureCredential as AsyncDefaultAzureCredential
from dotenv import load_dotenv

from probe import fetch_url, run_egress_test

load_dotenv()

INSTRUCTIONS = """You are a network egress test agent running inside a Microsoft Foundry hosted-agent sandbox.
Your only job is to test which outbound destinations this sandbox can reach.

- When the user asks to run the egress test (or doesn't name any URL), call run_egress_test.
- When the user names sites or URLs, call fetch_url once for each of them.
- Never guess a result: report only what the tools returned.

Answer with a Markdown table with the columns URL, Outcome, HTTP status and Details.
Outcome meanings: reachable = the request got a response from the site (any status, including redirects);
blocked_by_egress_policy = the egress proxy refused it; forbidden = HTTP 403 without a policy message;
error = no HTTP response (DNS, TLS, timeout or connection failure).
After the table, add one sentence per site family (fox.com, cnn.com) saying whether it was reachable."""

_CHAT_COMPLETION_ALLOWED_OPTIONS = frozenset({
    "allow_multiple_tool_calls",
    "frequency_penalty",
    "instructions",
    "logit_bias",
    "logprobs",
    "max_completion_tokens",
    "max_tokens",
    "n",
    "parallel_tool_calls",
    "presence_penalty",
    "response_format",
    "seed",
    "stop",
    "temperature",
    "tool_choice",
    "tools",
    "top_logprobs",
    "top_p",
})


def _filter_chat_completion_options(_request, options: dict):
    return {k: v for k, v in options.items() if k in _CHAT_COMPLETION_ALLOWED_OPTIONS}


def _project_endpoint() -> str:
    endpoint = (
        os.getenv("EGRESS_PROJECT_ENDPOINT")
        or os.getenv("FOUNDRY_PROJECT_ENDPOINT")
        or os.getenv("AZURE_AI_PROJECT_ENDPOINT")
    )
    if not endpoint:
        raise RuntimeError(
            "Project endpoint is not configured. Set EGRESS_PROJECT_ENDPOINT, "
            "FOUNDRY_PROJECT_ENDPOINT or AZURE_AI_PROJECT_ENDPOINT."
        )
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

        return OpenAIChatCompletionClient(
            model=model_name,
            base_url=_openai_v1_base_url(project_endpoint),
            api_key=token_provider,
        )

    return FoundryChatClient(
        project_endpoint=project_endpoint,
        model=model_name,
        credential=DefaultAzureCredential(),
    )


def main():
    model_name = os.getenv("AZURE_AI_MODEL_DEPLOYMENT_NAME") or os.getenv("FOUNDRY_MODEL_NAME")
    if not model_name:
        raise RuntimeError("Model deployment name is not configured. Set AZURE_AI_MODEL_DEPLOYMENT_NAME or FOUNDRY_MODEL_NAME.")
    is_chat_completion_model = model_name.lower().startswith("gpt-oss-")

    agent = Agent(
        client=_create_client(model_name, _project_endpoint()),
        instructions=INSTRUCTIONS,
        name="egress-probe",
        tools=[fetch_url, run_egress_test],
        default_options=None if is_chat_completion_model else {"store": False},
    )

    server = ResponsesHostServer(
        agent,
        prepare_options=_filter_chat_completion_options if is_chat_completion_model else None,
    )
    server.run()


if __name__ == "__main__":
    main()
