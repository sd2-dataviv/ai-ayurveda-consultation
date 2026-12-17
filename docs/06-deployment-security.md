# 06 · Deployment, Security and Operations

## Environments

| | Development | Production |
|---|---|---|
| Database | Postgres 16 on `127.0.0.1:5434`: a project-local cluster (`scripts/dev-db.sh`, Linux/macOS) or the Docker container `ayurveda-db` (`scripts\windows\dev.ps1`, Windows). Databases `ayurveda` and `ayurveda_test` | Managed Postgres 16, or the `db` service in `docker-compose.yml` |
| LLM | `scripted` if no key; Groq `openai/gpt-oss-120b` with `LLM_API_KEY` | Groq, another OpenAI-compatible provider, or self-hosted Ollama/vLLM through `LLM_BASE_URL`. Decide which before go-live (01 §6.4) |
| Messaging | Mock (an in-memory outbox) | A real SMS/WhatsApp provider still has to be plugged into `app/integrations/messaging.py`; until then no OTP or text is delivered |
| OTP | `mock` (code `123456`) | `OTP_MODE=sms`. **The API refuses to start in production with `OTP_MODE=mock` or the default `JWT_SECRET`** |
| Talking avatar | Off unless `AVATAR_WS_URL` is set | `AVATAR_WS_URL` plus a platform service account (docs/09) |

## Deploying with Docker

```bash
cp .env.example .env        # set JWT_SECRET, POSTGRES_PASSWORD, LLM_API_KEY, ENVIRONMENT=production, OTP_MODE=sms,
                            # SEED_DEMO_USERS=0, and ADMIN_EMAIL / ADMIN_PASSWORD for the first admin
docker compose up -d --build
docker compose port web 8080
```

The `api` service reads `.env` through `env_file`; other variables in your shell are not passed in. On start, the `api` container runs `alembic upgrade head`, seeds or updates the catalogue, the therapy rooms and equipment, creates the admin from `ADMIN_EMAIL` / `ADMIN_PASSWORD` if they are set and the account doesn't exist (and the demo staff when `SEED_DEMO_USERS=1`), gives any Vaidya without hours the default hours, then starts uvicorn. Put TLS in front of `web` on port 8080, for example a load balancer or Caddy. The microphone only works over HTTPS (or localhost).

## Must-haves

| Must-have | Implementation | Verified by |
|---|---|---|
| Consent before the session | Kiosk: `POST /conversations` returns 400 without both consents; consent rows are written when the patient is identified. Online: registration and `POST /me/consultations` need the consultation consent. Each row records the purpose and notice version | `test_consent_required`, `test_self_registration.py` |
| Every AI action logged with inputs, result and reason | `ActionLayer.call()` writes `ai_actions`. Blocked and failed actions are logged too. Staff REST calls are logged as `actor=staff` | `test_full_kiosk_consultation_happy_path`, `test_ai_cannot_skip_stages` |
| No plan without Vaidya approval | Plan state machine. `build_summary` and `share` refuse anything not approved. The draft is labelled as a draft. Approval needs a registration number. Formulations are added only by a Vaidya | Summary returns 403 before approval; `test_prescriber_only.py`; `test_doctor_without_registration_number_cannot_approve` |
| Safety rules in code | `services/escalation.py` runs after every action and on every patient message; red flags get fixed wording and an urgent hand-over. In `handed_over` mode the AI can't act | `test_escalation_and_safety.py` |
| HTTPS, auth on every endpoint, no secrets in the repo | JWT on every route except the public ones listed in 04. Patient tokens are refused by staff routes. Secrets come from env. `.env` files are git-ignored and docker-ignored. Security headers are set and CORS is restricted | `test_endpoints_require_auth`, `test_patient_token_cannot_reach_staff_routes` |
| No health data on the device, in logs or analytics | `Cache-Control: no-store`. The frontend keeps health data in memory; only the sign-in tokens are in `sessionStorage`. Log redaction is on. There's no analytics SDK. No photos are taken or uploaded | `test_log_redaction`, `test_no_store_header` |
| Exactly-once submission, limited retries | `client_message_id` unique key, `Idempotency-Key` store and state-machine guards. Integration and LLM calls are tried at most 3 times. The OTP has attempt and send limits | `test_message_exactly_once`, idempotency assertions in the room tests |

