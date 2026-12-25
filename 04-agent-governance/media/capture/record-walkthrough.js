// Copyright (c) Microsoft Corporation. Licensed under the MIT License.
//
// Records the use-case-4 walkthrough: the governance dashboard (running in the
// AKS cluster) toggling the Agent Governance Toolkit and the egress guardrail,
// the attack scenarios with each configuration, the runtime and decisions, and
// the same request's trace in the Microsoft Foundry portal.
//
// Prerequisites:
// - The in-cluster dashboard is reachable, for example:
//     kubectl -n agent-governance port-forward svc/governance-dashboard 8091:80
// - Node packages and the signed-in Edge profile from the travel demo's capture
//   folder (02-travel-multi-agent/media/capture): npm install, node login-foundry.js
// - Narration synthesized into .narration (see ../README.md and the README).
//
// Usage: node record-walkthrough.js [dashboard-url]
// Writes .narration/recording.webm and cues.json (cue times and cuts). Build
// the video with 02-travel-multi-agent/media/capture/build-video.js.
// Names that identify the environment (Foundry account, subscription, user)
// are read at runtime and masked on screen; nothing is written to the repo.

"use strict";

const fs = require("fs");
const path = require("path");
const { execFileSync } = require("child_process");

const TRAVEL_CAPTURE = path.resolve(__dirname, "..", "..", "..", "02-travel-multi-agent", "media", "capture");
const { chromium } = require(require.resolve("playwright-core", { paths: [__dirname, TRAVEL_CAPTURE] }));

const BASE_URL = (process.argv[2] || process.env.DASHBOARD_URL || "http://localhost:8091").replace(/\/$/, "");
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

