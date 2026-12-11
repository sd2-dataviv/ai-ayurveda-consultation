# 04 · API Reference

The interactive OpenAPI docs are at **`/api/docs`** while the API is running. Every route needs `Authorization: Bearer <JWT>` except `/api/health`, `/api/auth/login`, `/api/auth/platform-session`, `/api/auth/platform-config`, `/api/consent-notice`, the patient sign-in and registration routes (`/api/client-auth/...`) and the token-gated `/api/public/summaries/{token}`.

There are two kinds of token:
- **Staff** (`role` = `operator`, `doctor` or `admin`), from `/auth/login` or WorkflowHub sign-in; 12 hours.
- **Patient** (`role=client`), from `/client-auth/verify` or `/client-auth/register/verify`; 7 days. Every staff route refuses it.

## AI actions

Every AI action is a typed action in `app/ai/tools.py`, run through the single action layer, and each has a matching REST endpoint for staff and integrations.

| Action | REST endpoint | Stage |
|---|---|---|
| `send_otp` / `verify_otp` | Inside the conversation | identify |
| `find_or_create_client` | `GET /api/clients?mobile=`, `POST /api/clients/import` (find only), `POST /api/clients` | identify |
| `start_visit` | `POST /api/clients/{id}/visits` | concern |
| `save_assessment` | `PUT /api/visits/{id}/assessment` | assess |
| `run_analysis` (code only) | `POST /api/visits/{id}/dosha` | analyse |
| `get_recommendations` | `GET /api/visits/{id}/recommendations` | recommend |
| `draft_prescription` | `PUT /api/visits/{id}/prescription` (formulations only when a Vaidya calls it) | recommend |
| `request_approval` | `POST /api/visits/{id}/approval` | recommend |
| `escalate_to_doctor` | `POST /api/visits/{id}/escalate` | any active stage |
| `add_note` | `POST /api/clients/{id}/notes` | after identification |
| `share_summary` | `POST /api/visits/{id}/summary/share` | wrap_up, done |
| `set_next_session` | Runs automatically at wrap-up (first booked therapy, else the plan's interval) | wrap_up |
| `offer_ot_slots` (code only) | `GET /api/ot/availability?item_id=&day=&part=&count=` | booking |
| `book_ot_slot` (code only) | `POST /api/ot/bookings` | booking |
| `defer_ot_booking` (code only) | The front desk books later from `GET /api/ot/schedule` → `to_schedule` | booking |

Each action takes a required `reason`, which goes into `ai_actions.reason`. "Code only" actions are refused when the call comes from the LLM path.

## Consultation (kiosk and patient)

The kiosk calls these with an operator token. A patient consulting from home calls the same endpoints, except `POST /conversations`, with their own token, and reaches only conversations they started online; any other conversation answers 404.

| Method and path | Who | Purpose |
|---|---|---|
| `POST /api/conversations` | staff | Kiosk start. Body `{consent_ai, consent_recording, language}`. Returns 400 unless both consents are true. Returns the greeting and UI hints |
| `POST /api/me/consultations` | patient | Home start. Body `{consent_consultation, consent_recording?, language?}`. 400 without the consultation consent, 403 when online consultations are off. Records consent, opens at `concern` |
| `GET /api/conversations/{id}?after_seq=N` | staff, owning patient | New messages and the current UI hints. Used for polling during review or a hand-over |
| `POST /api/conversations/{id}/messages` | staff, owning patient | `{text, client_message_id}`. Exactly once per `client_message_id`; a duplicate replays the first replies |
| `GET /api/conversations/{id}/results` | staff, owning patient | Prakriti and Vikriti (`dosha`), concerns, `channel`, and the plan grouped by kind (the draft only if `CLIENT_SEES_DRAFT_PLAN`), with a disclaimer |
| `GET /api/conversations/{id}/history`, `GET …/visits/{visit_id}/summary` | staff, owning patient | The identified patient's own past consultations and upcoming therapies, and a past approved plan |
| `GET /api/me/consultations` | patient | The patient's own online consultations, newest first, with stage and whether each is still open |

The **UI hints** returned on every turn are:
- `stage`, `mode`, `step`, `steps`, `channel` (`clinic` or `online`)
- `input`: `tel`, `otp`, `date` or `text`
- `quick_replies`
- `question` (assess stage): the next question with its `index`, `total`, `type`, `section` and `section_label`
- `sections` (assess stage): `[{key, label, done, total}]` for Health history, Prakriti and Vikriti
- `emergency`: `{message, crisis}` once a red flag has been raised in this conversation (fixed wording)
- `client_first_name`, `visit_id`, `programme`, `session_number`
- `results_available`, `approval_status`, `summary_available`, `history_count`, `unread_messages`
- `booking` (booking stage only): the therapy being booked, its duration, sessions, how many are left to book, and the offered `slots`. The slot labels are also the `quick_replies`, followed by "Later dates" and "Book later"

## Vaidya review

| Method and path | Purpose |
|---|---|
| `GET /api/doctor/queue` | Pending approvals, open escalations, cases with a Vaidya and chats waiting for a reply. Urgent items (red flags, and chats with a red flag or symptom) first, then other escalations, cases with a Vaidya, approvals and chats; oldest first within each. Each escalation has `priority` and `urgent`; `counts` includes `urgent` |
| `GET /api/visits/{id}` | Full visit: patient, assessment, `answers_by_section`, analyses and `dosha`, plan, approvals, escalations, therapy bookings, notes, consents, the names of the Vaidyas involved (`people`) and the action log. Vaidyas and admins only |
| `POST /api/visits/{id}/dosha` | Work out the Prakriti and Vikriti from the completed questionnaire (rules in code). Any staff role. 409 `assessment_incomplete` before then |
| `POST /api/visits/{id}/approval/decision` | `{decision: approve, edit or reject, items?, notes?}`. Vaidyas only, with a registration number (422 `registration_required`). `edit` may add any catalogue item, including formulations with `instructions` (the dose). Supports `Idempotency-Key`. Approving triggers booking and wrap-up |
| `POST /api/doctor/visits/{id}/prescribe` | The Vaidya writes the plan and approves it in one step (after a take-over or a rejection) |
| `POST /api/doctor/escalations/{id}/take-over` | Assigns the case and posts "Dr X has joined" |
| `POST /api/doctor/escalations/{id}/resolve` | `{hand_back_to_ai}`. Handing back resumes the AI where it stopped (refused with 409 after a rejection: use Prescribe) |
| `GET /api/doctor/conversations/{id}`, `POST …/messages` | Read the transcript (with the patient and the hand-over history) and message the patient |
| `GET /api/doctor/records?q=&outcome=&channel=&limit=&offset=` | Every consultation, newest first, whatever its outcome: `completed`, `approved`, `awaiting_approval`, `escalated`, `in_progress`, `rejected` or `not_started`. `q` matches the patient's name or part of the mobile; `channel` is `clinic` or `online`. Vaidyas and admins only |
| `PUT /api/auth/me/registration` | `{registration_no}`. A Vaidya adds their registration number (403 for other roles) |

## Patient portal (`/my`) and follow-up chats

| Method and path | Who | Purpose |
|---|---|---|
| `GET /api/consent-notice` | anyone | The privacy notice summary, its `version` and the consent `purposes` (which are required) |
| `POST /api/client-auth/register` | anyone | `{mobile, full_name, dob, gender, consent_consultation, consent_recording?, consent_marketing?}`. Always sends a code, so the answer never shows whether the number is already a patient's. 400 without the consultation consent; 403 when online consultations are off; 429 after 3 codes in 10 minutes |
| `POST /api/client-auth/register/verify` | anyone | The same body plus `code`. Creates the patient (`source=self`) or signs in an existing one (their record is kept as it is), records consent against the current notice and returns a patient token |
| `POST /api/client-auth/start` | anyone | `{mobile}`. Sign-in for an existing patient: texts a code if the number is a patient's; the answer is the same either way |
| `POST /api/client-auth/verify` | anyone | `{mobile, code}`. Returns a patient token |
| `GET /api/me` | patient | Profile with unread count, latest Prakriti, active consents and whether online consultations are on |
| `GET /api/me/consents`; `POST /api/me/consents`; `POST /api/me/consents/withdraw` | patient | All consent rows with the notice; grant `{purposes}`; withdraw `{purposes}` (rows are kept with `withdrawn_at`) |
| `GET /api/me/history`, `GET /api/me/visits/{id}/summary` | patient | Own consultations (approved details only) and upcoming therapies; an approved summary |
| `GET/POST /api/me/threads`, `GET /api/me/threads/{id}?after_seq=N`, `POST …/messages` | patient | List chats; open the chat for `{visit_id}` (or `null` = general); read (marks read); send `{text, client_message_id}`, exactly once |
| `GET/POST /api/conversations/{id}/threads…` | kiosk | The same for the patient identified in that conversation (403 before OTP) |
| `GET /api/messages/threads?waiting=&client_id=&q=` | Vaidya, admin | Every chat, waiting ones first, with unread counts |
| `POST /api/messages/threads` | Vaidya, admin | `{client_id, visit_id?}`. Open (or find) a chat with any patient |
| `GET /api/messages/threads/{id}?after_seq=N`, `POST …/messages`, `POST …/hand-back` | Vaidya, admin | Read; reply (the AI stops answering; the patient is texted once until they read); hand back to the AI |

Another patient's thread, visit, summary or consultation answers 404. A red flag in a chat gets the fixed emergency message at once and moves the chat to the clinic team as urgent. Chats waiting for staff appear in `GET /api/doctor/queue` as `type: "message"`.

## Catalogue, herb library and services

| Method | Path | Who | Notes |
|---|---|---|---|
| GET | `/catalogue` | any staff | Active catalogue items with kind, doshas, concerns, contraindications, interactions, `prescriber_only`, sessions and prices |
| GET | `/library?kind=` | staff or patient | Read-only herb and wellness library grouped by kind (no consultations): what each item is for, doshas, cautions, interactions and ingredients. Formulations carry the note "Only on a Vaidya's prescription." and no dose or usage. Includes a disclaimer |
| GET | `/knowledge/questionnaire` | any staff | The questionnaire with its sections |
| GET | `/knowledge/services` | any staff | The consultation services: `[{"key", "label", "doctor_led", "follow_up"}]` (Vaidya Consultation, Women's Wellness, Panchakarma Programme, Digestive Wellness, Stress & Sleep, Joint & Mobility, Skin & Hair Care, Weight & Metabolism, General Wellness) |
| GET | `/visits/{id}/summary` | any staff | The approved summary (403 before approval) |
| GET | `/public/summaries/{token}` | link holder | The same summary through an expiring share link |

The summary carries `dosha`, `plan` and `plan_groups`, `warnings`, `approved_by` (`name`, `registration_no`, `qualification`), `approved_at`, `doctor_notes`, `next_session_date`, `appointments` and `disclaimer`.

## Therapy rooms (OT)

The code keeps the original `ot` names for the Panchakarma therapy rooms.

| Method and path | Who | Purpose |
|---|---|---|
| `GET /api/ot/rooms` | staff | Rooms with capabilities, opening hours, open days and turnover buffer |
| `POST /api/ot/rooms`, `PATCH /api/ot/rooms/{id}` | admin | Add or change a room (deactivate with `active: false`) |
| `GET /api/ot/schedule?day=YYYY-MM-DD` | Vaidya, admin | One day of the calendar in clinic time: each room's bookings (with patient name, status, stage, Vaidya and readiness) and blocks, Vaidyas' leave and equipment servicing that day, the holiday name if any, `to_schedule` (approved therapies with no room booked) and `to_confirm` (tentative chat bookings) |
| `GET /api/ot/availability?item_id=&day=&part=&count=` | Vaidya, admin | Earliest free slots for a therapy in suitable rooms |
| `POST /api/ot/check` | Vaidya, admin | Dry run `{item_id, room_id, starts_at, doctor_id?, equipment_id?, booking_id?}`: every conflict, whether it can be overridden, and the Vaidya and equipment that would be used |
| `POST /api/ot/bookings` | Vaidya, admin | `{visit_id, item_id, room_id, starts_at, doctor_id?, equipment_id?, override_reason?}`. Confirmed straight away. `Idempotency-Key` (a different body with the same key is 422). A conflict returns 409/422 with `conflicts[]` and `needs_override`; a waiting chat moves on by itself |
| `GET /api/ot/bookings/{id}` | Vaidya, admin | A booking with its Vaidya, equipment, checklist, readiness and `version` |
| `PATCH /api/ot/bookings/{id}` | Vaidya, admin | Move: `{version, starts_at, room_id?, doctor_id?, equipment_id?, override_reason?}`. 409 `stale_version` if someone changed it first; a failed move keeps the original |
| `POST /api/ot/bookings/{id}/confirm` | Vaidya, admin | `{version}`. Confirms a tentative (chat) booking and texts the patient |
| `POST /api/ot/bookings/{id}/stage` | Vaidya, admin | `{stage: checked_in, in_progress, completed or no_show, version, at?}`. Starting needs a confirmed booking and a complete checklist (409 `not_ready`) |
| `PATCH /api/ot/bookings/{id}/readiness/{key}` | Vaidya, admin | `{status: pending, done, not_applicable or blocked, note?}`; a note is required for not applicable and blocked |
| `POST /api/ot/bookings/{id}/cancel` | Vaidya, admin | `{reason?, version?}`. The therapy goes back on `to_schedule` |
| `GET /api/ot/tentative` | Vaidya, admin | Upcoming chat bookings waiting for confirmation (also `to_confirm` in the schedule) |
| `GET/POST /api/ot/blocks`, `DELETE /api/ot/blocks/{id}` | Vaidya, admin | Block a room, a Vaidya (leave) or equipment (servicing): `{room_id or doctor_id or equipment_id, starts_at, ends_at, reason}`. 409 `conflicts_with_bookings` if bookings are in the way |
| `GET /api/ot/equipment`; `POST`, `PATCH /api/ot/equipment/{id}` | staff; admin | Equipment: list, add, change buffer, take out of service |
| `GET /api/ot/doctors`; `PUT /api/ot/doctors/{id}/hours` | Vaidya, admin; admin | Vaidyas with weekly hours; replace a Vaidya's hours `{hours: [{weekday, start_time, end_time}]}` |
| `GET /api/ot/holidays`; `POST`, `DELETE /api/ot/holidays/{day}` | staff; admin | Clinic holidays; adding one lists the bookings already on that day |
| `GET /api/ot/reports?from=&to=&room_id=`, `GET /api/ot/reports.csv` | Vaidya, admin | Utilisation, turnover, punctuality and outcomes from recorded data (default: last 30 days); the CSV has no patient data |
| `GET /api/ot/visits/{id}/bookings` | Vaidya, admin | A visit's bookings and deferrals |

The kiosk (operator account) faces the patient, so it can't open the calendar, which shows other patients' names. It books a patient's own therapies only through the chat, as does a patient at home; those bookings stay tentative until staff confirm them. Times are ISO 8601 with an offset; the calendar and slot labels use `CLINIC_TIMEZONE` (default `Asia/Kolkata`).

## Staff accounts

| Method | Path | Who | Notes |
|---|---|---|---|
| POST | `/auth/login` | anyone | A clinic account's password, or the person's WorkflowHub email and password (401 wrong, 403 no clinic account, 503 platform unreachable) |
| GET | `/auth/me` | staff | The signed-in staff member |
| GET, POST | `/admin/users` | admin | List staff; create one. A doctor needs `registration_no` (422 without) |

## Platform SSO

See [08-platform-sso.md](08-platform-sso.md).

| Method | Path | Who | Notes |
|---|---|---|---|
| POST | `/auth/platform-session` | anyone with a platform token | `{"token"}`, checked with the platform's auth service; answers like `/auth/login`. 401 bad or expired token, 403 no clinic account or disabled, 409 no email, 404 SSO off |
| POST | `/auth/platform-token` | staff | `{"token"}`: the open web app passes on the current platform token for the talking avatar. Answers `{"used_for_avatar"}` |
| GET | `/auth/platform-config` | anyone | `{"sso_enabled", "auth_mode"}` |

Ten endpoints are shared with other apps and AI agents through WorkflowHub (`node.yaml` `api:`). Those calls carry a signed `X-Wfh-User` header instead of a session token; see 08-platform-sso.md.

## Talking avatar

See [09-avatar.md](09-avatar.md).

| Method | Path | Who | Notes |
|---|---|---|---|
| POST | `/avatar/session` | operator, admin | `{"ticket", "avatar_id", "language", "path"}`; the ticket lasts 60 s and opens one socket. 404 when `AVATAR_WS_URL` is empty |
| POST | `/avatar/speech` | operator, admin | Voice-only mode: `{"text"}` → the reply as `audio/wav` in the avatar's voice. 404 not set up, 503 the speech engine can't be used (the browser then speaks) |
| WS | `/avatar/ws?ticket=` | holder of a ticket | Relay to the AI Avatar service in Direct mode. Send `{"type":"speak","text"}`, `{"type":"stop"}` or `{"type":"language","value"}`; receive the avatar's frames. Closes 4401 bad ticket, 4502 account refused, 4503 no platform session, 4504 avatar unavailable, 4408 idle, 1011 service closed |

## Health

`GET /api/health` answers `{"status", "llm", "dosha_engine", "online_consultations", "privacy_notice_version", "platform_sso", "avatar", "platform_token"}`. `avatar` and `platform_token` are `null` when the avatar isn't set up; neither ever contains a token.

## Errors

Domain errors return `{"detail": "<plain sentence>", "code": "<machine_code>"}`. The status codes are:

| Status | Meaning |
|---|---|
| 409 | State conflict, for example the plan is already approved, or `assessment_incomplete` |
| 422 | Validation, for example `not_in_catalogue`, `prescriber_only` (a formulation added by anyone but a Vaidya) or `registration_required` |
| 403 | Role, a patient token on a staff route, or a summary requested before approval |
| 404 | Not found, including another patient's consultation, chat, visit or summary |
| 429 | OTP rate limit |
