# Plan: AI Ayurveda Consultation Platform (converted from AI Skincare Assistant)

## Context

We want an AI-assisted Ayurveda consultation platform:
- The AI does the intake: concerns, health history, and the Prakriti and Vikriti questionnaires.
- It drafts a wellness plan from a vetted catalogue.
- A registered Ayurvedic practitioner (Vaidya) reviews, edits and approves the plan before the patient sees it.
- Patients then book Panchakarma therapy and chat about their plan.

The existing **AI Skincare Assistant** (`D:\Aman Data\ai-skincare-assistant\ai-skincare-assistant`) already has most of the hard parts:
- a stage machine worked out from the data, and AI tools limited by stage;
- one audited action layer;
- escalation enforced in code, and plans drawn only from the catalogue;
- OTP, doctor approval with versioned prescriptions, and follow-up chat threads;
- treatment-room scheduling, the talking avatar, and WorkflowHub SSO.

**Decisions made**
- Convert a copy of that app; don't start from scratch.
- Consultation model: AI plus Ayurvedic doctor.
- Users: **hybrid**. The clinic kiosk with the avatar stays, and patients can also start a consultation online from `/my` with mobile OTP.
- Keep: the talking avatar, the treatment-room scheduler (repurposed for **Panchakarma therapy rooms**), and WorkflowHub SSO plus the shared API.
- Drop: face photos and skin models, model images, Kaya and D365 import, and the camera UI.
- Out of v1: video consultation, and pgvector RAG (a later phase).

**Hard safety rules (enforced in code, not just in prompts)**
- The AI never diagnoses diseases or prescribes medicines.
- Herbal formulations can only be added by a doctor.
- Red-flag symptoms trigger emergency guidance plus a hand-over to a person.
- Pregnancy, breastfeeding, under-18, chronic conditions on medication, and herb–drug interactions all go to a person.
- Every approved plan carries the practitioner's name and registration number (AYUSH telemedicine guidelines).
- Consent is recorded with a versioned notice (DPDP).

## Phase 0: Bootstrap the new repo in `D:\Aman Data\ai-ayurveda-consultation`

- Copy source only from the extracted skincare folder. Exclude:
  - `.git`, `backend/.env*` and `.env` (the `.env.example` files are OK);
  - `.venv*`, `node_modules*`, `.pgdata`, `.mypy_cache`, `var`, `dist`;
  - `samples`, `e2e/screenshots`, `e2e/fake-cam.y4m`.
- Then run `git init`. The old git history isn't kept.
- Rename the project:
  - `pyproject.toml` name → `ayurveda-consultation-api`; `index.html` title; README.
  - `node.yaml` key and description.
  - Docker: container `ayurveda-db` on **port 5434**, so it can run beside `skincare-db` on 5433. Update `scripts/windows/dev.ps1`, `docker-compose.yml`, `.env.example` and `Makefile`.
- Remove dependencies: `opencv-python-headless`, `numpy`, `pillow`, and `websockets` only if the avatar relay doesn't need it (check `integrations/avatar.py`).
- Tell the user: the skincare zip and folder contain `backend/.env` files. Rotate the LLM key, platform service-account password, JWT secret and any other secrets in them.
- **Naming:** keep internal table and class names (`clients`, `visits`, `prescriptions`, `ot_*`) to avoid churn. Change only user-facing text: Patient, Consultation, Wellness plan, Therapy rooms.

## Phase 1: Backend domain conversion

**Delete** the skin-only modules, their routers in `app/main.py`, and their tests:
- `services/photos.py`, `services/analysis.py` (rewritten below), `services/model_images.py`, `services/kaya_import.py`
- `integrations/analysis_engine.py`, `integrations/skin_models.py`, `integrations/kaya.py`, `integrations/d365.py`
- `api/model_images.py`, `api/kaya.py`
- `scripts/kaya_import.py`, `scripts/sample_photos.py`, `scripts/fake_skin_models.py`
- tests `test_skin_models.py` and `test_kaya_import.py`

`find_or_import_client` in `ai/tools.py` becomes find-or-create; it no longer imports from D365.

**Migrations:** replace the 7 skincare migrations with one fresh `0001_initial` migration. The models are the same minus `photos`, `model_images` and `kaya_*`, plus the new tables below. It's a new product with a new database, so there's no upgrade path to keep.

**Stage machine** (`services/state.py` `compute_stage`, `ai/tools.py` `ACTIVE`/`AFTER_CLIENT` and tool stage sets):

`identify → concern → history → prakriti → vikriti → analyse → recommend → approval → booking → wrap_up → done | handed_over`

- The `capture` stage and `upload_photo` are removed.
- `history`, `prakriti` and `vikriti` are sections of one questionnaire, each tracked as complete in `Assessment.answers` / `flags`. `save_assessment` stays as the only tool that saves answers.

