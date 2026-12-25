# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Calls the private MCP tool server and classifies what happened.

Each call opens a short MCP session (streamable HTTP) to MCP_SERVER_URL, calls
one tool and closes it, so a blocked or unreachable server shows up as a clear
outcome instead of a failed agent run:

- ``ok``: the private server answered.
- ``blocked_by_egress_policy``: Foundry's egress proxy denied the host (HTTP 403
  with ``egress_policy_denied``).
- ``forbidden``: some other HTTP 403, for example the function's public site
  ("Ip Forbidden") when the request didn't arrive over the private endpoint.
- ``unreachable``: DNS, connection or timeout errors.
- ``error``: anything else, including a tool error from the server.
"""

import json
import os
import ssl
import time
from typing import Any

import httpx

TIMEOUT_SECONDS = 30


def ssl_verify() -> ssl.SSLContext | bool:
    """Trust the runtime CA bundle: with an egress policy, the proxy inspects HTTPS."""
    bundle = os.getenv("SSL_CERT_FILE") or os.getenv("REQUESTS_CA_BUNDLE")
    if bundle and os.path.exists(bundle):
        return ssl.create_default_context(cafile=bundle)
    return True


def trace_headers() -> dict[str, str]:
    """W3C trace context, so the egress proxy's decision joins the agent's trace."""
    try:
        from opentelemetry.propagate import inject
    except ImportError:
        return {}
    carrier: dict[str, str] = {}
    inject(carrier)
    return carrier


def _leaves(exc: BaseException) -> list[BaseException]:
    """The innermost exceptions of an (anyio) exception group."""
    if isinstance(exc, BaseExceptionGroup):
        found = []
        for inner in exc.exceptions:
            found.extend(_leaves(inner))
        return found
    return [exc]


def classify_http(status_code: int | None, body: str) -> str:
    if status_code == 403 and ("egress_policy_denied" in body or "Egress Proxy" in body):
        return "blocked_by_egress_policy"
    if status_code == 403:
        return "forbidden"
    return "error"


def classify_exception(exc: BaseException) -> tuple[str, str, int | None]:
    """Outcome, message and HTTP status for a failed MCP call."""
    for leaf in _leaves(exc):
        if isinstance(leaf, httpx.HTTPStatusError):
            return "http", f"HTTP {leaf.response.status_code} from {leaf.request.url.host}", leaf.response.status_code
        if isinstance(leaf, (httpx.ConnectError, httpx.TimeoutException)) or "getaddrinfo" in str(leaf):
            return "unreachable", f"{type(leaf).__name__}: {leaf}"[:300], None
    leaf = _leaves(exc)[0]
    return "error", f"{type(leaf).__name__}: {leaf}"[:300], None


async def _probe(url: str) -> tuple[int | None, str]:
    """A plain request to the MCP URL, to read the status and body a failed MCP call didn't expose."""
    try:
        async with httpx.AsyncClient(verify=ssl_verify(), timeout=15, follow_redirects=False) as client:
            response = await client.post(url, headers={**trace_headers(), "Accept": "application/json",
                                                       "Content-Type": "application/json"}, content=b"{}")
        return response.status_code, response.text[:400]
    except httpx.HTTPError as exc:
        return None, f"{type(exc).__name__}: {exc}"[:300]


async def call_tool(name: str, arguments: dict[str, Any], url: str | None = None) -> dict[str, Any]:
    """Call one tool on the private MCP server and return a JSON-safe record."""
    url = url or os.getenv("MCP_SERVER_URL", "")
    record: dict[str, Any] = {"tool": name, "arguments": arguments, "server": url}
    if not url:
        return {**record, "outcome": "error", "error": "MCP_SERVER_URL is not set."}

    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    started = time.monotonic()
    try:
        async with httpx.AsyncClient(verify=ssl_verify(), headers=trace_headers(),
                                     timeout=httpx.Timeout(TIMEOUT_SECONDS)) as http_client:
            async with streamable_http_client(url, http_client=http_client) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool(name, arguments)
        texts = [getattr(part, "text", "") for part in result.content if getattr(part, "type", "") == "text"]
        record.update(outcome="error" if result.isError else "ok", result="\n".join(t for t in texts if t))
    except Exception as exc:  # noqa: BLE001 - every failure becomes an outcome the model and the scripts can report
        kind, message, status = classify_exception(exc)
        if kind in ("http", "error"):
            probe_status, probe_body = await _probe(url)
            status = status or probe_status
            kind = classify_http(status, probe_body)
            if probe_body:
                record["response_body"] = probe_body
        record.update(outcome=kind, error=message)
        if status:
            record["status_code"] = status
    record["elapsed_ms"] = round((time.monotonic() - started) * 1000)
    return record


def parse_tool_request(text: str, tools: tuple[str, ...]) -> tuple[str, dict] | None:
    """Parse a direct ``/tool <name> <json-arguments>`` request; None for normal messages."""
    text = (text or "").strip()
    if not text.startswith("/tool "):
        return None
    name, _, raw_args = text[len("/tool "):].strip().partition(" ")
    if name not in tools:
        raise ValueError(f"Unknown tool {name!r}. Use one of: {', '.join(tools)}.")
    try:
        args = json.loads(raw_args) if raw_args.strip() else {}
    except json.JSONDecodeError as exc:
        raise ValueError(f"Tool arguments must be JSON: {exc}") from exc
    if not isinstance(args, dict):
        raise ValueError("Tool arguments must be a JSON object.")
    return name, args


def summarize(record: dict[str, Any]) -> str:
    """One JSON line the model can quote."""
    return json.dumps(record, default=str)
