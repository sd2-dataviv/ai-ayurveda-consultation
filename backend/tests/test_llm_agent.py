"""Conversational LLM layer with a fake provider (no network).

The model decides what the patient meant and writes a short human reply; code acts on that decision and adds the next
step verbatim. Covers: identity/OTP never reach the model, red flags are answered with fixed wording before the model
runs, burns and injuries go to a doctor, apologies get a human reply, answers are never guessed, medicines are kept in
the patient's own words, the model can't claim a Prakriti or an approved plan, dosha scoring and drafting stay in code,
and the model sees the patient's memory (name, concern, earlier answers).
"""
import json
import uuid
from types import SimpleNamespace

from sqlalchemy import select

from app.ai import agents
from app.ai.providers import LLMError
from app.ai.tools import TOOLS, ActionLayer
from app.db import sessionmaker
from app.models import AIAction, Analysis, Approval, Assessment, Escalation, Prescription
from app.services import dosha as dosha_svc
from app.services.escalation import CRISIS_MESSAGE, EMERGENCY_MESSAGE
from tests.conftest import NO_FLAGS, Session

PROFILE = ("Priya Nair", "21-03-1988", "female")
CONCERN = "I get bloating and acidity after meals"
H01 = "Are you pregnant, trying to conceive or breast-feeding?"
HISTORY_INTRO = "First, a few questions about your health so we keep your plan safe."


class FakeProvider:
    name = "fake"

    def __init__(self, script):
        self.script = list(script)
        self.calls: list[list[dict]] = []
        self.tools: list = []

    async def chat(self, messages, tools=None, temperature=0.3):
        self.calls.append(messages)
        self.tools.append(tools)
        if not self.script:
            raise AssertionError("LLM was called but no response was scripted")
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def decide(intent, reply="", value=""):
    return {"role": "assistant", "content": json.dumps({"intent": intent, "value": value, "reply": reply})}


def say(text):
    return {"role": "assistant", "content": text}


def is_event_call(messages) -> bool:
    """A call that explains a result code produced (analysis_done, draft_ready), not a decision about a typed reply."""
    return messages[-1]["role"] == "user" and messages[-1]["content"].startswith("EVENT: ")


async def _start(client, operator, monkeypatch, fake):
    monkeypatch.setattr(agents, "get_provider", lambda: fake)
    s = Session(client, operator)
    await s.start()
    return s


async def _identified(client, operator, monkeypatch, fake):
    """A new patient verified by OTP and registered (name, date of birth, gender): at the concern stage."""
    s = await _start(client, operator, monkeypatch, fake)
    await s.identify()
    for part in PROFILE:
        await s.say(part)
    assert s.ui["stage"] == "concern", s.last()
    return s


async def _to_assess(client, operator, monkeypatch, fake):
    """At the first question. The fake's first scripted step must be the "concern" decision."""
    s = await _identified(client, operator, monkeypatch, fake)
    await s.say(CONCERN)
    assert s.ui["stage"] == "assess" and s.ui["question"]["id"] == "h01", s.last()
    return s


async def _tap_to(s: Session, qid: str) -> None:
    """Tap answers (never sent to the model) until question `qid` is asked."""
    for _ in range(40):
        q = s.ui["question"]
        if q["id"] == qid:
            return
        await s.say(NO_FLAGS.get(q["id"]) or s.ui["quick_replies"][0])
    raise AssertionError(f"never reached {qid}")


async def _assessment(conv_id: str) -> Assessment:
    from app.models import Conversation

    async with sessionmaker()() as db:
        conv = await db.get(Conversation, uuid.UUID(conv_id))
        return (await db.execute(select(Assessment).where(Assessment.visit_id == conv.visit_id))).scalar_one()


async def _saved_answers(s: Session) -> dict:
    return (await _assessment(s.id)).answers


