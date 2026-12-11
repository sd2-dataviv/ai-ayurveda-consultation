"""Pure-function tests: parsing, safety flags, red flags, safety checks, recommendations, knowledge files, redaction."""
import logging
import uuid
from datetime import date

import pytest

from app.ai.agents import clean_name, format_question, parse_date, parse_day, parse_gender
from app.ai.orchestrator import _mask_identifiers
from app.db import sessionmaker
from app.knowledge import KINDS, catalogue_seed, question, questionnaire, rules
from app.logging_setup import RedactingFilter, redact
from app.models import Analysis, Assessment, CatalogueItem, Client, Visit
from app.services import DomainError
from app.services import assessment as assessment_svc
from app.services.assessment import derive, parse_answer, tags_in
from app.services.clients import age_of, extract_mobile, mask_mobile, normalise_mobile
from app.services.escalation import (CRISIS_MESSAGE, EMERGENCY_MESSAGE, detect_human_request, detect_medical_concern,
                                     detect_red_flag, emergency_message, evaluate)
from app.services.recommendations import client_conditions, recommend, safety_check


# ── Mobile numbers and identity ──────────────────────────────────────────────
@pytest.mark.parametrize("raw,expected", [
    ("9876543210", "+919876543210"), ("+91 98765 43210", "+919876543210"), ("09876543210", "+919876543210"),
    ("91-98765-43210", "+919876543210"),
])
def test_normalise_mobile(raw, expected):
    assert normalise_mobile(raw) == expected


@pytest.mark.parametrize("raw", ["12345", "5876543210", "abc", ""])
def test_normalise_mobile_rejects(raw):
    with pytest.raises(DomainError):
        normalise_mobile(raw)


def test_extract_mobile_from_sentence():
    assert extract_mobile("sure, it's 98111 22233 thanks") == "+919811122233"
    assert extract_mobile("my code is 123456") is None


def test_mask_mobile():
    assert mask_mobile("+919876543210") == "••••••3210"
    assert mask_mobile("") == ""


def test_transcript_masks_identifiers():
    assert _mask_identifiers("Hi, my number is 98765 43210") == "Hi, my number is ••••••3210"
    assert _mask_identifiers("the code is 123456") == "the code is ••••••"


def test_age_of():
    c = Client(full_name="X", dob=date(2000, 6, 15))
    assert age_of(c, date(2026, 6, 14)) == 25 and age_of(c, date(2026, 6, 15)) == 26
    assert age_of(Client(full_name="Y")) is None


def test_profile_parsing():
    assert parse_date("12-05-1990") == date(1990, 5, 12)
    assert parse_date("born on 1990-05-12") == date(1990, 5, 12)
    assert parse_date("12 May 1990") == date(1990, 5, 12)
    assert parse_date("May 12, 1990") == date(1990, 5, 12)
    assert parse_date("last spring") is None
    assert parse_gender("Female") == "female" and parse_gender("I'm a woman") == "female"
    assert parse_gender("male") == "male" and parse_gender("m") == "male"
    assert parse_gender("prefer not to say") == "other"
    assert parse_gender("dunno") is None
    assert clean_name("my name is asha menon") == "Asha Menon"
    assert clean_name("Hi, I'm Ravi K.") == "Ravi K"


def test_parse_day():
    today = date(2026, 12, 11)  # a Friday
    assert parse_day("saturday afternoon", today) == (date(2026, 12, 12), "afternoon")
    assert parse_day("tomorrow morning", today) == (date(2026, 12, 12), "morning")
    assert parse_day("day after tomorrow", today) == (date(2026, 12, 13), None)
    assert parse_day("today evening", today) == (today, "evening")
    assert parse_day("friday", today) == (today, None)
    assert parse_day("next friday", today) == (date(2026, 12, 18), None)
    assert parse_day("24 dec", today) == (date(2026, 12, 24), None)
    assert parse_day("5th of january", today) == (date(2027, 1, 5), None)  # already past this year: next year
    assert parse_day("24/12", today) == (date(2026, 12, 24), None)
    assert parse_day("after lunch", today) == (None, "afternoon")
    assert parse_day("31/02", today) == (None, None)
    assert parse_day("sometime soon", today) == (None, None)


