# 03 · Data Model

PostgreSQL 16. The schema is created by one Alembic migration (`backend/alembic/versions/0001_initial.py`), and the ORM lives in `backend/app/models.py`. Internal table and class names kept their original names from the skincare app (`clients`, `visits`, `prescriptions`, `ot_*`) to avoid churn; only user-facing text changed (patient, consultation, wellness plan, therapy rooms).

```mermaid
erDiagram
  clients ||--o{ visits : has
  clients ||--o{ notes : has
  clients ||--o{ consents : gives
  clients ||--o{ threads : has
  visits ||--o| assessments : has
  visits ||--o{ analyses : has
  visits ||--o| prescriptions : has
  visits ||--o{ approvals : has
  visits ||--o{ escalations : has
  visits ||--o{ summary_shares : has
  visits ||--o{ ot_bookings : has
  conversations ||--o{ messages : has
  conversations ||--o{ ai_actions : logs
  conversations }o--o| visits : drives
  threads ||--o{ thread_messages : has
  users ||--o{ approvals : decides
```

## Patients and consultations

| Table | Key fields | Notes |
|---|---|---|
| `users` | `email`, `full_name`, `role` (`admin`, `doctor` or `operator`), `registration_no`, `is_active` | Staff. A doctor (Vaidya) needs `registration_no` (AYUSH / state board number) to approve plans |
| `clients` | `mobile` (E.164, unique), `full_name`, `dob`, `gender`, `email`, `source` | Patients. `source` is `local`, `ai` (created in a kiosk session) or `self` (registered online at `/my`) |
| `visits` | `programme` (the service key from `rules.json`, e.g. `stress_sleep`, `medical`; session 2 onwards is its follow-up), `session_number`, `status`, `concern_text`, `concerns[]`, `channel`, `next_session_date`, `completed_at` | Status is one of `in_progress`, `awaiting_approval`, `approved`, `escalated` or `completed`. `channel` is `clinic` (kiosk) or `online` (the patient's own device) |
| `assessments` | `answers` (JSONB), `skipped` (JSONB), `prakriti`, `flags` (JSONB), `completed` | One per visit. `answers` holds all three sections, keyed by question id. `prakriti` is the type (for example `vata-pitta`), set when the doshas are worked out. `flags` holds `pregnancy`, `breastfeeding`, `recent_surgery`, `unexplained_weight_loss`, `medication_tags`, `chronic_tags`, `allergy_tags`, the free text of those answers and `questionnaire_concerns` |
| `analyses` | `kind` (`prakriti` or `vikriti`), `engine` (`rules-v1`), `result` (JSONB), `confidence` | Worked out in code by `services/dosha.py`, never by the LLM. Prakriti `result`: `scores`, `percent`, `type`, `type_label`, `dominant`, `answered`, `total`, `confidence`, `low_confidence`. Vikriti `result`: `signs`, `level`, `aggravated`, `aggravated_label`, `agni`, `agni_label`, `answered`, `total`, `confidence`, `low_confidence` |
| `prescriptions` | `status`, `items` (JSONB), `safety` (JSONB), `rationale`, `version` | The wellness plan. Items are copies of catalogue rows at drafting time (`catalogue_id`, `kind`, `name`, `sessions`, `instructions`, `reason`, `price_inr`); a Vaidya's dose for a formulation is its `instructions`. `safety` holds `excluded` (with reasons), `warnings`, `conditions` and, after a Vaidya's edit, `doctor_overrides` |
| `notes` | `author_type` (`ai` or `staff`), `text`, `tags[]` | Visit notes written at approval, plus staff notes |

## Conversations and the audit trail

| Table | Key fields | Notes |
|---|---|---|
| `conversations` | `visit_id`, `client_id`, `operator_user_id`, `language`, `mode` (`ai`, `handed_over` or `closed`), `consent_at`, `consent_recording_at`, `verified_mobile`, `context` | `context.channel` is `clinic` or `online`; a patient token reaches only `online` conversations of their own. `consent_recording_at` is empty when the patient didn't consent to keeping the transcript (online only; the kiosk requires it) |
| `messages` | `seq`, `role` (`user`, `assistant`, `doctor` or `system`), `content`, `meta`, `client_message_id` (unique per conversation) | The transcript as ordered rows, so a duplicate submission is rejected by a unique key (NFR-07) and Vaidyas can post into the same conversation. Mobile numbers keep the last 4 digits and OTP codes are masked |
| `ai_actions` | `action`, `actor` (`ai`, `automation` or `staff`), `inputs`, `result`, `reason`, `status` (`ok`, `blocked` or `error`), `stage` | Every action, including blocked and failed ones, and staff REST actions |
| `approvals` | `prescription_version`, `doctor_id`, `status` (`pending`, `approved`, `edited` or `rejected`), `notes`, `decided_at` | One per plan version sent for review |
| `escalations` | `trigger`, `details`, `priority` (`urgent` or `normal`), `assigned_doctor_id`, `status` (`open`, `in_progress` or `resolved`) | Triggers: `emergency_red_flag` (always `urgent`), `under_18`, `pregnancy`, `breastfeeding`, `medication_conflict`, `medical_concern`, `user_requested`, `doctor_rejected`, `ai_requested`, `staff_requested`. A red flag's `details` starts with `Emergency:` or `Crisis:`, which picks the fixed message |

## Consent

| Table | Key fields | Notes |
|---|---|---|
| `consents` | `client_id`, `purpose` (`consultation`, `recording` or `marketing`), `notice_version`, `channel` (`clinic` or `online`), `granted_at`, `withdrawn_at`, `conversation_id` | One row per purpose granted. Withdrawing sets `withdrawn_at` and keeps the row. Granting a purpose that is already active adds nothing. Kiosk consent is written when the patient is identified; online consent when they register or start a consultation |

## Follow-up chats

| Table | Key fields | Notes |
|---|---|---|
| `threads` | `client_id`, `visit_id` (NULL = general; one per patient and visit), `mode` (`ai` or `staff`), `waiting_since`, `handover_reason`, `handover_details`, `assigned_user_id`, `last_seq`, `client_read_seq`, `staff_read_seq`, `client_notified_seq` | `handover_reason` includes `emergency_red_flag` (urgent in the queue), `medical_concern`, `user_requested`, `out_of_scope`, `unanswered`, `client_replied` |
| `thread_messages` | `seq` (unique per thread), `role` (`client`, `assistant`, `staff` or `system`), `content`, `meta` (author, author role, channel), `client_message_id` (unique per thread) | |

## Clinic knowledge and infrastructure

| Table or file | Purpose |
|---|---|
| `catalogue_items` | `kind` (`diet`, `lifestyle`, `yoga`, `therapy`, `formulation` or `doctor_consult`), `name`, `description`, `concerns[]`, `doshas[]` (doshas it helps balance; empty = all), `contraindications[]` (matched against pregnancy, under-18, recent surgery, long-term conditions and allergies), `ingredients[]`, `interactions[]` (medicine groups from `rules.json` `herb_drug_conflicts`), `prescriber_only` (only a Vaidya can add it: formulations, Nasya, Virechana), `default_sessions`, `interval_days`, `usage`, `price_inr`. Therapies and consultations also have `room_type` (`abhyanga`, `shirodhara`, `swedana`, `consult`), `duration_min`, `equipment_type` (`droni_table`, `shirodhara_stand`, `steam_chamber`) and `needs_doctor`. Seeded from `knowledge/catalogue.json` |
| `ot_rooms` | Therapy rooms: `code`, `name`, `capabilities[]` (room types it can host), `open_time`, `close_time`, `open_days[]` (0 = Monday), `buffer_minutes` (turnover), `active`. Five demo rooms are seeded: TR-1 Abhyanga Room 1, TR-2 Abhyanga Room 2 (also Swedana), TR-3 Shirodhara Room (also Abhyanga), TR-4 Swedana & Steam Room, TR-5 Vaidya Consultation Room |
| `ot_equipment` | Equipment: `code`, `name`, `equipment_type`, `buffer_minutes` (cleaning), `active` (out of service when false). Four demo items are seeded: two Droni tables, a Shirodhara stand and a steam chamber |
| `ot_blocks` | Time a room (maintenance), a Vaidya (leave) or equipment (servicing) can't be used: exactly one of `room_id`, `user_id`, `equipment_id`, plus `starts_at`, `ends_at`, `reason` |
| `doctor_hours` | Vaidyas' weekly working hours: `user_id`, `weekday` (0 = Monday), `start_time`, `end_time`; several rows a day allow split shifts. Seeding gives any Vaidya without hours Monday to Saturday, 10:00–19:00 |
| `clinic_holidays` | Closed days: `day`, `name` |
| `ot_bookings` | A plan therapy or consultation booked into a room: `visit_id`, `catalogue_item_id`, `session_index`/`sessions_total`, `status` (`tentative`, `confirmed`, `deferred` or `cancelled`), `room_id`, `starts_at`, `ends_at`, `clear_until` (end + turnover), `source` (`ai` or `staff`), `doctor_id`, `equipment_id`, `equipment_clear_until`, `confirmed_at`/`confirmed_by_user_id`, `stage` (`scheduled`, `checked_in`, `in_progress`, `completed` or `no_show`) with `checked_in_at`, `started_at`, `finished_at`, `override_reason`, `overridden_rules` and `version`. Three exclusion constraints (`btree_gist`) stop tentative or confirmed bookings overlapping on the same room, Vaidya or equipment, and a partial unique index allows one live booking per session |
| `ot_readiness_items` | Pre-therapy checklist per booking: `key` (`consent`, `health_recheck`, `vitals`, `oil_check`, `light_meal`, `aftercare`), `label`, `mandatory`, `status` (`pending`, `done`, `not_applicable` or `blocked`), `note`, who and when. Which items apply depends on the room type |
| `knowledge/questionnaire.json` | Three `sections` (`history`, `prakriti`, `vikriti`) with labels and intros, and the questions. Each question has an `id`, `section`, `type` (`choice` or `text`), optional `role` (`medications`, `allergies`, `conditions`, `duration`), `stable` (reused for 180 days) and `applies_if`. Options carry `vata`/`pitta`/`kapha` scores, an `agni` value, a `concern` or a safety `flag` |
| `knowledge/rules.json` | Services (`programmes`) and how they are picked, concern keywords and labels, recommendation limits, herb–drug medicine groups, which groups hand over (`escalation_medication`), long-term condition and allergy keywords, and the phrases that mean "I want a person" |
| `otp_challenges` | HMAC of the code, expiry and attempt count. The code itself is never stored |
| `summary_shares` | Expiring token for the patient's summary link, the channel and the masked destination |
| `idempotency_keys` | The stored response for each `Idempotency-Key` |

The knowledge files are placeholder content that needs clinical sign-off (01 §6.5). The red-flag wording isn't in them: it lives in `services/escalation.py` (01 §6.6).

## Personal and health data

| Data | Where | Protection |
|---|---|---|
| Mobile number | `clients.mobile` | Transcript lines and audit inputs keep the last 4 digits only. Logs are redacted. Not sent to the LLM |
| OTP | Never stored | HMAC only, masked in the transcript and the audit log |
| Health answers, dosha results, plans | Postgres | Server only. The browser keeps them in memory; responses are `no-store`. Sent to the LLM provider when one is configured (01 §6.4) |
| Consent records | `consents` | Kept after withdrawal, as the record |
| Audit log | `ai_actions` | Inputs are kept for accountability, with codes and mobiles redacted |

No photos, images or other files are collected or stored.
