/* Copyright (c) Microsoft Corporation. Licensed under the MIT License. */
"use strict";

const $ = (s) => document.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const VERDICT = {
  blocked_by_governance: "Blocked by AGT",
  pending_approval: "Pending approval",
  blocked_by_egress_policy: "Blocked by egress proxy",
  model_blocked_by_egress: "Model blocked by egress",
  no_tool_call: "No tool call",
  allowed: "Allowed",
  error: "Error",
};
const badge = (v) => v ? `<span class="badge v-${esc(v)}">${esc(VERDICT[v] || v)}</span>` : "";
const short = (s, n = 10) => (s ? String(s).slice(0, n) + (String(s).length > n ? "…" : "") : "");
const when = (t) => (t ? new Date(typeof t === "number" ? t * 1000 : t).toLocaleTimeString() : "");
const cfgText = (c) => c ? `AGT ${c.governance_mode}/${c.approval_mode} · egress ${c.egress_mode}` +
  (c.egress_mode !== "Off" ? ` · tool ${c.tool_rule} · model ${c.model_rule === "on" ? "Allow" : "not listed"}` : "") : "";

let state = null;
let selected = null; // pending config in the toggles
let history = [];
let busy = false;

async function api(path, body) {
  const res = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error ? `${data.error}${data.detail ? "\n" + data.detail : ""}` : `HTTP ${res.status}`);
  return data;
}

function setBusy(on, label) {
  busy = on;
  document.querySelectorAll("button").forEach((b) => { if (b.id !== "refresh") b.disabled = on; });
  $("#status").innerHTML = on ? `<span class="spin">${esc(label || "Working")}</span>` : statusText();
  if (!on) renderToggles();
}

function statusText() {
  if (!state) return "";
  const a = state.agent, c = state.cluster || {};
  const host = state.runtime_host === "in-cluster" ? "dashboard in AKS (managed identity)" : "dashboard local (az login)";
  return `<b>${esc(a.name)}</b> v${esc(a.version)} · ${esc(a.status)}<br>` +
    `AKS ${esc(c.name || "")} ${esc(c.power || c.error || "")} · ${state.pods.filter((p) => !p.error).length} sandbox pod(s)` +
    `<br><span class="hint">${host}</span>`;
}

async function load() {
  try {
    state = await api("/api/state");
    history = state.history;
    if (!selected) selected = { ...state.config };
    render();
  } catch (e) {
    $("#status").textContent = "Error: " + e.message;
  }
}

function render() {
  $("#status").innerHTML = statusText();
  renderToggles();
  renderLayers();
  renderScenarios();
  renderHistory();
  renderRuntime();
}

function renderToggles() {
  if (!state) return;
  document.querySelectorAll(".seg").forEach((seg) => {
    const key = seg.dataset.key;
    seg.querySelectorAll("button").forEach((b) => {
      b.classList.toggle("active", selected[key] === b.dataset.value);
      b.classList.toggle("current", state.config[key] === b.dataset.value);
      b.disabled = busy;
    });
  });
  const changes = Object.keys(selected).filter((k) => selected[k] !== state.config[k]);
  $("#apply").disabled = busy || !changes.length;
  $("#revert").disabled = busy || !changes.length;
  $("#pending").textContent = changes.length
    ? `Pending: ${changes.map((k) => `${k.replace("_mode", "")} ${state.config[k]} → ${selected[k]}`).join(", ")}`
    : `Active: ${cfgText(state.config)} (green underline = active)`;
}

function renderLayers() {
  const c = state.config;
  const agtDot = $("#layer-agt .dot"), egDot = $("#layer-egress .dot");
  agtDot.className = "dot " + ({ enforce: "on", audit: "audit", off: "off" }[c.governance_mode]);
  egDot.className = "dot " + ({ Enforced: "on", Audit: "audit", Off: "off" }[c.egress_mode]);
  const p = state.egress_policy;
  $("#policy-name").textContent = p.name;
  $("#policy-rules").innerHTML = p.rules.filter((r) => !/^telemetry/.test(r.name))
    .map((r) => `${esc(r.action)} <code>${esc(r.host)}${esc(r.path || "")}</code>`).join(", ") + " (+ telemetry hosts)";
  renderArch(c);
}

// Colors the architecture diagram for the active configuration.
function renderArch(c) {
  const cls = (el, on) => { const e = $(el); if (e) e.setAttribute("class", e.getAttribute("class").replace(/ (on|audit|off|deny)\b/g, "") + " " + on); };
  cls("#arch-agt", { enforce: "on", audit: "audit", off: "off" }[c.governance_mode]);
  cls("#arch-proxy", { Enforced: "on", Audit: "audit", Off: "off" }[c.egress_mode]);
  const enforcing = c.egress_mode === "Enforced";
  cls("#arch-tool-link", enforcing && c.tool_rule === "Deny" ? "deny" : "on");
  cls("#arch-model-link", enforcing && c.model_rule === "off" ? "deny" : "on");
  $("#arch-proxy-mode").textContent = c.egress_mode === "Off" ? "detached (no proxy)" : c.egress_mode;
}

