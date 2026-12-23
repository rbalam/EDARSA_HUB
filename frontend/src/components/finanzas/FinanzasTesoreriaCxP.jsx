import React, { useCallback, useEffect, useState } from 'react';
import {
  AlertTriangle,
  Calendar,
  CheckCircle2,
  Clock,
  Landmark,
  Layers,
  RefreshCw,
  Scale,
  Search,
  ShieldAlert,
} from 'lucide-react';
import { Card, CardContent, CardHeader, CardTitle } from '../ui/card';
import { Button } from '../ui/button';
import { Input } from '../ui/input';
import { Label } from '../ui/label';
import api from '../../lib/api';
import FinanzasCicloPagosConciliacion from './FinanzasCicloPagosConciliacion';

const PRIORITY_STYLES = {
  CRITICA: 'bg-red-100 text-red-800 border-red-200',
  ALTA: 'bg-amber-100 text-amber-800 border-amber-200',
  MEDIA: 'bg-blue-100 text-blue-800 border-blue-200',
  NORMAL: 'bg-zinc-100 text-zinc-700 border-zinc-200',
};

const SUBTABS = [
  { id: 'disponibilidad', label: 'Disponibilidad y Cuentas', icon: Landmark },
  { id: 'programacion', label: 'Priorización y Programación', icon: Calendar },
  { id: 'confirmacion', label: 'Confirmación de Pagos', icon: CheckCircle2 },
  { id: 'conciliacion', label: 'Conciliación 3 Vías', icon: Scale },
  { id: 'excepciones', label: 'Excepciones y Trazabilidad', icon: ShieldAlert },
  { id: 'ciclo_integral', label: 'Ciclo de Pagos y Conciliación 11 Dominios', icon: Layers },
];

