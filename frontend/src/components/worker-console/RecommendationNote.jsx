import React from "react";
import { Lightbulb } from "lucide-react";

const ACTION_TEXT = { RESOLVER: "Resolver", DEVOLVER: "Devolver", REEMPLAZAR: "Reemplazar", MANTENER: "Mantener (no decidir todavía)" };

export const RecommendationNote = ({ item }) => {
  const rec = item.recommendation;
  if (!rec) return null;
  return (
    <div className="mb-2 rounded-lg border border-sky-500/30 bg-sky-500/5 p-2 text-xs" data-testid={`wc-escalated-recommendation-${item.handoff_id}`}>
      <p className="flex items-center gap-1 text-sky-300 font-medium">
        <Lightbulb size={12} /> Recomendación: <span data-testid={`wc-escalated-recommended-action-${item.handoff_id}`}>{ACTION_TEXT[rec.action]}</span>
      </p>
      <p className="text-zinc-300 mt-1">{rec.reason}</p>
      <p className="text-zinc-500 mt-1">Antes de decidir: {rec.requires}</p>
    </div>
  );
};
