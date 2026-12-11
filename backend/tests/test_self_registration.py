"""Patients registering and consulting online (/my): no account enumeration, consent recorded against the current privacy
notice (DPDP), and a patient's sign-in reaches only their own online consultations."""
from sqlalchemy import select

from app.config import get_settings
from app.db import sessionmaker
from app.integrations.messaging import OUTBOX
from app.models import Client, Consent
from tests.conftest import Session, patient_token

REGISTER = {"full_name": "Priya Nair", "dob": "1988-03-21", "gender": "female", "consent_consultation": True,
            "consent_recording": True}


def _sms_to(mobile: str) -> int:
    return sum(1 for m in OUTBOX.sent if m["channel"] == "sms" and m["to"] == mobile)


async def _consents(client_id) -> list[Consent]:
    async with sessionmaker()() as db:
        return list((await db.execute(select(Consent).where(Consent.client_id == client_id)
                                      .order_by(Consent.granted_at))).scalars())


async def _client(mobile: str) -> Client | None:
    async with sessionmaker()() as db:
        return (await db.execute(select(Client).where(Client.mobile == mobile))).scalar_one_or_none()


async def test_register_does_not_reveal_whether_a_number_is_registered(client, operator):
    r = await client.post("/api/clients", json={"mobile": "9811100001", "full_name": "Asha Menon", "dob": "1990-05-12",
                                                "gender": "female"}, headers=operator)
    assert r.status_code == 201
    known = await client.post("/api/client-auth/register", json={**REGISTER, "mobile": "98111 00001"})
    unknown = await client.post("/api/client-auth/register", json={**REGISTER, "mobile": "98111 00002"})
    assert known.status_code == unknown.status_code == 200
    assert known.json() == unknown.json()
    assert known.json()["sent"] is True and known.json()["mock"] is True
    # A code goes to both numbers, so not even the SMS traffic differs.
    assert _sms_to("+919811100001") == 1 and _sms_to("+919811100002") == 1
    assert await _client("+919811100002") is None  # nothing is created until the code is verified

    # Signing in (rather than registering) answers the same way too, but only texts real patients.
    a = await client.post("/api/client-auth/start", json={"mobile": "98111 00001"})
    b = await client.post("/api/client-auth/start", json={"mobile": "98111 00003"})
    assert a.status_code == b.status_code == 200 and a.json() == b.json()
    assert _sms_to("+919811100001") == 2 and _sms_to("+919811100003") == 0


async def test_sign_in_rate_limit_is_the_same_for_unknown_numbers(client):
    """"Too many codes" must not appear only for registered numbers, or it would reveal who is a patient."""
    await patient_token(client, mobile="98111 00031")  # registered (one code sent so far)
    known, unknown = [], []
    for _ in range(4):
        known.append((await client.post("/api/client-auth/start", json={"mobile": "98111 00031"})).status_code)
        unknown.append((await client.post("/api/client-auth/start", json={"mobile": "98111 00032"})).status_code)
    assert 429 in unknown and 429 in known
    assert _sms_to("+919811100032") == 0
    # An unknown number's stored challenge can never be used to sign in
    r = await client.post("/api/client-auth/verify", json={"mobile": "98111 00032", "code": "123456"})
    assert r.status_code == 400


async def test_verify_creates_self_registered_patient_with_consents(client):
    notice = (await client.get("/api/consent-notice")).json()
    version = get_settings().privacy_notice_version
    assert notice["version"] == version
    assert {p["key"]: p["required"] for p in notice["purposes"]} == {"consultation": True, "recording": False,
                                                                      "marketing": False}
    me = await patient_token(client, mobile="98111 00001")
    c = await _client("+919811100001")
    assert c.source == "self" and c.full_name == "Priya Nair" and c.gender == "female" and str(c.dob) == "1988-03-21"
    consents = await _consents(c.id)
    assert sorted(x.purpose for x in consents) == ["consultation", "recording"]
    assert {(x.notice_version, x.channel, x.withdrawn_at) for x in consents} == {(version, "online", None)}

    profile = (await client.get("/api/me", headers=me)).json()
    assert profile["first_name"] == "Priya" and profile["mobile"].endswith("0001") and "98111" not in profile["mobile"]
    assert sorted(x["purpose"] for x in profile["consents"]) == ["consultation", "recording"]
    assert profile["prakriti"] is None and profile["online_consultations"] is True
    mine = (await client.get("/api/me/consents", headers=me)).json()
    assert mine["notice"]["version"] == version and len(mine["consents"]) == 2