export default function FinanzasTesoreriaCxP({
  unidadesNegocio = [],
  selectedUnidad = '',
  loadingUnidades = false,
  onUnidadChange,
  canEdit = false,
  canAdmin = false,
  formatCurrency = (v) => `$${Number(v || 0).toFixed(2)}`,
}) {
  const [subTab, setSubTab] = useState('disponibilidad');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const [disponibilidad, setDisponibilidad] = useState(null);
  const [cuentasData, setCuentasData] = useState(null);
  const [schedulerEstado, setSchedulerEstado] = useState(null);
  const [priorizacion, setPriorizacion] = useState(null);
  const [programacion, setProgramacion] = useState(null);
  const [conciliacion, setConciliacion] = useState(null);
  const [excepcionesData, setExcepcionesData] = useState(null);
  const [soloDiscrepancias, setSoloDiscrepancias] = useState(false);

  // Formulario programación
  const [progForm, setProgForm] = useState({
    factura_id: '',
    fecha_programada: new Date().toISOString().slice(0, 10),
    cuenta_bancaria_id: '',
    excepcion_autorizada_id: '',
    motivo: '',
  });
  const [submittingProg, setSubmittingProg] = useState(false);

  // Formulario confirmación efectiva
  const [confForm, setConfForm] = useState({
    pago_origen_queue_id: '',
    cuenta_bancaria_id: '',
    forma_pago_id: '',
    fecha_pago: new Date().toISOString().slice(0, 10),
    numero_referencia: '',
    monto_confirmado: '',
    observaciones: '',
  });
  const [submittingConf, setSubmittingConf] = useState(false);

  // Trazabilidad por factura
  const [traceRef, setTraceRef] = useState('');
  const [traceData, setTraceData] = useState(null);
  const [traceLoading, setTraceLoading] = useState(false);

  // Solicitud de excepción
  const [excForm, setExcForm] = useState({
    factura_id: '',
    codigo_excepcion: 'EXCEDE_PRESUPUESTO',
    justificacion: '',
  });
  const [submittingExc, setSubmittingExc] = useState(false);

  const unitQuery = selectedUnidad
    ? `?unidad_negocio_pk=${encodeURIComponent(selectedUnidad)}`
    : '';

  const loadWorkspace = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const concParams = new URLSearchParams();
      if (selectedUnidad) concParams.append('unidad_negocio_pk', selectedUnidad);
      if (soloDiscrepancias) concParams.append('solo_discrepancias', 'true');

      const [dispRes, cuentasRes, schedRes, prioRes, progRes, concRes, excRes] =
        await Promise.all([
          api.get(`/finanzas/cuentas-por-pagar/tesoreria/disponibilidad${unitQuery}`),
          api.get(`/finanzas/cuentas-por-pagar/tesoreria/cuentas-autorizadas${unitQuery}`),
          api.get('/finanzas/cuentas-por-pagar/tesoreria/scheduler-estado'),
          api.get(`/finanzas/cuentas-por-pagar/tesoreria/priorizacion${unitQuery}`),
          api.get(`/finanzas/cuentas-por-pagar/tesoreria/programacion${unitQuery}`),
          api.get(`/finanzas/cuentas-por-pagar/tesoreria/conciliacion?${concParams.toString()}`),
          api.get(`/finanzas/cuentas-por-pagar/tesoreria/excepciones${unitQuery}`),
        ]);

      setDisponibilidad(dispRes?.data || null);
      setCuentasData(cuentasRes?.data || null);
      setSchedulerEstado(schedRes?.data || null);
      setPriorizacion(prioRes?.data || null);
      setProgramacion(progRes?.data || null);
      setConciliacion(concRes?.data || null);
      setExcepcionesData(excRes?.data || null);
    } catch (err) {
      setError(
        err?.response?.data?.detail ||
          err?.message ||
          'No se pudo cargar Tesorería de Obligaciones CxP.'
      );
    } finally {
      setLoading(false);
    }
  }, [selectedUnidad, soloDiscrepancias, unitQuery]);

  useEffect(() => {
    loadWorkspace();
  }, [loadWorkspace]);

  const handleProgramar = async (event) => {
    event.preventDefault();
    if (!canEdit && !canAdmin) return;
    setSubmittingProg(true);
    setError('');
    setNotice('');
    try {
      const payload = {
        factura_id: progForm.factura_id.trim(),
        fecha_programada: progForm.fecha_programada,
        ...(progForm.cuenta_bancaria_id
          ? { cuenta_bancaria_id: Number(progForm.cuenta_bancaria_id) }
          : {}),
        ...(progForm.excepcion_autorizada_id
          ? { excepcion_autorizada_id: Number(progForm.excepcion_autorizada_id) }
          : {}),
        ...(progForm.motivo.trim() ? { motivo: progForm.motivo.trim() } : {}),
      };
      await api.post('/finanzas/cuentas-por-pagar/tesoreria/programacion', payload);
      setNotice('Orden programada correctamente en la cola canónica (sin pago bancario automático).');
      await loadWorkspace();
    } catch (err) {
      setError(err?.response?.data?.detail || err?.message || 'Error al programar el pago.');
    } finally {
      setSubmittingProg(false);
    }
  };

  const handleConfirmarPago = async (event) => {
    event.preventDefault();
    if (!canAdmin) return;
    setSubmittingConf(true);
    setError('');
    setNotice('');
    try {
      const payload = {
        pago_origen_queue_id: Number(confForm.pago_origen_queue_id),
        cuenta_bancaria_id: Number(confForm.cuenta_bancaria_id),
        forma_pago_id: Number(confForm.forma_pago_id),
        fecha_pago: confForm.fecha_pago,
        numero_referencia: confForm.numero_referencia.trim(),
        monto_confirmado: Number(confForm.monto_confirmado),
        observaciones: confForm.observaciones.trim() || null,
      };
      await api.post('/finanzas/cuentas-por-pagar/tesoreria/confirmacion-pago', payload);
      setNotice('Confirmación efectiva registrada con idempotencia y auditoría canónica.');
      setConfForm((prev) => ({ ...prev, numero_referencia: '', observaciones: '' }));
      await loadWorkspace();
    } catch (err) {
      setError(err?.response?.data?.detail || err?.message || 'Error al confirmar el pago efectivo.');
    } finally {
      setSubmittingConf(false);
    }
  };

  const handleSolicitarExcepcion = async (event) => {
    event.preventDefault();
    if (!canEdit && !canAdmin) return;
    setSubmittingExc(true);
    setError('');
    setNotice('');
    try {
      await api.post('/finanzas/cuentas-por-pagar/tesoreria/excepciones/solicitar', {
        factura_id: excForm.factura_id.trim(),
        codigo_excepcion: excForm.codigo_excepcion,
        justificacion: excForm.justificacion.trim(),
      });
      setNotice('Solicitud de excepción enviada al motor canónico AUT_TES_PAGOS.');
      setExcForm((prev) => ({ ...prev, justificacion: '' }));
      await loadWorkspace();
    } catch (err) {
      setError(err?.response?.data?.detail || err?.message || 'Error al solicitar excepción.');
    } finally {
      setSubmittingExc(false);
    }
  };

  const handleConsultarTrazabilidad = async (facturaIdParam = null) => {
    const target = String(facturaIdParam || traceRef || '').trim();
    if (!target) return;
    setTraceLoading(true);
    setError('');
    try {
      const res = await api.get(
        `/finanzas/cuentas-por-pagar/tesoreria/trazabilidad/${encodeURIComponent(target)}`
      );
      setTraceData(res?.data || null);
      setTraceRef(target);
    } catch (err) {
      setTraceData(null);
      setError(err?.response?.data?.detail || err?.message || 'No se pudo consultar trazabilidad.');
    } finally {
      setTraceLoading(false);
    }
  };

  const presResumen = disponibilidad?.presupuesto?.resumen || {};
  const fondosResumen = disponibilidad?.fondos?.resumen || {};
  const cuentasOrigen = cuentasData?.cuentas_origen_empresa || [];
  const cuentasProveedor = cuentasData?.cuentas_destino_proveedor || [];
  const formasPago = cuentasData?.formas_pago_sat || [];
  const obligaciones = priorizacion?.obligaciones || [];
  const ordenesCola = programacion?.ordenes || [];

  return (
    <div className="space-y-6" data-testid="finanzas-tesoreria-cxp">
      <div className="flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between">
        <div>
          <h2 className="text-xl font-semibold text-zinc-900">
            Tesorería de Obligaciones CxP
          </h2>
          <p className="mt-1 text-sm text-zinc-500">
            Disponibilidad presupuestal y bancaria, priorización, programación, confirmación efectiva y conciliación 3 vías (separada de Tesorería de Ingresos y Cuadres Z).
          </p>
        </div>

        <div className="flex flex-wrap items-end gap-3">
          <div>
            <Label htmlFor="tesoreria-cxp-unidad" className="text-xs text-zinc-600">
              Unidad de negocio
            </Label>
            <select
              id="tesoreria-cxp-unidad"
              value={selectedUnidad || ''}
              onChange={(e) => onUnidadChange && onUnidadChange(e.target.value)}
              disabled={loadingUnidades}
              className="mt-1 h-10 min-w-52 rounded-md border border-zinc-300 bg-white px-3 text-sm"
            >
              <option value="">Todas las unidades permitidas</option>
              {(unidadesNegocio || []).map((u) => (
                <option key={u.id} value={u.id}>
                  {u.nombre || u.codigo || u.id}
                </option>
              ))}
            </select>
          </div>
          <Button variant="outline" onClick={loadWorkspace} disabled={loading}>
            <RefreshCw className={`mr-2 h-4 w-4 ${loading ? 'animate-spin' : ''}`} />
            Actualizar
          </Button>
        </div>
      </div>

      {/* Sub-navegación P1 */}
      <div className="flex flex-wrap gap-2 border-b pb-2" role="tablist" aria-label="Secciones de Tesorería CxP">
        {SUBTABS.map((t) => {
          const Icon = t.icon;
          const active = subTab === t.id;
          return (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={active}
              data-enterprise-tab-id="finanzas.tesoreria-cxp.subtabs"
              data-subtab-id={t.id}
              onClick={() => setSubTab(t.id)}
              className={`flex items-center gap-2 rounded-lg px-3 py-2 text-sm font-medium transition-colors ${
                active ? 'bg-zinc-900 text-white' : 'text-zinc-600 hover:bg-zinc-100'
              }`}
            >
              <Icon className="h-4 w-4" />
              {t.label}
            </button>
          );
        })}
      </div>

      {error && (
        <div className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800" role="alert">
          {error}
        </div>
      )}
      {notice && (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-800" role="status">
          {notice}
        </div>
      )}

      {/* TAB 1: DISPONIBILIDAD, CUENTAS Y SCHEDULER */}
      {subTab === 'disponibilidad' && (
        <div className="space-y-6">
          <div className="grid gap-4 md:grid-cols-3">
            <Card>
              <CardContent className="p-5">
                <div className="text-xs font-medium uppercase text-zinc-500">Disponibilidad Presupuestal</div>
                <div className="mt-2 text-2xl font-semibold">
                  {formatCurrency(presResumen.disponible)}
                </div>
                <div className="mt-1 text-xs text-zinc-500">
                  Estado: <span className="font-medium text-zinc-800">{disponibilidad?.presupuesto?.estado || 'N/D'}</span>
                </div>
                <div className="mt-1 text-xs text-zinc-500">
                  Presupuestado: {formatCurrency(presResumen.presupuestado)} | Comprometido CxP: {formatCurrency(presResumen.comprometido_cxp)}
                </div>
              </CardContent>
            </Card>

            <Card>
              <CardContent className="p-5">
                <div className="text-xs font-medium uppercase text-zinc-500">Disponibilidad de Fondos</div>
                <div className="mt-2 text-2xl font-semibold">
                  {formatCurrency(fondosResumen.fondos_disponibles_netos)}
                </div>
                <div className="mt-1 text-xs text-zinc-500">
                  Estado: <span className="font-medium text-zinc-800">{disponibilidad?.fondos?.estado || 'N/D'}</span>
                </div>
                <div className="mt-1 text-xs text-zinc-500">
                  Saldo bancario: {formatCurrency(fondosResumen.saldo_bancario_vigente)} | Cola CxP: {formatCurrency(fondosResumen.programado_cola_cxp)}
                </div>
              </CardContent>
            </Card>

            <Card>
              <CardContent className="p-5">
                <div className="flex items-center gap-2 text-xs font-medium uppercase text-zinc-500">
                  <Clock className="h-4 w-4" />
                  Scheduler sync_cxp_facturas
                </div>
                <div className="mt-2 text-lg font-semibold">
                  {schedulerEstado?.frescura_ok ? 'Fresco y Activo' : 'Atención / Revisar Frescura'}
                </div>
                <div className="mt-1 text-xs text-zinc-500">
                  Pausa administrativa: <span className="font-medium">{schedulerEstado?.pausa_estado || 'N/D'}</span>
                </div>
                <div className="mt-1 text-xs text-zinc-500">
                  Última sync: {schedulerEstado?.ultima_sincronizacion || 'Sin registro'} ({schedulerEstado?.filas_sincronizadas ?? 0} filas)
                </div>
              </CardContent>
            </Card>
          </div>

          <div className="grid gap-4 lg:grid-cols-2">
            <Card>
              <CardHeader>
                <CardTitle className="text-base">Cuentas Bancarias Origen Autorizadas (Enmascaradas)</CardTitle>
              </CardHeader>
              <CardContent>
                {cuentasOrigen.length === 0 ? (
                  <p className="text-sm text-zinc-500">No hay cuentas bancarias activas en el alcance actual.</p>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full text-sm">
                      <thead>
                        <tr className="border-b text-left text-xs text-zinc-500">
                          <th className="py-2 pr-3">Alias / Banco</th>
                          <th className="py-2 pr-3">Cuenta</th>
                          <th className="py-2 pr-3">Unidad</th>
                          <th className="py-2 pr-3 text-right">Saldo Vigente</th>
                          <th className="py-2">Estado</th>
                        </tr>
                      </thead>
                      <tbody>
                        {cuentasOrigen.map((c) => (
                          <tr key={c.cuenta_bancaria_id} className="border-b">
                            <td className="py-2 pr-3 font-medium">
                              {c.alias} <span className="text-xs text-zinc-500">({c.banco})</span>
                            </td>
                            <td className="py-2 pr-3 font-mono text-xs">{c.numero_cuenta_enmascarado}</td>
                            <td className="py-2 pr-3">{c.unidad_codigo || 'Sin vínculo'}</td>
                            <td className="py-2 pr-3 text-right">
                              {c.saldo_vigente == null ? 'Sin saldo' : formatCurrency(c.saldo_vigente)}
                            </td>
                            <td className="py-2 text-xs">
                              {c.autorizada_para_pago ? (
                                <span className="rounded bg-emerald-100 px-2 py-0.5 text-emerald-800">Autorizada</span>
                              ) : (
                                <span className="rounded bg-amber-100 px-2 py-0.5 text-amber-800">Pendiente vínculo</span>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle className="text-base">Cuentas Destino de Proveedores (Validadas)</CardTitle>
              </CardHeader>
              <CardContent>
                {cuentasProveedor.length === 0 ? (
                  <p className="text-sm text-zinc-500">
                    No existen cuentas bancarias de proveedor registradas en dbo.Proveedor_CuentasBancarias.
                  </p>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full text-sm">
                      <thead>
                        <tr className="border-b text-left text-xs text-zinc-500">
                          <th className="py-2 pr-3">Proveedor</th>
                          <th className="py-2 pr-3">Cuenta / CLABE</th>
                          <th className="py-2">Validación</th>
                        </tr>
                      </thead>
                      <tbody>
                        {cuentasProveedor.map((cp) => (
                          <tr key={cp.cuenta_proveedor_id} className="border-b">
                            <td className="py-2 pr-3 font-medium">{cp.proveedor_nombre}</td>
                            <td className="py-2 pr-3 font-mono text-xs">
                              {cp.clabe_enmascarada || cp.cuenta_enmascarada}
                            </td>
                            <td className="py-2 text-xs">
                              {cp.validada ? 'Validada' : 'Sin validar'}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </CardContent>
            </Card>
          </div>
        </div>
      )}

      {/* TAB 2: PRIORIZACIÓN Y PROGRAMACIÓN */}
      {subTab === 'programacion' && (
        <div className="space-y-6">
          {(canEdit || canAdmin) && (
            <Card>
              <CardHeader>
                <CardTitle className="text-base">Programar Pago Autorizado (Cola Canónica — Cero Pagos Reales)</CardTitle>
              </CardHeader>
              <CardContent>
                <form onSubmit={handleProgramar} className="grid gap-3 md:grid-cols-5">
                  <div>
                    <Label htmlFor="prog-factura-id" className="text-xs">Factura ID (CXP_...)</Label>
                    <Input
                      id="prog-factura-id"
                      value={progForm.factura_id}
                      onChange={(e) => setProgForm({ ...progForm, factura_id: e.target.value })}
                      placeholder="CXP_..."
                      required
                    />
                  </div>
                  <div>
                    <Label htmlFor="prog-fecha" className="text-xs">Fecha Programada</Label>
                    <Input
                      id="prog-fecha"
                      type="date"
                      value={progForm.fecha_programada}
                      onChange={(e) => setProgForm({ ...progForm, fecha_programada: e.target.value })}
                      required
                    />
                  </div>
                  <div>
                    <Label htmlFor="prog-cuenta" className="text-xs">Cuenta Origen (Opcional)</Label>
                    <select
                      id="prog-cuenta"
                      value={progForm.cuenta_bancaria_id}
                      onChange={(e) => setProgForm({ ...progForm, cuenta_bancaria_id: e.target.value })}
                      className="h-10 w-full rounded-md border border-zinc-300 bg-white px-2 text-sm"
                    >
                      <option value="">Sin asignar aún</option>
                      {cuentasOrigen.map((c) => (
                        <option key={c.cuenta_bancaria_id} value={c.cuenta_bancaria_id}>
                          {`${c.alias} (${c.numero_cuenta_enmascarado})`}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <Label htmlFor="prog-exc" className="text-xs">ID Excepción Autorizada</Label>
                    <Input
                      id="prog-exc"
                      type="number"
                      value={progForm.excepcion_autorizada_id}
                      onChange={(e) => setProgForm({ ...progForm, excepcion_autorizada_id: e.target.value })}
                      placeholder="Opcional"
                    />
                  </div>
                  <div className="flex items-end">
                    <Button type="submit" disabled={submittingProg} className="w-full">
                      {submittingProg ? 'Programando...' : 'Programar en Cola'}
                    </Button>
                  </div>
                </form>
              </CardContent>
            </Card>
          )}

          <Card>
            <CardHeader>
              <CardTitle className="text-base">
                Obligaciones Priorizadas ({obligaciones.length})
              </CardTitle>
            </CardHeader>
            <CardContent>
              {obligaciones.length === 0 ? (
                <p className="text-sm text-zinc-500">Sin obligaciones CxP en el alcance seleccionado.</p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead>
                      <tr className="border-b text-left text-xs text-zinc-500">
                        <th className="py-2 pr-3">Prioridad</th>
                        <th className="py-2 pr-3">Folio / Proveedor</th>
                        <th className="py-2 pr-3">Unidad</th>
                        <th className="py-2 pr-3 text-right">Saldo</th>
                        <th className="py-2 pr-3">Autorización</th>
                        <th className="py-2 pr-3">Controles / Bloqueos</th>
                        <th className="py-2">Acción</th>
                      </tr>
                    </thead>
                    <tbody>
                      {obligaciones.slice(0, 50).map((o) => (
                        <tr key={o.factura_id} className="border-b">
                          <td className="py-2 pr-3">
                            <span
                              className={`inline-block rounded border px-2 py-0.5 text-xs font-medium ${
                                PRIORITY_STYLES[o.prioridad] || PRIORITY_STYLES.NORMAL
                              }`}
                            >
                              {o.prioridad} ({o.puntaje_prioridad})
                            </span>
                          </td>
                          <td className="py-2 pr-3">
                            <div className="font-medium">{o.folio_factura}</div>
                            <div className="text-xs text-zinc-500">{o.proveedor_nombre}</div>
                          </td>
                          <td className="py-2 pr-3">{o.unidad_codigo}</td>
                          <td className="py-2 pr-3 text-right font-medium">{formatCurrency(o.saldo)}</td>
                          <td className="py-2 pr-3 text-xs">{o.estado_autorizacion_pago}</td>
                          <td className="py-2 pr-3 text-xs text-amber-700">
                            {(o.bloqueos_financieros || []).length === 0
                              ? 'Elegible'
                              : o.bloqueos_financieros.join(', ')}
                          </td>
                          <td className="py-2">
                            <div className="flex gap-1">
                              <Button
                                type="button"
                                size="sm"
                                variant="outline"
                                onClick={() => setProgForm((p) => ({ ...p, factura_id: o.factura_id }))}
                              >
                                Seleccionar
                              </Button>
                              <Button
                                type="button"
                                size="sm"
                                variant="ghost"
                                onClick={() => {
                                  setSubTab('excepciones');
                                  handleConsultarTrazabilidad(o.factura_id);
                                }}
                              >
                                Trazar
                              </Button>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle className="text-base">
                Cola de Programación ({ordenesCola.length} órdenes)
              </CardTitle>
            </CardHeader>
            <CardContent>
              {ordenesCola.length === 0 ? (
                <p className="text-sm text-zinc-500">No hay órdenes programadas en la cola de pagos.</p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead>
                      <tr className="border-b text-left text-xs text-zinc-500">
                        <th className="py-2 pr-3">Cola ID</th>
                        <th className="py-2 pr-3">Folio / Proveedor</th>
                        <th className="py-2 pr-3">Fecha Programada</th>
                        <th className="py-2 pr-3 text-right">Importe</th>
                        <th className="py-2 pr-3">Estado</th>
                        <th className="py-2">Intentos</th>
                      </tr>
                    </thead>
                    <tbody>
                      {ordenesCola.map((q) => (
                        <tr key={q.pago_origen_queue_id} className="border-b">
                          <td className="py-2 pr-3 font-mono text-xs">#{q.pago_origen_queue_id}</td>
                          <td className="py-2 pr-3">
                            {q.folio_factura} — {q.proveedor_nombre}
                          </td>
                          <td className="py-2 pr-3">{q.fecha_programada || '-'}</td>
                          <td className="py-2 pr-3 text-right font-medium">{formatCurrency(q.importe_programado)}</td>
                          <td className="py-2 pr-3 text-xs">{q.estado_envio}</td>
                          <td className="py-2 text-xs">{q.intentos}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </CardContent>
          </Card>
        </div>
      )}

      {/* TAB 3: CONFIRMACIÓN EFECTIVA DE PAGOS */}
      {subTab === 'confirmacion' && (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">
              Confirmación Efectiva de Pagos (RBAC FINANZAS_ADMINISTRAR + Segregación de Funciones)
            </CardTitle>
          </CardHeader>
          <CardContent>
            {!canAdmin ? (
              <div className="rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm text-amber-800">
                Requiere permiso RBAC <strong>FINANZAS_ADMINISTRAR</strong> y no ser el solicitante de la decisión de pago para registrar confirmaciones efectivas.
              </div>
            ) : (
              <form onSubmit={handleConfirmarPago} className="grid gap-4 md:grid-cols-3">
                <div>
                  <Label htmlFor="conf-queue-id" className="text-xs">Orden en Cola (PagoOrigenQueueID)</Label>
                  <Input
                    id="conf-queue-id"
                    type="number"
                    value={confForm.pago_origen_queue_id}
                    onChange={(e) => setConfForm({ ...confForm, pago_origen_queue_id: e.target.value })}
                    required
                  />
                </div>
                <div>
                  <Label htmlFor="conf-cuenta" className="text-xs">Cuenta Bancaria Origen Autorizada</Label>
                  <select
                    id="conf-cuenta"
                    value={confForm.cuenta_bancaria_id}
                    onChange={(e) => setConfForm({ ...confForm, cuenta_bancaria_id: e.target.value })}
                    className="h-10 w-full rounded-md border border-zinc-300 bg-white px-2 text-sm"
                    required
                  >
                    <option value="">Seleccionar cuenta...</option>
                    {cuentasOrigen.map((c) => (
                      <option key={c.cuenta_bancaria_id} value={c.cuenta_bancaria_id}>
                        {`${c.alias} (${c.numero_cuenta_enmascarado})`}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <Label htmlFor="conf-forma" className="text-xs">Forma de Pago SAT</Label>
                  <select
                    id="conf-forma"
                    value={confForm.forma_pago_id}
                    onChange={(e) => setConfForm({ ...confForm, forma_pago_id: e.target.value })}
                    className="h-10 w-full rounded-md border border-zinc-300 bg-white px-2 text-sm"
                    required
                  >
                    <option value="">Seleccionar forma SAT...</option>
                    {formasPago.map((fp) => (
                      <option key={fp.forma_pago_id} value={fp.forma_pago_id}>
                        {`${fp.clave} — ${fp.descripcion}`}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <Label htmlFor="conf-fecha" className="text-xs">Fecha Efectiva de Pago</Label>
                  <Input
                    id="conf-fecha"
                    type="date"
                    value={confForm.fecha_pago}
                    onChange={(e) => setConfForm({ ...confForm, fecha_pago: e.target.value })}
                    required
                  />
                </div>
                <div>
                  <Label htmlFor="conf-ref" className="text-xs">Referencia Bancaria / Clave SPEI</Label>
                  <Input
                    id="conf-ref"
                    value={confForm.numero_referencia}
                    onChange={(e) => setConfForm({ ...confForm, numero_referencia: e.target.value })}
                    placeholder="Clave de rastreo SPEI / folio bancario"
                    required
                  />
                </div>
                <div>
                  <Label htmlFor="conf-monto" className="text-xs">Monto Exacto Confirmado</Label>
                  <Input
                    id="conf-monto"
                    type="number"
                    step="0.01"
                    value={confForm.monto_confirmado}
                    onChange={(e) => setConfForm({ ...confForm, monto_confirmado: e.target.value })}
                    required
                  />
                </div>
                <div className="md:col-span-2">
                  <Label htmlFor="conf-obs" className="text-xs">Observaciones</Label>
                  <Input
                    id="conf-obs"
                    value={confForm.observaciones}
                    onChange={(e) => setConfForm({ ...confForm, observaciones: e.target.value })}
                    placeholder="Evidencia documental del pago"
                  />
                </div>
                <div className="flex items-end">
                  <Button type="submit" disabled={submittingConf} className="w-full">
                    {submittingConf ? 'Confirmando...' : 'Registrar Confirmación Efectiva'}
                  </Button>
                </div>
              </form>
            )}
          </CardContent>
        </Card>
      )}

      {/* TAB 4: CONCILIACIÓN 3 VÍAS */}
      {subTab === 'conciliacion' && (
        <div className="space-y-4">
          <div className="flex items-center justify-between">
            <div className="text-sm text-zinc-600">
              Conciliación Financiera, Bancaria y Fiscal (CFDI + Complementos PPD Pagos 2.0)
            </div>
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={soloDiscrepancias}
                onChange={(e) => setSoloDiscrepancias(e.target.checked)}
              />
              Solo discrepancias
            </label>
          </div>

          <div className="grid gap-4 md:grid-cols-3">
            <Card>
              <CardContent className="p-4">
                <div className="text-xs uppercase text-zinc-500">Financiera (Cola / CxP)</div>
                <div className="mt-1 text-xl font-semibold">
                  {conciliacion?.resumen?.financiera_discrepancias ?? 0} discrepancias
                </div>
                <div className="text-xs text-zinc-500">
                  de {conciliacion?.resumen?.financiera_total ?? 0} órdenes revisadas
                </div>
              </CardContent>
            </Card>
            <Card>
              <CardContent className="p-4">
                <div className="text-xs uppercase text-zinc-500">Bancaria (Pagos / Cuentas)</div>
                <div className="mt-1 text-xl font-semibold">
                  {conciliacion?.resumen?.bancaria_discrepancias ?? 0} discrepancias
                </div>
                <div className="text-xs text-zinc-500">
                  Monto confirmado: {formatCurrency(conciliacion?.resumen?.bancaria_monto_confirmado)}
                </div>
              </CardContent>
            </Card>
            <Card>
              <CardContent className="p-4">
                <div className="text-xs uppercase text-zinc-500">Fiscal (CFDI / PPD Pagos 2.0)</div>
                <div className="mt-1 text-xl font-semibold">
                  {conciliacion?.resumen?.fiscal_discrepancias ?? 0} discrepancias
                </div>
                <div className="text-xs text-zinc-500">
                  de {conciliacion?.resumen?.fiscal_total ?? 0} CFDI revisados
                </div>
              </CardContent>
            </Card>
          </div>
        </div>
      )}

      {/* TAB 5: EXCEPCIONES Y TRAZABILIDAD */}
      {subTab === 'excepciones' && (
        <div className="space-y-6">
          <Card>
            <CardHeader>
              <CardTitle className="text-base">
                Excepciones Financieras Activas ({excepcionesData?.resumen?.total ?? 0})
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-3">
              {(excepcionesData?.excepciones || []).length === 0 ? (
                <p className="text-sm text-emerald-700">Sin excepciones financieras activas.</p>
              ) : (
                excepcionesData.excepciones.map((ex, idx) => (
                  <div
                    key={`${ex.codigo}-${idx}`}
                    className={`flex items-start gap-2 rounded-lg border p-3 text-sm ${
                      ex.severidad === 'BLOQUEANTE'
                        ? 'border-red-200 bg-red-50 text-red-900'
                        : 'border-amber-200 bg-amber-50 text-amber-900'
                    }`}
                  >
                    <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                    <div>
                      <div className="font-semibold">
                        [{ex.severidad}] {ex.codigo} ({ex.dominio})
                      </div>
                      <div>{ex.mensaje}</div>
                    </div>
                  </div>
                ))
              )}

              {(canEdit || canAdmin) && (
                <form onSubmit={handleSolicitarExcepcion} className="mt-4 grid gap-3 border-t pt-4 md:grid-cols-4">
                  <Input
                    placeholder="Factura ID (CXP_...)"
                    value={excForm.factura_id}
                    onChange={(e) => setExcForm({ ...excForm, factura_id: e.target.value })}
                    required
                  />
                  <Input
                    placeholder="Código excepción"
                    value={excForm.codigo_excepcion}
                    onChange={(e) => setExcForm({ ...excForm, codigo_excepcion: e.target.value })}
                    required
                  />
                  <Input
                    placeholder="Justificación formal (min 10 chars)"
                    value={excForm.justificacion}
                    onChange={(e) => setExcForm({ ...excForm, justificacion: e.target.value })}
                    required
                  />
                  <Button type="submit" disabled={submittingExc}>
                    {submittingExc ? 'Solicitando...' : 'Solicitar Excepción AUT_TES_PAGOS'}
                  </Button>
                </form>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle className="text-base">Trazabilidad Integral de Obligación CxP</CardTitle>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="flex gap-2">
                <Input
                  placeholder="Ingrese CXP_<id_sync> o CXP_<hash_origen>"
                  value={traceRef}
                  onChange={(e) => setTraceRef(e.target.value)}
                />
                <Button type="button" onClick={() => handleConsultarTrazabilidad()} disabled={traceLoading}>
                  <Search className="mr-2 h-4 w-4" />
                  {traceLoading ? 'Consultando...' : 'Consultar'}
                </Button>
              </div>

              {traceData && (
                <div className="grid gap-3 md:grid-cols-5 text-xs" data-testid="trazabilidad-result">
                  <div className="rounded border p-3">
                    <div className="font-semibold">Decisiones</div>
                    <div className="mt-1 text-lg">{traceData.cadena_trazabilidad?.decisiones?.length ?? 0}</div>
                  </div>
                  <div className="rounded border p-3">
                    <div className="font-semibold">AUT_TES_PAGOS</div>
                    <div className="mt-1 text-lg">{traceData.cadena_trazabilidad?.autorizaciones?.length ?? 0}</div>
                  </div>
                  <div className="rounded border p-3">
                    <div className="font-semibold">Cola Programación</div>
                    <div className="mt-1 text-lg">{traceData.cadena_trazabilidad?.cola_programacion?.length ?? 0}</div>
                  </div>
                  <div className="rounded border p-3">
                    <div className="font-semibold">Pagos Confirmados</div>
                    <div className="mt-1 text-lg">{traceData.cadena_trazabilidad?.pagos_confirmados?.length ?? 0}</div>
                  </div>
                  <div className="rounded border p-3">
                    <div className="font-semibold">CFDI / PPD</div>
                    <div className="mt-1 text-lg">{traceData.cadena_trazabilidad?.documentos_fiscales?.length ?? 0}</div>
                  </div>
                </div>
              )}
            </CardContent>
          </Card>
        </div>
      )}

      {/* TAB 6: CICLO COMPLETO DE PAGOS (11 ETAPAS) Y CONCILIACIÓN INTEGRAL (11 DOMINIOS) P2/P3 */}
      {subTab === 'ciclo_integral' && (
        <FinanzasCicloPagosConciliacion
          unidadesNegocio={unidadesNegocio}
          selectedUnidad={selectedUnidad}
          onUnidadChange={onUnidadChange}
          canEdit={canEdit}
          canAdmin={canAdmin}
          formatCurrency={formatCurrency}
        />
      )}
    </div>
  );
}
