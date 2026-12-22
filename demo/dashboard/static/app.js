// Copyright (c) Microsoft Corporation. Licensed under the MIT License.
"use strict";

const REFRESH_MS = 15000;
const state = { config: null, agents: [], cluster: null, chat: {}, lastOk: 0 };

const $ = (sel) => document.querySelector(sel);
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const short = (id, n = 10) => (id ? (id.length > n ? `${id.slice(0, n)}…` : id) : "—");

function ago(seconds) {
  if (seconds == null) return "—";
  if (seconds < 60) return `${seconds}s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ${Math.floor((seconds % 3600) / 60)}m`;
  return `${Math.floor(seconds / 86400)}d`;
}
const sinceEpoch = (epoch) => (epoch ? ago(Math.max(0, Math.floor(Date.now() / 1000 - epoch))) + " ago" : "—");

function statusClass(value) {
  const v = String(value || "").toLowerCase();
  if (["active", "running", "enabled", "succeeded", "ready", "true"].includes(v)) return "ok";
  if (["idle", "stopped", "succeeded_idle"].includes(v)) return "idle";
  if (["updating", "pending", "creating", "starting", "provisioning"].includes(v)) return "warn";
  return "bad";
}

// Small, safe Markdown renderer: input is escaped before formatting is applied.
function markdown(text) {
  const lines = esc(text).split(/\r?\n/);
  let html = "", list = null;
  const inline = (s) => s
    .replace(/\*\*(.+?)\*\*/g, "<b>$1</b>")
    .replace(/(^|[^*])\*(?!\s)(.+?)\*(?!\*)/g, "$1<i>$2</i>")
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/&lt;br\s*\/?&gt;/gi, "<br>");
  const close = () => { if (list) { html += `</${list}>`; list = null; } };
  const cells = (row) => row.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
  const isTableRow = (row) => /^\s*\|.*\|\s*$/.test(row);
  const isDivider = (row) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(row);
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i].trimEnd();
    let m;
    if (isTableRow(line) && i + 1 < lines.length && isDivider(lines[i + 1])) {
      close();
      const head = cells(line);
      html += `<div class="table-wrap md-table"><table><tr>${head.map((c) => `<th>${inline(c)}</th>`).join("")}</tr>`;
      i += 2;
      for (; i < lines.length && isTableRow(lines[i]); i++) {
        html += `<tr>${cells(lines[i]).map((c) => `<td>${inline(c)}</td>`).join("")}</tr>`;
      }
      i--;
      html += "</table></div>";
    }
    else if ((m = line.match(/^\s*[-*•]\s+(.*)/))) { if (list !== "ul") { close(); html += "<ul>"; list = "ul"; } html += `<li>${inline(m[1])}</li>`; }
    else if ((m = line.match(/^\s*\d+[.)]\s+(.*)/))) { if (list !== "ol") { close(); html += "<ol>"; list = "ol"; } html += `<li>${inline(m[1])}</li>`; }
    else if ((m = line.match(/^#{1,6}\s+(.*)/))) { close(); html += `<h4>${inline(m[1])}</h4>`; }
    else if (!line.trim()) { close(); }
    else if (/^\s*([-*_])\1{2,}\s*$/.test(line)) { close(); html += "<hr>"; }
    else { close(); html += `<p>${inline(line)}</p>`; }
  }
  close();
  return html;
}

async function api(path, options) {
  const response = await fetch(path, options);
  let body = null;
  try { body = await response.json(); } catch { /* non-JSON error */ }
  if (!response.ok) {
    const detail = body?.detail;
    const message = typeof detail === "string" ? detail : detail?.message || `HTTP ${response.status}`;
    const error = new Error(message);
    error.detail = detail;
    throw error;
  }
  return body;
}

function banner(message, isError = false) {
  const el = $("#banner");
  el.hidden = !message;
  el.className = `banner${isError ? " error" : ""}`;
  el.textContent = message || "";
}

/* ---------- data loading ---------- */

async function loadConfig() {
  state.config = await api("/api/config");
  const c = state.config;
  $("#arch-project").textContent = c.project || "project";
  $("#arch-cluster").textContent = c.cluster || "cluster";
  if (c.portal_project_url) { $("#foundry-link").href = c.portal_project_url; $("#foundry-link").hidden = false; }
  if (c.aks_portal_url) { $("#aks-link").href = c.aks_portal_url; $("#aks-link").hidden = false; }
  $("#arch-dashboard").textContent = c.kube_mode === "in-cluster"
    ? "Running as a pod in your AKS cluster with workload identity"
    : "Running locally with your Azure CLI sign-in";
}

async function refresh(fresh = false) {
  const q = fresh ? "?fresh=true" : "";
  const results = await Promise.allSettled([api(`/api/agents${q}`), api(`/api/cluster${q}`)]);
  const problems = [];
  if (results[0].status === "fulfilled") state.agents = results[0].value.agents;
  else problems.push(`Agents: ${results[0].reason.message}`);
  if (results[1].status === "fulfilled") {
    state.cluster = results[1].value;
    if (state.cluster.azure_error) problems.push(`AKS: ${state.cluster.azure_error}`);
    if (state.cluster.kubernetes_error) problems.push(state.cluster.kubernetes_error);
  } else problems.push(`Cluster: ${results[1].reason.message}`);
  banner(problems.join(" · "), results[0].status === "rejected");
  if (results[0].status === "fulfilled") state.lastOk = Date.now();
  $("#live").classList.toggle("stale", Date.now() - state.lastOk > REFRESH_MS * 2);
  $("#updated").textContent = `Updated ${new Date().toLocaleTimeString()}`;
  render();
}

/* ---------- rendering ---------- */

function sandboxPods() {
  return (state.cluster?.kubernetes?.pods || []).filter((p) => p.is_sandbox);
}

function podsByAgent() {
  const map = {};
  for (const pod of sandboxPods()) {
    const name = pod.agent?.agent_name || "unknown";
    (map[name] ||= []).push(pod);
  }
  return map;
}

function render() {
  renderOverview();
  renderAgents();
  renderCluster();
  renderChatAgents();
}

function renderOverview() {
  const agents = state.agents;
  const demo = agents.filter((a) => a.is_demo);
  const activeSessions = agents.reduce((n, a) => n + (a.sessions.by_status.active || 0), 0);
  const totalSessions = agents.reduce((n, a) => n + a.sessions.total, 0);
  const pods = sandboxPods();
  const runningPods = pods.filter((p) => p.phase === "Running").length;
  const nodes = state.cluster?.kubernetes?.nodes || [];
  const model = demo[0]?.environment?.AZURE_AI_MODEL_DEPLOYMENT_NAME || agents[0]?.environment?.AZURE_AI_MODEL_DEPLOYMENT_NAME || "—";
  $("#arch-model").textContent = model;

  const kpi = (label, value, sub) => `<div class="kpi"><div class="muted small">${esc(label)}</div><div class="value">${esc(value)}</div><div class="sub">${esc(sub)}</div></div>`;
  $("#kpis").innerHTML = [
    kpi("Hosted agents", agents.length, `${demo.length} in the travel demo`),
    kpi("Active sessions", activeSessions, `${totalSessions} sessions in total`),
    kpi("Sandbox pods", state.cluster?.kubernetes ? runningPods : "—", state.cluster?.kubernetes ? `${pods.length} scheduled on AKS` : "Kubernetes view unavailable"),
    kpi("AKS nodes ready", nodes.length ? `${nodes.filter((n) => n.ready).length}/${nodes.length}` : "—", `${nodes.filter((n) => n.sandbox).length} sandbox node(s)`),
    kpi("Model", model, "Foundry model deployment"),
  ].join("");

  const byAgent = podsByAgent();
  $("#arch-agents").innerHTML = (demo.length ? demo : agents).map((a) =>
    `<span class="chip ${a.sessions.by_status.active ? "on" : ""}" title="${esc(a.description)}"><span class="dot"></span>${esc(a.name)} v${esc(a.version)}</span>`).join("") || '<span class="muted small">No agents yet</span>';
  $("#arch-pods").innerHTML = Object.entries(byAgent).map(([name, list]) =>
    `<span class="chip ${list.some((p) => p.phase === "Running") ? "on" : "warn"}"><span class="dot"></span>${esc(name)} × ${list.length}</span>`).join("")
    || `<span class="muted small">${state.cluster?.kubernetes ? "No sandboxes running. Send a message to start one." : "Kubernetes view unavailable"}</span>`;

  const specialists = demo.filter((a) => a.role === "specialist");
  const lead = demo.find((a) => a.role === "orchestrator");
  if (lead) {
    $("#team-lead").innerHTML = `<span class="role-badge orchestrator">Orchestrator</span><strong>${esc(lead.name)}</strong><span class="muted small">${esc(lead.description)}</span>${podChip(byAgent[lead.name], lead.name)}`;
  }
  $("#team-members").innerHTML = specialists.map((a) => `
    <div class="member"><span class="role-badge specialist">Specialist</span><strong>${esc(a.name.replace(/^travel-/, ""))}</strong>
    <span class="muted small">${esc(a.description.split(" - ").slice(1).join(" - ") || a.description)}</span>${podChip(byAgent[a.name], a.name)}</div>`).join("")
    || '<span class="muted small">Deploy the demo agents to see the team.</span>';
}

// Live runtime state from sandbox pods; the Foundry version status only says it's deployed.
// Foundry doesn't relabel a claimed standby (wp-) pod, so pods serving active sessions are
// counted from the agent's active session count, and only the rest are unclaimed standby.
function runtimeState(pods, activeSessions = 0) {
  if (!state.cluster?.kubernetes) return { label: "unknown", cls: "", detail: "Kubernetes view unavailable" };
  const list = pods || [];
  const inUse = Math.min(activeSessions, list.length);
  const standbyCount = list.length - inUse;
  const running = list.filter((p) => p.phase === "Running").length;
  const parts = [];
  if (inUse) parts.push(`${inUse} session pod${inUse === 1 ? "" : "s"}`);
  if (standbyCount) parts.push(`${standbyCount} warm standby`);
  const detail = parts.join(" · ");
  if (inUse) return { label: running ? "running" : "starting", cls: running ? "ok" : "warn", detail };
  if (standbyCount) return { label: running ? "warm" : "warming", cls: running ? "ok" : "warn", detail };
  return { label: "idle", cls: "idle", detail: "No pods · starts on the next message" };
}

function activeSessionsOf(name) {
  return state.agents.find((a) => a.name === name)?.sessions.by_status.active || 0;
}

function podChip(pods, name) {
  if (!state.cluster?.kubernetes) return "";
  const rt = runtimeState(pods, activeSessionsOf(name));
  return `<span class="chip ${rt.cls === "ok" ? "on" : ""}" style="align-self:center" title="${esc(rt.detail)}"><span class="dot"></span>${esc(rt.label)}${rt.label === "idle" ? "" : ` · ${esc(rt.detail)}`}</span>`;
}

function renderAgents() {
  const demoOnly = $("#demo-only").checked;
  const list = state.agents.filter((a) => !demoOnly || a.is_demo);
  const byAgent = podsByAgent();
  $("#agents").innerHTML = list.map((a) => {
    const sessions = Object.entries(a.sessions.by_status).map(([k, v]) => `${v} ${k}`).join(", ") || "none";
    const env = Object.entries(a.environment || {}).map(([k, v]) => `<div class="k mono">${esc(k)}</div><div class="v mono">${esc(v)}</div>`).join("");
    const recent = a.sessions.recent.map((s) => `<tr><td class="mono" title="${esc(s.id)}">${esc(short(s.id, 14))}</td><td><span class="status ${statusClass(s.status)}">${esc(s.status)}</span></td><td>v${esc(s.version)}</td><td>${sinceEpoch(s.last_accessed_at)}</td></tr>`).join("");
    const rt = runtimeState(byAgent[a.name], a.sessions.by_status.active || 0);
    return `
    <div class="card agent-card">
      <div class="title">
        <div><h3>${esc(a.name)}</h3><div class="muted small">${esc(a.description)}</div></div>
        <span class="role-badge ${esc(a.role)}">${esc(a.role)}</span>
      </div>
      <div class="facts">
        <div class="fact"><div class="k">Runtime</div><div class="v"><span class="status ${rt.cls}" title="${esc(rt.detail)}">${esc(rt.label)}</span></div></div>
        <div class="fact"><div class="k">Version</div><div class="v">v${esc(a.version)} · ${sinceEpoch(a.created_at)}</div></div>
        <div class="fact"><div class="k">Deployment</div><div class="v">${esc(a.status)}</div></div>
        <div class="fact"><div class="k">Resources</div><div class="v">${esc(a.cpu)} CPU · ${esc(a.memory)}</div></div>
        <div class="fact"><div class="k">Sessions</div><div class="v">${esc(sessions)}</div></div>
        <div class="fact"><div class="k">Sandbox pods</div><div class="v">${state.cluster?.kubernetes ? esc(rt.label === "idle" ? "0" : rt.detail) : "—"}</div></div>
        <div class="fact"><div class="k">Protocol</div><div class="v">${esc(a.protocols.join(", ") || "—")}</div></div>
      </div>
      <div class="actions">
        <button class="btn small primary" data-chat="${esc(a.name)}">Chat</button>
        ${a.playground_url ? `<a class="btn small" href="${esc(a.playground_url)}" target="_blank" rel="noopener">Open in Foundry ↗</a>` : ""}
      </div>
      <details>
        <summary>Definition, identity and sessions</summary>
        <div class="kv">
          <div class="k">Kind</div><div class="v">${esc(a.kind)}</div>
          <div class="k">Image</div><div class="v mono">${esc(a.image)}</div>
          <div class="k">Agent identity</div><div class="v mono">${esc(a.instance_identity)}</div>
          <div class="k">Blueprint</div><div class="v mono">${esc(a.blueprint)}</div>
          <div class="k">Endpoint</div><div class="v mono">${esc(a.endpoint)}</div>
          <div class="k">Tags</div><div class="v">${a.tags.map((t) => `<span class="chip">${esc(t)}</span>`).join(" ")}</div>
          ${env ? `<div class="section">Environment variables</div>${env}` : ""}
        </div>
        ${recent ? `<div class="label">Recent sessions</div><div class="table-wrap"><table><tr><th>Session</th><th>Status</th><th>Version</th><th>Last used</th></tr>${recent}</table></div>` : ""}
      </details>
    </div>`;
  }).join("") || '<div class="card muted">No agents found in this project.</div>';
}

function renderCluster() {
  const c = state.cluster;
  if (!c) { $("#cluster").innerHTML = '<div class="card muted">Loading…</div>'; return; }
  const az = c.azure;
  const k = c.kubernetes;
  let html = "";
  if (az) {
    html += `<div class="card"><h2>${esc(az.name)} <span class="muted small">· ${esc(az.location)}</span></h2>
      <div class="facts" style="grid-template-columns:repeat(6,1fr)">
        <div class="fact"><div class="k">Kubernetes</div><div class="v">${esc(az.kubernetes_version)}</div></div>
        <div class="fact"><div class="k">State</div><div class="v"><span class="status ${statusClass(az.power_state === "Running" ? "running" : az.power_state)}">${esc(az.power_state)}</span></div></div>
        <div class="fact"><div class="k">Network</div><div class="v">${esc([az.network_plugin, az.network_plugin_mode].filter(Boolean).join(" "))}</div></div>
        <div class="fact"><div class="k">Network policy</div><div class="v">${esc(az.network_policy || "none")}</div></div>
        <div class="fact"><div class="k">Workload identity</div><div class="v">${az.workload_identity ? "Enabled" : "Disabled"}</div></div>
        <div class="fact"><div class="k">Tier</div><div class="v">${esc(az.sku)}</div></div>
      </div>
      <div class="label">Node pools</div>
      <div class="table-wrap"><table><tr><th>Pool</th><th>Mode</th><th>VM size</th><th>Nodes</th><th>OS</th><th>Runtime</th><th>Role</th><th>State</th></tr>
      ${az.node_pools.map((p) => `<tr><td><b>${esc(p.name)}</b></td><td>${esc(p.mode)}</td><td>${esc(p.vm_size)}</td><td>${esc(p.count)}</td><td>${esc(p.os_sku)}</td><td>${esc(p.workload_runtime || "—")}</td><td>${p.sandbox ? '<span class="role-badge specialist">Agent sandboxes</span>' : '<span class="role-badge agent">System</span>'}</td><td><span class="status ${statusClass(p.state === "Running" ? "running" : p.state)}">${esc(p.state)}</span></td></tr>`).join("")}
      </table></div></div>`;
  }
  if (k) {
    const showSystem = $("#show-system").checked;
    const pods = k.pods.filter((p) => showSystem || p.is_sandbox);
    html += `<div class="card"><h2>Nodes</h2><div class="table-wrap"><table><tr><th>Node</th><th>Pool</th><th>Ready</th><th>Isolation</th><th>VM size</th><th>Allocatable</th><th>Kubelet</th><th>Age</th></tr>
      ${k.nodes.map((n) => `<tr><td class="mono">${esc(n.name)}</td><td>${esc(n.pool)}</td><td><span class="status ${n.ready ? "ok" : "bad"}">${n.ready ? "Ready" : "Not ready"}</span></td><td>${n.kata ? "Kata VM" : "Standard"}</td><td>${esc(n.vm_size)}</td><td>${esc(n.cpu)} CPU · ${esc(n.memory)}</td><td>${esc(n.kubelet_version)}</td><td>${ago(n.age_seconds)}</td></tr>`).join("")}
      </table></div></div>
      <div class="card"><h2>${showSystem ? "Foundry pods" : "Agent sandbox pods"} <span class="muted small">· ${pods.length}</span></h2>
      ${pods.length ? `<div class="table-wrap"><table><tr><th>Agent</th><th>Session</th><th>Pod</th><th>Namespace</th><th>Phase</th><th>Runtime</th><th>Node</th><th>Restarts</th><th>Age</th></tr>
      ${pods.map((p) => `<tr><td>${p.agent ? `<b>${esc(p.agent.agent_name)}</b> v${esc(p.agent.agent_version)}` : `<span class="muted">${esc(p.component || "system")}</span>`}</td>
        <td class="mono" title="${esc(p.agent?.session_id)}">${esc(short(p.agent?.session_id, 12))}</td>
        <td class="mono" title="${esc(p.name)}">${esc(short(p.name, 26))}</td><td class="mono">${esc(p.namespace)}</td>
        <td><span class="status ${statusClass(p.phase)}">${esc(p.phase)}</span></td><td>${esc(p.runtime_class || "default")}</td>
        <td class="mono">${esc(p.node)}</td><td>${esc(p.restarts)}</td><td>${ago(p.age_seconds)}</td></tr>`).join("")}
      </table></div>` : '<p class="muted">No agent sandboxes are running. Send a message from the <b>Try it</b> tab and refresh.</p>'}</div>`;
  }
  if (!az && !k) html += '<div class="card muted">Cluster details are unavailable. See the message above.</div>';
  $("#cluster").innerHTML = html;
}

/* ---------- chat ---------- */

function renderChatAgents() {
  const select = $("#chat-agent");
  const current = select.value;
  const agents = state.agents.filter((a) => a.is_demo).concat(state.agents.filter((a) => !a.is_demo));
  const options = agents.map((a) => `<option value="${esc(a.name)}">${esc(a.name)}${a.role === "orchestrator" ? " (orchestrator)" : ""}</option>`).join("");
  if (select.dataset.options !== options) {
    select.innerHTML = options;
    select.dataset.options = options;
    select.value = agents.some((a) => a.name === current) ? current
      : (agents.find((a) => a.role === "orchestrator")?.name || agents[0]?.name || "");
    updateChatInfo();
  }
}

function chatState() {
  const agent = $("#chat-agent").value;
  return (state.chat[agent] ||= { sessionId: null, previousResponseId: null });
}

function updateChatInfo() {
  const agent = state.agents.find((a) => a.name === $("#chat-agent").value);
  $("#chat-agent-info").textContent = agent ? agent.description : "";
  $("#chat-session").textContent = chatState().sessionId || "new";
}

function addMessage(kind, html) {
  const transcript = $("#transcript");
  transcript.querySelector(".empty")?.remove();
  const div = document.createElement("div");
  div.className = `msg ${kind}`;
  div.innerHTML = html;
  transcript.appendChild(div);
  transcript.scrollTop = transcript.scrollHeight;
  return div;
}

function toolName(name) {
  return String(name || "").replace(/^ask_/, "").replace(/_/g, " ");
}

async function sendMessage(text) {
  const agent = $("#chat-agent").value;
  if (!agent || !text.trim()) return;
  const chat = chatState();
  addMessage("user", esc(text));
  const pending = addMessage("agent", `<div class="who">${esc(agent)}</div><div class="thinking"><span></span><span></span><span></span></div>`);
  $("#chat-send").disabled = true;
  try {
    const result = await api("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ agent, message: text, session_id: chat.sessionId, previous_response_id: chat.previousResponseId }),
    });
    chat.sessionId = result.session_id || chat.sessionId;
    chat.previousResponseId = result.response_id || chat.previousResponseId;
    const lat = result.latency || {};
    const chips = [
      `<span class="chip">⏱ ${(result.elapsed_ms / 1000).toFixed(1)}s</span>`,
      lat["session-start-type"] ? `<span class="chip">${lat["session-start-type"] === "cold" ? "❄ cold start" : "🔥 warm session"}</span>` : "",
      lat["infra-setup-ms"] ? `<span class="chip">sandbox setup ${(Number(lat["infra-setup-ms"]) / 1000).toFixed(1)}s</span>` : "",
      result.usage?.total_tokens ? `<span class="chip">${result.usage.total_tokens} tokens</span>` : "",
      ...(result.tool_calls || []).map((t) => `<span class="chip on"><span class="dot"></span>consulted ${esc(toolName(t.name))}</span>`),
    ].join("");
    pending.innerHTML = `<div class="who">${esc(result.agent || agent)}${result.agent_version ? ` · v${esc(result.agent_version)}` : ""}</div>${markdown(result.text || "(no text returned)")}<div class="meta">${chips}</div>`;
    updateChatInfo();
    setTimeout(refresh, 1500);
  } catch (error) {
    pending.className = "msg error";
    const d = error.detail;
    const quota = String(d?.body || "").includes("aks_quota_exceeded")
      ? '<p><b>The AKS sandbox pool is full.</b> Use <i>Reset demo sessions</i> on the Cluster tab, or add sandbox nodes.</p>' : "";
    pending.innerHTML = `<div class="who">Error</div>${esc(error.message)}${quota}${d?.request_id ? `<div class="small">Request ID: <code>${esc(d.request_id)}</code></div>` : ""}${d?.body ? `<pre class="small" style="white-space:pre-wrap">${esc(d.body)}</pre>` : ""}`;
  } finally {
    $("#chat-send").disabled = false;
  }
}

