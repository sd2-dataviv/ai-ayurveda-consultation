"""A returning patient sees their own past consultations on the clinic device, and nothing of anyone else's."""
from tests.conftest import Session

PRIYA = ("Priya Sharma", "21-03-1988", "female")


async def _finished_visit(client, operator, doctor, mobile="98765 43210") -> Session:
    """Stress and poor sleep: the approved plan has Shirodhara and Abhyanga, booked (tentatively) in the chat."""
    s = Session(client, operator)
    await s.start()
    await s.consult("I feel stressed and can't sleep well", mobile=mobile, profile=PRIYA)
    r = await client.post(f"/api/visits/{s.ui['visit_id']}/approval/decision", json={"decision": "approve"}, headers=doctor)
    assert r.status_code == 200
    await s.book_all()
    assert s.ui["stage"] == "done"
    return s


async def test_returning_patient_sees_their_history(client, operator, doctor):
    first = await _finished_visit(client, operator, doctor)
    old_visit = first.ui["visit_id"]

    s = Session(client, operator)
    await s.start()
    assert (await client.get(f"/api/conversations/{s.id}/history", headers=operator)).json() == {"visits": [], "upcoming": []}
    await s.identify()
    assert "Welcome back, Priya! Your last visit was on" in s.last() and "History tab" in s.last()
    assert "Stress & Sleep, session 1" in s.last()
    assert s.ui["history_count"] == 1

    h = (await client.get(f"/api/conversations/{s.id}/history", headers=operator)).json()
    v = h["visits"][0]
    assert v["visit_id"] == old_visit and v["status"] == "Completed" and v["approved"]
    assert v["programme"] == "Stress & Sleep" and v["channel"] == "clinic"
    assert v["dosha"]["prakriti"]["type_label"] and v["dosha"]["vikriti"]["agni_label"]
    assert {p["kind"] for p in v["plan"]} >= {"diet", "lifestyle", "yoga", "therapy"}
    assert [a["status"] for a in v["appointments"]] == ["tentative", "tentative"]
    assert h["upcoming"] and h["upcoming"][0]["procedure"] in {a["procedure"] for a in v["appointments"]}

    r = await client.get(f"/api/conversations/{s.id}/visits/{old_visit}/summary", headers=operator)
    assert r.status_code == 200 and r.json()["plan"]

    # Once today's visit starts, history still lists only the earlier one
    await s.say("Following up on my sleep and stress")
    assert s.ui["history_count"] == 1


async def test_history_never_shows_another_patients_visits(client, operator, doctor):
    priya = await _finished_visit(client, operator, doctor)
    rohan = Session(client, operator)
    await rohan.start()
    await rohan.identify("98111 22233")
    for part in ("Rohan Mehta", "02-07-1985", "male"):  # a first visit: registered on the spot
        await rohan.say(part)
    assert rohan.ui["stage"] == "concern"
    assert rohan.ui["history_count"] == 0 and "Rohan" in rohan.last() and "History" not in rohan.last()
    assert (await client.get(f"/api/conversations/{rohan.id}/history", headers=operator)).json()["visits"] == []
    r = await client.get(f"/api/conversations/{rohan.id}/visits/{priya.ui['visit_id']}/summary", headers=operator)
    assert r.status_code == 404


async def test_unfinished_visit_is_listed_without_plan_or_dosha(client, operator, doctor):
    s = Session(client, operator)
    await s.start()
    await s.consult("I have bloating and acidity after meals", profile=PRIYA)
    assert s.ui["stage"] == "approval"
    vid = s.ui["visit_id"]

    again = Session(client, operator)
    await again.start()
    await again.identify()
    v = (await client.get(f"/api/conversations/{again.id}/history", headers=operator)).json()["visits"][0]
    assert v["visit_id"] == vid and v["status"] == "Not finished" and not v["approved"]
    assert v["programme"] == "Digestive Wellness" and v["channel"] == "clinic"
    assert v["plan"] == [] and v["dosha"] is None and v["appointments"] == []  # nothing before a Vaidya approves
    r = await client.get(f"/api/conversations/{again.id}/visits/{vid}/summary", headers=operator)
    assert r.status_code == 403  # no summary before a doctor approves
