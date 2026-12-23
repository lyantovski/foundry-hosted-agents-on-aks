// Copyright (c) Microsoft Corporation. Licensed under the MIT License.
//
// Records the "LA trip" scenario: the travel concierge dashboard in dark mode,
// a live multi-agent request with sandbox pods starting on AKS, then the same
// agents, traces and session in the Microsoft Foundry portal, and back.
//
// Prerequisites:
// - The dashboard is reachable, for example:
//     kubectl -n travel-demo port-forward svc/travel-demo-dashboard 8080:80
// - The recorder's Edge profile is signed in to Foundry: node login-foundry.js <project-url>
// - Narration synthesized into .narration/la-trip:
//     ./synthesize-narration.ps1 -Narration narration-la-trip.json -OutDir .narration/la-trip
//
// Usage: node record-la-trip.js [dashboard-url]
// Writes .narration/la-trip/recording.webm, cues.json (cue times and cuts),
// reply.txt and trace.txt, and screenshots to ../screenshots-la-trip.

"use strict";

const fs = require("fs");
const path = require("path");
const { chromium } = require("playwright-core");

const BASE_URL = (process.argv[2] || process.env.DASHBOARD_URL || "http://localhost:8080").replace(/\/$/, "");
const FOUNDRY_PROJECT_URL = process.env.FOUNDRY_PROJECT_URL
  || "https://ai.azure.com/nextgen/r/owPg3PkWTEqK8eQPYWPhuw,hosted-agents-on-aks-rg,,aks-cog-sxfrxbytnvrbe,hosted-agents-aks";
const FOUNDRY_ACCOUNT = process.env.FOUNDRY_ACCOUNT || "admin@MngEnvMCAP948292.onmicrosoft.com";
const PROMPT = "Plan for me a visit in LA between 17.2-22.2 that will include must-see places, a little bit of shopping, and an LA basketball game (if there is one).";
const SPECIALISTS = ["travel-city-guide", "travel-itinerary-planner", "travel-budget-advisor"];

const WORK = path.join(__dirname, ".narration", "la-trip");
const SHOTS = path.resolve(__dirname, "..", "screenshots-la-trip");
const VIEWPORT = { width: 1440, height: 900 };

const NARRATION = Object.fromEntries(
  JSON.parse(fs.readFileSync(path.join(__dirname, "narration-la-trip.json"), "utf8")).map((e) => [e.id, e]),
);
const durationsFile = path.join(WORK, "durations.json");
const DURATIONS = fs.existsSync(durationsFile)
  ? JSON.parse(fs.readFileSync(durationsFile, "utf8").replace(/^\uFEFF/, "")) : {};

const pause = (ms) => new Promise((r) => setTimeout(r, ms));
const cues = [];
const cuts = [];
let videoStart = 0;
let idleFrom = null;
const now = () => Date.now() - videoStart;

