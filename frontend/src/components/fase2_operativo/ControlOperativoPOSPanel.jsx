import React, { useEffect, useState, useCallback } from 'react';
import api from '@/lib/api';
import {
  ShieldAlert,
  Search,
  RefreshCw,
  Loader2,
  AlertTriangle,
  Eye,
  X,
  CheckCircle2,
  Layers,
} from 'lucide-react';

const formatMoney = (value) => {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—';
  return `$${Number(value).toLocaleString('es-MX', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
};

const KPI_COLORS = {
  cortesias: 'border-purple-200 bg-purple-50/70 text-purple-900',
  descuentos: 'border-amber-200 bg-amber-50/70 text-amber-900',
  cancelaciones_productos: 'border-orange-200 bg-orange-50/70 text-orange-900',
  cancelaciones_cuentas: 'border-red-200 bg-red-50/70 text-red-900',
  reaperturas: 'border-blue-200 bg-blue-50/70 text-blue-900',
  devoluciones: 'border-rose-200 bg-rose-50/70 text-rose-900',
  modificaciones_precio: 'border-cyan-200 bg-cyan-50/70 text-cyan-900',
};

const defaultDates = () => {
  const hoy = new Date();
  const fin = hoy.toISOString().slice(0, 10);
  const iniDate = new Date(hoy.getTime() - 6 * 24 * 60 * 60 * 1000);
  const ini = iniDate.toISOString().slice(0, 10);
  return { ini, fin };
};

/**
 * Panel presentacional canónico de Control Operativo POS (Macrolotes B + C).
 * Todos los cálculos y la homologación SoftRestaurant / MPRO / Toast se ejecutan en backend.
 */
export default function ControlOperativoPOSPanel() {
  const init = defaultDates();
  const [fechaInicio, setFechaInicio] = useState(init.ini);
  const [fechaFin, setFechaFin] = useState(init.fin);
  const [unidadPk, setUnidadPk] = useState('');
  const [sistemaOrigen, setSistemaOrigen] = useState('');
  const [tipoKpi, setTipoKpi] = useState('');
  const [usuarioFiltro, setUsuarioFiltro] = useState('');
  const [motivoFiltro, setMotivoFiltro] = useState('');
  const [ticketFiltro, setTicketFiltro] = useState('');
  const [page, setPage] = useState(1);

  const [resumen, setResumen] = useState(null);
  const [eventosData, setEventosData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [ticketModal, setTicketModal] = useState(null);
  const [ticketLoading, setTicketLoading] = useState(false);

  const cargarTodo = useCallback(async (targetPage = 1) => {
    setLoading(true);
    setError(null);
    try {
      const baseParams = { fecha_inicio: fechaInicio, fecha_fin: fechaFin };
      if (unidadPk) baseParams.unidad_negocio_pk = unidadPk;
      if (sistemaOrigen) baseParams.sistema_origen = sistemaOrigen;

      const evParams = { ...baseParams, page: targetPage, page_size: 25 };
      if (tipoKpi) evParams.tipo_kpi = tipoKpi;
      if (usuarioFiltro.trim()) evParams.usuario = usuarioFiltro.trim();
      if (motivoFiltro.trim()) evParams.motivo = motivoFiltro.trim();
      if (ticketFiltro.trim()) evParams.numero_ticket = ticketFiltro.trim();

      const [resResumen, resEventos] = await Promise.all([
        api.get('/v2/operaciones/control-operativo/resumen', { params: baseParams }),
        api.get('/v2/operaciones/control-operativo/eventos', { params: evParams }),
      ]);
      setResumen(resResumen.data?.data || null);
      setEventosData(resEventos.data?.data || null);
      setPage(targetPage);
    } catch (err) {
      setError(err?.response?.data?.detail || 'No fue posible consultar el Control Operativo POS');
    } finally {
      setLoading(false);
    }
  }, [fechaInicio, fechaFin, unidadPk, sistemaOrigen, tipoKpi, usuarioFiltro, motivoFiltro, ticketFiltro]);

  useEffect(() => {
    cargarTodo(1);
  }, [cargarTodo]);

  const abrirTicket = async (ev) => {
    setTicketLoading(true);
    setTicketModal({ numero_ticket: ev.numero_ticket, eventos: [], impacto_economico_total: 0 });
    try {
      const params = { fecha_inicio: fechaInicio, fecha_fin: fechaFin };
      if (ev.unidad_negocio_codigo) params.unidad_negocio_pk = ev.unidad_negocio_codigo;
      const res = await api.get(
        `/v2/operaciones/control-operativo/trazabilidad/${encodeURIComponent(ev.numero_ticket)}`,
        { params }
      );
      setTicketModal(res.data?.data || null);
    } catch (err) {
      setError(err?.response?.data?.detail || 'No fue posible abrir la trazabilidad del ticket');
      setTicketModal(null);
    } finally {
      setTicketLoading(false);
    }
  };

  const kpis = resumen?.kpis || [];
  const totales = resumen?.totales || {};
  const unidades = resumen?.por_unidad || [];
  const matriz = resumen?.matriz_homologacion_fuentes || [];
  const eventos = eventosData?.eventos || [];

  return (
    <div className="space-y-5" data-testid="control-operativo-pos-panel">
      {/* Encabezado y filtros */}
      <div className="bg-white border border-zinc-200 rounded-xl p-5 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
          <div>
            <h2 className="text-lg font-bold text-zinc-900 flex items-center gap-2">
              <ShieldAlert className="h-5 w-5 text-red-600" />
              Control Operativo POS (Cortesías, Descuentos, Cancelaciones y Precios)
            </h2>
            <p className="text-xs text-zinc-500">
              Fuentes homologadas en SQL Server EDARSAHUB: SoftRestaurant • MPRO • Toast POS
            </p>
          </div>
          <button
            type="button"
            onClick={() => cargarTodo(1)}
            disabled={loading}
            className="inline-flex items-center gap-1.5 text-xs px-3 py-2 rounded-md bg-zinc-900 text-white hover:bg-zinc-800 disabled:opacity-60"
            data-testid="control-operativo-btn-actualizar"
          >
            {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
            Consultar
          </button>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 text-xs">
          <div>
            <label className="block text-zinc-600 font-medium mb-1">Fecha inicio</label>
            <input
              type="date"
              value={fechaInicio}
              onChange={(e) => setFechaInicio(e.target.value)}
              className="w-full rounded-md border border-zinc-300 px-2.5 py-1.5"
            />
          </div>
          <div>
            <label className="block text-zinc-600 font-medium mb-1">Fecha fin</label>
            <input
              type="date"
              value={fechaFin}
              onChange={(e) => setFechaFin(e.target.value)}
              className="w-full rounded-md border border-zinc-300 px-2.5 py-1.5"
            />
          </div>
          <div>
            <label className="block text-zinc-600 font-medium mb-1">Sucursal / Unidad</label>
            <select
              value={unidadPk}
              onChange={(e) => setUnidadPk(e.target.value)}
              className="w-full rounded-md border border-zinc-300 px-2.5 py-1.5 bg-white"
            >
              <option value="">Todas las autorizadas</option>
              {unidades.map((u) => (
                <option key={u.unidad_codigo} value={u.unidad_codigo}>
                  {u.unidad_nombre} ({u.sistema_origen})
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-zinc-600 font-medium mb-1">Sistema POS</label>
            <select
              value={sistemaOrigen}
              onChange={(e) => setSistemaOrigen(e.target.value)}
              className="w-full rounded-md border border-zinc-300 px-2.5 py-1.5 bg-white"
            >
              <option value="">Todos (SR / MPRO / Toast)</option>
              <option value="SOFTRESTAURANT">SoftRestaurant</option>
              <option value="MPRO">MPRO</option>
              <option value="TOAST_POS">Toast POS</option>
            </select>
          </div>
          <div>
            <label className="block text-zinc-600 font-medium mb-1">Tipo de KPI</label>
            <select
              value={tipoKpi}
              onChange={(e) => setTipoKpi(e.target.value)}
              className="w-full rounded-md border border-zinc-300 px-2.5 py-1.5 bg-white"
            >
              <option value="">Todos los KPIs</option>
              {kpis.map((k) => (
                <option key={k.codigo} value={k.codigo}>{k.etiqueta}</option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-zinc-600 font-medium mb-1">Ticket</label>
            <input
              type="text"
              placeholder="Ej. 12345"
              value={ticketFiltro}
              onChange={(e) => setTicketFiltro(e.target.value)}
              className="w-full rounded-md border border-zinc-300 px-2.5 py-1.5"
            />
          </div>
          <div>
            <label className="block text-zinc-600 font-medium mb-1">Usuario / Autorizador</label>
            <input
              type="text"
              placeholder="Nombre o clave"
              value={usuarioFiltro}
              onChange={(e) => setUsuarioFiltro(e.target.value)}
              className="w-full rounded-md border border-zinc-300 px-2.5 py-1.5"
            />
          </div>
          <div>
            <label className="block text-zinc-600 font-medium mb-1">Motivo</label>
            <div className="relative">
              <Search className="h-3.5 w-3.5 text-zinc-400 absolute left-2.5 top-2" />
              <input
                type="text"
                placeholder="Buscar motivo..."
                value={motivoFiltro}
                onChange={(e) => setMotivoFiltro(e.target.value)}
                className="w-full rounded-md border border-zinc-300 pl-8 pr-2.5 py-1.5"
              />
            </div>
          </div>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700 flex items-center gap-2" role="alert">
          <AlertTriangle className="h-4 w-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {/* Resumen de Impacto Total + 7 KPIs */}
      {resumen && (
        <div className="space-y-4">
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <div className="bg-zinc-900 text-white rounded-xl p-4">
              <div className="text-xs text-zinc-300">Impacto Económico Total</div>
              <div className="text-2xl font-bold mt-1">{formatMoney(totales.impacto_economico_total)}</div>
              <div className="text-xs text-zinc-400 mt-1">
                {totales.eventos_total || 0} eventos registrados en el periodo
              </div>
            </div>
            <div className="bg-white border border-zinc-200 rounded-xl p-4">
              <div className="text-xs text-zinc-500">Ventas Totales del Periodo (IVA incl.)</div>
              <div className="text-2xl font-bold text-zinc-900 mt-1">{formatMoney(totales.ventas_total_periodo)}</div>
              <div className="text-xs text-zinc-500 mt-1">Base canónica vw_Comercial_KPIs_Diarios_v2_Runtime</div>
            </div>
            <div className="bg-white border border-zinc-200 rounded-xl p-4">
              <div className="text-xs text-zinc-500">% de Impacto sobre Ventas</div>
              <div className="text-2xl font-bold text-red-600 mt-1">
                {totales.impacto_sobre_ventas_pct !== null && totales.impacto_sobre_ventas_pct !== undefined
                  ? `${Number(totales.impacto_sobre_ventas_pct).toFixed(2)}%`
                  : 'Sin base de ventas'}
              </div>
              <div className="text-xs text-zinc-500 mt-1">Calculado 100% en backend</div>
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 xl:grid-cols-7 gap-3">
            {kpis.map((k) => (
              <button
                key={k.codigo}
                type="button"
                onClick={() => setTipoKpi(tipoKpi === k.codigo ? '' : k.codigo)}
                className={`text-left rounded-xl border p-3 transition ${
                  KPI_COLORS[k.codigo] || 'border-zinc-200 bg-white'
                } ${tipoKpi === k.codigo ? 'ring-2 ring-zinc-900' : ''}`}
                data-testid={`control-kpi-${k.codigo}`}
              >
                <div className="text-[11px] font-semibold uppercase tracking-wide">{k.etiqueta}</div>
                <div className="text-lg font-bold mt-1">{formatMoney(k.impacto_economico)}</div>
                <div className="text-xs opacity-80 mt-0.5">
                  {k.eventos_count} eventos
                  {k.porcentaje_sobre_ventas !== null && k.porcentaje_sobre_ventas !== undefined
                    ? ` • ${Number(k.porcentaje_sobre_ventas).toFixed(2)}%`
                    : ''}
                </div>
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Matriz de Homologación de Fuentes (Macrolote C) */}
      {matriz.length > 0 && (
        <div className="bg-white border border-zinc-200 rounded-xl p-4 shadow-sm">
          <h3 className="text-sm font-semibold text-zinc-800 flex items-center gap-2 mb-3">
            <Layers className="h-4 w-4 text-blue-600" />
            Homologación de Fuentes POS (SoftRestaurant / MPRO / Toast)
          </h3>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
            {matriz.map((m) => (
              <div key={m.sistema_origen} className="rounded-lg border border-zinc-200 p-3 bg-zinc-50">
                <div className="flex items-center justify-between font-semibold text-zinc-900 mb-1">
                  <span>{m.sistema_origen}</span>
                  <CheckCircle2 className="h-4 w-4 text-emerald-600" />
                </div>
                <div className="text-[11px] text-zinc-500 mb-1.5 font-mono">{m.tabla_canonica}</div>
                <p className="text-zinc-600">{m.notas}</p>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Tabla de Trazabilidad */}
      <div className="bg-white border border-zinc-200 rounded-xl p-5 shadow-sm">
        <div className="flex items-center justify-between mb-3">
          <h3 className="text-sm font-semibold text-zinc-900">
            Trazabilidad de Eventos ({eventosData?.total ?? 0} registros)
          </h3>
          <div className="flex items-center gap-2 text-xs">
            <button
              type="button"
              disabled={page <= 1 || loading}
              onClick={() => cargarTodo(page - 1)}
              className="px-2.5 py-1 rounded border border-zinc-300 disabled:opacity-40"
            >
              Anterior
            </button>
            <span>
              Página {page} de {eventosData?.total_pages || 1}
            </span>
            <button
              type="button"
              disabled={page >= (eventosData?.total_pages || 1) || loading}
              onClick={() => cargarTodo(page + 1)}
              className="px-2.5 py-1 rounded border border-zinc-300 disabled:opacity-40"
            >
              Siguiente
            </button>
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead>
              <tr className="border-b border-zinc-200 text-zinc-500">
                <th className="text-left py-2 pr-2">Fecha</th>
                <th className="text-left py-2 px-2">Sucursal</th>
                <th className="text-left py-2 px-2">POS</th>
                <th className="text-left py-2 px-2">KPI</th>
                <th className="text-left py-2 px-2">Ticket</th>
                <th className="text-left py-2 px-2">Producto / Detalle</th>
                <th className="text-left py-2 px-2">Usuario</th>
                <th className="text-left py-2 px-2">Autorizador</th>
                <th className="text-left py-2 px-2">Motivo</th>
                <th className="text-right py-2 px-2">Impacto</th>
                <th className="text-right py-2 pl-2">Ver</th>
              </tr>
            </thead>
            <tbody>
              {eventos.length === 0 ? (
                <tr>
                  <td colSpan={11} className="py-8 text-center text-zinc-500">
                    {loading ? 'Cargando eventos operativos...' : 'Sin eventos de control operativo para los filtros seleccionados.'}
                  </td>
                </tr>
              ) : (
                eventos.map((ev) => (
                  <tr key={ev.evento_id} className="border-b border-zinc-100 hover:bg-zinc-50">
                    <td className="py-2 pr-2 whitespace-nowrap">{ev.fecha_operacion}</td>
                    <td className="py-2 px-2 font-medium">{ev.unidad_negocio_nombre}</td>
                    <td className="py-2 px-2">{ev.sistema_origen}</td>
                    <td className="py-2 px-2">{ev.tipo_kpi}</td>
                    <td className="py-2 px-2 font-mono">{ev.numero_ticket}</td>
                    <td className="py-2 px-2 max-w-[200px] truncate">{ev.producto_nombre}</td>
                    <td className="py-2 px-2">{ev.usuario_operador}</td>
                    <td className="py-2 px-2">{ev.usuario_autorizador}</td>
                    <td className="py-2 px-2 max-w-[200px] truncate">{ev.motivo}</td>
                    <td className="py-2 px-2 text-right font-semibold">{formatMoney(ev.impacto_economico)}</td>
                    <td className="py-2 pl-2 text-right">
                      <button
                        type="button"
                        onClick={() => abrirTicket(ev)}
                        className="inline-flex items-center gap-1 px-2 py-1 rounded border border-zinc-300 hover:bg-zinc-100"
                      >
                        <Eye className="h-3 w-3" />
                        Ticket
                      </button>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Modal de trazabilidad de ticket */}
      {ticketModal && (
        <div className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4">
          <div className="bg-white rounded-xl shadow-xl max-w-3xl w-full max-h-[85vh] overflow-y-auto p-5">
            <div className="flex items-center justify-between border-b pb-3 mb-4">
              <div>
                <h3 className="text-base font-bold text-zinc-900">
                  Trazabilidad del Ticket #{ticketModal.numero_ticket}
                </h3>
                <p className="text-xs text-zinc-500">
                  Impacto acumulado: {formatMoney(ticketModal.impacto_economico_total)} • {ticketModal.eventos_count || 0} eventos
                </p>
              </div>
              <button
                type="button"
                onClick={() => setTicketModal(null)}
                className="p-1.5 rounded hover:bg-zinc-100"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            {ticketLoading ? (
              <div className="flex items-center justify-center py-8 gap-2 text-sm text-zinc-500">
                <Loader2 className="h-5 w-5 animate-spin" />
                Consultando eventos del ticket...
              </div>
            ) : (
              <div className="space-y-2 text-xs">
                {(ticketModal.eventos || []).map((ev) => (
                  <div key={ev.evento_id} className="rounded-lg border border-zinc-200 p-3 bg-zinc-50">
                    <div className="flex justify-between font-semibold text-zinc-900">
                      <span>{ev.tipo_kpi} • {ev.producto_nombre}</span>
                      <span>{formatMoney(ev.impacto_economico)}</span>
                    </div>
                    <div className="text-zinc-600 mt-1">
                      Sucursal: {ev.unidad_negocio_nombre} ({ev.sistema_origen}) • Operador: {ev.usuario_operador} • Autorizador: {ev.usuario_autorizador}
                    </div>
                    <div className="text-zinc-500 mt-0.5">Motivo: {ev.motivo}</div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
