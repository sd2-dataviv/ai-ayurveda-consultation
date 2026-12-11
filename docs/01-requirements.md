# 01 · Software Requirements Specification

**Product:** AI Ayurveda Consultation
**Source:** the conversion plan (`plan.md`, December 2026). The app was converted from the AI Skincare Assistant; the parts that carried over (stage machine, action layer, approval, follow-up chats, room scheduling, avatar, WorkflowHub sign-in) keep their requirement IDs.
**Status:** v1 build. The clinical content is placeholder and needs sign-off before use with patients (§6).

## 1. Purpose

An AI assistant runs the intake for an Ayurvedic wellness consultation: the patient's concern, their health history, and the Prakriti and Vikriti questionnaires. Code works out the doshas and drafts a wellness plan from the clinic's catalogue. A registered Ayurvedic practitioner (Vaidya) reviews, edits and approves every plan before the patient sees it, and takes over any case the AI hands over.

The AI never diagnoses and never prescribes. Herbal formulations go into a plan only when a Vaidya adds them.

Patients can consult in two ways:
- **At the clinic** on a kiosk signed in by an operator, with the talking avatar.
- **From home** at `/my`, after registering with their mobile number and a one-time code.

## 2. Users and roles

| Role | Who | What they do |
|---|---|---|
| **Patient** (`client` in the code) | The person being consulted | Talks to the AI on the clinic kiosk (identified by OTP on their mobile), or registers at `/my` and consults from home. At `/my` they also read their approved plans, see their Prakriti, manage consent and chat with the clinic (FR-21, FR-23, FR-24) |
| **Operator** | Clinic staff, or the kiosk's device account | Starts consultations on the kiosk and records the patient's consent first |
| **Doctor** (Vaidya) | Registered Ayurvedic practitioner. The registration number is stored and needed to approve plans (FR-26) | Reviews drafts; approves, edits (including adding formulations) or rejects them; takes over hand-overs; chats with patients |
| **Admin** | Clinic administrator | Manages staff accounts, therapy rooms, equipment, hours and holidays; sees the queue, records and messages |

## 3. Functional requirements

### Identity and visit
- **FR-01** On the kiosk, the AI collects the patient's mobile number, sends an OTP and verifies it. Limits: 5 wrong attempts per code, 3 sends per 10 minutes, 5-minute expiry. The same limits apply to sign-in and registration at `/my`.
- **FR-02** After verification the AI finds the patient in the local database. If they aren't there, it collects name, date of birth and gender and creates them. A known patient with no date of birth is asked for it before going on, because the under-18 rule needs an age.
- **FR-03** The AI starts a visit and files it under one of the clinic's services, picked from the patient's words and their history, and numbers the session in that service.
    - **Services:** Digestive Wellness, Stress & Sleep, Joint & Mobility, Skin & Hair Care, Weight & Metabolism and General Wellness, picked from the main concern (General Wellness when nothing specific is named).
    - **Services picked by keywords, which win over wellness concerns:**
        - **Vaidya Consultation** (doctor-led): a named medical condition, such as diabetes, thyroid, blood pressure, asthma, arthritis or piles. A medical problem described before the visit starts is also filed here before the hand-over.
        - **Women's Wellness** (doctor-led): periods, PCOS/PCOD, menopause.
        - **Panchakarma Programme**: Panchakarma, detox or a named therapy.
    - Doctor-led services add an in-person Vaidya consultation to the plan; Panchakarma adds a Panchakarma suitability assessment.
    - **Follow-ups:** a returning patient continuing the same service gets its follow-up from session 2: "Follow Up (Stress & Sleep)", or "Vaidya Follow Up" after a Vaidya Consultation.
    - **Where they are set:** services, keywords and follow-up names are in `knowledge/rules.json` (`programmes`); `GET /api/knowledge/services` lists them.
- **FR-04** The AI records the concern in the patient's own words and extracts structured concerns from it (digestive, sleep, stress, fatigue, joint, skin and hair, weight, women's health, general).

