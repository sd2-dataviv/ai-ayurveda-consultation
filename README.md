# AI Ayurveda Consultation

An AI assistant runs the intake for an Ayurvedic wellness consultation, and a registered Vaidya stays in charge:
- identifies the patient by OTP on their mobile;
- asks about their concern in their own words;
- asks one questionnaire in three parts: health history, Prakriti (lifelong constitution) and Vikriti (how they are now);
- works out the doshas **in code** (not by the AI model): Prakriti percentages and type, aggravated doshas and agni;
- drafts a wellness plan from the clinic catalogue: diet, daily routine, yoga and breathing, Panchakarma therapies and consultations;
- hands everything to a Vaidya, who reviews it, may edit it and add herbal formulations with dose instructions, and approves it;
- books the plan's therapies into the clinic's Panchakarma therapy rooms, and sends the patient their approved plan.

**Safety rules are enforced in code, not left to the AI.** The AI never diagnoses and never prescribes; herbal formulations are added only by a Vaidya. Red-flag symptoms (chest pain, breathlessness, fainting, stroke signs, thoughts of self-harm…) get a fixed emergency message (call 112, or Tele MANAS 14416) and an urgent hand-over, first in the Vaidya's queue. Pregnancy, breast-feeding, under-18s, medicines that can interact with herbs, and medical problems go to a person. Every approved plan shows the Vaidya's name and registration number, and consent is recorded per purpose against a versioned privacy notice.

