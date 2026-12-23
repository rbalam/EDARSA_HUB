import React from "react";
import { Clock } from "lucide-react";

const STATUS_CLS = { PENDIENTE: "text-amber-300", VENCIDA: "text-red-400", COMPLETADA: "text-emerald-300" };

export const R1PostReviews = ({ items, busy, onComplete }) => {
  if (!items || items.length === 0) return null;
  return (
    <div className="space-y-2" data-testid="wc-r1-post-reviews">
      <p className="text-sm font-medium text-zinc-200 inline-flex items-center gap-2"><Clock size={14} /> Revisiones posteriores</p>
      {items.map((p) => (
        <div key={p.role} className="flex flex-wrap items-center gap-3 rounded-lg border border-zinc-800 bg-zinc-950/60 p-3 text-xs" data-testid={`wc-r1-post-review-${p.role.toLowerCase()}`}>
          <span className="text-zinc-200">{p.label}</span>
          <span className="text-zinc-500">vence {p.due_utc}</span>
          <strong className={STATUS_CLS[p.status]} data-testid={`wc-r1-post-review-status-${p.role.toLowerCase()}`}>{p.status}</strong>
          {p.reviewer && <span className="text-zinc-400">{p.reviewer}</span>}
          {p.status !== "COMPLETADA" && (
            <button type="button" disabled={!!busy} onClick={() => onComplete(p.role)}
              data-testid={`wc-r1-post-review-complete-${p.role.toLowerCase()}`}
              className="ml-auto px-3 py-1 rounded-lg bg-emerald-600 text-white hover:bg-emerald-500 disabled:bg-zinc-800 disabled:text-zinc-500 transition-colors">
              {busy === `post-${p.role}` ? "Registrando…" : "Registrar revisión"}
            </button>
          )}
        </div>
      ))}
    </div>
  );
};
