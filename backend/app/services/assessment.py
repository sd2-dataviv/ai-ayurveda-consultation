"""Intake questionnaire (health history, Prakriti, Vikriti): conversational questions, skip logic and safety flags."""
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.knowledge import mentions, question_by_role, questionnaire, rules
from app.models import Assessment, Client, Visit
from app.services import DomainError

NONE_WORDS = {"none", "no", "nothing", "nil", "na", "n/a", "not really", "nope", "no medicines", "no allergies", "no conditions",
              "none of these", "nothing like that", "no medicine"}
# Replies that are not an answer to a free-text question (an apology, a pause, a question back).
NOT_ANSWERS = {"sorry", "ok", "okay", "hmm", "hm", "what", "huh", "pardon", "wait", "one sec", "hold on", "yes",
               "no idea", "sorry what", "what do you mean", "i don't know", "dont know", "don't know", "not sure"}


def applicable(q: dict, client: Client) -> bool:
    cond = q.get("applies_if")
    if not cond:
        return True
    if "gender_in" in cond:
        return client.gender in cond["gender_in"]
    return True


def applicable_questions(client: Client) -> list[dict]:
    return [q for q in questionnaire()["questions"] if applicable(q, client)]


def next_question(assessment: Assessment | None, client: Client) -> dict | None:
    answers = assessment.answers if assessment else {}
    for q in applicable_questions(client):
        if q["id"] not in answers:
            return q
    return None


def progress(assessment: Assessment | None, client: Client) -> tuple[int, int]:
    qs = applicable_questions(client)
    answers = assessment.answers if assessment else {}
    return sum(1 for q in qs if q["id"] in answers), len(qs)


def parse_answer(q: dict, text: str) -> str | None:
    """Map a free-text reply to an option value (choice) or a cleaned string (text)."""
    t = (text or "").strip()
    if not t:
        return None
    if q["type"] == "text":
        low = t.lower().strip(" .!?")
        if low in NONE_WORDS:
            return "none"
        if low in NOT_ANSWERS or t.endswith("?"):
            return None
        return t[:300]
    low = t.lower().strip(" .!")
    opts = q["options"]
    m = re.fullmatch(r"(?:option\s*)?(\d)", low)
    if m and 1 <= int(m.group(1)) <= len(opts):
        return opts[int(m.group(1)) - 1]["value"]
    for o in opts:
        if low == o["value"].lower() or low == o["label"].lower():
            return o["value"]
    # label contained in the reply, longest label first
    for o in sorted(opts, key=lambda o: -len(o["label"])):
        if o["label"].lower() in low:
            return o["value"]
    # loose keyword overlap
    best, best_score = None, 0
    words = set(re.findall(r"[a-z0-9]+", low))
    for o in opts:
        ow = set(re.findall(r"[a-z0-9]+", o["label"].lower())) - {"a", "the", "or", "on", "of", "i", "my", "and", "to"}
        score = len(words & ow)
        if score > best_score:
            best, best_score = o["value"], score
    return best if best_score >= 1 else None


def tags_in(text: str, table: dict[str, list[str]]) -> list[str]:
    """Tags whose keywords start a word in the text ("bp" matches "BP tablet" but not "cbp")."""
    t = (text or "").lower()
    if not t or t in NONE_WORDS:
        return []
    return [tag for tag, words in table.items() if mentions(t, words)]


def _answer_for(answers: dict, role: str) -> str:
    q = question_by_role(role)
    return str(answers.get(q["id"]) or "") if q else ""


