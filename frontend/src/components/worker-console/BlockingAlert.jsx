import React, { useEffect, useState } from "react";
import { AlertTriangle } from "lucide-react";
import { govGet } from "./governanceApi";

export const BlockingAlert = ({ onOpen }) => {
  const [count, setCount] = useState(0);

  useEffect(() => {
    let alive = true;
    govGet("/escalated")
      .then((d) => alive && setCount(d.blocking_count || 0))
      .catch(() => alive && setCount(0));
    return () => {
      alive = false;
    };
  }, []);

  if (!count) return null;
  return (
    <div
      role="alert"
      data-testid="wc-blocking-alert"
      className="mb-6 flex flex-col sm:flex-row sm:items-center gap-3 rounded-xl border border-amber-500/40 bg-amber-500/10 px-4 py-3 text-sm text-amber-100"
    >
      <AlertTriangle size={18} className="text-amber-400 shrink-0" aria-hidden="true" />
      <span className="flex-1">
        <strong data-testid="wc-blocking-alert-count">{count}</strong> expediente(s) escalado(s) están bloqueando
        solicitudes de revisión nuevas.
      </span>
      <button
        type="button"
        onClick={onOpen}
        data-testid="wc-blocking-alert-open"
        className="px-3 py-1.5 rounded-lg bg-amber-500 text-zinc-950 font-medium hover:bg-amber-400 transition-colors"
      >
        Ver y decidir
      </button>
    </div>
  );
};
