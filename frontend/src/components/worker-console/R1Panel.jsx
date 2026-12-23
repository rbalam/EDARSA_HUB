import React, { useCallback, useEffect, useState } from "react";
import { ShieldCheck, Play, CheckCircle2 } from "lucide-react";
import { toast } from "sonner";
import { govGet, govPost } from "./governanceApi";

const DOMAIN_ES = { SEC_RBAC: "SEC_RBAC", TABLAJERIA: "Tablajería", CAVA_SOCIOS: "Cava Socios" };
const STATE_ES = { PENDIENTE: "Pendiente de restaurar", RESTAURADO: "Restaurado", INCONSISTENTE: "Estado inconsistente: no ejecutar" };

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

  return (
    <section aria-labelledby="wc-r1-heading" data-testid="wc-r1-panel" className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-5 space-y-4">
      <div>
        <h2 id="wc-r1-heading" className="text-base font-semibold text-zinc-100 flex items-center gap-2">
          <ShieldCheck size={16} className="text-emerald-400" /> R1 · Restaurar 7 controles de doble autorización
        </h2>
        <p className="text-xs text-zinc-400 mt-1">
          Escribe en la base compartida con Producción. Requiere 3 aprobaciones SUPERADMIN y lo ejecuta una persona distinta a los aprobadores.
        </p>
      </div>
      {error && <p className="text-sm text-red-400" data-testid="wc-r1-error">{error}</p>}
      {st && (
        <>
          <p className="text-sm" data-testid="wc-r1-state">
            Estado: <strong className={st.state === "RESTAURADO" ? "text-emerald-300" : st.state === "PENDIENTE" ? "text-amber-300" : "text-red-400"}>{STATE_ES[st.state] || st.state}</strong>
            <span className="text-zinc-500"> · permisos {st.rows.map((r) => r.id).join(", ")}</span>
          </p>
          <div className="grid gap-2 sm:grid-cols-3">
            {st.domains.map((d) => {
              const ap = st.approvals[d];
              return (
                <div key={d} className="rounded-lg border border-zinc-800 bg-zinc-950/60 p-3" data-testid={`wc-r1-approval-${d.toLowerCase()}`}>
                  <p className="text-sm font-medium text-zinc-200">{DOMAIN_ES[d]}</p>
                  {ap ? (
                    <p className="text-xs text-emerald-300 mt-1 inline-flex items-center gap-1"><CheckCircle2 size={12} /> {ap.email}</p>
                  ) : (
                    <button type="button" disabled={!st.can_approve || !!busy}
                      onClick={() => act(d, `/r1/approve/${d}`, `Aprobado por ${DOMAIN_ES[d]}`)}
                      data-testid={`wc-r1-approve-${d.toLowerCase()}`}
                      className="mt-2 px-3 py-1 rounded-lg text-xs bg-emerald-600 text-white hover:bg-emerald-500 disabled:bg-zinc-800 disabled:text-zinc-500 transition-colors">
                      {busy === d ? "Aprobando…" : "Aprobar"}
                    </button>
                  )}
                </div>
              );
            })}
          </div>
          {st.executor_is_approver && (
            <p className="text-xs text-amber-300" data-testid="wc-r1-executor-warning">Aprobaste R1: debe ejecutarlo otra persona con RBAC_ADMIN.</p>
          )}
          {!confirming ? (
            <button type="button" disabled={!st.can_execute || !!busy} onClick={() => setConfirming(true)} data-testid="wc-r1-execute-button"
              className="inline-flex items-center gap-2 px-4 py-2 rounded-lg text-sm bg-amber-500 text-zinc-950 font-medium hover:bg-amber-400 disabled:bg-zinc-800 disabled:text-zinc-500 transition-colors">
              <Play size={14} /> Ejecutar R1
            </button>
          ) : (
            <div className="flex flex-wrap items-center gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3" data-testid="wc-r1-confirm">
              <span className="text-sm text-amber-100">¿Restaurar los 7 controles en la base compartida con Producción?</span>
              <button type="button" onClick={() => act("exec", "/r1/execute", "R1 ejecutado y registrado en la bitácora RBAC")} disabled={!!busy}
                data-testid="wc-r1-confirm-execute-button" className="px-3 py-1.5 rounded-lg text-sm bg-amber-500 text-zinc-950 font-medium hover:bg-amber-400">
                {busy === "exec" ? "Ejecutando…" : "Sí, ejecutar"}
              </button>
              <button type="button" onClick={() => setConfirming(false)} data-testid="wc-r1-cancel-execute-button"
                className="px-3 py-1.5 rounded-lg text-sm bg-zinc-800 text-zinc-300 hover:bg-zinc-700">Cancelar</button>
            </div>
          )}
        </>
      )}
    </section>
  );
};