def test_format_question():
    assert format_question(question("p01"), 0, 0) == (
        "Which best describes your body frame for most of your life? You can say: Thin and light, hard to gain weight, "
        "Medium and muscular, or Broad and solid, gain weight easily.")
    assert format_question(question("h02"), 0, 0).endswith("(For example metformin, thyroxine, a blood thinner, or none.)")


# ── Questionnaire answers ────────────────────────────────────────────────────
def test_parse_answer_choice():
    p01 = question("p01")
    assert parse_answer(p01, "2") == "medium"
    assert parse_answer(p01, "option 3") == "broad"
    assert parse_answer(p01, "Medium and muscular") == "medium"
    assert parse_answer(p01, "I've always been thin and light") == "light"
    assert parse_answer(p01, "purple") is None
    assert parse_answer(p01, "") is None
    assert parse_answer(question("h01"), "Breast-feeding") == "breastfeeding"
    assert parse_answer(question("v01"), "Acidity, burning or loose stools") == "acidic"


def test_parse_answer_text():
    h02 = question("h02")
    for none in ("None.", "nothing", "no", "Nope", "N/A", "no medicines"):
        assert parse_answer(h02, none) == "none", none
    for filler in ("sorry", "hmm", "what do you mean", "not sure", "what counts as a supplement?"):
        assert parse_answer(h02, filler) is None, filler  # not an answer: the question is asked again
    assert parse_answer(h02, "Metformin 500 mg twice a day") == "Metformin 500 mg twice a day"
    assert len(parse_answer(h02, "x" * 500)) == 300


@pytest.mark.parametrize("text,tags", [
    ("Warfarin 5 mg", ["anticoagulant"]),
    ("ecosprin after my stent", ["anticoagulant"]),
    ("metformin", ["antidiabetic"]),
    ("Insulin at night", ["antidiabetic"]),
    ("I take a BP tablet", ["antihypertensive"]),
    ("metformin and amlodipine", ["antidiabetic", "antihypertensive"]),
    ("levothyroxine 50", ["thyroid_medicine"]),
    ("a cbp tablet", []),  # "bp" must start a word
    ("vitamin D", []),
    ("none", []),
])
def test_medicine_text_becomes_tags(text, tags):
    assert tags_in(text, rules()["herb_drug_conflicts"]) == tags


def test_derive_medicines_conditions_and_allergies():
    f = derive({"h02": "Warfarin and a BP tablet", "h03": "Sesame and peanuts", "h04": "Type 2 diabetes, high BP"})
    assert f["medication_tags"] == ["anticoagulant", "antihypertensive"]
    assert f["medication_text"] == "Warfarin and a BP tablet"
    assert f["allergy_tags"] == ["sesame_allergy", "nut_allergy"] and f["allergy_text"] == "sesame and peanuts"
    assert f["chronic_tags"] == ["diabetes", "hypertension"] and f["conditions_text"] == "Type 2 diabetes, high BP"
    assert derive({"h03": "til oil"})["allergy_tags"] == ["sesame_allergy"]  # til is sesame in Hindi
    assert "chronic_tags" not in derive({"h04": "CBP report was normal"})  # "bp" inside "cbp" is not blood pressure
    none = derive({"h02": "none", "h03": "none", "h04": "none"})
    assert none == {}


def test_derive_option_flags_and_concerns():
    assert derive({"h01": "pregnant"})["pregnancy"] is True
    assert derive({"h01": "trying"})["pregnancy"] is True
    assert derive({"h01": "breastfeeding"})["breastfeeding"] is True
    assert derive({"h05": "yes"})["recent_surgery"] is True
    assert derive({"v08": "losing"})["unexplained_weight_loss"] is True
    assert derive({"h01": "no", "h05": "no", "v08": "stable"}) == {}
    f = derive({"v01": "gassy", "v03": "restless", "v04": "calm"})
    assert f["questionnaire_concerns"] == ["digestive", "sleep"]