### Intake questionnaire
- **FR-05** The AI asks one questionnaire as a conversation, in three sections, each introduced in a sentence:
    - **Health history** (5 questions): pregnancy or breast-feeding, regular medicines, allergies, long-term conditions, recent surgery.
    - **Prakriti**, the lifelong constitution (12 questions): frame, skin, hair, appetite, digestion, sleep, weather, energy, stress, memory, speech, body heat.
    - **Vikriti**, the current state over the last few weeks (9 questions): digestion, bowels, sleep, mood, energy, joints, skin and hair, weight change, how long the concern has lasted.

    It skips questions that don't apply (the pregnancy question is asked of female patients only) and reuses stable answers (the Prakriti answers and allergies) from a completed questionnaire in the last 180 days. The screen shows progress per section.
- **FR-06** The system derives safety flags from the answers: pregnancy, breast-feeding, recent surgery, unexplained weight loss, medicine groups that can interact with herbs (from medicine names in the medicines or conditions answer), long-term conditions, allergies, and the concerns the answers raise.

### Dosha assessment
- **FR-07** Once the questionnaire is complete, code (not the LLM) works out the **Prakriti**: the share of Vata, Pitta and Kapha across the Prakriti answers, and its type: single, dual (the top two within 10 points) or tridoshic (all three within 10 points).
- **FR-08** The same step works out the **Vikriti**: which doshas are aggravated now (2 or more recent signs), and the state of agni (digestive fire) from the digestion question. Both results are stored with the engine name `rules-v1` and explained to the patient in plain words, as a questionnaire-based guide that the Vaidya will confirm, not a diagnosis.
- **FR-09** Each result has a confidence. Skipped answers or a near-tie lower it; below `DOSHA_MIN_CONFIDENCE` (0.6) the result is flagged for the Vaidya. A low-confidence result does not hand the visit over. The patient's latest Prakriti is shown on `/my`.

### Wellness plan and approval
- **FR-10** The system drafts a plan **only from the clinic catalogue**, from the doshas to balance (aggravated ones, otherwise the dominant Prakriti), the concerns and the clinic rules: diet, daily routine and lifestyle, yoga and breathing, clinic therapies, and consultations. The AI draft never includes `prescriber_only` items (herbal formulations and doctor-supervised procedures such as Nasya and Virechana); the draft action refuses them.
- **FR-11** Safety checks run on every draft: contraindications (pregnancy, breast-feeding, under-18, recent surgery, long-term conditions, allergies), allergy against ingredients, and herb–drug interactions against the patient's medicine groups. A blocked item is removed and the reason recorded; warnings are added to the plan.
- **FR-12** Every plan goes into the Vaidya's review queue. The Vaidya can approve it, edit and approve it, or reject it. When editing, they can add any catalogue item, including formulations, with their own dose and instructions (up to 1,000 characters; the console asks for a dose on every formulation). The patient never sees a final plan that a Vaidya hasn't approved. Whether the patient sees the *draft* is set by `CLIENT_SEES_DRAFT_PLAN` (§6).
- **FR-13** The AI hands the visit to a person when any of these is true:
  - a red-flag symptom (chest pain, breathlessness, fainting, stroke signs, blood in stool, urine or vomit, high fever, severe abdominal pain or headache, a seizure, poisoning or an overdose) or thoughts of self-harm. The patient is shown a **fixed** emergency message (call 112, or Tele MANAS 14416 for a crisis), never LLM text. The hand-over is marked urgent and listed first in the Vaidya queue. This also works while a Vaidya already has the conversation, and in follow-up chats;
  - the patient is pregnant, trying to conceive or breast-feeding;
  - the patient is under 18;
  - the patient takes medicines in a group that can interact with herbs (blood thinners, diabetes, blood pressure or thyroid medicines, immunosuppressants or steroids, sedatives or antidepressants, lithium);
  - the patient describes an injury or medical problem (a burn, bleeding, infection, swelling, fever, a lump), or answers that they are losing weight without trying;
  - the patient asks for a person;
  - nothing in the catalogue is safe to recommend.

  These rules run **in code**, on every patient message and after every action. A long-term condition without such a medicine doesn't hand over; it adds an in-person Vaidya consultation to the plan.
- **FR-14** When a Vaidya takes over, they see the whole conversation, the answers by section, the dosha results, the flags, the consents and the action log, and can message the patient in the same conversation. They can hand the case back to the AI, or write and approve the plan themselves.

