// End-to-end check of the clinic-kiosk consultation in a real browser (system Chrome, separate temp profile):
// consent → mobile + OTP → concern → health history, Prakriti and Vikriti questions → dosha results and draft →
// the Vaidya adds a formulation and approves → therapy booking → summary with the Vaidya's registration number →
// therapy-room calendar and records. Then the safety paths: a red-flag symptom and a request for a person.
// Prereqs: API on :8000 started with LLM_PROVIDER=scripted (make api-demo), web on :5173; then: node e2e/run.mjs
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { BASE, answerQuestions, approveNewestDraft, bookAll, freshMobile, identify, lastAssistant, launch, logger,
  login, say, shots } from "./lib.mjs";

const log = logger("e2e");
const browser = await launch();
const startSession = async (page) => {
  await page.goto(`${BASE}/`);
  await page.check("text=I agree to an AI-assisted consultation");
  await page.check("text=I agree that the conversation");
  await page.click("button:has-text('Start consultation')");
  await page.waitForSelector(".msg.assistant");
};

try {
  const opCtx = await browser.newContext({ viewport: { width: 1366, height: 900 } });
  const op = await login(opCtx, "operator@clinic.local");
  log("operator signed in");
  await op.screenshot({ path: join(shots, "01-consent.png") });
  await startSession(op);
  if (await op.locator("button.shutter, video").count()) throw new Error("a camera is still shown");
  log("session started: " + (await lastAssistant(op)).slice(0, 60));

  const mobile = freshMobile();
  await identify(op, mobile);
  writeFileSync(join(shots, ".last-kiosk-patient"), mobile); // chats.mjs uses this patient
  log(`identified new patient ${mobile}: ` + (await lastAssistant(op)).slice(0, 60));
  await say(op, "I have bloating and acidity after meals");
  await op.waitForSelector(".question-head");
  await op.waitForSelector(".sections");
  await op.screenshot({ path: join(shots, "02-questions.png") });
  log("questionnaire started: " + (await op.locator(".question-head").innerText()).replace(/\s+/g, " "));

  const n = await answerQuestions(op);
  await op.waitForSelector(".banner.wait", { timeout: 30000 });
  await op.screenshot({ path: join(shots, "03-dosha-and-draft.png") });
  log(`answered ${n} questions; dosha result + draft shown, waiting for the Vaidya`);

  await op.click("button[role=tab]:has-text('Results')");
  await op.waitForSelector(".results .dosha");
  if (await op.locator(".results").getByText("Triphala").count()) throw new Error("the AI draft contains a formulation");
  await op.waitForTimeout(500);
  await op.screenshot({ path: join(shots, "04-results.png"), fullPage: true });
  log("results tab shows the dosha profile and a draft without formulations");

  const drCtx = await browser.newContext({ viewport: { width: 1440, height: 950 } });
  const dr = await login(drCtx, "doctor@clinic.local");
  await approveNewestDraft(dr);
  log("Vaidya added Triphala with a dose and approved");

  await op.click("button[role=tab]:has-text('Conversation')");
  await op.waitForSelector("text=approved your plan", { timeout: 20000 });
  await op.screenshot({ path: join(shots, "05-booking-offer.png") });
  log("patient offered therapy-room slots: " + (await lastAssistant(op)).slice(0, 80));
  await bookAll(op);
  await op.waitForSelector(".banner.ok", { timeout: 20000 });
  await op.screenshot({ path: join(shots, "06-booked.png") });
  log("therapies booked: " + (await lastAssistant(op)).slice(0, 80));

  await op.click(".banner.ok a");
  await op.waitForSelector(".letter");
  await op.waitForSelector(".letter >> text=Reg. No.");
  await op.waitForSelector(".letter >> text=Triphala");
  if (await op.locator(".topnav, a[href='/ot']").count()) throw new Error("staff navigation visible to the patient");
  await op.screenshot({ path: join(shots, "07-summary.png"), fullPage: true });
  log("summary shows the formulation and the Vaidya's registration number");

  await op.goBack();
  await op.waitForSelector(".banner.ok", { timeout: 15000 });
  if ((await op.locator(".msg.assistant").count()) < 5) throw new Error("going back showed a fresh session");
  log("back from the summary returns to the same conversation");

  // Therapy-room calendar: find the day with the booking
  await dr.goto(`${BASE}/ot`);
  await dr.waitForSelector(".ot-cal");
  for (let i = 0; i < 10 && !(await dr.locator(".ot-booking").count()); i++) {
    await dr.click("button[aria-label='Next day']");
    await dr.waitForTimeout(700);
  }
  await dr.waitForSelector(".ot-booking");
  await dr.screenshot({ path: join(shots, "08-therapy-calendar.png"), fullPage: true });
  log("therapy-room calendar shows the booking");

  await dr.goto(`${BASE}/doctor?tab=records`);
  await dr.waitForSelector(".queue li a");
  await dr.locator(".queue li a").first().click();
  await dr.waitForSelector("#hist-h");
  await dr.screenshot({ path: join(shots, "09-records.png"), fullPage: true });
  log("records keep the consultation");

  // Red flag: fixed emergency message, hand-over, urgent at the top of the queue
  await startSession(op);
  await identify(op, freshMobile(), { name: "Ravi Kumar", dob: "03-02-1968", gender: "Male" });
  await say(op, "I have chest pain and I feel breathless");
  await op.waitForSelector(".banner.emergency");
  const em = await op.locator(".banner.emergency").innerText();
  if (!em.includes("112")) throw new Error("the emergency message doesn't say to call 112: " + em);
  await op.screenshot({ path: join(shots, "10-emergency.png") });
  log("red flag: " + em.replace(/\s+/g, " ").slice(0, 90));
  await dr.goto(`${BASE}/doctor`);
  await dr.waitForSelector(".queue li:first-child .pill.urgent", { timeout: 15000 });
  log("doctor queue lists the urgent case first");

  // Hand-over on request
  await startSession(op);
  // A surname unique to this run, so the queue item can't be a hand-over left by an earlier run
  const surname = "Shah" + Array.from({ length: 4 }, () => "abcdefghijklmnopqrstuvwxyz"[Math.floor(Math.random() * 26)]).join("");
  await identify(op, freshMobile(), { name: `Rohan ${surname}`, dob: "21-09-1985", gender: "Male" });
  await say(op, "I'd like to talk to a Vaidya please");
  await op.waitForSelector(".banner.handed");
  log("hand-over shown to the patient");
  await dr.goto(`${BASE}/doctor`);
  await dr.waitForSelector(".queue a.esc");
  await dr.locator(".queue a.esc", { hasText: `Rohan ${surname}` }).first().click();
  await dr.click("button:has-text('Join as')");
  await dr.fill("input[aria-label='Message the patient']", "Namaste Rohan, I'm Dr Rao. How can I help?");
  await dr.click("form.send-row button");
  await op.waitForSelector(".msg.doctor", { timeout: 15000 });
  await dr.screenshot({ path: join(shots, "11-vaidya-joined.png"), fullPage: true });
  log("Vaidya's message reached the patient");

  // Phone width
  const mdr = await login(await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true }), "doctor@clinic.local");
  await mdr.goto(`${BASE}/ot`);
  await mdr.waitForSelector(".ot-cal");
  await mdr.waitForTimeout(600);
  const overflow = await mdr.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  if (overflow > 1) throw new Error(`therapy calendar scrolls sideways on a phone by ${overflow}px`);
  log("phone layout fits");
  console.log("[e2e] PASS");
} catch (e) {
  console.error("[e2e] FAIL", e);
  process.exitCode = 1;
} finally {
  await browser.close();
}
