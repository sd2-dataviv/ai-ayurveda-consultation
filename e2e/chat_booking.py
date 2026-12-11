"""Make a tentative therapy booking the way a patient does: a full consultation in the chat, the Vaidya's approval,
then tapping the first offered slot. Prints the booking id and day as JSON (used by e2e/ot.mjs).

Needs the API on :8000 started with LLM_PROVIDER=scripted (make api-demo).
Run with the backend's Python: backend/.venv/bin/python e2e/chat_booking.py  (Windows: backend/.venv-win/Scripts/python.exe)
"""
import json
import random
import sys
import uuid

import httpx

API = "http://127.0.0.1:8000/api"
PW = "Demo@12345"


def main() -> None:
    c = httpx.Client(base_url=API, timeout=60)
    tok = lambda e: {"Authorization": "Bearer " + c.post("/auth/login", json={"email": e, "password": PW}).json()["access_token"]}  # noqa: E731
    op, dr = tok("operator@clinic.local"), tok("doctor@clinic.local")
    conv = c.post("/conversations", json={"consent_ai": True, "consent_recording": True}, headers=op).json()
    cid = conv["conversation_id"]

    def say(text: str) -> dict:
        r = c.post(f"/conversations/{cid}/messages", json={"text": text, "client_message_id": uuid.uuid4().hex}, headers=op)
        r.raise_for_status()
        return r.json()["ui"]

    say("9" + "".join(random.choices("0123456789", k=9)))  # a new patient each run
    say("123456")
    for answer in ("Neha Gupta", "08-03-1984", "female"):
        say(answer)
    ui = say("My lower back is stiff and my joints ache in the mornings")
    for _ in range(40):
        if ui["stage"] != "assess":
            break
        ui = say(ui["quick_replies"][0])  # "No" / "None" for the safety questions, the first trait otherwise
    vid = ui["visit_id"]
    if not vid or ui["stage"] not in ("approval", "booking"):
        sys.exit(f"expected the plan to wait for approval, got {ui['stage']}")
    r = c.post(f"/visits/{vid}/approval/decision", json={"decision": "edit", "items": [
        {"catalogue_id": "thr-abhyanga", "sessions": 3}, {"catalogue_id": "diet-vata"},
        {"catalogue_id": "frm-yogaraj-guggulu", "instructions": "1 tablet twice a day after meals, 4 weeks"}]}, headers=dr)
    r.raise_for_status()
    ui = c.get(f"/conversations/{cid}", headers=op).json()["ui"]
    if ui["stage"] != "booking":
        sys.exit(f"expected the booking step, got {ui['stage']}")
    say(ui["booking"]["slots"][0]["label"])
    booking = [b for b in c.get(f"/ot/visits/{vid}/bookings", headers=dr).json() if b["status"] == "tentative"][0]
    print(json.dumps({"booking_id": booking["id"], "starts_at": booking["starts_at"], "label": booking["label"],
                      "visit_id": vid}))


if __name__ == "__main__":
    main()
