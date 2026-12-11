"""End-to-end Ayurveda consultation through the API: the clinic kiosk (operator token) and a patient consulting online
from /my (patient token), from identification through the questionnaire, dosha results, the Vaidya's approval,
therapy-room booking and wrap-up."""
import json

from sqlalchemy import select

from app.config import get_settings
from app.db import sessionmaker
from app.integrations.messaging import OUTBOX
from app.knowledge import catalogue_seed
from app.models import AIAction, Analysis, Assessment, Consent, Note, Visit
from tests.conftest import NO_FLAGS, Session, patient_token

PRESCRIBER_ONLY = {i["id"] for i in catalogue_seed()["items"] if i.get("prescriber_only")}
DOCTOR_NAME = "Dr. Kavya Rao (BAMS, MD Ayu)"
DOCTOR_REG = "KAR-AYU-12345"
STRESS = "I've been very stressed and can't sleep well"

# Lifelong traits split evenly between Vata (the first options) and Pitta: a Vata-Pitta Prakriti.
PITTA_TRAITS = {"p07": "Hot and sunny", "p08": "Focused and intense", "p09": "Irritable or impatient",
                "p10": "Sharp and clear", "p11": "Precise and to the point", "p12": "I sweat easily and feel warm"}
# Two recent Pitta signs: Pitta is aggravated right now.
PITTA_NOW = {"v04": "Irritable or frustrated", "v05": "Burnt out or overheated"}


def _texts(messages: list[dict]) -> str:
    return " ".join(m["content"] for m in messages)


