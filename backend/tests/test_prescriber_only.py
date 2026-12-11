"""Herbal formulations (and doctor-supervised procedures) are prescriber-only: the AI and automations never put them in
a plan, other staff can't either, and a registered Vaidya can, with their own instructions."""
import pytest
from sqlalchemy import select

from app.ai.tools import ActionLayer
from app.db import sessionmaker
from app.knowledge import catalogue_seed
from app.models import AIAction, Prescription
from tests.conftest import Session, patient_token

PRESCRIBER_ONLY = {i["id"] for i in catalogue_seed()["items"] if i.get("prescriber_only")}
FORMULATIONS = {i["id"] for i in catalogue_seed()["items"] if i["kind"] == "formulation"}


def full_answers(**over: str) -> dict:
    """Every question answered (options by number): no safety flags, a Vata Prakriti, nothing aggravated."""
    answers = {"h01": "No", "h02": "none", "h03": "none", "h04": "none", "h05": "No"}
    answers |= {f"p{i:02d}": "1" for i in range(1, 13)} | {f"v{i:02d}": "1" for i in range(1, 10)}
    return answers | over


async def _staff_visit(client, operator, concern="Bloating and acidity after meals", mobile="98222 33344", **over) -> str:
    """A consultation run by staff over REST (no AI): patient, visit, questionnaire, doshas."""
    r = await client.post("/api/clients", json={"mobile": mobile, "full_name": "Meera Pillai", "dob": "1985-06-15",
                                                "gender": "female"}, headers=operator)
    assert r.status_code == 201, r.text
    v = await client.post(f"/api/clients/{r.json()['id']}/visits", json={"concern_text": concern}, headers=operator)
    assert v.status_code == 201, v.text
    vid = v.json()["id"]
    r = await client.put(f"/api/visits/{vid}/assessment", json={"answers": full_answers(**over)}, headers=operator)
    assert r.status_code == 200 and r.json()["completed"] is True
    assert (await client.post(f"/api/visits/{vid}/dosha", headers=operator)).status_code == 200
    return vid


@pytest.mark.parametrize("concern,overrides", [
    ("I have bloating and acidity after meals", {"v01": "Acidity, burning or loose stools", "v02": "Loose or more frequent"}),
    ("My knees are stiff and I have lower back pain", {"v06": "Stiffness, cracking or dryness", "v02": "Constipated, hard or dry"}),
    ("I've been very stressed and can't sleep well", {"v03": "Hard to fall or stay asleep", "v04": "Anxious or restless"}),
    ("I'd like a general wellness check and to know my prakriti", {}),
    ("I want a panchakarma detox", {"v05": "Heavy and lethargic", "v08": "Gaining weight"}),
])
async def test_ai_draft_never_includes_prescriber_only_items(client, operator, concern, overrides):
    s = Session(client, operator)
    await s.start()
    await s.consult(concern, overrides)
    assert s.ui["stage"] == "approval", s.last()
    assert "only they can do that" in " ".join(m["content"] for m in s.transcript[-3:])
    async with sessionmaker()() as db:
        rx = (await db.execute(select(Prescription))).scalar_one()
        ids = {i["catalogue_id"] for i in rx.items}
        assert ids and not ids & PRESCRIBER_ONLY
        assert {i["kind"] for i in rx.items} <= {"diet", "lifestyle", "yoga", "therapy", "doctor_consult"}
        rec = (await db.execute(select(AIAction).where(AIAction.action == "get_recommendations"))).scalar_one()
        assert rec.actor == "automation" and rec.status == "ok"
        assert not {i["catalogue_id"] for i in rec.result["data"]["items"]} & PRESCRIBER_ONLY
        draft = (await db.execute(select(AIAction).where(AIAction.action == "draft_prescription"))).scalar_one()
        assert draft.actor == "automation" and draft.status == "ok"


