import { useEffect, useState } from "react";
import { api } from "../lib/api";
import type { DoshaSummary, PlanGroup, PlanItem } from "../lib/types";
import { DoshaProfile, PlanGroups } from "./Chrome";

interface Results {
  visit_id: string;
  stage: string;
  channel: "clinic" | "online";
  dosha: DoshaSummary | null;
  prakriti: string | null;
  concerns: { key: string; label: string }[];
  plan: { status: string; items?: PlanItem[]; groups?: PlanGroup[]; warnings?: string[];
    excluded?: { name: string; reason: string }[]; hidden?: boolean } | null;
  disclaimer: string;
}

/** Prakriti/Vikriti and the plan for the person in the consultation (clinic device or their own phone). */
export default function ResultsPanel({ conversationId, version, token }: { conversationId: string; version: number;
  token?: string | null }) {
  const [r, setR] = useState<Results | null>(null);
  useEffect(() => {
    api<Results>(`/conversations/${conversationId}/results`, token !== undefined ? { token } : {}).then(setR)
      .catch(() => undefined);
  }, [conversationId, version, token]);

  if (!r) return <div className="results"><p className="muted">Loading results…</p></div>;
  const approved = r.plan?.status === "approved";
  return (
    <div className="results">
      <section className="section" aria-labelledby="d-h">
        <h2 id="d-h">Your Prakriti and Vikriti</h2>
        <DoshaProfile dosha={r.dosha} />
        {!!r.concerns.length && (
          <p className="tiny">What you came in for: {r.concerns.map((c) => c.label).join(", ")}.</p>
        )}
        <p className="tiny">Worked out from your answers by the clinic's rules, for the Vaidya to confirm. It is a guide,
          not a diagnosis.</p>
      </section>

      {r.plan && (
        <section className="section" aria-labelledby="p-h">
          <div style={{ display: "flex", gap: "0.75rem", alignItems: "center", flexWrap: "wrap" }}>
            <h2 id="p-h">{approved ? "Your wellness plan" : "Draft wellness plan"}</h2>
            {approved ? <span className="approved-stamp">Vaidya approved</span>
              : <span className="draft-stamp">Draft — awaiting the Vaidya</span>}
          </div>
          {r.plan.hidden ? (
            <p className="muted">Your Vaidya will review the plan before you see it.</p>
          ) : (
            <>
              <PlanGroups groups={r.plan.groups} items={r.plan.items} />
              {!approved && <p className="tiny">Only the Vaidya can add herbal formulations, after reviewing your answers.</p>}
              {!!r.plan.excluded?.length && (
                <p className="tiny">Left out for your safety: {r.plan.excluded.map((e) => `${e.name} (${e.reason})`).join("; ")}.</p>
              )}
              {!!r.plan.warnings?.length && <ul className="note-list">{r.plan.warnings.map((w) => <li key={w}>{w}</li>)}</ul>}
            </>
          )}
        </section>
      )}
      <p className="tiny">{r.disclaimer}</p>
    </div>
  );
}
