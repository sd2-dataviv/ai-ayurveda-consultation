"""A patient on their own phone: register or sign in with mobile + OTP, consult the AI from home, see their plans and
Prakriti, manage consent, and chat with the clinic.

Everything here is scoped to the signed-in patient; another patient's consultation or chat answers 404.
"""
import uuid
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import orchestrator
from app.config import get_settings
from app.db import get_db
from app.models import Analysis, Client, Conversation, Visit
from app.schemas import (
    ClientAuthStartIn,
    ClientAuthVerifyIn,
    ClientRegisterIn,
    ClientRegisterVerifyIn,
    ConsentChangeIn,
    ConsultationStartIn,
    ThreadMessageIn,
    ThreadOpenIn,
)
from app.security import create_client_token, current_client
from app.services import DomainError
from app.services import consents as consent_svc
from app.services import threads as th
from app.services.clients import find_or_import, get_by_mobile, mask_mobile, normalise_mobile
from app.services.history import client_history
from app.services.otp import send_otp, verify_otp

router = APIRouter(tags=["client portal"])

WRONG_CODE = "That code is wrong or has expired. Please try again or ask for a new one."


@router.post("/client-auth/start")
async def start(body: ClientAuthStartIn, db: AsyncSession = Depends(get_db)):
    """Send a code if the number belongs to a patient. The answer is the same either way, so it can't be used to find
    out who is a patient of the clinic."""
    mobile = normalise_mobile(body.mobile)
    client = await get_by_mobile(db, mobile)
    await send_otp(db, mobile, deliver=client is not None)  # same rate limit either way
    await db.commit()
    return {"sent": True, "mock": get_settings().otp_mode == "mock",
            "message": "If this number is registered with the clinic, we've sent it a 6-digit code."}


@router.post("/client-auth/verify")
async def verify(body: ClientAuthVerifyIn, db: AsyncSession = Depends(get_db)):
    mobile = normalise_mobile(body.mobile)
    client = await get_by_mobile(db, mobile)
    if client is None:
        raise HTTPException(400, WRONG_CODE)
    try:
        ok = await verify_otp(db, mobile, body.code)
    except DomainError as e:
        await db.commit()  # keep the attempt count
        raise HTTPException(e.status if e.status != 410 else 400, e.message)
    await db.commit()
    if not ok:
        raise HTTPException(400, WRONG_CODE)
    return {"access_token": create_client_token(client), "client": _me(client)}


# ── Registering online ───────────────────────────────────────────────────────
@router.get("/consent-notice")
async def consent_notice():
    """The privacy notice and consent purposes shown before registering or consulting (public)."""
    return consent_svc.notice()


def _check_register(body: ClientRegisterIn) -> str:
    if not get_settings().online_consultations_enabled:
        raise HTTPException(403, "Online consultations are not available. Please visit the clinic.")
    if not body.consent_consultation:
        raise HTTPException(400, "Please agree to the consultation consent to register.")
    today = date.today()
    if body.dob >= today or body.dob.year < 1900:
        raise HTTPException(422, "Please enter a valid date of birth.")
    return normalise_mobile(body.mobile)


@router.post("/client-auth/register")
async def register(body: ClientRegisterIn, db: AsyncSession = Depends(get_db)):
    """Start registering: always sends a code to the number, so the answer never shows whether it is already a
    patient's. The details are sent again with the code to /client-auth/register/verify."""
    mobile = _check_register(body)
    await send_otp(db, mobile)
    await db.commit()
    return {"sent": True, "mock": get_settings().otp_mode == "mock",
            "message": "We've sent a 6-digit code to your mobile. Enter it to finish."}


@router.post("/client-auth/register/verify")
async def register_verify(body: ClientRegisterVerifyIn, db: AsyncSession = Depends(get_db)):
    """Finish registering: check the code, create the patient (or sign in an existing one, whose record is kept as it
    is) and record their consent against the current privacy notice."""
    mobile = _check_register(body)
    try:
        ok = await verify_otp(db, mobile, body.code)
    except DomainError as e:
        await db.commit()
        raise HTTPException(e.status if e.status != 410 else 400, e.message)
    if not ok:
        await db.commit()
        raise HTTPException(400, WRONG_CODE)
    client, _ = await find_or_import(db, mobile, body.full_name, body.dob, body.gender, source="self")
    purposes = ["consultation"] + (["recording"] if body.consent_recording else []) + \
        (["marketing"] if body.consent_marketing else [])
    await consent_svc.record(db, client.id, purposes, "online")
    await db.commit()
    return {"access_token": create_client_token(client), "client": _me(client)}


def _me(c: Client) -> dict:
    return {"id": str(c.id), "full_name": c.full_name, "first_name": c.full_name.split()[0], "mobile": mask_mobile(c.mobile)}


@router.get("/me")
async def me(client: Client = Depends(current_client), db: AsyncSession = Depends(get_db)):
    return {**_me(client), "unread": await th.unread_for_client(db, client.id),
            "prakriti": await _latest_prakriti(db, client.id),
            "consents": [consent_svc.consent_out(c) for c in await consent_svc.active(db, client.id)],
            "online_consultations": get_settings().online_consultations_enabled}


