import React, { useState } from "react";
import { toast } from "sonner";
import { govPost } from "./governanceApi";

const LABELS = { RESOLVER: "Resolver", DEVOLVER: "Devolver", REEMPLAZAR: "Reemplazar" };
const HELP = {
  RESOLVER: "Marca todos los criterios como cumplidos con el trabajo que ya resolvió el expediente. El Control Plane verifica su certificación.",
  DEVOLVER: "Devuelve al origen con los criterios no cumplidos y tu motivo como bloqueo.",
  REEMPLAZAR: "Retira el expediente porque otro trabajo certificado lo sustituye.",
};

export const DecisionForm = ({ handoff, action, onDone, onCancel }) => {
  const rec = handoff.recommendation;
  const [reason, setReason] = useState(rec && rec.action === action ? rec.reason : "");
  const [jobId, setJobId] = useState("");
  const [authRef, setAuthRef] = useState("");
  const [busy, setBusy] = useState(false);
  const replace = action === "REEMPLAZAR";
  const valid = reason.trim().length >= 12 && (!replace || (jobId.trim().length >= 3 && authRef.trim().length >= 3));

  const send = async (e) => {
    e.preventDefault();
    setBusy(true);
    try {
      const res = await govPost(`/escalated/${encodeURIComponent(handoff.handoff_id)}/decision`, {
        action,
        reason: reason.trim(),
        job_id: replace ? jobId.trim() : null,
        authorization_ref: replace ? authRef.trim() : null,
      });
      toast.success(`${LABELS[action]}: ${res.status || "registrado"}`);
      onDone();
    } catch (err) {
      toast.error(err.message);
    } finally {
      setBusy(false);
    }
  };

  const input = "w-full rounded-lg bg-zinc-950 border border-zinc-700 px-3 py-2 text-sm text-zinc-100 focus:outline-none focus:border-emerald-500";
  return (
    <form onSubmit={send} className="mt-3 space-y-2 rounded-lg border border-zinc-700 bg-zinc-950/60 p-3" data-testid="wc-decision-form">
      <p className="text-xs text-zinc-400">{HELP[action]}</p>
      {!replace && (
        <p className="text-xs text-zinc-500">
          Trabajo de resolución: <span className="font-mono">{handoff.resolution_job_id || "ninguno"}</span>
        </p>
      )}
      <textarea
        value={reason}
        onChange={(e) => setReason(e.target.value)}
        rows={2}
        maxLength={500}
        placeholder="Motivo (mínimo 12 caracteres)"
        aria-label="Motivo de la decisión"
        data-testid="wc-decision-reason-input"
        className={input}
      />
      {replace && (
        <>
          <input value={jobId} onChange={(e) => setJobId(e.target.value)} placeholder="Trabajo certificado que lo sustituye"
            aria-label="Trabajo sustituto" data-testid="wc-decision-job-input" className={input} />
          <input value={authRef} onChange={(e) => setAuthRef(e.target.value)} placeholder="Referencia de autorización (GO)"
            aria-label="Referencia de autorización" data-testid="wc-decision-auth-input" className={input} />
        </>
      )}
      <div className="flex gap-2">
        <button type="submit" disabled={!valid || busy} data-testid="wc-decision-submit-button"
          className="px-3 py-1.5 rounded-lg text-sm bg-emerald-600 text-white hover:bg-emerald-500 disabled:bg-zinc-800 disabled:text-zinc-500 transition-colors">
          {busy ? "Enviando…" : `Confirmar ${LABELS[action].toLowerCase()}`}
        </button>
        <button type="button" onClick={onCancel} data-testid="wc-decision-cancel-button"
          className="px-3 py-1.5 rounded-lg text-sm bg-zinc-800 text-zinc-300 hover:bg-zinc-700 transition-colors">
          Cancelar
        </button>
      </div>
    </form>
  );
};

export const DECISION_LABELS = LABELS;
