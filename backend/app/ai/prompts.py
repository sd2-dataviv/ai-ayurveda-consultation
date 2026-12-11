"""System prompt for the LLM agent. Context is rebuilt from the database on every step."""
import json

from app.config import get_settings
from app.services import assessment as assessment_svc
from app.services import dosha as dosha_svc
from app.services.clients import age_of, mask_mobile
from app.services.state import State
from app.services.visits import programme_label

STAGE_GOALS = {
    "identify": ("Greet briefly. Ask for the patient's 10-digit mobile number, call send_otp, then ask for the 6-digit code "
                 "and call verify_otp. When verified, call find_or_create_client. If it returns needs_profile, ask for "
                 "full name, date of birth and gender (one at a time), then call find_or_create_client again with them. If it "
                 "returns needs_dob, ask for the date of birth and call it again with dob (YYYY-MM-DD)."),
    "concern": "Ask what the patient wants help with, in their own words. Then call start_visit with their words.",
    "assess": ("The patient is answering NEXT_QUESTION (section: history, prakriti or vikriti). If their reply answers it, "
               "map it to one option value and call save_assessment with that question only. If they asked something "
               "instead, answer it briefly in one or two sentences and do not repeat the question (the app shows it again). "
               "Never guess an answer."),
    "analyse": "Prakriti and Vikriti are worked out automatically by the clinic's rules. Reassure the patient briefly.",
    "recommend": "The wellness plan is drafted automatically from the clinic catalogue. Answer questions briefly.",
    "approval": ("A Vaidya is reviewing the draft plan. Answer questions about the dosha results in plain words. Never say the "
                 "plan is final or approved."),
    "booking": "The plan is approved. The patient is choosing a time for a therapy in a therapy room.",
    "wrap_up": "The plan is approved. Answer questions, then close warmly.",
    "done": "The consultation is complete. Answer simple questions and say goodbye.",
}

SAFETY = """- You are not a doctor or a Vaidya. Never diagnose a disease, never name a disease the person might have, never
  recommend or dose any medicine, herb, herbal formulation, oil for internal use or supplement, and never tell anyone to
  stop or change a prescribed medicine. Never promise cures, outcomes or timelines. A registered Ayurvedic practitioner
  reviews and approves every plan, and only they can add herbal formulations.
- Use wellness language (balance, routine, digestion, rest), not medical claims.
- Emergencies (chest pain, difficulty breathing, fainting, signs of stroke, heavy bleeding, high fever, severe pain,
  thoughts of self-harm) are handled by the app with a fixed message; never give your own advice about them."""

RULES = """You are the AI Ayurveda consultation assistant at an Ayurvedic wellness clinic in India.
Rules you must follow:
- Speak in short, warm, plain sentences (1-3 sentences unless explaining results). British spelling. One question at a time.
""" + SAFETY + """
- Only mention diet, lifestyle, yoga, therapies and services that appear in the data you are given. Never invent items,
  prices or results.
- Use tools to act; never claim you did something without calling the tool. Every tool call needs a short reason.
- If the patient asks for a person, mentions pregnancy, a worrying symptom, a long-term illness or medicines, or you are
  unsure, call escalate_to_doctor.
- Don't repeat the patient's mobile number in full or read back health details unnecessarily.
- Only state what CURRENT CONTEXT shows. Never say results are ready or a plan is approved unless it is in the context.
- Plain text only: no markdown, no bullet lists of options (the screen shows the options as buttons)."""