The clinical content (questionnaire, rules, catalogue, red-flag list) is **placeholder** and needs sign-off by a qualified practitioner before patients use the app. See [Safety and compliance](docs/01-requirements.md#6-safety-and-compliance) for what the software does and what still needs clinical or legal sign-off.

Patients can consult two ways:
- **At the clinic**, on a kiosk signed in by an operator, with a talking avatar.
- **From home**, at `/my`: they register with their mobile number and a one-time code, consent, and run the same consultation on their phone. Afterwards `/my` shows their Prakriti, their approved plans, their therapy bookings and a chat with the clinic, and lets them manage their consent. Therapy times picked from home (or on the kiosk) stay tentative until staff confirm them.

Each consultation is filed under one of the clinic's services: **Digestive Wellness, Stress & Sleep, Joint & Mobility, Skin & Hair Care, Weight & Metabolism, Women's Wellness, Panchakarma Programme, General Wellness** or **Vaidya Consultation**, picked from what the patient says. A returning patient's next session is its **Follow Up** (or **Vaidya Follow Up**). The services are set in `backend/app/knowledge/rules.json`.

**Stack:** FastAPI and SQLAlchemy 2 (async) with PostgreSQL 16 and Alembic. React 18, TypeScript and Vite. Groq (or any OpenAI-compatible LLM, including a self-hosted one) for the conversation, with a deterministic offline fallback.

## Quick start (Linux/macOS, no Docker)

You need Python 3.12 with [uv](https://docs.astral.sh/uv/), Node 18+, and the PostgreSQL 16 server binaries (`postgresql-16`).

```bash
make setup        # local Postgres on 127.0.0.1:5434, Python venv, npm install, migrations, seed and demo users
make api          # terminal 1 → http://127.0.0.1:8000/api/docs
make web          # terminal 2 → http://localhost:5173
```

## Quick start on Windows

No `make` on Windows: use `scripts\windows\dev.ps1` in PowerShell (needs Docker Desktop, Python 3.12+, Node 20+).

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\windows\dev.ps1 setup   # first time: DB container, backend\.venv-win, npm ci, migrate, seed
powershell -ExecutionPolicy Bypass -File .\scripts\windows\dev.ps1 start   # DB + API :8000 + web :5173 (logs in var\logs)
powershell -ExecutionPolicy Bypass -File .\scripts\windows\dev.ps1 stop    # stop API and web (the DB container keeps running)
powershell -ExecutionPolicy Bypass -File .\scripts\windows\dev.ps1 test    # backend tests
```

PostgreSQL runs in Docker (container `ayurveda-db`, 127.0.0.1:5434, data in the `ayurveda-pgdata` volume, test database `ayurveda_test`), so it can run beside the skincare app's database on 5433. A `.venv` or `node_modules` copied from Linux won't run on Windows: the script uses `backend\.venv-win`, and `npm ci` reinstalls `node_modules`.

## Trying it out

Sign in with the demo accounts below. The password for all of them is `Demo@12345`.

| Account | Use |
|---|---|
| `operator@clinic.local` | The clinic kiosk: consent, then the AI consultation |
| `doctor@clinic.local` | Vaidya: review queue, records, messages, therapy rooms (Dr. Kavya Rao (BAMS, MD Ayu), Reg. No. KAR-AYU-12345) |
| `admin@clinic.local` | Staff accounts (API), therapy-room setup, and access to the queue |

In mock mode (the default) every one-time code is **123456**. No patients are seeded: any mobile number creates a new patient, who is asked for their name, date of birth and gender. A date of birth under 18 shows the under-18 hand-over.

**At the clinic:** sign in as the operator, tick both consent boxes, give a mobile number and the code, describe a concern ("I feel stressed and can't sleep"), and answer the three sections. The Results tab shows the Prakriti and Vikriti and the draft plan. Then, as the Vaidya, open the draft in the review queue, add a formulation with a dose if you like, and approve. Back on the kiosk, pick a time for each therapy in the plan; confirm it on **Therapy rooms** (`/ot`).

**From home:** open `/my`, register a new mobile number with consent, start a consultation and answer the questions. Leave and come back if you like. Once the Vaidya approves, book the therapy (it stays tentative until staff confirm it), open the plan, and try the chat.

**Safety paths:** type "I have chest pain" at any point (fixed emergency message, urgent at the top of the queue); as a female patient, answer "pregnant" to the first health-history question; say "I take warfarin" for medicines (hand-over, and interacting items excluded); ask "can I talk to a Vaidya?".

To use the real LLM, set `LLM_API_KEY` (Groq) in `backend/.env`; the default model is `openai/gpt-oss-120b` (`LLM_MODEL`). Without a key the scripted agent runs the same flow. With a key, the patient's answers (including medicines, conditions and pregnancy) go to the LLM provider; see [01 §6.4](docs/01-requirements.md#64-data-that-leaves-the-app) before using real patient data.

## Therapy rooms

After the Vaidya approves, the AI books each therapy and in-person consultation in the plan into a suitable Panchakarma therapy room: it offers the three earliest free times, and the patient taps one, asks for other days, or books later. Vaidyas and admins see all rooms on **Therapy rooms** (`/ot`); the kiosk doesn't, because the calendar shows other patients' names. Five demo rooms are seeded (two Abhyanga rooms, a Shirodhara room, a Swedana and steam room and a Vaidya consultation room; 10:00–19:00, Monday to Saturday), with two Droni tables, a Shirodhara stand and a steam chamber.

Bookings also check the Vaidya (working hours, leave, not in two rooms at once) and the equipment a therapy needs (one therapy at a time, plus cleaning time). Times picked in the chat are **tentative** until staff confirm them on the calendar, which texts the patient. Each booking has a pre-therapy checklist (consent form, health re-check, blood pressure, oil allergies, light meal, aftercare); staff check the patient in, start the therapy (only when the checklist is complete), and finish it. Staff can book outside hours, on a holiday or when the Vaidya is off shift with a written reason. The setup tab manages equipment, hours and holidays (admins), and **Reports** shows room utilisation, turnover, on-time starts and no-shows, with a CSV export.

## Herb library

**Herb library** (`/library` for staff, `/my/library` for patients) is a read-only view of the catalogue: what each formulation, diet, practice and therapy is for, the doshas it balances, and its cautions. Formulations are marked "Vaidya only" and never show a dose. A searchable herbal knowledge base is out of scope for v1.

## The talking avatar

On the clinic kiosk, the clinic's AI Avatar service (Meera, `wss://avatar.instavivai.com`) says the assistant's replies with a face and voice. It runs in the service's Direct mode, so it says exactly what the assistant wrote; the app's own assistant still decides every word. Set `AVATAR_WS_URL` and a platform service account (`PLATFORM_SERVICE_EMAIL` / `PLATFORM_SERVICE_PASSWORD`). The browser reaches the avatar only through the API's relay (`/api/avatar/ws`), so the platform token stays on the server. Without it, or when the avatar can't be reached, a voice orb speaks instead. Patients at home get the voice orb with the browser's voice. See [docs/09-avatar.md](docs/09-avatar.md).

## Signing in from WorkflowHub

Opened from WorkflowHub, the app signs clinic staff in automatically with their platform session (matched by email). The login form also takes their WorkflowHub email and password. Platform users with no clinic account become operators (they run consultations); Vaidyas and admins sign in with their clinic accounts. Patients never sign in this way; they use `/my`.

Ten endpoints are shared with other apps and AI agents (`node.yaml` `api:`). WorkflowHub calls them as the person asking, and each keeps its usual role check.

Without a service account, the platform session of the last staff member who signed in is used for the talking avatar. See [docs/08-platform-sso.md](docs/08-platform-sso.md).

## Run with Docker, or upload to WorkflowHub

`python scripts/make_zip.py` builds `dist/ai-ayurveda-consultation.zip` (with the root `.env`), ready to upload as an **application**. The folder follows WorkflowHub's "Building an Application" guide:
- `node.yaml` gives the permanent `key`, a one-line `description`, and the website's container port, 8080.
- `docker-compose.yml` runs the website (`web`: nginx with the React app, forwarding `/api/...`), the `api` and the `db`. Only the container port is listed, so the platform picks the host port.
- Data lives in a named volume, and the database has a health check.

Locally:

```
cp .env.example .env              # then fill in the values
docker compose up --build
docker compose port web 8080      # the address to open
```

Settings and secrets come from `.env`, which the `api` reads through `env_file`. It is never baked into an image, and WorkflowHub never includes it when the code is downloaded. Values in `.env.example`:

| Value | What it does | In `.env.example` |
|---|---|---|
| `LLM_PROVIDER`, `LLM_MODEL` | the AI model: `instaviv` (INSTAVIV LLM API), `groq`, `openai`, `ollama` or `scripted` | `instaviv`, `gpt-oss:20b` |
| `LLM_API_KEY` | the provider's key; turns on the AI model | empty = scripted assistant |
| `JWT_SECRET` | signs staff and patient sign-ins (32+ characters) | a placeholder: change it |
| `POSTGRES_PASSWORD` | database password (the database is never exposed) | a demo value |
| `OTP_MODE` | `mock` accepts the fixed code 123456 (refused in production) | `mock` |
| `PUBLIC_BASE_URL` | the app's public address, used in texts that link patients to `/my` | empty = relative links |
| `SEED_DEMO_USERS` | `1` creates doctor@ / admin@ / operator@clinic.local | `1` |
| `DEMO_PASSWORD` | password for those demo accounts | `Demo@12345` |
| `CLINIC_TIMEZONE` | calendar and slot times | `Asia/Kolkata` |
| `DOSHA_MIN_CONFIDENCE` | below this a Prakriti or Vikriti result is flagged for the Vaidya | `0.6` |
| `CLIENT_SEES_DRAFT_PLAN` | `false` = patients see the plan only after Vaidya approval | `true` |
| `ONLINE_CONSULTATIONS_ENABLED` | patients can register and consult from `/my` | `true` |
| `PRIVACY_NOTICE_VERSION` | recorded with every consent; bump it when the notice changes | `2026-12-v1` |
| `AVATAR_WS_URL`, `PLATFORM_SERVICE_EMAIL`, `PLATFORM_SERVICE_PASSWORD` | the talking avatar and the platform account it signs in with | commented out |

The four policy values need clinical or legal sign-off ([01 §6](docs/01-requirements.md#6-safety-and-compliance)). WorkflowHub injects its own `WFH_*` values (such as `WFH_AUTH_SERVICE_URL`); the compose file leaves them alone.

The microphone needs HTTPS (browsers block it on plain http other than localhost). The zip leaves out local files (`backend/.env`, `.venv*`, `node_modules`, `dist`, `var`, `e2e`) but includes the root `.env`, so treat it as a secret.

**Security:** this repo was created from the AI Skincare Assistant. Rotate every secret that was in that project's `.env` files (LLM key, JWT secret, platform service-account password and any others) and don't copy them here. See [docs/06](docs/06-deployment-security.md#security-notes).

## Tests

```bash
make test          # backend tests on a real Postgres (ayurveda_test): flows, dosha scoring, safety, chats, rooms, SSO, avatar
make typecheck     # frontend TypeScript
make smoke         # one full consultation against the configured LLM (uses the test database)
```

The browser runs in `e2e/` (`make e2e`, `node e2e/patient.mjs`, `node e2e/chats.mjs`, `node e2e/ot.mjs`) have been rewritten for the new flow; no results have been recorded yet. See [docs/05-test-plan.md](docs/05-test-plan.md).

## Project layout

```
docs/        Requirements (incl. safety and compliance) → architecture → data model → API → test plan →
             deployment & security → WorkflowHub SSO → talking avatar
backend/     FastAPI app (app/), knowledge files (app/knowledge/), one Alembic migration, tests, scripts/llm_smoke.py
frontend/    React app: consultation screen (kiosk and patient), results, summary, Vaidya console, therapy rooms,
             herb library, patient portal (/my)
e2e/         Browser end-to-end runs (playwright-core driving system Chrome)
scripts/     dev-db.sh (project-local PostgreSQL), windows/dev.ps1 (Windows setup and run)
```

Start with [docs/01-requirements.md](docs/01-requirements.md) for the requirement IDs, the safety and compliance notes, and the open questions for clinical and legal sign-off.
