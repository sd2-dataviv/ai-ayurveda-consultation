"""Test harness: real PostgreSQL (ayurveda_test), scripted agent, mock adapters."""
import os
import uuid

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://ayurveda:ayurveda@127.0.0.1:5434/ayurveda_test")
os.environ["ENVIRONMENT"] = "test"
os.environ["LLM_PROVIDER"] = "scripted"
os.environ["OTP_MODE"] = "mock"
os.environ["AVATAR_WS_URL"] = ""  # a developer's backend/.env must not switch the avatar on in tests
os.environ["JWT_SECRET"] = "test-secret-0123456789abcdef-0123456789"

import pytest  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.db import Base, get_engine, sessionmaker  # noqa: E402
from app.integrations.messaging import OUTBOX  # noqa: E402
from app.integrations.platform_auth import gateway_tokens  # noqa: E402
from app.main import app  # noqa: E402
from app.seed import seed_catalogue, seed_users  # noqa: E402
from app.services.ot import seed_doctor_hours, seed_equipment, seed_rooms  # noqa: E402

PASSWORD = "Demo@12345"
KEEP = {"users", "catalogue_items", "ot_rooms", "ot_equipment", "doctor_hours"}


@pytest.fixture(scope="session", autouse=True)
async def database():
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    async with sessionmaker()() as db:
        await seed_catalogue(db)
        await seed_users(db, PASSWORD)
        await seed_rooms(db)
        await seed_equipment(db)
        await db.flush()
        await seed_doctor_hours(db)
        await db.commit()
    yield
    await engine.dispose()


@pytest.fixture(autouse=True)
async def clean_tables():
    tables = [t.name for t in Base.metadata.sorted_tables if t.name not in KEEP]
    async with get_engine().begin() as conn:
        await conn.execute(text("TRUNCATE " + ", ".join(tables) + " CASCADE"))
    OUTBOX.sent.clear()
    gateway_tokens.reset()  # the avatar gateway's platform session is process-wide
    yield


@pytest.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def login(client: AsyncClient, email: str) -> dict:
    r = await client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
async def operator(client):
    return await login(client, "operator@clinic.local")


@pytest.fixture
async def doctor(client):
    return await login(client, "doctor@clinic.local")


@pytest.fixture
async def admin(client):
    return await login(client, "admin@clinic.local")


# A Vata-leaning patient with no safety flags: what `answer_all` taps unless told otherwise.
NO_FLAGS = {"h01": "No", "h02": "none", "h03": "none", "h04": "none", "h05": "No"}


class Session:
    """Drives a consultation through the public API like the React app does."""

    def __init__(self, client: AsyncClient, headers: dict):
        self.c = client
        self.h = headers  # an operator token (clinic device) or a patient token (online)
        self.id: str | None = None
        self.ui: dict = {}
        self.transcript: list[dict] = []

    async def start(self) -> dict:
        r = await self.c.post("/api/conversations", json={"consent_ai": True, "consent_recording": True}, headers=self.h)
        assert r.status_code == 201, r.text
        data = r.json()
        self.id = data["conversation_id"]
        self.ui = data["ui"]
        self.transcript += data["messages"]
        return data

    async def say(self, text: str, cmid: str | None = None) -> dict:
        r = await self.c.post(f"/api/conversations/{self.id}/messages",
                              json={"text": text, "client_message_id": cmid or uuid.uuid4().hex}, headers=self.h)
        assert r.status_code == 200, r.text
        data = r.json()
        self.ui = data["ui"]
        self.transcript += data["messages"]
        return data

    async def start_online(self, recording: bool = True) -> dict:
        """A consultation the signed-in patient starts from /my (self.h is their client token)."""
        r = await self.c.post("/api/me/consultations", json={"consent_consultation": True, "consent_recording": recording},
                              headers=self.h)
        assert r.status_code == 201, r.text
        data = r.json()
        self.id = data["conversation_id"]
        self.ui = data["ui"]
        self.transcript += data["messages"]
        return data

    def last(self) -> str:
        return self.transcript[-1]["content"] if self.transcript else ""

    async def identify(self, mobile: str = "98765 43210") -> None:
        await self.say(f"Hi, my number is {mobile}")
        assert self.ui["input"] == "otp", self.last()
        await self.say("123456")

    async def answer_all(self, overrides: dict[str, str] | None = None) -> None:
        """Answer every remaining question: overrides first, then NO_FLAGS, else the first option (the "normal" one
        for Vikriti; Vata for Prakriti)."""
        answers = {**NO_FLAGS, **(overrides or {})}
        for _ in range(60):
            if self.ui["stage"] != "assess":
                return
            q = self.ui["question"]
            answer = answers.get(q["id"]) or ("none" if q["type"] == "text" else self.ui["quick_replies"][0])
            await self.say(answer)
        raise AssertionError("questionnaire did not finish")

    async def consult(self, concern: str = "I have bloating and acidity after meals",
                      overrides: dict[str, str] | None = None, mobile: str = "98765 43210",
                      profile: tuple[str, str, str] = ("Asha Menon", "12-05-1990", "female")) -> None:
        """Clinic device: identify (creating the patient if new), describe the concern, answer the questionnaire."""
        await self.identify(mobile)
        if self.ui["stage"] == "identify":
            for part in profile:
                await self.say(part)
        assert self.ui["stage"] == "concern", self.last()
        await self.say(concern)
        await self.answer_all(overrides)

    async def refresh(self) -> dict:
        r = await self.c.get(f"/api/conversations/{self.id}", headers=self.h)
        assert r.status_code == 200, r.text
        data = r.json()
        self.ui = data["ui"]
        return data

    async def book_all(self, choice: int = 0) -> None:
        """Tap an offered therapy-room slot for every therapy until the consultation wraps up."""
        await self.refresh()
        for _ in range(8):
            if self.ui["stage"] != "booking":
                return
            await self.say(self.ui["quick_replies"][choice])
        raise AssertionError("booking did not finish")


async def patient_token(client: AsyncClient, mobile: str = "98111 00001", name: str = "Priya Nair",
                        dob: str = "1988-03-21", gender: str = "female", **consents) -> dict:
    """Register a patient online (mock OTP 123456) and return their Authorization header."""
    body = {"mobile": mobile, "full_name": name, "dob": dob, "gender": gender, "consent_consultation": True,
            "consent_recording": True, **consents}
    r = await client.post("/api/client-auth/register", json=body)
    assert r.status_code == 200, r.text
    r = await client.post("/api/client-auth/register/verify", json={**body, "code": "123456"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}