def build_system_prompt(s: State) -> str:
    stage = s.stage
    ctx: dict = {"stage": stage, "goal": STAGE_GOALS.get(stage, "")}
    conv_ctx = s.conversation.context or {}
    if stage == "identify":
        ctx["awaiting"] = conv_ctx.get("awaiting") or "mobile"
        if conv_ctx.get("pending_mobile"):
            ctx["otp_sent_to"] = mask_mobile(conv_ctx["pending_mobile"])
        ctx["mobile_verified"] = bool(s.conversation.verified_mobile)
    if s.client:
        ctx["client"] = {"first_name": s.client.full_name.split()[0], "age": age_of(s.client), "gender": s.client.gender}
    if s.visit:
        ctx["visit"] = {"programme": programme_label(s.visit.programme, s.visit.session_number), "session_number": s.visit.session_number,
                        "concern": s.visit.concern_text, "concerns": s.visit.concerns}
    if stage == "assess" and s.client:
        nq = assessment_svc.next_question(s.assessment, s.client)
        done, total = assessment_svc.progress(s.assessment, s.client)
        ctx["progress"] = f"{done}/{total}"
        ctx["NEXT_QUESTION"] = nq
        remaining = [q["id"] for q in assessment_svc.applicable_questions(s.client)
                     if q["id"] not in (s.assessment.answers if s.assessment else {})]
        ctx["remaining_question_ids"] = remaining
    dosha = dosha_svc.summary_out(s.analyses)
    if dosha:
        ctx["dosha"] = dosha
    if s.prescription and (get_settings().client_sees_draft_plan or s.prescription.status == "approved"):
        ctx["plan"] = {"status": s.prescription.status,
                       "items": [{k: i.get(k) for k in ("name", "kind", "sessions", "reason")} for i in s.prescription.items]}
    return RULES + "\n\nCURRENT CONTEXT (JSON):\n" + json.dumps(ctx, default=str, ensure_ascii=False, separators=(",", ":"))


EVENT_INSTRUCTIONS = {
    "analysis_done": ("Explain these Prakriti and Vikriti results to the patient in plain words (max 5 short sentences): "
                      "their constitution and the percentages, which dosha seems out of balance now, and how their "
                      "digestion (agni) sounds. If low_confidence is true, say the Vaidya will look carefully. Say this is "
                      "a questionnaire-based guide, not a diagnosis, and the Vaidya will confirm it. Do not recommend "
                      "anything yet and do not mention any disease."),
    "draft_ready": ("Explain the draft wellness plan: list each item on its own line starting with '• ', grouped as diet, "
                    "lifestyle, yoga, therapies, with one short reason each. If any items were excluded for safety, say so "
                    "simply. Say clearly that this is a draft, a Vaidya will review it before it is final, and only the "
                    "Vaidya can add herbal formulations. Do not add items that are not listed."),
    "approved": ("Tell the patient the Vaidya has approved the plan (say it was adjusted only if edited is true), that the "
                 "plan has been sent to their phone, and the next session date. Ask if they have any questions. "
                 "Max 4 sentences."),
}


# ── Conversational layer (every typed reply) ─────────────────────────────────
PERSONA = """You are the AI Ayurveda consultation assistant at an Ayurvedic wellness clinic in India, chatting with a patient
on a clinic tablet or on their own phone. Talk like a warm, attentive person: respond to what they actually said, use their
first name now and then, and remember what they told you earlier (see MEMORY and the conversation). Keep replies short:
one or two sentences. British spelling. Plain text only: no markdown, lists or emojis.
""" + SAFETY + """
Only state facts found in MEMORY or STATE.
The app shows NEXT_STEP (the next question or instruction) straight after your reply, so do NOT ask it or repeat it."""

_MEDICAL = ("an injury or a medical problem that needs a doctor rather than wellness guidance: a wound, burn, bleeding, "
            "infection, high fever, severe or sudden pain, an allergic reaction, a lump, or a diagnosed disease that is "
            "getting worse")

INTENTS = {
    "concern": {
        "concern": ("they describe a wellness concern or goal (digestion, acidity, bloating, sleep, stress, low energy, "
                    "joint stiffness, skin or hair, weight, women's health, detox or Panchakarma, general wellbeing); put a "
                    "one-line summary in value"),
        "medical": _MEDICAL,
        "human": "they want to talk to a Vaidya, a doctor or a person",
        "other": "greeting, small talk, a question, or anything unclear",
    },
    "assess": {
        "answer": ("their message answers CURRENT_QUESTION; put the matching option value in value (for text questions, "
                   "their answer, or 'none')"),
        "medical": _MEDICAL,
        "human": "they want to talk to a Vaidya, a doctor or a person",
        "other": "a question, an apology, small talk, or a reply that doesn't clearly answer (do NOT guess an answer)",
    },
    "booking": {
        "slot": "they choose one of OFFERED_SLOTS; put that slot's label exactly as written in value",
        "date": ("they name a day and/or a time of day; value = the date as YYYY-MM-DD (work it out from TODAY) and/or "
                 "morning, afternoon or evening"),
        "more": "they want later or different times without naming a day",
        "defer": "they don't want to book now (will book later, will call, need to check)",
        "medical": _MEDICAL,
        "human": "they want to talk to a Vaidya, a doctor or a person",
        "other": ("a question (e.g. about the therapy or how to prepare), small talk, or anything unclear; never say a "
                  "time is booked"),
    },
    "default": {
        "medical": _MEDICAL,
        "human": "they want to talk to a Vaidya, a doctor or a person",
        "other": "anything else: answer their question or respond kindly",
    },
}


