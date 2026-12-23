// Copyright (c) Microsoft Corporation. Licensed under the MIT License.
//
// Drives the travel concierge dashboard through the demo flow in Microsoft
// Edge, recording a captioned video and a screenshot of each step into
// 02-travel-multi-agent/media. The dashboard must be reachable, for example with:
//   kubectl -n travel-demo port-forward svc/travel-demo-dashboard 8080:80
// Usage: node record-walkthrough.js [dashboard-url]

"use strict";

const fs = require("fs");
const path = require("path");
const { chromium } = require("playwright-core");

const BASE_URL = (process.argv[2] || process.env.DASHBOARD_URL || "http://localhost:8080").replace(/\/$/, "");
const MEDIA_DIR = path.resolve(__dirname, "..");
const SHOTS_DIR = path.join(MEDIA_DIR, "screenshots");
const VIDEO_TMP = path.join(__dirname, ".video");
const VIEWPORT = { width: 1440, height: 900 };
const FIRST_PROMPT = "Plan a 3-day trip to Tel Aviv for a couple who love food and the beach, on a mid-range budget.";
const FOLLOW_UP = "Make day 3 more relaxed and keep it cheaper.";

const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

const NARRATION = Object.fromEntries(
  JSON.parse(fs.readFileSync(path.join(__dirname, "narration.json"), "utf8")).map((e) => [e.id, e]),
);
const DURATIONS_FILE = path.join(__dirname, ".narration", "durations.json");
const DURATIONS = fs.existsSync(DURATIONS_FILE) ? JSON.parse(fs.readFileSync(DURATIONS_FILE, "utf8").replace(/^\uFEFF/, "")) : {};
const cues = [];
let videoStart = 0;

// Shows a caption and holds it for at least `ms`, or the length of its
// narration plus a short gap. Records the cue time for the audio track.
async function caption(page, id, ms = 4500) {
  const { title, body } = NARRATION[id];
  await page.evaluate(({ title, body }) => {
    let el = document.getElementById("demo-caption");
    if (!el) {
      el = document.createElement("div");
      el.id = "demo-caption";
      el.style.cssText = [
        "position:fixed", "left:50%", "bottom:28px", "transform:translateX(-50%)", "z-index:9999",
        "max-width:880px", "padding:14px 20px", "border-radius:12px", "background:rgba(17,20,30,.92)",
        "color:#fff", "font:15px/1.45 'Segoe UI',sans-serif", "box-shadow:0 8px 30px rgba(0,0,0,.35)",
        "pointer-events:none", "transition:opacity .25s",
      ].join(";");
      document.body.appendChild(el);
    }
    el.innerHTML = `<div style="font-weight:600;font-size:16px;margin-bottom:4px">${title}</div><div>${body}</div>`;
    el.style.opacity = "1";
  }, { title, body });
  const holdMs = Math.max(ms, (DURATIONS[id] || 0) + 700);
  cues.push({ id, offsetMs: Date.now() - videoStart, holdMs });
  await pause(holdMs);
}

