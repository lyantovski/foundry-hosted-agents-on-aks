// Copyright (c) Microsoft Corporation. Licensed under the MIT License.
//
// Records the use-case-5 walkthrough: the private MCP tool dashboard (running in
// the AKS cluster) with its architecture diagram, the scenario matrix across the
// Agent Governance Toolkit and egress allow-list configurations, the runtime and
// the decisions from Application Insights.
//
// Prerequisites:
// - The in-cluster dashboard is reachable, for example:
//     kubectl -n private-mcp port-forward svc/mcp-dashboard 8092:80
// - Node packages from the travel demo's capture folder
//   (02-travel-multi-agent/media/capture): npm install
// - Narration synthesized into .narration (see the README).
//
// Usage: node record-walkthrough.js [dashboard-url]
// Writes .narration/recording.webm and cues.json (cue times and cuts), and
// screenshots to ../. Build the video with
// 02-travel-multi-agent/media/capture/build-video.js. Names that identify the
// environment (Foundry account, subscription, user, function app) are read at
// runtime and masked on screen.

"use strict";
const fs = require("fs");
const path = require("path");
const { execFileSync } = require("child_process");

const TRAVEL_CAPTURE = path.resolve(__dirname, "..", "..", "..", "02-travel-multi-agent", "media", "capture");
const { chromium } = require(require.resolve("playwright-core", { paths: [__dirname, TRAVEL_CAPTURE] }));

const BASE_URL = (process.argv[2] || process.env.DASHBOARD_URL || "http://localhost:8092").replace(/\/$/, "");
const PROJECT_DIR = path.resolve(__dirname, "..", "..");
const EDGE_PROFILE = process.env.EDGE_PROFILE || path.join(TRAVEL_CAPTURE, ".edge-profile");
const WORK = path.join(__dirname, ".narration");
const VIEWPORT = { width: 1440, height: 900 };

const NARRATION = Object.fromEntries(
  JSON.parse(fs.readFileSync(path.join(__dirname, "narration.json"), "utf8")).map((e) => [e.id, e]),
);
const durationsFile = path.join(WORK, "durations.json");
const DURATIONS = fs.existsSync(durationsFile)
  ? JSON.parse(fs.readFileSync(durationsFile, "utf8").replace(/^\uFEFF/, "")) : {};

function azdValues() {
  const out = execFileSync(process.platform === "win32" ? "azd.exe" : "azd", ["env", "get-values", "--cwd", PROJECT_DIR]);
  return Object.fromEntries(out.toString().split(/\r?\n/).filter((l) => l.includes("="))
    .map((l) => { const i = l.indexOf("="); return [l.slice(0, i), l.slice(i + 1).replace(/^"|"$/g, "")]; }));
}

function az(args) {
  return execFileSync(process.platform === "win32" ? "az.cmd" : "az", args, { shell: process.platform === "win32" })
    .toString().trim();
}

const pause = (ms) => new Promise((r) => setTimeout(r, ms));
const cues = [];
const cuts = [];
let videoStart = 0;
let idleFrom = null;
const now = () => Date.now() - videoStart;

// Waits (cold starts, model calls, telemetry) are cut from the video, keeping a
// moment at each end. Idle time only starts after the narration has finished.
function markIdle() { idleFrom = now(); }
function markBusy() {
  if (idleFrom !== null && now() - idleFrom > 5000) cuts.push([idleFrom + 1500, now() - 1200]);
  idleFrom = null;
}

async function showCaption(page, id) {
  const { title, body } = NARRATION[id];
  await page.evaluate(({ title, body }) => {
    let el = document.getElementById("demo-caption");
    if (!el) {
      el = document.createElement("div");
      el.id = "demo-caption";
      el.style.cssText = [
        "position:fixed", "left:50%", "bottom:26px", "transform:translateX(-50%)", "z-index:2147483647",
        "max-width:860px", "padding:12px 18px", "border-radius:12px", "background:rgba(12,14,22,.94)",
        "border-left:4px solid #8b74ff", "color:#f2f3f7", "font:14px/1.45 'Segoe UI',sans-serif",
        "box-shadow:0 10px 30px rgba(0,0,0,.45)", "pointer-events:none", "transition:opacity .3s",
      ].join(";");
      document.body.appendChild(el);
    }
    el.innerHTML = `<div style="font-weight:600;font-size:15px;margin-bottom:2px">${title}</div><div style="opacity:.85">${body}</div>`;
    el.style.opacity = "1";
  }, { title, body }).catch(() => {});
}