def test_sections_skip_logic_and_intros():
    woman, man = Client(full_name="A", gender="female"), Client(full_name="B", gender="male")
    empty = Assessment(answers={})
    assert assessment_svc.next_question(empty, woman)["id"] == "h01"
    assert assessment_svc.next_question(empty, man)["id"] == "h02"  # the pregnancy question only applies to women
    assert assessment_svc.current_section(empty, man) == "history"
    assert [(s["key"], s["total"]) for s in assessment_svc.section_progress(empty, woman)] == [
        ("history", 5), ("prakriti", 12), ("vikriti", 9)]
    assert assessment_svc.section_progress(empty, man)[0]["total"] == 4
    history_done = Assessment(answers={"h01": "no", "h02": "none", "h03": "none", "h04": "none", "h05": "no"})
    assert assessment_svc.current_section(history_done, woman) == "prakriti"
    assert assessment_svc.progress(history_done, woman) == (5, 26)
    assert assessment_svc.section_intro(question("p01"), history_done).startswith("Now some questions about how you")
    started = Assessment(answers={**history_done.answers, "p01": "light"})
    assert assessment_svc.section_intro(question("p02"), started) is None


# ── Escalation rules ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("text", [
    "I have chest pain since morning", "my chest tightness is getting worse", "I can't breathe properly",
    "shortness of breath when I climb stairs", "my father fainted", "I passed out yesterday",
    "there was blood in my stool", "I've been vomiting blood", "slurred speech and her face is drooping",
    "sudden weakness in my left arm", "high fever for three days", "the worst headache of my life",
    "I think I took an overdose",
])
def test_red_flags(text):
    kind, _ = detect_red_flag(text)
    assert kind == "emergency"


@pytest.mark.parametrize("text", [
    "I want to kill myself", "I've been thinking about suicide", "I don't want to live anymore",
    "sometimes I think about self-harm", "chest pain and I want to end my life",  # crisis wording wins
])
def test_crisis_red_flags(text):
    assert detect_red_flag(text)[0] == "crisis"


@pytest.mark.parametrize("text", [
    "I get bloating after meals", "I have heartburn at night", "I have bad breath in the morning",
    "I passed the exam", "my chest feels a bit congested", "mild fever last week", "I feel tired and low",
    "my skin is dry", "",
])
def test_not_red_flags(text):
    assert detect_red_flag(text) is None


def test_emergency_wording_is_fixed():
    assert emergency_message("Crisis: patient said 'suicide'") == CRISIS_MESSAGE
    assert emergency_message("Emergency: patient said 'chest pain'") == EMERGENCY_MESSAGE
    assert emergency_message(None) == EMERGENCY_MESSAGE
    assert "112" in EMERGENCY_MESSAGE and "14416" in CRISIS_MESSAGE


def test_medical_concerns_and_the_current_questions_options():
    assert detect_medical_concern("I burnt my hand on the stove") == "burnt"
    assert detect_medical_concern("mild fever last week") == "fever"
    assert detect_medical_concern("I get bloating after meals") is None
    # Answering a question with one of its own options isn't an injury ("burning", "swelling" are options).
    for qid, label in (("v01", "Acidity, burning or loose stools"), ("v06", "Swelling or heaviness")):
        q = question(qid)
        ignore = " ".join([q["text"]] + [o["label"] for o in q["options"]])
        assert detect_medical_concern(label) is not None
        assert detect_medical_concern(label, ignore) is None


def test_evaluate_triggers():
    codes = lambda trigs: [t.code for t in trigs]  # noqa: E731
    red = evaluate(None, None, "I have chest pain and a fever")
    assert codes(red) == ["emergency_red_flag"]  # no separate medical concern on top of a red flag
    assert red[0].details.startswith("Emergency: patient said 'chest pain'")
    assert evaluate(None, None, "I keep thinking about suicide")[0].details.startswith("Crisis")
    assert codes(evaluate(None, None, "I burnt my hand")) == ["medical_concern"]
    assert codes(evaluate(None, None, "can I speak to a vaidya?")) == ["user_requested"]
    assert evaluate(None, None, "I get bloating after meals") == []

    teen = Client(full_name="T", dob=date(date.today().year - 15, 1, 1))
    flags = {"pregnancy": True, "breastfeeding": True, "medication_tags": ["anticoagulant"], "medication_text": "warfarin",
             "unexplained_weight_loss": True}
    assert codes(evaluate(teen, Assessment(flags=flags))) == [
        "under_18", "pregnancy", "breastfeeding", "medication_conflict", "medical_concern"]
    adult = Client(full_name="A", dob=date(1990, 1, 1))
    assert evaluate(adult, Assessment(flags={"chronic_tags": ["diabetes"], "allergy_tags": ["nut_allergy"],
                                             "recent_surgery": True})) == []


