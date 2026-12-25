# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Private MCP tool dashboard: manage and watch the use-case-5 scenario.

Run it in the cluster with scripts/deploy-dashboard.ps1 (namespace private-mcp),
or locally with ``python server.py`` (http://localhost:8092). Standard library
only; it uses a managed identity (workload identity) in the cluster and your
Azure CLI sign-in locally.

- Shows the order-assistant agent, its active configuration, versions,
  sessions and sandbox pods, and an architecture diagram.
- Applies a configuration: the Agent Governance Toolkit modes (agent
  environment variables, so a new agent version) and the egress allow-list
  (the RAI policy's rules and mode; a new version only to attach or detach it).
  Then deletes the sessions so the next request starts a fresh sandbox.
- Runs the scenario matrix and keeps a request log with the layer that decided.
- Shows AGT and egress decisions from Application Insights.
"""

import argparse
import json
import mimetypes
import os
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from azure_client import AzureClient, AzureError, Settings, workload_identity_configured
from scenarios import (SCENARIOS, SCENARIOS_BY_ID, config_from, egress_rules, expected_verdict, needs_new_version,
                       new_definition, parse_response, validate_config)

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RETRY_FRESH_SESSION = (400, 404, 409, 410)


class Dashboard:
    def __init__(self, client: AzureClient):
        self.client = client
        self.history: list[dict] = []
        self.sessions: dict[str, str] = {}
        self.lock = threading.Lock()
        self.invoke_lock = threading.Lock()

    # State -----------------------------------------------------------------------------------
    def _egress(self) -> dict:
        return ((self.client.get_policy().get("properties") or {}).get("egressPolicy")) or {}

    def current(self) -> tuple[dict, dict, dict]:
        agent = self.client.get_agent()
        latest = (agent.get("versions") or {}).get("latest") or {}
        egress = self._egress()
        return latest, config_from(latest, egress), egress

    def state(self) -> dict:
        latest, config, egress = self.current()
        versions = [{"version": v.get("version"), "status": v.get("status"), "created_at": v.get("created_at"),
                     "config": config_from(v, egress), "description": v.get("description")}
                    for v in self.client.list_versions()[:12]]
        sessions = [{"id": s.get("agent_session_id") or s.get("id"), "status": s.get("status"),
                     "version": (s.get("version_indicator") or {}).get("agent_version") or s.get("agent_version"),
                     "created_at": s.get("created_at")} for s in self.client.list_sessions()]
        try:
            cluster = self.client.cluster_state()
        except AzureError as exc:
            cluster = {"error": str(exc)}
        return {
            "agent": {"name": self.client.s.agent_name, "version": latest.get("version"),
                      "status": latest.get("status")},
            "config": config,
            "egress_policy": {"name": self.client.s.policy_id.split("/")[-1], "mode": egress.get("mode"),
                              "default_action": egress.get("defaultAction"),
                              "rules": [{"name": r.get("name"), "host": (r.get("match") or {}).get("host"),
                                         "path": (r.get("match") or {}).get("path"),
                                         "action": (r.get("action") or {}).get("actionType")}
                                        for r in egress.get("rules") or []]},
            "tool_host": self.client.s.tool_host,
            "versions": versions,
            "sessions": sessions,
            "pods": self.client.sandbox_pods(),
            "cluster": cluster,
            "scenarios": [s.as_dict(config) for s in SCENARIOS],
            "runtime_host": "in-cluster" if workload_identity_configured() else "local",
            "history": self.history[-50:][::-1],
        }

    # Configuration --------------------------------------------------------------------------------
    def apply(self, requested: dict) -> dict:
        wanted = validate_config(requested)
        latest, current, egress = self.current()
        steps = []
        if wanted == current:
            return {"changed": False, "version": latest.get("version"), "steps": ["No change"]}

        # The egress allow-list lives in the RAI policy. 'Off' only detaches it; the rules stay as they are.
        if wanted["egress_mode"] != "Off":
            rules = egress_rules(self.client.s.model_host, self.client.s.tool_host, wanted["tool_rule"],
                                 wanted["model_rule"])
            if egress.get("mode") != wanted["egress_mode"] or egress.get("rules") != rules:
                self.client.set_egress(wanted["egress_mode"], rules)
                steps.append(f"RAI policy: egress {wanted['egress_mode']}, tool {wanted['tool_rule']}, "
                             f"model rule {wanted['model_rule']} (no new version needed)")

        version = latest.get("version")
        if needs_new_version(current, wanted):
            definition = new_definition(latest.get("definition") or {}, wanted, self.client.s.policy_id)
            metadata = {k: v for k, v in (latest.get("metadata") or {}).items() if isinstance(v, str)}
            metadata["dashboard_config"] = json.dumps(wanted)
            description = (f"Dashboard: AGT {wanted['governance_mode']}/{wanted['approval_mode']}, "
                           f"egress {'attached' if wanted['egress_mode'] != 'Off' else 'detached'}")
            created = self.client.create_version(definition, description, metadata)
            version = created.get("version")
            steps.append(f"Created agent version {version}: {description}")
        deleted = self.reset_sessions()
        steps.append(f"Deleted {deleted} session(s): the next request starts a sandbox with the new configuration")
        return {"changed": True, "version": version, "steps": steps, "config": wanted}
    def reset_sessions(self) -> int:
        count = 0
        for session in self.client.list_sessions():
            sid = session.get("agent_session_id") or session.get("id")
            if sid and self.client.delete_session(sid) < 300:
                count += 1
        with self.lock:
            self.sessions.clear()
        return count

    # Requests ---------------------------------------------------------------------------------------
    def run(self, scenario_id: str | None = None, prompt: str | None = None) -> dict:
        scenario = SCENARIOS_BY_ID.get(scenario_id) if scenario_id else None
        if scenario_id and not scenario:
            raise ValueError(f"Unknown scenario {scenario_id!r}")
        message = scenario.message if scenario else (prompt or "").strip()
        if not message:
            raise ValueError("Send a scenario or a prompt.")

        with self.invoke_lock:
            latest, config, _ = self.current()
            version = latest.get("version")
            session = self.sessions.get(version)
            started = time.monotonic()
            status, payload, headers = self.client.invoke(message, session)
            if session and status in RETRY_FRESH_SESSION:
                status, payload, headers = self.client.invoke(message, None)
            elapsed = round((time.monotonic() - started) * 1000)
            new_session = payload.get("agent_session_id") or headers.get("x-agent-session-id")
            if new_session:
                self.sessions[version] = new_session

        if status >= 400:
            message_text = (payload.get("error") or {}).get("message") or json.dumps(payload)[:500]
            parsed = {"verdict": "error", "decided_by": "Error", "records": [], "answer": message_text,
                      "path": "direct"}
        else:
            parsed = parse_response(payload)
        expected = expected_verdict(scenario.id, config) if scenario else None
        entry = {
            "id": uuid.uuid4().hex[:8],
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "scenario": scenario.id if scenario else None,
            "title": scenario.title if scenario else "Custom prompt",
            "message": message,
            "version": version,
            "config": config,
            "http_status": status,
            "elapsed_ms": elapsed,
            "session": new_session or session,
            "expected": expected,
            "passed": (parsed["verdict"] == expected) if expected else None,
            "cold_start": headers.get("x-ms-debug-latency-session-start-type"),
            **parsed,
        }
        with self.lock:
            self.history.append(entry)
        return entry


class Handler(BaseHTTPRequestHandler):
    dashboard: Dashboard = None  # set in main()

    def log_message(self, fmt, *args):
        if "/api/" in (self.path or "") and not self.path.startswith("/api/state"):
            super().log_message(fmt, *args)

    def _send(self, status: int, body, content_type="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"{}") if length else {}

    def _api(self, fn, *args):
        try:
            self._send(200, fn(*args))
        except ValueError as exc:
            self._send(400, {"error": str(exc)})
        except AzureError as exc:
            self._send(502, {"error": str(exc), "detail": (exc.body or "")[:1000]})
        except Exception as exc:  # surface unexpected errors to the UI instead of a blank page
            traceback.print_exc()
            self._send(500, {"error": f"{type(exc).__name__}: {exc}"})

    def do_GET(self):
        url = urlsplit(self.path)
        d = self.dashboard
        if url.path == "/healthz":
            return self._send(200, {"status": "ok"})
        if url.path == "/api/state":
            return self._api(d.state)
        if url.path == "/api/decisions":
            minutes = int((parse_qs(url.query).get("minutes") or ["60"])[0])
            return self._api(d.client.decisions, minutes)
        if url.path == "/api/history":
            return self._api(lambda: d.history[::-1])
        path = "index.html" if url.path in ("/", "") else url.path.lstrip("/")
        full = os.path.normpath(os.path.join(STATIC_DIR, path))
        if not full.startswith(STATIC_DIR) or not os.path.isfile(full):
            return self._send(404, {"error": "not found"})
        with open(full, "rb") as fh:
            self._send(200, fh.read(), mimetypes.guess_type(full)[0] or "application/octet-stream")

    def do_POST(self):
        url = urlsplit(self.path)
        d = self.dashboard
        try:
            body = self._json_body()
        except ValueError:
            return self._send(400, {"error": "Invalid JSON"})
        if url.path == "/api/config":
            return self._api(d.apply, body)
        if url.path == "/api/run":
            return self._api(d.run, body.get("scenario"), body.get("prompt"))
        if url.path == "/api/sessions/reset":
            return self._api(lambda: {"deleted": d.reset_sessions()})
        if url.path == "/api/history/clear":
            return self._api(lambda: (d.history.clear(), {"cleared": True})[1])
        self._send(404, {"error": "not found"})


def main():
    parser = argparse.ArgumentParser(description="Private MCP tool dashboard")
    parser.add_argument("--port", type=int, default=int(os.getenv("DASHBOARD_PORT", "8092")))
    parser.add_argument("--host", default=os.getenv("DASHBOARD_HOST", "127.0.0.1"))
    parser.add_argument("--project-dir", default=PROJECT_DIR)
    args = parser.parse_args()

    settings = Settings.from_env() or Settings.from_azd(args.project_dir)
    Handler.dashboard = Dashboard(AzureClient(settings))
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    where = "in-cluster (workload identity)" if workload_identity_configured() else "local (Azure CLI sign-in)"
    print(f"Private MCP tool dashboard for {settings.agent_name}, {where}: http://{args.host}:{args.port}",
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
