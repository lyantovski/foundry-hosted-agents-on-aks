// Copyright (c) Microsoft Corporation. Licensed under the MIT License.
//
// Opens Microsoft Edge with the recorder's own profile (.edge-profile, ignored
// by Git) so you can sign in to the Foundry portal once. The recorder reuses
// that sign-in to show the agents and traces in Foundry.
// Usage: node login-foundry.js <foundry-project-url> [timeout-minutes]

"use strict";

const path = require("path");
const { chromium } = require("playwright-core");

const URL = process.argv[2];
const TIMEOUT_MIN = Number(process.argv[3] || 20);
if (!URL) { console.error("Usage: node login-foundry.js <foundry-project-url> [timeout-minutes]"); process.exit(2); }

(async () => {
  const context = await chromium.launchPersistentContext(path.join(__dirname, ".edge-profile"), {
    channel: "msedge", headless: false, viewport: null, args: ["--start-maximized"],
  });
  const page = context.pages()[0] || await context.newPage();
  await page.goto(URL);
  console.log(`Sign in to Foundry in the Edge window. Waiting up to ${TIMEOUT_MIN} minutes...`);
  const deadline = Date.now() + TIMEOUT_MIN * 60000;
  while (Date.now() < deadline) {
    await page.waitForTimeout(5000);
    const url = page.url();
    if (url.startsWith("https://ai.azure.com/") && await page.locator("text=/travel-concierge/i").first().isVisible().catch(() => false)) {
      console.log("Signed in: the project's agents are visible.");
      await page.waitForTimeout(3000);
      await context.close();
      return;
    }
  }
  await context.close();
  console.error("Timed out waiting for sign-in.");
  process.exit(1);
})().catch((e) => { console.error(e); process.exit(1); });
