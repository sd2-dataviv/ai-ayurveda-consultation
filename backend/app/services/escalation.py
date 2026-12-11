"""Escalation rules — enforced in code, not left to the AI model.

`evaluate()` is pure: given the current state it returns every trigger that applies. Red-flag symptoms (chest pain,
breathlessness, stroke signs, suicidal thoughts…) raise an URGENT escalation and the patient is shown fixed emergency
guidance at once (EMERGENCY_MESSAGE), never LLM text.
`check_and_escalate()` raises an Escalation for any trigger not already raised in this conversation/visit,
and switches the conversation to handed_over so the AI can no longer act.
"""
import re
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.knowledge import rules
from app.models import Assessment, Client, Conversation, Escalation, Prescription, Visit
from app.services.clients import age_of

TRIGGER_TEXT = {
    "emergency_red_flag": "The patient described a red-flag symptom that may need emergency care.",
    "under_18": "The patient is under 18.",
    "pregnancy": "The patient is pregnant or trying to conceive.",
    "breastfeeding": "The patient is breast-feeding.",
    "medication_conflict": "The patient takes medicines that can interact with Ayurvedic herbs or therapies.",
    "user_requested": "The patient asked to speak to a person.",
    "doctor_rejected": "The doctor rejected the draft plan.",
    "ai_requested": "The AI requested a doctor.",
    "staff_requested": "Clinic staff requested a doctor.",
    "medical_concern": "The patient described a medical problem that needs a doctor.",
}
URGENT = {"emergency_red_flag"}

EMERGENCY_MESSAGE = ("What you've described can be serious and needs urgent medical care. Please call 112 or go to the "
                     "nearest hospital emergency department now. Don't wait for this consultation. I've also alerted the "
                     "clinic's doctor.")
CRISIS_MESSAGE = ("I'm really sorry you're feeling this way, and I'm glad you told me. Please call Tele MANAS on 14416 "
                  "(free, 24 hours) or 112 right now, or ask someone near you to stay with you. You don't have to go "
                  "through this alone. I've also alerted the clinic's doctor.")


@dataclass
class Trigger:
    code: str
    details: str


_HUMAN_RE = re.compile(
    r"\b(talk|speak|chat|connect|transfer|put)\b[\w\s,]{0,20}?\b(doctor|dr|vaidya|vaidyar|human|person|someone|somebody|staff|nurse)\b"
    r"|\b(need|want|get)\b[\w\s]{0,12}?\b(a|the|real)\s+(doctor|vaidya|human|person)\b"
)


def detect_human_request(text: str) -> bool:
    t = re.sub(r"\s+", " ", (text or "").lower())
    return any(p in t for p in rules()["human_request_phrases"]) or bool(_HUMAN_RE.search(t))


_CRISIS_RE = re.compile(
    r"\b(suicid\w*|kill(?:ing)? myself|end (?:my|it all|my life)|take my (?:own )?life|self[- ]?harm\w*|hurt(?:ing)? myself"
    r"|don'?t want to (?:live|be alive)|no reason to live|better off dead)\b")
_RED_FLAG_RE = re.compile(
    r"\b(chest (?:pain|tightness|pressure)|pain in (?:my|the) chest|heart attack|(?:difficulty|trouble|struggling) breathing"
    r"|can'?t breathe|cannot breathe|short(?:ness)? of breath|breathless\w*|faint(?:ed|ing)?|passed out|unconscious|collapsed?"
    r"|blood in (?:my |the )?(?:stool|urine|vomit|cough|sputum)|vomit(?:ing|ed)? blood|cough(?:ing|ed)? (?:up )?blood|black stools?"
    r"|slurred speech|face (?:is )?droop\w*|sudden (?:weakness|numbness|confusion|vision loss)|seizure|convulsion\w*"
    r"|high fever|fever (?:of |above )?10[3-9]|severe (?:abdominal|stomach|belly|head) ?(?:pain|ache)|worst headache"
    r"|overdose\w*|poison(?:ed|ing)?|swallowed (?:something|poison)"
    r"|(?:having|had|getting|signs of|symptoms of|think (?:it'?s|i'?m having)) (?:a |another )?(?:mini[- ])?stroke(?! of)"
    r"|stroke (?:symptoms|signs))\b")
_MEDICAL_RE = re.compile(
    r"\b(burn(?:s|t|ed|ing)?|bleed(?:s|ing)?|wound|infect(?:ion|ed)?|pus|oozing|swollen|swelling|fever|jaundice"
    r"|blister(?:s|ed|ing)?|severe pain|allergic reaction|anaphyla\w*|fracture\w*|broken bone|lump|unexplained weight loss"
    r"|losing weight without trying|blood sugar (?:is )?(?:very )?(?:high|low))\b")


def detect_red_flag(text: str) -> tuple[str, str] | None:
    """(kind, matched words) for an emergency in the patient's words: kind is crisis (self-harm) or emergency."""
    t = re.sub(r"\s+", " ", (text or "").lower())
    m = _CRISIS_RE.search(t)
    if m:
        return "crisis", m.group(0)
    m = _RED_FLAG_RE.search(t)
    if m:
        return "emergency", m.group(0)
    return None


def emergency_message(details: str | None) -> str:
    """The fixed guidance for an emergency escalation (crisis wording when the details say so)."""
    return CRISIS_MESSAGE if (details or "").startswith("Crisis") else EMERGENCY_MESSAGE


def detect_medical_concern(text: str, ignore: str = "") -> str | None:
    """Injury or urgent symptoms in the client's words. `ignore` holds the current question's options, so answering
    'Burns easily, rarely tans' to the sun question isn't mistaken for an injury."""
    m = _MEDICAL_RE.search((text or "").lower())
    if not m:
        return None
    if m.group(0)[:4] in (ignore or "").lower():
        return None
    return m.group(0)