async def test_full_kiosk_consultation_happy_path(client, operator, doctor):
    s = Session(client, operator)
    start = await s.start()
    assert "mobile number" in start["messages"][0]["content"]
    assert "Vaidya" in start["messages"][0]["content"]
    assert s.ui["stage"] == "identify" and s.ui["input"] == "tel" and s.ui["channel"] == "clinic"

    # 1. Identify by OTP; a new mobile number creates the patient's record from their answers.
    await s.identify("98765 43210")
    assert any(m["channel"] == "sms" for m in OUTBOX.sent)
    assert "couldn't find your record" in s.last() and "full name" in s.last()
    assert s.ui["stage"] == "identify" and s.ui["input"] == "text"
    await s.say("My name is Asha Menon")
    assert s.ui["input"] == "date"
    await s.say("12-05-1990")
    assert s.ui["quick_replies"] == ["Female", "Male", "Other"]
    await s.say("Female")
    assert "Asha" in s.last() and s.ui["stage"] == "concern"
    assert s.ui["client_first_name"] == "Asha"

    # The stored transcript keeps no OTP code and only the last 4 digits of the mobile number.
    stored = (await client.get(f"/api/conversations/{s.id}", headers=operator)).json()["messages"]
    stored_user = " ".join(m["content"] for m in stored if m["role"] == "user")
    assert "123456" not in stored_user and "9876543210" not in stored_user.replace(" ", "")
    assert "3210" in stored_user

    # 2. The concern files the consultation under a service and starts the questionnaire.
    await s.say(STRESS)
    assert s.ui["stage"] == "assess"
    assert s.ui["programme"] == "Stress & Sleep" and s.ui["session_number"] == 1
    assert "three short parts" in s.transcript[-2]["content"]
    q = s.ui["question"]
    assert q["id"] == "h01" and q["section"] == "history" and q["section_label"] == "Health history"
    assert (q["index"], q["total"]) == (1, 26)  # 5 history (incl. pregnancy for women) + 12 Prakriti + 9 Vikriti
    assert s.ui["quick_replies"] == ["No", "Pregnant", "Trying to conceive", "Breast-feeding"]
    assert [(x["key"], x["done"], x["total"]) for x in s.ui["sections"]] == [
        ("history", 0, 5), ("prakriti", 0, 12), ("vikriti", 0, 9)]
    assert "First, a few questions about your health" in s.last()

    # 3a. Health history, then the Prakriti section starts with its own introduction.
    for qid in ("h01", "h02", "h03", "h04", "h05"):
        assert s.ui["question"]["id"] == qid
        await s.say(NO_FLAGS[qid])
    assert s.ui["question"]["id"] == "p01" and s.ui["question"]["section"] == "prakriti"
    assert [(x["key"], x["done"]) for x in s.ui["sections"]] == [("history", 5), ("prakriti", 0), ("vikriti", 0)]
    assert "Prakriti, your natural constitution" in s.last()

    # 3b–5. Prakriti and Vikriti; then the doshas are worked out and the plan drafted automatically.
    await s.answer_all()
    assert s.ui["stage"] == "approval", s.last()
    assert s.ui["results_available"] is True and s.ui["approval_status"] == "pending"
    after_questions = _texts(s.transcript[-5:])
    assert "that's everything I need to ask" in after_questions
    assert "Your answers suggest a Vata Prakriti (Vata 100%, Pitta 0%, Kapha 0%)" in after_questions
    assert "not a diagnosis" in after_questions
    assert "I've drafted a wellness plan" in after_questions and "only they can do that" in after_questions
    assert "sent it to the Vaidya for review" in s.last()

    results = (await client.get(f"/api/conversations/{s.id}/results", headers=operator)).json()
    assert results["stage"] == "approval" and results["channel"] == "clinic"
    assert results["prakriti"] == "vata"
    assert results["dosha"]["prakriti"]["type"] == "vata" and results["dosha"]["prakriti"]["type_label"] == "Vata"
    assert results["dosha"]["prakriti"]["percent"] == {"vata": 100, "pitta": 0, "kapha": 0}
    assert results["dosha"]["vikriti"]["aggravated"] == [] and results["dosha"]["vikriti"]["agni"] == "sama"
    assert {c["key"] for c in results["concerns"]} == {"stress", "sleep"}
    plan = results["plan"]
    assert plan["status"] == "pending_approval" and plan["version"] == 1
    ids = [i["catalogue_id"] for i in plan["items"]]
    assert {"diet-vata", "life-dinacharya", "yoga-vata", "thr-shirodhara", "thr-abhyanga"} <= set(ids)
    # The AI never drafts herbal formulations (or other prescriber-only items): only the Vaidya adds those.
    assert not set(ids) & PRESCRIBER_ONLY
    assert all(i["kind"] != "formulation" for i in plan["items"])
    assert [g["kind"] for g in plan["groups"]] == ["diet", "lifestyle", "yoga", "therapy"]
    visit_id = results["visit_id"]
    assert s.ui["visit_id"] == visit_id

    # NFR-03: no summary before approval.
    assert (await client.get(f"/api/visits/{visit_id}/summary", headers=operator)).status_code == 403

    # The Vaidya sees the questionnaire by section and the dosha results.
    detail = (await client.get(f"/api/visits/{visit_id}", headers=doctor)).json()
    assert [sec["key"] for sec in detail["answers_by_section"]] == ["history", "prakriti", "vikriti"]
    assert [len(sec["answers"]) for sec in detail["answers_by_section"]] == [5, 12, 9]
    assert detail["dosha"]["prakriti"]["type"] == "vata"
    assert {c["purpose"] for c in detail["consents"]} == {"consultation", "recording"}

    # 6. The Vaidya approves with a change: they add a herbal formulation with their own instructions.
    queue = (await client.get("/api/doctor/queue", headers=doctor)).json()
    assert queue["counts"]["approvals"] == 1
    edited = [{"catalogue_id": i["catalogue_id"], "sessions": i["sessions"]} for i in plan["items"]]
    edited.append({"catalogue_id": "frm-triphala", "instructions": "Half a teaspoon with warm water at bedtime."})
    r = await client.post(f"/api/visits/{visit_id}/approval/decision", json={"decision": "edit", "items": edited},
                          headers=doctor)
    assert r.status_code == 200, r.text
    assert r.json()["approval"]["status"] == "edited"
    approved_msgs = r.json()["conversation_messages"]
    assert f"{DOCTOR_NAME} has approved your plan with a few changes" in approved_msgs[0]["content"]
    assert "book your 2 therapies" in approved_msgs[0]["content"]
    assert "The earliest times are" in approved_msgs[1]["content"]

    # 7. Book each therapy into a suitable therapy room.
    conv = await s.refresh()
    assert conv["ui"]["stage"] == "booking"
    offer = conv["ui"]["booking"]
    assert offer["procedure"].startswith("Shirodhara") and offer["remaining"] == 2
    assert len(offer["slots"]) == 3 and all(x["room_name"] == "Shirodhara Room" for x in offer["slots"])
    assert conv["ui"]["quick_replies"][-2:] == ["Later dates", "Book later"]
    await s.book_all()
    booked = [m["content"] for m in s.transcript if m["content"].startswith("I've held ")]
    assert len(booked) == 2 and "provisional until the clinic team confirms it" in booked[0]
    assert "Shirodhara Room" in booked[0] and "Abhyanga Room" in booked[1]
    assert "Your times are held" in s.last() and "Do you have any questions?" in s.last()

    # 8. Wrap-up: summary shared, notes saved, next session set, visit completed.
    conv = await s.refresh()
    assert conv["ui"]["stage"] == "done" and conv["ui"]["summary_available"] is True
    summary = (await client.get(f"/api/visits/{visit_id}/summary", headers=operator)).json()
    assert summary["approved_by"]["name"] == DOCTOR_NAME
    assert summary["approved_by"]["registration_no"] == DOCTOR_REG
    assert summary["approval_status"] == "edited" and summary["disclaimer"]
    assert summary["dosha"]["prakriti"]["type_label"] == "Vata"
    triphala = next(p for p in summary["plan"] if p["name"] == "Triphala churna")
    assert triphala["kind"] == "formulation" and triphala["instructions"] == "Half a teaspoon with warm water at bedtime."
    assert summary["plan_groups"][-1]["kind"] == "formulation"  # formulations come last
    appts = summary["appointments"]
    assert len(appts) == 2 and all(a["status"] == "tentative" and a["room_name"] for a in appts)
    assert summary["next_session_date"] == min(a["starts_at"] for a in appts)[:10]
    sms = [m for m in OUTBOX.sent if "/s/" in m["body"]]
    assert len(sms) == 1 and "(to be confirmed)" in sms[0]["body"]
    token = sms[0]["body"].rsplit("/s/", 1)[1].split()[0]
    public = await client.get(f"/api/public/summaries/{token}")
    assert public.status_code == 200 and public.json()["approved_by"]["registration_no"] == DOCTOR_REG

    async with sessionmaker()() as db:
        visit = await db.get(Visit, visit_id)
        assert visit.status == "completed" and visit.programme == "stress_sleep" and visit.channel == "clinic"
        analyses = (await db.execute(select(Analysis).where(Analysis.visit_id == visit.id))).scalars().all()
        assert sorted(a.kind for a in analyses) == ["prakriti", "vikriti"]
        assert {a.engine for a in analyses} == {"rules-v1"}
        notes = (await db.execute(select(Note).where(Note.visit_id == visit.id))).scalars().all()
        assert notes and {"stress_sleep", "prakriti_vata"} <= set(notes[0].tags)
        assert "Prakriti: Vata." in notes[0].text and f"Reg. {DOCTOR_REG}" in notes[0].text
        consents = (await db.execute(select(Consent).where(Consent.client_id == visit.client_id))).scalars().all()
        assert sorted(c.purpose for c in consents) == ["consultation", "recording"]
        assert {(c.channel, c.notice_version) for c in consents} == {("clinic", get_settings().privacy_notice_version)}
        actions = (await db.execute(select(AIAction).where(AIAction.conversation_id == s.id))).scalars().all()
        names = {a.action for a in actions}
        assert {"send_otp", "verify_otp", "find_or_create_client", "start_visit", "save_assessment", "run_analysis",
                "get_recommendations", "draft_prescription", "request_approval", "add_note", "share_summary",
                "set_next_session", "offer_ot_slots", "book_ot_slot"} <= names
        assert all(a.status == "ok" for a in actions)
        # NFR-02: every action has inputs, a result and a reason...
        assert all(a.reason and a.result is not None for a in actions)
        # ...but no secrets: OTP codes and full mobile numbers are not in the audit log.
        logged = json.dumps([a.inputs for a in actions])
        assert "123456" not in logged and "9876543210" not in logged