### Wrap-up
- **FR-15** The AI writes visit notes and tags from the conversation (channel, service, concern, Prakriti, Vikriti, long-term conditions, plan, approving Vaidya).
- **FR-16** After approval, and after any therapy booking, the AI sets the next session date (the first booked therapy, else the plan's interval, else 30 days), shares the summary (SMS adapter plus an expiring link) and closes the visit. The summary shows the Prakriti and Vikriti, the plan grouped as diet, lifestyle, yoga, therapies, consultations and formulations, the approving practitioner's **name and registration number**, the therapy appointments and a standard disclaimer.

### Platform
- **FR-17** Every AI action is a typed tool in the single action layer, with a matching REST endpoint for staff and integrations.
- **FR-18** Screens: the consultation screen (kiosk and patient mode), Results, Summary, the Vaidya console (Review queue, Messages, Records, visit detail), Therapy rooms, Herb library, the patient portal `/my`, and the staff login.
- **FR-19** After approval, each therapy or in-person consultation in the plan that needs a room is booked before the visit closes. The AI offers the three earliest free slots in a Panchakarma therapy room that suits it; the patient taps one, asks for later dates or names a day, or chooses to book later (the front desk then sees it on a to-book list). A slot is free when a suitable room is open for the whole session and no booking (plus turnover) or block overlaps it. Two bookings can never overlap in one room. Staff see a day calendar of all rooms, can book, cancel and block time, and admins manage rooms. Five demo rooms are seeded (TR-1 to TR-5: two Abhyanga rooms, a Shirodhara room, a Swedana and steam room and a Vaidya consultation room; 10:00–19:00, Monday to Saturday).
- **FR-20** Every consultation stays on record for Vaidyas and admins after it leaves the queue, whatever happened: approved, rejected, handed over, closed by a Vaidya, still in progress or stopped before a visit started. The record holds the full chat, the answers and dosha results, the plan and its versions, who decided what and when, hand-overs, therapy bookings, visit notes and the action log. Records can be searched by name or mobile, and filtered by outcome and by channel (kiosk or online). The kiosk can't open them.
- **FR-21** Patients can chat about any past consultation, and Vaidyas and admins can chat with any patient. Each past visit has its own chat, plus one general chat per patient. Patients use it on the kiosk (History tab, after OTP) or at `/my`. The AI answers only from that patient's Vaidya-approved results, plan and bookings, and never changes a plan or booking. A red flag gets the fixed emergency message at once, whoever has the chat. A request for a person, a worrying symptom, a change request or a question the approved plan can't answer goes to the clinic team (the queue and the Messages tab). Once staff write, the AI stays quiet until they hand the chat back. Each staff reply texts the patient once until they've read it. A patient can never reach another patient's chats, visits or summaries.
- **FR-22** Booking checks people and equipment, not just rooms, and tracks the therapy day:
  - **Vaidyas and equipment.** A therapy can need a Vaidya (`needs_doctor`) and an equipment type (`equipment_type`: Droni table, Shirodhara stand, steam chamber). A booking reserves a free Vaidya who is on shift (the approving Vaidya first) and a free, in-service item of that type, plus its cleaning time. A Vaidya can't be in two rooms at once, one item of equipment can't serve two rooms at once, and a patient can't have two therapies at the same time. Vaidyas have weekly working hours; leave and equipment servicing are blocks.
  - **Holidays and overrides.** No times are offered on a clinic holiday, outside room hours or when no Vaidya is on shift. Vaidyas and admins can book those anyway with a written reason, which is recorded. Overlaps, blocks, leave, missing equipment or an unsuitable room can never be overridden.
  - **Tentative bookings.** A time the patient picks in the chat, on the kiosk or from home, is held as tentative: the patient is told it is provisional, and staff confirm it from the room calendar, which texts the patient. Staff bookings are confirmed straight away.
  - **Readiness checklist.** Each booking has a pre-therapy checklist: therapy consent signed; medicines, pregnancy, allergies and fever re-checked today; blood pressure and pulse; oil and herb allergies against today's oils; empty stomach or a light meal; aftercare explained (optional). Which items apply depends on the room type. An item can be marked not needed or blocked only with a reason. Staff check the patient in, start the therapy (only when the booking is confirmed and every required item is done or not needed), finish it, or mark a no-show. Times can be back-dated up to 12 hours.
  - **Safe edits.** Booking and moving accept an `Idempotency-Key`, and a retry with a different body is refused. Every change carries the booking's version, so a change made from an out-of-date screen is refused, and a failed move leaves the original booking untouched.
  - **Reports.** Booked and actual utilisation per room, turnover, on-time starts, overruns, no-shows, cancellations with reasons, overrides, and breakdowns by therapy, equipment and Vaidya, for any date range, with a CSV export.
- **FR-23** **Online self-consultation.** At `/my` a new patient registers with name, date of birth, gender, mobile number and consent, and confirms with a one-time code. The registration answer is the same whether or not the number is already a patient's; an existing patient who registers keeps their record. A signed-in patient can start a consultation from home: it opens at their concern (they are already identified) and runs the same flow, questionnaire, review and booking as the kiosk. They can leave and resume it. Their sign-in reaches only consultations they started themselves. `ONLINE_CONSULTATIONS_ENABLED=false` turns registration and home consultations off; sign-in and chats keep working.
- **FR-24** **Consent.** Consent is recorded per purpose (`consultation` required; `recording` and `marketing` optional) against the current version of the privacy notice (`PRIVACY_NOTICE_VERSION`), with the channel and time. On the kiosk the operator records consent before the session starts, and it is filed against the patient once they are identified. At `/my` the patient consents when registering and when starting a consultation, can see their consents, grant them again and withdraw them. Withdrawing keeps the row as the record of when consent was given and when it ended. The Vaidya sees the patient's consents on the visit.
- **FR-25** **Herb library.** A read-only list of the catalogue's formulations, diet, lifestyle, yoga and therapies, with what each is for, the doshas it balances and its cautions and interactions, for staff (`/library`) and patients (`/my/library`). Formulations are marked "Only on a Vaidya's prescription" and never show a dose.
- **FR-26** **Practitioner registration.** Admins create Vaidya accounts only with a registration number. A Vaidya who signs in through WorkflowHub without one adds it in the console (`PUT /api/auth/me/registration`). Approving, editing or prescribing a plan is refused without it.

## 4. Non-functional requirements

| ID | Requirement | How it's met |
|---|---|---|
| **NFR-01** | Consent is captured before a consultation starts | `POST /conversations` (kiosk) needs both consent boxes; `POST /me/consultations` and registration need the consultation consent. Consent rows are written per purpose with the notice version (FR-24) |
| **NFR-02** | Every AI action is logged with its inputs, result and reason | The single `ActionLayer` writes an `ai_actions` row for every call, including blocked and failed ones. Staff REST actions are logged in the same table. OTP codes are hidden and mobiles keep the last 4 digits |
| **NFR-03** | No plan reaches the patient without Vaidya approval | The plan state machine, and the summary, share and history endpoints, refuse anything that isn't `approved`. The follow-up assistant only sees approved plans |
| **NFR-04** | Safety rules are enforced in code | `services/escalation.py` is deterministic and runs on every patient message and after every action, not at the LLM's discretion. Emergency wording is fixed text. `prescriber_only` is checked in `services/prescriptions.py`. Dosha scoring is in `services/dosha.py`. Once a case is handed over, the AI can't act |
| **NFR-05** | HTTPS, auth on every endpoint, no secrets in the repo | JWT on every route except health, staff and platform sign-in, the consent notice, patient sign-in and registration, and the token-gated public summary. Secrets come from env. TLS ends at the reverse proxy |
| **NFR-06** | No health data on the device, in logs or in analytics | The frontend keeps health data in memory only; the only things in `sessionStorage` are the staff and patient sign-in tokens. API responses send `Cache-Control: no-store`. A log filter redacts phone numbers and emails, and no request bodies are logged. There's no analytics SDK. No photos are collected |
| **NFR-07** | Exactly-once submission; limited retries | `Idempotency-Key` on mutating submissions, a unique `client_message_id` per message, and state-machine guards. Integration calls and LLM calls are tried at most 3 times; if the LLM still fails, the scripted agent answers that turn |
| **NFR-08** | Pluggable AI | LLM provider set by env (Groq by default; any OpenAI-compatible API including Ollama or vLLM; offline `scripted` fallback). OTP and SMS sit behind adapters |
| **NFR-09** | Performance | Non-LLM API p95 under 300 ms. The AI turn is bounded by the LLM provider |

## 5. Out of scope for v1

- **Video consultation.**
- **A herbal knowledge base with retrieval (pgvector / RAG).** The Herb library (FR-25) is a read-only view of the catalogue for now.
- **E-prescription and pharmacy.** Formulations appear in the approved plan with the Vaidya's instructions; nothing is sent to a pharmacy.
- **Real SMS and WhatsApp providers.** The messaging adapter has a mock only (§6.4).
- **Other languages.** The consultation runs in English (en-IN).
- **Billing and multi-clinic tenancy.** General appointment booking also stays out; only therapy-room booking for an approved plan is in (FR-19). Later sessions of a course are booked at each visit, and only Vaidyas' calendars are checked (therapists without a login aren't modelled).