def evaluate(client: Client | None, assessment: Assessment | None, user_text: str | None = None,
             medical_ignore: str = "") -> list[Trigger]:
    out: list[Trigger] = []
    red = detect_red_flag(user_text) if user_text else None
    if red:
        kind, words = red
        out.append(Trigger("emergency_red_flag", f"{'Crisis' if kind == 'crisis' else 'Emergency'}: patient said "
                                                 f"'{words}': " + user_text[:200]))
    if user_text and detect_human_request(user_text):
        out.append(Trigger("user_requested", "Patient asked: " + user_text[:200]))
    if user_text and not red:
        word = detect_medical_concern(user_text, medical_ignore)
        if word:
            out.append(Trigger("medical_concern", f"Patient mentioned '{word}': " + user_text[:200]))
    if client is not None:
        age = age_of(client)
        if age is not None and age < 18:
            out.append(Trigger("under_18", f"Age {age}."))
    if assessment is not None:
        f = assessment.flags or {}
        if f.get("pregnancy"):
            out.append(Trigger("pregnancy", "Answered pregnant or trying to conceive."))
        if f.get("breastfeeding"):
            out.append(Trigger("breastfeeding", "Answered breast-feeding."))
        conflict = [t for t in f.get("medication_tags", []) if t in rules()["escalation_medication"]]
        if conflict:
            said = "; ".join(x for x in (f.get("medication_text"), f.get("conditions_text")) if x)[:200]
            out.append(Trigger("medication_conflict", f"Medicines ({', '.join(conflict)})"
                               + (f": {said}." if said else ".")))
        if f.get("unexplained_weight_loss"):
            out.append(Trigger("medical_concern", "Answered: losing weight without trying."))
    return out


async def already_raised(db: AsyncSession, conversation: Conversation | None, visit: Visit | None) -> set[str]:
    conds = []
    if conversation is not None:
        conds.append(Escalation.conversation_id == conversation.id)
    if visit is not None:
        conds.append(Escalation.visit_id == visit.id)
    if not conds:
        return set()
    rows = (await db.execute(select(Escalation.trigger).where(or_(*conds)))).scalars().all()
    return set(rows)


async def escalate(db: AsyncSession, conversation: Conversation | None, visit: Visit | None, code: str,
                   details: str) -> Escalation:
    esc = Escalation(conversation_id=conversation.id if conversation else None,
                     visit_id=visit.id if visit else None, trigger=code, details=details[:1000], status="open",
                     priority="urgent" if code in URGENT else "normal")
    db.add(esc)
    if conversation is not None and conversation.mode == "ai":
        conversation.mode = "handed_over"
    if visit is not None and visit.status in ("in_progress", "awaiting_approval"):
        visit.status = "escalated"
    await db.flush()
    return esc


async def open_escalations(db: AsyncSession, conversation: Conversation | None, visit: Visit | None) -> list[Escalation]:
    conds = []
    if conversation is not None:
        conds.append(Escalation.conversation_id == conversation.id)
    if visit is not None:
        conds.append(Escalation.visit_id == visit.id)
    if not conds:
        return []
    return list((await db.execute(select(Escalation).where(Escalation.status != "resolved", or_(*conds)))).scalars())


async def check_and_escalate(db: AsyncSession, conversation: Conversation | None, visit: Visit | None,
                             client: Client | None, assessment: Assessment | None,
                             user_text: str | None = None, medical_ignore: str = "") -> list[Escalation]:
    if conversation is None and visit is not None:
        conversation = (await db.execute(select(Conversation).where(Conversation.visit_id == visit.id)
                                         .order_by(Conversation.created_at.desc()).limit(1))).scalar_one_or_none()
    raised = await already_raised(db, conversation, visit)
    new = []
    for trig in evaluate(client, assessment, user_text, medical_ignore):
        # A patient can ask for a person, or describe an emergency, more than once; other triggers are raised once.
        if trig.code in raised and trig.code not in ("user_requested", "emergency_red_flag"):
            continue
        if trig.code == "user_requested" and conversation is not None and conversation.mode != "ai":
            continue
        if trig.code == "emergency_red_flag" and conversation is not None and conversation.mode != "ai" \
                and trig.code in raised:
            continue
        new.append(await escalate(db, conversation, visit, trig.code, trig.details))
        raised.add(trig.code)
    return new


async def resolve(db: AsyncSession, esc: Escalation, conversation: Conversation | None, visit: Visit | None,
                  hand_back_to_ai: bool) -> None:
    esc.status = "resolved"
    esc.resolved_at = datetime.now(timezone.utc)
    # Only match on ids that exist: `visit_id == None` would compile to IS NULL and pick up other clients' cases.
    conds = []
    if conversation is not None:
        conds.append(Escalation.conversation_id == conversation.id)
    if visit is not None:
        conds.append(Escalation.visit_id == visit.id)
    open_left = []
    if conds:
        open_left = (
            await db.execute(select(Escalation).where(Escalation.status != "resolved", Escalation.id != esc.id, or_(*conds)))
        ).scalars().all()
    if not hand_back_to_ai and conversation is not None and visit is None:
        conversation.mode = "closed"  # nothing left for anyone to act on
    if hand_back_to_ai and not open_left:
        if conversation is not None and conversation.mode == "handed_over":
            conversation.mode = "ai"
        if visit is not None and visit.status == "escalated":
            rx = (await db.execute(select(Prescription).where(Prescription.visit_id == visit.id))).scalar_one_or_none()
            visit.status = {"pending_approval": "awaiting_approval", "approved": "approved"}.get(
                rx.status if rx else "", "in_progress")
    await db.flush()
