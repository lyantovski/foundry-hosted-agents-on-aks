# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Azure, Foundry and Kubernetes calls for the private MCP tool dashboard (use case 5).

Standard library only. It calls the Foundry data plane (agent versions,
sessions, Responses), Azure Resource Manager (the RAI policy and the AKS
cluster), Application Insights (decisions) and Kubernetes (sandbox pods).

It runs in two places:

- Locally: tokens from the signed-in Azure CLI (``az login``), settings from
  the azd environment, pods through ``kubectl``. It acts with your permissions.
- In the cluster (``k8s/dashboard.yaml``): tokens from AKS workload identity
  (the projected service account token exchanged for an Entra ID token),
  settings from environment variables, pods from the Kubernetes API with the
  pod's service account. It acts with its managed identity's permissions.
"""

import json
import os
import shutil
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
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


def workload_identity_configured(env=os.environ) -> bool:
    """True when the AKS workload identity webhook injected its variables into this pod."""
    return all(env.get(k) for k in ("AZURE_FEDERATED_TOKEN_FILE", "AZURE_CLIENT_ID", "AZURE_TENANT_ID"))


class TokenCache:
    def __init__(self, env=os.environ):
        self._tokens: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()
        self._env = env

    def get(self, resource: str) -> str:
        with self._lock:
            token, expires = self._tokens.get(resource, ("", 0.0))
            if token and expires - time.time() > 300:
                return token
            if workload_identity_configured(self._env):
                token, expires_at = self._workload_identity_token(resource)
            else:
                data = json.loads(_run([_AZ, "account", "get-access-token", "--resource", resource, "-o", "json"]))
                token, expires_at = data["accessToken"], float(data.get("expires_on") or time.time() + 1800)
            self._tokens[resource] = (token, expires_at)
            return token

    def _workload_identity_token(self, resource: str) -> tuple[str, float]:
        """Exchange the projected service account token for an Entra ID token (client credentials flow)."""
        env = self._env
        with open(env["AZURE_FEDERATED_TOKEN_FILE"], encoding="utf-8") as fh:
            assertion = fh.read().strip()
        authority = (env.get("AZURE_AUTHORITY_HOST") or "https://login.microsoftonline.com/").rstrip("/")
        form = urllib.parse.urlencode({
            "client_id": env["AZURE_CLIENT_ID"],
            "grant_type": "client_credentials",
            "scope": f"{resource.rstrip('/')}/.default",
            "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
            "client_assertion": assertion,
        }).encode()
        req = urllib.request.Request(f"{authority}/{env['AZURE_TENANT_ID']}/oauth2/v2.0/token", data=form,
                                     method="POST")
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            raise AzureError(f"Workload identity token for {resource} failed: HTTP {exc.code}", exc.code,
                             exc.read().decode(errors="replace")) from None
        return data["access_token"], time.time() + float(data.get("expires_in") or 3600)


@dataclass
class Settings:
    project_endpoint: str
    agent_name: str
    policy_id: str
    app_insights_id: str
    aks_id: str
    tool_host: str
    model_host: str

    @classmethod
    def _build(cls, values: dict, agent_name: str) -> "Settings":
        endpoint = values["FOUNDRY_PROJECT_ENDPOINT"].rstrip("/")
        return cls(endpoint, agent_name, values["MCP_RAI_POLICY_ID"], values.get("APPLICATIONINSIGHTS_RESOURCE_ID", ""),
                   values.get("AKS_RESOURCE_ID", ""), values["MCP_TOOL_HOST"], urllib.parse.urlsplit(endpoint).hostname)

    @classmethod
    def from_env(cls, env=os.environ) -> "Settings | None":
        """Settings from environment variables (the in-cluster ConfigMap); None if they aren't set."""
        if not all(env.get(k) for k in ("FOUNDRY_PROJECT_ENDPOINT", "MCP_RAI_POLICY_ID", "MCP_TOOL_HOST")):
            return None
        return cls._build(env, env.get("DASHBOARD_AGENT_NAME") or "order-assistant")

    @classmethod
    def from_azd(cls, project_dir: str, agent_name: str = "order-assistant") -> "Settings":
        out = _run([shutil.which("azd") or "azd", "env", "get-values", "--cwd", project_dir])
        values = {}
        for line in out.splitlines():
            if "=" in line:
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip().strip('"')
        missing = [k for k in ("FOUNDRY_PROJECT_ENDPOINT", "MCP_RAI_POLICY_ID", "MCP_TOOL_HOST") if not values.get(k)]
        if missing:
            raise AzureError(f"The azd environment has no {', '.join(missing)}. Run scripts/init-env.ps1, "
                             "provision-private-tool.ps1 and set-egress-policy.ps1 first.")
        return cls._build(values, agent_name)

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

    def set_egress(self, mode: str, rules: list[dict]) -> dict:
        """Write the egress allow-list (default action Deny) into the RAI policy, keeping its content filters."""
        props = self.get_policy().get("properties") or {}
        body = {"properties": {
            "basePolicyName": props.get("basePolicyName", "Microsoft.DefaultV2"),
            "mode": props.get("mode", "Blocking"),
            "contentFilters": props.get("contentFilters") or [],
            "egressPolicy": {"mode": mode, "defaultAction": "Deny", "rules": rules},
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
            "| extend detail = tostring(act['order_number']) "
            "| extend tool = tostring(d['governance.action_type']) "
            "| where (layer == 'governance' and tool in ('get_order_details', 'list_orders', 'cancel_order', "
            "'delete_order')) or (layer == 'egress' and tostring(d.matchedRule) != 'foundry-token-injection' "
            "and not(tostring(d.matchedRule) startswith 'telemetry-') "
            f"and tostring(d['gen_ai.agent.name']) in ('', '{self.s.agent_name}')) "
            "| project timestamp, layer, name, "
            "decision = iff(layer == 'governance', tostring(d['governance.decision']), tostring(d.effectiveDecision)), "
            "rule = iff(layer == 'governance', tostring(d['governance.rule']), tostring(d.matchedRule)), "
            "mode = iff(layer == 'governance', tostring(d['governance.mode']), tostring(d.enforcement)), "
            "target = iff(layer == 'governance', "
            "strcat(tool, iff(isempty(detail), '', strcat(' #', detail))), "
            "strcat(tostring(d.method), ' ', host, tostring(d.path))), operation_Id "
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
            if os.path.exists(os.path.join(SERVICE_ACCOUNT_DIR, "token")) and os.getenv("KUBERNETES_SERVICE_HOST"):
                items = _in_cluster_pods(SANDBOX_SELECTOR)
            else:
                out = _run([_KUBECTL, "get", "pods", "-A", "-l", SANDBOX_SELECTOR, "-o", "json",
                            "--request-timeout=15s"], timeout=30)
                items = json.loads(out).get("items", [])
        except (AzureError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
            return [{"error": str(exc)[:300]}]
        return sandbox_pods_for(items, self.s.agent_name)


SANDBOX_SELECTOR = "app.kubernetes.io/component=sandbox"
SERVICE_ACCOUNT_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"


def _in_cluster_pods(selector: str) -> list[dict]:
    """List pods in all namespaces with the pod's own service account (needs a pods list ClusterRole)."""
    with open(os.path.join(SERVICE_ACCOUNT_DIR, "token"), encoding="utf-8") as fh:
        token = fh.read().strip()
    host = os.environ["KUBERNETES_SERVICE_HOST"]
    port = os.getenv("KUBERNETES_SERVICE_PORT", "443")
    host = f"[{host}]" if ":" in host else host
    url = f"https://{host}:{port}/api/v1/pods?labelSelector={urllib.parse.quote(selector)}"
    req = urllib.request.Request(url)
    req.add_header("Authorization", f"Bearer {token}")
    context = ssl.create_default_context(cafile=os.path.join(SERVICE_ACCOUNT_DIR, "ca.crt"))
    try:
        with urllib.request.urlopen(req, timeout=15, context=context) as resp:
            return json.loads(resp.read().decode()).get("items", [])
    except urllib.error.HTTPError as exc:
        raise AzureError(f"Kubernetes API returned HTTP {exc.code}", exc.code,
                         exc.read().decode(errors="replace")) from None


def sandbox_pods_for(items: list[dict], agent_name: str) -> list[dict]:
    """The sandbox pods Foundry created for one agent, from a Kubernetes pod list."""
    pods = []
    for item in items:
        meta = item.get("metadata", {})
        try:
            labels = json.loads((meta.get("annotations") or {}).get("agents.ai.azure.com/labels", "{}"))
        except ValueError:
            labels = {}
        if labels.get("agent_name") != agent_name:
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
