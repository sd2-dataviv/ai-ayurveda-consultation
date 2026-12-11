"""Catalogue-only recommendations and safety checks (contraindications, allergies, herb–drug interactions).

The AI drafts from diet, lifestyle, yoga, therapies and consultations only. Items marked prescriber_only (herbal
formulations and doctor-supervised procedures) are never proposed by the AI: a doctor adds them in review.
"""
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.knowledge import ADVICE_KINDS, concern_label, rules
from app.models import Analysis, Assessment, CatalogueItem, Client, Visit
from app.services import dosha as dosha_svc
from app.services.clients import age_of

INTERACTION_LABELS = {
    "anticoagulant": "blood thinners", "antidiabetic": "diabetes medicines", "antihypertensive": "blood pressure medicines",
    "thyroid_medicine": "thyroid medicines", "immunosuppressant": "immunosuppressants or steroids", "sedative": "sedatives or antidepressants",
    "lithium": "lithium",
}


def client_conditions(client: Client, assessment: Assessment | None) -> set[str]:
    tags: set[str] = set()
    age = age_of(client)
    if age is not None and age < 18:
        tags.add("under_18")
    if assessment:
        f = assessment.flags or {}
        for flag in ("pregnancy", "breastfeeding", "recent_surgery"):
            if f.get(flag):
                tags.add(flag)
        tags.update(f.get("medication_tags", []))
        tags.update(f.get("chronic_tags", []))
        tags.update(f.get("allergy_tags", []))
    return tags


def safety_check(items: list[dict], catalogue: dict[str, CatalogueItem], conditions: set[str],
                 allergy_text: str | None) -> tuple[list[dict], list[dict], list[str]]:
    """Return (kept, excluded, warnings). Each excluded entry carries the reason."""
    kept, excluded, warnings = [], [], []
    allergy_text = (allergy_text or "").lower()
    for it in items:
        cat = catalogue[it["catalogue_id"]]
        hits = sorted(set(cat.contraindications or []) & conditions)
        interacts = sorted(set(cat.interactions or []) & conditions)
        ingredient_hits = [ing for ing in (cat.ingredients or [])
                           if allergy_text and allergy_text != "none" and ing.lower().split()[0] in allergy_text]
        if hits or interacts or ingredient_hits:
            reason = []
            if hits:
                reason.append("not suitable with " + ", ".join(h.replace("_", " ") for h in hits))
            if interacts:
                reason.append("may interact with " + ", ".join(INTERACTION_LABELS.get(i, i) for i in interacts))
            if ingredient_hits:
                reason.append("allergy to " + ", ".join(sorted(set(ingredient_hits))))
            excluded.append({"catalogue_id": cat.id, "name": cat.name, "reason": "; ".join(reason)})
        else:
            kept.append(it)
    kinds = {catalogue[i["catalogue_id"]].kind for i in kept}
    if "therapy" in kinds:
        warnings.append("Therapies are done by trained therapists; tell them about any discomfort straight away.")
    if "formulation" in kinds:
        warnings.append("Take herbal formulations only as prescribed, and tell every doctor you see that you take them.")
    if conditions & set(INTERACTION_LABELS):
        warnings.append("You take regular medicines: don't stop or change them without your prescribing doctor.")
    return kept, excluded, warnings


async def load_catalogue(db: AsyncSession) -> dict[str, CatalogueItem]:
    rows = (await db.execute(select(CatalogueItem).where(CatalogueItem.active.is_(True)))).scalars().all()
    return {r.id: r for r in rows}


def plan_item(item: CatalogueItem, concern: str | None, why: str) -> dict:
    return {"catalogue_id": item.id, "kind": item.kind, "name": item.name,
            "sessions": None if item.kind in ADVICE_KINDS or item.kind == "formulation" else item.default_sessions,
            "instructions": item.usage or None, "concern": concern, "reason": why}


