import { useEffect, useMemo, useState } from "react";
import { TopBar } from "../components/Chrome";
import { api, ApiError } from "../lib/api";
import { PatientFrame, useClient } from "./MyPortal";

interface LibraryItem {
  id: string;
  name: string;
  description: string;
  doshas: string[];
  concerns: string[];
  cautions: string[];
  interactions: string[];
  ingredients: string[];
  prescriber_only: boolean;
  how_used: string | null;
  note: string | null;
}
interface LibraryData { groups: { kind: string; label: string; items: LibraryItem[] }[]; disclaimer: string }

const words = (xs: string[]) => xs.map((x) => x.replace(/_/g, " ")).join(", ");

function LibraryBody({ token }: { token?: string | null }) {
  const [data, setData] = useState<LibraryData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [kind, setKind] = useState<string>("formulation");
  useEffect(() => {
    api<LibraryData>("/library", token !== undefined ? { token } : {}).then(setData)
      .catch((e) => setError(e instanceof ApiError ? e.message : "Couldn't load the library."));
  }, [token]);
  const group = data?.groups.find((g) => g.kind === kind) ?? data?.groups[0];
  const items = useMemo(() => {
    const t = q.trim().toLowerCase();
    return (group?.items ?? []).filter((i) => !t || `${i.name} ${i.description} ${i.concerns.join(" ")}`.toLowerCase().includes(t));
  }, [group, q]);

  if (!data) return <p className={error ? "error-text" : "muted"}>{error ?? "Loading…"}</p>;
  return (
    <>
      <div className="tabs" role="tablist">
        {data.groups.map((g) => (
          <button key={g.kind} role="tab" aria-selected={group?.kind === g.kind} onClick={() => setKind(g.kind)}>{g.label}</button>
        ))}
      </div>
      <div className="field" style={{ maxWidth: 360 }}>
        <label htmlFor="lq">Search</label>
        <input id="lq" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Name, use or concern" />
      </div>
      <div className="library-grid">
        {items.map((i) => (
          <article key={i.id} className="library-card">
            <header>
              <strong>{i.name}</strong>
              {i.prescriber_only && <span className="pill">Vaidya only</span>}
            </header>
            <p>{i.description}</p>
            {!!i.doshas.length && <p className="tiny">Helps balance: {words(i.doshas)}</p>}
            {!!i.concerns.length && <p className="tiny">Used for: {words(i.concerns)}</p>}
            {i.how_used && <p className="tiny">How: {i.how_used}</p>}
            {!!i.ingredients.length && <p className="tiny">Contains: {words(i.ingredients)}</p>}
            {!!i.cautions.length && <p className="tiny caution">Not suitable with: {words(i.cautions)}</p>}
            {!!i.interactions.length && <p className="tiny caution">May interact with: {words(i.interactions)} medicines</p>}
            {i.note && <p className="tiny"><strong>{i.note}</strong></p>}
          </article>
        ))}
        {!items.length && <p className="muted">Nothing matches.</p>}
      </div>
      <p className="tiny">{data.disclaimer}</p>
    </>
  );
}

/** Staff: the herb and wellness library (read-only knowledge base). */
export function StaffLibrary() {
  return (
    <>
      <TopBar />
      <main className="library-page">
        <h1>Herb and wellness library</h1>
        <LibraryBody />
      </main>
    </>
  );
}

/** Patients: the same library, signed in on their phone. */
export function PatientLibrary() {
  const { token, me, signOut } = useClient();
  return (
    <PatientFrame me={me} onSignOut={token ? signOut : undefined}>
      <main className="library-page">
        <h1>Herb and wellness library</h1>
        {token ? <LibraryBody token={token} /> : <p className="muted">Sign in on the <a href="/my">My consultations</a> page first.</p>}
      </main>
    </PatientFrame>
  );
}