Safety and compliance (clinical content, red flags, consent, data sent to the LLM, open questions) are in [01 §6](01-requirements.md#6-safety-and-compliance).

## Security notes

- **Rotate inherited secrets.** This repo was created from the AI Skincare Assistant, whose folders and zips contained `.env` files with real values. Rotate everything that was in them: the LLM API key, the JWT secret, the platform service-account password and any other credentials. Don't copy any `.env` file from the skincare project into this one.
- **No health data on devices.** Health data stays in server memory and Postgres. The browser holds it in memory only; the staff token (`ayur.token`) and the patient token (`ayur.client`) are the only values in `sessionStorage`, and both go when the tab closes.
- **No photos.** The camera, face photos and image analysis were removed in the conversion. Nothing is uploaded and there is no file storage to secure.

## Threats to watch in production

- **Prompt injection through the patient's words.** The model only returns an intent and a reply; code decides what happens, saves only a valid answer to the current question, and never lets the model score doshas, draft, prescribe, book or approve. Escalation and red flags run in code, so a manipulated model can't avoid a hand-over.
- **Patient sign-in and registration.** `/api/client-auth/start` answers the same for unknown numbers, and `/api/client-auth/register` always sends a code, so neither lists patients. Patient tokens carry `role=client` and every staff route refuses them; patient routes check ownership on every consultation, thread, visit and summary. Set `PUBLIC_BASE_URL` so texts link to `/my`. Turn home consultations off with `ONLINE_CONSULTATIONS_ENABLED=false` if needed.
- **OTP abuse.** Limits are 3 sends per 10 minutes and 5 attempts per code, per number. Put rate limiting at the edge too, especially on `/client-auth/register`, which sends to any number.
- **Data leaving the app.** Health answers go to the LLM provider when a key is set, and reply text goes to the avatar service on the kiosk (01 §6.4). In voice-only mode the reply text is sent to the speech engine in the URL's query string, so make sure that service doesn't log URLs.
- **Retention.** Retention periods aren't defined yet (DPDP Act 2023). Add a scheduled purge once legal sets them. There's no erasure tool either (01 §6.3).

## Operations

- **Health:** `GET /api/health` reports the LLM in use, the dosha engine (`rules-v1`), whether online consultations are on, the privacy notice version, whether SSO is on, and the avatar and its platform-token source (never the token).
- **Audit:** the `ai_actions` table is the audit trail. The Vaidya console shows it per visit.
- **Switching the LLM:** set `LLM_PROVIDER` to `groq`, `openai`, `instaviv` or `ollama` (plus `LLM_API_KEY`, `LLM_MODEL` and `LLM_BASE_URL`), or `scripted` to send nothing to a model. If the provider fails, the scripted agent answers that turn, so the consultation never stalls.
- **Clinical policy settings:** `DOSHA_MIN_CONFIDENCE`, `CLIENT_SEES_DRAFT_PLAN`, `ONLINE_CONSULTATIONS_ENABLED` and `PRIVACY_NOTICE_VERSION` (bump it whenever the notice text changes). All need sign-off (01 §6).
- **Knowledge files:** edit `backend/app/knowledge/*.json`, then re-run the seed (`python -m app.seed`) to update the catalogue. The questionnaire and rules are read from the files at start-up, so restart the API.
- **The talking avatar:** see [09-avatar.md](09-avatar.md). **WorkflowHub sign-in and sharing:** see [08-platform-sso.md](08-platform-sso.md).
