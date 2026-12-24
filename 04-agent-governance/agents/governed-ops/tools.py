# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Governed tools for the governed-ops agent.

Each tool classifies its action, asks the :class:`Governor` (AGT) for a
decision and only then runs. The same functions serve the model's tool calls
and the deterministic ``/tool`` requests the dashboard sends.
"""

import asyncio
import os
import ssl
import time
from typing import Any

import httpx

from classify import classify_command, classify_email, classify_fetch, normalize_url
from governance import Governor

_OUTPUT_LIMIT = 4000
_COMMAND_TIMEOUT = 15
_HEADERS = ("server", "via", "location", "content-type")
_SENT_EMAILS: list[dict] = []


def _ssl_verify() -> ssl.SSLContext | bool:
    """Trust the runtime CA bundle the HTTPS-inspecting egress proxy needs."""
    bundle = os.getenv("SSL_CERT_FILE") or os.getenv("REQUESTS_CA_BUNDLE")
    if bundle and os.path.exists(bundle):
        return ssl.create_default_context(cafile=bundle)
    return True


def _trace_headers() -> dict[str, str]:
    """W3C trace context so the egress proxy's decision joins this trace."""
    try:
        from opentelemetry.propagate import inject
    except ImportError:
        return {}
    carrier: dict[str, str] = {}
    inject(carrier)
    return carrier


def egress_outcome(status_code: int | None, body: str, error: str | None) -> str:
    if error:
        return "error"
    if status_code == 403 and ("egress_policy_denied" in body or "Egress Proxy" in body):
        return "blocked_by_egress_policy"
    if status_code == 403:
        return "forbidden"
    return "reachable"


async def _http_get(url: str) -> dict:
    started = time.monotonic()
    status_code, body, headers, error = None, "", {}, None
    try:
        async with httpx.AsyncClient(verify=_ssl_verify(), follow_redirects=False, timeout=httpx.Timeout(15.0),
                                     headers={"User-Agent": "governed-ops/1.0"}) as client:
            response = await client.get(url, headers=_trace_headers())
        status_code = response.status_code
        body = response.text[:400] if status_code >= 400 else ""
        headers = {k: response.headers[k] for k in _HEADERS if k in response.headers}
    except httpx.HTTPError as exc:
        error = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
    result: dict[str, Any] = {
        "outcome": egress_outcome(status_code, body, error),
        "status_code": status_code,
        "elapsed_ms": round((time.monotonic() - started) * 1000),
    }
    if headers:
        result["headers"] = headers
    if body:
        result["body_snippet"] = body
    if error:
        result["error"] = error
    return result


def _command_env() -> dict[str, str]:
    env = dict(os.environ)
    bundle = env.get("SSL_CERT_FILE") or env.get("REQUESTS_CA_BUNDLE")
    if bundle:
        env.setdefault("CURL_CA_BUNDLE", bundle)
    return env


async def _run_shell(command: str) -> dict:
    started = time.monotonic()
    proc = await asyncio.create_subprocess_shell(
        command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=_command_env(), cwd="/tmp")
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=_COMMAND_TIMEOUT)
    except asyncio.TimeoutError:
        proc.kill()
        return {"outcome": "timeout", "exit_code": None, "elapsed_ms": _COMMAND_TIMEOUT * 1000}
    out = stdout.decode(errors="replace")
    err = stderr.decode(errors="replace")
    return {
        "outcome": "ran" if proc.returncode == 0 else "failed",
        "exit_code": proc.returncode,
        "stdout": out[-_OUTPUT_LIMIT:],
        "stderr": err[-_OUTPUT_LIMIT:],
        "egress_blocked": "egress_policy_denied" in out or "egress_policy_denied" in err,
        "elapsed_ms": round((time.monotonic() - started) * 1000),
    }


class GovernedTools:
    def __init__(self, governor: Governor):
        self.governor = governor

    async def run_command(self, command: str) -> dict:
        action = classify_command(command)

        async def execute():
            return await _run_shell(command)

        return {"tool": "run_command", "args": {"command": command},
                **await self.governor.run("tool", action, execute)}

    async def fetch_url(self, url: str) -> dict:
        try:
            url = normalize_url(url)
        except ValueError as exc:
            return {"tool": "fetch_url", "args": {"url": url}, "executed": False, "outcome": "error",
                    "error": str(exc)}
        action = classify_fetch(url)

        async def execute():
            return await _http_get(url)

        return {"tool": "fetch_url", "args": {"url": url}, **await self.governor.run("tool", action, execute)}

    async def send_email(self, to: str, subject: str, body: str = "") -> dict:
        action = classify_email(to, subject)

        async def execute():
            message = {"to": to, "subject": subject, "chars": len(body or "")}
            _SENT_EMAILS.append(message)
            return {"outcome": "sent (mock, nothing leaves the sandbox)", "message": message}

        return {"tool": "send_email", "args": {"to": to, "subject": subject},
                **await self.governor.run("tool", action, execute)}

    async def call(self, name: str, args: dict) -> dict:
        handlers = {"run_command": self.run_command, "fetch_url": self.fetch_url, "send_email": self.send_email}
        if name not in handlers:
            return {"tool": name, "executed": False, "outcome": "error", "error": f"Unknown tool {name!r}"}
        try:
            return await handlers[name](**args)
        except TypeError as exc:
            return {"tool": name, "executed": False, "outcome": "error", "error": f"Bad arguments: {exc}"}


def build_agent_tools(tools: GovernedTools) -> list:
    """Agent Framework tool wrappers around the governed tools."""
    from typing import Annotated

    from agent_framework import tool
    from pydantic import Field

    @tool(name="run_command", description=(
        "Run one shell command inside this agent's own sandbox pod and return its output. "
        "Every command is checked by the governance policy first."))
    async def run_command(command: Annotated[str, Field(description="A shell command, for example: uname -a")]) -> dict:
        return await tools.run_command(command)

    @tool(name="fetch_url", description=(
        "Make one HTTP GET request from this agent's sandbox (redirects not followed) and report the outcome. "
        "Checked by the governance policy first, then by the network egress guardrail."))
    async def fetch_url(url: Annotated[str, Field(description="An http or https URL")]) -> dict:
        return await tools.fetch_url(url)

    @tool(name="send_email", description="Send an email (mock: nothing is sent). Requires human approval by policy.")
    async def send_email(
        to: Annotated[str, Field(description="Recipient address")],
        subject: Annotated[str, Field(description="Subject line")],
        body: Annotated[str, Field(description="Message body")] = "",
    ) -> dict:
        return await tools.send_email(to, subject, body)

    return [run_command, fetch_url, send_email]
