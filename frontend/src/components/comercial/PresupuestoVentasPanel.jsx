import React, { useEffect, useState, useCallback, useRef } from 'react';
import api from '@/lib/api';
import { extractAuthErrorMessage, isAuthRevokedError } from '@/lib/authRecovery';
import {
  Target,
  TrendingUp,
  TrendingDown,
  AlertTriangle,
  CheckCircle2,
  Calendar,
  Loader2,
  Edit3,
  RefreshCw,
} from 'lucide-react';

const formatMoney = (value) => {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—';
  return `$${Number(value).toLocaleString('es-MX', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
};

const formatPct = (value) => {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return 'Sin presupuesto';
  return `${Number(value).toFixed(1)}%`;
};

const ESTADO_BADGE = {
  CRITICA: {
    label: 'Por debajo de meta',
    light: 'bg-red-100 text-red-700 border-red-200',
    dark: 'bg-red-500/20 text-red-300 border-red-500/40',
  },
  ATENCION: {
    label: 'Requiere atención',
    light: 'bg-amber-100 text-amber-800 border-amber-200',
    dark: 'bg-amber-500/20 text-amber-300 border-amber-500/40',
  },
  EN_META: {
    label: 'En meta',
    light: 'bg-emerald-100 text-emerald-700 border-emerald-200',
    dark: 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40',
  },
  SOBRE_META: {
    label: 'Sobre meta',
    light: 'bg-blue-100 text-blue-700 border-blue-200',
    dark: 'bg-blue-500/20 text-blue-300 border-blue-500/40',
  },
  SIN_PRESUPUESTO: {
    label: 'Sin presupuesto',
    light: 'bg-zinc-100 text-zinc-600 border-zinc-200',
    dark: 'bg-slate-700/70 text-slate-300 border-slate-600',
  },
};

const HORIZONTES = [
  { key: 'diario', titulo: 'Día Operativo' },
  { key: 'mensual', titulo: 'Mes en Curso' },
  { key: 'acumulado', titulo: 'Acumulado Periodo' },
  { key: 'anual', titulo: 'Anual (YTD)' },
];

/**
 * Panel presentacional canónico de Ventas Reales vs Presupuesto (Macrolote A).
 * Todos los cálculos (cumplimiento, desviación, proyección, metas restantes y alertas)
 * provienen exclusivamente del backend `/api/v2/comercial/presupuestos/resumen`.
 */
export default function PresupuestoVentasPanel({
  fechaInicio = null,
  fechaFin = null,
  fechaCorte = null,
  incluirDiaActual = true,
  periodos = null,
  deferLoad = false,
  unidadNegocioPk = null,
  dark = false,
  compact = false,
}) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [editModal, setEditModal] = useState(null);
  const [montoInput, setMontoInput] = useState('');
  const [saving, setSaving] = useState(false);

  const abortRef = useRef(null);
  const errorRef = useRef(null);
  const dataRef = useRef(null);
  errorRef.current = error;
  dataRef.current = data;
  const cargar = useCallback(async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    // P0 continuidad móvil: conservar datos visibles previos durante recarga y reconexión
    setLoading(true);
    setError(null);
    try {
      const params = {};
      if (fechaInicio && fechaFin) {
        params.fecha_inicio = fechaInicio;
        params.fecha_fin = fechaFin;
      }
      if (fechaCorte) {
        params.fecha_corte = fechaCorte;
      }
      if (incluirDiaActual === false) {
        params.incluir_dia_actual = false;
      }
      if (periodos) {
        params.periodos = Array.isArray(periodos) ? periodos.join(',') : String(periodos);
      }
      if (unidadNegocioPk && unidadNegocioPk !== 'todas' && unidadNegocioPk !== 'all') {
        params.unidad_negocio_pk = unidadNegocioPk;
      }
      const res = await api.get('/v2/comercial/presupuestos/resumen', { params, signal: controller.signal });
      if (abortRef.current !== controller || controller.signal.aborted) return;
      setData(res.data?.data || null);
    } catch (err) {
      if (abortRef.current !== controller || controller.signal.aborted) return;
      if (isAuthRevokedError(err)) {
        setData(() => null);
      }
      setError(
        extractAuthErrorMessage(
          err,
          'No fue posible cargar los presupuestos de ventas'
        )
      );
    } finally {
      if (abortRef.current === controller && !controller.signal.aborted) setLoading(false);
    }
  }, [fechaInicio, fechaFin, fechaCorte, incluirDiaActual, periodos, unidadNegocioPk]);

  useEffect(() => {
    if (!deferLoad) {
      cargar();
    }
    return () => abortRef.current?.abort();
  }, [cargar, deferLoad]);

  useEffect(() => {
    if (deferLoad || typeof window === 'undefined') {
      return undefined;
    }
    const handleReconnect = () => {
      if (errorRef.current || !dataRef.current) {
        cargar();
      }
    };
    window.addEventListener('online', handleReconnect);
    window.addEventListener('edarsa:session-resumed', handleReconnect);
    return () => {
      window.removeEventListener('online', handleReconnect);
      window.removeEventListener('edarsa:session-resumed', handleReconnect);
    };
  }, [cargar, deferLoad]);

  const abrirEdicion = (unidad) => {
    const fechaRef = data?.fecha_referencia || '';
    const [anioStr, mesStr] = fechaRef.split('-');
    setEditModal({
      unidad_negocio_pk: unidad.unidad_negocio_pk,
      unidad_nombre: unidad.unidad_nombre,
      anio: Number(anioStr) || new Date().getFullYear(),
      mes: Number(mesStr) || new Date().getMonth() + 1,
    });
    setMontoInput(String(unidad?.mensual?.presupuesto_periodo || ''));
  };

  const guardarPresupuesto = async (e) => {
    e.preventDefault();
    if (!editModal) return;
    setSaving(true);
    try {
      await api.put('/v2/comercial/presupuestos/mensual', {
        unidad_negocio_pk: editModal.unidad_negocio_pk,
        anio: editModal.anio,
        mes: editModal.mes,
        monto_presupuestado: Number(montoInput || 0),
        categoria: 'Ventas',
      });
      setEditModal(null);
      await cargar();
    } catch (err) {
      setError(
        extractAuthErrorMessage(
          err,
          'No fue posible guardar el presupuesto mensual'
        )
      );
    } finally {
      setSaving(false);
    }
  };

  const shellCls = dark
    ? 'bg-slate-800/60 border border-slate-700 rounded-xl p-5 text-white'
    : 'bg-white border border-zinc-200 rounded-xl p-5 shadow-sm text-zinc-900';

  const cardCls = dark
    ? 'bg-slate-900/60 border border-slate-700/80 rounded-lg p-4'
    : 'bg-zinc-50 border border-zinc-200 rounded-lg p-4';

  const mutedCls = dark ? 'text-slate-400' : 'text-zinc-500';
  const consolidado = data?.consolidado || {};
  const alertas = data?.alertas || [];
  const porUnidad = data?.por_unidad || [];
  const puedeEditar = Boolean(data?.permisos?.puede_editar);

  return (
    <section className={shellCls} data-testid="presupuesto-ventas-panel">
      <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
        <div>
          <h2 className="text-base font-semibold flex items-center gap-2">
            <Target className={dark ? 'h-5 w-5 text-emerald-400' : 'h-5 w-5 text-blue-600'} />
            Ventas Reales vs. Presupuesto
          </h2>
          <p className={`text-xs ${mutedCls}`}>
            Puente canónico Finanzas_Presupuestos • Calendario operativo activo
            {data?.fecha_referencia ? ` • Corte: ${data.fecha_referencia}` : ''}
          </p>
        </div>
        <button
          type="button"
          onClick={cargar}
          disabled={loading}
          className={`inline-flex items-center gap-1.5 text-xs px-3 py-1.5 rounded-md border ${
            dark
              ? 'border-slate-600 text-slate-200 hover:bg-slate-700'
              : 'border-zinc-300 text-zinc-700 hover:bg-zinc-100'
          }`}
          data-testid="presupuesto-btn-recargar"
        >
          {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
          Actualizar
        </button>
      </div>

      {error && (
        <div
          className={`mb-4 rounded-lg border px-3 py-2 text-xs flex items-center gap-2 ${
            dark
              ? 'bg-red-950/50 border-red-500/40 text-red-200'
              : 'bg-red-50 border-red-200 text-red-700'
          }`}
          role="alert"
        >
          <AlertTriangle className="h-4 w-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {loading && !data ? (
        <div className="flex items-center justify-center py-8 gap-2 text-sm">
          <Loader2 className="h-5 w-5 animate-spin" />
          <span className={mutedCls}>Calculando presupuestos y calendario operativo...</span>
        </div>
      ) : (
        <>
          {/* 4 Horizontes Canónicos */}
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 mb-4">
            {HORIZONTES.map(({ key, titulo }) => {
              const bloque = consolidado[key];
              if (!bloque) return null;
              const badge = ESTADO_BADGE[bloque.estado] || ESTADO_BADGE.SIN_PRESUPUESTO;
              const pctBarra = Math.max(0, Math.min(100, Number(bloque.cumplimiento_pct || 0)));
              const varAnual = bloque.comparativos?.anio_anterior?.var_pct;
              return (
                <div key={key} className={cardCls} data-testid={`presupuesto-card-${key}`}>
                  <div className="flex items-center justify-between gap-2 mb-1.5">
                    <span className={`text-xs font-medium ${mutedCls}`}>{titulo}</span>
                    <span className={`text-[11px] px-2 py-0.5 rounded-full border ${dark ? badge.dark : badge.light}`}>
                      {badge.label}
                    </span>
                  </div>
                  <div className="text-lg font-bold">{formatMoney(bloque.ventas_reales)}</div>
                  <div className={`text-xs ${mutedCls} mt-0.5`}>
                    Meta al corte: <span className="font-medium">{formatMoney(bloque.presupuesto_al_corte)}</span>
                  </div>
                  <div className="mt-2">
                    <div className="flex items-center justify-between text-xs mb-1">
                      <span>Cumplimiento</span>
                      <span className="font-semibold">{formatPct(bloque.cumplimiento_pct)}</span>
                    </div>
                    <div className={`h-2 rounded-full overflow-hidden ${dark ? 'bg-slate-700' : 'bg-zinc-200'}`}>
                      <div
                        className={`h-full rounded-full ${
                          bloque.estado === 'CRITICA'
                            ? 'bg-red-500'
                            : bloque.estado === 'ATENCION'
                            ? 'bg-amber-500'
                            : bloque.estado === 'SIN_PRESUPUESTO'
                            ? 'bg-zinc-400'
                            : 'bg-emerald-500'
                        }`}
                        style={{ width: `${bloque.cumplimiento_pct === null ? 0 : pctBarra}%` }}
                      />
                    </div>
                  </div>
                  <div className={`mt-2 pt-2 border-t text-xs space-y-1 ${dark ? 'border-slate-700/70' : 'border-zinc-200'}`}>
                    <div className="flex justify-between">
                      <span className={mutedCls}>Desviación:</span>
                      <span className={Number(bloque.desviacion_monto) >= 0 ? 'text-emerald-600 font-medium' : 'text-red-500 font-medium'}>
                        {bloque.presupuesto_al_corte > 0 ? formatMoney(bloque.desviacion_monto) : '—'}
                      </span>
                    </div>
                    {bloque.proyeccion?.ventas_proyectadas !== null && bloque.proyeccion?.ventas_proyectadas !== undefined && (
                      <div className="flex justify-between">
                        <span className={mutedCls}>Proyección cierre:</span>
                        <span className="font-medium">{formatMoney(bloque.proyeccion.ventas_proyectadas)}</span>
                      </div>
                    )}
                    {bloque.dias_operativos_restantes > 0 && bloque.presupuesto_periodo > 0 && (
                      <div className="flex justify-between">
                        <span className={mutedCls}>Meta diaria rest. ({bloque.dias_operativos_restantes}d):</span>
                        <span className="font-medium">{formatMoney(bloque.meta_diaria_requerida)}</span>
                      </div>
                    )}
                    {varAnual !== null && varAnual !== undefined && (
                      <div className="flex justify-between items-center">
                        <span className={mutedCls}>vs. Año ant.:</span>
                        <span className={`inline-flex items-center gap-0.5 font-medium ${varAnual >= 0 ? 'text-emerald-600' : 'text-red-500'}`}>
                          {varAnual >= 0 ? <TrendingUp className="h-3 w-3" /> : <TrendingDown className="h-3 w-3" />}
                          {varAnual >= 0 ? '+' : ''}{Number(varAnual).toFixed(1)}%
                        </span>
                      </div>
                    )}
                  </div>
                </div>
              );
            })}
          </div>

          {/* Alertas prioritarias */}
          {alertas.length > 0 && (
            <div className="mb-4 space-y-1.5" data-testid="presupuesto-alertas">
              {alertas.slice(0, compact ? 2 : 4).map((alerta, idx) => (
                <div
                  key={`${alerta.codigo}-${alerta.unidad_codigo || 'all'}-${idx}`}
                  className={`rounded-lg border px-3 py-2 text-xs flex items-start gap-2 ${
                    alerta.severidad === 'CRITICA'
                      ? dark ? 'bg-red-950/40 border-red-500/40 text-red-200' : 'bg-red-50 border-red-200 text-red-800'
                      : alerta.severidad === 'ATENCION'
                      ? dark ? 'bg-amber-950/40 border-amber-500/40 text-amber-200' : 'bg-amber-50 border-amber-200 text-amber-800'
                      : alerta.severidad === 'POSITIVA'
                      ? dark ? 'bg-emerald-950/40 border-emerald-500/40 text-emerald-200' : 'bg-emerald-50 border-emerald-200 text-emerald-800'
                      : dark ? 'bg-slate-900/50 border-slate-700 text-slate-300' : 'bg-zinc-50 border-zinc-200 text-zinc-700'
                  }`}
                >
                  {alerta.severidad === 'POSITIVA' ? (
                    <CheckCircle2 className="h-4 w-4 shrink-0 mt-0.5" />
                  ) : alerta.severidad === 'INFO' ? (
                    <Calendar className="h-4 w-4 shrink-0 mt-0.5" />
                  ) : (
                    <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
                  )}
                  <div>
                    <div className="font-semibold">{alerta.titulo}</div>
                    <div>{alerta.mensaje}</div>
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* Desglose por unidad */}
          {!compact && porUnidad.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr className={`border-b ${dark ? 'border-slate-700 text-slate-400' : 'border-zinc-200 text-zinc-500'}`}>
                    <th className="text-left py-2 pr-3 font-medium">Unidad</th>
                    <th className="text-right py-2 px-2 font-medium">Real Mes</th>
                    <th className="text-right py-2 px-2 font-medium">Presupuesto Mes</th>
                    <th className="text-right py-2 px-2 font-medium">Cumplimiento</th>
                    <th className="text-right py-2 px-2 font-medium">Proyección</th>
                    <th className="text-right py-2 px-2 font-medium">Meta Diaria Rest.</th>
                    {puedeEditar && <th className="text-right py-2 pl-2 font-medium">Acción</th>}
                  </tr>
                </thead>
                <tbody>
                  {porUnidad.map((u) => {
                    const m = u.mensual || {};
                    return (
                      <tr
                        key={u.unidad_codigo}
                        className={`border-b last:border-0 ${dark ? 'border-slate-700/60' : 'border-zinc-100'}`}
                      >
                        <td className="py-2 pr-3 font-medium">{u.unidad_nombre}</td>
                        <td className="py-2 px-2 text-right">{formatMoney(m.ventas_reales)}</td>
                        <td className="py-2 px-2 text-right">{formatMoney(m.presupuesto_periodo)}</td>
                        <td className="py-2 px-2 text-right font-semibold">{formatPct(m.cumplimiento_pct)}</td>
                        <td className="py-2 px-2 text-right">{formatMoney(m.proyeccion?.ventas_proyectadas)}</td>
                        <td className="py-2 px-2 text-right">
                          {m.presupuesto_periodo > 0 ? formatMoney(m.meta_diaria_requerida) : '—'}
                        </td>
                        {puedeEditar && (
                          <td className="py-2 pl-2 text-right">
                            <button
                              type="button"
                              onClick={() => abrirEdicion(u)}
                              className="inline-flex items-center gap-1 px-2 py-1 rounded border border-blue-200 text-blue-600 hover:bg-blue-50"
                            >
                              <Edit3 className="h-3 w-3" />
                              Editar
                            </button>
                          </td>
                        )}
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}

      {/* Modal simple para captura de presupuesto mensual (solo con permiso) */}
      {editModal && (
        <div className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4">
          <form
            onSubmit={guardarPresupuesto}
            className="bg-white text-zinc-900 rounded-xl shadow-xl max-w-md w-full p-5 space-y-4"
          >
            <h3 className="text-base font-semibold">
              Presupuesto Mensual — {editModal.unidad_nombre} ({editModal.anio}-{String(editModal.mes).padStart(2, '0')})
            </h3>
            <div>
              <label className="block text-xs font-medium text-zinc-600 mb-1">
                Monto presupuestado de ventas (MXN con IVA)
              </label>
              <input
                type="number"
                min="0"
                step="0.01"
                required
                value={montoInput}
                onChange={(e) => setMontoInput(e.target.value)}
                className="w-full rounded-md border border-zinc-300 px-3 py-2 text-sm"
              />
            </div>
            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setEditModal(null)}
                className="px-3 py-1.5 text-xs rounded-md border border-zinc-300 text-zinc-700"
              >
                Cancelar
              </button>
              <button
                type="submit"
                disabled={saving}
                className="px-3 py-1.5 text-xs rounded-md bg-blue-600 text-white font-medium disabled:opacity-60"
              >
                {saving ? 'Guardando...' : 'Guardar en Finanzas'}
              </button>
            </div>
          </form>
        </div>
      )}
    </section>
  );
}
