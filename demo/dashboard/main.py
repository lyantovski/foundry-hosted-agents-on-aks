# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Demo dashboard for Foundry hosted agents running on a BYO AKS cluster."""

import asyncio
import hashlib
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from clients import AzureClients, KubeClient, Settings, TtlCache
from parsing import project_portal_url, summarize_agent, summarize_node_pools, summarize_response

logger = logging.getLogger("dashboard")
STATIC_DIR = Path(__file__).parent / "static"
load_dotenv(Path(__file__).parent / ".env")


class State:
    settings: Settings
    azure: AzureClients
    kube: KubeClient | None = None
    kube_error: str | None = None
    cache = TtlCache(ttl_seconds=8)


state = State()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    state.settings = Settings.from_env()
    state.azure = AzureClients(state.settings)
    try:
        state.kube = KubeClient(state.settings)
    except Exception as exc:  # noqa: BLE001 - the dashboard still works without Kubernetes access
        state.kube_error = f"Kubernetes access unavailable: {exc}"
        logger.warning(state.kube_error)
    yield
    await state.azure.close()


app = FastAPI(title="Travel Concierge on BYO AKS", lifespan=lifespan)


def _error(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code} from {exc.request.url.host}: {exc.response.text[:300]}"
    return f"{type(exc).__name__}: {exc}"


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


@app.get("/api/config")
async def config():
    s = state.settings
    return {
        "project_endpoint": s.project_endpoint,
        "project": s.project_name,
        "account": s.account_name,
        "subscription_id": s.subscription_id,
        "resource_group": s.resource_group,
        "location": s.location,
        "cluster": s.cluster_name,
        "kube_mode": state.kube.mode if state.kube else None,
        "kube_error": state.kube_error,
        "portal_project_url": project_portal_url(s.subscription_id, s.resource_group, s.account_name, s.project_name),
        "aks_portal_url": (
            f"https://portal.azure.com/#@/resource/subscriptions/{s.subscription_id}/resourceGroups/"
            f"{s.cluster_resource_group}/providers/Microsoft.ContainerService/managedClusters/{s.cluster_name}/overview"
            if s.cluster_name else None
        ),
    }


async def _load_agents():
    s = state.settings
    agents = await state.azure.list_agents()

    async def sessions_for(name):
        try:
            return await state.azure.list_sessions(name)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Listing sessions for %s failed: %s", name, exc)
            return []

    sessions = await asyncio.gather(*(sessions_for(a.get("name")) for a in agents))
    summaries = [
        summarize_agent(agent, agent_sessions, project_endpoint=s.project_endpoint,
                        subscription_id=s.subscription_id, resource_group=s.resource_group,
                        account=s.account_name, project=s.project_name)
        for agent, agent_sessions in zip(agents, sessions)
    ]
    order = {"orchestrator": 0, "specialist": 1, "agent": 2}
    summaries.sort(key=lambda a: (not a["is_demo"], order.get(a["role"], 3), a["name"]))
    return summaries


@app.get("/api/agents")
async def agents(fresh: bool = False):
    if fresh:
        state.cache.drop("agents")
    try:
        return {"agents": await state.cache.get("agents", _load_agents), "fetched_at": time.time()}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=_error(exc)) from exc


async def _load_cluster():
    result = {"azure": None, "azure_error": None, "kubernetes": None, "kubernetes_error": state.kube_error}
    if state.settings.cluster_name and state.settings.subscription_id:
        try:
            cluster = await state.azure.get_cluster()
            props = cluster.get("properties") or {}
            result["azure"] = {
                "name": cluster.get("name"),
                "location": cluster.get("location"),
                "kubernetes_version": props.get("currentKubernetesVersion") or props.get("kubernetesVersion"),
                "provisioning_state": props.get("provisioningState"),
                "power_state": (props.get("powerState") or {}).get("code"),
                "network_plugin": (props.get("networkProfile") or {}).get("networkPlugin"),
                "network_plugin_mode": (props.get("networkProfile") or {}).get("networkPluginMode"),
                "network_policy": (props.get("networkProfile") or {}).get("networkPolicy"),
                "oidc_issuer": (props.get("oidcIssuerProfile") or {}).get("enabled"),
                "workload_identity": ((props.get("securityProfile") or {}).get("workloadIdentity") or {}).get("enabled"),
                "sku": (cluster.get("sku") or {}).get("tier"),
                "node_pools": summarize_node_pools(cluster),
            }
        except Exception as exc:  # noqa: BLE001
            result["azure_error"] = _error(exc)
    if state.kube:
        try:
            result["kubernetes"] = await state.kube.snapshot()
        except Exception as exc:  # noqa: BLE001
            result["kubernetes_error"] = _error(exc)
    return result


@app.get("/api/cluster")
async def cluster(fresh: bool = False):
    if fresh:
        state.cache.drop("cluster")
    return {**await state.cache.get("cluster", _load_cluster), "fetched_at": time.time()}


class ChatRequest(BaseModel):
    agent: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=8000)
    session_id: str | None = Field(default=None, max_length=256)
    previous_response_id: str | None = Field(default=None, max_length=256)


@app.post("/api/chat")
async def chat(request: ChatRequest):
    body = {"input": request.message}
    if request.session_id:
        body["agent_session_id"] = request.session_id
    if request.previous_response_id:
        body["previous_response_id"] = request.previous_response_id
    started = time.perf_counter()
    try:
        response = await state.azure.invoke(request.agent, body)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=504, detail=_error(exc)) from exc
    elapsed_ms = round((time.perf_counter() - started) * 1000)
    if response.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail={
                "message": f"The agent returned HTTP {response.status_code}.",
                "body": response.text[:2000],
                "request_id": response.headers.get("apim-request-id") or response.headers.get("x-request-id"),
                "elapsed_ms": elapsed_ms,
            },
        )
    return {**summarize_response(response.json(), dict(response.headers)), "elapsed_ms": elapsed_ms}


@app.post("/api/demo/reset-sessions")
async def reset_demo_sessions():
    """Delete every session of the demo agents to free their sandbox pods.

    Foundry suspends idle sessions automatically only when its snapshot
    storage is reachable, so a demo cluster can otherwise fill up.
    """
    try:
        demo_agents = [a["name"] for a in await _load_agents() if a["is_demo"]]
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=_error(exc)) from exc
    deleted, errors = 0, []
    for name in demo_agents:
        try:
            sessions = await state.azure.list_sessions(name)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}: {_error(exc)}")
            continue
        for session in sessions:
            if session.get("status") == "deleting":
                continue
            try:
                await state.azure.delete_session(name, session["agent_session_id"])
                deleted += 1
            except Exception as exc:  # noqa: BLE001 - keep deleting the other sessions
                errors.append(f"{name} {session['agent_session_id'][:12]}: {_error(exc)}")
    state.cache.clear()
    return {"deleted": deleted, "agents": demo_agents, "errors": errors}


def _asset_version() -> str:
    """Content hash of the static assets, so every deploy gets new asset URLs."""
    digest = hashlib.sha256()
    for name in ("styles.css", "app.js"):
        digest.update((STATIC_DIR / name).read_bytes())
    return digest.hexdigest()[:12]


ASSET_VERSION = _asset_version()
INDEX_HTML = (
    (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    .replace("/static/styles.css", f"/static/styles.css?v={ASSET_VERSION}")
    .replace("/static/app.js", f"/static/app.js?v={ASSET_VERSION}")
)


@app.middleware("http")
async def revalidate_ui(request: Request, call_next):
    # Make browsers check for a new page and assets on every load.
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/")
async def index():
    return HTMLResponse(INDEX_HTML)


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
