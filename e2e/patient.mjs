// End-to-end check of the online self-consultation on a phone-sized browser: register on /my with consent →
// OTP → start a consultation from home → questions → draft → the Vaidya approves → book a therapy → the plan shows
// the Vaidya's registration number → Prakriti card and consent management on /my → herb library.
// Prereqs: API on :8000 started with LLM_PROVIDER=scripted and ONLINE_CONSULTATIONS_ENABLED=true, web on :5173.
import { join } from "node:path";
import { BASE, OTP, answerQuestions, approveNewestDraft, bookAll, freshMobile, launch, logger, login, noSideScroll,
  say, shots } from "./lib.mjs";

const log = logger("patient");
const browser = await launch();

try {
  const ph = await (await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true })).newPage();
  await ph.goto(`${BASE}/my`);
  await ph.click("button[role=tab]:has-text('Register')");
  const mobile = freshMobile();
  await ph.fill("#m", mobile);
  await ph.fill("#n", "Meera Iyer");
  await ph.fill("#d", "1988-07-14");
  await ph.selectOption("#g", "female");
  const send = ph.locator("button:has-text('Send me a code')");
  if (await send.isEnabled()) throw new Error("registration allowed without consent");
  await ph.locator("fieldset.consent label.check", { hasText: "(required)" }).first().locator("input").check();
  await noSideScroll(ph, "registration");
  await ph.screenshot({ path: join(shots, "p1-register.png"), fullPage: true });
  await send.click();
  await ph.fill("#c", OTP);
  await ph.click("button:has-text('Continue')");
  await ph.waitForSelector("#sc-h");
  log(`registered ${mobile} with consent and signed in`);

  await ph.click("button:has-text('Start a new consultation')");
  await ph.waitForURL((u) => u.pathname.startsWith("/my/consult/"));
  await ph.waitForSelector(".msg.assistant");
  log("consultation started from home: " + (await ph.locator(".msg.assistant .bubble").last().innerText()).slice(0, 70));
  await say(ph, "I can't sleep well and feel stressed most days");
  const n = await answerQuestions(ph);
  await ph.waitForSelector(".banner.wait", { timeout: 30000 });
  await noSideScroll(ph, "the online consultation");
  await ph.screenshot({ path: join(shots, "p2-waiting.png"), fullPage: true });
  log(`answered ${n} questions; waiting for the Vaidya`);

  const dr = await login(await browser.newContext({ viewport: { width: 1440, height: 950 } }), "doctor@clinic.local");
  await approveNewestDraft(dr, { formulation: "Ashwagandha", dose: "1/2 tsp with warm milk at night, 6 weeks" });
  log("Vaidya approved with Ashwagandha");

  await ph.waitForSelector("text=approved your plan", { timeout: 20000 });
  if (await ph.locator(".chips.slots .chip:not(.quiet)").count()) {
    await bookAll(ph);
    log("patient booked therapy slots (held until the clinic confirms)");
  }
  await ph.waitForSelector(".banner.ok a", { timeout: 20000 });
  await ph.click(".banner.ok a");
  await ph.waitForURL((u) => u.pathname.startsWith("/my/visits/"));
  await ph.waitForSelector(".letter >> text=Reg. No.");
  await ph.waitForSelector(".letter >> text=Ashwagandha");
  await noSideScroll(ph, "the wellness plan");
  await ph.screenshot({ path: join(shots, "p3-plan.png"), fullPage: true });
  log("wellness plan shows the formulation and the Vaidya's registration number");

  await ph.goto(`${BASE}/my`);
  await ph.waitForSelector(".prakriti-card");
  log("Prakriti card: " + (await ph.locator(".prakriti-card").innerText()).replace(/\s+/g, " ").slice(0, 80));
  const marketing = ph.locator(".consent-list label.check").last().locator("input");
  const was = await marketing.isChecked();
  await marketing.click();
  await ph.waitForFunction((on) => {
    const boxes = document.querySelectorAll(".consent-list input[type=checkbox]");
    return boxes[boxes.length - 1]?.checked === on;
  }, !was, { timeout: 10000 });
  log(`consent toggled (${was ? "withdrawn" : "granted"}) from /my`);
  await ph.screenshot({ path: join(shots, "p4-my.png"), fullPage: true });

  await ph.goto(`${BASE}/my/library`);
  await ph.waitForSelector("text=Only on a Vaidya's prescription", { timeout: 15000 }).catch(async () => {
    // The formulation tab may need opening first
    await ph.click("button[role=tab]:has-text('Herbal')");
    await ph.waitForSelector("text=Only on a Vaidya's prescription");
  });
  await noSideScroll(ph, "the herb library");
  await ph.screenshot({ path: join(shots, "p5-library.png"), fullPage: true });
  log("herb library: formulations marked prescription-only");

  // A patient token must not open staff pages
  await ph.goto(`${BASE}/doctor`);
  await ph.waitForURL((u) => u.pathname.startsWith("/login") || u.pathname === "/my" || u.pathname === "/", { timeout: 10000 });
  log("staff pages are not open to the patient");
  console.log("PATIENT E2E PASS");
} catch (e) {
  console.error("PATIENT E2E FAIL:", e.message);
  process.exitCode = 1;
} finally {
  await browser.close();
}