async function highlight(page, selector) {
  await page.evaluate((sel) => {
    document.querySelectorAll("[data-demo-highlight]").forEach((e) => {
      e.style.outline = ""; e.removeAttribute("data-demo-highlight");
    });
    const el = sel && document.querySelector(sel);
    if (el) {
      el.setAttribute("data-demo-highlight", "");
      el.style.outline = "3px solid #ff9f1c";
      el.style.outlineOffset = "4px";
      if (!el.closest(".transcript")) el.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }, selector);
  await pause(700);
}

// Screenshots hide the caption and highlight so they stay clean for the docs.
async function shot(page, name, options = {}) {
  await page.evaluate(() => {
    const c = document.getElementById("demo-caption");
    if (c) c.style.opacity = "0";
    document.querySelectorAll("[data-demo-highlight]").forEach((e) => { e.dataset.o = e.style.outline; e.style.outline = ""; });
  });
  await pause(350);
  const file = path.join(SHOTS_DIR, `${name}.png`);
  if (options.locator) await options.locator.screenshot({ path: file });
  else await page.screenshot({ path: file, fullPage: !!options.fullPage });
  await page.evaluate(() => {
    const c = document.getElementById("demo-caption");
    if (c) c.style.opacity = "1";
    document.querySelectorAll("[data-demo-highlight]").forEach((e) => { e.style.outline = e.dataset.o; });
  });
  console.log(`  screenshot ${name}.png`);
}

async function tab(page, name) {
  await page.click(`.tab[data-tab="${name}"]`);
  await pause(900);
}

async function waitForReply(page, previousCount) {
  await page.waitForFunction(
    (n) => document.querySelectorAll(".msg.agent, .msg.error").length > n
      && !document.querySelector(".msg .thinking"),
    previousCount,
    { timeout: 300000, polling: 1000 },
  );
  const failed = await page.locator(".msg.error").count();
  if (failed) throw new Error(`The agent returned an error: ${await page.locator(".msg.error").last().innerText()}`);
}

async function sendPrompt(page, text) {
  const before = await page.locator(".msg.agent").count();
  await page.fill("#chat-input", "");
  await page.type("#chat-input", text, { delay: 18 });
  await pause(500);
  await page.click("#chat-send");
  return before;
}

async function scrollTranscriptToLastReply(page) {
  // Scroll inside the transcript so the reply's latency and specialist chips are
  // in view, keeping the page header visible.
  await page.evaluate(() => {
    window.scrollTo(0, 0);
    const transcript = document.querySelector(".transcript");
    const replies = transcript.querySelectorAll(".msg.agent");
    const last = replies[replies.length - 1];
    if (last) transcript.scrollTop = last.offsetTop + last.offsetHeight - transcript.clientHeight + 16;
  });
  await pause(500);
}

(async () => {
  fs.mkdirSync(SHOTS_DIR, { recursive: true });
  fs.mkdirSync(path.join(__dirname, ".narration"), { recursive: true });
  fs.rmSync(VIDEO_TMP, { recursive: true, force: true });

  console.log(`Resetting demo sessions at ${BASE_URL}`);
  const reset = await fetch(`${BASE_URL}/api/demo/reset-sessions`, { method: "POST" });
  if (!reset.ok) throw new Error(`Dashboard not reachable or reset failed: HTTP ${reset.status}`);
  const { deleted, errors } = await reset.json();
  console.log(`  deleted ${deleted} session(s)${errors.length ? `; errors: ${errors.join("; ")}` : ""}`);
  // Wait for Foundry to remove the demo sandbox pods, up to two minutes.
  for (let i = 0; i < 24; i++) {
    await pause(5000);
    const cluster = await (await fetch(`${BASE_URL}/api/cluster`)).json();
    const left = (cluster.kubernetes?.pods || []).filter((p) => p.is_sandbox && p.agent?.agent_name?.startsWith("travel-"));
    if (!left.length) break;
    if (i === 23) console.log(`  ${left.length} demo sandbox pod(s) still shutting down; continuing`);
  }

  const browser = await chromium.launch({ channel: "msedge" });
  const context = await browser.newContext({
    viewport: VIEWPORT,
    colorScheme: "light",
    recordVideo: { dir: VIDEO_TMP, size: VIEWPORT },
  });
  await context.addInitScript(() => {
    try { if (!sessionStorage.getItem("demo-init")) { localStorage.setItem("theme", "light"); sessionStorage.setItem("demo-init", "1"); } } catch { /* ignore */ }
  });
  const page = await context.newPage();
  videoStart = Date.now();

  console.log("1. Overview");
  await page.goto(`${BASE_URL}/#overview`);
  await page.waitForSelector(".kpi");
  await pause(2500);
  await caption(page, "intro");
  await shot(page, "01-overview");
  await highlight(page, "#kpis");
  await caption(page, "status");
  await highlight(page, ".architecture");
  await caption(page, "architecture", 6000);
  await shot(page, "02-architecture", { locator: page.locator(".card").filter({ has: page.locator(".architecture") }) });
  await highlight(page, ".team");
  await caption(page, "team", 6000);
  await shot(page, "03-agent-team", { locator: page.locator(".card").filter({ has: page.locator(".team") }) });
  await highlight(page, null);

  console.log("2. Agents");
  await tab(page, "agents");
  await caption(page, "agents");
  await shot(page, "04-agents");
  const concierge = page.locator(".agent-card").filter({ has: page.locator("h3", { hasText: /^travel-concierge$/ }) });
  await concierge.locator("summary").click();
  await pause(600);
  await highlight(page, ".agent-card details[open]");
  await caption(page, "details", 6000);
  await shot(page, "05-agent-details", { locator: concierge });
  await highlight(page, null);

  console.log("3. Cluster before");
  await tab(page, "cluster");
  await caption(page, "cluster", 5500);
  await shot(page, "06-cluster-before", { fullPage: true });
  await highlight(page, "#cluster .card:last-child");
  await caption(page, "no-pods");
  await highlight(page, null);

  console.log("4. Chat with the concierge");
  await tab(page, "chat");
  await page.selectOption("#chat-agent", "travel-concierge");
  await caption(page, "try-it");
  let before = await sendPrompt(page, FIRST_PROMPT);
  await caption(page, "cold-start", 6000);
  await shot(page, "07-chat-thinking");
  await caption(page, "waiting", 2000);
  await waitForReply(page, before);
  await pause(1500);
  await scrollTranscriptToLastReply(page);
  await highlight(page, ".msg.agent:last-child .meta");
  await caption(page, "reply", 6000);
  await shot(page, "08-chat-reply");
  await highlight(page, null);

  console.log("5. Cluster after");
  await tab(page, "cluster");
  await page.click("#refresh-cluster");
  await pause(3500);
  const pods = page.locator("#cluster .card").filter({ hasText: "Agent sandbox pods" });
  await highlight(page, "#cluster .card:last-child");
  await caption(page, "pods", 6500);
  await shot(page, "09-cluster-after", { locator: pods });
  await highlight(page, null);

  console.log("6. Follow-up");
  await tab(page, "chat");
  before = await sendPrompt(page, FOLLOW_UP);
  await caption(page, "follow-up", 3000);
  await waitForReply(page, before);
  await pause(1500);
  await scrollTranscriptToLastReply(page);
  await highlight(page, ".msg.agent:last-child .meta");
  await caption(page, "warm", 5000);
  await shot(page, "10-chat-follow-up");
  await highlight(page, null);

  console.log("7. Overview after");
  await tab(page, "overview");
  await pause(3000);
  await highlight(page, ".architecture");
  await caption(page, "overview-active", 5500);
  await shot(page, "11-overview-active");
  await highlight(page, null);

  console.log("8. Dark mode");
  await highlight(page, "#theme-toggle");
  await caption(page, "dark", 3000);
  await page.click("#theme-toggle");
  await pause(1200);
  await highlight(page, null);
  await caption(page, "outro", 5500);
  await shot(page, "12-dark-mode");

  const video = page.video();
  await context.close();
  await browser.close();
  const target = path.join(__dirname, ".narration", "walkthrough.webm");
  fs.rmSync(target, { force: true });
  fs.renameSync(await video.path(), target);
  fs.writeFileSync(path.join(__dirname, ".narration", "cues.json"), JSON.stringify(cues, null, 2));
  fs.rmSync(VIDEO_TMP, { recursive: true, force: true });
  console.log(`Silent video saved to ${target}. Run build-video.ps1 to add the narration.`);
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
