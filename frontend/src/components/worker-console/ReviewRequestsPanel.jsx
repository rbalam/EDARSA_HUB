import React, { useCallback, useEffect, useState } from "react";
import { Send, Lock, CheckCircle2 } from "lucide-react";
import { toast } from "sonner";
import { govGet, govPost } from "./governanceApi";

const STATUS_STYLE = {
  LISTA: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  BLOQUEADA: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  REGISTRADA: "bg-sky-500/15 text-sky-300 border-sky-500/30",
};

const RequestCard = ({ item, onSubmitted }) => {
  const [busy, setBusy] = useState(false);
  const slug = item.target_domain.toLowerCase();

  const submit = async () => {
    setBusy(true);
    try {
      const res = await govPost(`/review-requests/${encodeURIComponent(item.request_key)}/submit`);
      toast.success(`Solicitud presentada a ${item.target_domain}: ${res.handoff_id || res.job_id || res.status}`);
      onSubmitted();
    } catch (e) {
      toast.error(e.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <article className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4" data-testid={`wc-review-request-${slug}`}>
      <div className="flex flex-wrap items-center gap-2 mb-2">
        <span className="font-semibold text-zinc-100">{item.target_domain}</span>
        <span className={`text-xs px-2 py-0.5 rounded-full border ${STATUS_STYLE[item.status]}`} data-testid={`wc-review-request-status-${slug}`}>
          {item.status}
        </span>
        <span className="font-mono text-[11px] text-zinc-500 break-all">{item.request_key}</span>
      </div>
      <p className="text-sm text-zinc-300 mb-2">{item.objective}</p>
      {item.blockers.length > 0 && (
        <p className="text-xs text-amber-300 mb-2" data-testid={`wc-review-request-blockers-${slug}`}>
          Bloqueada por: {item.blockers.map((b) => b.handoff_id).join(", ")}
        </p>
      )}
      {item.status === "REGISTRADA" ? (
        <p className="text-xs text-sky-300 inline-flex items-center gap-1">
          <CheckCircle2 size={14} /> Registrada como {item.handoff_id}
        </p>
      ) : (
        <button
          type="button"
          onClick={submit}
          disabled={busy || item.status === "BLOQUEADA"}
          data-testid={`wc-review-request-submit-${slug}`}
          className="inline-flex items-center gap-2 px-3 py-1.5 rounded-lg text-sm bg-emerald-600 text-white hover:bg-emerald-500 disabled:bg-zinc-800 disabled:text-zinc-500 transition-colors"
        >
          {item.status === "BLOQUEADA" ? <Lock size={14} /> : <Send size={14} />}
          {busy ? "Presentando…" : "Presentar revisión"}
        </button>
      )}
    </article>
  );
};

export const ReviewRequestsPanel = ({ refreshKey }) => {
  const [items, setItems] = useState(null);
  const [error, setError] = useState("");

  const load = useCallback(() => {
    govGet("/review-requests")
      .then((d) => {
        setItems(d.items || []);
        setError("");
      })
      .catch((e) => setError(e.message));
  }, []);

  useEffect(load, [load, refreshKey]);

  return (
    <section aria-labelledby="wc-review-requests-heading" data-testid="wc-review-requests-panel" className="space-y-3">
      <h2 id="wc-review-requests-heading" className="text-base font-semibold text-zinc-100">Solicitudes de revisión preparadas</h2>
      {error && <p className="text-sm text-red-400" data-testid="wc-review-requests-error">{error}</p>}
      {!items && !error && <p className="text-sm text-zinc-500">Cargando…</p>}
      <div className="grid gap-3 lg:grid-cols-2">
        {(items || []).map((it) => (
          <RequestCard key={it.request_key} item={it} onSubmitted={load} />
        ))}
      </div>
    </section>
  );
};
