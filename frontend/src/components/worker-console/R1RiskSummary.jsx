import React from "react";

const LEVEL_CLS = { BAJO: "text-emerald-300", MEDIO: "text-sky-300", ALTO: "text-amber-300", CRITICO: "text-red-400" };
const TIMING_ES = { PREVIA: "previa", POSTERIOR: "posterior", NO_REQUERIDA: "no requerida" };

export const R1RiskSummary = ({ risk, model, environment }) => {
  if (!risk) return null;
  const f = risk.factors || {};
  const req = risk.requirements || {};
  return (
    <div className="rounded-lg border border-zinc-800 bg-zinc-950/60 p-3 text-xs text-zinc-300 space-y-1" data-testid="wc-r1-risk">
      <p>
        Modelo: <strong className="text-zinc-100" data-testid="wc-r1-model">{model === "CAPAS" ? "Por capas (QA aislado)" : "Vigente para Producción"}</strong>
        <span className="text-zinc-500"> · entorno {environment}</span>
        <span className="text-zinc-500"> · riesgo </span>
        <strong className={LEVEL_CLS[risk.level] || "text-zinc-100"} data-testid="wc-r1-risk-level">{risk.level}</strong>
      </p>
      <p className="text-zinc-400">
        Privilegios: {f.privilegios} · controles {f.modifica_controles ? "modificados" : "sin cambio"} · sensibilidad {f.sensibilidad} · {f.reversible ? "reversible" : "irreversible"} · dominios {(f.dominios || []).join(", ")}
      </p>
      <p className="text-zinc-400">
        Revisión SEC_RBAC {TIMING_ES[req.independent_security_review]} · revisión técnica de dominio {TIMING_ES[req.domain_technical_review]} · separación revisor/ejecutor {req.reviewer_executor_separation ? "sí" : "no"}
      </p>
      <p className="text-zinc-500">El clasificador orienta la decisión: no concede permisos ni reduce requisitos.</p>
    </div>
  );
};