## 6. Safety and compliance

This section says what the software does and what still needs clinical or legal sign-off. It is not a statement that the product complies with any law or guideline.

### 6.1 Hard safety rules in code

These don't depend on the LLM following its prompt:

| Rule | Where |
|---|---|
| The AI never diagnoses or prescribes. The LLM only words replies and says what the patient meant; code then saves an answer to the current question only, starts the visit or hands over. It has no way to score doshas, draft a plan, add an item or approve anything. A model reply is dropped if it tells the patient their dosha before code has worked out the Prakriti, says the plan is approved before a Vaidya has approved it, or says a therapy time is booked | `ai/agents.py`, `ai/prompts.py`, `ai/tools.py` |
| Dosha results come from fixed rules, not the model | `services/dosha.py` |
| Formulations and doctor-supervised procedures (`prescriber_only`) are added only by a Vaidya | `services/prescriptions.py`, `services/recommendations.py` |
| Red flags get a fixed emergency or crisis message and an urgent hand-over, first in the queue, also while handed over and in follow-up chats | `services/escalation.py`, `ai/orchestrator.py`, `services/threads.py` |
| Pregnancy, breast-feeding, under-18, interacting medicines, medical problems and unexplained weight loss go to a person | `services/escalation.py` |
| Approved plans show the practitioner's name and registration number; approval is refused without one | `services/prescriptions.py`, `services/summary.py` |
| Consent is recorded per purpose against a versioned notice; withdrawal is supported | `services/consents.py`, `api/me.py` |

