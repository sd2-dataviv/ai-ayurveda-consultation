# 02 · Architecture and Design

## 1. System context

```mermaid
flowchart LR
  subgraph Clinic kiosk
    UI[React app<br/>consultation · results · summary]
  end
  subgraph Patient phone
    MY[React app /my<br/>register · consult · plans · chats]
  end
  subgraph Vaidya and admin
    DR[React app<br/>review · records · messages · therapy rooms]
  end
  UI -- HTTPS / staff JWT --> API
  MY -- HTTPS / patient JWT --> API
  DR -- HTTPS / staff JWT --> API
  subgraph Backend [FastAPI]
    API[REST routers] --> ORCH[Conversation orchestrator]
    ORCH --> AGENT{Agent<br/>LLM or scripted}
    AGENT -- actions --> AL[Action layer<br/>stage guards · audit log]
    ORCH --> ESC[Escalation and red flags<br/>in code]
    AL --> SVC[Domain services<br/>dosha scoring · plans · rooms]
    API --> SVC
    SVC --> DB[(PostgreSQL)]
    SVC --> ADP[Adapters]
    API --> RELAY[Avatar relay]
  end
  AGENT -.-> LLM[Groq / OpenAI-compatible / Ollama]
  ADP -.-> OTP[OTP / SMS / WhatsApp]
  RELAY -.-> AV[AI Avatar service]
  API -.-> WFH[WorkflowHub auth service]
```

## 2. Key design decisions

| # | Decision | Why |
|---|---|---|
| D1 | **The stage is derived from data, not stored.** `compute_stage()` reads the conversation, visit, assessment, dosha analyses, plan and approval, and returns one of: `identify → concern → assess → analyse → recommend → approval → booking → wrap_up → done`, or `handed_over`. `assess` covers the three questionnaire sections (health history, Prakriti, Vikriti); `analyse` lasts until the Prakriti is stored; `booking` lasts while approved therapies still need a room. A patient consulting from home is already identified, so their conversation starts at `concern` | The AI can't skip a step by claiming it's done. Restarting a session resumes in the right place |
| D1a | **One `assess` stage with sections, not three stages.** The conversion plan listed `history → prakriti → vikriti` as separate stages. They are built as one stage, with each question carrying a `section`; the UI hints carry `sections` (done and total per section) and the screen shows section progress | One tool (`save_assessment`) and one set of stage guards cover the whole questionnaire, and skip logic and answer reuse work across sections |
| D2 | **Actions are gated by stage.** Each action lists the stages it's allowed in, and the action layer refuses it anywhere else. Actions marked as code-only (working out the doshas, offering, booking and deferring slots) are also refused when the call comes from the LLM path | A mistake can't jump ahead, for example drafting a plan before the doshas are worked out |
| D3 | **One action layer.** Every action, whether triggered by the LLM's decision, the scripted agent or a code automation, goes through `ActionLayer.call()`. That call checks the stage, validates the arguments, runs the service, writes an `ai_actions` row and re-checks the escalation rules | Covers NFR-02 and NFR-04 in one place |
| D4 | **Deterministic steps are automated in code.** The doshas are worked out as soon as the questionnaire is complete. The plan is drafted as soon as the doshas are stored. Approval is requested as soon as a draft passes the safety checks. After approval, therapy slots are offered, then the visit is wrapped up | The LLM is used for language, not sequencing |
| D5 | **Two agents behind one interface.** `LLMAgent` uses an OpenAI-compatible chat API (Groq by default) as the conversational layer (D8) and to word the results, draft and approval messages. `ScriptedAgent` is a rule-based fallback for offline demos, tests and provider failures. Both act only through the action layer | The app works end to end without a key, and tests are deterministic |
| D6 | **Catalogue-only plans; formulations only from a Vaidya.** The recommendation engine selects from `catalogue_items` and leaves out every `prescriber_only` item. Drafting rejects any ID that isn't in the catalogue, and rejects `prescriber_only` items unless a doctor is acting. The Vaidya adds formulations in review, with their own instructions | The AI never makes up a therapy, herb or advice item, and never prescribes |
| D7 | **Adapters for external systems.** OTP and messaging have an interface plus a mock; the real implementation plugs in behind the same interface. Today only the mock messenger exists | External providers aren't connected yet (see 01 §5) |
| D8 | **Conversational layer with guard rails.** On each typed reply the LLM sees the patient's memory (first name, age, gender, today's concern in their own words, answers so far, previous visits and plans, the last note) and returns `{intent, value, reply}`. Code acts on that decision: it saves an answer only to the current question and only with a valid option, starts the visit, or hands over (only on an explicit request or a medical problem). It then adds the next question verbatim. Identity and OTP, tapped options, therapy slot choices, dosha scoring, drafting and approval stay in code. Red flags and injuries are caught by code rules before the model is asked. Only code states results: a reply that tells the patient their dosha before `services/dosha.py` has worked out the Prakriti, says the plan is approved before a Vaidya has approved it, or says a time is booked is dropped, and the next step from code is still shown | A purely tool-calling model guessed answers and claimed things were done; a purely scripted flow felt robotic and forgot context |
| D9 | **Therapy-room availability is computed, not stored as slots.** Rooms have capabilities, hours and a turnover buffer; free slots are worked out from bookings and blocks on request. Offers are spread across the day (at most one each morning, afternoon and evening). Booking locks the room row and re-checks, and a Postgres exclusion constraint is the last line of defence. Slot times are only ever stated by code | No slot table to keep in sync; double booking is impossible even under concurrent requests |
| D10 | **Follow-up chats are separate threads, not reopened consultations.** A `threads` row per patient and past visit (plus one general) with its own messages. Who answers is decided in code: `mode=ai` → the follow-up assistant (`ai/followup.py`), with facts from approved data only; `mode=staff` → the clinic team. Red flags, symptoms and requests for a person are detected in code before the model sees the message | Old visits stay as signed off; a manipulated model can't change plans or bookings or avoid a hand-over |
| D11 | **One rule check for rooms, Vaidyas and equipment** (`services/ot.evaluate`), used both to offer slots (only slots with no problem at all) and to book or move one. Rules are hard (overlaps, blocks, leave, no equipment, unsuitable room, past) or soft (outside hours, holiday, Vaidya off shift); staff may override soft rules with a recorded reason. Exclusion constraints guard each of room, Vaidya and equipment. Each booking has a `version`; changes quote it | The chat and the staff calendar can never disagree about what is free; a race or a stale screen can't double-book |
| D12 | **Dosha scoring is code, not the model.** `services/dosha.py` (engine `rules-v1`) scores the Prakriti and Vikriti from option weights in `questionnaire.json` and stores them as `analyses` rows. The explanation the patient reads is also built in code when the LLM fails or has no key; with an LLM, the model words the same numbers | Results are reproducible and auditable; the model can't invent a constitution |
| D13 | **Hybrid access with two kinds of token.** The kiosk uses a staff token (operator). A patient at `/my` gets their own token (`role=client`, 7 days) after mobile + OTP. The consultation endpoints accept either; a patient token reaches only conversations that patient started online (`context.channel = "online"`), and every staff route refuses it | One flow and one screen serve both, and a patient can never reach another patient's data or a staff function |
| D14 | **Emergency wording is fixed text.** A red flag produces `EMERGENCY_MESSAGE` or `CRISIS_MESSAGE` from `services/escalation.py`, never LLM text, even while a Vaidya has the conversation. The escalation is `priority=urgent` and sorts first in the queue; the UI hints carry it as `emergency` so the screen keeps a banner up | A safety message must not depend on a model or on someone reading the queue |

