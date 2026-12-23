# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Calls specialist hosted agents through their Foundry Responses endpoints."""

import asyncio
import logging
import os
from typing import Annotated, Any
from urllib.parse import quote

import httpx
from agent_framework import tool
from pydantic import Field

logger = logging.getLogger("travel_concierge.specialists")

FOUNDRY_SCOPE = "https://ai.azure.com/.default"

DEFAULT_SPECIALISTS = {
    "city-guide": "travel-city-guide",
    "itinerary-planner": "travel-itinerary-planner",
    "budget-advisor": "travel-budget-advisor",
}


def response_text(payload: dict[str, Any]) -> str:
    """Return the assistant text from a Responses API payload."""
    if isinstance(payload.get("output_text"), str) and payload["output_text"]:
        return payload["output_text"]
    parts = []
    for item in payload.get("output") or []:
        if item.get("type") != "message":
            continue
        for content in item.get("content") or []:
            if content.get("type") == "output_text" and content.get("text"):
                parts.append(content["text"])
    return "\n".join(parts)


def responses_url(project_endpoint: str, agent_name: str) -> str:
    return (
        f"{project_endpoint.rstrip('/')}/agents/{quote(agent_name, safe='')}"
        "/endpoint/protocols/openai/responses?api-version=v1"
    )


def _is_transient(response: httpx.Response) -> bool:
    if response.status_code == 429:
        # A full sandbox pool won't free up within the orchestrator's turn.
        return "aks_quota_exceeded" not in (response.text or "")
    if response.status_code in (502, 503, 504):
        return True
    if response.status_code != 200:
        return False
    try:
        return response.json().get("status") == "failed"
    except ValueError:
        return False


def _platform_headers() -> dict[str, str]:
    """Headers a hosted agent must forward on outbound Foundry calls.

    The platform issues a per-request x-agent-foundry-call-id; Foundry uses it
    to resolve the caller of an agent-to-agent request. It's absent locally.
    """
    try:
        from azure.ai.agentserver.core import get_request_context
    except ImportError:
        return {}
    return get_request_context().platform_headers()


def _session_id(response: httpx.Response) -> str | None:
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    return payload.get("agent_session_id") or response.headers.get("x-agent-session-id")


class SpecialistClient:
    """Invokes specialist agents, reusing one Foundry session per specialist.

    A hosted-agent container serves a single Foundry session, so keeping the
    specialist session IDs in memory keeps follow-up calls warm.
    """

    def __init__(self, project_endpoint: str, credential, http_client: httpx.AsyncClient | None = None,
                 retry_delays: tuple[float, ...] = (2.0,)):
        self._project_endpoint = project_endpoint
        self._credential = credential
        self._http = http_client or httpx.AsyncClient(timeout=httpx.Timeout(120.0))
        self._sessions: dict[str, str] = {}
        self._retry_delays = retry_delays

    async def ask(self, agent_name: str, question: str) -> str:
        session_id = self._sessions.get(agent_name)
        response = await self._post_with_retry(agent_name, question, session_id)
        if session_id and response.status_code in (400, 404, 409, 410):
            # The saved session expired or was deleted; start a new one.
            self._sessions.pop(agent_name, None)
            response = await self._post_with_retry(agent_name, question, None)

        if response.status_code >= 400:
            logger.warning("Specialist %s returned HTTP %s: %s", agent_name, response.status_code, response.text[:500])
            return f"[The {agent_name} agent is unavailable (HTTP {response.status_code}).]"

        payload = response.json()
        new_session = payload.get("agent_session_id") or response.headers.get("x-agent-session-id")
        if new_session:
            self._sessions[agent_name] = new_session
        if payload.get("status") == "failed":
            message = (payload.get("error") or {}).get("message", "unknown error")
            logger.warning("Specialist %s failed: %s", agent_name, message)
            return f"[The {agent_name} agent failed: {message}]"
        return response_text(payload) or f"[The {agent_name} agent returned no text.]"

    async def _post_with_retry(self, agent_name: str, question: str, session_id: str | None) -> httpx.Response:
        """Retry throttling, transient gateway errors and failed runs once, briefly.

        A newly started sandbox can occasionally reject its first request, which
        surfaces as HTTP 200 with a failed response. The retry goes to the session
        that request created, so it doesn't start another sandbox. Retries stay
        short because the orchestrator's own turn has a time limit.
        """
        for delay in (*self._retry_delays, None):
            response = await self._post(agent_name, question, session_id)
            if not _is_transient(response) or delay is None:
                return response
            session_id = _session_id(response) or session_id
            logger.info("Specialist %s call was transient (HTTP %s); retrying in %ss",
                        agent_name, response.status_code, delay)
            await asyncio.sleep(delay)
        return response

    async def _post(self, agent_name: str, question: str, session_id: str | None) -> httpx.Response:
        token = await self._credential.get_token(FOUNDRY_SCOPE)
        body: dict[str, Any] = {"input": question}
        if session_id:
            body["agent_session_id"] = session_id
        try:
            return await self._http.post(
                responses_url(self._project_endpoint, agent_name),
                json=body,
                headers={"Authorization": f"Bearer {token.token}", **_platform_headers()},
            )
        except httpx.HTTPError as exc:
            logger.warning("Calling specialist %s failed: %s", agent_name, exc)
            return httpx.Response(503, text=str(exc))


def specialist_names() -> dict[str, str]:
    return {
        "city-guide": os.getenv("CITY_GUIDE_AGENT_NAME", DEFAULT_SPECIALISTS["city-guide"]),
        "itinerary-planner": os.getenv("ITINERARY_PLANNER_AGENT_NAME", DEFAULT_SPECIALISTS["itinerary-planner"]),
        "budget-advisor": os.getenv("BUDGET_ADVISOR_AGENT_NAME", DEFAULT_SPECIALISTS["budget-advisor"]),
    }


def build_specialist_tools(client: SpecialistClient, names: dict[str, str]) -> list:
    question_doc = "A self-contained question including destination, trip length and preferences."

    @tool(name="ask_city_guide", description="Ask the City Guide agent about places, food, culture and neighbourhoods.")
    async def ask_city_guide(question: Annotated[str, Field(description=question_doc)]) -> str:
        return await client.ask(names["city-guide"], question)

    @tool(name="ask_itinerary_planner", description="Ask the Itinerary Planner agent for a day-by-day schedule.")
    async def ask_itinerary_planner(question: Annotated[str, Field(description=question_doc)]) -> str:
        return await client.ask(names["itinerary-planner"], question)

    @tool(name="ask_budget_advisor", description="Ask the Budget Advisor agent for cost estimates and saving tips.")
    async def ask_budget_advisor(question: Annotated[str, Field(description=question_doc)]) -> str:
        return await client.ask(names["budget-advisor"], question)

    return [ask_city_guide, ask_itinerary_planner, ask_budget_advisor]