async def test_male_patient_is_not_asked_about_pregnancy(client, operator):
    s = Session(client, operator)
    await s.start()
    await s.identify("91234 56780")
    for part in ("Rohan Iyer", "03-07-1985", "male"):
        await s.say(part)
    assert "Rohan" in s.last() and s.ui["stage"] == "concern"
    await s.say("I have stiffness in my knees and lower back pain")
    assert s.ui["programme"] == "Joint & Mobility"
    assert s.ui["question"]["id"] == "h02" and s.ui["question"]["type"] == "text"
    assert s.ui["quick_replies"] == ["None"]
    assert s.ui["question"]["total"] == 25
    assert [(x["key"], x["total"]) for x in s.ui["sections"]] == [("history", 4), ("prakriti", 12), ("vikriti", 9)]
    await s.answer_all()
    assert s.ui["stage"] == "approval"
    async with sessionmaker()() as db:
        a = (await db.execute(select(Assessment).where(Assessment.visit_id == s.ui["visit_id"]))).scalar_one()
        assert "h01" not in a.answers and a.skipped.get("h01") == "not_applicable" and a.completed


async def test_answers_in_own_words_and_unclear_replies(client, operator):
    s = Session(client, operator)
    await s.start()
    await s.consult(STRESS, overrides={})  # completes; used only to create the patient
    s2 = Session(client, operator)
    await s2.start()
    await s2.identify()
    assert "Welcome back" in s2.last()
    await s2.say("Something different: my joints feel stiff in the mornings")
    q = s2.ui["question"]["id"]
    assert q == "h01"
    await s2.say("hmm")
    assert s2.ui["question"]["id"] == "h01" and "No problem, take your time." in s2.last()
    await s2.say("blah blah")
    assert s2.ui["question"]["id"] == "h01" and "I didn't quite catch that." in s2.last()
    await s2.say("option 1")  # "No"
    assert s2.ui["question"]["id"] == "h02"
    await s2.say("nothing")
    assert s2.ui["question"]["id"] == "h04"  # allergies (stable) were kept from the last visit