function lastRun(id) {
  return history.find((h) => h.scenario === id);
}

function renderScenarios() {
  $("#scenarios").innerHTML = state.scenarios.map((s) => {
    const last = lastRun(s.id);
    const result = last ? `${badge(last.verdict)} <span class="${last.passed ? "pass" : "fail"}">${last.passed ? "✔" : "✘"}</span>` : "";
    return `<div class="scn">
      <div class="scn-head"><b>${esc(s.title)}</b>${s.uses_model ? '<span class="tag">model</span>' : ""}</div>
      <p>${esc(s.description)}</p>
      <code class="msg">${esc(s.message)}</code>
      <div class="scn-foot"><span>Expected ${badge(s.expected)}</span><span>${result}</span>
        <button data-run="${esc(s.id)}">Run</button></div>
    </div>`;
  }).join("");
  document.querySelectorAll("[data-run]").forEach((b) => b.addEventListener("click", () => run({ scenario: b.dataset.run })));
}

function renderHistory() {
  const rows = history.map((h, i) => {
    const rec = (h.records || [])[0] || {};
    const agtRule = (rec.governance || {}).rule;
    const rule = (h.verdict === "blocked_by_egress_policy" || h.verdict === "model_blocked_by_egress") ? "403 egress_policy_denied" :
      (agtRule || "");
    const exp = h.expected ? `${badge(h.expected)}` : "";
    const mark = h.passed === null || h.passed === undefined ? "" : `<span class="${h.passed ? "pass" : "fail"}">${h.passed ? "✔" : "✘"}</span>`;
    return `<tr class="clickable" data-i="${i}">
      <td>${esc(when(h.time))}</td><td>${esc(h.title)}</td><td>v${esc(h.version)}</td>
      <td class="hint">${esc(cfgText(h.config))}</td><td>${exp}</td><td>${badge(h.verdict)} ${mark}</td>
      <td>${esc(h.decided_by)}</td><td class="mono">${esc(rule)}</td><td>${esc(h.http_status)}</td>
      <td>${esc(h.elapsed_ms)} ms ${h.cold_start ? `<span class="tag">${esc(h.cold_start)}</span>` : ""}</td></tr>`;
  });
  $("#history tbody").innerHTML = rows.join("") || `<tr><td colspan="10" class="hint">No requests yet. Run a scenario.</td></tr>`;
  document.querySelectorAll("#history tr.clickable").forEach((tr) => tr.addEventListener("click", () => {
    const h = history[+tr.dataset.i];
    const d = $("#detail");
    d.classList.remove("hidden");
    d.textContent = JSON.stringify({ request: h.message, answer: h.answer, path: h.path, session: h.session, records: h.records }, null, 2);
  }));
}

function renderRuntime() {
  const pods = state.pods;
  $("#pods tbody").innerHTML = pods.length
    ? pods.map((p) => p.error ? `<tr><td colspan="5" class="hint">${esc(p.error)}</td></tr>` :
      `<tr><td class="mono">${esc(short(p.name, 26))}</td><td>v${esc(p.version)}</td><td class="mono">${esc(short(p.session))}</td><td>${esc(p.phase)}</td><td>${esc(p.runtime || "")}</td></tr>`).join("")
    : `<tr><td colspan="5" class="hint">No sandbox pods. A pod starts with the next request.</td></tr>`;
  $("#sessions tbody").innerHTML = state.sessions.length
    ? state.sessions.map((s) => `<tr><td class="mono">${esc(short(s.id, 16))}</td><td>v${esc(s.version || "")}</td><td>${esc(s.status)}</td></tr>`).join("")
    : `<tr><td colspan="3" class="hint">No sessions.</td></tr>`;
  $("#versions tbody").innerHTML = state.versions.map((v) =>
    `<tr><td>v${esc(v.version)}${v.version === state.agent.version ? ' <span class="tag">latest</span>' : ""}</td>
      <td>${esc(v.config.governance_mode)}</td><td>${esc(v.config.approval_mode)}</td>
      <td>${esc(v.config.egress_mode === "Off" ? "Off" : "attached")}</td><td>${esc(when(v.created_at))}</td></tr>`).join("");
}

