import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { TopBar } from "../components/Chrome";
import { api, ApiError } from "../lib/api";
import type { TurnPayload } from "../lib/types";

// Consent comes first (DPDP): the consultation can't start until both boxes are ticked. The consent is recorded
// against the patient once they have identified themselves.
export default function Home() {
  const nav = useNavigate();
  const [ai, setAi] = useState(false);
  const [rec, setRec] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function start() {
    setBusy(true);
    setError(null);
    try {
      const res = await api<TurnPayload>("/conversations", {
        body: { consent_ai: ai, consent_recording: rec, language: "en-IN" },
      });
      nav(`/session/${res.conversation_id}`, { state: { first: res } });
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't start the session.");
      setBusy(false);
    }
  }

  return (
    <>
      <TopBar />
      <main className="centre-page">
        <section className="panel wide" aria-labelledby="welcome">
          <h1 id="welcome">Welcome to your Ayurveda consultation</h1>
          <p className="muted">
            An AI assistant will ask about your health, your constitution (Prakriti) and how you feel right now (Vikriti),
            and draft a wellness plan. A registered Vaidya reviews every plan before it's final, and can join at any time.
            The assistant does not diagnose illness or prescribe medicines.
          </p>
          <div className="consent">
            <label>
              <input type="checkbox" checked={ai} onChange={(e) => setAi(e.target.checked)} />
              <span>I agree to an AI-assisted consultation, reviewed by a registered Ayurvedic practitioner. I understand
                the assistant is not a doctor.</span>
            </label>
            <label>
              <input type="checkbox" checked={rec} onChange={(e) => setRec(e.target.checked)} />
              <span>I agree that the conversation is kept in my clinic record for my care and quality review.</span>
            </label>
          </div>
          <p className="tiny">Not for emergencies: for chest pain, difficulty breathing, fainting or thoughts of self-harm,
            call 112 or go to the nearest hospital.</p>
          {error && <p className="error-text" role="alert">{error}</p>}
          <div>
            <button className="btn" disabled={!ai || !rec || busy} onClick={start}>
              {busy ? "Starting…" : "Start consultation"}
            </button>
          </div>
        </section>
      </main>
    </>
  );
}
