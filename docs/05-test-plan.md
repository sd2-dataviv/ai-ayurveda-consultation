# 05 · Test Plan and Results

## Strategy

| Level | Tool | What it covers |
|---|---|---|
| Unit | pytest | Mobile parsing, answer parsing, safety flags from answers, red-flag and crisis wording, hand-over triggers, dosha scoring, safety checks, recommendations, knowledge-file consistency, log redaction |
| API and integration | pytest + httpx (ASGI) on **real PostgreSQL** | Auth and role guards, patient versus staff tokens, no-store headers, every REST action endpoint, idempotency, records, chats, therapy rooms |
| Flow | pytest, driving the API like the app does | Full kiosk consultation, online self-consultation from registration to approval and booking, returning patient, resume after reload |
| Safety | pytest | Red flags and crisis wording (fixed messages, urgent, first in the queue, also while handed over and in chats), pregnancy, breast-feeding, under-18, interacting medicines, medical concerns, requests for a person, `prescriber_only`, registration number required, catalogue-only plans, no stage skipping |
| LLM agent | pytest with a fake OpenAI-compatible provider | What reaches the model and what doesn't, intents acted on by code, fallback to the scripted agent |
| Live LLM | `backend/scripts/llm_smoke.py` | A full consultation against the configured provider (manual, see below) |
| End-to-end | `e2e/*.mjs` (playwright-core + system Chrome) | Browser runs of the kiosk, the patient portal, chats, therapy rooms, SSO and the avatar (see "Not covered yet") |

The backend tests run against the `ayurveda_test` database (127.0.0.1:5434) with `LLM_PROVIDER=scripted` (deterministic), `OTP_MODE=mock` and the mock messenger. `tests/conftest.py` recreates the schema once per run, seeds the catalogue, demo staff, therapy rooms, equipment and Vaidya hours, and empties the other tables before each test.

Run them with `make test` (Linux/macOS) or `scripts\windows\dev.ps1 test` (Windows).

## Backend suites

The suites are being rewritten for the Ayurveda flow. These files are in `backend/tests/`:

