import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { AvatarStage } from "../components/AvatarStage";
import { EmergencyBanner, SectionSteps, StageRail, TopBar } from "../components/Chrome";
import HistoryPanel from "../components/HistoryPanel";
import ResultsPanel from "../components/ResultsPanel";
import { useTalkingAvatar } from "../avatar/useTalkingAvatar";
import { useVoice } from "../avatar/useVoice";
import { api, ApiError, uid } from "../lib/api";
import { speechInputSupported, useSpeechInput } from "../lib/speech";
import type { Message, TurnPayload, UiHints } from "../lib/types";

const POLL_STAGES = new Set(["approval", "handed_over", "analyse", "recommend"]);

/** One consultation screen in two modes: the clinic device (operator signed in, /session/:id) and the patient's own
 * phone (/my/consult/:id, `patientToken` set). The API decides what each may see. */
export default function Session({ patientToken, header }: { patientToken?: string | null; header?: ReactNode } = {}) {
  const { id } = useParams<{ id: string }>();
  const patient = patientToken !== undefined;
  const call = useCallback(<T,>(path: string, opts: Parameters<typeof api>[1] = {}) =>
    api<T>(path, patient ? { ...opts, token: patientToken } : opts), [patient, patientToken]);
  const location = useLocation();
  const nav = useNavigate();
  const first = (location.state as { first?: TurnPayload } | null)?.first;

  const [messages, setMessages] = useState<Message[]>(first?.messages ?? []);
  const [ui, setUi] = useState<UiHints | null>(first?.ui ?? null);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<"talk" | "results" | "history">("talk");
  const [voiceOn, setVoiceOn] = useState(true);
  const [resultsVersion, setResultsVersion] = useState(0);
  const listRef = useRef<HTMLDivElement>(null);
  const spokenRef = useRef<Set<string>>(new Set((first?.messages ?? []).map((m) => m.id)));

  // The clinic's talking avatar says the replies when it is set up and reachable. Otherwise voice-only mode does: a
  // voice orb, with the avatar's own voice from its speech engine, or the browser's voice as a last resort.
  const voice = useVoice("en-IN");
  const { speak: voiceSpeak, cancel: voiceCancel } = voice;
  // The talking avatar runs on the clinic device; at home the voice orb (browser voice) speaks instead.
  const avatar = useTalkingAvatar(ui !== null && !patient);
  const { speak: avatarSpeak, stop: avatarStop, onFallback } = avatar;
  const speaking = voice.speaking || avatar.speaking;
  const voiceOnRef = useRef(voiceOn);
  voiceOnRef.current = voiceOn;
  const say = useCallback((lines: string[]) => {
    if (!lines.length) return;
    if (!avatarSpeak(lines.join(" "))) voiceSpeak(lines.join(" "));
  }, [avatarSpeak, voiceSpeak]);
  const cancel = useCallback(() => {
    voiceCancel();
    avatarStop();
  }, [voiceCancel, avatarStop]);
  useEffect(() => onFallback((lines) => {
    if (voiceOnRef.current && lines.length) voiceSpeak(lines.join(" "));
  }), [onFallback, voiceSpeak]);

  const absorb = useCallback((payload: TurnPayload) => {
    setUi(payload.ui);
    if (payload.messages.length) {
      setMessages((prev) => {
        const seen = new Set(prev.map((m) => m.id));
        return [...prev.filter((m) => !m.id.startsWith("local-")), ...payload.messages.filter((m) => !seen.has(m.id))]
          .sort((a, b) => a.seq - b.seq);
      });
      setResultsVersion((v) => v + 1);
    }
  }, []);

  // Speak new assistant/doctor lines (voice can be turned off).
  useEffect(() => {
    const fresh = messages.filter((m) => (m.role === "assistant" || m.role === "doctor") && !spokenRef.current.has(m.id));
    fresh.forEach((m) => spokenRef.current.add(m.id));
    if (voiceOn && fresh.length) say(fresh.map((m) => m.content));
  }, [messages, voiceOn, say]);

  useEffect(() => {
    if (first && voiceOn) say(first.messages.map((m) => m.content));
    // The greeting handed over by the start page is used once. Clear it from this history entry so that coming
    // back here (e.g. Back from the summary) reloads the real conversation instead of replaying the greeting.
    if (first) nav(location.pathname, { replace: true, state: null });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Initial load (e.g. after a refresh) — the transcript is re-read from the server, never from the device.
  useEffect(() => {
    if (first || !id) return;
    call<TurnPayload>(`/conversations/${id}`).then((p) => {
      p.messages.forEach((m) => spokenRef.current.add(m.id));
      absorb(p);
    }).catch((e) => setError(e instanceof ApiError ? e.message : "Couldn't load the session."));
  }, [id, first, absorb, call]);

  // While a doctor is reviewing or has taken over, poll for their messages and decisions.
  const lastSeq = messages.filter((m) => !m.id.startsWith("local-")).reduce((mx, m) => Math.max(mx, m.seq), 0);
  // Once the client is known, check now and then for messages from the clinic (shown as a badge on History).
  const shouldPoll = !!ui && (POLL_STAGES.has(ui.stage) || ui.mode === "handed_over");
  const pollMs = shouldPoll ? 3000 : ui?.client_first_name ? 10000 : 0;
  const refresh = useCallback(() => {
    if (!id) return;
    call<TurnPayload>(`/conversations/${id}?after_seq=${lastSeq}`).then(absorb).catch(() => undefined);
  }, [id, lastSeq, absorb, call]);
  useEffect(() => {
    if (!pollMs) return;
    const t = setInterval(refresh, pollMs);
    return () => clearInterval(t);
  }, [pollMs, refresh]);

  useEffect(() => {
    listRef.current?.scrollTo({ top: listRef.current.scrollHeight });
  }, [messages, busy, tab]);

  const send = useCallback(async (raw: string) => {
    const value = raw.trim();
    if (!value || !id || busy) return;
    cancel();
    setBusy(true);
    setError(null);
    setText("");
    const cmid = uid();
    const local: Message = { id: `local-${cmid}`, seq: Number.MAX_SAFE_INTEGER, role: "user", content: value, meta: {}, created_at: "" };
    setMessages((prev) => [...prev, local]);
    try {
      // Re-sent with the same client_message_id on retry, so the server acts on it exactly once.
      let payload: TurnPayload | null = null;
      for (let attempt = 0; attempt < 2 && !payload; attempt++) {
        try {
          payload = await call<TurnPayload>(`/conversations/${id}/messages`, { body: { text: value, client_message_id: cmid } });
        } catch (e) {
          if (attempt === 1 || (e instanceof ApiError && e.status < 500)) throw e;
        }
      }
      const fresh = await call<TurnPayload>(`/conversations/${id}?after_seq=${Math.max(0, lastSeq)}`);
      absorb({ ...payload!, messages: fresh.messages });
    } catch (e) {
      setMessages((prev) => prev.filter((m) => m.id !== local.id));
      setText(value);
      setError(e instanceof ApiError ? e.message : "Message not sent. Check the connection and try again.");
    } finally {
      setBusy(false);
    }
  }, [id, busy, cancel, lastSeq, absorb, call]);

  const speech = useSpeechInput("en-IN", (t) => void send(t));

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    void send(text);
  }

  const home = patient ? "/my" : "/";
  if (!ui) {
    return (<>{header ?? <TopBar />}<main className="centre-page"><p className="muted">{error ?? "Loading the consultation…"}</p></main></>);
  }

  const handedOver = ui.mode === "handed_over";
  const inputProps = {
    tel: { inputMode: "numeric" as const, placeholder: "10-digit mobile number", autoComplete: "tel-national" },
    otp: { inputMode: "numeric" as const, placeholder: "6-digit code", autoComplete: "one-time-code", maxLength: 6 },
    date: { inputMode: "text" as const, placeholder: "DD-MM-YYYY" },
    text: { inputMode: "text" as const, placeholder: handedOver ? "Message the Vaidya" : "Type your answer" },
  }[ui.input] ?? {};

  const status = handedOver
    ? <>A Vaidya is <strong>joining</strong> the conversation</>
    : speech.listening ? <><strong>Listening…</strong> speak now</>
    : speaking ? <>Speaking</>
    : busy ? <>Thinking…</>
    : ui.client_first_name ? <>Talking with <strong>{ui.client_first_name}</strong></> : <>Tap the microphone to talk</>;

  return (
    <>
      {header ?? (
        <TopBar>
          <StageRail step={ui.step ?? (ui.stage === "handed_over" ? null : ui.steps)} />
        </TopBar>
      )}
      <main className="session">
        <section className="stagezone" aria-label="Assistant">
          <div className="mirror-wrap">
            <div style={{ display: "grid", gap: "0.9rem", justifyItems: "center", width: "100%" }}>
              <AvatarStage listening={speech.listening} speaking={speaking} handedOver={handedOver}
                avatarCanvasRef={avatar.canvasRef} showAvatar={avatar.state === "ready" || avatar.state === "resting"}
                thinking={busy} voiceLevel={voice.level}
                voiceOnly={!patient && (avatar.state === "unavailable" || avatar.state === "off")} />
              <p className="mirror-status" aria-live="polite">{status}</p>
              {ui.sections && <SectionSteps sections={ui.sections} current={ui.question?.section} />}
            </div>
          </div>
          <div className="controls">
            {speechInputSupported() ? (
              <button className={`mic${speech.listening ? " on" : ""}`} onClick={speech.listening ? speech.stop : () => { cancel(); speech.start(); }}
                aria-pressed={speech.listening} aria-label={speech.listening ? "Stop listening" : "Talk"} disabled={busy}>
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden>
                  <rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
                </svg>
              </button>
            ) : null}
            {avatar.state === "unavailable" && (
              <button className="btn quiet small" onClick={avatar.retry} title={avatar.detail}>Retry avatar</button>
            )}
            <button className="btn quiet small" onClick={() => { if (voiceOn) cancel(); setVoiceOn(!voiceOn); }} aria-pressed={voiceOn}>
              {voiceOn ? "Voice on" : "Voice off"}
            </button>
            <button className="btn quiet small" onClick={() => { cancel(); nav(home); }}>
              {patient ? "Leave (you can come back)" : "End session"}
            </button>
          </div>
        </section>

        <section className="talk" aria-label="Conversation">
          <div className="tabs" role="tablist">
            <button role="tab" aria-selected={tab === "talk"} onClick={() => setTab("talk")}>Conversation</button>
            <button role="tab" aria-selected={tab === "results"} onClick={() => setTab("results")} disabled={!ui.results_available}>
              Results{ui.results_available && tab !== "results" && <span className="badge">new</span>}
            </button>
            {(!!ui.history_count || !!ui.unread_messages) && (
              <button role="tab" aria-selected={tab === "history"} onClick={() => setTab("history")}>
                History{ui.unread_messages
                  ? <span className="badge" aria-label={`${ui.unread_messages} new messages`}>{ui.unread_messages} new</span>
                  : <span className="badge quiet">{ui.history_count}</span>}
              </button>
            )}
          </div>

          {tab === "talk" ? (
            <div ref={listRef} className="transcript" aria-live="polite">
              {messages.map((m) => (
                <div key={m.id} className={`msg ${m.role}`}>
                  {m.role === "doctor" && <div className="who-line">{m.meta?.doctor ?? "Vaidya"}</div>}
                  {m.role === "system" ? m.content : <div className="bubble">{m.content}</div>}
                </div>
              ))}
              {speech.interim && <div className="msg user interim"><div className="bubble">{speech.interim}</div></div>}
              {busy && <div className="typing">…</div>}
            </div>
          ) : tab === "history" ? (
            <HistoryPanel base={`/conversations/${id}`} {...(patient ? { token: patientToken } : {})}
              summaryHref={(v) => (patient ? `/my/visits/${v}` : `/session/${id}/history/${v}`)}
              onUnreadChange={refresh} />
          ) : (
            <ResultsPanel conversationId={id!} version={resultsVersion} {...(patient ? { token: patientToken } : {})} />
          )}

          {tab !== "history" && <div>
            {ui.emergency && <EmergencyBanner message={ui.emergency.message} />}
            {ui.stage === "approval" && !handedOver && (
              <div className="banner wait">A Vaidya is reviewing the draft plan. This page updates by itself
                {patient ? "; you can also leave and come back later." : "."}</div>
            )}
            {handedOver && !ui.emergency && (
              <div className="banner handed">A Vaidya has this consultation now. You can keep typing; they'll see it.</div>
            )}
            {ui.summary_available && ui.visit_id && ui.stage !== "booking" && (
              <div className="banner ok">
                Plan approved.{" "}
                <Link to={patient ? `/my/visits/${ui.visit_id}` : `/visits/${ui.visit_id}/summary`}
                  state={{ from: location.pathname }}>Open your wellness plan</Link>
              </div>
            )}
            <div className="composer">
              {ui.question && (
                <>
                  <div className="question-head">
                    <span>{ui.question.section_label ?? "Questions"}</span>
                    <span>{ui.question.index} of {ui.question.total}</span>
                  </div>
                  <div className="progress"><i style={{ width: `${((ui.question.index - 1) / ui.question.total) * 100}%` }} /></div>
                </>
              )}
              {ui.booking && !handedOver && (
                <div className="question-head">
                  <span>Book your therapy: <strong>{ui.booking.procedure}</strong>, about {ui.booking.duration_min} min</span>
                  {ui.booking.remaining > 1 && <span>{ui.booking.remaining} to book</span>}
                </div>
              )}
              {ui.quick_replies.length > 0 && !handedOver && (
                <div className={`chips${ui.booking ? " slots" : ""}`}>
                  {ui.quick_replies.map((q) => (
                    <button key={q} className={`chip${ui.booking && (q === "Later dates" || q === "Book later") ? " quiet" : ""}`}
                      onClick={() => send(q === "Resend code" ? "resend" : q)} disabled={busy}>{q}</button>
                  ))}
                </div>
              )}
              {error && <p className="error-text" role="alert">{error}</p>}
              <form className="send-row" onSubmit={onSubmit}>
                <label className="sr-only" htmlFor="say" style={{ position: "absolute", left: -9999 }}>Your message</label>
                <input id="say" type="text" value={text} onChange={(e) => setText(e.target.value)} disabled={busy}
                  {...inputProps} />
                <button className="btn" disabled={busy || !text.trim()}>Send</button>
              </form>
            </div>
          </div>}
        </section>
      </main>
    </>
  );
}
