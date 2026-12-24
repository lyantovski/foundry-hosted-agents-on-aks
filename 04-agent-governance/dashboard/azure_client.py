# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Azure, Foundry and Kubernetes calls for the governance dashboard.

Standard library only. Tokens come from the signed-in Azure CLI (``az login``),
so the dashboard acts with your own permissions: Foundry data plane (agent
versions, sessions, Responses), Azure Resource Manager (the RAI policy and the
AKS cluster), Application Insights (decisions) and kubectl (sandbox pods).
"""

import json
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

FOUNDRY_RESOURCE = "https://ai.azure.com"
ARM_RESOURCE = "https://management.azure.com"
APPINSIGHTS_RESOURCE = "https://api.applicationinsights.io"
RAI_API_VERSION = "2026-09-01"
_AZ = shutil.which("az") or shutil.which("az.cmd") or "az"
_KUBECTL = shutil.which("kubectl") or "kubectl"


class AzureError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, body: str = ""):
        super().__init__(message)
        self.status = status
        self.body = body


def _run(args: list[str], timeout: int = 90) -> str:
    proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise AzureError(f"{' '.join(args[:3])} failed: {proc.stderr.strip()[:500]}")
    return proc.stdout


class TokenCache:
    def __init__(self):
        self._tokens: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()

    def get(self, resource: str) -> str:
        with self._lock:
            token, expires = self._tokens.get(resource, ("", 0.0))
            if token and expires - time.time() > 300:
                return token
            out = _run([_AZ, "account", "get-access-token", "--resource", resource, "-o", "json"])
            data = json.loads(out)
            expires_at = float(data.get("expires_on") or time.time() + 1800)
            self._tokens[resource] = (data["accessToken"], expires_at)
            return data["accessToken"]


@dataclass
class Settings:
    project_endpoint: str
    agent_name: str
    policy_id: str
    app_insights_id: str
    aks_id: str

    @classmethod
    def from_azd(cls, project_dir: str, agent_name: str = "governed-ops") -> "Settings":
        out = _run([shutil.which("azd") or "azd", "env", "get-values", "--cwd", project_dir])
        values = {}
        for line in out.splitlines():
            if "=" in line:
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip().strip('"')
        missing = [k for k in ("FOUNDRY_PROJECT_ENDPOINT", "GOV_RAI_POLICY_ID") if not values.get(k)]
        if missing:
            raise AzureError(f"The azd environment has no {', '.join(missing)}. Run scripts/init-env.ps1 and "
                             "scripts/set-egress-policy.ps1 first.")
        return cls(values["FOUNDRY_PROJECT_ENDPOINT"].rstrip("/"), agent_name, values["GOV_RAI_POLICY_ID"],
                   values.get("APPLICATIONINSIGHTS_RESOURCE_ID", ""), values.get("AKS_RESOURCE_ID", ""))


class AzureClient:
    def __init__(self, settings: Settings, tokens: TokenCache | None = None):
        self.s = settings
        self.tokens = tokens or TokenCache()

    def _request(self, method: str, url: str, resource: str, body=None, timeout: int = 60):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self.tokens.get(resource)}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode()
                return resp.status, (json.loads(raw) if raw else {}), dict(resp.headers)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode(errors="replace")
            raise AzureError(f"{method} {url.split('?')[0]} returned HTTP {exc.code}", exc.code, raw) from None

    def _foundry(self, method: str, path: str, body=None, timeout: int = 60):
        sep = "&" if "?" in path else "?"
        return self._request(method, f"{self.s.project_endpoint}{path}{sep}api-version=v1", FOUNDRY_RESOURCE,
                             body, timeout)

    # Agent and versions -----------------------------------------------------------------------
    def get_agent(self) -> dict:
        return self._foundry("GET", f"/agents/{self.s.agent_name}")[1]

    def list_versions(self) -> list[dict]:
        data = self._foundry("GET", f"/agents/{self.s.agent_name}/versions")[1]
        versions = data.get("data") or []
        return sorted(versions, key=lambda v: int(v.get("version", 0)), reverse=True)

    def create_version(self, definition: dict, description: str, metadata: dict) -> dict:
        body = {"definition": definition, "description": description, "metadata": metadata}
        return self._foundry("POST", f"/agents/{self.s.agent_name}/versions", body, timeout=120)[1]

    # Sessions and invocation --------------------------------------------------------------------
    def list_sessions(self) -> list[dict]:
        return self._foundry("GET", f"/agents/{self.s.agent_name}/endpoint/sessions")[1].get("data") or []

    def delete_session(self, session_id: str) -> int:
        try:
            return self._foundry("DELETE", f"/agents/{self.s.agent_name}/endpoint/sessions/{session_id}")[0]
        except AzureError as exc:
            return exc.status or 0

    def invoke(self, message: str, session_id: str | None = None) -> tuple[int, dict, dict]:
        body = {"input": message}
        if session_id:
            body["agent_session_id"] = session_id
        try:
            return self._foundry("POST", f"/agents/{self.s.agent_name}/endpoint/protocols/openai/responses", body,
                                 timeout=300)
        except AzureError as exc:
            try:
                payload = json.loads(exc.body) if exc.body else {}
            except ValueError:
                payload = {"error": {"message": exc.body[:500]}}
            return exc.status or 500, payload, {}

    # RAI policy (Azure Resource Manager) -----------------------------------------------------------
    def get_policy(self) -> dict:
        url = f"{ARM_RESOURCE}{self.s.policy_id}?api-version={RAI_API_VERSION}"
        return self._request("GET", url, ARM_RESOURCE)[1]

    def set_egress_mode(self, mode: str) -> dict:
        policy = self.get_policy()
        props = policy.get("properties") or {}
        egress = props.get("egressPolicy") or {}
        if egress.get("mode") == mode:
            return policy
        egress["mode"] = mode
        body = {"properties": {
            "basePolicyName": props.get("basePolicyName", "Microsoft.DefaultV2"),
            "mode": props.get("mode", "Blocking"),
            "contentFilters": props.get("contentFilters") or [],
            "egressPolicy": egress,
        }}
        url = f"{ARM_RESOURCE}{self.s.policy_id}?api-version={RAI_API_VERSION}"
        return self._request("PUT", url, ARM_RESOURCE, body)[1]

    def cluster_state(self) -> dict:
        if not self.s.aks_id:
            return {}
        url = f"{ARM_RESOURCE}{self.s.aks_id}?api-version=2024-09-01"
        props = self._request("GET", url, ARM_RESOURCE)[1].get("properties") or {}
        return {"name": self.s.aks_id.split("/")[-1], "power": (props.get("powerState") or {}).get("code"),
                "kubernetes": props.get("kubernetesVersion"), "provisioning": props.get("provisioningState")}

    # Application Insights and Kubernetes --------------------------------------------------------------
    def decisions(self, minutes: int = 60) -> list[dict]:
        if not self.s.app_insights_id:
            return []
        query = (
            f"dependencies | where timestamp > ago({int(minutes)}m) "
            "| extend d = customDimensions "
            "| extend layer = iff(name startswith 'Governance decision', 'governance', "
            "iff(tostring(d.dependencyType) == 'NetworkEgressDecision', 'egress', '')) "
            "| where layer != '' "
            "| extend host = tostring(d.host) "
            "| extend act = parse_json(tostring(d['governance.action'])) "
            "| extend detail = coalesce(tostring(act['host']), tostring(act['command']), tostring(act['to']), "
            "tostring(act['matched'])) "
            "| where layer == 'governance' or (host !endswith '.azure.com' and host !endswith '.azure.net' "
            "and host !endswith '.windows.net' and host !endswith '.microsoft.com') "
            "| project timestamp, layer, name, "
            "decision = iff(layer == 'governance', tostring(d['governance.decision']), tostring(d.effectiveDecision)), "
            "rule = iff(layer == 'governance', tostring(d['governance.rule']), tostring(d.matchedRule)), "
            "mode = iff(layer == 'governance', tostring(d['governance.mode']), tostring(d.enforcement)), "
            "target = iff(layer == 'governance', "
            "strcat(tostring(d['governance.action_type']), iff(isempty(detail), '', strcat(' ', detail))), "
            "strcat(tostring(d.method), ' ', host)), operation_Id "
            "| order by timestamp desc | take 100"
        )
        url = f"https://api.applicationinsights.io/v1/apps/{self._app_id()}/query"
        data = self._request("POST", url, APPINSIGHTS_RESOURCE, {"query": query, "timespan": f"PT{int(minutes)}M"},
                             timeout=120)[1]
        table = (data.get("tables") or [{}])[0]
        columns = [c["name"] for c in table.get("columns", [])]
        return [dict(zip(columns, row)) for row in table.get("rows", [])]

    def _app_id(self) -> str:
        if not getattr(self, "_cached_app_id", None):
            url = f"{ARM_RESOURCE}{self.s.app_insights_id}?api-version=2020-02-02"
            self._cached_app_id = self._request("GET", url, ARM_RESOURCE)[1]["properties"]["AppId"]
        return self._cached_app_id

    def sandbox_pods(self) -> list[dict]:
        try:
            out = _run([_KUBECTL, "get", "pods", "-A", "-l", "app.kubernetes.io/component=sandbox", "-o", "json",
                        "--request-timeout=15s"], timeout=30)
        except (AzureError, FileNotFoundError, subprocess.TimeoutExpired) as exc:
            return [{"error": str(exc)[:300]}]
        pods = []
        for item in json.loads(out).get("items", []):
            meta = item.get("metadata", {})
            try:
                labels = json.loads((meta.get("annotations") or {}).get("agents.ai.azure.com/labels", "{}"))
            except ValueError:
                labels = {}
            if labels.get("agent_name") != self.s.agent_name:
                continue
            pods.append({
                "name": meta.get("name"), "namespace": meta.get("namespace"),
                "version": labels.get("agent_version"), "session": labels.get("session_id"),
                "phase": (item.get("status") or {}).get("phase"),
                "node": (item.get("spec") or {}).get("nodeName"),
                "runtime": (item.get("spec") or {}).get("runtimeClassName"),
                "started": (item.get("status") or {}).get("startTime"),
            })
        return pods
