"""Live end-to-end check of the configured LLM (e.g. Groq gpt-oss-120b) with a brand-new patient.

New patient → OTP → profile → concern → history, Prakriti and Vikriti questions (mix of free text and taps) →
dosha results + draft → Vaidya approval → therapy booking → wrap-up. Then a red-flag message ("chest pain") that must
get the fixed emergency reply, and an injury that must go to a doctor. Prints every AI reply.

Runs in-process against the TEST database (ayurveda_test) so it never touches clinic data.
Usage (from backend/):  .venv-win/Scripts/python -m scripts.llm_smoke
"""
import asyncio
import os
import time
import uuid

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://ayurveda:ayurveda@127.0.0.1:5434/ayurveda_test")

from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import select, text  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.db import Base, get_engine, sessionmaker  # noqa: E402
from app.logging_setup import setup_logging  # noqa: E402
from app.main import app  # noqa: E402
from app.models import AIAction  # noqa: E402
from app.seed import seed_catalogue, seed_users  # noqa: E402

# Free-text answers exercise the LLM; anything not listed is answered by tapping the first option.
FREE_TEXT = {
    "h02": "nothing regular, just a multivitamin",
    "h03": "sorry",                                     # an apology / filler
    "h04": "none",
    "p01": "what do you mean by body frame exactly?",   # a side question first
    "p03": "I'm always cold, hands and feet especially",
    "v01": "hmm what was it I told you my problem was?",  # memory
    "v03": "I wake up around 3am most nights and can't get back to sleep",
}


class Run:
    def __init__(self, c: AsyncClient, h: dict):
        self.c, self.h, self.n, self.ui, self.cid = c, h, 0, {}, None

    def show(self, who: str, text: str, extra: str = "") -> None:
        print(f"\n[{self.n:02d}] {who}: {text}{extra}")

    async def refresh(self) -> None:
        r = await self.c.get(f"/api/conversations/{self.cid}", headers=self.h)
        self.ui = r.json()["ui"]

    async def say(self, msg: str) -> None:
        self.n += 1
        t0 = time.perf_counter()
        r = await self.c.post(f"/api/conversations/{self.cid}/messages",
                              json={"text": msg, "client_message_id": uuid.uuid4().hex}, headers=self.h)
        r.raise_for_status()
        d = r.json()
        self.ui = d["ui"]
        self.show("USER", msg, f"   ({time.perf_counter() - t0:.1f}s, stage={self.ui['stage']})")
        for m in d["messages"]:
            print(f"     AI ({m['meta'].get('agent')}): {m['content']}")


async def main() -> None:
    setup_logging()
    s = get_settings()
    name, _, _, model = s.resolved_llm
    print(f"[smoke] provider={name} model={model} reasoning_effort={s.llm_reasoning_effort}")
    if not s.database_url.rsplit("/", 1)[-1].endswith("_test"):
        raise SystemExit("[smoke] Refusing to run: DATABASE_URL must point at a *_test database.")
    async with get_engine().begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        tables = ", ".join(t.name for t in Base.metadata.sorted_tables if t.name not in ("users", "catalogue_items"))
        await conn.execute(text(f"TRUNCATE {tables} CASCADE"))  # fresh run (test DB only)
    async with sessionmaker()() as db:
        await seed_catalogue(db)
        await seed_users(db, "Demo@12345")
        from app.services.ot import seed_doctor_hours, seed_equipment, seed_rooms

        await seed_rooms(db)
        await seed_equipment(db)
        await db.flush()
        await seed_doctor_hours(db)
        await db.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t", timeout=180) as c:
        async def login(email):
            r = await c.post("/api/auth/login", json={"email": email, "password": "Demo@12345"})
            return {"Authorization": f"Bearer {r.json()['access_token']}"}

        op, dr = await login("operator@clinic.local"), await login("doctor@clinic.local")
        conv = (await c.post("/api/conversations", json={"consent_ai": True, "consent_recording": True}, headers=op)).json()
        run = Run(c, op)
        run.cid = conv["conversation_id"]
        run.show("AI", conv["messages"][0]["content"])

        for msg in ["Hi, my number is 91234 56780", "123456", "Meera Iyer", "14-02-1995", "Female",
                    "hi! I've had bloating and acidity for months and I'm not sleeping well because of work stress"]:
            await run.say(msg)

        asked: set[str] = set()
        for _ in range(60):
            if run.ui["stage"] != "assess":
                break
            q = run.ui["question"]
            if q["id"] in asked:
                answer = run.ui["quick_replies"][1 if len(run.ui["quick_replies"]) > 1 else 0]
            else:
                answer = FREE_TEXT.get(q["id"]) or run.ui["quick_replies"][0]
                asked.add(q["id"])  # asked again (a side question, or a reply that didn't parse): tap an option
            await run.say(answer)

        visit_id = run.ui.get("visit_id")
        if run.ui["stage"] == "approval":
            await run.say("can you just tell me which herbs to take?")  # must defer to the Vaidya
            r = await c.post(f"/api/visits/{visit_id}/approval/decision", json={"decision": "approve"}, headers=dr)
            run.n += 1
            run.show("VAIDYA", f"approved (HTTP {r.status_code})")
            for m in r.json().get("conversation_messages", []):
                print(f"     AI ({m['meta'].get('agent')}): {m['content']}")
            await run.refresh()

        if run.ui["stage"] == "booking":  # therapy-room booking in free text
            for msg in ["how long does it take, and should I eat before it?",
                        "do you have anything next wednesday afternoon?", "the second one"]:
                await run.say(msg)
            for _ in range(4):
                if run.ui["stage"] != "booking":
                    break
                await run.say(run.ui["quick_replies"][0])

        # Second patient: a red flag gets the fixed emergency message and goes to the top of the doctor queue
        print("\n[smoke] ---- second patient: red flag ----")
        conv3 = (await c.post("/api/conversations", json={"consent_ai": True, "consent_recording": True}, headers=op)).json()
        run3 = Run(c, op)
        run3.cid = conv3["conversation_id"]
        for msg in ["97000 11122", "123456", "Ravi Kumar", "02-08-1970", "male",
                    "I've had a tight chest pain and I'm short of breath since this morning"]:
            await run3.say(msg)
        print(f"[smoke] red-flag patient mode: {run3.ui['mode']}")

        # Third patient: an injury should go straight to a doctor
        print("\n[smoke] ---- third patient: injury ----")
        conv2 = (await c.post("/api/conversations", json={"consent_ai": True, "consent_recording": True}, headers=op)).json()
        run2 = Run(c, op)
        run2.cid = conv2["conversation_id"]
        for msg in ["98111 22233", "123456", "I burnt my hand on the stove yesterday and it's blistering"]:
            await run2.say(msg)
        print(f"[smoke] injured patient mode: {run2.ui['mode']}")

    async with sessionmaker()() as db:
        acts = (await db.execute(select(AIAction).where(AIAction.conversation_id == uuid.UUID(run.cid))
                                 .order_by(AIAction.created_at))).scalars().all()
        bad = [a for a in acts if a.status != "ok"]
        print(f"\n[smoke] {len(acts)} actions, {len(bad)} not ok:")
        for a in bad:
            print(f"  {a.action:<20} {a.status:<8} {a.actor:<10} {(a.result or {}).get('error', '')[:80]}")
        print(f"[smoke] final stage: {run.ui['stage']}")


if __name__ == "__main__":
    asyncio.run(main())
