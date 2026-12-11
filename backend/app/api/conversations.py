"""AI consultation endpoints. The clinic device calls them with an operator token; a patient consulting from home
(/my) calls the same endpoints with their own sign-in, and may only reach their own online consultations."""
import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import orchestrator
from app.api.common import get_or_404
from app.config import get_settings
from app.db import get_db
from app.models import Client, Conversation, Message, User, Visit
from app.schemas import ConversationCreateIn, MessageIn, ThreadMessageIn, ThreadOpenIn
from app.security import Caller, staff, staff_or_client
from app.services import dosha as dosha_svc
from app.services.state import load_state
from app.services.summary import group_plan

router = APIRouter(tags=["conversations"])


async def _conversation(db: AsyncSession, conversation_id: uuid.UUID, caller: Caller) -> Conversation:
    conv = await get_or_404(db, Conversation, conversation_id)
    if caller.client is not None:
        # A patient reaches only consultations they started themselves, never one on the clinic device.
        if conv.client_id != caller.client.id or (conv.context or {}).get("channel") != "online":
            raise HTTPException(404, "Conversation not found")
    return conv


@router.post("/conversations", status_code=201)
async def create_conversation(body: ConversationCreateIn, user: User = Depends(staff), db: AsyncSession = Depends(get_db)):
    # Consent to the AI consultation and to the transcript being kept is taken before the session starts.
    if not (body.consent_ai and body.consent_recording):
        raise HTTPException(400, "Consent to the AI consultation and to keeping the transcript is required before starting.")
    return await orchestrator.start_conversation(db, user, body.language)


@router.get("/conversations/{conversation_id}")
async def get_conversation(conversation_id: uuid.UUID, after_seq: int = 0, caller: Caller = Depends(staff_or_client),
                           db: AsyncSession = Depends(get_db)):
    await _conversation(db, conversation_id, caller)
    msgs = (await db.execute(select(Message).where(Message.conversation_id == conversation_id, Message.seq > after_seq)
                             .order_by(Message.seq))).scalars().all()
    return await orchestrator.turn_payload(db, conversation_id, list(msgs))


@router.post("/conversations/{conversation_id}/messages")
async def post_message(conversation_id: uuid.UUID, body: MessageIn, caller: Caller = Depends(staff_or_client),
                       db: AsyncSession = Depends(get_db)):
    await _conversation(db, conversation_id, caller)
    return await orchestrator.handle_user_message(db, conversation_id, body.text, body.client_message_id, caller.user)


@router.get("/conversations/{conversation_id}/history")
async def get_history(conversation_id: uuid.UUID, caller: Caller = Depends(staff_or_client),
                      db: AsyncSession = Depends(get_db)):
    """The verified patient's own past consultations and upcoming therapies (nothing before OTP verification)."""
    from app.services.history import client_history

    conv = await _conversation(db, conversation_id, caller)
    if conv.client_id is None:
        return {"visits": [], "upcoming": []}
    return await client_history(db, conv.client_id, exclude=conv.visit_id)


@router.get("/conversations/{conversation_id}/visits/{visit_id}/summary")
async def get_past_summary(conversation_id: uuid.UUID, visit_id: uuid.UUID, caller: Caller = Depends(staff_or_client),
                           db: AsyncSession = Depends(get_db)):
    """A past consultation's approved plan, only for the patient verified in this conversation."""
    from app.services.summary import build_summary

    conv = await _conversation(db, conversation_id, caller)
    visit = await db.get(Visit, visit_id)
    if visit is None or conv.client_id is None or visit.client_id != conv.client_id:
        raise HTTPException(404, "Visit not found")
    return await build_summary(db, visit)


@router.get("/conversations/{conversation_id}/results")
async def get_results(conversation_id: uuid.UUID, caller: Caller = Depends(staff_or_client),
                      db: AsyncSession = Depends(get_db)):
    """Results screen: the Prakriti/Vikriti profile and the plan (the draft only if clinic policy allows)."""
    await _conversation(db, conversation_id, caller)
    s = await load_state(db, conversation_id)
    if s.visit is None:
        raise HTTPException(404, "No visit yet")
    from app.knowledge import concern_label

    rx = s.prescription
    show_plan = rx is not None and (rx.status == "approved" or get_settings().client_sees_draft_plan)
    return {
        "visit_id": str(s.visit.id),
        "stage": s.stage,
        "channel": s.visit.channel,
        "dosha": dosha_svc.summary_out(s.analyses),
        "prakriti": s.assessment.prakriti if s.assessment else None,
        "concerns": [{"key": c, "label": concern_label(c)} for c in (s.visit.concerns or [])],
        "plan": ({"status": rx.status, "version": rx.version, "items": rx.items, "groups": group_plan(rx.items),
                  "warnings": (rx.safety or {}).get("warnings", []), "excluded": (rx.safety or {}).get("excluded", [])}
                 if show_plan else ({"status": rx.status, "hidden": True} if rx else None)),
        "disclaimer": "This is wellness guidance reviewed by a registered Ayurvedic practitioner, not a medical "
                      "diagnosis. In an emergency call 112.",
    }


# ── The verified patient's chats with the clinic ─────────────────────────────
async def _verified_client(db: AsyncSession, conversation_id: uuid.UUID, caller: Caller) -> Client:
    conv = await _conversation(db, conversation_id, caller)
    if conv.client_id is None:
        raise HTTPException(403, "Verify the patient's mobile number first.")
    return await db.get(Client, conv.client_id)


@router.get("/conversations/{conversation_id}/threads")
async def list_threads(conversation_id: uuid.UUID, caller: Caller = Depends(staff_or_client),
                       db: AsyncSession = Depends(get_db)):
    from app.services import threads as th

    conv = await _conversation(db, conversation_id, caller)
    if conv.client_id is None:
        return {"threads": []}
    return {"threads": await th.list_for_client(db, conv.client_id)}


@router.post("/conversations/{conversation_id}/threads")
async def open_thread(conversation_id: uuid.UUID, body: ThreadOpenIn, caller: Caller = Depends(staff_or_client),
                      db: AsyncSession = Depends(get_db)):
    from app.services import threads as th

    client = await _verified_client(db, conversation_id, caller)
    t = await th.get_or_create(db, client.id, body.visit_id)
    await db.commit()
    return await th.thread_out(db, t)


@router.get("/conversations/{conversation_id}/threads/{thread_id}")
async def read_thread(conversation_id: uuid.UUID, thread_id: uuid.UUID, after_seq: int = 0,
                      caller: Caller = Depends(staff_or_client), db: AsyncSession = Depends(get_db)):
    from app.services import threads as th

    client = await _verified_client(db, conversation_id, caller)
    t = await th.for_client(db, thread_id, client.id)
    msgs = await th.messages_after(db, t, after_seq)
    await th.mark_client_read(db, t)
    return {"thread": await th.thread_out(db, t), "messages": [th.message_out(m) for m in msgs]}


@router.post("/conversations/{conversation_id}/threads/{thread_id}/messages")
async def post_thread_message(conversation_id: uuid.UUID, thread_id: uuid.UUID, body: ThreadMessageIn,
                              caller: Caller = Depends(staff_or_client), db: AsyncSession = Depends(get_db)):
    from app.services import threads as th

    client = await _verified_client(db, conversation_id, caller)
    channel = "clinic device" if caller.user else "online consultation"
    return await th.client_post(db, thread_id, client, body.text, body.client_message_id, channel=channel)