**Knowledge files** (`app/knowledge/`, same loader in `__init__.py`). Content is placeholder, with a `note` that it needs BAMS/clinical sign-off.
- `questionnaire.json`: questions now carry a `section`.
  - `history`: age-sensitive flags, pregnancy and breastfeeding, current medications (free text → `medication_tags`), allergies, chronic conditions (diabetes, hypertension, thyroid, kidney, liver, heart), surgery.
  - `prakriti`: about 20 lifelong traits (frame, skin, hair, appetite, sleep, temperament, weather tolerance…). Each option scores `vata`, `pitta`, `kapha`.
  - `vikriti`: current state (agni and digestion, bowel, sleep quality, stress, energy, symptoms and duration). Options score dosha aggravation and set concerns.
- `rules.json`:
  - `programmes`: general_wellness, digestive_health, stress_sleep, joint_mobility, skin_hair, womens_wellness, weight_metabolic, panchakarma. Each has concerns and keywords.
  - `concern_keywords`.
  - `herb_drug_conflicts`: anticoagulant, antidiabetic, antihypertensive, thyroid, immunosuppressant, sedative, lithium.
  - `chronic_condition_tags`.
  - **`red_flag_phrases`**: chest pain, breathlessness, fainting, blood in stool or vomit, sudden weakness or slurred speech, high fever, severe abdominal pain, suicidal thoughts, unexplained weight loss.
  - `human_request_phrases`, with Ayurveda wording added: vaidya, doctor.
- `catalogue.json`: item `kind` is one of:
  - `diet` (dosha-specific guidance), `lifestyle` (dinacharya, ritucharya), `yoga` (asana and pranayama sets);
  - `therapy` (Panchakarma: Abhyanga, Shirodhara, Swedana, Nasya, Basti, Virechana). These carry `room_type`, `duration_min`, `equipment_type`, `needs_doctor`, sessions and interval;
  - `formulation` (classical herbs). These carry `prescriber_only: true`, `contraindications` and `interactions`;
  - `doctor_consult`.
  - Items keep their `concerns` and gain `doshas` (which doshas they balance).

**Dosha scoring** (new `services/dosha.py`, replacing `services/analysis.py` skin scoring). This is deterministic code, not the LLM:
- Prakriti % per dosha and its type (single, dual or tridoshic).
- Vikriti aggravation per dosha, plus the agni type.
- Results are stored as `Analysis(kind="prakriti" | "vikriti", engine="rules-v1", result, confidence)`. Confidence is low when answers were skipped or scores are near-ties, which sets a `low_confidence` flag for the doctor to see. It does not escalate.
- The `analyse` stage runs automatically once the questionnaire is complete (the existing D4 automation in `ai/orchestrator.py`).

**Recommendations** (`services/recommendations.py`): keep `client_conditions` and `safety_check`, with these changes:
- Match catalogue items on concerns and aggravated doshas instead of skin findings.
- `STRONG_ACTIVES` becomes herb–drug interaction checks: `interactions` on the item versus `medication_tags` and chronic conditions.
- **The AI draft excludes `prescriber_only` items.** `draft_prescription` rejects them with an error. Doctors add formulations in review through the existing edit-plan path, which allows any catalogue item.

**Escalation** (`services/escalation.py`):
- Remove the triggers `non_skincare_finding` and `low_confidence`.
- Keep `under_18`, `pregnancy`, `breastfeeding`, `user_requested`, `doctor_rejected`, `ai_requested` and `staff_requested`.
- `medication_conflict` becomes herb–drug or chronic condition on medication.
- `medical_concern` is extended by **`emergency_red_flag`**:
  - The orchestrator sends a fixed emergency message right away ("call 112 / go to the nearest hospital"), not LLM text.
  - Then it hands over with high priority, and the doctor queue lists these first.
  - The same red-flag check runs in follow-up threads (`ai/followup.py`, `services/threads.py`).

**AI prompts** (`ai/prompts.py`, `ai/agents.py` ScriptedAgent copy, `ai/followup.py`):
- Rewrite for Ayurveda wellness intake.
- Say explicitly: no diagnosis, no medicines or doses, wellness language only, defer to the Vaidya.
- The ScriptedAgent covers the new stages so tests and offline demos still run.
- Keep the OpenAI-compatible provider (Groq default) unchanged.

**Plan summary** (`services/summary.py`, `services/prescriptions.py`):
- The approved plan shows Prakriti and Vikriti, then diet, lifestyle, yoga and therapies, then formulations if a doctor added them.
- It shows the approving practitioner's name and registration number. `users` already has a registration number; make it required for the doctor role.
- It carries a standard disclaimer.

## Phase 2: Hybrid access (online self-consultation) and consent

- **Self-registration:** `POST /client-auth/register` takes name, DOB, gender, mobile and a consent flag. It sends an OTP and gives the same response whether or not the number exists (no enumeration). Verifying the OTP creates the client and returns the existing `role=client` JWT (`api/me.py`, `security.create_client_token`).
- **New `consents` table:** `client_id`, `purpose` (consultation, recording, marketing), `notice_version`, `granted_at`, `withdrawn_at`, `channel`. Kiosk consent (`Conversation.consent_at`) also writes a row. `/me` gets endpoints to view and withdraw consent.
- **Patient-started consultation:** `POST /me/consultations` creates a `Conversation` already linked to the client, so the stage starts at `concern`. Turn endpoints like the existing `/conversations/{id}/messages` are scoped to the client JWT (or the existing router accepts either an operator or the owning client). Booking from the patient side uses the same `offer_ot_slots` / `book_ot_slot` tools; slots stay tentative until staff confirm.
- Rate-limit OTP start and register (reuse the attempt counting in `services/otp.py`).