async def test_draft_action_refuses_prescriber_only_items(client, operator):
    """Even if the model (or an automation) asks for a formulation, the action layer refuses it."""
    s = Session(client, operator)
    await s.start()
    await s.identify()
    for part in ("Asha Menon", "12-05-1990", "female"):
        await s.say(part)
    await s.say("I have bloating and acidity after meals")
    while s.ui["question"]["id"] != "v09":
        q = s.ui["question"]
        await s.say("none" if q["type"] == "text" else s.ui["quick_replies"][0])
    # Staff finish the last answer and work out the doshas over REST, so the visit waits at the drafting step.
    visit_id = s.ui["visit_id"]
    assert (await client.put(f"/api/visits/{visit_id}/assessment", json={"answers": {"v09": "under_3m"}},
                             headers=operator)).status_code == 200
    assert (await client.post(f"/api/visits/{visit_id}/dosha", headers=operator)).status_code == 200
    assert (await s.refresh())["ui"]["stage"] == "recommend"

    async with sessionmaker()() as db:
        layer = ActionLayer(db, s.id)
        for bad in ("frm-triphala", "thr-virechana"):
            for via_llm in (False, True):
                r = await layer.call("draft_prescription", {"items": [{"catalogue_id": "diet-vata"}, {"catalogue_id": bad}]},
                                     "trying to add a prescriber-only item", via_llm=via_llm)
                assert r["ok"] is False and r["code"] == "prescriber_only", r
                assert "can only be added by a doctor" in r["error"]
        assert (await db.execute(select(Prescription))).scalar_one_or_none() is None  # nothing half-saved
        r = await layer.call("draft_prescription", {"items": [{"catalogue_id": "diet-vata"}]}, "advice only")
        assert r["ok"] is True and [i["catalogue_id"] for i in r["data"]["items"]] == ["diet-vata"]


async def test_only_a_doctor_can_put_a_formulation_in_the_plan(client, operator, doctor, admin):
    vid = await _staff_visit(client, operator)
    body = {"items": [{"catalogue_id": "diet-pitta"}, {"catalogue_id": "frm-avipattikar", "instructions": "As advised."}]}
    for who in (operator, admin):
        r = await client.put(f"/api/visits/{vid}/prescription", json=body, headers=who)
        assert r.status_code == 422 and r.json()["code"] == "prescriber_only"
        assert "Avipattikar churna" in r.json()["detail"] and "only be added by a doctor" in r.json()["detail"]
    # Doctor-supervised procedures are prescriber-only too.
    r = await client.put(f"/api/visits/{vid}/prescription", json={"items": [{"catalogue_id": "thr-nasya"}]}, headers=operator)
    assert r.status_code == 422 and r.json()["code"] == "prescriber_only"
    # Advice and ordinary therapies are fine for the front desk to draft.
    r = await client.put(f"/api/visits/{vid}/prescription", json={"items": [{"catalogue_id": "diet-pitta"},
                                                                           {"catalogue_id": "thr-abhyanga"}]}, headers=operator)
    assert r.status_code == 200, r.text

    r = await client.put(f"/api/visits/{vid}/prescription", json=body, headers=doctor)
    assert r.status_code == 200, r.text
    items = {i["catalogue_id"]: i for i in r.json()["items"]}
    assert set(items) == {"diet-pitta", "frm-avipattikar"}
    assert items["frm-avipattikar"]["kind"] == "formulation" and items["frm-avipattikar"]["instructions"] == "As advised."
    assert items["frm-avipattikar"]["sessions"] is None
    assert (await client.post(f"/api/visits/{vid}/approval", headers=operator)).json()["status"] == "pending"
    r = await client.post(f"/api/visits/{vid}/approval/decision", json={"decision": "approve"}, headers=doctor)
    assert r.status_code == 200
    summary = (await client.get(f"/api/visits/{vid}/summary", headers=operator)).json()
    assert [g["kind"] for g in summary["plan_groups"]] == ["diet", "formulation"]
    assert summary["plan_groups"][-1]["label"] == "Herbal formulations"
    assert any("only as prescribed" in w for w in summary["warnings"])


