// Shared helpers for the browser checks. Uses system Chrome (or CHROME_PATH) with a fresh temp profile per run.
import { chromium } from "playwright-core";
import { existsSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

export const here = dirname(fileURLToPath(import.meta.url));
export const shots = join(here, "screenshots");
mkdirSync(shots, { recursive: true });
export const BASE = process.env.BASE_URL ?? "http://localhost:5173";
export const PW = "Demo@12345";
export const OTP = "123456"; // dev OTP (OTP_DEV_CODE) used by api-demo

const CHROME_CANDIDATES = [
  "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
  "/usr/bin/google-chrome",
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
];
export const CHROME = process.env.CHROME_PATH ?? CHROME_CANDIDATES.find((p) => existsSync(p)) ?? "/usr/bin/google-chrome";

export function logger(tag) {
  let step = 0;
  return (m) => console.log(`[${tag} ${String(++step).padStart(2, "0")}] ${m}`);
}

export const launch = (opts = {}) => chromium.launch({ executablePath: CHROME, headless: true, ...opts });

// A random mobile so each run makes a new patient (starts with 9, 10 digits).
export const freshMobile = () => "9" + String(Math.floor(Math.random() * 1e9)).padStart(9, "0");

export async function login(ctx, email) {
  const page = await ctx.newPage();
  await page.goto(`${BASE}/login`);
  await page.fill("#email", email);
  await page.fill("#password", PW);
  await page.click("button:has-text('Sign in')");
  await page.waitForURL((u) => !u.pathname.startsWith("/login"));
  return page;
}

const idle = (page, timeout = 30000) =>
  page.waitForFunction(() => !document.querySelector("#say")?.disabled, null, { timeout });

export async function say(page, text) {
  await page.fill("#say", text);
  await page.click("form.send-row button");
  await idle(page);
}

export const lastAssistant = (page) => page.locator(".msg.assistant .bubble").last().innerText();

export async function noSideScroll(page, what) {
  const o = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  if (o > 1) throw new Error(`${what} scrolls sideways on a phone by ${o}px`);
}

// Kiosk sign-in by mobile + OTP. A new number is asked for name, date of birth and gender.
export async function identify(page, mobile, profile = { name: "Asha Menon", dob: "12-05-1990", gender: "Female" }) {
  await say(page, mobile);
  await page.waitForSelector("input[placeholder='6-digit code']");
  await say(page, OTP);
  if (/full name/i.test(await lastAssistant(page))) {
    await say(page, profile.name);
    await say(page, profile.dob);
    await say(page, profile.gender);
  }
}

// Answers the questionnaire by tapping the first option each time ("No" / "None" for the safety questions, the
// first trait otherwise) until the questionnaire is over.
export async function answerQuestions(page, max = 40) {
  await page.waitForSelector(".question-head");
  for (let i = 0; i < max; i++) {
    if (!(await page.locator(".question-head").count())) return i;
    if (await page.locator(".banner.handed, .banner.emergency").count()) throw new Error("handed over during the questions");
    await page.locator(".chips .chip").first().click();
    await idle(page);
  }
  throw new Error(`questionnaire not finished after ${max} answers`);
}

// Taps the first offered time for each therapy until booking is over.
export async function bookAll(page, max = 6) {
  await page.waitForSelector(".chips.slots .chip:not(.quiet)", { timeout: 20000 });
  for (let i = 0; i < max && (await page.locator(".chips.slots .chip:not(.quiet)").count()); i++) {
    const before = await page.locator(".msg.assistant").count();
    await page.locator(".chips.slots .chip:not(.quiet)").first().click();
    await page.waitForFunction((n) => document.querySelectorAll(".msg.assistant").length > n, before, { timeout: 20000 });
    await page.waitForTimeout(400);
  }
}

// Doctor opens the newest draft in the queue, makes sure there's a therapy to book, adds a formulation with a dose,
// and approves.
export async function approveNewestDraft(dr, { formulation = "Triphala churna", dose = "1 tsp at bedtime with warm water, 4 weeks",
  therapy = "Abhyanga (full-body" } = {}) {
  await dr.goto(`${BASE}/doctor`);
  await dr.waitForSelector(".queue a:has-text('Draft plan awaiting approval')", { timeout: 30000 });
  await dr.locator(".queue a:has-text('Draft plan awaiting approval')").last().click();
  await dr.waitForSelector("text=Approve plan");
  const select = dr.locator("select[aria-label='Add from catalogue']");
  const add = async (name) => {
    const value = await select.locator("option", { hasText: name }).first().getAttribute("value");
    await select.selectOption(value);
    await dr.click("button:has-text('Add')");
  };
  const hasTherapy = await dr.locator(".editor-row .kd", { hasText: "Therap" }).count();
  if (therapy && !hasTherapy) await add(therapy);
  if (formulation) {
    await add(formulation);
    const approve = dr.locator("button:has-text('Approve with my changes')");
    if (await approve.isEnabled()) throw new Error("a formulation without a dose can be approved");
    await dr.fill(`input[aria-label='Dose and instructions for ${formulation}']`, dose);
  }
  const changed = dr.locator("button:has-text('Approve with my changes')");
  await ((await changed.count()) ? changed : dr.locator("button:has-text('Approve plan')")).click();
  await dr.waitForURL((u) => u.pathname === "/doctor");
}