/* ---------- wiring ---------- */

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  const button = $("#theme-toggle");
  const next = theme === "dark" ? "light" : "dark";
  button.textContent = theme === "dark" ? "☀️" : "🌙";
  button.title = `Switch to ${next} mode`;
  button.setAttribute("aria-label", button.title);
}

applyTheme(document.documentElement.dataset.theme || "light");
$("#theme-toggle").addEventListener("click", () => {
  const theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  try { localStorage.setItem("theme", theme); } catch { /* storage unavailable */ }
  applyTheme(theme);
});

function showTab(name) {
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
  document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${name}`));
  history.replaceState(null, "", `#${name}`);
}

document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => showTab(t.dataset.tab)));
$("#demo-only").addEventListener("change", renderAgents);
$("#show-system").addEventListener("change", renderCluster);
async function manualRefresh(event) {
  const button = event.currentTarget;
  const label = button.textContent;
  button.disabled = true;
  button.textContent = "Refreshing…";
  try { await refresh(true); } finally { button.disabled = false; button.textContent = label; }
}
$("#refresh-agents").addEventListener("click", manualRefresh);
$("#refresh-cluster").addEventListener("click", manualRefresh);
$("#reset-sessions").addEventListener("click", async () => {
  if (!confirm("Delete all sessions of the demo agents? Their sandbox pods are removed and conversations start fresh.")) return;
  const button = $("#reset-sessions");
  button.disabled = true;
  try {
    const result = await api("/api/demo/reset-sessions", { method: "POST" });
    state.chat = {};
    updateChatInfo();
    banner(`Deleted ${result.deleted} demo session(s).${result.errors.length ? ` Errors: ${result.errors.join("; ")}` : ""}`, result.errors.length > 0);
    setTimeout(refresh, 3000);
  } catch (error) {
    banner(`Reset failed: ${error.message}`, true);
  } finally {
    button.disabled = false;
  }
});
$("#agents").addEventListener("click", (event) => {
  const name = event.target.closest("[data-chat]")?.dataset.chat;
  if (!name) return;
  $("#chat-agent").value = name;
  updateChatInfo();
  showTab("chat");
});
$("#chat-agent").addEventListener("change", updateChatInfo);
$("#chat-reset").addEventListener("click", () => {
  state.chat[$("#chat-agent").value] = { sessionId: null, previousResponseId: null };
  $("#transcript").innerHTML = '<div class="empty">New conversation. The next message starts a new Foundry session and sandbox.</div>';
  updateChatInfo();
});
document.querySelectorAll(".prompt").forEach((b) => b.addEventListener("click", () => { $("#chat-input").value = b.textContent; $("#chat-input").focus(); }));
$("#chat-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const input = $("#chat-input");
  const text = input.value;
  input.value = "";
  sendMessage(text);
});
$("#chat-input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); $("#chat-form").requestSubmit(); }
});

(async function start() {
  const tab = location.hash.slice(1);
  if (["overview", "agents", "cluster", "chat"].includes(tab)) showTab(tab);
  try { await loadConfig(); } catch (error) { banner(`Configuration: ${error.message}`, true); }
  await refresh();
  setInterval(refresh, REFRESH_MS);
})();
