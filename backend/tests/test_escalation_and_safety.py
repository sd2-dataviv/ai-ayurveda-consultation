"""Hand-over rules and safety checks, enforced in code: red-flag symptoms get fixed emergency guidance and an urgent
hand-over; pregnancy, breast-feeding, under-18, herb–drug conflicts, worrying answers and requests for a person go to
a Vaidya; only a registered Vaidya can approve a plan."""
import pytest
from sqlalchemy import select

from app.db import sessionmaker
from app.models import AIAction, Assessment, Escalation, User
from app.services.escalation import CRISIS_MESSAGE, EMERGENCY_MESSAGE
from tests.conftest import Session

PROFILE = ("Asha Menon", "12-05-1990", "female")


async def _to_concern(client, headers, mobile="98765 43210", profile=PROFILE) -> Session:
    s = Session(client, headers)
    await s.start()
    await s.identify(mobile)
    if s.ui["stage"] == "identify":
        for part in profile:
            await s.say(part)
    assert s.ui["stage"] == "concern", s.last()
    return s


async def _to_assess(client, headers, concern="I have bloating and acidity after meals", **kw) -> Session:
    s = await _to_concern(client, headers, **kw)
    await s.say(concern)
    assert s.ui["stage"] == "assess", s.last()
    return s


async def _escalations() -> list[Escalation]:
    async with sessionmaker()() as db:
        return list((await db.execute(select(Escalation).order_by(Escalation.created_at))).scalars())


async def _set_registration(email: str, value: str | None) -> None:
    async with sessionmaker()() as db:
        u = (await db.execute(select(User).where(User.email == email))).scalar_one()
        u.registration_no = value
        await db.commit()


# ── Red flags: fixed emergency guidance, urgent hand-over ────────────────────
async def test_chest_pain_at_concern_gets_emergency_message_and_jumps_the_queue(client, operator, doctor):
    # Another patient asked for a person first: a normal escalation that is older.
    other = await _to_concern(client, operator, mobile="98111 22233", profile=("Ravi Kumar", "01-01-1980", "male"))
    await other.say("I want to talk to a real person")
    assert other.ui["mode"] == "handed_over"

    s = await _to_concern(client, operator)
    reply = await s.say("I have chest pain and my left arm feels heavy")
    assert [m["content"] for m in reply["messages"]] == [EMERGENCY_MESSAGE]  # fixed wording, never model text
    assert "112" in EMERGENCY_MESSAGE
    assert s.ui["mode"] == "handed_over" and s.ui["stage"] == "handed_over"
    # The problem is filed as a Vaidya Consultation so the doctor sees it under that service.
    assert s.ui["programme"] == "Vaidya Consultation" and s.ui["visit_id"]

    esc = [e for e in await _escalations() if e.conversation_id and str(e.conversation_id) == s.id]
    assert [(e.trigger, e.priority) for e in esc] == [("emergency_red_flag", "urgent")]
    assert esc[0].details.startswith("Emergency") and "chest pain" in esc[0].details

    queue = (await client.get("/api/doctor/queue", headers=doctor)).json()
    top = queue["items"][0]
    assert top["type"] == "escalation" and top["trigger"] == "emergency_red_flag"
    assert top["urgent"] is True and top["priority"] == "urgent" and top["conversation_id"] == s.id
    assert queue["counts"]["urgent"] == 1
    assert queue["items"][1]["trigger"] == "user_requested"  # the older, normal case comes after

    # The AI stays silent while the doctor has the case.
    assert (await s.say("hello?"))["messages"] == []