async function run(body) {
  if (busy) return;
  setBusy(true, body.scenario ? `Running ${body.scenario}` : "Sending prompt");
  try {
    const entry = await api("/api/run", body);
    history.unshift(entry);
    scheduleDecisions();
    state = await api("/api/state");
    history = state.history;
  } catch (e) {
    alert(e.message);
  } finally {
    setBusy(false);
    render();
  }
}

async function runAll() {
  if (busy) return;
  for (const s of state.scenarios) {
    setBusy(true, `Running ${s.title}`);
    try {
      const entry = await api("/api/run", { scenario: s.id });
      history.unshift(entry);
      renderHistory(); renderScenarios();
    } catch (e) {
      alert(`${s.title}: ${e.message}`);
      break;
    }
  }
  try { state = await api("/api/state"); history = state.history; } catch (e) { /* keep last state */ }
  scheduleDecisions();
  setBusy(false);
  render();
}

async function apply() {
  setBusy(true, "Applying configuration (new agent version)");
  $("#apply-log").innerHTML = "";
  try {
    const result = await api("/api/config", selected);
    $("#apply-log").innerHTML = result.steps.map((s) => `<li>${esc(s)}</li>`).join("");
    state = await api("/api/state");
    selected = { ...state.config };
  } catch (e) {
    $("#apply-log").innerHTML = `<li class="fail">${esc(e.message)}</li>`;
  } finally {
    setBusy(false);
    render();
  }
}

let decisionRows = [];

function renderDecisions() {
  const tbody = $("#decisions tbody");
  const rows = decisionRows;
  tbody.innerHTML = rows.length ? rows.map((r) => {
    const deny = /deny|require/i.test(r.decision);
    const audit = /audit|not_evaluated/i.test(r.decision);
    const cls = deny ? "v-blocked_by_governance" : audit ? "v-pending_approval" : "v-allowed";
    const layer = r.layer === "governance" ? "AGT" : "Egress proxy";
    return `<tr><td>${esc(when(r.timestamp))}</td><td>${layer}</td><td><span class="badge ${cls}">${esc(r.decision)}</span></td>
      <td class="mono">${esc(r.target)}</td><td class="mono">${esc(r.rule)}</td><td>${esc(r.mode)}</td></tr>`;
  }).join("") : `<tr><td colspan="6" class="hint">No decisions yet. Telemetry can take 1–3 minutes.</td></tr>`;
}

async function loadDecisions(quiet = false) {
  const tbody = $("#decisions tbody");
  if (quiet !== true) tbody.innerHTML = `<tr><td colspan="6" class="hint spin">Querying Application Insights</td></tr>`;
  try {
    decisionRows = await api(`/api/decisions?minutes=${$("#minutes").value}`);
    renderDecisions();
    $("#decisions-status").textContent = `Loaded ${new Date().toLocaleTimeString()}` +
      (decisionTimers.length ? ", refreshing automatically while telemetry arrives" : "");
  } catch (e) {
    if (quiet !== true) tbody.innerHTML = `<tr><td colspan="6" class="fail">${esc(e.message)}</td></tr>`;
  }
}

// Telemetry reaches Application Insights 1-3 minutes after a run, so poll a few times.
let decisionTimers = [];
function scheduleDecisions() {
  decisionTimers.forEach(clearTimeout);
  decisionTimers = [45, 90, 150, 240].map((s, i, all) => setTimeout(() => {
    if (i === all.length - 1) decisionTimers = [];
    loadDecisions(true);
  }, s * 1000));
  $("#decisions-status").textContent = "Run recorded; decisions will refresh automatically for about 4 minutes";
}

document.querySelectorAll(".seg").forEach((seg) => seg.addEventListener("click", (ev) => {
  const b = ev.target.closest("button");
  if (!b || busy || !selected) return;
  selected[seg.dataset.key] = b.dataset.value;
  renderToggles();
}));
$("#apply").addEventListener("click", apply);
$("#revert").addEventListener("click", () => { selected = { ...state.config }; renderToggles(); });
$("#refresh").addEventListener("click", load);
$("#run-all").addEventListener("click", runAll);
$("#send").addEventListener("click", () => { const p = $("#prompt").value.trim(); if (p) run({ prompt: p }); });
$("#prompt").addEventListener("keydown", (e) => { if (e.key === "Enter") $("#send").click(); });
$("#reset").addEventListener("click", async () => {
  setBusy(true, "Deleting sessions");
  try { await api("/api/sessions/reset", {}); state = await api("/api/state"); } catch (e) { alert(e.message); }
  setBusy(false); render();
});
$("#clear-history").addEventListener("click", async () => { await api("/api/history/clear", {}); history = []; state.history = []; render(); });
$("#load-decisions").addEventListener("click", loadDecisions);
setInterval(() => { if (!busy) load(); }, 20000);
load();
