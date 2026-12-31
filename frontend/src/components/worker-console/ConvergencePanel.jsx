import React, { useCallback, useEffect, useState } from "react";
import { GitBranch, RefreshCw } from "lucide-react";
import { govGet } from "./governanceApi";

const VERDICT = {
  ALINEADO: ["Alineado con GitHub", "text-emerald-300"],
  DESVIACION_PLATAFORMA: ["Desviación solo de plataforma", "text-sky-300"],
  BLOQUEO_ABANDONADO: ["Bloqueo de Git abandonado", "text-amber-300"],
  DESVIACION_NO_REVISADA: ["Desviación no revisada", "text-rose-300"],
};

const Row = ({ label, value, testId }) => (
  <div className="flex justify-between gap-4 py-1 border-b border-zinc-800/60 last:border-0">
    <span className="text-zinc-500">{label}</span>
    <span className="text-zinc-200 font-mono text-xs text-right" data-testid={testId}>{value}</span>
  </div>
);

export const ConvergencePanel = () => {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const load = useCallback(() => {
    setError(null);
    govGet("/convergence").then(setData).catch((e) => setError(e.message));
  }, []);
  useEffect(() => { load(); }, [load]);
  const [label, cls] = VERDICT[data?.verdict] || ["—", "text-zinc-400"];
  return (
    <section data-testid="wc-convergence-panel" className="rounded-xl border border-zinc-800 bg-zinc-900/40 p-5 space-y-3">
      <div className="flex items-center justify-between">
        <h3 className="text-base font-semibold text-zinc-100 flex items-center gap-2"><GitBranch size={16} /> Convergencia Git · Worker · MCP</h3>
        <button type="button" onClick={load} data-testid="wc-convergence-refresh"
          className="p-2 rounded-lg text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800 transition-colors" aria-label="Actualizar">
          <RefreshCw size={14} />
        </button>
      </div>
      {error && <p className="text-sm text-rose-300" data-testid="wc-convergence-error">{error}</p>}
      {data && (
        <div className="text-sm">
          <p className={`font-medium mb-2 ${cls}`} data-testid="wc-convergence-verdict">{label}</p>
          <Row label="HEAD / GitHub" value={`${data.head} / ${data.origin}`} testId="wc-convergence-heads" />
          <Row label="Adelante / atrás" value={`${data.ahead} / ${data.behind}`} testId="wc-convergence-ab" />
          <Row label="Commits locales" value={data.local_commits.map((c) => `${c.sha} ${c.classification}`).join(", ") || "ninguno"} testId="wc-convergence-local" />
          <Row label="Cambios sin integrar" value={`${data.dirty_paths.length} · ${data.dirty_classification}`} testId="wc-convergence-dirty" />
          <Row label="Bloqueo índice Git" value={data.index_lock.state} testId="wc-convergence-lock" />
          <Row label="Worker procesando" value={data.worker.processing.length} testId="wc-convergence-processing" />
          <Row label="Bloqueos abandonados (evidencia)" value={data.worker.stale_writer_locks} testId="wc-convergence-stale" />
          <Row label="MCP upstream" value={data.mcp_upstream.state} testId="wc-convergence-mcp" />
          <p className="text-xs text-zinc-500 mt-2">Solo lectura: nunca publica ni corrige automáticamente.</p>
        </div>
      )}
    </section>
  );
};
