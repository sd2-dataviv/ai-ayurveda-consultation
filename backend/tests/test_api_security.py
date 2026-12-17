"""Auth on every endpoint, no-store headers, admin user management, REST action endpoints."""
import httpx
import pytest

from app.integrations import platform_auth


@pytest.fixture
def platform_refuses():
    """The platform's auth service, refusing everyone: tests never reach a real one."""
    platform_auth.set_transport(httpx.MockTransport(lambda req: httpx.Response(401, json={"detail": "refused"})))
    yield
    platform_auth.set_transport(None)


async def test_login_and_me(client, operator, platform_refuses):
    r = await client.get("/api/auth/me", headers=operator)
    assert r.json()["role"] == "operator"
    bad = await client.post("/api/auth/login", json={"email": "operator@clinic.local", "password": "wrong"})
    assert bad.status_code == 401


@pytest.mark.parametrize("method,path", [
    ("get", "/api/clients"), ("get", "/api/catalogue"), ("post", "/api/conversations"), ("get", "/api/doctor/queue"),
    ("get", "/api/visits/00000000-0000-0000-0000-000000000000"),
])
async def test_endpoints_require_auth(client, method, path):
    r = await getattr(client, method)(path)
    assert r.status_code == 401


async def test_no_store_header(client, operator):
    r = await client.get("/api/catalogue", headers=operator)
    assert r.headers["cache-control"] == "no-store"
    assert len(r.json()) >= 20


async def test_doctor_queue_forbidden_for_operator(client, operator):
    assert (await client.get("/api/doctor/queue", headers=operator)).status_code == 403


async def test_admin_creates_doctor_with_registration(client, admin):
    r = await client.post("/api/admin/users", json={"email": "dr.new@clinic.local", "full_name": "Dr New", "role": "doctor",
                                                   "password": "LongEnough#1"}, headers=admin)
    assert r.status_code == 422
    r = await client.post("/api/admin/users", json={"email": "dr.new@clinic.local", "full_name": "Dr New", "role": "doctor",
                                                   "password": "LongEnough#1", "registration_no": "MCI/9"}, headers=admin)
    assert r.status_code == 201


async def test_rest_actions_mirror_ai_actions(client, operator, doctor):
    # Staff look a patient up (a number the clinic doesn't know needs a profile), then create them.
    r = await client.post("/api/clients/import", json={"mobile": "9811122233"}, headers=operator)
    assert r.json() == {"status": "needs_profile", "client": None}
    r = await client.post("/api/clients", json={"mobile": "9811122233", "full_name": "Meera Pillai", "dob": "1985-06-15",
                                                "gender": "female"}, headers=operator)
    assert r.status_code == 201
    cid = r.json()["id"]
    v = await client.post(f"/api/clients/{cid}/visits", json={"concern_text": "stiff knees and lower back pain"},
                          headers={**operator, "Idempotency-Key": "visit-key-1"})
    v2 = await client.post(f"/api/clients/{cid}/visits", json={"concern_text": "stiff knees and lower back pain"},
                           headers={**operator, "Idempotency-Key": "visit-key-1"})
    assert v.json()["id"] == v2.json()["id"]  # exactly once
    vid = v.json()["id"]
    assert v.json()["programme"] == "joint_mobility" and v.json()["concerns"] == ["joint"]

    # The questionnaire: unknown questions and answers that aren't options are refused.
    bad = await client.put(f"/api/visits/{vid}/assessment", json={"answers": {"q01": "x"}}, headers=operator)
    assert bad.status_code == 422 and bad.json()["code"] == "unknown_question"
    bad = await client.put(f"/api/visits/{vid}/assessment", json={"answers": {"p01": "x"}}, headers=operator)
    assert bad.status_code == 422 and bad.json()["code"] == "invalid_answer"
    # Dosha scoring needs the completed questionnaire.
    r = await client.post(f"/api/visits/{vid}/dosha", headers=operator)
    assert r.status_code == 409 and r.json()["code"] == "assessment_incomplete"
    answers = {"h01": "no", "h02": "none", "h03": "none", "h04": "none", "h05": "no"}
    answers |= {f"p{i:02d}": "2" for i in range(1, 13)}  # Pitta traits throughout
    answers |= {f"v{i:02d}": "1" for i in range(1, 10)} | {"v06": "Stiffness, cracking or dryness", "v02": "constipated"}
    a = await client.put(f"/api/visits/{vid}/assessment", json={"answers": answers}, headers=operator)
    assert a.status_code == 200 and a.json()["completed"] is True and a.json()["flags"]["questionnaire_concerns"] == ["joint"]

    d = await client.post(f"/api/visits/{vid}/dosha", headers=operator)
    assert d.status_code == 200
    assert d.json()["engine"] == "rules-v1"
    assert d.json()["prakriti"]["type"] == "pitta" and d.json()["prakriti"]["percent"]["pitta"] == 100
    assert d.json()["vikriti"]["aggravated"] == ["vata"]

    assert (await client.get(f"/api/visits/{vid}/recommendations", headers=operator)).status_code == 403
    assert (await client.get(f"/api/visits/{vid}", headers=operator)).status_code == 403  # drafts are doctor-only
    rec = (await client.get(f"/api/visits/{vid}/recommendations", headers=doctor)).json()
    assert rec["items"] and rec["focus_doshas"] == ["vata"]
    assert not any(i["kind"] == "formulation" for i in rec["items"])
    rx = await client.put(f"/api/visits/{vid}/prescription", json={"items": [
        {"catalogue_id": i["catalogue_id"]} for i in rec["items"]]}, headers=operator)
    assert rx.status_code == 200
    ap = await client.post(f"/api/visits/{vid}/approval", headers=operator)
    assert ap.json()["status"] == "pending"
    d = await client.post(f"/api/visits/{vid}/approval/decision", json={"decision": "approve"}, headers=doctor)
    assert d.status_code == 200
    share = await client.post(f"/api/visits/{vid}/summary/share", json={"channel": "link"}, headers=operator)
    assert share.json()["url"].startswith("http")
    detail = (await client.get(f"/api/visits/{vid}", headers=doctor)).json()
    assert [s["key"] for s in detail["answers_by_section"]] == ["history", "prakriti", "vikriti"]
    assert detail["dosha"]["prakriti"]["type"] == "pitta" and detail["dosha"]["vikriti"]["aggravated"] == ["vata"]
    assert detail["consents"] == []  # nobody consented through a consultation yet
    assert {a["actor"] for a in detail["actions"]} == {"staff"}
    assert {"save_assessment", "run_analysis", "draft_prescription", "request_approval", "approval_approve",
            "share_summary"} <= {a["action"] for a in detail["actions"]}
