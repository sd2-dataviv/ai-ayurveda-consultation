import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import HistoryPanel from "../components/HistoryPanel";
import { api, ApiError } from "../lib/api";
import type { TurnPayload } from "../lib/types";
import Session from "./Session";
import { Letter } from "./Summary";

// A patient on their own phone: register or sign in with their mobile number and a one-time code, consult the AI from
// home, read their Vaidya-approved plans, manage consent and chat with the clinic. Its token is kept apart from staff
// sign-ins and only for this browser tab (no health data is stored on the device).
const KEY = "ayur.client";

function readToken(): string | null {
  try {
    return sessionStorage.getItem(KEY);
  } catch {
    return null;
  }
}

function saveToken(t: string | null) {
  try {
    if (t) sessionStorage.setItem(KEY, t);
    else sessionStorage.removeItem(KEY);
  } catch {
    /* storage unavailable: this tab keeps it in memory only */
  }
}

interface ConsentRow { purpose: string; text: string | null; notice_version: string; channel: string; granted_at: string;
  withdrawn_at: string | null }
interface Me {
  first_name: string;
  full_name: string;
  mobile: string;
  unread: number;
  prakriti: { type: string | null; type_label: string | null; percent: Record<string, number>; date: string } | null;
  consents: ConsentRow[];
  online_consultations: boolean;
}
interface Notice { version: string; summary: string; purposes: { key: string; text: string; required: boolean }[] }
interface Consultation { id: string; started_at: string; stage: string; mode: string; visit_id: string | null; open: boolean }

export function useClient() {
  const [token, setTokenState] = useState<string | null>(readToken);
  const [me, setMe] = useState<Me | null>(null);
  const signOut = useCallback(() => { saveToken(null); setTokenState(null); setMe(null); }, []);
  const signIn = useCallback((t: string) => { saveToken(t); setTokenState(t); }, []);
  const reload = useCallback(() => {
    if (token) api<Me>("/me", { token }).then(setMe).catch(() => signOut());
  }, [token, signOut]);
  useEffect(reload, [reload]);
  useEffect(() => {
    window.addEventListener("client:expired", signOut);
    return () => window.removeEventListener("client:expired", signOut);
  }, [signOut]);
  return { token, me, signIn, signOut, reload };
}

function Frame({ me, onSignOut, children }: { me: Me | null; onSignOut?: () => void; children?: ReactNode }) {
  return (
    <>
      <header className="topbar">
        <Link to="/my" className="brand" style={{ textDecoration: "none", color: "inherit" }}>
          <span className="brand-mark" aria-hidden /> Your Ayurveda care
        </Link>
        <span className="spacer" />
        {me && <Link className="btn quiet small" to="/my/library">Herb library</Link>}
        {me && <span className="who">{me.full_name}</span>}
        {onSignOut && <button className="btn quiet small" onClick={onSignOut}>Sign out</button>}
      </header>
      {children}
    </>
  );
}

function useNotice() {
  const [notice, setNotice] = useState<Notice | null>(null);
  useEffect(() => {
    api<Notice>("/consent-notice", { auth: false }).then(setNotice).catch(() => undefined);
  }, []);
  return notice;
}

function CodeStep({ message, mock, busy, error, onVerify, onResend, onBack }: {
  message: string; mock: boolean; busy: boolean; error: string | null;
  onVerify: (code: string) => void; onResend: () => void; onBack: () => void;
}) {
  const [code, setCode] = useState("");
  return (
    <form className="panel" onSubmit={(e) => { e.preventDefault(); onVerify(code); }}>
      <h1>Enter your code</h1>
      <p className="muted">{message}</p>
      <div className="field">
        <label htmlFor="c">6-digit code</label>
        <input id="c" type="text" inputMode="numeric" autoComplete="one-time-code" maxLength={6} value={code}
          onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))} required />
      </div>
      {mock && <p className="demo-hint">Demo mode: the code is <b>123456</b>.</p>}
      {error && <p className="error-text" role="alert">{error}</p>}
      <button className="btn" disabled={busy || code.length !== 6}>{busy ? "Checking…" : "Continue"}</button>
      <div className="actions-bar">
        <button type="button" className="linkish" onClick={onResend} disabled={busy}>Send a new code</button>
        <button type="button" className="linkish" onClick={onBack}>Change my details</button>
      </div>
    </form>
  );
}