## 3. Backend layout

```
backend/app
├── main.py              FastAPI app, middleware (no-store, request id), routers, /api/health
├── config.py            Settings from env (pydantic-settings)
├── db.py                Async SQLAlchemy engine/session
├── models.py            ORM: data model in 03-data-model.md
├── schemas.py           Pydantic request/response models
├── security.py          JWT (staff and patient), bcrypt, role guards, WorkflowHub X-Wfh-User check
├── shared_api.py        The endpoints shared with other apps through WorkflowHub (matches node.yaml)
├── seed.py              Catalogue, therapy rooms, equipment, demo staff, Vaidya hours
├── logging_setup.py     Redacting log filter (NFR-06)
├── idempotency.py       Idempotency-Key store (NFR-07)
├── api/                 Routers: auth, platform_sso, clients, visits, conversations, doctor, records, messages,
│                        catalogue (+ library, knowledge, public summary), me (patient portal), ot, avatar
├── services/            Domain logic: clients, visits, assessment, dosha, recommendations, prescriptions,
│                        escalation, summary, consents, history, threads, otp, ot, ot_reports, platform_users, state
├── ai/
│   ├── tools.py         Action specs + ActionLayer
│   ├── agents.py        LLMAgent + ScriptedAgent
│   ├── followup.py      Follow-up chat assistant
│   ├── providers.py     OpenAI-compatible chat client (Groq / OpenAI / Ollama)
│   ├── prompts.py       System and conversational prompts (safety rules)
│   └── orchestrator.py  Turns, automations, events (approval decided, Vaidya joined, hand-back, room changes)
├── integrations/        messaging (mock OTP/SMS), platform_auth (WorkflowHub), avatar (relay and speech)
└── knowledge/           questionnaire.json, rules.json, catalogue.json (versioned, placeholder content)
```

