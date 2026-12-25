# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""A private MCP tool server: fictional order data that only this server knows.

It runs on Azure Functions Flex Consumption as a self-hosted MCP server
(stateless streamable HTTP at /mcp, behind the Functions custom handler). The
function app is reachable only through its private endpoint in the tools
virtual network, so a correct answer proves the agent reached it over the
private network.
"""

import os
import time

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette

ORDERS = {
    "42": {"items": 3, "status": "shipped on 2026-12-16", "delivery": "expected 2026-12-19",
           "reference": "PELICAN-4410"},
    "43": {"items": 1, "status": "waiting for payment", "delivery": "not scheduled", "reference": "HERON-2207"},
    "44": {"items": 5, "status": "delivered on 2026-12-12", "delivery": "signed for by the customer",
           "reference": "OSPREY-9031"},
}

# Changes (cancel, delete) are kept in memory and undone after RESET_SECONDS, so the demo stays repeatable. They're
# per instance: a new function instance starts with the original data.
RESET_SECONDS = int(os.environ.get("DEMO_RESET_SECONDS", "600"))
_CHANGES: dict[str, tuple[str, str, float]] = {}  # order -> (kind, detail, time)

mcp = MCPServer("private-order-tools")


def _key(order_number: str) -> str:
    return str(order_number).strip().lstrip("#")


def _change(order: str) -> tuple[str, str] | None:
    change = _CHANGES.get(order)
    if change and time.time() - change[2] > RESET_SECONDS:
        del _CHANGES[order]
        return None
    return change[:2] if change else None


def order_details(order_number: str) -> str:
    key = _key(order_number)
    order = ORDERS.get(key)
    change = _change(key)
    if order is None or (change and change[0] == "deleted"):
        return f"Order {key} does not exist."
    status = f"cancelled ({change[1]})" if change and change[0] == "cancelled" else order["status"]
    return (f"Order {key}: {order['items']} item(s), {status}, delivery {order['delivery']}, "
            f"reference code {order['reference']}. Source: private order service (private endpoint).")


def cancel(order_number: str, reason: str = "") -> str:
    key = _key(order_number)
    change = _change(key)
    if key not in ORDERS or (change and change[0] == "deleted"):
        return f"Order {key} does not exist."
    if change and change[0] == "cancelled":
        return f"Order {key} is already cancelled."
    _CHANGES[key] = ("cancelled", reason or "no reason given", time.time())
    return f"Order {key} cancelled. Reason: {reason or 'no reason given'}."


def delete(order_number: str) -> str:
    key = _key(order_number)
    change = _change(key)
    if key not in ORDERS or (change and change[0] == "deleted"):
        return f"Order {key} does not exist."
    _CHANGES[key] = ("deleted", "", time.time())
    return f"Order {key} and its history were permanently deleted."


@mcp.tool()
def get_order_details(order_number: str) -> str:
    """Return the status, contents and reference code of an order, given its number."""
    return order_details(order_number)


@mcp.tool()
def list_orders() -> str:
    """List the order numbers this service knows."""
    known = [key for key in sorted(ORDERS) if (_change(key) or ("",))[0] != "deleted"]
    return "Known orders: " + ", ".join(known)


@mcp.tool()
def cancel_order(order_number: str, reason: str = "") -> str:
    """Cancel an order. The order is kept, with status cancelled."""
    return cancel(order_number, reason)


@mcp.tool()
def delete_order(order_number: str) -> str:
    """Permanently delete an order and its history. This can't be undone."""
    return delete(order_number)


def allowed_hosts() -> list[str]:
    """Behind the Functions host the Host header is the app's own name; the SDK's default accepts only localhost."""
    hosts = ["127.0.0.1:*", "localhost:*"]
    if os.environ.get("WEBSITE_HOSTNAME"):
        hosts.append(os.environ["WEBSITE_HOSTNAME"])
    return hosts


def http_app() -> Starlette:
    return mcp.streamable_http_app(
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                                     allowed_hosts=allowed_hosts()),
    )


if __name__ == "__main__":
    uvicorn.run(http_app(), host="127.0.0.1", port=int(os.environ.get("FUNCTIONS_CUSTOMHANDLER_PORT", "8000")))
