"""Prakriti and Vikriti worked out in code (app/services/dosha.py): types, confidence, aggravation and agni."""
import uuid
from datetime import date

import pytest

from app.ai.agents import explain_analysis
from app.config import get_settings
from app.db import sessionmaker
from app.knowledge import DOSHAS, questionnaire
from app.models import Analysis, Assessment, Client, Visit
from app.services import DomainError
from app.services import dosha

PRAKRITI_IDS = [q["id"] for q in questionnaire()["questions"] if q["section"] == "prakriti"]
VIKRITI_IDS = [q["id"] for q in questionnaire()["questions"] if q["section"] == "vikriti"]
_BY_ID = {q["id"]: q for q in questionnaire()["questions"]}
_LETTER = {"v": "vata", "p": "pitta", "k": "kapha"}


def option_for(qid: str, d: str) -> str:
    """The value of the option of question `qid` that scores dosha `d`."""
    return next(o["value"] for o in _BY_ID[qid]["options"] if o.get(d))


def pk(picks: str) -> dict:
    """Prakriti answers from a string such as 'vvvvvvppppkk': one letter per question, in order (- skips one)."""
    return {qid: option_for(qid, _LETTER[c]) for qid, c in zip(PRAKRITI_IDS, picks) if c != "-"}


def normal_vikriti() -> dict:
    """Every Vikriti question answered with its first ("normal") option."""
    return {qid: _BY_ID[qid]["options"][0]["value"] for qid in VIKRITI_IDS}


def analysis(kind: str, **result) -> Analysis:
    return Analysis(kind=kind, engine=dosha.ENGINE, result=result)


def test_the_questionnaire_has_what_scoring_relies_on():
    assert len(PRAKRITI_IDS) == 12
    for qid in PRAKRITI_IDS:  # every Prakriti option scores exactly one dosha, and each dosha has one option
        opts = _BY_ID[qid]["options"]
        assert sorted(d for o in opts for d in DOSHAS if o.get(d)) == sorted(DOSHAS), qid
    agni = {o.get("agni") for o in _BY_ID["v01"]["options"]}
    assert agni == set(dosha.AGNI_LABELS)


# ── Prakriti ─────────────────────────────────────────────────────────────────
def test_single_dosha_prakriti():
    p = dosha.prakriti(pk("v" * 12))
    assert p["type"] == "vata" and p["type_label"] == "Vata" and p["dominant"] == ["vata"]
    assert p["percent"] == {"vata": 100, "pitta": 0, "kapha": 0}
    assert p["scores"] == {"vata": 12, "pitta": 0, "kapha": 0}
    assert (p["answered"], p["total"], p["confidence"]) == (12, 12, 1.0)

    p = dosha.prakriti(pk("kkkkkkkppppv"))  # 58 / 33 / 8: a clear lead is a single type
    assert p["type"] == "kapha" and p["percent"] == {"vata": 8, "pitta": 33, "kapha": 58}
    assert p["confidence"] == 1.0


def test_dual_prakriti_when_the_top_two_are_within_ten_points():
    p = dosha.prakriti(pk("vvvvvvpppppk"))  # 50 / 42 / 8
    assert p["type"] == "vata-pitta" and p["type_label"] == "Vata-Pitta" and p["dominant"] == ["vata", "pitta"]
    assert p["confidence"] == 1.0

    p = dosha.prakriti(pk("ppppp kkkk vvv".replace(" ", "")))  # pitta 42, kapha 33, vata 25: pitta leads
    assert p["type"] == "pitta-kapha" and p["type_label"] == "Pitta-Kapha"