## Phase 3: Panchakarma therapy rooms (repurpose OT)

- Only data and labels change; the scheduler logic in `services/ot.py` stays.
- Seed rooms: Abhyanga Room 1 and 2, Shirodhara Room, Swedana and Steam Room, Consultation Room.
- `room_type`: abhyanga, shirodhara, swedana, basti, consult.
- Equipment: Droni table, Shirodhara stand, Steam chamber.
- Readiness checklist items (`ot_readiness_items` seeding): fasting or light meal, oil allergy check, BP check, consent.
- UI label "Treatment rooms" → "Therapy rooms". The `/ot` route stays.
- Rewrite fixtures in `tests/test_ot.py` and `tests/test_ot_resources.py`; the logic tests stay.

## Phase 4: Frontend

- **Session** (`pages/Session.tsx`):
  - Remove the camera and Mirror flow (`components/Mirror.tsx`, `ModelPictures.tsx`, `KayaRecord.tsx` are deleted).
  - Add a section progress indicator (History → Prakriti → Vikriti).
  - `ResultsPanel.tsx` shows the dosha bars (reuse the severity bar styles) and the draft plan grouped by kind.
  - The avatar is kept (`src/avatar/*`, `api/avatar.py`).
- **The same Session component runs in two modes:** kiosk (operator token, `/session/:id`) and patient (client token, new `/my/consult/:id`). `lib/api.ts` picks the token.
- **MyPortal:**
  - Registration form with the consent notice.
  - A "Start a new consultation" button.
  - Prakriti profile card, plans, therapy bookings, chats, and consent management.
- **DoctorConsole:**
  - The visit detail shows the questionnaire answers by section, dosha results and flags.
  - The plan editor can add `prescriber_only` formulations with dose and instructions in free text.
  - Emergency escalations sort to the top.
  - The photo panels are removed.
- **New read-only "Herb library" page** listing `formulation` and `diet` catalogue entries (name, uses, cautions), for staff and patients. This is the v1 "Herbal knowledge base"; RAG comes later.
- **Rebrand** in `styles.css` (earthy palette), app name and copy. `lib/types.ts` drops the photo and analysis types and adds the dosha types.
- WorkflowHub SSO (`lib/platformSso.ts`, `api/platform_sso.py`, `shared_api.py`, `node.yaml` `api:`) stays. Update the shared endpoint list to match the routes that still exist.

## Phase 5: Docs and tests

- Update `docs/01-06` and `docs/08-09` for Ayurveda. Delete `docs/07-skin-models.md` and `docs/10-kaya-import.md`. Add a safety and compliance section: AYUSH telemedicine guidelines, DPDP consent, and the open questions that need clinical or legal sign-off.
- Tests (pytest on real Postgres, as today):
  - **Rewrite** `test_consultation_flow.py` (kiosk and patient-online flows end to end, to approval and booking), `test_escalation_and_safety.py` (red-flag emergency message, pregnancy, herb–drug, under-18), `test_units.py` and `test_services.py`.
  - **New:**
    - `test_dosha.py`: scoring, ties, skipped answers.
    - `test_self_registration.py`: no enumeration, consent rows, a client token can't reach staff routes or another client's consultation.
    - `test_prescriber_only.py`: the AI draft can't include formulations; a doctor can.
  - **Keep and adjust:** `test_threads`, `test_records`, `test_history`, `test_api_security`, `test_platform_sso`, `test_avatar`, `test_shared_api`, `test_llm_agent`, `test_ot*`.
- e2e (`e2e/run.mjs`, `chats.mjs`, `ot.mjs`): update selectors and flow (no camera). Add a patient-online run.

## Verification

1. `scripts\windows\dev.ps1 setup` then `start`. The DB is on 5434, the API on :8000 (`/api/docs` loads), and the web app on :5173.
2. `scripts\windows\dev.ps1 test`: all backend tests pass. Also run `npm run typecheck` (`make typecheck` equivalent) in `frontend`.
3. Manual kiosk run as `operator@clinic.local` (no LLM key, scripted agent):
   - OTP `123456`, consent, concern, the three questionnaire sections, Prakriti result and draft plan.
   - Then as `doctor@clinic.local`: add a formulation and approve.
   - The patient sees the plan with the doctor's registration number. Book Abhyanga and confirm it on `/ot`.
4. Manual online run: open `/my`, register a new mobile, consult from home, get approval, chat in the follow-up thread.
5. Safety checks:
   - Typing "I have chest pain" shows the fixed emergency message and moves the visit to the top of the doctor queue.
   - "I'm pregnant" in history hands over.
   - "I take warfarin" excludes conflicting items and escalates.
6. Run with `LLM_API_KEY` set: `backend/scripts/llm_smoke.py`, updated for the new stages.
7. Run the e2e scripts in `e2e/` against `api-demo` and `web`.