@pytest.mark.parametrize("text", ["talk me to doctor", "can I speak with the vaidya", "connect me to someone",
                                  "I want a real person", "put me through to a doctor", "Vaidya please"])
def test_human_request_variants(text):
    assert detect_human_request(text)


@pytest.mark.parametrize("text", ["my doctor said to eat less spicy food", "I talk a lot on the phone", "no",
                                  "the vaidya I saw last year was lovely"])
def test_human_request_negatives(text):
    assert not detect_human_request(text)


# ── Safety checks and recommendations ────────────────────────────────────────
def seed_catalogue() -> dict[str, CatalogueItem]:
    out = {}
    for i in catalogue_seed()["items"]:
        out[i["id"]] = CatalogueItem(
            id=i["id"], kind=i["kind"], name=i["name"], concerns=i.get("concerns", []), doshas=i.get("doshas", []),
            contraindications=i.get("contraindications", []), interactions=i.get("interactions", []),
            ingredients=i.get("ingredients", []), prescriber_only=bool(i.get("prescriber_only", False)))
    return out


def check(ids: list[str], conditions: set[str], allergy_text: str | None = None):
    cat = seed_catalogue()
    kept, excluded, warnings = safety_check([{"catalogue_id": i} for i in ids], cat, conditions, allergy_text)
    return [k["catalogue_id"] for k in kept], {e["catalogue_id"]: e["reason"] for e in excluded}, warnings


def test_pregnancy_excludes_energising_yoga():
    kept, excluded, _ = check(["yoga-kapha", "diet-kapha", "life-dinacharya"], {"pregnancy"})
    assert kept == ["diet-kapha", "life-dinacharya"]
    assert excluded == {"yoga-kapha": "not suitable with pregnancy"}


def test_sesame_allergy_excludes_sesame_oil_items():
    ids = ["thr-abhyanga", "life-self-abhyanga", "thr-udvartana", "diet-vata"]
    kept, excluded, _ = check(ids, {"sesame_allergy"})  # the allergy tag (contraindication)
    assert kept == ["thr-udvartana", "diet-vata"] and set(excluded) == {"thr-abhyanga", "life-self-abhyanga"}
    assert "not suitable with sesame allergy" in excluded["thr-abhyanga"]
    kept, excluded, _ = check(ids, set(), "sesame seeds")  # only the patient's words: the ingredient still matches
    assert set(excluded) == {"thr-abhyanga", "life-self-abhyanga"}
    assert excluded["thr-abhyanga"] == "allergy to sesame oil"
    kept, excluded, _ = check(ids, set(), "none")
    assert excluded == {}


def test_medicine_interactions_exclude_items():
    kept, excluded, warnings = check(["frm-yogaraj-guggulu", "frm-triphala", "thr-abhyanga"], {"anticoagulant"})
    assert excluded == {"frm-yogaraj-guggulu": "may interact with blood thinners"}
    assert "You take regular medicines: don't stop or change them without your prescribing doctor." in warnings
    assert any("trained therapists" in w for w in warnings)  # a therapy was kept
    _, excluded, _ = check(["frm-triphala", "frm-ashwagandha"], {"antidiabetic", "thyroid", "thyroid_medicine"})
    assert excluded["frm-triphala"] == "may interact with diabetes medicines"
    assert excluded["frm-ashwagandha"] == "not suitable with thyroid; may interact with diabetes medicines, thyroid medicines"
    # A thyroid condition is not a thyroid medicine: Brahmi only interacts with the medicine
    kept, excluded, warnings = check(["frm-brahmi"], {"thyroid"})
    assert excluded == {} and not any("regular medicines" in w for w in warnings)
    _, excluded, _ = check(["frm-brahmi"], {"thyroid", "thyroid_medicine"})
    assert excluded == {"frm-brahmi": "may interact with thyroid medicines"}
    kept, excluded, warnings = check(["diet-pitta", "yoga-pitta"], set())
    assert excluded == {} and warnings == []


