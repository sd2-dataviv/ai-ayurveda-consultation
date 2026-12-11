"""The clinic's consultation services (rules.json `programmes`): Vaidya Consultation, Women's Wellness, Panchakarma
Programme, Digestive Wellness, Stress & Sleep, Joint & Mobility, Skin & Hair Care, Weight & Metabolism and General
Wellness, and their follow-ups (Vaidya Follow Up, Follow Up (<service>)) from session 2."""
import uuid

from sqlalchemy import select

from app.db import sessionmaker
from app.models import Client, Escalation
from app.services.escalation import EMERGENCY_MESSAGE
from app.services.recommendations import recommend
from app.services.visits import detect_concerns, programme_for, programme_label, services, start_visit
from tests.conftest import Session

PROFILE = ("Asha Menon", "12-05-1990", "female")


def pick(text: str) -> str | None:
    return programme_for(detect_concerns(text), text)


def test_the_concern_picks_the_service():
    assert pick("bloating and acidity after meals") == "digestive_health"
    assert pick("I can't sleep and I'm stressed at work") == "stress_sleep"
    assert pick("I feel tired all the time") == "stress_sleep"
    assert pick("knee pain and stiffness in the mornings") == "joint_mobility"
    assert pick("hair fall and dandruff") == "skin_hair"
    assert pick("I want to lose weight") == "weight_metabolic"
    assert pick("I'd like to know my prakriti and stay healthy") == "general_wellness"
    # Doctor-led services and Panchakarma are named by the patient's words, and win over wellness concerns.
    assert pick("irregular periods and cramps") == "womens_wellness"
    assert pick("PCOS and acne") == "womens_wellness"
    assert pick("I'd like a Panchakarma detox") == "panchakarma"
    assert pick("I have diabetes and feel tired") == "medical"
    assert pick("thyroid problem and hair fall") == "medical"
    assert pick("psoriasis patches and some dandruff") == "medical"
    assert pick("hello") is None


def test_keywords_match_word_starts_only():
    assert detect_concerns("a trip to Las Vegas left me exhausted") == ["fatigue"]  # "gas" is not in "Vegas"
    assert detect_concerns("so gassy after dinner") == ["digestive"]  # but it does start "gassy"
    assert detect_concerns("stiffness in my neck") == ["joint"]
    assert pick("I switched jobs and feel anxious") == "stress_sleep"


def test_service_names_and_follow_ups():
    assert [s["label"] for s in services()] == [
        "Vaidya Consultation", "Women's Wellness", "Panchakarma Programme", "Digestive Wellness", "Stress & Sleep",
        "Joint & Mobility", "Skin & Hair Care", "Weight & Metabolism", "General Wellness"]
    assert programme_label("digestive_health", 1) == "Digestive Wellness"
    assert programme_label("digestive_health", 2) == "Follow Up (Digestive Wellness)"
    assert programme_label("medical", 1) == programme_label("medical") == "Vaidya Consultation"
    assert programme_label("medical", 3) == "Vaidya Follow Up"
    assert programme_label("panchakarma", 2) == "Follow Up (Panchakarma Programme)"
    assert programme_label("womens_wellness", 2) == "Follow Up (Women's Wellness)"
    assert programme_label("not_a_service", 1) == "not_a_service"  # an unknown key is shown as it is
    doctor_led = {s["key"] for s in services() if s["doctor_led"]}
    assert doctor_led == {"medical", "womens_wellness"}


async def _client(db) -> Client:
    c = Client(mobile="+919" + str(uuid.uuid4().int)[:9], full_name="Test Client")
    db.add(c)
    await db.flush()
    return c


async def test_a_returning_client_gets_the_follow_up_of_their_service():
    async with sessionmaker()() as db:
        c = await _client(db)
        v1 = await start_visit(db, c, "my diabetes and sugar levels", None)
        assert (v1.programme, v1.session_number) == ("medical", 1)
        v2 = await start_visit(db, c, "checking how things are going", None)  # nothing new: the same service continues
        assert (v2.programme, v2.session_number) == ("medical", 2)
        assert programme_label(v2.programme, v2.session_number) == "Vaidya Follow Up"
        v3 = await start_visit(db, c, "now I have bloating after meals", None)  # a new concern: a new service
        assert (v3.programme, v3.session_number) == ("digestive_health", 1) and v3.concerns == ["digestive"]
        v4 = await start_visit(db, c, "follow up on my digestion", None)
        assert programme_label(v4.programme, v4.session_number) == "Follow Up (Digestive Wellness)"
        v5 = await start_visit(db, c, "same as before really", None)
        assert (v5.programme, v5.session_number) == ("digestive_health", 3)
        assert v5.concerns == ["digestive"]  # carried over from the last visit when nothing new is said
        await db.rollback()


async def test_a_first_visit_with_no_clear_concern_is_general_wellness():
    async with sessionmaker()() as db:
        c = await _client(db)
        v = await start_visit(db, c, "I'm not sure, just here to see", None)
        assert (v.programme, v.session_number, v.channel) == ("general_wellness", 1, "clinic")
        await db.rollback()


async def test_a_service_can_be_forced_and_the_channel_recorded():
    async with sessionmaker()() as db:
        c = await _client(db)
        v = await start_visit(db, c, "my eye is red and sore", None, service="medical", channel="online")
        assert (v.programme, v.session_number, v.channel) == ("medical", 1, "online")
        v2 = await start_visit(db, c, "bloating", None, channel="kiosk")  # an unknown channel is filed as clinic
        assert v2.channel == "clinic"
        await db.rollback()


