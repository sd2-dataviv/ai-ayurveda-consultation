import { useEffect, useState, type ReactNode } from "react";
import { Link, NavLink } from "react-router-dom";
import { fetchBlobUrl } from "../lib/api";
import { useAuth } from "../lib/auth";
import type { Appointment, Dosha, DoshaSummary, PlanGroup, PlanItem, SectionProgress, Stage } from "../lib/types";

export function TopBar({ children }: { children?: ReactNode }) {
  const { user, logout } = useAuth();
  return (
    <header className="topbar">
      <Link to="/" className="brand" style={{ textDecoration: "none", color: "inherit" }}>
        <span className="brand-mark" aria-hidden /> Ayurveda consultation
      </Link>
      {children}
      <span className="spacer" />
      {user && !children && user.role !== "operator" && (
        <nav className="topnav" aria-label="Sections">
          <NavLink to="/doctor">Review queue</NavLink>
          <NavLink to="/ot">Therapy rooms</NavLink>
          <NavLink to="/library">Herb library</NavLink>
        </nav>
      )}
      {user && (
        <>
          <span className="who">{user.full_name}</span>
          <button className="btn quiet small" onClick={logout}>Sign out</button>
        </>
      )}
    </header>
  );
}

const RAIL: { stage: Stage; label: string }[] = [
  { stage: "identify", label: "Identify" },
  { stage: "concern", label: "Concern" },
  { stage: "assess", label: "Questions" },
  { stage: "analyse", label: "Prakriti" },
  { stage: "recommend", label: "Plan" },
  { stage: "approval", label: "Vaidya review" },
  { stage: "booking", label: "Book therapy" },
  { stage: "wrap_up", label: "Wrap up" },
];

export function StageRail({ step }: { step: number | null }) {
  const current = step ?? 0;
  return (
    <ol className="rail" aria-label="Consultation steps">
      {RAIL.map((r, i) => {
        const n = i + 1;
        const cls = n < current || current > RAIL.length ? "done" : n === current ? "now" : "";
        return (
          <li key={r.stage} className={cls} aria-current={n === current ? "step" : undefined}>
            <span className="n">{n}</span>
            <span className="label">{r.label}</span>
          </li>
        );
      })}
    </ol>
  );
}

export function BlobImage({ path, alt, token, auth }: { path: string; alt: string; token?: string | null; auth?: boolean }) {
  const [src, setSrc] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let url: string | null = null;
    let alive = true;
    setFailed(false);
    fetchBlobUrl(path, { token, auth }).then((u) => {
      url = u;
      if (alive) setSrc(u);
    }).catch(() => alive && setFailed(true));
    return () => {
      alive = false;
      if (url) URL.revokeObjectURL(url);
    };
  }, [path, token, auth]);
  return src ? <img src={src} alt={alt} /> : <img alt={failed ? `${alt} (couldn't load)` : alt} />;
}

/** History → Prakriti → Vikriti progress while the questionnaire is answered. */
export function SectionSteps({ sections, current }: { sections: SectionProgress[]; current?: string | null }) {
  return (
    <ol className="sections" aria-label="Questionnaire parts">
      {sections.map((sec) => {
        const done = sec.total > 0 && sec.done >= sec.total;
        return (
          <li key={sec.key} className={done ? "done" : sec.key === current ? "now" : ""}
            aria-current={sec.key === current ? "step" : undefined}>
            <span className="label">{sec.label}</span>
            <span className="count">{done ? "✓" : `${sec.done}/${sec.total}`}</span>
          </li>
        );
      })}
    </ol>
  );
}

const DOSHA_NAMES: Record<Dosha, string> = { vata: "Vata", pitta: "Pitta", kapha: "Kapha" };
const DOSHA_ORDER: Dosha[] = ["vata", "pitta", "kapha"];

