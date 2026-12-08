// Screenshot every screen and state of the built mockup (dist/index.html, opened from disk) in light
// and dark.  Usage: node scripts/shots.mjs <out-dir> [only-substring]
// CHROMIUM may name a Chromium binary (else Playwright's own build, else the newest one installed under
// ~/.cache/ms-playwright or $PLAYWRIGHT_BROWSERS_PATH: Playwright cleans the build it pinned once a newer one
// is installed).
import { chromium } from "playwright";
import { existsSync, mkdirSync, readdirSync } from "node:fs";
import { homedir } from "node:os";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const out = resolve(process.argv[2] ?? "shots");
const only = process.argv[3];
mkdirSync(out, { recursive: true });
const page0 = pathToFileURL(resolve("dist/index.html")).href;

const shots = [
  ["01-new-run", "#/new", async () => {}],
  ["02-new-run-filled", "#/new", async (p) => {
    await p.fill("#q", "Is the IXPE polarization of 4U 1630-47 energy dependent in the 2023 observations?");
    await p.fill("#ctx", "The 2023 observations are calibrated with CALDB 20240125.");
  }],
  ["03-new-run-seat-form", "#/new", async (p) => {
    await p.locator(".react-flow__node", { hasText: "analyst_lead" }).first().click();
  }],
  ["04-new-run-check-errors", "#/new", async (p) => {
    await p.getByRole("button", { name: "Load" }).click();
    await p.getByRole("menuitem", { name: "From a file…" }).click();
    await p.getByRole("button", { name: "Check" }).click();
    await p.waitForTimeout(900);
  }],
  ["05-new-run-seat-errors", "#/new", async (p) => {
    await p.getByRole("button", { name: "Load" }).click();
    await p.getByRole("menuitem", { name: "From a file…" }).click();
    await p.getByRole("button", { name: "Check" }).click();
    await p.waitForTimeout(900);
    await p.locator(".react-flow__node", { hasText: /^timing/ }).first().click();
  }],
  ["06-new-run-load-menu", "#/new", async (p) => {
    await p.getByRole("button", { name: "Load" }).click();
    await p.getByRole("menuitem", { name: "From a past run" }).hover();
    await p.waitForTimeout(300);
  }],
  ["07-duplicate-running", "#/new", async (p) => {
    await p.getByRole("button", { name: "Load" }).click();
    await p.getByRole("menuitem", { name: "From a past run" }).hover();
    await p.getByRole("menuitem", { name: /Cyg X-1/ }).click();
    await p.getByRole("button", { name: "Launch" }).click();
    await p.waitForTimeout(1000);
  }],
  ["08-duplicate-ended", "#/new", async (p) => {
    await p.getByRole("button", { name: "Load" }).click();
    await p.getByRole("menuitem", { name: "From a past run" }).hover();
    await p.getByRole("menuitem", { name: /MAXI J1820/ }).click();
    await p.getByRole("button", { name: "Launch" }).click();
    await p.waitForTimeout(1000);
  }],
  ["09-run-live", "#/run/a3f9c2e1", async () => {}],
  ["10-run-live-box-tooltip", "#/run/a3f9c2e1", async (p) => {
    await p.locator("button[data-box=paper]").first().hover();
    await p.waitForTimeout(500);
  }],
  ["11-run-live-slash", "#/run/a3f9c2e1", async (p) => {
    await p.getByPlaceholder("Answer the reviewer…").fill("/");
  }],
  ["12-run-live-answered", "#/run/a3f9c2e1", async (p) => {
    await p.getByPlaceholder("Answer the reviewer…").fill("Limit it to 2023 and 2024; mention the 2022 data as a caveat.");
    await p.keyboard.press("Enter");
    await p.waitForTimeout(300);
  }],
  ["13-run-stop-confirm", "#/run/a3f9c2e1", async (p) => {
    await p.locator("header").getByRole("button", { name: "Stop" }).click();
  }],
  ["14-session-working", "#/run/a3f9c2e1/pol_energy", async (p) => {
    await p.getByRole("button", { name: /xspec_utils\.load_data/ }).click();
  }],
  ["15-session-lead", "#/run/a3f9c2e1/analyst_lead", async () => {}],
  ["16-session-stopped", "#/run/a3f9c2e1/nicer_xcheck", async () => {}],
  ["17-session-failed", "#/run/a3f9c2e1/archival_cmp", async () => {}],
  ["18-session-link", "#/run/a3f9c2e1/analyst_lead_l1", async () => {}],
  ["19-run-starting", "#/run/e5512b07", async () => {}],
  ["20-run-finished", "#/run/7be10144", async () => {}],
  ["21-run-finished-report-menu", "#/run/7be10144", async (p) => {
    await p.getByRole("button", { name: /Report/ }).first().click();
  }],
  ["22-run-stopped", "#/run/91aa07d3", async () => {}],
  ["23-run-stopped-resume", "#/run/91aa07d3", async (p) => {
    await p.locator("header").getByRole("button", { name: "Resume" }).click();
  }],
  ["24-run-failed", "#/run/c0d4e8a9", async () => {}],
  ["25-run-died", "#/run/2f6e3b10", async () => {}],
  ["26-session-steered", "#/run/a3f9c2e1/spectral_fit", async (p) => {
    await p.getByPlaceholder("Steer spectral_fit…").fill("Fix N_H to the librarian's value and note it as a choice.");
    await p.keyboard.press("Enter");
    await p.waitForTimeout(300);
  }],
  ["27-session-overseer", "#/run/a3f9c2e1/overseer", async () => {}],
  ["28-launched", "#/new", async (p) => {
    await p.fill("#q", "Does the X-ray polarization of Swift J1727.8-1613 rotate during its 2023 hard state?");
    await p.getByRole("button", { name: "Launch" }).click();
    await p.waitForTimeout(1200);
  }],
  ["29-sidebar-empty-session", "#/run/e5512b07/analyst_lead", async () => {}],
];

const builds = process.env.PLAYWRIGHT_BROWSERS_PATH || `${homedir()}/.cache/ms-playwright`;
const newest = existsSync(builds) && readdirSync(builds).filter((n) => /^chromium-\d+$/.test(n)).sort((a, b) => b.slice(9) - a.slice(9))[0];
const executablePath = process.env.CHROMIUM || (existsSync(chromium.executablePath()) ? undefined : newest && `${builds}/${newest}/chrome-linux64/chrome`);
const browser = await chromium.launch(executablePath ? { executablePath } : {});
const errors = [];
for (const theme of ["light", "dark"]) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1, colorScheme: theme });
  for (const [name, hash, act] of shots) {
    if (only && !name.includes(only)) continue;
    const p = await ctx.newPage();
    p.on("pageerror", (e) => errors.push(`${name}: ${e.message}`));
    p.on("console", (m) => m.type() === "error" && errors.push(`${name}: ${m.text()}`));
    await p.addInitScript((t) => localStorage.setItem("ar-theme", t), theme);
    await p.goto(`${page0}${hash}`);
    await p.waitForSelector(".react-flow__node");
    await p.waitForTimeout(350);
    try {
      await act(p);
    } catch (e) {
      errors.push(`${name}: action failed: ${e.message.split("\n")[0]}`);
    }
    await p.waitForTimeout(250);
    await p.screenshot({ path: `${out}/${name}-${theme}.png` });
    await p.close();
  }
  await ctx.close();
}
await browser.close();
console.log(errors.length ? errors.join("\n") : "no page errors");
