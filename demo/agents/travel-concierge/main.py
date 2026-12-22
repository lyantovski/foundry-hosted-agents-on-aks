# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Travel concierge demo agent.

One image, four hosted agents: DEMO_AGENT_ROLE selects the City Guide,
Itinerary Planner, Budget Advisor or the Travel Concierge orchestrator.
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

from roles import get_role
from specialists import SpecialistClient, build_specialist_tools, specialist_names

load_dotenv()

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
        os.getenv("TRAVEL_PROJECT_ENDPOINT")
        or os.getenv("FOUNDRY_PROJECT_ENDPOINT")
        or os.getenv("AZURE_AI_PROJECT_ENDPOINT")
    )
    if not endpoint:
        raise RuntimeError(
            "Project endpoint is not configured. Set TRAVEL_PROJECT_ENDPOINT, "
            "FOUNDRY_PROJECT_ENDPOINT or AZURE_AI_PROJECT_ENDPOINT."
        )
    return endpoint


def _openai_v1_base_url(project_endpoint: str) -> str:
    openai_endpoint = os.getenv("AZURE_OPENAI_ENDPOINT")
    if openai_endpoint:
        return f"{openai_endpoint.rstrip('/')}/openai/v1/"
    parts = urlsplit(project_endpoint)
    return f"{parts.scheme}://{parts.netloc}/openai/v1/"


def _create_client(model_name: str, project_endpoint: str, async_credential):
    if model_name.lower().startswith("gpt-oss-"):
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
    role = get_role(os.getenv("DEMO_AGENT_ROLE", "city-guide"))
    model_name = os.getenv("AZURE_AI_MODEL_DEPLOYMENT_NAME") or os.getenv("FOUNDRY_MODEL_NAME")
    if not model_name:
        raise RuntimeError(
            "Model deployment name is not configured. Set "
            "AZURE_AI_MODEL_DEPLOYMENT_NAME or FOUNDRY_MODEL_NAME."
        )

    project_endpoint = _project_endpoint()
    async_credential = AsyncDefaultAzureCredential()
    is_chat_completion_model = model_name.lower().startswith("gpt-oss-")

    tools = None
    if role.orchestrator:
        tools = build_specialist_tools(
            SpecialistClient(project_endpoint, async_credential),
            specialist_names(),
        )

    agent = Agent(
        client=_create_client(model_name, project_endpoint, async_credential),
        instructions=role.instructions,
        name=role.key,
        tools=tools,
        default_options=None if is_chat_completion_model else {"store": False},
    )

    server = ResponsesHostServer(
        agent,
        prepare_options=_filter_chat_completion_options if is_chat_completion_model else None,
    )
    server.run()


if __name__ == "__main__":
    main()