async def test_marketing_consent_is_optional_and_recorded_when_given(client):
    await patient_token(client, mobile="98111 00004", consent_recording=False, consent_marketing=True)
    c = await _client("+919811100004")
    assert sorted(x.purpose for x in await _consents(c.id)) == ["consultation", "marketing"]


async def test_existing_patient_registering_keeps_their_record(client, operator):
    r = await client.post("/api/clients", json={"mobile": "9811100001", "full_name": "Asha Menon", "dob": "1990-05-12",
                                                "gender": "female"}, headers=operator)
    existing_id, source = r.json()["id"], r.json()["source"]
    me = await patient_token(client, mobile="98111 00001", name="Someone Else", dob="2001-01-01", gender="male")
    profile = (await client.get("/api/me", headers=me)).json()
    assert profile["id"] == existing_id and profile["full_name"] == "Asha Menon"
    c = await _client("+919811100001")
    assert c.source == source != "self" and str(c.dob) == "1990-05-12" and c.gender == "female"
    assert sorted(x.purpose for x in await _consents(c.id)) == ["consultation", "recording"]


async def test_consent_and_a_valid_code_are_required(client):
    body = {**REGISTER, "mobile": "98111 00005", "consent_consultation": False}
    assert (await client.post("/api/client-auth/register", json=body)).status_code == 400
    assert (await client.post("/api/client-auth/register/verify", json={**body, "code": "123456"})).status_code == 400
    assert _sms_to("+919811100005") == 0

    body["consent_consultation"] = True
    assert (await client.post("/api/client-auth/register", json=body)).status_code == 200
    r = await client.post("/api/client-auth/register/verify", json={**body, "code": "000000"})
    assert r.status_code == 400 and "wrong or has expired" in r.json()["detail"]
    future = await client.post("/api/client-auth/register", json={**body, "dob": "2999-01-01"})
    assert future.status_code == 422
    assert await _client("+919811100005") is None

    # Starting a consultation needs consent to it too.
    r = await client.post("/api/client-auth/register/verify", json={**body, "code": "123456"})
    assert r.status_code == 200
    me = {"Authorization": f"Bearer {r.json()['access_token']}"}
    r = await client.post("/api/me/consultations", json={"consent_consultation": False}, headers=me)
    assert r.status_code == 400


async def test_patient_token_cannot_reach_staff_routes(client):
    me = await patient_token(client)
    for method, path in [("get", "/api/clients"), ("get", "/api/catalogue"), ("get", "/api/doctor/queue"),
                         ("get", "/api/visits/00000000-0000-0000-0000-000000000000"), ("get", "/api/auth/me"),
                         ("get", "/api/ot/schedule"), ("get", "/api/admin/users")]:
        r = await getattr(client, method)(path, headers=me)
        assert r.status_code == 403, (path, r.status_code)
    r = await client.post("/api/conversations", json={"consent_ai": True, "consent_recording": True}, headers=me)
    assert r.status_code == 403
    r = await client.put("/api/visits/00000000-0000-0000-0000-000000000000/prescription",
                         json={"items": [{"catalogue_id": "diet-vata"}]}, headers=me)
    assert r.status_code == 403
    r = await client.post("/api/visits/00000000-0000-0000-0000-000000000000/approval/decision",
                          json={"decision": "approve"}, headers=me)
    assert r.status_code == 403


async def test_patient_reaches_only_their_own_online_consultations(client, operator):
    priya = await patient_token(client, mobile="98111 00001")
    ravi = await patient_token(client, mobile="98111 00002", name="Ravi Kumar", gender="male")
    own = Session(client, priya)
    await own.start_online()
    await own.say("I have bloating and acidity after meals")
    assert own.ui["stage"] == "assess"
    visit_id = own.ui["visit_id"]

    # Another patient can't see, post to or read the results of Priya's consultation.
    assert (await client.get(f"/api/conversations/{own.id}", headers=ravi)).status_code == 404
    r = await client.post(f"/api/conversations/{own.id}/messages", json={"text": "No", "client_message_id": "intruder-0001"},
                          headers=ravi)
    assert r.status_code == 404
    assert (await client.get(f"/api/conversations/{own.id}/results", headers=ravi)).status_code == 404
    assert (await client.get(f"/api/me/visits/{visit_id}/summary", headers=ravi)).status_code == 404
    assert (await client.get("/api/me/consultations", headers=ravi)).json()["consultations"] == []
    assert own.ui["question"]["id"] == "h01" and (await own.refresh())["ui"]["question"]["id"] == "h01"

    # A consultation on the clinic kiosk is not reachable with the patient's own sign-in, even for the same patient.
    kiosk = Session(client, operator)
    await kiosk.start()
    await kiosk.identify("98111 00001")
    assert kiosk.ui["stage"] == "concern" and kiosk.ui["client_first_name"] == "Priya"
    assert (await client.get(f"/api/conversations/{kiosk.id}", headers=priya)).status_code == 404
    r = await client.post(f"/api/conversations/{kiosk.id}/messages", json={"text": "hi", "client_message_id": "kiosk-try-01"},
                          headers=priya)
    assert r.status_code == 404
    listed = (await client.get("/api/me/consultations", headers=priya)).json()["consultations"]
    assert [c["id"] for c in listed] == [own.id]
    # Staff, on the other hand, can follow the patient's online consultation.
    assert (await client.get(f"/api/conversations/{own.id}", headers=operator)).status_code == 200


