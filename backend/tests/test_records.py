"""Records: every consultation stays findable by Vaidyas and admins after it leaves the review queue."""
from datetime import date

from tests.conftest import Session, patient_token

PRIYA = ("Priya Sharma", "21-03-1988", "female")
VAIDYA = "Dr. Kavya Rao (BAMS, MD Ayu)"


async def _finished_visit(client, operator, doctor) -> Session:
    """Stress and poor sleep on the clinic device: the approved plan's therapies are booked in the chat."""
    s = Session(client, operator)
    await s.start()
    await s.consult("I feel stressed and can't sleep well", profile=PRIYA)
    r = await client.post(f"/api/visits/{s.ui['visit_id']}/approval/decision", json={"decision": "approve"}, headers=doctor)
    assert r.status_code == 200
    await s.book_all()
    assert s.ui["stage"] == "done"
    return s


async def test_completed_visit_stays_on_record_with_transcript_report_and_history(client, operator, doctor, admin):
    s = await _finished_visit(client, operator, doctor)
    vid = s.ui["visit_id"]
    queue = (await client.get("/api/doctor/queue", headers=doctor)).json()
    assert not [i for i in queue["items"] if i["visit_id"] == vid]  # gone from the queue…

    for who in (doctor, admin):  # …but on record for Vaidyas and admins
        rec = (await client.get("/api/doctor/records", headers=who)).json()
        row = next(i for i in rec["items"] if i["visit_id"] == vid)
        assert row["outcome"] == "completed" and row["client_name"] == "Priya Sharma"
        assert row["decisions"][0]["status"] == "approved" and row["decisions"][0]["doctor"] == VAIDYA
        assert row["handled_by"] == [VAIDYA] and row["treatments_booked"] == 2  # Shirodhara and Abhyanga
        assert row["mobile"].endswith("3210") and "98765" not in row["mobile"]
        assert row["programme"] == "Stress & Sleep" and row["channel"] == "clinic"

    detail = (await client.get(f"/api/visits/{vid}", headers=admin)).json()
    assert detail["prescription"]["status"] == "approved" and detail["analyses"] and "photos" not in detail
    assert [sec["key"] for sec in detail["answers_by_section"]] == ["history", "prakriti", "vikriti"]
    assert all(sec["answers"] for sec in detail["answers_by_section"])
    assert detail["dosha"]["prakriti"]["type"] and detail["dosha"]["vikriti"]["agni"]
    assert {(c["purpose"], c["channel"]) for c in detail["consents"]} == {("consultation", "clinic"), ("recording", "clinic")}
    assert all(c["notice_version"] and c["withdrawn_at"] is None for c in detail["consents"])
    assert detail["people"][detail["approvals"][-1]["doctor_id"]] == VAIDYA
    assert detail["notes"] and detail["notes"][0]["author_type"] == "ai"
    chat = (await client.get(f"/api/doctor/conversations/{s.id}", headers=admin)).json()
    assert len(chat["messages"]) > 20 and chat["client"]["full_name"] == "Priya Sharma"

    # Kiosk can't browse other patients' records
    assert (await client.get("/api/doctor/records", headers=operator)).status_code == 403


async def test_rejected_and_pre_visit_handovers_are_on_record_and_filterable(client, operator, doctor):
    # A rejected plan, then the Vaidya prescribes
    s = Session(client, operator)
    await s.start()
    await s.consult("I have bloating and acidity after meals", profile=PRIYA)
    vid = s.ui["visit_id"]
    r = await client.post(f"/api/visits/{vid}/approval/decision", json={"decision": "reject", "notes": "Discuss first"},
                          headers=doctor)
    assert r.status_code == 200, r.text
    r = await client.post(f"/api/doctor/visits/{vid}/prescribe",
                          json={"items": [{"catalogue_id": "diet-agni"}, {"catalogue_id": "yoga-digestive"}]}, headers=doctor)
    assert r.status_code == 200, r.text

    # A 16-year-old: handed over as soon as their date of birth is known, before any visit
    u18 = Session(client, operator)
    await u18.start()
    await u18.identify("99000 11122")
    born = date.today().replace(year=date.today().year - 16, day=1)
    for part in ("Ananya Iyer", born.strftime("%d-%m-%Y"), "female"):
        await u18.say(part)
    assert u18.ui["mode"] == "handed_over"

    # Someone who walked away before giving a number: not a record
    gone = Session(client, operator)
    await gone.start()

    # A patient who consulted online from /my
    online = Session(client, await patient_token(client, mobile="98111 00001", name="Meera Joshi"))
    await online.start_online()
    await online.say("I have stiff knees and lower back pain in the mornings")

    rec = (await client.get("/api/doctor/records", headers=doctor)).json()
    ids = {i["conversation_id"] for i in rec["items"]}
    assert s.id in ids and u18.id in ids and online.id in ids and gone.id not in ids
    channel = {i["conversation_id"]: i["channel"] for i in rec["items"]}
    assert channel[online.id] == "online" and channel[s.id] == channel[u18.id] == "clinic"
    on = (await client.get("/api/doctor/records", params={"channel": "online"}, headers=doctor)).json()["items"]
    assert [i["conversation_id"] for i in on] == [online.id] and on[0]["client_name"] == "Meera Joshi"
    kiosk = (await client.get("/api/doctor/records", params={"channel": "clinic"}, headers=doctor)).json()["items"]
    assert online.id not in {i["conversation_id"] for i in kiosk} and {s.id, u18.id} <= {i["conversation_id"] for i in kiosk}
    assert (await client.get("/api/doctor/records", params={"channel": "phone"}, headers=doctor)).status_code == 422

    rejected = (await client.get("/api/doctor/records", params={"outcome": "rejected"}, headers=doctor)).json()["items"]
    assert [i["visit_id"] for i in rejected] == [vid]
    assert [d["status"] for d in rejected[0]["decisions"]] == ["rejected", "approved"]

    pre = (await client.get("/api/doctor/records", params={"outcome": "not_started"}, headers=doctor)).json()["items"]
    row = next(i for i in pre if i["conversation_id"] == u18.id)
    assert row["visit_id"] is None and row["escalations"][0]["trigger"] == "under_18"
    assert row["outcome_label"].startswith("With a doctor")
    # The under-18 hand-over must not leak into the other patient's record
    other = next(i for i in rec["items"] if i["conversation_id"] == s.id)
    assert "under_18" not in [e["trigger"] for e in other["escalations"]]

    chat = (await client.get(f"/api/doctor/conversations/{u18.id}", headers=doctor)).json()
    assert chat["escalations"][0]["trigger"] == "under_18" and chat["messages"]

    by_name = (await client.get("/api/doctor/records", params={"q": "ananya"}, headers=doctor)).json()["items"]
    assert [i["conversation_id"] for i in by_name] == [u18.id]
    by_mobile = (await client.get("/api/doctor/records", params={"q": "43210"}, headers=doctor)).json()["items"]
    assert [i["conversation_id"] for i in by_mobile] == [s.id]