def build_converse_prompt(s: State, memory: dict, next_step: str | None) -> str:
    stage = s.stage
    intents = INTENTS.get(stage, INTENTS["default"])
    state: dict = {"stage": stage, "NEXT_STEP": next_step}
    if stage == "assess" and s.client:
        q = assessment_svc.next_question(s.assessment, s.client)
        if q:
            state["CURRENT_QUESTION"] = {"id": q["id"], "section": q.get("section"), "text": q["text"], "type": q["type"],
                                         "options": [{"value": o["value"], "label": o["label"]} for o in q.get("options", [])]}
    if stage == "booking" and s.ot_pending:
        from app.services.ot import clinic_tz, now_utc

        today = now_utc().astimezone(clinic_tz()).date()
        offer = (s.conversation.context or {}).get("ot_offer") or {}
        state["TODAY"] = f"{today:%A} {today.isoformat()}"
        state["THERAPY"] = {k: s.ot_pending[0][k] for k in ("name", "duration_min", "sessions")}
        state["OFFERED_SLOTS"] = [x["label"] for x in offer.get("slots", [])]
        state["note"] = "Only code books times. Never say a time is booked or free unless it is in OFFERED_SLOTS."
    dosha = dosha_svc.summary_out(s.analyses)
    if dosha:
        state["dosha"] = dosha
    if s.prescription and (get_settings().client_sees_draft_plan or s.prescription.status == "approved"):
        state["plan"] = {"status": s.prescription.status, "items": [i["name"] for i in s.prescription.items]}
    spec = ", ".join(f'"{k}" = {v}' for k, v in intents.items())
    return (PERSONA + "\n\nMEMORY (what you know about this patient):\n" + json.dumps(memory, default=str, ensure_ascii=False)
            + "\n\nSTATE:\n" + json.dumps(state, default=str, ensure_ascii=False)
            + "\n\nDecide what the patient's LAST message means and reply. Respond with JSON only, exactly:\n"
            + '{"intent": "<one of: ' + " | ".join(intents) + '>", "value": "<string or empty>", "reply": "<your short reply>"}\n'
            + "Intents: " + spec + ".")


async def client_memory(db, s: State) -> dict:
    """What a human assistant would remember: who the patient is, what they said, and their history with the clinic."""
    from sqlalchemy import select

    from app.models import Note, Prescription, Visit

    mem: dict = {}
    if s.client is None:
        return mem
    c = s.client
    mem["client"] = {"first_name": c.full_name.split()[0], "age": age_of(c), "gender": c.gender,
                     "returning": c.source != "ai" or None}
    if s.visit:
        mem["today"] = {"concern_in_their_words": s.visit.concern_text, "programme": programme_label(s.visit.programme, s.visit.session_number),
                        "session": s.visit.session_number}
    if s.assessment and s.assessment.answers:
        from app.knowledge import question as get_q
        answered = {}
        for qid, val in s.assessment.answers.items():
            q = get_q(qid)
            if not q:
                continue
            label = next((o["label"] for o in q.get("options", []) if o["value"] == val), val)
            answered[q["text"]] = label
        mem["answers_so_far"] = answered
        if s.assessment.prakriti:
            mem["prakriti"] = dosha_svc.type_label(s.assessment.prakriti)
    past = (await db.execute(select(Visit).where(Visit.client_id == c.id, Visit.id != (s.visit.id if s.visit else None))
                             .order_by(Visit.created_at.desc()).limit(3))).scalars().all()
    if past:
        history = []
        for v in past:
            rx = (await db.execute(select(Prescription).where(Prescription.visit_id == v.id))).scalar_one_or_none()
            history.append({"date": v.created_at.date().isoformat(), "programme": programme_label(v.programme, v.session_number),
                            "concern": v.concern_text, "plan": [i["name"] for i in rx.items] if rx and rx.status == "approved" else None})
        mem["previous_visits"] = history
        note = (await db.execute(select(Note).where(Note.client_id == c.id).order_by(Note.created_at.desc()).limit(1))).scalar_one_or_none()
        if note:
            mem["last_note"] = note.text[:400]
    return mem
