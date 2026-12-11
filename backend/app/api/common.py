import uuid

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.knowledge import questionnaire
from app.models import AIAction, Analysis, Approval, Assessment, Client, Conversation, Consent, Escalation, Note, Prescription, User, Visit
from app.schemas import AnalysisOut, ApprovalOut, AssessmentOut, ClientOut, EscalationOut, PrescriptionOut, VisitOut
from app.services import dosha as dosha_svc


async def get_or_404(db: AsyncSession, model, id_):
    obj = await db.get(model, id_)
    if obj is None:
        raise HTTPException(404, f"{model.__name__} not found")
    return obj


async def audit(db: AsyncSession, user: User, action: str, visit_id: uuid.UUID | None, inputs: dict, result: dict,
                reason: str, status: str = "ok") -> None:
    """Staff actions through REST are logged in the same audit table as AI actions."""
    db.add(AIAction(visit_id=visit_id, action=action, actor="staff", inputs=jsonable_encoder(inputs),
                    result=jsonable_encoder(result), reason=f"{reason} (by {user.role} {user.full_name})", status=status))


async def _people(db: AsyncSession, ids: list) -> dict[str, str]:
    out = {}
    for i in {i for i in ids if i}:
        u = await db.get(User, i)
        if u:
            out[str(i)] = u.full_name
    return out


async def _ot(db: AsyncSession, visit: Visit) -> list[dict]:
    from app.services import ot

    return await ot.visit_appointments(db, visit)


def answers_by_section(answers: dict) -> list[dict]:
    """The questionnaire answers grouped as History, Prakriti, Vikriti, with question text and option labels."""
    qn = questionnaire()
    out = []
    for key, sec in qn.get("sections", {}).items():
        rows = []
        for q in qn["questions"]:
            if q.get("section") != key or q["id"] not in answers:
                continue
            val = answers[q["id"]]
            label = next((o["label"] for o in q.get("options", []) if o["value"] == val), val)
            rows.append({"id": q["id"], "question": q["text"], "value": val, "answer": label})
        out.append({"key": key, "label": sec["label"], "answers": rows})
    return out


async def visit_detail(db: AsyncSession, visit: Visit, include_actions: bool = True) -> dict:
    vid = visit.id
    client = await db.get(Client, visit.client_id)
    assessment = (await db.execute(select(Assessment).where(Assessment.visit_id == vid))).scalar_one_or_none()
    analyses = (await db.execute(select(Analysis).where(Analysis.visit_id == vid).order_by(Analysis.created_at))).scalars().all()
    rx = (await db.execute(select(Prescription).where(Prescription.visit_id == vid))).scalar_one_or_none()
    approvals = (await db.execute(select(Approval).where(Approval.visit_id == vid).order_by(Approval.created_at))).scalars().all()
    conv = (await db.execute(select(Conversation).where(Conversation.visit_id == vid).order_by(Conversation.created_at.desc()).limit(1))).scalar_one_or_none()
    esc_q = select(Escalation).where(Escalation.visit_id == vid)
    if conv is not None:
        from sqlalchemy import or_
        esc_q = select(Escalation).where(or_(Escalation.visit_id == vid, Escalation.conversation_id == conv.id))
    escalations = (await db.execute(esc_q.order_by(Escalation.created_at))).scalars().all()
    out = {
        "visit": VisitOut.model_validate(visit).model_dump(mode="json"),
        "client": ClientOut.model_validate(client).model_dump(mode="json"),
        "assessment": AssessmentOut.model_validate(assessment).model_dump(mode="json") if assessment else None,
        "answers_by_section": answers_by_section(assessment.answers if assessment else {}),
        "analyses": [AnalysisOut.model_validate(a).model_dump(mode="json") for a in analyses],
        "dosha": dosha_svc.summary_out(list(analyses)),
        "prescription": PrescriptionOut.model_validate(rx).model_dump(mode="json") if rx else None,
        "approvals": [ApprovalOut.model_validate(a).model_dump(mode="json") for a in approvals],
        "escalations": [EscalationOut.model_validate(e).model_dump(mode="json") for e in escalations],
        "conversation_id": str(conv.id) if conv else None,
        "ot_bookings": await _ot(db, visit),
        "people": await _people(db, [a.doctor_id for a in approvals] + [e.assigned_doctor_id for e in escalations]),
        "notes": [{"id": str(n.id), "author_type": n.author_type, "text": n.text, "tags": list(n.tags or []),
                   "created_at": n.created_at.isoformat()}
                  for n in (await db.execute(select(Note).where(Note.visit_id == vid).order_by(Note.created_at))).scalars()],
        "conversation_mode": conv.mode if conv else None,
        "consents": [{"purpose": c.purpose, "notice_version": c.notice_version, "channel": c.channel,
                      "granted_at": c.granted_at.isoformat(), "withdrawn_at": c.withdrawn_at.isoformat() if c.withdrawn_at else None}
                     for c in (await db.execute(select(Consent).where(Consent.client_id == visit.client_id)
                                                .order_by(Consent.granted_at))).scalars()],
    }
    if include_actions:
        conds = [AIAction.visit_id == vid]
        if conv is not None:
            from sqlalchemy import or_
            actions = (await db.execute(select(AIAction).where(or_(AIAction.visit_id == vid, AIAction.conversation_id == conv.id))
                                        .order_by(AIAction.created_at))).scalars().all()
        else:
            actions = (await db.execute(select(AIAction).where(*conds).order_by(AIAction.created_at))).scalars().all()
        out["actions"] = [{"id": str(a.id), "action": a.action, "actor": a.actor, "status": a.status, "stage": a.stage,
                           "reason": a.reason, "inputs": a.inputs, "result": a.result,
                           "created_at": a.created_at.isoformat()} for a in actions]
    return out
