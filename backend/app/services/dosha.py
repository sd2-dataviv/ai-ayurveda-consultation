"""Prakriti and Vikriti, worked out in code from the questionnaire (never by the LLM).

- Prakriti (constitution): the share of Vata, Pitta and Kapha across the lifelong-trait questions, and its type
  (single, dual such as vata-pitta, or tridoshic).
- Vikriti (current state): how many recent signs point to each dosha being aggravated, plus the state of agni
  (digestive fire) from the digestion question.

Results are stored as Analysis rows (kind prakriti / vikriti, engine rules-v1). They are an aid for the Vaidya, who
confirms or corrects them; a low-confidence result is flagged for the doctor, not handed over.
"""
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.knowledge import DOSHAS, questionnaire
from app.models import Analysis, Assessment, Visit
from app.services import DomainError

ENGINE = "rules-v1"
DUAL_MARGIN = 10  # percentage points: second dosha this close to the first makes a dual type
TRIDOSHIC_SPREAD = 10  # all three within this many points: tridoshic
AGGRAVATED_MIN = 2  # this many recent signs before a dosha counts as aggravated

DOSHA_LABELS = {"vata": "Vata", "pitta": "Pitta", "kapha": "Kapha"}
AGNI_LABELS = {
    "sama": "balanced (sama agni)",
    "vishama": "irregular (vishama agni)",
    "tikshna": "sharp (tikshna agni)",
    "manda": "slow (manda agni)",
}


def _section(section: str) -> list[dict]:
    return [q for q in questionnaire()["questions"] if q.get("section") == section]


def _option(q: dict, value: str | None) -> dict | None:
    return next((o for o in q.get("options", []) if o["value"] == value), None)


def type_label(ptype: str | None) -> str | None:
    if not ptype:
        return None
    if ptype == "tridoshic":
        return "Tridoshic (Vata-Pitta-Kapha)"
    return "-".join(DOSHA_LABELS.get(d, d) for d in ptype.split("-"))


def prakriti(answers: dict) -> dict:
    qs = _section("prakriti")
    scores = {d: 0 for d in DOSHAS}
    answered = 0
    for q in qs:
        opt = _option(q, answers.get(q["id"]))
        if not opt:
            continue
        answered += 1
        for d in DOSHAS:
            scores[d] += int(opt.get(d, 0))
    total = sum(scores.values())
    percent = {d: round(100 * scores[d] / total) if total else 0 for d in DOSHAS}
    ranked = sorted(DOSHAS, key=lambda d: (-percent[d], DOSHAS.index(d)))
    first, second, third = ranked
    if not total:
        ptype, dominant = None, []
    elif percent[first] - percent[third] <= TRIDOSHIC_SPREAD:
        ptype, dominant = "tridoshic", list(ranked)
    elif percent[first] - percent[second] <= DUAL_MARGIN:
        ptype, dominant = f"{first}-{second}", [first, second]
    else:
        ptype, dominant = first, [first]
    completeness = answered / len(qs) if qs else 0.0
    margin = percent[first] - percent[second] if total else 0
    # A near-tie between the top two (without being a clear dual type) is less certain.
    certainty = 1.0 if ptype in ("tridoshic", None) or margin >= 5 or len(dominant) == 2 else 0.8
    return {"scores": scores, "percent": percent, "type": ptype, "type_label": type_label(ptype), "dominant": dominant,
            "answered": answered, "total": len(qs), "confidence": round(completeness * certainty, 2)}


def vikriti(answers: dict) -> dict:
    qs = _section("vikriti")
    signs = {d: 0 for d in DOSHAS}
    agni = None
    answered = 0
    possible = {d: 0 for d in DOSHAS}
    for q in qs:
        for d in DOSHAS:
            if any(o.get(d) for o in q.get("options", [])):
                possible[d] += 1
        opt = _option(q, answers.get(q["id"]))
        if not opt:
            continue
        answered += 1
        for d in DOSHAS:
            signs[d] += int(opt.get(d, 0))
        if opt.get("agni"):
            agni = opt["agni"]
    level = {d: round(100 * signs[d] / possible[d]) if possible[d] else 0 for d in DOSHAS}
    aggravated = sorted([d for d in DOSHAS if signs[d] >= AGGRAVATED_MIN], key=lambda d: (-signs[d], DOSHAS.index(d)))
    scored = [q for q in qs if any(any(o.get(d) for d in DOSHAS) for o in q.get("options", []))]
    completeness = (sum(1 for q in scored if q["id"] in answers) / len(scored)) if scored else 0.0
    return {"signs": signs, "level": level, "aggravated": aggravated,
            "aggravated_label": ", ".join(DOSHA_LABELS[d] for d in aggravated) or "none clearly aggravated",
            "agni": agni, "agni_label": AGNI_LABELS.get(agni or "", None),
            "answered": answered, "total": len(qs), "confidence": round(completeness, 2)}


def section_complete(answers: dict, section: str) -> bool:
    return all(q["id"] in answers for q in _section(section))


def latest(analyses: list[Analysis], kind: str) -> Analysis | None:
    found = [a for a in analyses if a.kind == kind]
    return found[-1] if found else None


def focus_doshas(analyses: list[Analysis]) -> list[str]:
    """The doshas a plan should balance first: aggravated ones (Vikriti), else the dominant Prakriti."""
    vk = latest(analyses, "vikriti")
    if vk and vk.result.get("aggravated"):
        return list(vk.result["aggravated"])
    pk = latest(analyses, "prakriti")
    return list(pk.result.get("dominant") or [])[:2] if pk else []


async def run_assessment(db: AsyncSession, visit: Visit, assessment: Assessment | None) -> dict:
    """Store this visit's Prakriti and Vikriti. Runs once the questionnaire is complete."""
    if assessment is None or not assessment.completed:
        raise DomainError("assessment_incomplete", "Finish the questionnaire first.")
    p, v = prakriti(assessment.answers), vikriti(assessment.answers)
    floor = get_settings().dosha_min_confidence
    p["low_confidence"] = p["confidence"] < floor
    v["low_confidence"] = v["confidence"] < floor
    # Running it again on the same answers changes nothing (no duplicate rows); changed answers add a newer result.
    rows = list((await db.execute(select(Analysis).where(Analysis.visit_id == visit.id, Analysis.engine == ENGINE)
                                  .order_by(Analysis.created_at)))
                .scalars())
    lp, lv = latest(rows, "prakriti"), latest(rows, "vikriti")
    if lp and lv and lp.result == p and lv.result == v:
        assessment.prakriti = p["type"]
        return {"prakriti": p, "vikriti": v, "engine": ENGINE}
    db.add_all([
        Analysis(visit_id=visit.id, kind="prakriti", engine=ENGINE, result=p, confidence=p["confidence"]),
        Analysis(visit_id=visit.id, kind="vikriti", engine=ENGINE, result=v, confidence=v["confidence"]),
    ])
    assessment.prakriti = p["type"]
    await db.flush()
    return {"prakriti": p, "vikriti": v, "engine": ENGINE}


def summary_out(analyses: list[Analysis]) -> dict | None:
    """The dosha results in the shape screens and summaries use."""
    pk, vk = latest(analyses, "prakriti"), latest(analyses, "vikriti")
    if not pk and not vk:
        return None
    out: dict = {}
    if pk:
        out["prakriti"] = {k: pk.result.get(k) for k in ("type", "type_label", "percent", "dominant", "low_confidence")}
    if vk:
        out["vikriti"] = {k: vk.result.get(k) for k in ("aggravated", "aggravated_label", "level", "agni", "agni_label",
                                                        "low_confidence")}
    return out
