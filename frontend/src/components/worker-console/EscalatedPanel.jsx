import React, { useCallback, useEffect, useState } from "react";
import { AlertTriangle } from "lucide-react";
import { govGet } from "./governanceApi";
import { DecisionForm, DECISION_LABELS } from "./DecisionForm";
import { RecommendationNote } from "./RecommendationNote";

const EscalatedRow = ({ item, onChanged }) => {
  const [action, setAction] = useState(null);
  const blocking = item.blocks_requests.length > 0;
  return (
    <article
      className={`rounded-xl border p-4 ${blocking ? "border-amber-500/40 bg-amber-500/5" : "border-zinc-800 bg-zinc-900/60"}`}
      data-testid={`wc-escalated-${item.handoff_id}`}
    >
      <div className="flex flex-wrap items-center gap-2 mb-1">
        <span className="font-mono text-xs text-zinc-200 break-all">{item.handoff_id}</span>
        {blocking && (
          <span className="inline-flex items-center gap-1 text-xs px-2 py-0.5 rounded-full bg-amber-500/20 text-amber-300" data-testid={`wc-escalated-blocking-${item.handoff_id}`}>
            <AlertTriangle size={12} /> Bloquea {item.blocks_requests.length} solicitud(es)
          </span>
        )}
      </div>
      <p className="text-xs text-zinc-400 mb-1">
        {item.source_domain} → {item.target_domain} · {item.requested_capability || "sin capacidad"} · {String(item.created_at_utc || "").slice(0, 10)}
      </p>
      {item.reason && <p className="text-sm text-zinc-300 mb-2">{item.reason}</p>}
      {item.review_pending_without_executor === true && (
        <div className="rounded-lg border border-amber-500/30 p-3 mb-3 text-sm text-zinc-300" data-testid="wc-review-pending-without-executor">
          <p className="font-medium text-amber-300">Revisión humana pendiente · sin ejecutor técnico</p>
          <p>Dominio responsable: {item.owner_domain || item.target_domain || "Por determinar"}. No hay resultado vinculado ni aprobación registrada por esta vista.</p>
          {(item.acceptance_criteria || []).length > 0 && (
            <ul className="list-disc pl-5 mt-2 space-y-1">
              {item.acceptance_criteria.map((criterion, index) => <li key={index}>{criterion}</li>)}
            </ul>
          )}
        </div>
      )}
      <RecommendationNote item={item} />
      <div className="flex flex-wrap gap-2">
        {Object.keys(DECISION_LABELS).map((a) => (
          <button
            key={a}
            type="button"
            onClick={() => setAction(action === a ? null : a)}
            aria-pressed={action === a}
            data-testid={`wc-escalated-${a.toLowerCase()}-${item.handoff_id}`}
            className={`px-3 py-1 rounded-lg text-xs transition-colors ${action === a ? "bg-emerald-600 text-white" : "bg-zinc-800 text-zinc-200 hover:bg-zinc-700"} ${item.recommendation?.action === a ? "ring-1 ring-sky-400" : ""}`}
          >
            {DECISION_LABELS[a]}
          </button>
        ))}
      </div>
      {action && (
        <DecisionForm handoff={item} action={action} onCancel={() => setAction(null)} onDone={() => { setAction(null); onChanged(); }} />
      )}
    </article>
  );
};

export const EscalatedPanel = ({ onChanged }) => {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [onlyBlocking, setOnlyBlocking] = useState(true);

  const load = useCallback(() => {
    govGet("/escalated").then((d) => { setData(d); setError(""); }).catch((e) => setError(e.message));
  }, []);
  useEffect(load, [load]);

  const changed = () => { load(); onChanged(); };
  const items = (data?.items || []).filter((i) => !onlyBlocking || i.blocks_requests.length > 0 || i.review_pending_without_executor === true);

  return (
    <section aria-labelledby="wc-escalated-heading" data-testid="wc-escalated-panel" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="wc-escalated-heading" className="text-base font-semibold text-zinc-100">
          Expedientes escalados <span className="text-zinc-500 text-sm" data-testid="wc-escalated-count">({data?.items?.length ?? "…"})</span>
        </h2>
        <label className="inline-flex items-center gap-2 text-sm text-zinc-300">
          <input type="checkbox" checked={onlyBlocking} onChange={(e) => setOnlyBlocking(e.target.checked)} data-testid="wc-escalated-only-blocking-toggle" />
          Bloqueos y revisiones sin ejecutor
        </label>
      </div>
      {error && <p className="text-sm text-red-400" data-testid="wc-escalated-error">{error}</p>}
      {data && items.length === 0 && <p className="text-sm text-zinc-500" data-testid="wc-escalated-empty">No hay expedientes en esta vista.</p>}
      <div className="space-y-3">
        {items.map((it) => <EscalatedRow key={it.handoff_id} item={it} onChanged={changed} />)}
      </div>
    </section>
  );
};