async function hideCaption(page) {
  await page.evaluate(() => { const c = document.getElementById("demo-caption"); if (c) c.style.opacity = "0"; }).catch(() => {});
}

async function cue(page, id) {
  markBusy();
  await showCaption(page, id);
  const speech = DURATIONS[id] || 0;
  const holdMs = Math.max(speech ? speech + 900 : 0, NARRATION[id].holdMs || 0, 2500);
  cues.push({ id, offsetMs: now(), holdMs });
  return Date.now() + holdMs;
}

async function until(page, endTime) {
  const left = endTime - Date.now();
  if (left > 0) await pause(left);
  await hideCaption(page);
}

async function say(page, id) { await until(page, await cue(page, id)); }

async function highlight(page, selector, scroll = true) {
  await page.evaluate(({ sel, scroll }) => {
    document.querySelectorAll("[data-demo-hl]").forEach((e) => { e.style.outline = ""; e.style.outlineOffset = ""; e.removeAttribute("data-demo-hl"); });
    const el = sel && (typeof sel === "string" ? document.querySelector(sel) : null);
    if (el) {
      el.setAttribute("data-demo-hl", "");
      el.style.outline = "3px solid #ff9f1c";
      el.style.outlineOffset = "3px";
      if (scroll) el.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }, { sel: selector, scroll }).catch(() => {});
  await pause(700);
}

async function scrollTo(page, selector, block = "start") {
  await page.evaluate(({ selector, block }) => document.querySelector(selector)?.scrollIntoView({ block, behavior: "smooth" }),
    { selector, block });
  await pause(900);
}

async function shot(page, file) {
  await hideCaption(page);
  await page.evaluate(() => document.querySelectorAll("[data-demo-hl]").forEach((e) => { e.style.outline = ""; }));
  await pause(400);
  await page.screenshot({ path: file });
  console.log(`  screenshot ${path.basename(file)}`);
}

async function api(p, body) {
  const res = await fetch(`${BASE_URL}${p}`, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${p}: HTTP ${res.status} ${await res.text()}`);
  return res.json();
}

const historyCount = (page) => page.evaluate(() => document.querySelectorAll("#history tbody tr.clickable").length);
const idle = (page) => page.waitForFunction(() => !document.querySelector("#status .spin"), null, { timeout: 6 * 60000, polling: 500 });

async function runScenario(page, id, cueId) {
  const before = await historyCount(page);
  await highlight(page, `.scn:has([data-run="${id}"])`);
  const end = await cue(page, cueId);
  await pause(600);
  await page.click(`[data-run="${id}"]`);
  await pause(900);
  await scrollTo(page, "#history", "start");
  await until(page, end);
  markIdle();
  await page.waitForFunction((n) => document.querySelectorAll("#history tbody tr.clickable").length > n
    && !document.querySelector("#status .spin"), before, { timeout: 6 * 60000, polling: 500 });
  markBusy();
  await highlight(page, "#history tbody tr.clickable", false);
  const row = await page.locator("#history tbody tr.clickable").first().innerText();
  console.log(`  ${id}: ${row.replace(/\s+/g, " ").slice(0, 160)}`);
  await pause(3200);
  await highlight(page, null);
}

async function applyConfig(page, changes, cueId) {
  await scrollTo(page, "#layers-card", "start");
  await highlight(page, "#layers-card", false);
  const end = await cue(page, cueId);
  for (const [key, value] of Object.entries(changes)) {
    await pause(800);
    await page.click(`.seg[data-key="${key}"] button[data-value="${value}"]`);
  }
  await pause(900);
  await page.click("#apply");
  await until(page, end);
  markIdle();
  await page.waitForFunction(() => document.querySelectorAll("#apply-log li").length > 0
    && !document.querySelector("#status .spin"), null, { timeout: 3 * 60000, polling: 500 });
  markBusy();
  await highlight(page, "#apply-log", false);
  console.log(`  applied: ${(await page.locator("#apply-log").innerText()).replace(/\s+/g, " ")}`);
  await pause(3500);
  await highlight(page, null);
}


const MEDIA = path.resolve(__dirname, "..");
const DEFAULTS = { governance_mode: "enforce", approval_mode: "hold", egress_mode: "Enforced", tool_rule: "Allow", model_rule: "on" };

(async () => {
  const env = azdValues();
  const account = az(["account", "show", "--query", "user.name", "-o", "tsv"]);
  const subscriptionName = az(["account", "show", "--query", "name", "-o", "tsv"]);
  const functionName = (env.MCP_TOOL_HOST || "").split(".")[0];
  const masks = [env.AZURE_AI_ACCOUNT_NAME, subscriptionName, account, env.AZURE_SUBSCRIPTION_ID, env.AZURE_TENANT_ID]
    .filter((m) => m && m.length > 5);
  const replacements = functionName ? [[functionName, "func-mcp-<id>"]] : [];
  fs.mkdirSync(WORK, { recursive: true });
  const videoTmp = path.join(WORK, "video");
  fs.rmSync(videoTmp, { recursive: true, force: true });

  console.log(`Preparing ${BASE_URL}: default configuration, no sessions`);
  const start = await api("/api/state");
  if (JSON.stringify(start.config) !== JSON.stringify(DEFAULTS)) await api("/api/config", DEFAULTS);
  await api("/api/sessions/reset", {});
  await api("/api/history/clear", {});
  for (let i = 0; i < 40 && (await api("/api/state")).pods.filter((p) => !p.error).length; i++) await pause(5000);
  const recordingStart = Date.now();

  const context = await chromium.launchPersistentContext(EDGE_PROFILE, {
    channel: "msedge", headless: false, viewport: VIEWPORT, colorScheme: "dark",
    recordVideo: { dir: videoTmp, size: VIEWPORT },
  });
  videoStart = Date.now();
  await context.addInitScript(({ masks, replacements }) => {
    const mask = (root) => {
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      for (let n = walker.nextNode(); n; n = walker.nextNode()) {
        let t = n.nodeValue;
        for (const m of masks) if (t.includes(m)) t = t.split(m).join("••••••");
        for (const [from, to] of replacements) if (t.includes(from)) t = t.split(from).join(to);
        if (t !== n.nodeValue) n.nodeValue = t;
      }
    };
    const start = () => {
      mask(document.body);
      new MutationObserver((list) => list.forEach((r) => {
        r.addedNodes.forEach((n) => mask(n.nodeType === 3 ? n.parentNode || document.body : n));
        if (r.type === "characterData" && r.target.parentNode) mask(r.target.parentNode);
      })).observe(document.body, { childList: true, subtree: true, characterData: true });
    };
    if (document.body) start(); else document.addEventListener("DOMContentLoaded", start);
  }, { masks, replacements });
  const page = context.pages()[0] || await context.newPage();
  page.on("dialog", (d) => d.accept());

  console.log("1. Dashboard and architecture");
  markIdle();
  await page.goto(BASE_URL);
  await page.waitForFunction(() => /v\d+/.test(document.querySelector("#status")?.textContent || ""), null, { timeout: 90000 });
  await pause(1500);
  markBusy();
  await highlight(page, "#status", false);
  await say(page, "intro");
  await highlight(page, null);
  await page.locator("#arch-card").screenshot({ path: path.join(MEDIA, "01-architecture.png") });
  await highlight(page, "#arch-card", false);
  await say(page, "architecture");
  await say(page, "two-checks");
  await highlight(page, "#layers-card");
  await say(page, "toggles");
  await highlight(page, null);

  console.log("2. Everything on");
  await runScenario(page, "read", "read");
  await runScenario(page, "cancel", "cancel");
  await runScenario(page, "delete", "delete");
  await runScenario(page, "model-delete", "model-delete");
  await page.locator("#history tbody tr.clickable", { hasText: "Delete an order (dangerous)" }).first().click();
  await pause(500);
  await highlight(page, "#detail");
  await say(page, "detail");
  await highlight(page, null);

  console.log("3. Auto-approve");
  await applyConfig(page, { approval_mode: "auto" }, "auto");
  await runScenario(page, "cancel", "auto-cancel");
  await runScenario(page, "delete", "auto-delete");

  console.log("4. AGT off");
  await applyConfig(page, { governance_mode: "off" }, "agt-off");
  await runScenario(page, "delete", "off-delete");

  console.log("5. Deny the tool's host");
  await applyConfig(page, { tool_rule: "Deny" }, "tool-deny");
  await scrollTo(page, "#arch-card", "start");
  await pause(2500);
  await runScenario(page, "read", "deny-read");

  console.log("6. Forget the model rule");
  await applyConfig(page, { governance_mode: "enforce", approval_mode: "hold", tool_rule: "Allow", model_rule: "off" }, "model-rule");
  await runScenario(page, "model-read", "model-blocked");
  await runScenario(page, "read", "direct-ok");
  await scrollTo(page, "#history", "start");
  await pause(800);
  await page.screenshot({ path: path.join(MEDIA, "02-request-log-matrix.png") });

  console.log("7. Restore, runtime, decisions");
  await applyConfig(page, { model_rule: "on" }, "restore");
  await page.click("#refresh");
  await pause(2500);
  await highlight(page, "#pods");
  let end = await cue(page, "runtime");
  await pause(Math.max(2000, (DURATIONS.runtime || 6000) / 2));
  await highlight(page, "#versions");
  await until(page, end);
  await highlight(page, null);

  markIdle();
  await page.selectOption("#minutes", "30");
  for (let i = 0; i < 30; i++) {
    const rows = await api("/api/decisions?minutes=30").catch(() => []);
    const fresh = rows.filter((r) => Date.parse(r.timestamp) >= recordingStart);
    if (fresh.some((r) => r.layer === "egress" && r.decision === "Deny") && fresh.some((r) => r.layer === "governance" && r.decision === "deny")) break;
    await pause(15000);
  }
  await page.click("#load-decisions");
  await page.waitForFunction(() => !document.querySelector("#decisions .spin"), null, { timeout: 120000 });
  await pause(1500);
  markBusy();
  await highlight(page, "#decisions");
  await say(page, "decisions");
  await shot(page, path.join(MEDIA, "03-decisions.png"));
  await highlight(page, null);

  console.log("8. Clean up");
  await highlight(page, "#pods");
  end = await cue(page, "cleanup");
  await pause(1500);
  await page.click("#reset");
  await until(page, end);
  markIdle();
  for (let i = 0; i < 40; i++) {
    await idle(page);
    await page.click("#refresh");
    await pause(4000);
    if (await page.evaluate(() => /No sandbox pods/.test(document.querySelector("#pods")?.textContent || ""))) break;
  }
  markBusy();
  await pause(2000);
  await highlight(page, null);
  await page.evaluate(() => window.scrollTo({ top: 0, behavior: "smooth" }));
  await pause(1000);
  await say(page, "outro");
  await pause(1500);

  const video = page.video();
  await context.close();
  fs.renameSync(await video.path(), path.join(WORK, "recording.webm"));
  fs.rmSync(videoTmp, { recursive: true, force: true });
  fs.writeFileSync(path.join(WORK, "cues.json"), JSON.stringify({ cues, cuts }, null, 2));
  console.log(`Recording saved to ${path.join(WORK, "recording.webm")} (${cues.length} cues, ${cuts.length} cuts)`);
})().catch((error) => {
  console.error(error);
  process.exit(1);
});