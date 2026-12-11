from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.knowledge import questionnaire
from app.models import CatalogueItem, SummaryShare, User, Visit
from app.schemas import CatalogueOut
from app.security import Caller, staff, staff_or_client
from app.services.summary import build_summary

router = APIRouter(tags=["catalogue"])
public = APIRouter(prefix="/public", tags=["public"])


@router.get("/catalogue", response_model=list[CatalogueOut])
async def list_catalogue(_: User = Depends(staff), db: AsyncSession = Depends(get_db)):
    return (await db.execute(select(CatalogueItem).where(CatalogueItem.active.is_(True)).order_by(CatalogueItem.kind, CatalogueItem.name))).scalars().all()


@router.get("/library")
async def herb_library(kind: str | None = None, _: Caller = Depends(staff_or_client), db: AsyncSession = Depends(get_db)):
    """The read-only herb and wellness library for staff and patients: what each formulation, diet, practice and
    therapy is for, and its cautions. Formulations are only ever given on a Vaidya's prescription; no doses here."""
    from app.knowledge import KIND_LABELS, KIND_ORDER

    stmt = select(CatalogueItem).where(CatalogueItem.active.is_(True), CatalogueItem.kind != "doctor_consult")
    if kind:
        stmt = stmt.where(CatalogueItem.kind == kind)
    items = (await db.execute(stmt.order_by(CatalogueItem.name))).scalars().all()
    groups = []
    for k in KIND_ORDER:
        part = [i for i in items if i.kind == k]
        if not part:
            continue
        groups.append({"kind": k, "label": KIND_LABELS[k], "items": [{
            "id": i.id, "name": i.name, "description": i.description, "doshas": list(i.doshas or []),
            "concerns": list(i.concerns or []), "cautions": list(i.contraindications or []),
            "interactions": list(i.interactions or []), "ingredients": list(i.ingredients or []),
            "prescriber_only": i.prescriber_only,
            "how_used": None if i.prescriber_only else i.usage,
            "note": "Only on a Vaidya's prescription." if i.prescriber_only else None,
        } for i in part]})
    return {"groups": groups,
            "disclaimer": "For information only. Do not start any herb or formulation without a registered Ayurvedic "
                          "practitioner, especially if you are pregnant, breastfeeding or taking medicines."}


@router.get("/knowledge/questionnaire")
async def get_questionnaire(_: User = Depends(staff)):
    return questionnaire()


@router.get("/knowledge/services")
async def get_services(_: User = Depends(staff)):
    """The clinic's consultation services each visit is filed under, with each one's follow-up name."""
    from app.services.visits import services

    return services()


@public.get("/summaries/{token}")
async def public_summary(token: str, db: AsyncSession = Depends(get_db)):
    """Token-gated, expiring, read-only summary for the patient (approved plans only)."""
    share = (await db.execute(select(SummaryShare).where(SummaryShare.token == token))).scalar_one_or_none()
    if share is None or share.expires_at < datetime.now(timezone.utc):
        raise HTTPException(404, "This link has expired or is invalid.")
    visit = await db.get(Visit, share.visit_id)
    return await build_summary(db, visit)