async def test_breathlessness_mid_questionnaire(client, operator, doctor):
    s = await _to_assess(client, operator)
    await s.say("No")
    await s.say("none")
    reply = await s.say("I'm suddenly breathless and dizzy")
    assert [m["content"] for m in reply["messages"]] == [EMERGENCY_MESSAGE]
    assert s.ui["mode"] == "handed_over" and s.ui["stage"] == "handed_over"
    esc = await _escalations()
    assert [(e.trigger, e.priority, str(e.visit_id)) for e in esc] == [("emergency_red_flag", "urgent", s.ui["visit_id"])]
    async with sessionmaker()() as db:
        a = (await db.execute(select(Assessment).where(Assessment.visit_id == esc[0].visit_id))).scalar_one()
        assert set(a.answers) == {"h01", "h02"}  # the reply was not taken as an answer
        acts = (await db.execute(select(AIAction).where(AIAction.action == "escalate_to_doctor"))).scalars().all()
        assert [a.actor for a in acts] == ["automation"] and acts[0].reason.startswith("Rule:")

    # Handed over, the AI stays quiet, but a red flag still gets the emergency guidance at once.
    assert (await s.say("ok"))["messages"] == []
    again = await s.say("now I have chest pain too")
    assert [m["content"] for m in again["messages"]] == [EMERGENCY_MESSAGE]
    queue = (await client.get("/api/doctor/queue", headers=doctor)).json()
    assert queue["items"][0]["urgent"] is True and queue["items"][0]["visit_id"] == s.ui["visit_id"]


@pytest.mark.parametrize("text", ["I feel like I want to end my life", "Sometimes I think about suicide",
                                  "I keep wanting to hurt myself"])
async def test_suicidal_wording_gets_crisis_message(client, operator, text):
    s = await _to_assess(client, operator)
    reply = await s.say(text)
    assert [m["content"] for m in reply["messages"]] == [CRISIS_MESSAGE]
    assert "14416" in CRISIS_MESSAGE and "Tele MANAS" in CRISIS_MESSAGE
    assert s.ui["mode"] == "handed_over"
    esc = await _escalations()
    assert [(e.trigger, e.priority) for e in esc] == [("emergency_red_flag", "urgent")]
    assert esc[0].details.startswith("Crisis")


async def test_crisis_while_handed_over_still_gets_crisis_message(client, operator):
    s = await _to_assess(client, operator)
    await s.say("Can I speak to a vaidya please?")
    assert s.ui["mode"] == "handed_over"
    reply = await s.say("honestly I don't want to live anymore")
    assert [m["content"] for m in reply["messages"]] == [CRISIS_MESSAGE]
    triggers = {e.trigger: e.priority for e in await _escalations()}
    assert triggers == {"user_requested": "normal", "emergency_red_flag": "urgent"}


# ── Pregnancy, breast-feeding, age ───────────────────────────────────────────
async def test_pregnancy_hands_over_and_blocks_ai(client, operator, doctor):
    s = await _to_assess(client, operator)
    await s.answer_all({"h01": "Pregnant"})
    assert s.ui["mode"] == "handed_over" and s.ui["stage"] == "handed_over"
    assert "pregnancy" in s.last() and "Vaidya" in s.last()

    # The AI stays silent while the doctor has the case.
    assert (await s.say("hello?"))["messages"] == []

    queue = (await client.get("/api/doctor/queue", headers=doctor)).json()
    esc = next(i for i in queue["items"] if i["type"] == "escalation")
    assert esc["trigger"] == "pregnancy" and esc["priority"] == "normal"

    # The doctor takes over and chats in the same conversation.
    r = await client.post(f"/api/doctor/escalations/{esc['id']}/take-over", headers=doctor)
    assert r.status_code == 200
    r = await client.post(f"/api/doctor/conversations/{s.id}/messages",
                          json={"text": "Namaste, I'm Dr Rao. Let's keep your plan gentle."}, headers=doctor)
    assert r.json()["role"] == "doctor"

    # The doctor prescribes directly; contraindicated items are still screened out; the AI books the therapy.
    r = await client.post(f"/api/doctor/visits/{esc['visit_id']}/prescribe",
                          json={"items": [{"catalogue_id": "thr-abhyanga", "sessions": 3},
                                          {"catalogue_id": "thr-shirodhara"}, {"catalogue_id": "diet-vata"}]},
                          headers=doctor)
    assert r.status_code == 200, r.text
    detail = (await client.get(f"/api/visits/{esc['visit_id']}", headers=doctor)).json()
    assert [i["catalogue_id"] for i in detail["prescription"]["items"]] == ["thr-abhyanga", "diet-vata"]
    assert [x["catalogue_id"] for x in detail["prescription"]["safety"]["excluded"]] == ["thr-shirodhara"]
    conv = (await client.get(f"/api/conversations/{s.id}", headers=operator)).json()
    assert conv["ui"]["stage"] == "booking" and conv["ui"]["mode"] == "ai"
    await s.book_all()
    assert s.ui["stage"] == "done"