# ── Identity and red flags never reach the model ─────────────────────────────
async def test_identity_and_otp_never_reach_the_llm(client, operator, monkeypatch):
    fake = FakeProvider([])
    s = await _identified(client, operator, monkeypatch, fake)
    assert "Priya" in s.last() and "What would you like help with today?" in s.last()
    assert fake.calls == []


async def test_a_red_flag_is_never_sent_to_the_model(client, operator, monkeypatch):
    fake = FakeProvider([])
    s = await _identified(client, operator, monkeypatch, fake)
    out = await s.say("I have crushing chest pain and I can't breathe")
    assert [m["content"] for m in out["messages"]] == [EMERGENCY_MESSAGE]  # fixed wording only
    assert s.ui["mode"] == "handed_over" and fake.calls == []
    # Still the fixed message once a doctor has the conversation.
    out = await s.say("it's getting worse, the chest pain is spreading")
    assert [m["content"] for m in out["messages"]] == [EMERGENCY_MESSAGE] and fake.calls == []
    async with sessionmaker()() as db:
        esc = (await db.execute(select(Escalation))).scalars().all()
        assert {(e.trigger, e.priority) for e in esc} == {("emergency_red_flag", "urgent")}


async def test_a_crisis_mid_questionnaire_is_never_sent_to_the_model(client, operator, monkeypatch):
    fake = FakeProvider([decide("concern", "")])
    s = await _to_assess(client, operator, monkeypatch, fake)
    n = len(fake.calls)
    out = await s.say("honestly I don't want to live anymore")
    assert [m["content"] for m in out["messages"]] == [CRISIS_MESSAGE]
    assert len(fake.calls) == n and s.ui["mode"] == "handed_over"
    assert await _saved_answers(s) == {}


# ── Concern ──────────────────────────────────────────────────────────────────
async def test_concern_is_understood_and_acknowledged(client, operator, monkeypatch):
    fake = FakeProvider([decide("concern", "That sounds uncomfortable, Priya, bloating after meals is really common.",
                                "bloating and acidity after meals")])
    s = await _identified(client, operator, monkeypatch, fake)
    # The patient's own words don't name a concern the rules know; the model's one-line summary does.
    out = await s.say("so basically my tummy blows up after every meal and I get sour burps")
    texts = [m["content"] for m in out["messages"]]
    assert texts[0].startswith("That sounds uncomfortable, Priya") and "Digestive Wellness, session 1" in texts[0]
    assert texts[1].startswith(HISTORY_INTRO) and H01 in texts[1]  # the question verbatim, from code
    assert s.ui["programme"] == "Digestive Wellness" and s.ui["question"]["section"] == "history"
    async with sessionmaker()() as db:
        act = (await db.execute(select(AIAction).where(AIAction.action == "start_visit"))).scalar_one()
        assert act.reason.startswith("Client described their concern")


async def test_burn_goes_to_a_doctor_not_a_wellness_programme(client, operator, monkeypatch):
    fake = FakeProvider([say("I'm sorry, that sounds painful.")])  # the empathy line before the hand-over
    s = await _identified(client, operator, monkeypatch, fake)
    out = await s.say("burn on hand")
    texts = [m["content"] for m in out["messages"]]
    assert texts[0] == "I'm sorry, that sounds painful."
    assert texts[1] == "I've opened a Vaidya Consultation for you (session 1)."
    assert "needs a doctor" in texts[-1]
    assert s.ui["mode"] == "handed_over" and s.ui["programme"] == "Vaidya Consultation"
    async with sessionmaker()() as db:
        esc = (await db.execute(select(Escalation))).scalars().all()
        assert [e.trigger for e in esc] == ["medical_concern"]


async def test_garbled_or_broken_model_output_never_shown(client, operator, monkeypatch):
    garbled = say("{\"intent\": \"other\", \"reply\": \"Do you ​​\\n\\n…\\n\\nOops… …\\n\\n…\"}")
    fake = FakeProvider([garbled])
    s = await _identified(client, operator, monkeypatch, fake)
    out = await s.say("hmm not sure")
    assert all("​" not in m["content"] and "Oops" not in m["content"] for m in out["messages"])
    assert out["messages"][-1]["content"] == "What would you like help with today? Tell me in your own words."


