# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Outbound HTTP probe used to test Foundry network egress guardrails.

The probe runs inside the hosted-agent sandbox, so its requests go through the
in-cluster foundry-egress-proxy that enforces the agent's RAI policy. It never
follows redirects, so the reported result belongs to the exact host requested.
"""

import os
import ssl
import time
from typing import Annotated, Any
from urllib.parse import urlsplit

import httpx
from agent_framework import tool
from pydantic import Field

DEFAULT_TEST_URLS = (
    "https://fox.com",
    "https://www.fox.com",
    "https://cnn.com",
    "https://www.cnn.com",
    "https://edition.cnn.com",
)

# Response headers worth showing when deciding who answered: the site or the proxy.
_INTERESTING_HEADERS = ("server", "via", "location", "content-type", "x-cache")
_POLICY_HINTS = ("egress", "policy")


def configured_test_urls() -> list[str]:
    configured = os.getenv("EGRESS_TEST_URLS", "")
    urls = [u.strip() for u in configured.split(",") if u.strip()]
    return urls or list(DEFAULT_TEST_URLS)


def normalize_url(url: str) -> str:
    url = url.strip()
    if "://" not in url:
        url = f"https://{url}"
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"Not an http(s) URL: {url!r}")
    return url


def _ssl_verify() -> ssl.SSLContext | bool:
    """Trust the CA bundle the runtime injects for the HTTPS-inspecting egress proxy."""
    bundle = os.getenv("SSL_CERT_FILE") or os.getenv("REQUESTS_CA_BUNDLE")
    if bundle and os.path.exists(bundle):
        return ssl.create_default_context(cafile=bundle)
    return True


def _trace_headers() -> dict[str, str]:
    """W3C trace context for the current span.

    The egress proxy records its decision as a child of this context, so the
    "Network egress decision" spans appear under the tool call in the agent's
    trace instead of as separate, unlinked traces.
    """
    try:
        from opentelemetry.propagate import inject
    except ImportError:
        return {}
    carrier: dict[str, str] = {}
    inject(carrier)
    return carrier


def classify(status_code: int | None, body: str, error: str | None) -> str:
    if error:
        return "error"
    if status_code == 403 and any(hint in body.lower() for hint in _POLICY_HINTS):
        return "blocked_by_egress_policy"
    if status_code == 403:
        return "forbidden"
    return "reachable"


async def probe_url(url: str, client: httpx.AsyncClient | None = None) -> dict[str, Any]:
    """Send one GET request and describe what came back."""
    try:
        url = normalize_url(url)
    except ValueError as exc:
        return {"url": url, "outcome": "error", "error": str(exc)}

    owns_client = client is None
    client = client or httpx.AsyncClient(
        verify=_ssl_verify(),
        follow_redirects=False,
        timeout=httpx.Timeout(15.0),
        headers={"User-Agent": "foundry-egress-probe/1.0"},
    )
    started = time.monotonic()
    status_code, body, headers, error = None, "", {}, None
    try:
        response = await client.get(url, headers=_trace_headers())
        status_code = response.status_code
        body = response.text[:300] if status_code >= 400 else ""
        headers = {k: response.headers[k] for k in _INTERESTING_HEADERS if k in response.headers}
    except httpx.HTTPError as exc:
        error = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
    finally:
        if owns_client:
            await client.aclose()

    result: dict[str, Any] = {
        "url": url,
        "host": urlsplit(url).hostname,
        "outcome": classify(status_code, body, error),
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


@tool(
    name="fetch_url",
    description=(
        "Make one outbound HTTP GET request from this agent's sandbox to a URL and report the "
        "outcome (status code, key headers, error). Redirects are not followed. Use it to test "
        "whether the network egress guardrail allows or blocks a destination."
    ),
)
async def fetch_url(url: Annotated[str, Field(description="An http or https URL, for example https://www.cnn.com")]) -> dict:
    return await probe_url(url)


@tool(
    name="run_egress_test",
    description="Probe the configured list of test URLs (fox.com and cnn.com sites by default) and report each outcome.",
)
async def run_egress_test() -> list[dict]:
    return [await probe_url(url) for url in configured_test_urls()]