def test_a_near_tie_is_a_dual_type_in_a_fixed_order():
    # An exact tie at the top can't be split, so it is a dual type, named in Vata-Pitta-Kapha order.
    p = dosha.prakriti(pk("vvvvvpppppkk"))  # 42 / 42 / 17
    assert p["type"] == "vata-pitta" and p["dominant"] == ["vata", "pitta"]
    p = dosha.prakriti(pk("kkkkkpppppvv"))  # the same tie, answered the other way round
    assert p["type"] == "pitta-kapha"
    # Eleven points between the top two is no longer a near tie: a single type.
    p = dosha.prakriti(pk("vvvvvvvpppkk"))  # 58 / 25 / 17
    assert p["type"] == "vata"


def test_tridoshic_when_all_three_are_within_ten_points():
    p = dosha.prakriti(pk("vvvvppppkkkk"))
    assert p["type"] == "tridoshic" and p["type_label"] == "Tridoshic (Vata-Pitta-Kapha)"
    assert p["dominant"] == ["vata", "pitta", "kapha"] and p["confidence"] == 1.0


def test_skipped_answers_lower_confidence_but_not_the_type():
    p = dosha.prakriti(pk("vvvvvv------"))  # half the Prakriti questions unanswered
    assert p["type"] == "vata" and (p["answered"], p["total"]) == (6, 12)
    assert p["confidence"] == 0.5
    assert dosha.prakriti(pk("vvvvvvvvv---"))["confidence"] == 0.75
    # An answer that isn't one of the question's options counts as skipped.
    assert dosha.prakriti({**pk("v" * 11), "p12": "made-up"})["answered"] == 11


def test_no_answers_means_no_type():
    p = dosha.prakriti({})
    assert p["type"] is None and p["type_label"] is None and p["dominant"] == []
    assert p["percent"] == {"vata": 0, "pitta": 0, "kapha": 0} and p["confidence"] == 0.0


def test_type_label():
    assert dosha.type_label(None) is None
    assert dosha.type_label("vata-kapha") == "Vata-Kapha"
    assert dosha.type_label("pitta") == "Pitta"


# ── Vikriti ──────────────────────────────────────────────────────────────────
def test_no_dosha_is_aggravated_when_everything_is_normal():
    v = dosha.vikriti(normal_vikriti())
    assert v["aggravated"] == [] and v["aggravated_label"] == "none clearly aggravated"
    assert v["signs"] == {"vata": 0, "pitta": 0, "kapha": 0}
    assert v["agni"] == "sama" and v["agni_label"] == "balanced (sama agni)"
    assert v["confidence"] == 1.0


def test_a_dosha_needs_two_signs_to_count_as_aggravated():
    one = {**normal_vikriti(), "v02": "constipated"}  # one Vata sign
    assert dosha.vikriti(one)["aggravated"] == []
    two = {**one, "v03": "restless"}
    v = dosha.vikriti(two)
    assert v["aggravated"] == ["vata"] and v["aggravated_label"] == "Vata" and v["signs"]["vata"] == 2
    assert v["level"]["vata"] == round(100 * 2 / 8)  # 8 questions have a Vata option


def test_several_aggravated_doshas_are_ordered_by_signs():
    answers = {**normal_vikriti(), "v02": "loose", "v04": "irritable",  # 2 Pitta
               "v03": "oversleeping", "v05": "heavy", "v08": "gaining"}  # 3 Kapha
    v = dosha.vikriti(answers)
    assert v["aggravated"] == ["kapha", "pitta"] and v["aggravated_label"] == "Kapha, Pitta"
    tie = {**normal_vikriti(), "v02": "loose", "v04": "irritable", "v03": "restless", "v05": "wired"}
    assert dosha.vikriti(tie)["aggravated"] == ["vata", "pitta"]  # a tie keeps Vata-Pitta-Kapha order


@pytest.mark.parametrize("value,agni,label", [
    ("comfortable", "sama", "balanced (sama agni)"),
    ("gassy", "vishama", "irregular (vishama agni)"),
    ("acidic", "tikshna", "sharp (tikshna agni)"),
    ("sluggish", "manda", "slow (manda agni)"),
])
def test_agni_comes_from_the_digestion_question(value, agni, label):
    v = dosha.vikriti({**normal_vikriti(), "v01": value})
    assert (v["agni"], v["agni_label"]) == (agni, label)