async def test_llm_failure_falls_back_to_scripted(client, operator, monkeypatch):
    fake = FakeProvider([LLMError("down")])
    s = await _identified(client, operator, monkeypatch, fake)
    await s.say(CONCERN)
    assert s.ui["stage"] == "assess" and s.ui["programme"] == "Digestive Wellness"


# ── Questionnaire ────────────────────────────────────────────────────────────
async def test_burn_mid_questionnaire_is_not_saved_as_an_answer(client, operator, monkeypatch):
    fake = FakeProvider([decide("concern", "Thanks for telling me."), say("Oh no, I'm sorry to hear that.")])
    s = await _to_assess(client, operator, monkeypatch, fake)
    await s.say("burn on face")
    assert s.ui["mode"] == "handed_over"
    async with sessionmaker()() as db:
        saves = (await db.execute(select(AIAction).where(AIAction.action == "save_assessment"))).scalars().all()
        assert saves == []


async def test_an_answer_that_sounds_medical_is_not_an_injury(client, operator, monkeypatch):
    fake = FakeProvider([decide("concern", ""), decide("answer", "Thanks, that's useful.", "acidic")])
    s = await _to_assess(client, operator, monkeypatch, fake)
    await _tap_to(s, "v01")
    # Typed, with "burning" (one of the question's own options): the model maps it, nobody is handed over.
    out = await s.say("lots of acidity and a burning feeling")
    assert s.ui["mode"] == "ai" and s.ui["question"]["id"] == "v02"
    assert out["messages"][0]["content"].startswith("Thanks, that's useful. How are your bowel movements")
    await _tap_to(s, "v06")
    await s.say("Swelling or heaviness")  # tapped: "swelling" is an option here, not an injury
    assert s.ui["mode"] == "ai" and s.ui["question"]["id"] == "v07"
    assert (await _saved_answers(s))["v01"] == "acidic"


async def test_apology_gets_a_human_reply_then_the_question(client, operator, monkeypatch):
    fake = FakeProvider([decide("concern", ""), decide("other", "No worries at all, take your time.")])
    s = await _to_assess(client, operator, monkeypatch, fake)
    out = await s.say("sorry")
    texts = [m["content"] for m in out["messages"]]
    assert texts[0] == "No worries at all, take your time."
    assert texts[1].startswith(HISTORY_INTRO) and H01 in texts[1]
    assert s.ui["question"]["id"] == "h01"


async def test_free_text_answer_is_saved_with_a_natural_reply(client, operator, monkeypatch):
    fake = FakeProvider([decide("concern", ""), decide("answer", "That's helpful to know.", "light")])
    s = await _to_assess(client, operator, monkeypatch, fake)
    await _tap_to(s, "p01")
    out = await s.say("I've always been skinny, I can never put weight on")
    assert out["messages"][0]["content"].startswith("That's helpful to know. How is your skin usually?")
    assert s.ui["question"]["id"] == "p02" and s.ui["question"]["section"] == "prakriti"
    assert (await _saved_answers(s))["p01"] == "light"


async def test_a_medicine_is_kept_in_the_patients_own_words(client, operator, monkeypatch):
    # The model paraphrases "warfarin" away; the safety rules must still see it (herb-drug interactions).
    fake = FakeProvider([decide("concern", ""), decide("answer", "Thanks for telling me.", "a blood-thinning tablet"),
                         say("Thank you for letting me know.")])
    s = await _to_assess(client, operator, monkeypatch, fake)
    await _tap_to(s, "h02")
    out = await s.say("I take warfarin every day")
    a = await _assessment(s.id)
    assert a.answers["h02"] == "I take warfarin every day"
    assert a.flags["medication_tags"] == ["anticoagulant"]
    assert s.ui["mode"] == "handed_over"
    assert "one of your medicines or health conditions needs a Vaidya" in out["messages"][-1]["content"]
    async with sessionmaker()() as db:
        esc = (await db.execute(select(Escalation))).scalars().all()
        assert [e.trigger for e in esc] == ["medication_conflict"]


