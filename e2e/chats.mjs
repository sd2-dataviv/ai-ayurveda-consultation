// End-to-end check of follow-up chats in a real browser: a returning patient asks about a past consultation on the
// clinic device, a Vaidya starts a chat from the Messages tab, the patient reads and replies on a phone (/my).
// Prereqs: API on :8000 and web on :5173 (any LLM setting), and a patient with a past consultation: run e2e/run.mjs
// first (it leaves its patient's mobile in screenshots/.last-kiosk-patient), or set PATIENT_MOBILE.
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { BASE, OTP, identify, launch, logger, login, noSideScroll, shots } from "./lib.mjs";

const last = join(shots, ".last-kiosk-patient");
const MOBILE = process.env.PATIENT_MOBILE ?? (existsSync(last) ? readFileSync(last, "utf8").trim() : "9876543210");
const STAMP = new Date().toISOString().slice(11, 19);
const log = logger("chats");
const browser = await launch();

try {
  // 1. Clinic device: the returning patient asks about a past consultation from the History tab
  const op = await login(await browser.newContext({ viewport: { width: 1366, height: 900 } }), "operator@clinic.local");
  await op.check("text=I agree to an AI-assisted consultation");
  await op.check("text=I agree that the conversation");
  await op.click("button:has-text('Start consultation')");
  await op.waitForSelector(".msg.assistant");
  await identify(op, MOBILE);
  await op.click("button[role=tab]:has-text('History')");
  await op.waitForSelector(".past-visit");
  if (await op.locator("#say").count()) throw new Error("the consultation composer still shows on the History tab");
  log("clinic device: History tab open, consultation composer hidden");
  await op.locator(".past-visit").first().locator("button:has-text('Ask about this consultation'), button:has-text('Open chat')").click();
  await op.waitForSelector(".thread-chat");
  const before = await op.locator(".thread-chat .msg.assistant").count();
  await op.fill(".thread-chat input[type=text]", "What's my plan again?");
  await op.click(".thread-chat form.send-row button");
  await op.waitForFunction((n) => document.querySelectorAll(".thread-chat .msg.assistant").length > n, before, { timeout: 45000 });
  const answer = await op.locator(".thread-chat .msg.assistant .bubble").last().innerText();
  log("assistant answered about the past visit: " + answer.replace(/\s+/g, " ").slice(0, 90));
  await op.screenshot({ path: join(shots, "c1-kiosk-visit-chat.png") });
  await op.click("button:has-text('All consultations')");
  await op.click("button[role=tab]:has-text('Conversation')");

  // 2. The Vaidya starts a chat with the patient from the Messages tab
  const dr = await login(await browser.newContext({ viewport: { width: 1440, height: 950 } }), "doctor@clinic.local");
  await dr.goto(`${BASE}/doctor?tab=messages`);
  await dr.click("button:has-text('New message')");
  await dr.fill(".records-filters input", MOBILE.slice(0, 5));
  await dr.locator(".pick-row").first().click();
  await dr.waitForSelector(".detail-head h1");
  const msg = `Hello from the clinic (${STAMP}). How are your sleep and digestion this week?`;
  await dr.fill(".detail .send-row input", msg);
  await dr.click(".detail .send-row button");
  await dr.waitForSelector(`.mini-transcript .bubble:has-text("${STAMP}")`);
  await dr.waitForSelector("text=Sent");
  log("doctor sent a message: " + (await dr.locator("[role=status]").innerText()));
  await dr.screenshot({ path: join(shots, "c2-doctor-messages.png") });

  // 3. The clinic device shows it as new on the History tab
  await op.waitForSelector("button[role=tab]:has-text('new')", { timeout: 20000 });
  log("clinic device: History tab shows " + (await op.locator("button[role=tab]:has-text('History')").innerText()).replace(/\s+/g, " "));

  // 4. The patient reads and replies on their phone
  const ph = await (await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true })).newPage();
  await ph.goto(`${BASE}/my`);
  await ph.fill("#m", MOBILE);
  await ph.click("button:has-text('Send me a code')");
  await ph.fill("#c", OTP);
  await ph.click("button:has-text('Continue')");
  await ph.waitForSelector(".thread-row");
  await noSideScroll(ph, "/my");
  await ph.screenshot({ path: join(shots, "c3-phone-home.png"), fullPage: true });
  log("phone: signed in with mobile + code; " + (await ph.locator(".thread-row.unread").count()) + " chat(s) with new messages");
  await ph.locator(".thread-row.unread").first().click();
  await ph.waitForSelector(`.thread-chat .bubble:has-text("${STAMP}")`);
  await ph.fill(".thread-chat input[type=text]", `Much better, thank you (${STAMP})`);
  await ph.click(".thread-chat form.send-row button");
  await ph.waitForSelector(`.thread-chat .msg.user .bubble:has-text("Much better")`);
  await noSideScroll(ph, "the phone chat");
  await ph.screenshot({ path: join(shots, "c4-phone-chat.png") });
  log("phone: read the doctor's message and replied");

  // 5. The Vaidya sees the reply arrive
  await dr.waitForSelector(`.mini-transcript .msg.user:has-text("Much better, thank you (${STAMP})")`, { timeout: 20000 });
  await dr.screenshot({ path: join(shots, "c5-doctor-sees-reply.png") });
  log("Vaidya: the patient's reply arrived");

  // 6. Phone layout of the staff screen isn't the point, but the patient's summary page must fit a phone too
  await ph.click("button:has-text('All consultations')");
  const sum = ph.locator("a:has-text('View the full plan')").first();
  if (await sum.count()) {
    await sum.click();
    await ph.waitForSelector(".letter");
    await noSideScroll(ph, "the summary on /my");
    log("phone: past visit summary opens and fits the screen");
  }
  console.log("CHATS E2E PASS");
} catch (e) {
  console.error("CHATS E2E FAIL:", e.message);
  process.exitCode = 1;
} finally {
  await browser.close();
}