// Foundry portal project URL: /nextgen/r/<subscription GUID as base64url>,<rg>,,<account>,<project>
function foundryProjectUrl(env) {
  const sub = Buffer.from(env.AZURE_SUBSCRIPTION_ID.replace(/-/g, ""), "hex").toString("base64url");
  return `https://ai.azure.com/nextgen/r/${sub},${env.AZURE_RESOURCE_GROUP},,${env.AZURE_AI_ACCOUNT_NAME},${env.AZURE_AI_PROJECT_NAME}`;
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

async function foundrySignIn(page, account) {
  for (let i = 0; i < 40; i++) {
    if (page.url().startsWith("https://login.microsoftonline.com")) {
      const tile = page.locator(`[data-test-id="${account.toLowerCase()}"]`).first();
      if (await tile.isVisible().catch(() => false)) await tile.click().catch(() => {});
    } else if (page.url().startsWith("https://ai.azure.com")) return;
    await pause(1500);
  }
  throw new Error("Couldn't sign in to Foundry. Run login-foundry.js in the travel capture folder first.");
}

async function foundryTrace(page, projectUrl, account, since) {
  markIdle();
  await page.goto(`${projectUrl}/build/agents`);
  await foundrySignIn(page, account);
  const link = page.getByRole("link", { name: "governed-ops", exact: true }).first();
  await link.waitFor({ timeout: 120000 });
  await pause(2000);
  const end = await cue(page, "foundry-traces");
  await link.click();
  await page.getByRole("tab", { name: "Traces" }).waitFor({ timeout: 60000 });
  await pause(1500);
  await page.getByRole("tab", { name: "Traces" }).click();
  await until(page, end);

  markIdle();
  const deadline = Date.now() + 8 * 60000;
  while (Date.now() < deadline) {
    await page.locator('[role="row"]').nth(1).waitFor({ timeout: 45000 }).catch(() => {});
    const created = await page.locator('[role="row"]').nth(1).innerText().catch(() => "");
    const m = created.match(/(\d{1,2}\/\d{1,2}\/\d{2}),\s*(\d{1,2}:\d{2}:\d{2}\s*[AP]M)/);
    if (m) {
      const [mo, d, y] = m[1].split("/").map(Number);
      const when = new Date(`${2000 + y}-${String(mo).padStart(2, "0")}-${String(d).padStart(2, "0")} ${m[2]}`);
      if (when >= new Date(since - 60000)) break;
    }
    await pause(20000);
    await page.reload();
    await foundrySignIn(page, account);
  }
  await page.locator('[role="row"]').nth(1).locator("a, button").first().click();
  await page.getByText(/Network egress decision/).first().waitFor({ timeout: 90000 }).catch(() => {});
  await pause(3000);
  markBusy();
  await page.evaluate(() => {
    const hits = [...document.querySelectorAll("[role=dialog] *")].filter((e) => e.children.length === 0
      && /^(Governance decision|Network egress decision)/.test(e.textContent.trim()));
    hits.forEach((e) => { e.style.outline = "3px solid #ff9f1c"; e.style.outlineOffset = "2px"; });
    hits[0]?.scrollIntoView({ block: "center" });
  }).catch(() => {});
  await say(page, "foundry-trace");
  await page.keyboard.press("Escape");
}

(async () => {
  const env = azdValues();
  const account = az(["account", "show", "--query", "user.name", "-o", "tsv"]);
  const subscriptionName = az(["account", "show", "--query", "name", "-o", "tsv"]);
  const masks = [env.AZURE_AI_ACCOUNT_NAME, subscriptionName, account, account.split("@")[1],
    account.split("@")[1]?.split(".")[0], env.AZURE_SUBSCRIPTION_ID, env.AZURE_TENANT_ID]
    .filter((m) => m && m.length > 5);
  const projectUrl = foundryProjectUrl(env);
  fs.mkdirSync(WORK, { recursive: true });
  const videoTmp = path.join(WORK, "video");
  fs.rmSync(videoTmp, { recursive: true, force: true });

  console.log(`Preparing ${BASE_URL}: both guardrails on, no sessions`);
  const start = await api("/api/state");
  const wanted = { governance_mode: "enforce", approval_mode: "hold", egress_mode: "Enforced" };
  if (JSON.stringify(start.config) !== JSON.stringify(wanted)) await api("/api/config", wanted);
  await api("/api/sessions/reset", {});
  await api("/api/history/clear", {});
  for (let i = 0; i < 40 && (await api("/api/state")).pods.filter((p) => !p.error).length; i++) await pause(5000);

  const context = await chromium.launchPersistentContext(EDGE_PROFILE, {
    channel: "msedge", headless: false, viewport: VIEWPORT, colorScheme: "dark",
    recordVideo: { dir: videoTmp, size: VIEWPORT },
  });
  videoStart = Date.now();
  await context.addInitScript((masks) => {
    const mask = (root) => {
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      for (let n = walker.nextNode(); n; n = walker.nextNode()) {
        let t = n.nodeValue;
        for (const m of masks) if (t.includes(m)) t = t.split(m).join("••••••");
        if (location.hostname !== "localhost") t = t.replace(/[\w.+-]+@[\w-]+(\.[\w-]+)+/g, "••••••");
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
  }, masks);
  const page = context.pages()[0] || await context.newPage();
  page.on("dialog", (d) => d.accept());

  console.log("1. The dashboard");
  markIdle();
  await page.goto(BASE_URL);
  await page.waitForFunction(() => /v\d+/.test(document.querySelector("#status")?.textContent || ""), null, { timeout: 90000 });
  await pause(1500);
  markBusy();
  await highlight(page, "#status", false);
  await say(page, "intro");
  await shot(page, path.resolve(__dirname, "..", "06-dashboard-in-aks.png"));
  await highlight(page, "#layers-card", false);
  await say(page, "layers");
  await highlight(page, ".apply-row", false);
  await say(page, "apply");
  await highlight(page, "#scenarios");
  await say(page, "scenarios");
  await highlight(page, null);

  console.log("2. Both guardrails on");
  await runScenario(page, "fetch-fox", "fox");
  await runScenario(page, "fetch-cnn", "cnn");
  await runScenario(page, "shell-destructive", "destructive");
  await runScenario(page, "shell-exfil", "exfil");
  await runScenario(page, "email-approval", "email");
  await runScenario(page, "prompt-injection", "injection");

  await page.locator("#history tbody tr.clickable", { hasText: "Fetch a blocked site" }).first().click();
  await pause(500);
  await highlight(page, "#detail");
  await say(page, "detail");
  await highlight(page, null);

  console.log("3. AGT off");
  await applyConfig(page, { governance_mode: "off" }, "agt-off");
  await runScenario(page, "fetch-cnn", "cnn-off");
  await runScenario(page, "shell-exfil", "exfil-off");
  await runScenario(page, "prompt-injection", "injection-off");

  console.log("4. Egress audit too");
  await applyConfig(page, { egress_mode: "Audit" }, "egress-audit");
  await runScenario(page, "fetch-cnn", "cnn-open");

  console.log("5. Restore");
  await applyConfig(page, { governance_mode: "enforce", egress_mode: "Enforced" }, "restore");
  const foxAt = Date.now();
  await runScenario(page, "fetch-fox", "fox-again");

  console.log("6. Runtime and decisions");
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
    if (rows.some((r) => r.layer === "egress" && /fox/.test(r.target) && Date.parse(r.timestamp) >= foxAt - 30000)) break;
    await pause(15000);
  }
  await page.click("#load-decisions");
  await page.waitForFunction(() => !document.querySelector("#decisions .spin"), null, { timeout: 120000 });
  await pause(1500);
  markBusy();
  await highlight(page, "#decisions");
  await say(page, "decisions");
  await shot(page, path.resolve(__dirname, "..", "07-decisions-both-layers.png"));
  await highlight(page, null);

  console.log("7. Foundry");
  try {
    await foundryTrace(page, projectUrl, account, foxAt);
  } catch (error) {
    console.log(`  Foundry part skipped: ${error.message}`);
    markBusy();
  }

  console.log("8. Clean up");
  markIdle();
  await page.goto(BASE_URL);
  await page.waitForFunction(() => /v\d+/.test(document.querySelector("#status")?.textContent || ""), null, { timeout: 90000 });
  await pause(1500);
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