async def test_model_cannot_answer_a_different_question_or_invent_values(client, operator, monkeypatch):
    fake = FakeProvider([decide("concern", ""), decide("answer", "Okay.", "vata")])  # not an option of h01
    s = await _to_assess(client, operator, monkeypatch, fake)
    out = await s.say("hmm whatever you think")
    assert s.ui["question"]["id"] == "h01" and s.ui["mode"] == "ai"
    assert [m["content"] for m in out["messages"]][0] == "Okay."
    assert await _saved_answers(s) == {}
    # The model can only ever record the question just asked: no filling in answers ahead.
    async with sessionmaker()() as db:
        layer = ActionLayer(db, uuid.UUID(s.id))
        r = await layer.call("save_assessment", {"answers": {"p01": "light"}}, "model tried", via_llm=True)
        assert not r["ok"] and r["code"] == "not_current_question"
        r = await layer.call("save_assessment", {"answers": {"h01": "no", "p01": "light"}}, "model tried", via_llm=True)
        assert not r["ok"] and r["code"] == "not_current_question"
    assert await _saved_answers(s) == {}


async def test_tapped_options_skip_the_model(client, operator, monkeypatch):
    fake = FakeProvider([decide("concern", "")])
    s = await _to_assess(client, operator, monkeypatch, fake)
    n = len(fake.calls)
    await _tap_to(s, "p01")
    await s.say(s.ui["quick_replies"][2])
    assert len(fake.calls) == n
    assert "How is your skin usually?" in s.last()
    assert (await _saved_answers(s))["p01"] == "broad"


async def test_memory_reaches_the_model(client, operator, monkeypatch):
    fake = FakeProvider([decide("concern", ""), decide("other", "Of course.")])
    s = await _to_assess(client, operator, monkeypatch, fake)
    await s.say("No")  # h01 answered by tap
    await s.say("can you remind me what I told you?")
    system = fake.calls[-1][0]["content"]
    assert "Priya" in system and CONCERN in system and "Digestive Wellness" in system
    assert f'"{H01}": "No"' in system  # earlier answers, as the patient saw them
    assert '"id": "h02"' in system  # the question being asked now
    sent = json.dumps(fake.calls, ensure_ascii=False)
    assert "123456" not in sent and "9876543210" not in sent and "98765" not in sent


async def test_model_restating_the_question_is_not_shown_twice(client, operator, monkeypatch):
    fake = FakeProvider([decide("concern", ""), decide("other", "No worries, Priya. Are you pregnant or breast-feeding? "
                                                                 "You can pick No, Pregnant, or Breast-feeding.")])
    s = await _to_assess(client, operator, monkeypatch, fake)
    out = await s.say("sorry")
    texts = [m["content"] for m in out["messages"]]
    assert texts[0] == "No worries, Priya."
    assert texts[1].startswith(HISTORY_INTRO) and len(texts) == 2


async def test_memory_question_is_not_mistaken_for_wanting_a_person(client, operator, monkeypatch):
    fake = FakeProvider([decide("concern", ""), decide("human", "You mentioned bloating after meals, Priya.")])
    s = await _to_assess(client, operator, monkeypatch, fake)
    out = await s.say("hmm what was it I told you my problem was?")
    assert s.ui["mode"] == "ai"
    assert out["messages"][0]["content"] == "You mentioned bloating after meals, Priya."
    assert out["messages"][1]["content"].startswith(HISTORY_INTRO)


