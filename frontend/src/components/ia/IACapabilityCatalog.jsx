import React, { useEffect, useId, useState } from 'react';
import { listarCapacidades } from '../../services/iaAssistantApi';

const domainLabels = {
  FINANZAS: 'Finanzas',
  COMMUNICATIONS: 'Comunicaciones',
  COMPRAS: 'Compras',
  INVENTARIOS: 'Inventarios',
  CRM: 'Relación con clientes',
  COMERCIAL: 'Comercial',
  RH: 'Recursos humanos',
};

export function normalizeCatalog(response) {
  if (response?.success !== true || response.source !== 'AGENT_HARNESS'
    || response.visibility_only !== true || response.execution_ready !== false
    || !Array.isArray(response.capabilities)) return null;
  const codes = new Set();
  const items = [];
  for (const item of response.capabilities) {
    if (!item || item.execution_ready !== false || item.status !== 'REGISTERED_NOT_ACTIVATED'
      || !['code', 'domain', 'display_name'].every((key) => (
        typeof item[key] === 'string' && item[key].trim().length > 0
      )) || codes.has(item.code)) return null;
    codes.add(item.code);
    items.push({ code: item.code, domain: item.domain, displayName: item.display_name });
  }
  return items;
}

/** Shared discovery panel; the server alone decides RBAC visibility. */
export default function IACapabilityCatalog({ dark = false }) {
  const [expanded, setExpanded] = useState(false);
  const [catalog, setCatalog] = useState({ kind: 'idle', items: [] });
  const panelId = useId();

  useEffect(() => {
    if (!expanded) return undefined;
    let active = true;
    const load = async () => {
      try {
        const response = await listarCapacidades();
        const items = normalizeCatalog(response);
        if (active) setCatalog(items === null
          ? { kind: 'error', items: [] }
          : { kind: 'ready', items });
      } catch {
        if (active) setCatalog({ kind: 'error', items: [] });
      }
    };
    load();
    return () => { active = false; };
  }, [expanded]);

  const toggle = () => {
    setCatalog({ kind: expanded ? 'idle' : 'loading', items: [] });
    setExpanded(!expanded);
  };
  const groups = new Map();
  for (const item of catalog.items) {
    if (!groups.has(item.domain)) groups.set(item.domain, []);
    groups.get(item.domain).push(item);
  }

  return (
    <div className={`shrink-0 border-b px-4 py-2 ${dark ? 'border-slate-800 text-slate-200' : 'border-slate-100 text-slate-700'}`}>
      <button type="button" onClick={toggle} aria-expanded={expanded} aria-controls={panelId}
        className={`w-full rounded-lg border px-3 py-2 text-left text-sm font-medium ${dark ? 'border-slate-700 hover:bg-slate-800' : 'border-slate-200 hover:bg-slate-50'}`}
        data-testid="ia-capability-catalog-toggle">
        {expanded ? 'Ocultar catálogo de capacidades' : 'Consultar catálogo de capacidades'}
      </button>
      {expanded && (
        <div id={panelId} className="mt-2 max-h-56 space-y-3 overflow-y-auto rounded-lg p-2 text-sm"
          aria-live="polite" data-testid="ia-capability-catalog">
          <p className="text-xs">Funciones registradas visibles según tus permisos. Todavía no están habilitadas para ejecución desde este catálogo.</p>
          {catalog.kind === 'loading' && <p role="status">Consultando capacidades…</p>}
          {catalog.kind === 'error' && <p role="alert">No se pudo consultar el catálogo. Cierra y vuelve a abrir para reintentar.</p>}
          {catalog.kind === 'ready' && catalog.items.length === 0 && <p>No hay capacidades registradas visibles para tus permisos.</p>}
          {catalog.kind === 'ready' && Array.from(groups, ([domain, items]) => (
            <section key={domain} className="space-y-1">
              <h3 className="text-xs font-semibold">{Object.prototype.hasOwnProperty.call(domainLabels, domain) ? domainLabels[domain] : domain}</h3>
              <ul className="space-y-1">
                {items.map((item) => (
                  <li key={item.code} className={`rounded-md border p-2 ${dark ? 'border-slate-800' : 'border-slate-100'}`}>
                    <span className="block">{item.displayName}</span>
                    <span className="block text-xs">Registrada · No habilitada</span>
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </div>
      )}
    </div>
  );
}