async def _latest_prakriti(db: AsyncSession, client_id: uuid.UUID) -> dict | None:
    """The patient's most recent Prakriti (constitution) result, from any consultation."""
    row = (await db.execute(select(Analysis, Visit).join(Visit, Visit.id == Analysis.visit_id)
                            .where(Visit.client_id == client_id, Analysis.kind == "prakriti")
                            .order_by(Analysis.created_at.desc()).limit(1))).first()
    if row is None:
        return None
    a, v = row
    return {"type": a.result.get("type"), "type_label": a.result.get("type_label"), "percent": a.result.get("percent"),
            "date": v.created_at.date().isoformat(), "visit_id": str(v.id)}


# ── Consulting from home ─────────────────────────────────────────────────────
@router.get("/me/consultations")
async def consultations(client: Client = Depends(current_client), db: AsyncSession = Depends(get_db)):
    """The patient's own online consultations (newest first), to resume one that is still open."""
    from app.services.state import load_state

    convs = (await db.execute(select(Conversation).where(Conversation.client_id == client.id,
                                                         Conversation.context["channel"].astext == "online")
                              .order_by(Conversation.created_at.desc()).limit(20))).scalars().all()
    out = []
    for c in convs:
        s = await load_state(db, c.id)
        out.append({"id": str(c.id), "started_at": c.created_at.isoformat(), "stage": s.stage, "mode": c.mode,
                    "visit_id": str(c.visit_id) if c.visit_id else None,
                    "open": c.mode != "closed" and s.stage not in ("done",)})
    return {"consultations": out}


@router.post("/me/consultations", status_code=201)
async def start_consultation(body: ConsultationStartIn, client: Client = Depends(current_client),
                             db: AsyncSession = Depends(get_db)):
    """Start an AI consultation on the patient's own device. They are already verified, so it opens at their concern."""
    if not get_settings().online_consultations_enabled:
        raise HTTPException(403, "Online consultations are not available. Please visit the clinic.")
    if not body.consent_consultation:
        raise HTTPException(400, "Please agree to the consultation consent to start.")
    return await orchestrator.start_patient_conversation(db, client, body.language, body.consent_recording)


# ── Consent (DPDP) ───────────────────────────────────────────────────────────
@router.get("/me/consents")
async def my_consents(client: Client = Depends(current_client), db: AsyncSession = Depends(get_db)):
    from app.models import Consent

    rows = (await db.execute(select(Consent).where(Consent.client_id == client.id)
                             .order_by(Consent.granted_at.desc()))).scalars().all()
    return {"notice": consent_svc.notice(), "consents": [consent_svc.consent_out(c) for c in rows]}


@router.post("/me/consents")
async def grant_consents(body: ConsentChangeIn, client: Client = Depends(current_client), db: AsyncSession = Depends(get_db)):
    await consent_svc.record(db, client.id, list(body.purposes), "online")
    await db.commit()
    return await my_consents(client, db)


@router.post("/me/consents/withdraw")
async def withdraw_consents(body: ConsentChangeIn, client: Client = Depends(current_client),
                            db: AsyncSession = Depends(get_db)):
    """Withdraw consent. Records the clinic must keep by law stay; nothing new is collected for that purpose."""
    for p in body.purposes:
        await consent_svc.withdraw(db, client.id, p)
    await db.commit()
    return await my_consents(client, db)


@router.get("/me/history")
async def history(client: Client = Depends(current_client), db: AsyncSession = Depends(get_db)):
    return await client_history(db, client.id)


@router.get("/me/visits/{visit_id}/summary")
async def summary(visit_id: uuid.UUID, client: Client = Depends(current_client), db: AsyncSession = Depends(get_db)):
    from app.services.summary import build_summary

    visit = await db.get(Visit, visit_id)
    if visit is None or visit.client_id != client.id:
        raise HTTPException(404, "Consultation not found")
    return await build_summary(db, visit)


@router.get("/me/threads")
async def threads(client: Client = Depends(current_client), db: AsyncSession = Depends(get_db)):
    return {"threads": await th.list_for_client(db, client.id)}


@router.post("/me/threads")
async def open_thread(body: ThreadOpenIn, client: Client = Depends(current_client), db: AsyncSession = Depends(get_db)):
    t = await th.get_or_create(db, client.id, body.visit_id)
    await db.commit()
    return await th.thread_out(db, t)


@router.get("/me/threads/{thread_id}")
async def read_thread(thread_id: uuid.UUID, after_seq: int = 0, client: Client = Depends(current_client),
                      db: AsyncSession = Depends(get_db)):
    t = await th.for_client(db, thread_id, client.id)
    msgs = await th.messages_after(db, t, after_seq)
    await th.mark_client_read(db, t)
    return {"thread": await th.thread_out(db, t), "messages": [th.message_out(m) for m in msgs]}


@router.post("/me/threads/{thread_id}/messages")
async def post(thread_id: uuid.UUID, body: ThreadMessageIn, client: Client = Depends(current_client),
               db: AsyncSession = Depends(get_db)):
    return await th.client_post(db, thread_id, client, body.text, body.client_message_id, channel="phone")