| File | What it covers |
|---|---|
| `test_consultation_flow.py` | The kiosk consultation end to end (consent, OTP, profile, concern, three sections, dosha results, draft, approval, booking, wrap-up), pregnancy question skipped for male patients, answers in the patient's own words and unclear replies, wrong OTP, consent required, exactly-once messages, resume after reload, a returning patient's stable answers reused, and the online consultation through approval and a tentative booking |
| `test_self_registration.py` | Registration at `/my` doesn't reveal whether a number is registered; verification creates a self-registered patient with consent rows against the current notice; marketing consent optional; an existing patient keeps their record; consent and a valid code are required; a patient token can't reach staff routes or another patient's consultation; withdrawing and granting consent; `/me` shows the Prakriti after a consultation |
| `test_dosha.py` | Prakriti types (single, dual within 10 points, near-ties in a fixed order, tridoshic), skipped answers and confidence, no answers, labels; Vikriti aggravation (2 signs), ordering, agni, confidence; focus doshas; result shapes; plain-words explanation from code; stored results; the low-confidence flag against `DOSHA_MIN_CONFIDENCE`; refusal before the questionnaire is finished |
| `test_escalation_and_safety.py` | Chest pain and breathlessness (fixed emergency message, urgent, first in the queue), suicidal wording (crisis message), a crisis while handed over; pregnancy, trying to conceive, breast-feeding, under-18, unknown date of birth collected; blood thinners (hand-over and excluded items), a long-term condition on medicine (from either answer), a long-term condition without medicine (Vaidya consultation added); requests for a person; unexplained weight loss; option wording not taken as a symptom; reject then prescribe; no approval without a registration number; close without AI then approve; hand-back scope; staff REST escalation stops the AI; catalogue-only and role guards; no stage skipping |
| `test_prescriber_only.py` | The AI draft never includes formulations or doctor-supervised procedures; the draft action refuses them; only a Vaidya can add a formulation; the edit decision adds formulations with the Vaidya's instructions (up to 1,000 characters); prescribing directly with a formulation; the herb library never gives doses |
| `test_services.py` | The concern picks the service; keywords match word starts only; service and follow-up names; a returning patient's follow-up; General Wellness by default; forcing a service and recording the channel; doctor-led services add the Vaidya consultation; the services endpoint; a medical problem or red flag described at the concern is filed as a Vaidya Consultation; a wellness concern isn't handed over |
| `test_units.py` | Pure functions: mobile parsing and masking, mobile numbers and codes masked in the transcript, age, profile and day parsing, question formatting, answer parsing, medicine, condition and allergy tags, option flags, sections and skip logic, red-flag, crisis and non-red-flag wording, fixed emergency wording, medical concerns against the current question's options, triggers, requests for a person, contraindications (pregnancy, sesame allergy, interacting medicines), recommendations (never `prescriber_only`, built from doshas and concerns, Vaidya for doctor-led services and long-term conditions, safety checks), knowledge-file consistency, log redaction |
| `test_llm_agent.py` | With a fake provider: identity and OTP never reach the model; red flags and crises are answered without the model; concerns understood; burns go to a doctor, also mid-questionnaire; medical-sounding answers aren't injuries; apologies; free-text answers saved; medicines kept in the patient's words; the model can't answer another question, invent values, claim a Prakriti or say a plan is approved; dosha scoring and drafting stay in code; tapped options skip the model; memory reaches the model; garbled output never shown; fallback to the scripted agent |
| `test_api_security.py` | Login, auth required on every endpoint, no-store header, operators kept out of the Vaidya queue, an admin creating a Vaidya with a registration number, REST actions mirroring AI actions |
| `test_records.py` | A completed visit stays on record with transcript, results and decisions; rejected and pre-visit hand-overs are on record and filterable |
| `test_history.py` | A returning patient sees their own history on the kiosk and never another patient's; unfinished visits are listed without plan or dosha results |
| `test_threads.py` | Follow-up chats: phone sign-in and role separation; questions answered from approved data; unapproved details hidden; change requests and symptoms go to the clinic team; a red flag gets emergency guidance at once even while staff have the chat, and never reaches the LLM; an admin starts a chat; patients never reach each other's chats; retried sends stored once; LLM replies can't claim changes |
| `test_ot.py` | Therapy rooms: suitable rooms only, opening hours, lead time and spread, turnover and blocks, no double booking (in code and by the database), a patient never in two therapies at once, day parsing, later dates and named days in the chat, two therapies in a row, a slot taken between offer and tap, staff calendar and blocks, staff booking moves a waiting chat on, plans without therapies skip booking, free text in booking |
| `test_ot_resources.py` | Equipment shared across rooms but one therapy at a time, servicing and cleaning time, a Vaidya in one room at a time, off-shift and holidays need a written override but leave never does, chat bookings tentative until confirmed, moves checked like new bookings, retried bookings book once, the checklist gates the start, the report uses recorded times, setup is admin-only |
| `test_platform_sso.py` | WorkflowHub sign-in against a fake auth service: existing staff, refusals fail closed, platform users without a clinic account, the avatar's platform session renewed, a refused token renewed once, a service account preferred, no session kept without the avatar, the login form with platform credentials and its refusals, a browser token never replacing a refreshable session |
| `test_shared_api.py` | `node.yaml` and `shared_api.py` list the same endpoints; calls as the person asking; forged, expired or misdirected headers refused; only shared endpoints and clinic staff; sharing off until WorkflowHub provides the secret |
| `test_avatar.py` | The avatar relay against a fake avatar service: speakable text, setup required, Direct mode, stop, a refused token renewed once, refusal close codes, unavailable avatar and idle close, a full device limit, voice-only speech |

## Traceability

| Requirement | Suites |
|---|---|
| FR-01 / FR-02 OTP, find or create | `test_consultation_flow.py`, `test_escalation_and_safety.py` (unknown date of birth), `test_api_security.py` |
| FR-03 / FR-04 service, concerns | `test_services.py`, `test_consultation_flow.py` |
| FR-05 / FR-06 questionnaire, safety flags | `test_consultation_flow.py`, `test_units.py`, `test_escalation_and_safety.py` |
| FR-07 – FR-09 Prakriti, Vikriti, confidence | `test_dosha.py`, `test_consultation_flow.py`, `test_self_registration.py` (Prakriti on `/me`) |
| FR-10 / FR-11 catalogue-only plan, safety checks | `test_units.py`, `test_prescriber_only.py`, `test_escalation_and_safety.py` |
| FR-12 Vaidya review | `test_consultation_flow.py`, `test_prescriber_only.py`, `test_escalation_and_safety.py` |
| FR-13 hand-over and red flags | `test_escalation_and_safety.py`, `test_units.py`, `test_services.py`, `test_llm_agent.py`, `test_threads.py` |
| FR-14 take-over, hand-back | `test_escalation_and_safety.py` |
| FR-15 / FR-16 notes, summary, next session | `test_consultation_flow.py` |
| FR-17 actions = endpoints | `test_api_security.py`, `test_escalation_and_safety.py` (stage guards) |
| FR-19 therapy-room booking | `test_ot.py`, `test_consultation_flow.py` |
| FR-20 records | `test_records.py` |
| FR-21 follow-up chats | `test_threads.py`, `test_history.py` |
| FR-22 Vaidyas, equipment, confirmation, readiness, reports | `test_ot_resources.py` |
| FR-23 online self-consultation | `test_self_registration.py`, `test_consultation_flow.py` |
| FR-24 consent | `test_self_registration.py`, `test_consultation_flow.py` (consent required) |
| FR-25 herb library | `test_prescriber_only.py` |
| FR-26 registration number | `test_escalation_and_safety.py`, `test_api_security.py` |
| NFR-01 … NFR-07 | See the table in `06-deployment-security.md` |