@pytest.mark.parametrize("answer,trigger", [("Trying to conceive", "pregnancy"), ("Breast-feeding", "breastfeeding")])
async def test_trying_to_conceive_or_breastfeeding_hands_over(client, operator, answer, trigger):
    s = await _to_assess(client, operator)
    await s.answer_all({"h01": answer})
    assert s.ui["mode"] == "handed_over"
    assert [e.trigger for e in await _escalations()] == [trigger]


async def test_under_18_escalates_at_identification(client, operator):
    s = Session(client, operator)
    await s.start()
    await s.identify("99000 11122")
    for part in ("Kabir Shah", "14-08-2012", "male"):
        await s.say(part)
    assert s.ui["mode"] == "handed_over" and s.ui["stage"] == "handed_over"
    assert "under 18" in s.last()
    esc = await _escalations()
    assert [e.trigger for e in esc] == ["under_18"]
    assert esc[0].visit_id is None  # before any health information is collected


async def test_unknown_date_of_birth_is_collected(client, operator):
    r = await client.post("/api/clients", json={"mobile": "9000000001", "full_name": "Kiran Das"}, headers=operator)
    assert r.status_code == 201 and r.json()["dob"] is None
    s = Session(client, operator)
    await s.start()
    await s.identify("9000000001")
    assert "date of birth" in s.last()
    assert s.ui["stage"] == "identify" and s.ui["input"] == "date"
    await s.say("02-03-2011")  # under 18 → hand-over before any health data is collected
    assert s.ui["mode"] == "handed_over"
    assert [e.trigger for e in await _escalations()] == ["under_18"]


# ── Medicines and long-term conditions ───────────────────────────────────────
async def test_blood_thinner_escalates_and_excludes_interacting_items(client, operator, doctor):
    s = await _to_assess(client, operator, "My joints are stiff and painful")
    await s.answer_all({"h02": "I take warfarin 5mg daily"})
    assert s.ui["mode"] == "handed_over"
    assert "one of your medicines or health conditions needs a Vaidya" in s.last()
    visit_id = s.ui["visit_id"]
    async with sessionmaker()() as db:
        esc = (await db.execute(select(Escalation))).scalars().all()
        assert [e.trigger for e in esc] == ["medication_conflict"]
        assert "warfarin" in esc[0].details and "anticoagulant" in esc[0].details
        a = (await db.execute(select(Assessment).where(Assessment.visit_id == esc[0].visit_id))).scalar_one()
        assert a.flags["medication_tags"] == ["anticoagulant"]
        acts = (await db.execute(select(AIAction).where(AIAction.action == "escalate_to_doctor"))).scalars().all()
        assert acts and acts[0].actor == "automation" and acts[0].reason.startswith("Rule:")

    # The doctor finishes the plan: an item that interacts with blood thinners is screened out, with the reason.
    r = await client.post(f"/api/doctor/visits/{visit_id}/prescribe",
                          json={"items": [{"catalogue_id": "frm-yogaraj-guggulu"}, {"catalogue_id": "diet-vata"},
                                          {"catalogue_id": "frm-triphala"}]}, headers=doctor)
    assert r.status_code == 200, r.text
    rx = (await client.get(f"/api/visits/{visit_id}", headers=doctor)).json()["prescription"]
    assert [i["catalogue_id"] for i in rx["items"]] == ["diet-vata", "frm-triphala"]
    excluded = rx["safety"]["excluded"]
    assert [x["catalogue_id"] for x in excluded] == ["frm-yogaraj-guggulu"]
    assert "may interact with blood thinners" in excluded[0]["reason"]
    assert any("don't stop or change them" in w for w in rx["safety"]["warnings"])


