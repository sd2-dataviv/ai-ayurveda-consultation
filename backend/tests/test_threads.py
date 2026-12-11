"""Follow-up chats: patients chat about past consultations (phone and clinic device); Vaidyas and admins chat with any
patient. Privacy, hand-over to the clinic team, emergency guidance, SMS notices and the AI's limits are checked here."""
import uuid

from app.ai import followup
from app.integrations.messaging import OUTBOX
from tests.conftest import Session

from app.services.escalation import EMERGENCY_MESSAGE

PRIYA = "98765 43210"
ROHAN = "98111 22233"
PROFILES = {PRIYA: ("Priya Sharma", "21-03-1988", "female"), ROHAN: ("Rohan Mehta", "02-07-1985", "male")}


async def finished_visit(client, operator, doctor, mobile=PRIYA) -> Session:
    """Stress and poor sleep: the drafted plan has Shirodhara and Abhyanga, which the patient books in the chat."""
    s = Session(client, operator)
    await s.start()
    await s.consult("I feel stressed and can't sleep well", mobile=mobile, profile=PROFILES[mobile])
    r = await client.post(f"/api/visits/{s.ui['visit_id']}/approval/decision", json={"decision": "approve"}, headers=doctor)
    assert r.status_code == 200, r.text
    await s.book_all()
    assert s.ui["stage"] == "done", s.last()
    return s


async def new_patient(client, operator, mobile=ROHAN) -> Session:
    """A first visit on the clinic device: verified and registered, nothing else yet."""
    s = Session(client, operator)
    await s.start()
    await s.identify(mobile)
    for part in PROFILES[mobile]:
        await s.say(part)
    assert s.ui["stage"] == "concern", s.last()
    return s


