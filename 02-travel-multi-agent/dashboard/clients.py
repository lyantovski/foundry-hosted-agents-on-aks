# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Thin clients for Foundry, Azure Resource Manager and Kubernetes."""

import asyncio
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx
from azure.identity.aio import DefaultAzureCredential

from parsing import pod_agent_info, responses_url

FOUNDRY_SCOPE = "https://ai.azure.com/.default"
ARM_SCOPE = "https://management.azure.com/.default"
AKS_API_VERSION = "2024-09-01"


@dataclass
class Settings:
    project_endpoint: str
    subscription_id: str = ""
    resource_group: str = ""
    account_name: str = ""
    project_name: str = ""
    cluster_name: str = ""
    cluster_resource_group: str = ""
    location: str = ""
    kube_context: str | None = None
    sandbox_namespace_prefix: str = "foundry-"
    extra_namespaces: list[str] = field(default_factory=list)

    @classmethod
    def from_env(cls) -> "Settings":
        endpoint = os.getenv("FOUNDRY_PROJECT_ENDPOINT") or os.getenv("AZURE_AI_PROJECT_ENDPOINT")
        if not endpoint:
            raise RuntimeError("Set FOUNDRY_PROJECT_ENDPOINT to the Foundry project endpoint.")
        cluster_name, cluster_rg = os.getenv("AKS_CLUSTER_NAME", ""), os.getenv("AKS_RESOURCE_GROUP", "")
        aks_id = os.getenv("AKS_RESOURCE_ID", "")
        if aks_id and not cluster_name:
            parts = aks_id.strip("/").split("/")
            lowered = [p.lower() for p in parts]
            cluster_name = parts[lowered.index("managedclusters") + 1]
            cluster_rg = parts[lowered.index("resourcegroups") + 1]
        resource_group = os.getenv("AZURE_RESOURCE_GROUP", "")
        return cls(
            project_endpoint=endpoint.rstrip("/"),
            subscription_id=os.getenv("AZURE_SUBSCRIPTION_ID", ""),
            resource_group=resource_group,
            account_name=os.getenv("AZURE_AI_ACCOUNT_NAME", ""),
            project_name=os.getenv("AZURE_AI_PROJECT_NAME", "") or endpoint.rstrip("/").rsplit("/", 1)[-1],
            cluster_name=cluster_name,
            cluster_resource_group=cluster_rg or resource_group,
            location=os.getenv("AZURE_LOCATION", ""),
            kube_context=os.getenv("KUBE_CONTEXT") or None,
            extra_namespaces=[n for n in os.getenv("DASHBOARD_EXTRA_NAMESPACES", "").split(",") if n],
        )


class TtlCache:
    def __init__(self, ttl_seconds: float):
        self._ttl = ttl_seconds
        self._items: dict[str, tuple[float, Any]] = {}
        self._lock = asyncio.Lock()

    async def get(self, key: str, factory):
        now = time.monotonic()
        hit = self._items.get(key)
        if hit and now - hit[0] < self._ttl:
            return hit[1]
        async with self._lock:
            hit = self._items.get(key)
            if hit and time.monotonic() - hit[0] < self._ttl:
                return hit[1]
            value = await factory()
            self._items[key] = (time.monotonic(), value)
            return value

    def clear(self) -> None:
        self._items.clear()

    def drop(self, key: str) -> None:
        self._items.pop(key, None)