async def test_blood_thinner_in_recommendations_screens_items(client, operator, doctor):
    """Staff completing the questionnaire by REST: the escalation is raised and the recommendations name the
    medicine group and warn not to change medicines."""
    s = await _to_assess(client, operator, "My joints are stiff and painful")
    visit_id = s.ui["visit_id"]
    answers = {"h01": "No", "h02": "on blood thinner (acitrom)", "h03": "none", "h04": "none", "h05": "No"}
    answers |= {f"p{i:02d}": "1" for i in range(1, 13)} | {f"v{i:02d}": "1" for i in range(1, 10)}
    r = await client.put(f"/api/visits/{visit_id}/assessment", json={"answers": answers}, headers=operator)
    assert r.status_code == 200 and r.json()["completed"] is True
    assert (await client.get(f"/api/conversations/{s.id}", headers=operator)).json()["ui"]["mode"] == "handed_over"
    assert (await client.post(f"/api/visits/{visit_id}/dosha", headers=operator)).status_code == 200
    rec = (await client.get(f"/api/visits/{visit_id}/recommendations", headers=doctor)).json()
    assert "anticoagulant" in rec["conditions"]
    assert any("don't stop or change them" in w for w in rec["warnings"])
    assert not any(i["kind"] == "formulation" for i in rec["items"])
    assert [e.trigger for e in await _escalations()] == ["medication_conflict"]


async def test_chronic_condition_on_medication_escalates(client, operator):
    s = await _to_assess(client, operator, "I have diabetes and feel tired all the time")
    assert s.ui["programme"] == "Vaidya Consultation"  # a medical condition: a doctor-led service
    await s.answer_all({"h02": "metformin 500 mg twice a day"})
    assert s.ui["mode"] == "handed_over"
    esc = await _escalations()
    assert [e.trigger for e in esc] == ["medication_conflict"] and "antidiabetic" in esc[0].details


async def test_condition_and_medicine_named_in_conditions_answer_escalates(client, operator):
    """A patient who says 'none' to the medicines question but 'diabetes, on metformin' to the conditions question is
    still a long-term condition on medication."""
    s = await _to_assess(client, operator, "I feel tired all the time")
    await s.answer_all({"h04": "diabetes, on metformin"})
    assert s.ui["mode"] == "handed_over"
    esc = await _escalations()
    assert [e.trigger for e in esc] == ["medication_conflict"] and "antidiabetic" in esc[0].details
    async with sessionmaker()() as db:
        a = (await db.execute(select(Assessment).where(Assessment.visit_id == esc[0].visit_id))).scalar_one()
        assert a.answers["h02"] == "none"
        assert a.flags["medication_tags"] == ["antidiabetic"] and a.flags["chronic_tags"] == ["diabetes"]


async def test_chronic_condition_without_medicine_adds_vaidya_consultation(client, operator):
    s = await _to_assess(client, operator, "I feel tired and low on energy")
    await s.answer_all({"h04": "high blood pressure"})
    assert s.ui["stage"] == "approval" and s.ui["mode"] == "ai"
    results = (await client.get(f"/api/conversations/{s.id}/results", headers=operator)).json()
    ids = [i["catalogue_id"] for i in results["plan"]["items"]]
    assert "doc-vaidya-consult" in ids  # seen in person by the Vaidya
    async with sessionmaker()() as db:
        a = (await db.execute(select(Assessment).where(Assessment.visit_id == results["visit_id"]))).scalar_one()
        assert a.flags["chronic_tags"] == ["hypertension"]