async def test_wrong_otp_then_right(client, operator):
    s = Session(client, operator)
    await s.start()
    await s.say("9876543210")
    assert s.ui["input"] == "otp" and s.ui["quick_replies"] == ["Resend code"]
    await s.say("111111")
    assert "didn't match" in s.last() and s.ui["input"] == "otp"
    await s.say("123456")
    assert "couldn't find your record" in s.last()
    assert s.ui["stage"] == "identify" and s.ui["input"] == "text"


async def test_consent_required(client, operator):
    r = await client.post("/api/conversations", json={"consent_ai": True, "consent_recording": False}, headers=operator)
    assert r.status_code == 400


async def test_message_exactly_once(client, operator):
    s = Session(client, operator)
    await s.start()
    first = await s.say("9876543210", cmid="fixed-message-id-1")
    again = await s.say("9876543210", cmid="fixed-message-id-1")
    assert again.get("duplicate") is True
    assert [m["id"] for m in again["messages"]] == [m["id"] for m in first["messages"]]
    assert sum(1 for m in OUTBOX.sent if m["channel"] == "sms") == 1  # OTP sent once

    # A retried answer (same client_message_id) is saved once and doesn't skip the next question.
    await s.say("123456")
    for part in ("Asha Menon", "12-05-1990", "female"):
        await s.say(part)
    await s.say(STRESS)
    assert s.ui["question"]["id"] == "h01"
    first = await s.say("No", cmid="answer-h01-once")
    assert s.ui["question"]["id"] == "h02"
    again = await s.say("No", cmid="answer-h01-once")
    assert again["duplicate"] is True and [m["id"] for m in again["messages"]] == [m["id"] for m in first["messages"]]
    assert s.ui["question"]["id"] == "h02"
    stored = (await client.get(f"/api/conversations/{s.id}", headers=operator)).json()["messages"]
    assert sum(1 for m in stored if m["role"] == "user" and m["content"] == "No") == 1
    async with sessionmaker()() as db:
        saves = (await db.execute(select(AIAction).where(AIAction.conversation_id == s.id,
                                                         AIAction.action == "save_assessment"))).scalars().all()
        assert len(saves) == 1