async def recommend(db: AsyncSession, visit: Visit, client: Client, assessment: Assessment | None,
                    analyses: list[Analysis]) -> dict:
    cfg = rules()["recommendation"]
    catalogue = {k: v for k, v in (await load_catalogue(db)).items() if not v.prescriber_only}
    focus = dosha_svc.focus_doshas(analyses)
    raised = list(visit.concerns or [])
    if assessment:
        raised += [c for c in (assessment.flags or {}).get("questionnaire_concerns", []) if c not in raised]
    ranked = raised or ["general"]
    candidates: list[dict] = []
    chosen: set[str] = set()

    def add(item: CatalogueItem | None, concern: str | None, why: str) -> bool:
        if item is None or item.id in chosen:
            return False
        chosen.add(item.id)
        candidates.append(plan_item(item, concern, why))
        return True

    def balances(item: CatalogueItem) -> bool:
        return not item.doshas or not focus or bool(set(item.doshas) & set(focus))

    lead = focus[0] if focus else None
    lead_label = dosha_svc.DOSHA_LABELS.get(lead or "", "")
    # 1. Diet for the leading dosha, plus digestion habits when digestion is a concern.
    if lead:
        add(catalogue.get(cfg["diet_by_dosha"].get(lead, "")), None, f"Balances {lead_label}, which is leading right now.")
    if "digestive" in ranked or "weight" in ranked:
        add(catalogue.get("diet-agni"), "digestive", "Supports your digestion (agni).")
    # 2. Daily routine and lifestyle by concern.
    for iid in cfg["always_include"]:
        add(catalogue.get(iid), None, "A steady daily routine supports every part of the plan.")
    n_life = 0
    for concern in ranked:
        for item in sorted((i for i in catalogue.values() if i.kind == "lifestyle" and concern in i.concerns and balances(i)),
                           key=lambda i: (len(i.concerns), i.id)):
            if n_life >= cfg["max_lifestyle"]:
                break
            if add(item, concern, f"Helps with your {concern_label(concern)}."):
                n_life += 1
                break
    # 3. Yoga for the leading dosha; a digestion set too if relevant.
    if lead:
        add(catalogue.get(cfg["yoga_by_dosha"].get(lead, "")), None, f"Practice suited to calming {lead_label}.")
    if "digestive" in ranked:
        add(catalogue.get("yoga-digestive"), "digestive", "Postures that ease digestion.")
    # 4. Therapies matching the concerns and doshas.
    n_thr = 0
    for concern in ranked:
        if n_thr >= cfg["max_therapies"]:
            break
        options = sorted((i for i in catalogue.values() if i.kind == "therapy" and concern in i.concerns and balances(i)),
                         key=lambda i: (len(i.concerns), i.price_inr, i.id))
        for item in options:
            if add(item, concern, f"A clinic therapy for your {concern_label(concern)}" + (f", balancing {lead_label}." if lead else ".")):
                n_thr += 1
                break
    # 5. Consultations: doctor-led services and chronic conditions see the Vaidya in person.
    from app.services.visits import canonical, programme_label

    for iid in cfg.get("programme_items", {}).get(canonical(visit.programme), []):
        add(catalogue.get(iid), None, f"Part of the {programme_label(visit.programme)} service.")
    if assessment and (assessment.flags or {}).get("chronic_tags"):
        add(catalogue.get(cfg["chronic_condition_item"]), None,
            "You have a long-term condition, so the Vaidya should see you in person.")

    conditions = client_conditions(client, assessment)
    allergy_text = (assessment.flags or {}).get("allergy_text") if assessment else None
    kept, excluded, warnings = safety_check(candidates, catalogue, conditions, allergy_text)
    return {"items": kept, "excluded": excluded, "warnings": warnings, "focus_doshas": focus,
            "prakriti": assessment.prakriti if assessment else None, "conditions": sorted(conditions),
            "ranked_concerns": ranked}