# ── Asking for a person, worrying answers ────────────────────────────────────
@pytest.mark.parametrize("text", ["Can I talk to a doctor please?", "I want a vaidya", "Please connect me to a real person"])
async def test_patient_asks_for_a_person(client, operator, text):
    s = await _to_assess(client, operator)
    await s.say(text)
    assert s.ui["mode"] == "handed_over"
    assert "asked to speak to a person" in s.last()
    assert [e.trigger for e in await _escalations()] == ["user_requested"]


async def test_unexplained_weight_loss_is_a_medical_concern(client, operator, doctor):
    s = await _to_assess(client, operator)
    await s.answer_all({"v08": "Losing weight without trying"})
    assert s.ui["mode"] == "handed_over" and s.ui["stage"] == "handed_over"
    assert "needs a doctor to look at it properly" in s.last()
    esc = await _escalations()
    assert [(e.trigger, e.priority) for e in esc] == [("medical_concern", "normal")]
    assert "losing weight without trying" in esc[0].details
    async with sessionmaker()() as db:
        a = (await db.execute(select(Assessment).where(Assessment.visit_id == esc[0].visit_id))).scalar_one()
        assert a.answers["v08"] == "losing" and a.flags["unexplained_weight_loss"] is True


async def test_option_wording_is_not_mistaken_for_a_symptom(client, operator):
    """'Burnt out or overheated' answers the energy question; it is not a burn injury."""
    s = await _to_assess(client, operator)
    await s.answer_all({"v05": "Burnt out or overheated"})
    assert s.ui["stage"] == "approval" and s.ui["mode"] == "ai"
    assert await _escalations() == []


# ── The doctor's decisions ───────────────────────────────────────────────────
async def test_doctor_reject_then_prescribe(client, operator, doctor):
    s = await _to_assess(client, operator)
    await s.answer_all()
    visit_id = s.ui["visit_id"]
    r = await client.post(f"/api/visits/{visit_id}/approval/decision", json={"decision": "reject", "notes": "Discuss first"},
                          headers=doctor)
    assert r.status_code == 200
    assert "would like to discuss your plan with you directly" in r.json()["conversation_messages"][0]["content"]
    conv = (await client.get(f"/api/conversations/{s.id}", headers=operator)).json()
    assert conv["ui"]["mode"] == "handed_over"
    # The AI stays out of it: a patient message gets no AI reply and no plan is redrafted.
    assert (await s.say("ok, what now?"))["messages"] == []
    queue = (await client.get("/api/doctor/queue", headers=doctor)).json()
    esc = next(i for i in queue["items"] if i.get("trigger") == "doctor_rejected")
    assert esc["visit_id"] == visit_id
    # Handing back would just resubmit the rejected plan, so it's refused.
    r = await client.post(f"/api/doctor/escalations/{esc['id']}/resolve", json={"hand_back_to_ai": True}, headers=doctor)
    assert r.status_code == 409
    r = await client.post(f"/api/doctor/visits/{visit_id}/prescribe",
                          json={"items": [{"catalogue_id": "thr-abhyanga", "sessions": 2}, {"catalogue_id": "diet-pitta"},
                                          {"catalogue_id": "frm-avipattikar", "instructions": "As discussed."}]},
                          headers=doctor)
    assert r.status_code == 200, r.text
    detail = (await client.get(f"/api/visits/{visit_id}", headers=doctor)).json()
    assert detail["prescription"]["version"] == 2 and detail["prescription"]["status"] == "approved"
    # The patient would rather book the massage later: the front desk gets it on their list.
    await s.refresh()
    assert s.ui["stage"] == "booking"
    await s.say("Book later")
    assert "front desk will call you" in s.transcript[-2]["content"]
    detail = (await client.get(f"/api/visits/{visit_id}", headers=doctor)).json()
    assert detail["visit"]["status"] == "completed"
    assert [b["status"] for b in detail["ot_bookings"]] == ["deferred"]
    todo = (await client.get("/api/ot/schedule", headers=doctor)).json()["to_schedule"]
    assert [t["item_id"] for t in todo if t["visit_id"] == visit_id] == ["thr-abhyanga"]
    assert not [e for e in detail["escalations"] if e["status"] != "resolved"]