async def test_resume_after_reload(client, operator, doctor):
    s = Session(client, operator)
    await s.start()
    await s.identify()
    for part in ("Asha Menon", "12-05-1990", "female"):
        await s.say(part)
    await s.say(STRESS)
    for qid in ("h01", "h02", "h03", "h04", "h05", "p01"):
        await s.say(NO_FLAGS.get(qid) or s.ui["quick_replies"][0])
    seen = (await client.get(f"/api/conversations/{s.id}", headers=operator)).json()
    last_seq = seen["messages"][-1]["seq"]

    # The screen reloads: a fresh client picks up exactly where the patient was.
    again = Session(client, operator)
    again.id = s.id
    data = await again.refresh()
    assert data["ui"]["stage"] == "assess" and data["ui"]["question"]["id"] == "p02"
    assert [(x["key"], x["done"]) for x in data["ui"]["sections"]] == [("history", 5), ("prakriti", 1), ("vikriti", 0)]
    assert [m["seq"] for m in data["messages"]] == list(range(1, last_seq + 1))
    newer = (await client.get(f"/api/conversations/{s.id}", params={"after_seq": last_seq}, headers=operator)).json()
    assert newer["messages"] == []
    await again.answer_all()
    assert again.ui["stage"] == "approval"
    newer = (await client.get(f"/api/conversations/{s.id}", params={"after_seq": last_seq}, headers=operator)).json()
    assert newer["messages"][0]["seq"] == last_seq + 1


async def test_returning_patient_reuses_stable_answers(client, operator, doctor):
    first = Session(client, operator)
    await first.start()
    await first.consult(STRESS)
    res = (await client.get(f"/api/conversations/{first.id}/results", headers=operator)).json()
    r = await client.post(f"/api/visits/{res['visit_id']}/approval/decision", json={"decision": "approve"}, headers=doctor)
    assert r.status_code == 200
    await first.book_all()
    assert first.ui["stage"] == "done"

    second = Session(client, operator)
    await second.start()
    await second.identify()
    assert "Welcome back, Asha!" in second.last() and "(Stress & Sleep, session 1)" in second.last()
    assert second.ui["stage"] == "concern" and second.ui["history_count"] == 1
    await second.say("Following up on my sleep and stress")
    # Allergies and the 12 lifelong Prakriti traits don't change; recent things are asked again.
    assert "I've kept 13 answers from your last visit" in _texts(second.transcript[-2:])
    assert second.ui["session_number"] == 2 and second.ui["programme"] == "Follow Up (Stress & Sleep)"
    assert second.ui["question"]["id"] == "h01"
    assert [(x["key"], x["done"]) for x in second.ui["sections"]] == [("history", 1), ("prakriti", 12), ("vikriti", 0)]
    await second.answer_all()
    assert second.ui["stage"] == "approval"
    results = (await client.get(f"/api/conversations/{second.id}/results", headers=operator)).json()
    assert results["dosha"]["prakriti"]["type"] == "vata"
    assert first.id != second.id and results["visit_id"] != res["visit_id"]
    async with sessionmaker()() as db:
        saves = (await db.execute(select(AIAction).where(AIAction.conversation_id == second.id,
                                                         AIAction.action == "save_assessment"))).scalars().all()
        assert len(saves) == 26 - 13  # only the questions that weren't kept were asked
        a = (await db.execute(select(Assessment).where(Assessment.visit_id == results["visit_id"]))).scalar_one()
        assert sorted(k for k, v in a.skipped.items() if v == "reused_from_previous_visit") == \
            ["h03"] + [f"p{i:02d}" for i in range(1, 13)]