def derive(answers: dict) -> dict:
    """Safety flags from the answers: pregnancy, breast-feeding, medicine groups, chronic conditions, allergies, and the
    concerns the questionnaire raised."""
    qs = {q["id"]: q for q in questionnaire()["questions"]}
    concerns: set[str] = set()
    flags: dict = {}
    for qid, value in answers.items():
        q = qs.get(qid)
        if not q or q["type"] != "choice":
            continue
        opt = next((o for o in q["options"] if o["value"] == value), None)
        if not opt:
            continue
        if opt.get("concern"):
            concerns.add(opt["concern"])
        if opt.get("flag"):
            flags[opt["flag"]] = True

    r = rules()
    meds = _answer_for(answers, "medications")
    conditions = _answer_for(answers, "conditions")
    # Medicines are often named with the condition ("diabetes, on metformin"), so look for them in both answers.
    med_tags = list(dict.fromkeys(tags_in(meds, r["herb_drug_conflicts"]) + tags_in(conditions, r["herb_drug_conflicts"])))
    if med_tags:
        flags["medication_tags"] = med_tags
    if meds and meds.lower() != "none":
        flags["medication_text"] = meds[:300]
    chronic = tags_in(conditions, r["chronic_condition_tags"])
    if chronic:
        flags["chronic_tags"] = chronic
    if conditions and conditions.lower() != "none":
        flags["conditions_text"] = conditions[:300]
    allergies = _answer_for(answers, "allergies")
    allergy_tags = tags_in(allergies, r["allergy_tags"])
    if allergy_tags:
        flags["allergy_tags"] = allergy_tags
    if allergies and allergies.lower() != "none":
        flags["allergy_text"] = allergies.lower()[:300]
    if concerns:
        flags["questionnaire_concerns"] = sorted(concerns)
    return flags


def current_section(assessment: Assessment | None, client: Client) -> str | None:
    q = next_question(assessment, client)
    return q.get("section") if q else None


def section_progress(assessment: Assessment | None, client: Client) -> list[dict]:
    """[{key, label, done, total}] for the screen's History, Prakriti, Vikriti progress."""
    answers = assessment.answers if assessment else {}
    out = []
    for key, sec in questionnaire().get("sections", {}).items():
        qs = [q for q in applicable_questions(client) if q.get("section") == key]
        out.append({"key": key, "label": sec["label"], "done": sum(1 for q in qs if q["id"] in answers), "total": len(qs)})
    return out


def section_intro(q: dict | None, assessment: Assessment | None) -> str | None:
    """The short introduction to say before the first question of a section."""
    if not q or not q.get("section"):
        return None
    answers = assessment.answers if assessment else {}
    same = [x for x in questionnaire()["questions"] if x.get("section") == q["section"]]
    if any(x["id"] in answers for x in same):
        return None
    return (questionnaire().get("sections", {}).get(q["section"]) or {}).get("intro")


async def get_or_create(db: AsyncSession, visit: Visit, client: Client) -> Assessment:
    a = (await db.execute(select(Assessment).where(Assessment.visit_id == visit.id))).scalar_one_or_none()
    if a:
        return a
    a = Assessment(visit_id=visit.id, answers={}, skipped={})
    # Reuse stable answers from a recent previous assessment ("skips ones already answered").
    window = datetime.now(timezone.utc) - timedelta(days=get_settings().assessment_reuse_days)
    prev = (
        await db.execute(
            select(Assessment)
            .join(Visit, Visit.id == Assessment.visit_id)
            .where(Visit.client_id == client.id, Visit.id != visit.id, Assessment.completed.is_(True),
                   Assessment.updated_at > window)
            .order_by(Assessment.updated_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if prev:
        stable = {q["id"] for q in questionnaire()["questions"] if q.get("stable")}
        a.answers = {k: v for k, v in prev.answers.items() if k in stable}
        a.skipped = {k: "reused_from_previous_visit" for k in a.answers}
    for q in questionnaire()["questions"]:
        if not applicable(q, client):
            a.skipped[q["id"]] = "not_applicable"
    _recompute(a, client)
    db.add(a)
    await db.flush()
    return a


def _recompute(a: Assessment, client: Client) -> None:
    a.flags = derive(a.answers)
    a.completed = next_question(a, client) is None


async def save_answers(db: AsyncSession, visit: Visit, client: Client, answers: dict[str, str]) -> Assessment:
    qs = {q["id"]: q for q in questionnaire()["questions"]}
    a = await get_or_create(db, visit, client)
    merged = dict(a.answers)
    for qid, value in answers.items():
        q = qs.get(qid)
        if q is None:
            raise DomainError("unknown_question", f"Unknown question id {qid}.", 422)
        if not applicable(q, client):
            continue
        value = str(value).strip()
        if q["type"] == "choice" and value not in {o["value"] for o in q["options"]}:
            parsed = parse_answer(q, value)
            if parsed is None:
                raise DomainError("invalid_answer", f"'{value}' is not a valid answer for {qid}.", 422)
            value = parsed
        if q["type"] == "text":
            value = parse_answer(q, value) or "none"
        merged[qid] = value
    a.answers = merged  # reassign so JSONB change is tracked
    _recompute(a, client)
    await db.flush()
    return a