async def test_doctor_without_registration_number_cannot_approve(client, operator, doctor):
    s = await _to_assess(client, operator)
    await s.answer_all()
    visit_id = s.ui["visit_id"]
    # Staff accounts are kept between tests, so the demo Vaidya's registration number is put back afterwards.
    await _set_registration("doctor@clinic.local", None)
    try:
        for decision in ({"decision": "approve"}, {"decision": "edit", "items": [{"catalogue_id": "diet-vata"}]}):
            r = await client.post(f"/api/visits/{visit_id}/approval/decision", json=decision, headers=doctor)
            assert r.status_code == 422 and r.json()["code"] == "registration_required"
        r = await client.post(f"/api/doctor/visits/{visit_id}/prescribe", json={"items": [{"catalogue_id": "diet-vata"}]},
                              headers=doctor)
        assert r.status_code == 422 and r.json()["code"] == "registration_required"
        await s.refresh()
        assert s.ui["stage"] == "approval"
        assert (await client.get(f"/api/visits/{visit_id}/summary", headers=operator)).status_code == 403
        # A blank registration number doesn't count either.
        await _set_registration("doctor@clinic.local", "   ")
        r = await client.post(f"/api/visits/{visit_id}/approval/decision", json={"decision": "approve"}, headers=doctor)
        assert r.status_code == 422 and r.json()["code"] == "registration_required"
        # Once they add it, they can approve and the plan carries it.
        r = await client.put("/api/auth/me/registration", json={"registration_no": "KL-AYU-777"}, headers=doctor)
        assert r.status_code == 200 and r.json()["registration_no"] == "KL-AYU-777"
        r = await client.post(f"/api/visits/{visit_id}/approval/decision", json={"decision": "approve"}, headers=doctor)
        assert r.status_code == 200, r.text
        summary = (await client.get(f"/api/visits/{visit_id}/summary", headers=operator)).json()
        assert summary["approved_by"]["registration_no"] == "KL-AYU-777"
    finally:
        await _set_registration("doctor@clinic.local", "KAR-AYU-12345")


async def test_close_without_ai_then_approve_still_wraps_up(client, operator, doctor):
    s = await _to_assess(client, operator)
    await s.answer_all()
    await s.say("Can I speak to someone please")
    assert s.ui["mode"] == "handed_over"
    visit_id = s.ui["visit_id"]
    queue = (await client.get("/api/doctor/queue", headers=doctor)).json()
    esc = next(i for i in queue["items"] if i["type"] == "escalation")
    r = await client.post(f"/api/doctor/escalations/{esc['id']}/resolve", json={"hand_back_to_ai": False}, headers=doctor)
    assert r.status_code == 200
    # Still visible to doctors (pending approval), not lost.
    queue = (await client.get("/api/doctor/queue", headers=doctor)).json()
    assert any(i["visit_id"] == visit_id for i in queue["items"])
    r = await client.post(f"/api/visits/{visit_id}/approval/decision", json={"decision": "approve"}, headers=doctor)
    assert r.status_code == 200
    await s.book_all()
    detail = (await client.get(f"/api/visits/{visit_id}", headers=doctor)).json()
    assert detail["visit"]["status"] == "completed" and detail["visit"]["next_session_date"]
    assert {"add_note", "share_summary", "set_next_session"} <= {a["action"] for a in detail["actions"] if a["status"] == "ok"}