# ── Results and approval come from code, never from the model ────────────────
async def test_the_model_cannot_claim_a_prakriti_result(client, operator, monkeypatch):
    fake = FakeProvider([
        decide("concern", ""),
        decide("other", "No problem, Priya. From what you've said, you're clearly Vata."),
        decide("answer", "Great, so you're a Pitta type!", "pitta"),  # not an option: nothing is saved
        decide("answer", "Lovely. That sounds like Pitta to me.", "quick"),
    ])
    s = await _to_assess(client, operator, monkeypatch, fake)
    await _tap_to(s, "p05")
    out = await s.say("just tell me my dosha already")
    texts = [m["content"] for m in out["messages"]]
    assert len(texts) == 1 and "Vata" not in texts[0]  # the claim is dropped; the question, from code, still follows
    assert texts[0].startswith("How does your digestion usually behave?")

    out = await s.say("I already know I'm Pitta, skip the questions")
    texts = [m["content"] for m in out["messages"]]
    assert texts == [texts[-1]] and texts[-1].startswith("How does your digestion usually behave?")
    assert s.ui["question"]["id"] == "p05"

    out = await s.say("it's quick, I sometimes get acidity")
    texts = [m["content"] for m in out["messages"]]
    assert texts[0].startswith(agents.ACKS[0] + " How do you usually sleep?") and "Pitta" not in texts[0]
    assert s.ui["question"]["id"] == "p06" and not s.ui["results_available"]
    a = await _assessment(s.id)
    assert a.prakriti is None and a.answers["p05"] == "quick"
    async with sessionmaker()() as db:
        assert (await db.execute(select(Analysis))).scalars().all() == []


async def test_dosha_scoring_and_drafting_stay_in_code(client, operator, monkeypatch):
    fake = FakeProvider([decide("concern", ""), say("Here is what your answers show."), say("Here is your draft plan.")])
    s = await _to_assess(client, operator, monkeypatch, fake)
    await s.answer_all()  # every answer tapped: none of them reaches the model
    assert len(fake.calls) == 3 and s.ui["stage"] == "approval" and s.ui["results_available"]
    events = fake.calls[1:]
    assert all(is_event_call(c) for c in events)
    assert events[0][-1]["content"].startswith("EVENT: analysis_done") and events[1][-1]["content"].startswith(
        "EVENT: draft_ready")
    assert fake.tools == [None, None, None]  # the model is never offered a tool
    assert not any(t.llm for t in (TOOLS["run_analysis"], TOOLS["offer_ot_slots"], TOOLS["book_ot_slot"]))

    a = await _assessment(s.id)
    expected = dosha_svc.prakriti(a.answers)  # scored by dosha.py from the stored answers
    async with sessionmaker()() as db:
        rows = {r.kind: r for r in (await db.execute(select(Analysis))).scalars().all()}
        assert set(rows) == {"prakriti", "vikriti"} and all(r.engine == "rules-v1" for r in rows.values())
        assert rows["prakriti"].result["percent"] == expected["percent"] and a.prakriti == expected["type"] == "vata"
        rx = (await db.execute(select(Prescription))).scalar_one()
        assert rx.status == "pending_approval" and all(i["kind"] != "formulation" for i in rx.items)
    data = json.loads(events[0][-1]["content"].split("DATA: ", 1)[1].split("\n\n", 1)[0])
    assert data["prakriti"]["type"] == "vata" and data["prakriti"]["percent"] == expected["percent"]
    assert "Here is what your answers show." in [m["content"] for m in s.transcript]


async def test_results_fall_back_to_the_codes_wording(client, operator, monkeypatch):
    fake = FakeProvider([decide("concern", ""), LLMError("down"), LLMError("down")])
    s = await _to_assess(client, operator, monkeypatch, fake)
    await s.answer_all()
    said = [m["content"] for m in s.transcript]
    assert "Your answers suggest a Vata Prakriti (Vata 100%, Pitta 0%, Kapha 0%)." in " ".join(said)
    assert any(t.startswith("Based on this, I've drafted a wellness plan:") for t in said)
    assert s.ui["stage"] == "approval"