async def test_withdrawing_and_granting_consent(client):
    me = await patient_token(client)
    r = await client.post("/api/me/consents/withdraw", json={"purposes": ["recording"]}, headers=me)
    assert r.status_code == 200
    rows = {x["purpose"]: x for x in r.json()["consents"]}
    assert rows["recording"]["withdrawn_at"] is not None and rows["consultation"]["withdrawn_at"] is None
    profile = (await client.get("/api/me", headers=me)).json()
    assert [x["purpose"] for x in profile["consents"]] == ["consultation"]
    c = await _client("+919811100001")
    withdrawn = [x for x in await _consents(c.id) if x.purpose == "recording"]
    assert len(withdrawn) == 1 and withdrawn[0].withdrawn_at is not None  # kept as the record

    r = await client.post("/api/me/consents", json={"purposes": ["marketing", "recording"]}, headers=me)
    assert r.status_code == 200
    profile = (await client.get("/api/me", headers=me)).json()
    assert sorted(x["purpose"] for x in profile["consents"]) == ["consultation", "marketing", "recording"]
    rows = await _consents(c.id)
    assert sorted((x.purpose, x.withdrawn_at is None) for x in rows) == [
        ("consultation", True), ("marketing", True), ("recording", False), ("recording", True)]
    # Granting again is idempotent.
    await client.post("/api/me/consents", json={"purposes": ["marketing"]}, headers=me)
    assert len(await _consents(c.id)) == 4
    # Starting a consultation without the recording consent records only the consultation consent.
    s = Session(client, me)
    await s.start_online(recording=False)
    assert s.ui["stage"] == "concern"


async def test_me_shows_prakriti_after_a_completed_consultation(client, doctor):
    me = await patient_token(client)
    s = Session(client, me)
    await s.start_online()
    await s.say("I have bloating and acidity after meals")
    await s.answer_all({"p01": "Broad and solid, gain weight easily", "p02": "Thick, smooth and soft",
                        "p03": "Thick, oily and lustrous", "p04": "Steady but mild, I can skip meals easily",
                        "p05": "Slow, heavy after meals", "p06": "Deeply and long, hard to wake",
                        "p07": "Cold and damp", "p08": "Slow to start, good stamina"})
    assert s.ui["stage"] == "approval"
    assert "Your answers suggest a Kapha Prakriti (Vata 33%, Pitta 0%, Kapha 67%)" in " ".join(
        m["content"] for m in s.transcript[-5:])
    results = (await client.get(f"/api/conversations/{s.id}/results", headers=me)).json()
    assert results["dosha"]["prakriti"]["type"] == "kapha"
    r = await client.post(f"/api/visits/{results['visit_id']}/approval/decision", json={"decision": "approve"},
                          headers=doctor)
    assert r.status_code == 200
    await s.book_all()
    assert (await s.refresh())["ui"]["stage"] == "done"
    profile = (await client.get("/api/me", headers=me)).json()
    assert profile["prakriti"]["type"] == "kapha" and profile["prakriti"]["type_label"] == "Kapha"
    assert profile["prakriti"]["percent"] == {"vata": 33, "pitta": 0, "kapha": 67}
    assert profile["prakriti"]["visit_id"] == results["visit_id"]
    history = (await client.get("/api/me/history", headers=me)).json()
    assert [(v["visit_id"], v["approved"], v["channel"]) for v in history["visits"]] == [(results["visit_id"], True, "online")]
    assert history["visits"][0]["dosha"]["prakriti"]["type"] == "kapha"