class AzureClients:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.credential = DefaultAzureCredential()
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(30.0))
        self.chat_http = httpx.AsyncClient(timeout=httpx.Timeout(300.0))

    async def close(self):
        await self.http.aclose()
        await self.chat_http.aclose()
        await self.credential.close()

    async def _headers(self, scope: str) -> dict[str, str]:
        token = await self.credential.get_token(scope)
        return {"Authorization": f"Bearer {token.token}"}

    async def _foundry_get(self, path: str) -> dict[str, Any]:
        url = f"{self.settings.project_endpoint}/{path}"
        response = await self.http.get(url, headers=await self._headers(FOUNDRY_SCOPE))
        response.raise_for_status()
        return response.json()

    async def list_agents(self) -> list[dict[str, Any]]:
        agents, after = [], None
        while True:
            query = "api-version=v1&limit=100" + (f"&after={quote(after)}" if after else "")
            page = await self._foundry_get(f"agents?{query}")
            agents.extend(page.get("data") or [])
            if not page.get("has_more") or not page.get("last_id"):
                return agents
            after = page["last_id"]

    async def list_sessions(self, agent_name: str) -> list[dict[str, Any]]:
        page = await self._foundry_get(f"agents/{quote(agent_name, safe='')}/endpoint/sessions?api-version=v1")
        return page.get("data") or []

    async def delete_session(self, agent_name: str, session_id: str) -> None:
        url = (
            f"{self.settings.project_endpoint}/agents/{quote(agent_name, safe='')}"
            f"/endpoint/sessions/{quote(session_id, safe='')}?api-version=v1"
        )
        response = await self.http.delete(url, headers=await self._headers(FOUNDRY_SCOPE))
        if response.status_code != 404:
            response.raise_for_status()

    async def invoke(self, agent_name: str, body: dict[str, Any]) -> httpx.Response:
        return await self.chat_http.post(
            responses_url(self.settings.project_endpoint, agent_name),
            json=body,
            headers=await self._headers(FOUNDRY_SCOPE),
        )

    async def get_cluster(self) -> dict[str, Any]:
        s = self.settings
        url = (
            f"https://management.azure.com/subscriptions/{s.subscription_id}/resourceGroups/"
            f"{s.cluster_resource_group}/providers/Microsoft.ContainerService/managedClusters/"
            f"{s.cluster_name}?api-version={AKS_API_VERSION}"
        )
        response = await self.http.get(url, headers=await self._headers(ARM_SCOPE))
        response.raise_for_status()
        return response.json()


def _age(start: datetime | None) -> int | None:
    if not start:
        return None
    return int((datetime.now(timezone.utc) - start).total_seconds())


class KubeClient:
    """Reads nodes and pods; works in-cluster or with a local kubeconfig."""

    def __init__(self, settings: Settings):
        from kubernetes import client, config

        try:
            config.load_incluster_config()
            self.mode = "in-cluster"
        except config.ConfigException:
            config.load_kube_config(context=settings.kube_context)
            self.mode = "kubeconfig"
        self._core = client.CoreV1Api()
        self._settings = settings

    def _snapshot(self) -> dict[str, Any]:
        nodes = []
        for node in self._core.list_node().items:
            labels = node.metadata.labels or {}
            ready = next((c.status for c in node.status.conditions or [] if c.type == "Ready"), "Unknown")
            nodes.append({
                "name": node.metadata.name,
                "pool": labels.get("agentpool") or labels.get("kubernetes.azure.com/agentpool"),
                "ready": ready == "True",
                "sandbox": labels.get("agents.ai.azure.com/sandbox-node") == "true",
                "kata": labels.get("kubernetes.azure.com/kata-vm-isolation") == "true",
                "vm_size": labels.get("node.kubernetes.io/instance-type"),
                "zone": labels.get("topology.kubernetes.io/zone"),
                "kubelet_version": node.status.node_info.kubelet_version,
                "os_image": node.status.node_info.os_image,
                "cpu": (node.status.allocatable or {}).get("cpu"),
                "memory": (node.status.allocatable or {}).get("memory"),
                "age_seconds": _age(node.metadata.creation_timestamp),
            })

        prefix = self._settings.sandbox_namespace_prefix
        extra = set(self._settings.extra_namespaces)
        pods = []
        for pod in self._core.list_pod_for_all_namespaces().items:
            namespace = pod.metadata.namespace
            if not (namespace.startswith(prefix) or namespace in extra):
                continue
            labels = pod.metadata.labels or {}
            statuses = pod.status.container_statuses or []
            agent = pod_agent_info(pod.metadata.annotations)
            pods.append({
                "name": pod.metadata.name,
                "namespace": namespace,
                "phase": pod.status.phase,
                "ready": bool(statuses) and all(c.ready for c in statuses),
                "restarts": sum(c.restart_count for c in statuses),
                "node": pod.spec.node_name,
                "runtime_class": pod.spec.runtime_class_name,
                "component": labels.get("app.kubernetes.io/component") or labels.get("app.kubernetes.io/name")
                or labels.get("app"),
                "is_sandbox": labels.get("app.kubernetes.io/component") == "sandbox",
                "agent": agent,
                "age_seconds": _age(pod.status.start_time or pod.metadata.creation_timestamp),
            })
        pods.sort(key=lambda p: (not p["is_sandbox"], p["namespace"], p["name"]))
        return {"mode": self.mode, "nodes": nodes, "pods": pods}

    async def snapshot(self) -> dict[str, Any]:
        return await asyncio.to_thread(self._snapshot)