async def test_analyse_and_recommend_never_go_to_the_model(client, operator, monkeypatch):
    fake = FakeProvider([decide("concern", ""), say("Your results."), say("Your draft.")])
    s = await _to_assess(client, operator, monkeypatch, fake)
    real = dosha_svc.run_assessment

    async def engine_down(*args, **kwargs):
        raise RuntimeError("engine down")

    monkeypatch.setattr(dosha_svc, "run_assessment", engine_down)
    await s.answer_all()
    assert s.ui["stage"] == "analyse" and len(fake.calls) == 1  # stuck: the doshas couldn't be worked out
    monkeypatch.setattr(dosha_svc, "run_assessment", real)

    out = await s.say("hello? what's my prakriti then?")
    texts = [m["content"] for m in out["messages"]]
    assert texts[0] == "One moment while I work out your Prakriti and Vikriti."  # code, not the model
    assert all(is_event_call(c) for c in fake.calls[1:]) and len(fake.calls) == 3
    assert s.ui["stage"] == "approval" and s.ui["results_available"]


async def test_the_model_cannot_say_the_plan_is_approved(client, operator, monkeypatch):
    fake = FakeProvider([decide("concern", ""), LLMError("down"), LLMError("down"),
                         decide("other", "Yes, good news! Your plan has been approved by the Vaidya.")])
    s = await _to_assess(client, operator, monkeypatch, fake)
    await s.answer_all()
    assert s.ui["stage"] == "approval" and s.ui["approval_status"] == "pending"
    out = await s.say("so is my plan ready to go?")
    texts = [m["content"] for m in out["messages"]]
    assert texts == ["Your plan is with the Vaidya for review. I'll let you know here as soon as it's approved."]
    async with sessionmaker()() as db:
        assert (await db.execute(select(Approval))).scalar_one().status == "pending"
        assert (await db.execute(select(Prescription))).scalar_one().status == "pending_approval"


# ── Pure helpers ─────────────────────────────────────────────────────────────
async def test_finished_visit_and_a_new_number():
    from app.ai.agents import ScriptedAgent

    assert "already finished" in (await ScriptedAgent()._done(None, None, "8934071154"))[0]


def test_clean_reply_keeps_real_spaces():
    assert agents.clean_reply("Dr Kavya Rao on 23 October 2026​.") == "Dr Kavya Rao on 23 October 2026."
    assert agents.clean_reply("Fine, **thanks**.") == "Fine, thanks."
    assert agents.clean_reply("…\n…\n…") is None and agents.clean_reply("") is None


def test_parse_decision_tolerates_noise():
    assert agents.parse_decision('Sure! {"intent": "answer", "value": "x", "reply": "ok"} thanks')["value"] == "x"
    assert agents.parse_decision("no json here")["intent"] == "other"
    assert agents.parse_decision(None) == {}


def test_drop_restated_step():
    q = {"options": [{"label": "No"}, {"label": "Pregnant"}, {"label": "Breast-feeding"}]}
    assert agents.drop_restated_step("Sure. Are you pregnant? Pick No or Pregnant.", q) == "Sure."
    assert agents.drop_restated_step("What would you like?", None) is None