async def test_doctor_edit_decision_adds_formulations(client, operator, doctor):
    s = Session(client, operator)
    await s.start()
    await s.consult("I've been very stressed and can't sleep well", {"h04": "thyroid"})
    assert s.ui["stage"] == "approval" and s.ui["mode"] == "ai"
    visit_id = s.ui["visit_id"]
    results = (await client.get(f"/api/conversations/{s.id}/results", headers=operator)).json()
    items = [{"catalogue_id": i["catalogue_id"], "sessions": i["sessions"]} for i in results["plan"]["items"]]
    items += [{"catalogue_id": "frm-brahmi", "instructions": "One tablet after dinner."},
              {"catalogue_id": "frm-ashwagandha", "instructions": "Half a teaspoon with warm milk at night."}]
    r = await client.post(f"/api/visits/{visit_id}/approval/decision", json={"decision": "edit", "items": items},
                          headers=doctor)
    assert r.status_code == 200, r.text
    detail = (await client.get(f"/api/visits/{visit_id}", headers=doctor)).json()
    rx = detail["prescription"]
    assert {"frm-brahmi", "frm-ashwagandha"} <= {i["catalogue_id"] for i in rx["items"]}
    # The doctor is the responsible prescriber: their items are kept, and a caution is recorded for the record.
    overrides = {o["catalogue_id"]: o["reason"] for o in rx["safety"]["doctor_overrides"]}
    # A thyroid condition (no thyroid medicine) rules out Ashwagandha, but Brahmi only interacts with the medicine.
    assert set(overrides) == {"frm-ashwagandha"}
    assert "not suitable with thyroid" in overrides["frm-ashwagandha"]
    assert "frm-brahmi" not in {x["catalogue_id"] for x in rx["safety"].get("excluded", [])}
    # The patient's results show the approved plan with the formulations last.
    results = (await client.get(f"/api/conversations/{s.id}/results", headers=operator)).json()
    assert results["plan"]["status"] == "approved"
    assert results["plan"]["groups"][-1]["kind"] == "formulation"
    assert [i["name"] for i in results["plan"]["groups"][-1]["items"]] == ["Brahmi", "Ashwagandha"]


async def test_doctor_instructions_up_to_1000_characters(client, operator, doctor):
    vid = await _staff_visit(client, operator)
    long_text = ("Take half a teaspoon with warm water after dinner. " * 25)[:1000]
    assert len(long_text) == 1000
    r = await client.put(f"/api/visits/{vid}/prescription",
                         json={"items": [{"catalogue_id": "frm-triphala", "instructions": long_text}]}, headers=doctor)
    assert r.status_code == 200, r.text
    assert r.json()["items"][0]["instructions"] == long_text
    r = await client.put(f"/api/visits/{vid}/prescription",
                         json={"items": [{"catalogue_id": "frm-triphala", "instructions": long_text + "x"}]}, headers=doctor)
    assert r.status_code == 422
    # The same limit applies when the doctor edits a plan in review.
    assert (await client.post(f"/api/visits/{vid}/approval", headers=operator)).status_code == 200
    r = await client.post(f"/api/visits/{vid}/approval/decision",
                          json={"decision": "edit", "items": [{"catalogue_id": "diet-vata"},
                                                              {"catalogue_id": "frm-hingvastak", "instructions": long_text}]},
                          headers=doctor)
    assert r.status_code == 200, r.text
    summary = (await client.get(f"/api/visits/{vid}/summary", headers=operator)).json()
    assert summary["plan"][-1]["name"] == "Hingvashtak churna" and summary["plan"][-1]["instructions"] == long_text


async def test_doctor_prescribe_directly_with_a_formulation(client, operator, doctor):
    vid = await _staff_visit(client, operator)
    r = await client.post(f"/api/doctor/visits/{vid}/prescribe",
                          json={"items": [{"catalogue_id": "diet-vata"}, {"catalogue_id": "frm-hingvastak",
                                                                           "instructions": "A pinch before lunch."}]},
                          headers=doctor)
    assert r.status_code == 200, r.text
    summary = (await client.get(f"/api/visits/{vid}/summary", headers=operator)).json()
    assert [p["kind"] for p in summary["plan"]] == ["diet", "formulation"]
    assert summary["approved_by"]["registration_no"] == "KAR-AYU-12345"


async def test_herb_library_never_gives_doses(client):
    me = await patient_token(client)
    r = await client.get("/api/library", params={"kind": "formulation"}, headers=me)
    assert r.status_code == 200
    items = [i for g in r.json()["groups"] for i in g["items"]]
    assert {i["id"] for i in items} == FORMULATIONS
    assert all(i["prescriber_only"] and i["how_used"] is None and "Vaidya" in i["note"] for i in items)