## Results

Results: to be filled after the next full run.

| Suite | Result |
|---|---|
| Backend pytest | to be filled |
| Frontend `npm run typecheck` + `npm run build` | to be filled |
| LLM smoke (`scripts/llm_smoke.py`) | to be filled |
| Browser e2e | to be filled (see "Not covered yet") |

## Regression checks carried over

The skincare build had an independent review whose fixes are part of this code. Their regression tests carried over:

| Finding | Fix | Test |
|---|---|---|
| "Close without AI" left the visit stuck | An approved plan always moves the stage on; approval resets the mode to `ai` and resolves open escalations | `test_close_without_ai_then_approve_still_wraps_up` |
| Hand-back matched other patients' pre-visit escalations | The resolve query only uses ids that exist | `test_hand_back_only_affects_its_own_conversation` |
| Staff REST escalations didn't stop the AI | An escalated visit means the stage is `handed_over`; drafting and approval requests refuse escalated visits unless a Vaidya acts | `test_staff_rest_escalation_stops_the_ai` |
| Drafts were readable by the kiosk account | `GET /visits/{id}` and `/recommendations` are Vaidya/admin only | `test_rest_actions_mirror_ai_actions` |
| Reject, then hand back, resubmitted the same plan | Hand-back after a rejection is refused (409); the Vaidya uses Prescribe | `test_doctor_reject_then_prescribe` |
| Concurrent double decisions | Row locks in `decide()`, the idempotency key claimed first, a per-conversation turn lock | `test_catalogue_only_and_role_guards` |
| The under-18 rule passed when the date of birth was unknown | Date of birth is collected at identification when missing | `test_unknown_date_of_birth_is_collected` |
| OTP and mobile number in the audit log; tracebacks leaking data | Inputs redacted before logging; `exc_text` redacted; `hide_parameters=True` | `test_log_redaction` and the kiosk happy-path test |

The per-conversation turn lock is in-process. With more than one API worker, switch it to a Postgres advisory lock or Redis.

## Not covered yet

- **Live LLM.** `make smoke`, or on Windows `backend\.venv-win\Scripts\python -m scripts.llm_smoke` from `backend/`, runs a new patient through OTP, profile, concern, all three sections (a mix of free text, a side question, an apology and taps), dosha results and draft, Vaidya approval, therapy booking and wrap-up against the configured provider, then a red-flag message (must get the fixed emergency reply) and an injury (must go to a doctor). It uses the test database and prints every reply and any failed action. It hasn't been run against the converted app yet.
- **Browser end-to-end.** The scripts in `e2e/` have been rewritten for the new flow, but no results have been recorded yet. Each needs the API with `LLM_PROVIDER=scripted` (`make api-demo`) and the web app:
    - `run.mjs`: the kiosk consultation from consent to summary, the therapy-room calendar and records, then a red-flag symptom and a request for a person.
    - `patient.mjs`: registration and a consultation from home on a phone-sized screen (also needs `ONLINE_CONSULTATIONS_ENABLED=true`), the Prakriti card, consent management and the herb library.
    - `chats.mjs`: follow-up chats on the kiosk, the Vaidya's Messages tab and the phone. It uses the patient `run.mjs` left behind, or `PATIENT_MOBILE`.
    - `ot.mjs`, with its helper `chat_booking.py`: a tentative chat booking confirmed from the calendar, the readiness checklist, setup and reports.
    - `sso.mjs`: WorkflowHub sign-in against the stand-in `fake_platform_auth.py`.
    - `avatar.mjs` and `voice-only.mjs`: these also need `AVATAR_WS_URL` and a platform service account.
- **Speech recognition and synthesis.** These are browser features; check them on the actual kiosk device and on common phones.
- **Load testing.** Turn latency is dominated by the LLM. Measure it against the chosen provider at the expected number of concurrent kiosk and home consultations.
- **Clinical validation.** The tests check that the code applies the questionnaire, rules and catalogue as written; they don't check that the content is clinically right (01 §6.5).