Migrations: one Alembic migration, `backend/alembic/versions/0001_initial.py`. It's a new product with a new database, so there is no upgrade path from the skincare schema.

## 4. A conversation turn

```mermaid
sequenceDiagram
  participant U as Patient (kiosk or /my)
  participant API as /conversations/{id}/messages
  participant O as Orchestrator
  participant E as Escalation rules
  participant A as Agent
  participant L as ActionLayer
  U->>API: text + client_message_id
  API->>API: staff token, or the owning patient's token
  API->>O: handle_user_message
  O->>O: dedupe client_message_id (exactly once)
  O->>E: check(user message): red flag, "talk to a Vaidya", injury
  alt red flag
    O-->>U: fixed emergency message, urgent hand-over
  else other hand-over
    O-->>U: hand-over message, mode = handed_over
  else
    O->>A: turn(stage, memory)
    A->>L: call(action, args, reason)
    L->>L: stage guard + validate + run service
    L->>L: write ai_actions row
    L->>E: check(state): pregnancy, under 18, medicines…
    O->>O: automations (doshas / draft / approval request / slot offer / wrap-up)
    O-->>U: assistant messages + UI hints (quick replies, question and sections, booking, emergency)
  end
```

While a Vaidya has the conversation the AI stays silent, except that a red flag still gets the fixed emergency message.

## 5. Visit and plan state machines

```mermaid
stateDiagram-v2
  [*] --> in_progress
  in_progress --> awaiting_approval: request_approval
  in_progress --> escalated: rule fired / patient asked
  awaiting_approval --> approved: Vaidya approves / edits
  awaiting_approval --> escalated: Vaidya rejects
  escalated --> in_progress: Vaidya hands back to AI
  escalated --> approved: Vaidya prescribes
  approved --> completed: wrap-up done
```

Plan (`prescriptions`): `draft → pending_approval → approved | rejected`. Redrafting after a rejection creates version n+1. Approval needs the Vaidya's registration number.

## 6. Frontend

- Vite, React 18 and TypeScript, with React Router.
- No state library. Server state is fetched per screen, and health data is held in memory only (NFR-06). The staff token (`ayur.token`) and the patient token (`ayur.client`) are the only things in `sessionStorage`.
- **Consultation screen** (`pages/Session.tsx`) runs in two modes from one component:
  - **kiosk** (`/session/:id`, operator or admin): consent first on `/`, the talking avatar, and voice-only mode when the avatar can't be used;
  - **patient** (`/my/consult/:id`, patient token): the same screen inside the `/my` frame; the browser's own voice instead of the avatar; "Leave (you can come back)".

  Both have a stage rail, a text box, quick-reply chips, microphone input (Web Speech API, en-IN), section progress for History, Prakriti and Vikriti, the emergency banner, and Results and History tabs.
- **Results** shows the Prakriti percentages and type, the aggravated doshas and agni (with a low-confidence note), and the plan grouped by kind, marked as a draft until approved.
- **Summary** shows the approved plan, the Vaidya's name and registration number, appointments and the disclaimer. The public share link (`/s/:token`) uses the same view.
- **Vaidya console** (`/doctor`): the Review queue (urgent cases first, then hand-overs, cases with a Vaidya, approvals and waiting chats), Messages, Records (filter by outcome and channel) and a visit detail page: answers by section, safety flags, dosha results, consents, transcript, editable plan (formulations with a dose field) and the action log. Actions are approve, edit, reject, take over, hand back and prescribe. A Vaidya without a registration number is asked to add one.
- **Therapy rooms** (`/ot`, Vaidyas and admins): day calendar, to-book and to-confirm lists, checklist and stages, setup (rooms, equipment, hours, holidays) and reports.
- **Herb library** (`/library` for staff, `/my/library` for patients): read-only catalogue view.
- **Patient portal** (`/my`): sign in or register (with the consent notice), start or continue a consultation from home, Prakriti card, past consultations and upcoming therapies, chats with the clinic, consent management. `/my/visits/:visitId` shows an approved plan.

## 7. Deployment

`docker-compose.yml` runs three containers:
- `db`: postgres:16-alpine, reached only by the API, data in the `pgdata` volume;
- `api`: runs `alembic upgrade head`, seeds the catalogue, rooms and equipment (and demo staff with `SEED_DEMO_USERS=1`), then starts uvicorn;
- `web`: nginx, serving the built React app on container port 8080 and forwarding `/api` (including the avatar WebSocket) to `api`.

TLS ends at nginx or an upstream load balancer. There is no file storage: no photos or uploads are kept.