async def test_doctor_led_services_include_the_vaidyas_consultation():
    from app.models import Analysis, Assessment

    async with sessionmaker()() as db:
        c = await _client(db)
        analyses = [Analysis(kind="prakriti", result={"type": "pitta", "dominant": ["pitta"]}),
                    Analysis(kind="vikriti", result={"aggravated": []})]
        for text, programme, item in (("irregular periods", "womens_wellness", "doc-vaidya-consult"),
                                      ("thyroid and tiredness", "medical", "doc-vaidya-consult"),
                                      ("a panchakarma detox", "panchakarma", "doc-panchakarma-assessment")):
            v = await start_visit(db, c, text, None)
            assert v.programme == programme
            plan = await recommend(db, v, c, Assessment(answers={}, flags={}), analyses)
            names = [i["catalogue_id"] for i in plan["items"]]
            assert item in names, programme
            reason = next(i["reason"] for i in plan["items"] if i["catalogue_id"] == item)
            assert reason == f"Part of the {programme_label(programme)} service."
        v = await start_visit(db, c, "hair fall", None)
        plan = await recommend(db, v, c, Assessment(answers={}, flags={}), analyses)
        assert "doc-vaidya-consult" not in [i["catalogue_id"] for i in plan["items"]]
        await db.rollback()


async def test_services_endpoint(client, operator):
    r = await client.get("/api/knowledge/services", headers=operator)
    assert r.status_code == 200
    by_key = {s["key"]: s for s in r.json()}
    assert set(by_key) == {"medical", "womens_wellness", "panchakarma", "digestive_health", "stress_sleep",
                           "joint_mobility", "skin_hair", "weight_metabolic", "general_wellness"}
    assert by_key["medical"]["follow_up"] == "Vaidya Follow Up" and by_key["medical"]["doctor_led"]
    assert by_key["digestive_health"]["follow_up"] == "Follow Up (Digestive Wellness)"
    assert not by_key["digestive_health"]["doctor_led"]
    r = await client.get("/api/knowledge/services")
    assert r.status_code in (401, 403)


async def _at_concern(client, operator, mobile: str = "98765 43210") -> Session:
    s = Session(client, operator)
    await s.start()
    await s.identify(mobile)
    if s.ui["stage"] == "identify":
        for part in PROFILE:
            await s.say(part)
    assert s.ui["stage"] == "concern", s.last()
    return s


async def test_a_medical_problem_handed_to_a_doctor_is_filed_as_a_vaidya_consultation(client, operator):
    s = await _at_concern(client, operator)
    await s.say("I burnt my hand on the stove this morning")
    assert s.ui["mode"] == "handed_over" and s.ui["stage"] == "handed_over"
    assert s.ui["programme"] == "Vaidya Consultation" and s.ui["session_number"] == 1
    assert s.transcript[-2]["content"] == "I've opened a Vaidya Consultation for you (session 1)."
    assert "needs a doctor" in s.last()  # the hand-over message stays last
    async with sessionmaker()() as db:
        esc = (await db.execute(select(Escalation))).scalars().all()
        assert [e.trigger for e in esc] == ["medical_concern"] and esc[0].visit_id is not None

    # The same patient back with the same problem: a Vaidya Follow Up.
    again = await _at_concern(client, operator)
    assert "Vaidya Consultation, session 1" in again.last()
    await again.say("the burn on my hand is blistering now")
    assert again.ui["programme"] == "Vaidya Follow Up" and again.ui["session_number"] == 2


async def test_a_red_flag_in_the_concern_is_filed_and_answered_with_the_emergency_message(client, operator):
    s = await _at_concern(client, operator)
    await s.say("I have severe chest pain and my left arm feels numb")
    assert s.last() == EMERGENCY_MESSAGE
    assert s.ui["mode"] == "handed_over" and s.ui["programme"] == "Vaidya Consultation"
    async with sessionmaker()() as db:
        esc = (await db.execute(select(Escalation))).scalars().all()
        assert [(e.trigger, e.priority) for e in esc] == [("emergency_red_flag", "urgent")]
        assert esc[0].visit_id is not None


async def test_a_wellness_concern_is_not_handed_over(client, operator):
    s = await _at_concern(client, operator)
    await s.say("I get bloating and acidity after meals")
    assert s.ui["mode"] == "ai" and s.ui["stage"] == "assess"
    assert s.ui["programme"] == "Digestive Wellness" and s.ui["session_number"] == 1
    assert "I've started your Digestive Wellness, session 1." in s.transcript[-2]["content"]
    async with sessionmaker()() as db:
        assert (await db.execute(select(Escalation))).scalars().all() == []


async def test_the_llm_handing_over_a_medical_problem_files_it_too(client, operator, monkeypatch):
    from tests.test_llm_agent import FakeProvider, decide, _start

    fake = FakeProvider([decide("medical", "I'm sorry, that sounds uncomfortable.")])
    s = await _start(client, operator, monkeypatch, fake)
    await s.identify()
    for part in PROFILE:
        await s.say(part)
    # Nothing the code's own rules catch: the model decides this needs a doctor.
    out = await s.say("my right eye has been red and sore since yesterday")
    assert s.ui["mode"] == "handed_over" and s.ui["programme"] == "Vaidya Consultation"
    texts = [m["content"] for m in out["messages"]]
    assert texts[0] == "I'm sorry, that sounds uncomfortable."
    assert texts[1] == "I've opened a Vaidya Consultation for you (session 1)."
    assert "needs a doctor" in texts[-1]
    assert len(fake.calls) == 1