def test_unanswered_vikriti_lowers_confidence_and_leaves_agni_unknown():
    v = dosha.vikriti({"v02": "regular", "v03": "well", "v04": "calm", "v05": "good"})  # 4 of the 8 scored questions
    assert v["agni"] is None and v["agni_label"] is None
    assert v["confidence"] == 0.5
    # v09 (how long) isn't scored, so leaving it out doesn't lower confidence.
    assert dosha.vikriti({k: x for k, x in normal_vikriti().items() if k != "v09"})["confidence"] == 1.0


# ── Focus and summary ────────────────────────────────────────────────────────
def test_focus_is_the_aggravated_doshas_else_the_prakriti():
    pk_vp = analysis("prakriti", type="vata-pitta", dominant=["vata", "pitta"])
    assert dosha.focus_doshas([pk_vp, analysis("vikriti", aggravated=["kapha"])]) == ["kapha"]
    assert dosha.focus_doshas([pk_vp, analysis("vikriti", aggravated=[])]) == ["vata", "pitta"]
    tri = analysis("prakriti", type="tridoshic", dominant=["vata", "pitta", "kapha"])
    assert dosha.focus_doshas([tri]) == ["vata", "pitta"]  # at most two
    assert dosha.focus_doshas([]) == []
    # The latest result of a kind wins (a re-run replaces the earlier one).
    old = analysis("vikriti", aggravated=["vata"])
    assert dosha.focus_doshas([pk_vp, old, analysis("vikriti", aggravated=["pitta"])]) == ["pitta"]


def test_summary_out_shape():
    assert dosha.summary_out([]) is None
    p = {**dosha.prakriti(pk("vvvvvvpppppk")), "low_confidence": False}
    v = {**dosha.vikriti({**normal_vikriti(), "v01": "gassy", "v02": "constipated"}), "low_confidence": False}
    out = dosha.summary_out([analysis("prakriti", **p), analysis("vikriti", **v)])
    assert set(out) == {"prakriti", "vikriti"}
    assert set(out["prakriti"]) == {"type", "type_label", "percent", "dominant", "low_confidence"}
    assert set(out["vikriti"]) == {"aggravated", "aggravated_label", "level", "agni", "agni_label", "low_confidence"}
    assert out["prakriti"]["type"] == "vata-pitta" and out["vikriti"]["aggravated"] == ["vata"]
    assert out["vikriti"]["agni"] == "vishama"
    assert set(dosha.summary_out([analysis("prakriti", **p)])) == {"prakriti"}


def test_section_complete():
    assert dosha.section_complete(pk("v" * 12), "prakriti")
    assert not dosha.section_complete(pk("v" * 11), "prakriti")
    assert dosha.section_complete(normal_vikriti(), "vikriti")


def test_results_in_plain_words_come_from_code():
    data = {"prakriti": {**dosha.prakriti(pk("vvvvvvpppppk")), "low_confidence": False},
            "vikriti": {**dosha.vikriti({**normal_vikriti(), "v01": "gassy", "v02": "constipated"}),
                        "low_confidence": False}}
    text = explain_analysis(data)
    assert "Vata-Pitta Prakriti (Vata 50%, Pitta 42%, Kapha 8%)" in text
    assert "Right now Vata seems to be out of balance." in text
    assert "irregular (vishama agni)" in text and "not a diagnosis" in text
    assert "skipped or close" not in text
    data["prakriti"]["low_confidence"] = True
    data["vikriti"] = {**dosha.vikriti(normal_vikriti()), "low_confidence": False}
    text = explain_analysis(data)
    assert "no dosha looks clearly out of balance" in text and "the Vaidya will look at this carefully" in text