async def phone_login(client, mobile=PRIYA) -> dict:
    r = await client.post("/api/client-auth/start", json={"mobile": mobile})
    assert r.status_code == 200 and r.json()["sent"]
    r = await client.post("/api/client-auth/verify", json={"mobile": mobile, "code": "123456"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def say(client, h, tid, text, base="/api/me"):
    r = await client.post(f"{base}/threads/{tid}/messages", json={"text": text, "client_message_id": uuid.uuid4().hex},
                          headers=h)
    assert r.status_code == 200, r.text
    return r.json()


async def open_visit_chat(client, h, visit_id, base="/api/me"):
    r = await client.post(f"{base}/threads", json={"visit_id": visit_id}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()["id"]


# ── Signing in on the phone ──────────────────────────────────────────────────
async def test_phone_sign_in_and_role_separation(client, operator, doctor):
    await finished_visit(client, operator, doctor)
    OUTBOX.sent.clear()
    # An unknown number gets the same answer and no text is sent.
    r = await client.post("/api/client-auth/start", json={"mobile": "99999 00001"})
    assert r.status_code == 200 and r.json()["sent"] and OUTBOX.sent == []
    r = await client.post("/api/client-auth/verify", json={"mobile": "99999 00001", "code": "123456"})
    assert r.status_code == 400

    r = await client.post("/api/client-auth/start", json={"mobile": PRIYA})
    assert len(OUTBOX.sent) == 1
    r = await client.post("/api/client-auth/verify", json={"mobile": PRIYA, "code": "000000"})
    assert r.status_code == 400
    h = await phone_login(client)
    me = (await client.get("/api/me", headers=h)).json()
    assert me["first_name"] == "Priya" and me["mobile"].endswith("3210") and "98765" not in me["mobile"]
    hist = (await client.get("/api/me/history", headers=h)).json()
    assert len(hist["visits"]) == 1 and hist["visits"][0]["plan"]

    # A patient's sign-in never opens staff screens, and staff tokens don't open the patient's pages.
    assert (await client.get("/api/doctor/queue", headers=h)).status_code == 403
    assert (await client.get("/api/clients", headers=h)).status_code == 403
    assert (await client.get("/api/me", headers=operator)).status_code == 403
    assert (await client.get("/api/me")).status_code == 401


# ── The assistant answers from the approved plan ─────────────────────────────
async def test_patient_asks_about_a_past_consultation(client, operator, doctor):
    s = await finished_visit(client, operator, doctor)
    h = await phone_login(client)
    tid = await open_visit_chat(client, h, s.ui["visit_id"])
    out = await say(client, h, tid, "What's my plan again?")
    assert [m["role"] for m in out["messages"]] == ["client", "assistant"]
    reply = out["messages"][-1]["content"]
    assert "Vaidya-approved plan" in reply and "•" in reply and "Shirodhara" in reply
    assert out["thread"]["mode"] == "ai" and not out["thread"]["waiting"]

    out = await say(client, h, tid, "When is my next appointment?")
    reply = out["messages"][-1]["content"]
    assert "upcoming therapies" in reply.lower() and "Abhyanga" in reply and "to be confirmed by the clinic" in reply

    threads = (await client.get("/api/me/threads", headers=h)).json()["threads"]
    assert len(threads) == 1 and threads[0]["unread"] == 0 and threads[0]["title"].startswith("Stress & Sleep")
    # Nothing waits for staff
    q = (await client.get("/api/doctor/queue", headers=doctor)).json()
    assert q["counts"]["messages"] == 0


async def test_unapproved_visit_details_stay_hidden(client, operator, doctor):
    s = Session(client, operator)
    await s.start()
    await s.consult("I have bloating and acidity after meals", profile=PROFILES[PRIYA])
    assert s.ui["stage"] == "approval"
    h = await phone_login(client)
    tid = await open_visit_chat(client, h, s.ui["visit_id"])
    out = await say(client, h, tid, "Which diet is in my plan?")
    assert "doesn't have a doctor-approved plan" in out["messages"][-1]["content"]
    assert out["thread"]["mode"] == "staff" and out["thread"]["waiting"]


async def test_change_requests_go_to_the_clinic_team(client, operator, doctor):
    s = await finished_visit(client, operator, doctor)
    h = await phone_login(client)
    tid = await open_visit_chat(client, h, s.ui["visit_id"])
    out = await say(client, h, tid, "Can I reschedule my Abhyanga session to next week?")
    assert "can't change your plan or appointments" in out["messages"][-1]["content"]
    assert out["thread"]["waiting"]
    item = [i for i in (await client.get("/api/doctor/queue", headers=doctor)).json()["items"] if i["type"] == "message"][0]
    assert item["thread_id"] == tid and item["trigger"] == "out_of_scope" and not item["urgent"]


# ── Hand-over, staff replies and texts ───────────────────────────────────────
async def test_symptom_goes_to_a_doctor_who_replies(client, operator, doctor):
    s = await finished_visit(client, operator, doctor)
    h = await phone_login(client)
    tid = await open_visit_chat(client, h, s.ui["visit_id"])
    # A possible reaction to a therapy: never answered with the plan, always passed to a Vaidya
    out = await say(client, h, tid, "I feel dizzy and have a rash since starting the oil massage")
    assert "flagged it to a doctor" in out["messages"][-1]["content"]
    assert out["thread"]["mode"] == "staff"

    q = (await client.get("/api/doctor/queue", headers=doctor)).json()
    item = q["items"][0]  # urgent chats sit with escalations at the top
    assert item["type"] == "message" and item["urgent"] and item["client_name"].startswith("Priya")

    staff_view = (await client.get(f"/api/messages/threads/{tid}", headers=doctor)).json()
    assert staff_view["thread"]["handover_reason"] == "medical_concern"
    assert [m["role"] for m in staff_view["messages"]] == ["client", "assistant"]

    # While the clinic team has it, the AI stays quiet.
    out = await say(client, h, tid, "Hello? It still hurts")
    assert [m["role"] for m in out["messages"]] == ["client"]

    OUTBOX.sent.clear()
    r = await client.post(f"/api/messages/threads/{tid}/messages", json={"text": "Please pause the oil massage and wash "
                          "the oil off with lukewarm water. Can you come in today at 4?"}, headers=doctor)
    assert r.status_code == 200 and r.json()["notified"]
    assert len(OUTBOX.sent) == 1 and "sent you a message" in OUTBOX.sent[0]["body"]
    r = await client.post(f"/api/messages/threads/{tid}/messages", json={"text": "Bring the oil you used at home."},
                          headers=doctor)
    assert not r.json()["notified"] and len(OUTBOX.sent) == 1  # one text until the patient reads
    assert (await client.get("/api/doctor/queue", headers=doctor)).json()["counts"]["messages"] == 0

    view = (await client.get(f"/api/me/threads/{tid}", headers=h)).json()
    doc_msgs = [m for m in view["messages"] if m["role"] == "staff"]
    assert len(doc_msgs) == 2 and doc_msgs[0]["author"].startswith("Dr") and doc_msgs[0]["author_role"] == "doctor"
    assert (await client.get("/api/me", headers=h)).json()["unread"] == 0  # reading marks them read

    out = await say(client, h, tid, "Yes, I can come at 4")
    assert [m["role"] for m in out["messages"]] == ["client"]
    r = await client.post(f"/api/messages/threads/{tid}/messages", json={"text": "See you then."}, headers=doctor)
    assert r.json()["notified"]  # they had read the earlier ones, so this one is texted

    r = await client.post(f"/api/messages/threads/{tid}/hand-back", headers=doctor)
    assert r.status_code == 200 and r.json()["thread"]["mode"] == "ai"
    out = await say(client, h, tid, "Thanks!")
    assert out["messages"][-1]["role"] == "assistant"


async def test_red_flag_gets_emergency_guidance_at_once_even_while_staff_have_the_chat(client, operator, doctor):
    s = await finished_visit(client, operator, doctor)
    h = await phone_login(client)
    tid = await open_visit_chat(client, h, s.ui["visit_id"])
    out = await say(client, h, tid, "Can I talk to the Vaidya please?")
    assert out["thread"]["mode"] == "staff"  # the clinic team has the chat; the AI is quiet from now on
    assert [m["role"] for m in (await say(client, h, tid, "Hello?"))["messages"]] == ["client"]

    # A red flag still gets the fixed emergency guidance straight away (never model text), urgent for the team
    out = await say(client, h, tid, "I have chest pain and feel breathless after the steam")
    assert [m["role"] for m in out["messages"]] == ["client", "assistant"]
    assert out["messages"][-1]["content"] == EMERGENCY_MESSAGE and "112" in EMERGENCY_MESSAGE
    staff_view = (await client.get(f"/api/messages/threads/{tid}", headers=doctor)).json()["thread"]
    assert staff_view["handover_reason"] == "emergency_red_flag" and staff_view["waiting"]
    item = (await client.get("/api/doctor/queue", headers=doctor)).json()["items"][0]
    assert item["type"] == "message" and item["thread_id"] == tid and item["urgent"]


async def test_red_flag_never_reaches_the_llm(client, operator, doctor, monkeypatch):
    s = await finished_visit(client, operator, doctor)
    h = await phone_login(client)
    tid = await open_visit_chat(client, h, s.ui["visit_id"])
    fake = FakeLLM('{"reply": "Rest and drink warm water.", "handover": false}')
    monkeypatch.setattr(followup, "get_provider", lambda: fake)
    out = await say(client, h, tid, "I fainted after the Virechana this morning")
    assert fake.seen == [] and out["messages"][-1]["content"] == EMERGENCY_MESSAGE


async def test_admin_starts_a_chat_with_any_client(client, operator, doctor, admin):
    s = await finished_visit(client, operator, doctor)
    clients = (await client.get("/api/clients?q=Priya", headers=admin)).json()
    r = await client.post("/api/messages/threads", json={"client_id": clients[0]["id"]}, headers=admin)
    assert r.status_code == 200
    tid = r.json()["id"]
    assert r.json()["title"] == "Messages with the clinic"
    OUTBOX.sent.clear()
    r = await client.post(f"/api/messages/threads/{tid}/messages", json={"text": "Hi Priya, how are you sleeping now?"},
                          headers=admin)
    assert r.status_code == 200 and r.json()["message"]["author_role"] == "clinic team"
    assert len(OUTBOX.sent) == 1

    # The patient sees it on the clinic device on their next visit (badge in the session, chat under History) ...
    k = Session(client, operator)
    await k.start()
    await k.identify()
    assert k.ui["unread_messages"] == 1
    lst = (await client.get(f"/api/conversations/{k.id}/threads", headers=operator)).json()["threads"]
    assert lst[0]["id"] == tid and lst[0]["unread"] == 1
    view = (await client.get(f"/api/conversations/{k.id}/threads/{tid}", headers=operator)).json()
    assert view["messages"][0]["content"] == "Hi Priya, how are you sleeping now?"
    out = await say(client, operator, tid, "Much better, thank you", base=f"/api/conversations/{k.id}")
    assert out["messages"][0]["channel"] == "clinic device"
    await k.refresh()
    assert k.ui["unread_messages"] == 0

    # ... and the staff list shows it, unread for staff
    st = (await client.get("/api/messages/threads", headers=doctor)).json()["threads"]
    assert st[0]["id"] == tid and st[0]["unread"] == 1 and st[0]["client"]["full_name"].startswith("Priya")
    assert st[0]["waiting"] and st[0]["handover_reason"] == "client_replied"
    # Staff can also open a chat about one of the patient's visits
    r = await client.post("/api/messages/threads", json={"client_id": clients[0]["id"], "visit_id": s.ui["visit_id"]},
                          headers=doctor)
    assert r.status_code == 200 and r.json()["visit"]["id"] == s.ui["visit_id"]
    # Operators (the clinic device) can't use the staff chat screens
    assert (await client.get("/api/messages/threads", headers=operator)).status_code == 403


# ── Privacy ──────────────────────────────────────────────────────────────────
async def test_clients_never_reach_each_others_chats(client, operator, doctor):
    priya = await finished_visit(client, operator, doctor)
    hp = await phone_login(client, PRIYA)
    tid = await open_visit_chat(client, hp, priya.ui["visit_id"])
    await say(client, hp, tid, "What's my plan?")

    rohan = await new_patient(client, operator, ROHAN)
    hr = await phone_login(client, ROHAN)
    assert (await client.get(f"/api/me/threads/{tid}", headers=hr)).status_code == 404
    assert (await client.post(f"/api/me/threads/{tid}/messages", json={"text": "hi"}, headers=hr)).status_code == 404
    assert (await client.post("/api/me/threads", json={"visit_id": priya.ui["visit_id"]}, headers=hr)).status_code == 404
    assert (await client.get(f"/api/me/visits/{priya.ui['visit_id']}/summary", headers=hr)).status_code == 404
    assert (await client.get("/api/me/threads", headers=hr)).json()["threads"] == []
    # On the clinic device too
    base = f"/api/conversations/{rohan.id}"
    assert (await client.get(f"{base}/threads/{tid}", headers=operator)).status_code == 404
    assert (await client.get(f"{base}/threads", headers=operator)).json()["threads"] == []
    # Before verification, no chats at all
    fresh = Session(client, operator)
    await fresh.start()
    assert (await client.post(f"/api/conversations/{fresh.id}/threads", json={}, headers=operator)).status_code == 403


async def test_retried_send_is_stored_once(client, operator, doctor):
    s = await finished_visit(client, operator, doctor)
    h = await phone_login(client)
    tid = await open_visit_chat(client, h, s.ui["visit_id"])
    body = {"text": "What's my plan?", "client_message_id": "abc123"}
    a = (await client.post(f"/api/me/threads/{tid}/messages", json=body, headers=h)).json()
    b = (await client.post(f"/api/me/threads/{tid}/messages", json=body, headers=h)).json()
    assert [m["id"] for m in a["messages"]] == [m["id"] for m in b["messages"]]
    view = (await client.get(f"/api/me/threads/{tid}", headers=h)).json()
    assert len(view["messages"]) == 2


# ── With a language model ────────────────────────────────────────────────────
class FakeLLM:
    def __init__(self, content: str):
        self.content = content
        self.seen: list = []

    async def chat(self, messages, tools=None, temperature=0.3):
        self.seen.append(messages)
        return {"role": "assistant", "content": self.content}


async def test_llm_answers_from_facts_and_cannot_claim_changes(client, operator, doctor, monkeypatch):
    s = await finished_visit(client, operator, doctor)
    h = await phone_login(client)
    tid = await open_visit_chat(client, h, s.ui["visit_id"])
    fake = FakeLLM('{"reply": "Warm the oil a little before your bath. I have moved your Abhyanga session to Friday.", '
                   '"handover": false}')
    monkeypatch.setattr(followup, "get_provider", lambda: fake)
    out = await say(client, h, tid, "How do I do the self-massage at home?")
    assert out["messages"][-1]["content"] == "Warm the oil a little before your bath."
    facts = fake.seen[0][0]["content"]
    assert "FACTS" in facts and "Stress & Sleep" in facts and "Shirodhara" in facts and "98765" not in facts

    fake.content = '{"reply": "A Vaidya should look at that, so I have passed it to the clinic team.", "handover": true, ' \
                   '"reason": "herb dose question"}'
    out = await say(client, h, tid, "Can I take the Ashwagandha twice a day instead?")
    assert out["thread"]["waiting"]
    view = (await client.get(f"/api/messages/threads/{tid}", headers=doctor)).json()["thread"]
    assert view["handover_reason"] in ("ai_requested", "out_of_scope")


async def test_symptoms_never_reach_the_llm(client, operator, doctor, monkeypatch):
    s = await finished_visit(client, operator, doctor)
    h = await phone_login(client)
    tid = await open_visit_chat(client, h, s.ui["visit_id"])
    fake = FakeLLM('{"reply": "That is normal, keep going.", "handover": false}')
    monkeypatch.setattr(followup, "get_provider", lambda: fake)
    out = await say(client, h, tid, "My lower back is swollen and burning after the Kati Basti")
    assert fake.seen == [] and "flagged it to a doctor" in out["messages"][-1]["content"]
