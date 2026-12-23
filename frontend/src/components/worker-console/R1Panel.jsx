import React, { useCallback, useEffect, useState } from "react";
import { ShieldCheck, Play, CheckCircle2 } from "lucide-react";
import { toast } from "sonner";
import { govGet, govPost } from "./governanceApi";
import { R1RiskSummary } from "./R1RiskSummary";
import { R1PostReviews } from "./R1PostReviews";

const STATE_ES = { PENDIENTE: "Pendiente de restaurar", RESTAURADO: "Restaurado", INCONSISTENTE: "Estado inconsistente: no ejecutar" };
const TIMING_ES = { PREVIA: "Antes de ejecutar", POSTERIOR: "Después de ejecutar", NO_REQUERIDA: "No requerida" };

const RoleCard = ({ r, busy, onApprove }) => (
  <div className="rounded-lg border border-zinc-800 bg-zinc-950/60 p-3" data-testid={`wc-r1-approval-${r.role.toLowerCase()}`}>
    <p className="text-sm font-medium text-zinc-200">{r.label}</p>
    <p className="text-xs text-zinc-500">{TIMING_ES[r.timing]}</p>
    {r.approval ? (
      <p className="text-xs text-emerald-300 mt-1 inline-flex items-center gap-1"><CheckCircle2 size={12} /> {r.approval.email}</p>
    ) : r.timing === "PREVIA" ? (
      <button type="button" disabled={!r.can_approve || !!busy} onClick={() => onApprove(r)}
        data-testid={`wc-r1-approve-${r.role.toLowerCase()}`}
        className="mt-2 px-3 py-1 rounded-lg text-xs bg-emerald-600 text-white hover:bg-emerald-500 disabled:bg-zinc-800 disabled:text-zinc-500 transition-colors">
        {busy === r.role ? "Registrando…" : "Aprobar"}
      </button>
    ) : null}
  </div>
);

export const R1Panel = () => {
  const [st, setSt] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [confirming, setConfirming] = useState(false);

  const load = useCallback(() => {
    govGet("/r1").then((d) => { setSt(d); setError(""); }).catch((e) => setError(e.message));
  }, []);
  useEffect(load, [load]);

  const act = async (key, path, okMsg) => {
    setBusy(key);
    try {
      await govPost(path);
      toast.success(okMsg);
      load();
    } catch (e) {
      toast.error(e.message);
    } finally {
      setBusy("");
      setConfirming(false);
    }
  };

  const vigente = st?.model !== "CAPAS";
  return (
    <section aria-labelledby="wc-r1-heading" data-testid="wc-r1-panel" className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-5 space-y-4">
      <div>
        <h2 id="wc-r1-heading" className="text-base font-semibold text-zinc-100 flex items-center gap-2">
          <ShieldCheck size={16} className="text-emerald-400" /> R1 · Restaurar 7 controles de doble autorización
        </h2>
        <p className="text-xs text-zinc-400 mt-1" data-testid="wc-r1-contract">
          {vigente
            ? "Base compartida con Producción: rige el procedimiento vigente (3 aprobaciones SUPERADMIN y ejecución por otra persona con RBAC_ADMIN)."
            : "QA aislado: aprobación del propietario, revisiones técnicas y de seguridad según el riesgo, y revisión posterior con plazo."}
        </p>
      </div>
      {error && <p className="text-sm text-red-400" data-testid="wc-r1-error">{error}</p>}
      {st && (
        <>
          <p className="text-sm" data-testid="wc-r1-state">
            Estado: <strong className={st.state === "RESTAURADO" ? "text-emerald-300" : st.state === "PENDIENTE" ? "text-amber-300" : "text-red-400"}>{STATE_ES[st.state] || st.state}</strong>
            <span className="text-zinc-500"> · permisos {st.rows.map((r) => r.id).join(", ")}</span>
          </p>
          <R1RiskSummary risk={st.risk} model={st.model} environment={st.environment} />
          <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
            {(st.roles || []).map((r) => (
              <RoleCard key={r.role} r={r} busy={busy} onApprove={(x) => act(x.role, `/r1/approve/${x.role}`, `${x.label}: registrada`)} />
            ))}
          </div>
          {st.executor_is_approver && (
            <p className="text-xs text-amber-300" data-testid="wc-r1-executor-warning">
              {vigente ? "Aprobaste R1: debe ejecutarlo otra persona con RBAC_ADMIN." : "Fuiste revisor: la ejecución corresponde al propietario u otra persona con RBAC_ADMIN."}
            </p>
          )}
          {!confirming ? (
            <button type="button" disabled={!st.can_execute || !!busy} onClick={() => setConfirming(true)} data-testid="wc-r1-execute-button"
              className="inline-flex items-center gap-2 px-4 py-2 rounded-lg text-sm bg-amber-500 text-zinc-950 font-medium hover:bg-amber-400 disabled:bg-zinc-800 disabled:text-zinc-500 transition-colors">
              <Play size={14} /> Ejecutar R1
            </button>
          ) : (
            <div className="flex flex-wrap items-center gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3" data-testid="wc-r1-confirm">
              <span className="text-sm text-amber-100">{vigente ? "¿Restaurar los 7 controles en la base compartida con Producción?" : "¿Restaurar los 7 controles en QA aislado?"}</span>
              <button type="button" onClick={() => act("exec", "/r1/execute", "R1 ejecutado y registrado en la bitácora RBAC")} disabled={!!busy}
                data-testid="wc-r1-confirm-execute-button" className="px-3 py-1.5 rounded-lg text-sm bg-amber-500 text-zinc-950 font-medium hover:bg-amber-400">
                {busy === "exec" ? "Ejecutando…" : "Sí, ejecutar"}
              </button>
              <button type="button" onClick={() => setConfirming(false)} data-testid="wc-r1-cancel-execute-button"
                className="px-3 py-1.5 rounded-lg text-sm bg-zinc-800 text-zinc-300 hover:bg-zinc-700">Cancelar</button>
            </div>
          )}
          <R1PostReviews items={st.post_reviews} busy={busy}
            onComplete={(role) => act(`post-${role}`, `/r1/post-review/${role}`, "Revisión posterior registrada")} />
        </>
      )}
    </section>
  );
};