# ── Stored results ───────────────────────────────────────────────────────────
async def _visit_with(db, answers: dict, completed: bool = True) -> tuple[Visit, Assessment]:
    c = Client(mobile="+919" + str(uuid.uuid4().int)[:9], full_name="Dosha Test", dob=date(1990, 1, 1), gender="male")
    db.add(c)
    await db.flush()
    v = Visit(client_id=c.id, programme="general_wellness", session_number=1, concerns=["general"])
    db.add(v)
    await db.flush()
    a = Assessment(visit_id=v.id, answers=answers, skipped={}, flags={}, completed=completed)
    db.add(a)
    await db.flush()
    return v, a


async def test_run_assessment_stores_both_results():
    async with sessionmaker()() as db:
        answers = {**pk("vvvvvvpppppk"), **normal_vikriti(), "v01": "gassy", "v02": "constipated"}
        visit, a = await _visit_with(db, answers)
        out = await dosha.run_assessment(db, visit, a)
        assert out["engine"] == "rules-v1"
        assert out["prakriti"]["type"] == "vata-pitta" and out["prakriti"]["low_confidence"] is False
        assert out["vikriti"]["aggravated"] == ["vata"] and out["vikriti"]["low_confidence"] is False
        assert a.prakriti == "vata-pitta"
        from sqlalchemy import select

        rows = (await db.execute(select(Analysis).where(Analysis.visit_id == visit.id))).scalars().all()
        assert sorted(r.kind for r in rows) == ["prakriti", "vikriti"]
        assert all(r.engine == "rules-v1" for r in rows)
        assert {r.kind: r.result["type"] if r.kind == "prakriti" else r.result["aggravated"] for r in rows} == {
            "prakriti": "vata-pitta", "vikriti": ["vata"]}
        # Running it again on the same answers adds nothing; changed answers add a newer result that wins
        await dosha.run_assessment(db, visit, a)
        assert len((await db.execute(select(Analysis).where(Analysis.visit_id == visit.id))).scalars().all()) == 2
        a.answers = {**a.answers, **pk("ppppppppppvv")}
        out = await dosha.run_assessment(db, visit, a)
        rows = (await db.execute(select(Analysis).where(Analysis.visit_id == visit.id)
                                 .order_by(Analysis.created_at))).scalars().all()
        assert len(rows) == 4 and dosha.latest(rows, "prakriti").result["type"] == out["prakriti"]["type"] == a.prakriti
        await db.rollback()


async def test_low_confidence_is_flagged_below_the_setting(monkeypatch):
    async with sessionmaker()() as db:
        # Half the Prakriti answers missing (e.g. reused from an older questionnaire): flagged, not handed over.
        visit, a = await _visit_with(db, {**pk("vvvvvv------"), **normal_vikriti()})
        out = await dosha.run_assessment(db, visit, a)
        assert get_settings().dosha_min_confidence == 0.6
        assert out["prakriti"]["confidence"] == 0.5 and out["prakriti"]["low_confidence"] is True
        assert out["vikriti"]["low_confidence"] is False
        await db.rollback()

    monkeypatch.setattr(get_settings(), "dosha_min_confidence", 0.8)
    async with sessionmaker()() as db:
        visit, a = await _visit_with(db, {**pk("vvvvvvvvv---"), **normal_vikriti()})  # 0.75
        out = await dosha.run_assessment(db, visit, a)
        assert out["prakriti"]["low_confidence"] is True
        await db.rollback()


async def test_run_assessment_needs_a_finished_questionnaire():
    async with sessionmaker()() as db:
        visit, a = await _visit_with(db, pk("v" * 12), completed=False)
        with pytest.raises(DomainError) as e:
            await dosha.run_assessment(db, visit, a)
        assert e.value.code == "assessment_incomplete"
        with pytest.raises(DomainError):
            await dosha.run_assessment(db, visit, None)
        await db.rollback()
