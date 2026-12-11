"""Consent records (DPDP Act): what a patient agreed to, against which version of the privacy notice, and when.

A consent is recorded per purpose. Withdrawing ends it (withdrawn_at) but keeps the row as the record. Consent for
"consultation" is required to start a consultation; "recording" (keeping the transcript for quality and the doctor's
review) and "marketing" are optional.
"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import Consent
from app.services import DomainError

PURPOSES = {
    "consultation": "Use my health information for this AI-assisted consultation and review by a registered Ayurvedic practitioner.",
    "recording": "Keep the conversation transcript in my record for my care and for quality review.",
    "marketing": "Send me wellness tips and clinic offers by SMS or WhatsApp.",
}
REQUIRED = {"consultation"}


def notice() -> dict:
    """The privacy notice summary shown before consent (the full text is the clinic's published notice)."""
    return {
        "version": get_settings().privacy_notice_version,
        "purposes": [{"key": k, "text": v, "required": k in REQUIRED} for k, v in PURPOSES.items()],
        "summary": ("We collect your name, mobile number, date of birth, gender and the health information you share, to "
                    "give you an Ayurvedic wellness consultation. An AI assistant asks the questions and drafts a plan; a "
                    "registered Ayurvedic practitioner reviews and approves it. Your data is stored securely, used only for "
                    "your care, and never sold. You can see your record and withdraw consent at any time from 'My "
                    "consultations'. To ask us to correct or erase your data, contact the clinic."),
    }


async def active(db: AsyncSession, client_id: uuid.UUID) -> list[Consent]:
    return list((await db.execute(select(Consent).where(Consent.client_id == client_id, Consent.withdrawn_at.is_(None))
                                  .order_by(Consent.granted_at))).scalars())


async def has(db: AsyncSession, client_id: uuid.UUID, purpose: str) -> bool:
    return any(c.purpose == purpose for c in await active(db, client_id))


async def record(db: AsyncSession, client_id: uuid.UUID, purposes: list[str], channel: str,
                 conversation_id: uuid.UUID | None = None) -> list[Consent]:
    """Grant each purpose not already active (idempotent)."""
    unknown = [p for p in purposes if p not in PURPOSES]
    if unknown:
        raise DomainError("unknown_purpose", f"Unknown consent purpose: {', '.join(unknown)}.", 422)
    have = {c.purpose for c in await active(db, client_id)}
    version = get_settings().privacy_notice_version
    out = []
    for p in dict.fromkeys(purposes):
        if p in have:
            continue
        c = Consent(client_id=client_id, purpose=p, notice_version=version, channel=channel,
                    conversation_id=conversation_id, granted_at=datetime.now(timezone.utc))
        db.add(c)
        out.append(c)
    await db.flush()
    return out


async def withdraw(db: AsyncSession, client_id: uuid.UUID, purpose: str) -> int:
    rows = [c for c in await active(db, client_id) if c.purpose == purpose]
    now = datetime.now(timezone.utc)
    for c in rows:
        c.withdrawn_at = now
    await db.flush()
    return len(rows)


def consent_out(c: Consent) -> dict:
    return {"purpose": c.purpose, "text": PURPOSES.get(c.purpose), "notice_version": c.notice_version,
            "channel": c.channel, "granted_at": c.granted_at.isoformat(),
            "withdrawn_at": c.withdrawn_at.isoformat() if c.withdrawn_at else None}