### 6.2 AYUSH telemedicine guidelines

What the software does towards the AYUSH telemedicine practice guidelines:
- **Registered practitioner.** Every plan is approved by a Vaidya account that has a registration number, and the patient's summary shows the name and number. The AI is presented as an assistant, not a practitioner, on the start screens and in its greeting.
- **Identification.** The patient's mobile number is verified by OTP, and name, date of birth and gender are recorded. Age is checked for the under-18 rule.
- **Records.** The transcript, the answers, the dosha results, every plan version, each approval decision with who made it and when, hand-overs, notes and the audit log are kept and can be found under Records.

What it doesn't do: video or voice calls with the practitioner (the Vaidya reviews asynchronously and can chat in the conversation), e-prescriptions, or a separate identity check beyond the mobile number. Legal should confirm which parts of the guidelines apply to an AI-assisted, practitioner-reviewed consultation, and whether this flow fits them.

### 6.3 DPDP Act 2023: notice, consent, withdrawal, erasure

What the software does:
- **Notice.** `GET /api/consent-notice` returns a short notice summary, the purposes and the version. The full notice is the clinic's published text, which the app doesn't hold.
- **Consent.** One row per purpose, with the notice version, channel (`clinic` or `online`), time and conversation. Bump `PRIVACY_NOTICE_VERSION` whenever the notice text changes.
- **Withdrawal.** At `/my` the patient can withdraw any purpose; the row gets `withdrawn_at` and is kept.

What it doesn't do yet:
- **Consent isn't enforced after it is recorded.** Withdrawing `consultation` or `recording` doesn't stop anything. The transcript is kept whether or not `recording` was given. Nothing uses `marketing`.
- **Kiosk and online differ.** The kiosk requires the recording consent to start; online it is optional.
- **No erasure or correction tool.** The notice tells patients they can ask for their data to be corrected or erased; today they write to the clinic (the chat at `/my`), and staff have no erase function. Someone with database access would have to act on it.
- **No retention periods or purge.** Retention for transcripts, answers and plans isn't defined.
- **Children.** Under-18s are handed to a Vaidya, but their data and consent are still recorded as given by them; DPDP has separate rules for children's data.

### 6.4 Data that leaves the app