const errText = (e: unknown) => (e instanceof ApiError ? e.message : "Can't reach the clinic right now. Try again shortly.");

function SignIn({ onSignedIn }: { onSignedIn: (token: string) => void }) {
  const [mode, setMode] = useState<"signin" | "register">("signin");
  const [mobile, setMobile] = useState("");
  const [sent, setSent] = useState<{ mock: boolean; message: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [profile, setProfile] = useState({ full_name: "", dob: "", gender: "" });
  const [consent, setConsent] = useState({ consultation: false, recording: true, marketing: false });
  const notice = useNotice();

  const registerBody = () => ({ mobile, ...profile, consent_consultation: consent.consultation,
    consent_recording: consent.recording, consent_marketing: consent.marketing });

  async function send(e?: FormEvent) {
    e?.preventDefault();
    setBusy(true);
    setError(null);
    try {
      setSent(mode === "signin"
        ? await api("/client-auth/start", { body: { mobile }, auth: false })
        : await api("/client-auth/register", { body: registerBody(), auth: false }));
    } catch (err) {
      setError(errText(err));
    } finally {
      setBusy(false);
    }
  }

  async function verify(code: string) {
    setBusy(true);
    setError(null);
    try {
      const r = mode === "signin"
        ? await api<{ access_token: string }>("/client-auth/verify", { body: { mobile, code }, auth: false })
        : await api<{ access_token: string }>("/client-auth/register/verify", { body: { ...registerBody(), code }, auth: false });
      onSignedIn(r.access_token);
    } catch (err) {
      setError(errText(err));
    } finally {
      setBusy(false);
    }
  }

  const mobileOk = mobile.replace(/\D/g, "").length >= 10;
  if (sent) {
    return (
      <main className="centre-page">
        <CodeStep message={sent.message} mock={sent.mock} busy={busy} error={error} onVerify={verify}
          onResend={() => send()} onBack={() => { setSent(null); setError(null); }} />
      </main>
    );
  }
  return (
    <main className="centre-page">
      <form className="panel wide" onSubmit={send}>
        <div className="tabs" role="tablist">
          <button type="button" role="tab" aria-selected={mode === "signin"} onClick={() => setMode("signin")}>Sign in</button>
          <button type="button" role="tab" aria-selected={mode === "register"} onClick={() => setMode("register")}>New here? Register</button>
        </div>
        <h1>{mode === "signin" ? "Your consultations" : "Register for an online consultation"}</h1>
        <p className="muted">{mode === "signin"
          ? "Sign in with your mobile number to consult from home, see your wellness plans and chat with the clinic."
          : "An AI assistant asks about your health and constitution; a registered Vaidya reviews your plan before you see it."}</p>
        <div className="field">
          <label htmlFor="m">Mobile number</label>
          <input id="m" type="tel" inputMode="numeric" autoComplete="tel-national" placeholder="10-digit mobile number"
            value={mobile} onChange={(e) => setMobile(e.target.value)} required />
        </div>
        {mode === "register" && (
          <>
            <div className="field">
              <label htmlFor="n">Full name</label>
              <input id="n" autoComplete="name" value={profile.full_name} required minLength={2}
                onChange={(e) => setProfile({ ...profile, full_name: e.target.value })} />
            </div>
            <div className="field-row">
              <div className="field">
                <label htmlFor="d">Date of birth</label>
                <input id="d" type="date" value={profile.dob} required max={new Date().toISOString().slice(0, 10)}
                  onChange={(e) => setProfile({ ...profile, dob: e.target.value })} />
              </div>
              <div className="field">
                <label htmlFor="g">Gender</label>
                <select id="g" value={profile.gender} required onChange={(e) => setProfile({ ...profile, gender: e.target.value })}>
                  <option value="">Choose…</option>
                  <option value="female">Female</option>
                  <option value="male">Male</option>
                  <option value="other">Other</option>
                </select>
              </div>
            </div>
            <fieldset className="consent">
              <legend>Your consent{notice ? ` (privacy notice ${notice.version})` : ""}</legend>
              {notice && <p className="tiny">{notice.summary}</p>}
              {(notice?.purposes ?? []).map((p) => (
                <label key={p.key} className="check">
                  <input type="checkbox" checked={consent[p.key as keyof typeof consent] ?? false}
                    onChange={(e) => setConsent({ ...consent, [p.key]: e.target.checked })} />
                  <span>{p.text}{p.required ? " (required)" : " (optional)"}</span>
                </label>
              ))}
            </fieldset>
            <p className="tiny">Not for emergencies. If you have chest pain, difficulty breathing, fainting or thoughts of
              harming yourself, call 112 now.</p>
          </>
        )}
        {error && <p className="error-text" role="alert">{error}</p>}
        <button className="btn" disabled={busy || !mobileOk || (mode === "register"
          && (!consent.consultation || !profile.full_name.trim() || !profile.dob || !profile.gender))}>
          {busy ? "Sending…" : "Send me a code"}
        </button>
      </form>
    </main>
  );
}

function PrakritiCard({ p }: { p: NonNullable<Me["prakriti"]> }) {
  return (
    <section className="section prakriti-card" aria-labelledby="pk-h">
      <h3 id="pk-h">Your Prakriti</h3>
      <p><strong>{p.type_label}</strong> <span className="tiny">from your consultation on {new Date(p.date).toLocaleDateString("en-GB")}</span></p>
      <div className="dosha-mini">
        {(["vata", "pitta", "kapha"] as const).map((d) => (
          <span key={d} className={`dosha-chip dosha-${d}`}>{d.charAt(0).toUpperCase() + d.slice(1)} {p.percent?.[d] ?? 0}%</span>
        ))}
      </div>
    </section>
  );
}

function Consents({ token, me, onChange }: { token: string; me: Me; onChange: () => void }) {
  const notice = useNotice();
  const [busy, setBusy] = useState(false);
  const active = new Set(me.consents.map((c) => c.purpose));
  async function toggle(purpose: string, on: boolean) {
    setBusy(true);
    try {
      await api(on ? "/me/consents" : "/me/consents/withdraw", { token, body: { purposes: [purpose] } });
      onChange();
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="section" aria-labelledby="cs-h">
      <h3 id="cs-h">Your consent</h3>
      <p className="tiny">You can change these at any time. Withdrawing doesn't delete records the clinic must keep by law;
        to ask for your data to be corrected or erased, write to the clinic below.</p>
      <ul className="consent-list">
        {(notice?.purposes ?? []).map((p) => (
          <li key={p.key}>
            <label className="check">
              <input type="checkbox" checked={active.has(p.key)} disabled={busy} onChange={(e) => toggle(p.key, e.target.checked)} />
              <span>{p.text}</span>
            </label>
          </li>
        ))}
      </ul>
    </section>
  );
}

function StartConsultation({ token, me }: { token: string; me: Me }) {
  const nav = useNavigate();
  const [open, setOpen] = useState<Consultation[]>([]);
  const [agree, setAgree] = useState(me.consents.some((c) => c.purpose === "consultation"));
  const [recording, setRecording] = useState(me.consents.some((c) => c.purpose === "recording"));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api<{ consultations: Consultation[] }>("/me/consultations", { token })
      .then((r) => setOpen(r.consultations.filter((c) => c.open))).catch(() => undefined);
  }, [token]);

  async function start() {
    setBusy(true);
    setError(null);
    try {
      const first = await api<TurnPayload>("/me/consultations", { token, body: { consent_consultation: agree, consent_recording: recording } });
      nav(`/my/consult/${first.conversation_id}`, { state: { first } });
    } catch (e) {
      setError(errText(e));
      setBusy(false);
    }
  }

  if (!me.online_consultations) {
    return <section className="section"><p className="muted">Online consultations aren't available just now. Please visit the clinic.</p></section>;
  }
  return (
    <section className="section start-consult" aria-labelledby="sc-h">
      <h3 id="sc-h">Consult from home</h3>
      {open.map((c) => (
        <p key={c.id}>
          <Link className="btn small" to={`/my/consult/${c.id}`}>Continue your consultation</Link>
          <span className="tiny"> started {new Date(c.started_at).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" })}</span>
        </p>
      ))}
      <p className="muted">About 10 minutes: your concern, your health history, and questions about your constitution and how
        you feel these days. A registered Vaidya reviews the plan before you see it.</p>
      <label className="check">
        <input type="checkbox" checked={agree} onChange={(e) => setAgree(e.target.checked)} />
        <span>I agree to an AI-assisted consultation reviewed by a registered Ayurvedic practitioner. (required)</span>
      </label>
      <label className="check">
        <input type="checkbox" checked={recording} onChange={(e) => setRecording(e.target.checked)} />
        <span>Keep the conversation in my record for my care and quality review. (optional)</span>
      </label>
      <p className="tiny">Not for emergencies: for chest pain, breathing difficulty or thoughts of self-harm call 112.</p>
      {error && <p className="error-text" role="alert">{error}</p>}
      <button className="btn" onClick={start} disabled={busy || !agree}>{busy ? "Starting…" : "Start a new consultation"}</button>
    </section>
  );
}

export function MyPortal() {
  const { token, me, signIn, signOut, reload } = useClient();
  if (!token) return <Frame me={null}><SignIn onSignedIn={signIn} /></Frame>;
  return (
    <Frame me={me} onSignOut={signOut}>
      <main className="my-page">
        <div className="my-head">
          <h1>{me ? `Namaste, ${me.first_name}` : "Namaste"}</h1>
          <p className="muted">Consult from home, see your wellness plans and therapy bookings, and chat with the clinic.</p>
        </div>
        <div className="my-body">
          {me && <StartConsultation token={token} me={me} />}
          {me?.prakriti && <PrakritiCard p={me.prakriti} />}
          <HistoryPanel base="/me" token={token} summaryHref={(v) => `/my/visits/${v}`} />
          {me && <Consents token={token} me={me} onChange={reload} />}
        </div>
      </main>
    </Frame>
  );
}

/** A consultation the patient runs on their own device (same screen as the clinic device, patient's token). */
export function MyConsultation() {
  const { token, me, signIn, signOut } = useClient();
  if (!token) return <Frame me={null}><SignIn onSignedIn={signIn} /></Frame>;
  return <Session patientToken={token} header={<Frame me={me} onSignOut={signOut} />} />;
}

export function MyVisitSummary() {
  const { visitId } = useParams<{ visitId: string }>();
  const { token, me, signIn, signOut } = useClient();
  const [s, setS] = useState<any>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!token) return;
    api(`/me/visits/${visitId}/summary`, { token }).then(setS)
      .catch((e) => setError(e instanceof ApiError ? e.message : "Couldn't load that plan."));
  }, [token, visitId]);
  if (!token) return <Frame me={null}><SignIn onSignedIn={signIn} /></Frame>;
  return (
    <Frame me={me} onSignOut={signOut}>
      <main className="summary-page">
        <div className="no-print summary-back"><Link className="btn quiet small" to="/my">‹ Back to your consultations</Link></div>
        {s ? <Letter s={s} /> : <p className={error ? "error-text" : "muted"}>{error ?? "Loading…"}</p>}
      </main>
    </Frame>
  );
}

export { Frame as PatientFrame };