def test_client_conditions():
    teen = Client(full_name="T", dob=date(date.today().year - 16, 1, 1))
    a = Assessment(flags={"pregnancy": True, "recent_surgery": True, "medication_tags": ["thyroid_medicine"],
                          "chronic_tags": ["asthma"], "allergy_tags": ["dairy_allergy"], "medication_text": "eltroxin"})
    assert client_conditions(teen, a) == {"under_18", "pregnancy", "recent_surgery", "thyroid_medicine", "asthma", "dairy_allergy"}
    assert client_conditions(Client(full_name="A", dob=date(1990, 1, 1)), None) == set()


def _plan_inputs(concerns: list[str], aggravated: list[str], flags: dict | None = None, programme: str = "digestive_health",
                 dominant: list[str] | None = None):
    client = Client(id=uuid.uuid4(), full_name="Rec Test", dob=date(1985, 1, 1), gender="male")
    visit = Visit(id=uuid.uuid4(), client_id=client.id, programme=programme, session_number=1, concerns=concerns)
    assessment = Assessment(answers={}, flags=flags or {}, prakriti="vata-pitta", completed=True)
    analyses = [Analysis(kind="prakriti", result={"type": "vata-pitta", "dominant": dominant or ["vata", "pitta"]}),
                Analysis(kind="vikriti", result={"aggravated": aggravated})]
    return visit, client, assessment, analyses


PRESCRIBER_ONLY = {i["id"] for i in catalogue_seed()["items"] if i.get("prescriber_only")}


async def test_recommend_never_proposes_prescriber_only_items():
    every_concern = list(rules()["concern_keywords"])
    async with sessionmaker()() as db:
        for lead in ("vata", "pitta", "kapha"):
            plan = await recommend(db, *_plan_inputs(every_concern, [lead]))
            ids = {i["catalogue_id"] for i in plan["items"]} | {e["catalogue_id"] for e in plan["excluded"]}
            assert ids and not ids & PRESCRIBER_ONLY, lead
            assert all(i["kind"] != "formulation" for i in plan["items"])


async def test_recommend_builds_the_plan_from_the_doshas_and_concerns():
    async with sessionmaker()() as db:
        plan = await recommend(db, *_plan_inputs(["digestive"], ["pitta"]))
        ids = [i["catalogue_id"] for i in plan["items"]]
        assert plan["focus_doshas"] == ["pitta"] and plan["ranked_concerns"] == ["digestive"]
        assert ids[0] == "diet-pitta"  # diet for the leading dosha
        assert {"diet-agni", "life-dinacharya", "yoga-pitta", "yoga-digestive"} <= set(ids)
        assert "diet-vata" not in ids and "yoga-vata" not in ids
        assert sum(1 for i in plan["items"] if i["kind"] == "therapy") <= rules()["recommendation"]["max_therapies"]
        assert all(i["reason"] for i in plan["items"])

        # Nothing aggravated: the Prakriti leads. Digestion habits only when digestion (or weight) is a concern.
        plan = await recommend(db, *_plan_inputs(["sleep"], [], dominant=["kapha"]))
        ids = [i["catalogue_id"] for i in plan["items"]]
        assert plan["focus_doshas"] == ["kapha"] and "diet-kapha" in ids and "yoga-kapha" in ids
        assert "diet-agni" not in ids and "life-dinacharya" in ids

        # Irregular agni is raised by the questionnaire (v01) as a digestive concern.
        plan = await recommend(db, *_plan_inputs([], ["vata"], {"questionnaire_concerns": ["digestive"]},
                                                 programme="general_wellness"))
        assert "diet-agni" in [i["catalogue_id"] for i in plan["items"]]


