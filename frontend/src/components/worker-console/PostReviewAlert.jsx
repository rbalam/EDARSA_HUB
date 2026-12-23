import React, { useEffect, useState } from "react";
import { Clock } from "lucide-react";
import { govGet } from "./governanceApi";

export const PostReviewAlert = ({ onOpen }) => {
  const [items, setItems] = useState([]);
  useEffect(() => {
    govGet("/r1").then((d) => setItems((d.post_reviews || []).filter((p) => p.status !== "COMPLETADA"))).catch(() => setItems([]));
  }, []);
  if (items.length === 0) return null;
  const overdue = items.filter((p) => p.status === "VENCIDA").length;
  return (
    <div role="status" data-testid="wc-post-review-alert"
      className={`flex flex-wrap items-center gap-3 rounded-xl border px-4 py-3 ${overdue ? "border-red-500/40 bg-red-500/10" : "border-sky-500/40 bg-sky-500/10"}`}>
      <Clock size={18} className={overdue ? "text-red-300" : "text-sky-300"} />
      <p className="text-sm text-zinc-100 flex-1">
        <strong data-testid="wc-post-review-alert-count">{items.length}</strong> revisión(es) posterior(es) de R1 pendiente(s)
        {overdue > 0 && <span className="text-red-300"> · {overdue} vencida(s)</span>}.
      </p>
      <button type="button" onClick={onOpen} data-testid="wc-post-review-alert-open"
        className="px-3 py-1.5 rounded-lg text-sm bg-zinc-800 text-zinc-100 hover:bg-zinc-700 transition-colors">
        Revisar
      </button>
    </div>
  );
};