async def test_online_consultation_through_approval(client, doctor, operator):
    me = await patient_token(client)
    s = Session(client, me)
    data = await s.start_online()
    assert s.ui["stage"] == "concern" and s.ui["channel"] == "online"
    assert s.ui["client_first_name"] == "Priya"
    assert data["messages"][0]["content"].startswith("Namaste, Priya!")
    await s.say("I feel stressed and irritable at work")
    assert s.ui["stage"] == "assess" and s.ui["programme"] == "Stress & Sleep"
    assert s.ui["question"]["id"] == "h01" and s.ui["question"]["section"] == "history"
    await s.answer_all({**PITTA_TRAITS, **PITTA_NOW})
    assert s.ui["stage"] == "approval", s.last()
    assert "Vata-Pitta Prakriti (Vata 50%, Pitta 50%, Kapha 0%)" in _texts(s.transcript[-5:])
    assert "Right now Pitta seems to be out of balance" in _texts(s.transcript[-5:])

    results = (await client.get(f"/api/conversations/{s.id}/results", headers=me)).json()
    assert results["channel"] == "online"
    assert results["dosha"]["prakriti"]["type"] == "vata-pitta"
    assert results["dosha"]["vikriti"]["aggravated"] == ["pitta"]
    ids = [i["catalogue_id"] for i in results["plan"]["items"]]
    assert "diet-pitta" in ids and "yoga-pitta" in ids and "thr-shirodhara" in ids
    assert not set(ids) & PRESCRIBER_ONLY
    visit_id = results["visit_id"]
    listed = (await client.get("/api/me/consultations", headers=me)).json()["consultations"]
    assert [(c["id"], c["stage"], c["open"], c["visit_id"]) for c in listed] == [(s.id, "approval", True, visit_id)]
    # Nothing reaches the patient before the Vaidya approves.
    assert (await client.get(f"/api/me/visits/{visit_id}/summary", headers=me)).status_code == 403

    # The Vaidya reviews the online consultation in the same queue and approves it.
    queue = (await client.get("/api/doctor/queue", headers=doctor)).json()
    assert [i["visit_id"] for i in queue["items"] if i["type"] == "approval"] == [visit_id]
    r = await client.post(f"/api/visits/{visit_id}/approval/decision", json={"decision": "approve"}, headers=doctor)
    assert r.status_code == 200, r.text
    assert "has approved your plan" in r.json()["conversation_messages"][0]["content"]

    # The patient books the therapy from home; it stays provisional until the clinic confirms it.
    conv = await s.refresh()
    assert conv["ui"]["stage"] == "booking" and conv["ui"]["booking"]["procedure"].startswith("Shirodhara")
    await s.book_all()
    assert s.ui["stage"] == "done"
    assert "Your times are held" in s.last()

    summary = (await client.get(f"/api/me/visits/{visit_id}/summary", headers=me)).json()
    assert summary["approved_by"] == {"name": DOCTOR_NAME, "registration_no": DOCTOR_REG,
                                      "qualification": "Registered Ayurvedic practitioner"}
    assert [a["status"] for a in summary["appointments"]] == ["tentative"]
    assert summary["dosha"]["prakriti"]["type_label"] == "Vata-Pitta"
    listed = (await client.get("/api/me/consultations", headers=me)).json()["consultations"]
    assert [(c["stage"], c["open"]) for c in listed] == [("done", False)]
    profile = (await client.get("/api/me", headers=me)).json()
    assert profile["prakriti"]["type"] == "vata-pitta" and profile["prakriti"]["visit_id"] == visit_id

    # Clinic staff can follow the same online consultation.
    staff_view = (await client.get(f"/api/conversations/{s.id}", headers=operator)).json()
    assert staff_view["ui"]["stage"] == "done" and staff_view["ui"]["channel"] == "online"
    async with sessionmaker()() as db:
        visit = await db.get(Visit, visit_id)
        assert visit.channel == "online" and visit.status == "completed" and visit.created_by_user_id is None