- **The LLM provider.** With `LLM_API_KEY` set, each typed patient reply and the recent conversation go to the configured provider (Groq by default), with: the patient's first name, age and gender; the concern in their own words; **all questionnaire answers so far, including medicines, conditions, allergies and pregnancy**; the dosha results; the plan item names; up to three previous visits (concern and approved plan) and the last visit note. Follow-up chats send the approved results and plan. Mobile numbers, OTP codes, full names and dates of birth are not sent, and identity turns are kept out of the model's context. A red-flag message is answered by code without calling the model. **Decide before go-live:** a data processing agreement with the provider and where it processes data, an India-region endpoint, or a self-hosted model (Ollama or vLLM through `LLM_BASE_URL`). `LLM_PROVIDER=scripted` sends nothing.
- **The talking avatar service.** On the kiosk, the text of the assistant's and Vaidya's replies is sent to the clinic's AI Avatar service to be spoken; in voice-only mode it is sent to the same service's speech engine as a query parameter (docs/09).
- **SMS.** OTP codes, summary links and "the clinic replied" notices go through the messaging adapter. Only a mock exists today: production needs a real provider before OTPs can be delivered (`OTP_MODE=sms` generates real codes, but the mock doesn't send them).

### 6.5 Knowledge-base content is placeholder

Everything clinical in `backend/app/knowledge/` is a placeholder written to exercise the code, and says so in its `note`:
- `questionnaire.json`: the questions, the options, which options score Vata, Pitta or Kapha, the agni values and the safety flags.
- `rules.json`: services and keywords, concern keywords, recommendation limits, herb–drug medicine groups and their keyword lists, long-term condition and allergy keywords, and the phrases that mean "I want a person".
- `catalogue.json`: every diet, lifestyle, yoga, therapy, formulation and consultation item, including the doshas each balances, the contraindications, the herb–drug interactions, the ingredients, sessions, durations and prices.

The scoring thresholds in `services/dosha.py` (dual type within 10 points, tridoshic within 10 points, 2 signs for an aggravated dosha) and `DOSHA_MIN_CONFIDENCE` are also placeholders. All of it needs review and sign-off by a BAMS / MD (Ayu) practitioner before patients use the app. The code relies on the ids, sections, roles, scoring keys and flags; keep them when replacing the content.

### 6.6 Red flags and emergency numbers

- The red-flag and crisis wording is matched by regular expressions in `services/escalation.py` (`_RED_FLAG_RE`, `_CRISIS_RE`), and the medical-concern wording by `_MEDICAL_RE`. They are not in `rules.json`. The list needs clinical sign-off, including what is missing and what could fire wrongly.
- The fixed messages are `EMERGENCY_MESSAGE` (call **112** or go to the nearest hospital emergency department) and `CRISIS_MESSAGE` (Tele MANAS **14416**, free and 24 hours, or 112). The kiosk and `/my` start screens also say the service isn't for emergencies. Confirm the numbers and wording for the clinic's region.
- Matching is English-only and keyword-based: misspellings and other languages won't match.

### 6.7 Open questions for clinical or legal sign-off

1. **Draft plan.** Patients see the AI's draft before the Vaidya approves it (`CLIENT_SEES_DRAFT_PLAN=true`, labelled as a draft). Legal and clinical should confirm whether showing a draft counts as advice before review, and set the default.
2. **Knowledge base.** Sign-off of the questionnaire, rules, catalogue (formulations, contraindications, interactions) and scoring thresholds (§6.5).
3. **Red flags.** Sign-off of the red-flag, crisis and medical-concern lists, and the emergency numbers (§6.6).
4. **Hand-over rules.** Whether a long-term condition without a listed medicine should hand over rather than add an in-person consultation; whether the medicine keyword lists are complete (brand names especially).
5. **LLM provider.** DPA, processing region, or self-hosting (§6.4).
6. **Consent model.** Whether withdrawal must stop processing or hide records; whether the kiosk should require the recording consent; how marketing consent will be used; handling under-18s' consent (§6.3).
7. **Erasure and correction requests.** Who handles them, how fast, and what must be kept by law (§6.3).
8. **Retention.** Retention periods for transcripts, answers, plans, consents and audit logs, and a scheduled purge.
9. **Telemedicine guidelines.** Whether an asynchronous, AI-assisted consultation reviewed by a Vaidya fits the AYUSH telemedicine guidelines, and what the patient must be told (§6.2).
10. **The privacy notice.** The full notice text, and its version history.