// Long waits (model thinking, telemetry ingestion, pods starting) are cut from
// the final video, keeping a short moment at each end.
function markIdle() { idleFrom = now(); }
function markBusy() {
  if (idleFrom !== null && now() - idleFrom > 6000) cuts.push([idleFrom + 2000, now() - 1500]);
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
        "max-width:820px", "padding:12px 18px", "border-radius:12px", "background:rgba(12,14,22,.92)",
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

// Shows a caption and returns the time its narration ends. The caption stays
// for the narration's length plus a short gap (or the entry's holdMs).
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

async function highlight(page, selector) {
  await page.evaluate((sel) => {
    document.querySelectorAll("[data-demo-hl]").forEach((e) => { e.style.outline = ""; e.style.outlineOffset = ""; e.removeAttribute("data-demo-hl"); });
    const el = sel && document.querySelector(sel);
    if (el) {
      el.setAttribute("data-demo-hl", "");
      el.style.outline = "3px solid #ff9f1c";
      el.style.outlineOffset = "3px";
      if (!el.closest(".transcript")) el.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }, selector).catch(() => {});
  await pause(600);
}

async function shot(page, name) {
  await page.evaluate(() => {
    const c = document.getElementById("demo-caption"); if (c) c.dataset.o = c.style.opacity, c.style.opacity = "0";
    document.querySelectorAll("[data-demo-hl]").forEach((e) => { e.dataset.ol = e.style.outline; e.style.outline = ""; });
  }).catch(() => {});
  await pause(350);
  await page.screenshot({ path: path.join(SHOTS, `${name}.png`) });
  await page.evaluate(() => {
    const c = document.getElementById("demo-caption"); if (c) c.style.opacity = c.dataset.o || "1";
    document.querySelectorAll("[data-demo-hl]").forEach((e) => { e.style.outline = e.dataset.ol; });
  }).catch(() => {});
  console.log(`  screenshot ${name}.png`);
}

async function tab(page, name) {
  await page.click(`.tab[data-tab="${name}"]`);
  await pause(1000);
}

async function demoSandboxes(page) {
  return page.evaluate(() => {
    const card = [...document.querySelectorAll("#cluster .card")].find((c) => /Agent sandbox pods/.test(c.innerText));
    if (!card) return [];
    return [...card.querySelectorAll("tr td:first-child b")].map((b) => b.textContent.trim()).filter((n) => n.startsWith("travel-"));
  });
}

async function smoothScroll(page, selector, to, ms) {
  await page.evaluate(({ selector, to, ms }) => new Promise((resolve) => {
    const el = document.querySelector(selector);
    const from = el.scrollTop; const start = performance.now();
    const step = (t) => {
      const k = Math.min(1, (t - start) / ms); const ease = k < 0.5 ? 2 * k * k : 1 - Math.pow(-2 * k + 2, 2) / 2;
      el.scrollTop = from + (to - from) * ease;
      if (k < 1) requestAnimationFrame(step); else resolve();
    };
    requestAnimationFrame(step);
  }), { selector, to, ms });
}

async function foundrySignIn(page) {
  for (let i = 0; i < 40; i++) {
    if (page.url().startsWith("https://login.microsoftonline.com")) {
      const tile = page.locator(`text=${FOUNDRY_ACCOUNT}`).first();
      if (await tile.isVisible().catch(() => false)) await tile.click().catch(() => {});
    } else if (page.url().startsWith("https://ai.azure.com")) return;
    await pause(1500);
  }
  throw new Error("Couldn't sign in to Foundry. Run login-foundry.js first.");
}

async function resetDemoSessions() {
  const res = await fetch(`${BASE_URL}/api/demo/reset-sessions`, { method: "POST" });
  if (!res.ok) throw new Error(`Dashboard not reachable or reset failed: HTTP ${res.status}`);
  for (let i = 0; i < 36; i++) {
    const cluster = await (await fetch(`${BASE_URL}/api/cluster`)).json();
    const left = (cluster.kubernetes?.pods || []).filter((p) => p.is_sandbox && p.agent?.agent_name?.startsWith("travel-"));
    if (!left.length) return;
    await pause(5000);
  }
  console.log("  demo sandbox pods are still shutting down; continuing");
}

(async () => {
  fs.mkdirSync(WORK, { recursive: true });
  fs.mkdirSync(SHOTS, { recursive: true });
  const videoTmp = path.join(WORK, "video");
  fs.rmSync(videoTmp, { recursive: true, force: true });

  console.log(`Resetting demo sessions at ${BASE_URL}`);
  await resetDemoSessions();

  const context = await chromium.launchPersistentContext(path.join(__dirname, ".edge-profile"), {
    channel: "msedge", headless: false, viewport: VIEWPORT, colorScheme: "dark",
    recordVideo: { dir: videoTmp, size: VIEWPORT },
  });
  videoStart = Date.now();
  await context.addInitScript(() => {
    if (location.hostname === "localhost" || location.hostname === "127.0.0.1") {
      try { localStorage.setItem("theme", "dark"); } catch { /* ignore */ }
    }
  });
  const page = context.pages()[0] || await context.newPage();
  page.on("dialog", (d) => d.accept());

  console.log("1. Chat, nothing running");
  markIdle();
  await page.goto(`${BASE_URL}/#chat`);
  await page.waitForSelector('#chat-agent option[value="travel-concierge"]', { state: "attached", timeout: 60000 });
  await page.selectOption("#chat-agent", "travel-concierge");
  await pause(1500);
  await say(page, "intro");
  await shot(page, "01-chat-ready");

  await tab(page, "cluster");
  await page.click("#refresh-cluster");
  await pause(2500);
  await highlight(page, "#cluster .card:last-child");
  await say(page, "zero-pods");
  await shot(page, "02-cluster-no-sandboxes");
  await highlight(page, null);

  console.log("2. Send the request");
  await tab(page, "chat");
  let end = await cue(page, "prompt");
  await page.click("#chat-input");
  await page.type("#chat-input", PROMPT, { delay: 32 });
  await until(page, end);
  await page.click("#chat-send");
  const sentAt = Date.now();
  await pause(800);
  await say(page, "cold-start");
  await shot(page, "03-request-sent");

  console.log("3. Watch the sandboxes start");
  await tab(page, "cluster");
  await page.evaluate(() => {
    window.__demoRefresh = setInterval(() => {
      if (document.querySelector('.tab.active')?.dataset.tab === "cluster") document.getElementById("refresh-cluster").click();
    }, 2500);
  });
  await say(page, "watch");
  const shown = new Set();
  const replied = () => page.evaluate(() => document.querySelectorAll(".msg.agent").length > 0
    && !document.querySelector(".msg .thinking"));
  markIdle();
  const deadline = Date.now() + 5 * 60000;
  while (Date.now() < deadline && !shown.has("all-pods")) {
    const pods = await demoSandboxes(page);
    const specialists = SPECIALISTS.filter((s) => pods.includes(s));
    if (!shown.has("concierge-pod") && pods.includes("travel-concierge")) {
      shown.add("concierge-pod");
      await highlight(page, "#cluster .card:last-child");
      await say(page, "concierge-pod");
      await shot(page, "04-concierge-sandbox");
      markIdle();
    } else if (!shown.has("specialist-pods") && specialists.length > 0 && shown.has("concierge-pod")) {
      shown.add("specialist-pods");
      await say(page, "specialist-pods");
      markIdle();
    } else if (specialists.length === SPECIALISTS.length && shown.has("specialist-pods")) {
      shown.add("all-pods");
      await shot(page, "05-four-sandboxes");
      await say(page, "all-pods");
    } else if (await replied()) {
      break;
    } else {
      await pause(1000);
    }
  }
  await highlight(page, null);

  console.log("4. The reply");
  markIdle();
  await page.waitForFunction(() => document.querySelectorAll(".msg.agent, .msg.error").length > 0
    && !document.querySelector(".msg .thinking"), null, { timeout: 6 * 60000, polling: 1000 });
  if (await page.locator(".msg.error").count()) throw new Error(`The agent failed: ${await page.locator(".msg.error").innerText()}`);
  await page.evaluate(() => clearInterval(window.__demoRefresh));
  await tab(page, "chat");
  const replyText = await page.locator(".msg.agent").last().innerText();
  fs.writeFileSync(path.join(WORK, "reply.txt"), replyText);
  console.log(`  reply after ${Math.round((Date.now() - sentAt) / 1000)}s`);
  await page.evaluate(() => {
    const t = document.querySelector(".transcript"); const r = [...t.querySelectorAll(".msg.agent")].pop();
    t.scrollTop = r.offsetTop - 12;
  });
  await say(page, "reply");
  await shot(page, "06-reply");

  const maxScroll = await page.evaluate(() => { const t = document.querySelector(".transcript"); return t.scrollHeight - t.clientHeight; });
  const gameTop = await page.evaluate(() => {
    const t = document.querySelector(".transcript"); const r = [...t.querySelectorAll(".msg.agent")].pop();
    const el = [...r.querySelectorAll("li, p, tr, h4")].find((e) => /basketball|lakers|clippers|nba|crypto\.com arena|intuit dome/i.test(e.textContent));
    if (!el) return null;
    el.setAttribute("data-demo-game", "");
    return el.getBoundingClientRect().top - t.getBoundingClientRect().top + t.scrollTop;
  });
  end = await cue(page, "reply-scroll");
  const scrollTarget = Math.max(0, Math.min(maxScroll, (gameTop ?? maxScroll) - 260));
  await smoothScroll(page, ".transcript", scrollTarget, Math.max(4000, NARRATION["reply-scroll"].holdMs - 2500));
  await until(page, end);

  if (gameTop !== null) {
    await page.evaluate((top) => { const t = document.querySelector(".transcript"); t.scrollTop = Math.max(0, top - t.clientHeight / 2 + 40); }, gameTop);
    await highlight(page, "[data-demo-game]");
  }
  await say(page, "reply-game");
  await shot(page, "07-reply-basketball");
  await highlight(page, null);

  await smoothScroll(page, ".transcript", maxScroll, 1500);
  await highlight(page, ".msg.agent:last-child .meta");
  await say(page, "reply-meta");
  await shot(page, "08-reply-details");
  await highlight(page, null);

  console.log("5. Overview and agents");
  await tab(page, "overview");
  await pause(1500);
  await highlight(page, ".architecture");
  await say(page, "overview");
  await shot(page, "09-overview-active");
  await highlight(page, null);
  await tab(page, "agents");
  await pause(1500);
  await say(page, "agents");
  await shot(page, "10-agents");

  console.log("6. Foundry");
  markIdle();
  await page.goto(`${FOUNDRY_PROJECT_URL}/build/agents`);
  await foundrySignIn(page);
  await page.getByRole("link", { name: "travel-concierge", exact: true }).first().waitFor({ timeout: 120000 });
  await pause(2500);
  await say(page, "foundry-list");
  await shot(page, "11-foundry-agents");

  end = await cue(page, "foundry-agent");
  await page.getByRole("link", { name: "travel-concierge", exact: true }).first().click();
  await page.getByRole("tab", { name: "Traces" }).waitFor({ timeout: 60000 });
  await pause(1500);
  await page.getByRole("tab", { name: "Traces" }).click();
  await until(page, end);

  // Wait for the new trace to be ingested, reloading the list.
  markIdle();
  const sentDate = new Date(sentAt - 90000);
  const traceDeadline = Date.now() + 8 * 60000;
  let found = false;
  while (Date.now() < traceDeadline) {
    await page.locator('[role="row"]').nth(1).waitFor({ timeout: 45000 }).catch(() => {});
    const created = await page.locator('[role="row"]').nth(1).innerText().catch(() => "");
    const m = created.match(/(\d{1,2}\/\d{1,2}\/\d{2}),\s*(\d{1,2}:\d{2}:\d{2}\s*[AP]M)/);
    if (m) {
      const [mo, d, y] = m[1].split("/").map(Number);
      const when = new Date(`${2000 + y}-${String(mo).padStart(2, "0")}-${String(d).padStart(2, "0")} ${m[2]}`);
      if (when >= sentDate) { found = true; break; }
    }
    await pause(20000);
    await page.reload();
    await foundrySignIn(page);
  }
  if (!found) console.log("  the new trace didn't appear in time; showing the latest trace");
  await pause(2000);
  await highlight(page, '[role="row"]:nth-child(2)');
  await say(page, "foundry-traces");
  await shot(page, "12-foundry-traces");
  await highlight(page, null);

  await page.locator('[role="row"]').nth(1).locator("a, button").first().click();
  markIdle();
  await page.getByRole("tab", { name: "Trajectories" }).waitFor({ timeout: 60000 }).catch(() => {});
  await pause(6000);
  fs.writeFileSync(path.join(WORK, "trace.txt"), await page.locator('[role="dialog"]').first().innerText().catch(() => ""));
  await say(page, "trace-detail");
  await shot(page, "13-foundry-trace");

  await page.keyboard.press("Escape");
  await pause(1500);
  await page.getByRole("tab", { name: "Session view" }).click();
  await pause(5000);
  await say(page, "foundry-session");
  await shot(page, "14-foundry-session");

  console.log("7. Back to the dashboard");
  await page.goto(`${BASE_URL}/#cluster`);
  await page.waitForSelector("#cluster .card", { timeout: 60000 });
  await pause(2500);
  end = await cue(page, "back");
  await pause(2000);
  await highlight(page, "#reset-sessions");
  await page.click("#reset-sessions");
  await until(page, end);
  await highlight(page, null);
  markIdle();
  for (let i = 0; i < 60; i++) {
    await page.click("#refresh-cluster");
    await pause(3000);
    if (!(await demoSandboxes(page)).length) break;
  }
  await say(page, "pods-gone");
  await shot(page, "15-sandboxes-released");
  await tab(page, "overview");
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