def test_drop_unearned_claims():
    before = SimpleNamespace(analyses=[], prescription=None)
    assert agents.drop_unearned_claims("Yes! You're clearly Vata.", before) is None  # a bare "Yes!" would mislead
    assert agents.drop_unearned_claims("Your answers point to Pitta-Kapha.", before) is None
    assert agents.drop_unearned_claims("Lovely. That sounds like Kapha to me.", before) is None
    assert agents.drop_unearned_claims("Vata is the dosha of air and space.", before) == "Vata is the dosha of air and space."
    assert agents.drop_unearned_claims("Yes, good news! Your plan has been approved.", before) is None
    assert agents.drop_unearned_claims("Okay.", before) == "Okay."
    draft = SimpleNamespace(analyses=[Analysis(kind="prakriti", result={})], prescription=SimpleNamespace(status="draft"))
    assert agents.drop_unearned_claims("You're Vata-Pitta.", draft) == "You're Vata-Pitta."  # worked out by code now
    assert agents.drop_unearned_claims("Your plan is approved.", draft) is None
    assert agents.drop_unearned_claims("A Vaidya reviews and approves every plan.", before) == (
        "A Vaidya reviews and approves every plan.")
    after = SimpleNamespace(analyses=[Analysis(kind="prakriti", result={})],
                            prescription=SimpleNamespace(status="approved"))
    assert agents.drop_unearned_claims("You're Vata-Pitta, and your plan is approved.", after) == (
        "You're Vata-Pitta, and your plan is approved.")
    assert agents.drop_unearned_claims(None, before) is None


async def test_a_timed_out_model_call_is_not_retried(monkeypatch):
    """A slow local model timed out three times in a row (3 x 90 s) before code answered. One timeout is enough;
    connection errors are still retried."""
    import httpx
    import pytest

    from app.ai.providers import ChatProvider

    calls = []

    async def timing_out(self, url, **kw):
        calls.append(url)
        raise httpx.ReadTimeout("slow")

    async def no_sleep(_):
        return None

    monkeypatch.setattr(httpx.AsyncClient, "post", timing_out)
    monkeypatch.setattr("app.ai.providers.asyncio.sleep", no_sleep)
    p = ChatProvider("ollama", "http://llm.test/v1", "k", "gpt-oss:20b", timeout=1)
    with pytest.raises(LLMError):
        await p.chat([{"role": "user", "content": "hi"}])
    assert len(calls) == 1

    async def refused(self, url, **kw):
        calls.append(url)
        raise httpx.ConnectError("refused")

    calls.clear()
    monkeypatch.setattr(httpx.AsyncClient, "post", refused)
    with pytest.raises(LLMError):
        await p.chat([{"role": "user", "content": "hi"}])
    assert len(calls) == 3


async def test_instaviv_requests_and_refusals(monkeypatch):
    """The INSTAVIV LLM API takes max_tokens (its default cuts answers at 512), answers 422 to reasoning_effort, drops
    system messages, and reports errors as {"title", "detail"}. A bad key isn't retried."""
    import httpx
    import pytest

    from app.ai.providers import ChatProvider
    from app.config import Settings

    s = Settings(_env_file=None, llm_provider="instaviv", llm_api_key="k", llm_base_url=None, llm_model=None)
    assert s.resolved_llm == ("instaviv", "https://llm.instavivai.com/v1", "k", "gpt-oss:20b")

    bodies = []

    async def strict(self, url, json, headers):
        bodies.append(dict(json))
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "ok"}}]})

    monkeypatch.setattr(httpx.AsyncClient, "post", strict)
    p = ChatProvider(*s.resolved_llm, timeout=1)
    r = await p.chat([{"role": "system", "content": "Never diagnose."}, {"role": "user", "content": "hi"}])
    assert r["content"] == "ok"
    assert len(bodies) == 1
    assert bodies[0]["max_tokens"] == 2048
    assert not {"max_completion_tokens", "reasoning_effort"} & set(bodies[0])
    sent = bodies[0]["messages"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user"]
    assert "Never diagnose." in sent[0]["content"] and sent[2]["content"] == "hi"

    async def bad_key(self, url, json, headers):
        bodies.append(dict(json))
        return httpx.Response(401, json={"title": "Unauthorized", "detail": "An API key is required."})

    bodies.clear()
    monkeypatch.setattr(httpx.AsyncClient, "post", bad_key)
    with pytest.raises(LLMError, match="401: Unauthorized"):
        await p.chat([{"role": "user", "content": "hi"}])
    assert len(bodies) == 1