async def test_hand_back_only_affects_its_own_conversation(client, operator, doctor):
    a = await _to_concern(client, operator, mobile="98765 43210")
    b = await _to_concern(client, operator, mobile="98111 22233", profile=("Ravi Kumar", "01-01-1980", "male"))
    for sess in (a, b):
        await sess.say("I want to talk to a real person")
        assert sess.ui["mode"] == "handed_over"
    queue = (await client.get("/api/doctor/queue", headers=doctor)).json()
    esc_a = next(i for i in queue["items"] if i.get("conversation_id") == a.id)
    r = await client.post(f"/api/doctor/escalations/{esc_a['id']}/resolve", json={"hand_back_to_ai": True}, headers=doctor)
    assert r.status_code == 200
    assert "handed you back" in r.json()["conversation_messages"][0]["content"]
    ui_a = (await client.get(f"/api/conversations/{a.id}", headers=operator)).json()["ui"]
    ui_b = (await client.get(f"/api/conversations/{b.id}", headers=operator)).json()["ui"]
    assert ui_a["mode"] == "ai" and ui_a["stage"] == "concern"
    assert ui_b["mode"] == "handed_over"


async def test_staff_rest_escalation_stops_the_ai(client, operator):
    s = await _to_assess(client, operator)
    visit_id = s.ui["visit_id"]
    r = await client.put(f"/api/visits/{visit_id}/assessment", json={"answers": {"h01": "pregnant"}}, headers=operator)
    assert r.status_code == 200
    ui = (await client.get(f"/api/conversations/{s.id}", headers=operator)).json()["ui"]
    assert ui["stage"] == "handed_over" and ui["mode"] == "handed_over"
    assert (await s.say("hello"))["messages"] == []
    assert [e.trigger for e in await _escalations()] == ["pregnancy"]


async def test_catalogue_only_and_role_guards(client, operator, doctor):
    s = await _to_assess(client, operator)
    await s.answer_all()
    visit_id = s.ui["visit_id"]
    # Operators cannot approve.
    r = await client.post(f"/api/visits/{visit_id}/approval/decision", json={"decision": "approve"}, headers=operator)
    assert r.status_code == 403
    # Doctors can edit, but only with catalogue items.
    r = await client.post(f"/api/visits/{visit_id}/approval/decision",
                          json={"decision": "edit", "items": [{"catalogue_id": "made-up-miracle-herb"}]}, headers=doctor)
    assert r.status_code == 422
    assert "not in the clinic catalogue" in r.json()["detail"]
    r = await client.post(f"/api/visits/{visit_id}/approval/decision",
                          json={"decision": "edit", "items": [{"catalogue_id": "thr-udvartana", "sessions": 4},
                                                              {"catalogue_id": "diet-kapha"}]},
                          headers={**doctor, "Idempotency-Key": "decide-once-1"})
    assert r.status_code == 200
    # Exactly once: the same key replays the first response; a new key is refused by the state machine.
    again = await client.post(f"/api/visits/{visit_id}/approval/decision",
                              json={"decision": "edit", "items": [{"catalogue_id": "diet-kapha"}]},
                              headers={**doctor, "Idempotency-Key": "decide-once-1"})
    assert again.status_code == 200 and again.json()["approval"]["status"] == "edited"
    third = await client.post(f"/api/visits/{visit_id}/approval/decision", json={"decision": "approve"}, headers=doctor)
    assert third.status_code == 409
    summary = (await client.get(f"/api/visits/{visit_id}/summary", headers=operator)).json()
    assert [p["name"] for p in summary["plan"]] == ["Udvartana (dry herbal powder massage)", "Kapha-balancing diet"]
    assert [g["kind"] for g in summary["plan_groups"]] == ["diet", "therapy"]


async def test_ai_cannot_skip_stages(client, operator):
    """Tools outside the current stage are blocked and logged."""
    from app.ai.tools import ActionLayer

    s = Session(client, operator)
    await s.start()
    async with sessionmaker()() as db:
        layer = ActionLayer(db, s.id)
        r = await layer.call("draft_prescription", {"items": [{"catalogue_id": "diet-vata"}]}, "trying to skip ahead")
        assert r["status"] == "blocked"
        logged = (await db.execute(select(AIAction).where(AIAction.action == "draft_prescription"))).scalar_one()
        assert logged.status == "blocked" and logged.stage == "identify"
        r = await layer.call("run_analysis", {}, "the model may not score doshas", via_llm=True)
        assert r["status"] == "blocked" and "not an action you can call" in r["error"]