async def test_recommend_adds_the_vaidya_for_doctor_led_services_and_chronic_conditions():
    async with sessionmaker()() as db:
        for programme in ("medical", "womens_wellness"):
            plan = await recommend(db, *_plan_inputs(["general"], [], programme=programme))
            assert "doc-vaidya-consult" in [i["catalogue_id"] for i in plan["items"]], programme
        plan = await recommend(db, *_plan_inputs(["general"], [], programme="panchakarma"))
        assert "doc-panchakarma-assessment" in [i["catalogue_id"] for i in plan["items"]]
        plan = await recommend(db, *_plan_inputs(["general"], [], programme="general_wellness"))
        assert "doc-vaidya-consult" not in [i["catalogue_id"] for i in plan["items"]]
        plan = await recommend(db, *_plan_inputs(["general"], [], {"chronic_tags": ["diabetes"]},
                                                 programme="general_wellness"))
        consult = next(i for i in plan["items"] if i["catalogue_id"] == "doc-vaidya-consult")
        assert "long-term condition" in consult["reason"]


async def test_recommend_applies_the_safety_checks():
    async with sessionmaker()() as db:
        flags = {"allergy_tags": ["sesame_allergy"], "allergy_text": "sesame", "pregnancy": True}
        plan = await recommend(db, *_plan_inputs(["joint", "stress"], ["vata"], flags))
        ids = {i["catalogue_id"] for i in plan["items"]}
        excluded = {e["catalogue_id"] for e in plan["excluded"]}
        assert not ids & {"thr-abhyanga", "life-self-abhyanga", "thr-kati-basti", "thr-shirodhara"}
        assert excluded and excluded <= {"thr-abhyanga", "life-self-abhyanga", "thr-kati-basti", "thr-shirodhara",
                                         "thr-swedana"}
        assert {"pregnancy", "sesame_allergy"} <= set(plan["conditions"])


# ── Knowledge files ──────────────────────────────────────────────────────────
def test_knowledge_files_are_consistent():
    qn = questionnaire()
    assert {q["section"] for q in qn["questions"]} == set(qn["sections"]) == {"history", "prakriti", "vikriti"}
    assert {q.get("role") for q in qn["questions"]} >= {"medications", "allergies", "conditions"}
    items = {i["id"]: i for i in catalogue_seed()["items"]}
    assert all(i["kind"] in KINDS for i in items.values())
    # Herbal formulations are only ever added by a Vaidya.
    assert all(i.get("prescriber_only") for i in items.values() if i["kind"] == "formulation")
    r = rules()
    cfg = r["recommendation"]
    referenced = (list(cfg["diet_by_dosha"].values()) + list(cfg["yoga_by_dosha"].values()) + cfg["always_include"]
                  + [x for xs in cfg["programme_items"].values() for x in xs] + [cfg["chronic_condition_item"]])
    assert set(referenced) <= set(items)
    assert not set(referenced) & PRESCRIBER_ONLY
    assert set(r["programme_priority"]) == set(r["programmes"]) and r["default_programme"] in r["programmes"]
    assert set(r["escalation_medication"]) <= set(r["herb_drug_conflicts"])
    known = set(r["herb_drug_conflicts"]) | set(r["chronic_condition_tags"]) | set(r["allergy_tags"]) | {
        "pregnancy", "breastfeeding", "recent_surgery", "under_18"}
    for i in items.values():
        assert set(i.get("contraindications") or []) <= known, i["id"]
        assert set(i.get("interactions") or []) <= set(r["herb_drug_conflicts"]), i["id"]


# ── Logs ─────────────────────────────────────────────────────────────────────
def test_log_redaction():
    assert "98765" not in redact("OTP for +91 98765 43210 is 123456, email a@b.com")
    assert "a@b.com" not in redact("email a@b.com") and "123456" not in redact("code 123456")
    rec = logging.LogRecord("x", logging.INFO, __file__, 1, "client %s", ("9876543210",), None)
    RedactingFilter().filter(rec)
    assert "9876543210" not in rec.getMessage()