/** Prakriti (constitution) as three bars, plus the current imbalance (Vikriti) and agni. */
export function DoshaProfile({ dosha, compact = false }: { dosha: DoshaSummary | null | undefined; compact?: boolean }) {
  if (!dosha?.prakriti && !dosha?.vikriti) return null;
  const p = dosha.prakriti;
  const v = dosha.vikriti;
  return (
    <div className="dosha">
      {p && (
        <>
          <div className="dosha-type">
            <strong>{p.type_label ?? "Not enough answers"}</strong>
            <span>Prakriti (constitution)</span>
          </div>
          <div className="findings">
            {DOSHA_ORDER.map((d) => (
              <div key={d} className={`finding${p.dominant?.includes(d) ? " raised" : ""}`}>
                <span className="name">{DOSHA_NAMES[d]}</span>
                <span className="bar" role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={p.percent?.[d] ?? 0}
                  aria-label={`${DOSHA_NAMES[d]}: ${p.percent?.[d] ?? 0}%`}>
                  <i className={`dosha-${d}`} style={{ width: `${p.percent?.[d] ?? 0}%` }} />
                </span>
                <span className="score">{p.percent?.[d] ?? 0}%</span>
              </div>
            ))}
          </div>
        </>
      )}
      {v && !compact && (
        <div className="facts">
          <div className="fact"><strong>{v.aggravated.length ? v.aggravated_label : "Balanced"}</strong>
            <span>Out of balance now (Vikriti)</span></div>
          {v.agni_label && <div className="fact"><strong style={{ textTransform: "capitalize" }}>{v.agni_label}</strong>
            <span>Digestion (agni)</span></div>}
        </div>
      )}
      {(p?.low_confidence || v?.low_confidence) && (
        <p className="tiny">Some answers were skipped or close together, so the Vaidya will look at this carefully.</p>
      )}
    </div>
  );
}

const KIND: Record<string, string> = {
  diet: "Diet", lifestyle: "Lifestyle", yoga: "Yoga & breathing", therapy: "Therapy", formulation: "Herbal formulation",
  doctor_consult: "Consultation",
};

export function PlanList({ items }: { items: Partial<PlanItem>[] }) {
  return (
    <div className="plan">
      {items.map((i, idx) => (
        <div className={`plan-item${i.kind === "formulation" ? " rx" : ""}`} key={`${i.name}-${idx}`}>
          <div>
            <div className="kind">{KIND[i.kind ?? ""] ?? i.kind}</div>
            <strong>{i.name}</strong>
          </div>
          <div className="qty">{i.sessions && i.sessions > 1 ? `${i.sessions} sessions` : ""}</div>
          {(i.reason || i.instructions) && (
            <div className="why">{[i.reason, i.instructions].filter(Boolean).join(" ")}</div>
          )}
        </div>
      ))}
    </div>
  );
}

/** The plan in reading order: diet, lifestyle, yoga, therapies, consultations, then formulations. */
export function PlanGroups({ groups, items }: { groups?: PlanGroup[]; items?: Partial<PlanItem>[] }) {
  const list = groups ?? groupPlan(items ?? []);
  return (
    <div className="plan-groups">
      {list.map((g) => (
        <section key={g.kind} className="plan-group" aria-label={g.label}>
          <h3>{g.label}</h3>
          <PlanList items={g.items} />
          {g.kind === "formulation" && (
            <p className="tiny">Prescribed by your Vaidya. Take only as they direct; tell them about any other medicines.</p>
          )}
        </section>
      ))}
    </div>
  );
}

const GROUP_ORDER: [string, string][] = [
  ["diet", "Diet"], ["lifestyle", "Lifestyle"], ["yoga", "Yoga & breathing"], ["therapy", "Therapies"],
  ["doctor_consult", "Consultations"], ["formulation", "Herbal formulations"],
];

export function groupPlan(items: Partial<PlanItem>[]): PlanGroup[] {
  return GROUP_ORDER.map(([kind, label]) => ({ kind, label, items: items.filter((i) => i.kind === kind) } as PlanGroup))
    .filter((g) => g.items.length);
}

/** Fixed emergency guidance (never AI text). */
export function EmergencyBanner({ message }: { message: string }) {
  return (
    <div className="banner emergency" role="alert">
      <strong>Urgent:</strong> {message}
    </div>
  );
}

export function Appointments({ items }: { items: Partial<Appointment>[] }) {
  const live = items.filter((a) => a.status !== "cancelled");
  if (!live.length) return null;
  return (
    <ul className="appts">
      {live.map((a, i) => (
        <li key={`${a.procedure}-${i}`} className={a.status}>
          <span className="when">{(a.status === "confirmed" || a.status === "tentative") && a.label ? a.label : "To be booked"}
            {a.status === "tentative" && <span className="tiny"> · to be confirmed</span>}</span>
          <span className="what"><strong>{a.procedure}</strong>
            {a.sessions_total && a.sessions_total > 1 ? `, session ${a.session_index} of ${a.sessions_total}` : ""}</span>
          <span className="where">{a.status === "confirmed" || a.status === "tentative" ? a.room_name : "The front desk will call you"}</span>
        </li>
      ))}
    </ul>
  );
}

export function formatDate(iso: string | null | undefined) {
  if (!iso) return "";
  return new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" });
}
