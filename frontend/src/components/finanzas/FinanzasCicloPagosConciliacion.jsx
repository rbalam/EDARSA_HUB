import React, { useCallback, useEffect, useState } from 'react';
import { Card, CardContent, CardHeader, CardTitle } from '../ui/card';
import { Button } from '../ui/button';
import { Badge } from '../ui/badge';
import { Input } from '../ui/input';
import { Label } from '../ui/label';
import {
  AlertTriangle,
  ArrowRight,
  CalendarClock,
  CheckCircle2,
  Download,
  FileSpreadsheet,
  Lock,
  RefreshCw,
  RotateCcw,
  Search,
  Send,
  ShieldAlert,
  ShieldCheck,
  XCircle,
} from 'lucide-react';
import { toast } from 'sonner';
import api from '../../lib/api';

const ESTADO_BADGE_CLASS = {
  PAGADA: 'bg-emerald-100 text-emerald-800 border-emerald-200',
  AUTORIZADA: 'bg-emerald-100 text-emerald-800 border-emerald-200',
  CONFIRMADA_BANCARIA: 'bg-emerald-100 text-emerald-800 border-emerald-200',
  PUE_EXENTO: 'bg-emerald-100 text-emerald-800 border-emerald-200',
  PPD_COMPLETO: 'bg-emerald-100 text-emerald-800 border-emerald-200',
  CONCILIADO: 'bg-emerald-100 text-emerald-800 border-emerald-200',
  COMPLETADA: 'bg-emerald-100 text-emerald-800 border-emerald-200',
  PARCIALMENTE_PAGADA: 'bg-blue-100 text-blue-800 border-blue-200',
  PROGRAMADA: 'bg-blue-100 text-blue-800 border-blue-200',
  EN_PROCESO: 'bg-amber-100 text-amber-800 border-amber-200',
  INSTRUCCION_ENVIADA: 'bg-amber-100 text-amber-800 border-amber-200',
  PPD_PENDIENTE_COMPLEMENTO: 'bg-amber-100 text-amber-800 border-amber-200',
  PPD_PARCIAL: 'bg-amber-100 text-amber-800 border-amber-200',
  PENDIENTE: 'bg-zinc-100 text-zinc-700 border-zinc-200',
  SIN_DECISION: 'bg-zinc-100 text-zinc-600 border-zinc-200',
  SIN_INSTRUCCION: 'bg-zinc-100 text-zinc-600 border-zinc-200',
  SIN_CFDI: 'bg-zinc-100 text-zinc-600 border-zinc-200',
  PPD_VENCIDO: 'bg-red-100 text-red-800 border-red-200',
  CFDI_CANCELADO: 'bg-red-100 text-red-800 border-red-200',
  RECHAZADA_BANCARIA: 'bg-red-100 text-red-800 border-red-200',
  RECHAZADA: 'bg-red-100 text-red-800 border-red-200',
  INVALIDADA: 'bg-red-100 text-red-800 border-red-200',
  REVERTIDA: 'bg-rose-100 text-rose-800 border-rose-200',
  CANCELADA: 'bg-zinc-200 text-zinc-700 border-zinc-300',
  BLOQUEADA: 'bg-red-100 text-red-800 border-red-200',
  CON_DISCREPANCIAS: 'bg-amber-100 text-amber-800 border-amber-200',
  CRITICA: 'bg-red-100 text-red-800 border-red-200',
  ALTA: 'bg-orange-100 text-orange-800 border-orange-200',
  MEDIA: 'bg-amber-100 text-amber-800 border-amber-200',
};

const DOMINIO_ETIQUETAS = {
  COMPRAS: '1. Compras (OC)',
  RECEPCIONES: '2. Recepciones',
  DOCUMENTOS_FISCALES: '3. Documentos Fiscales (CFDI/PPD)',
  CUENTAS_POR_PAGAR: '4. Cuentas por Pagar',
  PAGOS: '5. Pagos Efectivos vs Instrucciones',
  PRESUPUESTOS: '6. Presupuestos',
  TESORERIA: '7. Tesorería y Autorizaciones',
  BANCOS: '8. Bancos y Liquidez',
  COA: '9. COA Expedientes',
  CONTABILIDAD: '10. Contabilidad y Auditoría',
  MPRO_SYNC: '11. MPRO Sincronizado',
};

const defaultCurrency = (val) =>
  new Intl.NumberFormat('es-MX', {
    style: 'currency',
    currency: 'MXN',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(Number(val || 0));

export default function FinanzasCicloPagosConciliacion({
  unidadesNegocio = [],
  selectedUnidad = '',
  onUnidadChange = () => {},
  canEdit = false,
  canAdmin = false,
  formatCurrency = defaultCurrency,
}) {
  const [vista, setVista] = useState('conciliacion');
  const [soloDiscrepancias, setSoloDiscrepancias] = useState(false);
  const [dominioFiltro, setDominioFiltro] = useState('');
  const [conciliacion, setConciliacion] = useState(null);
  const [loadingConc, setLoadingConc] = useState(false);
  const [exportingCsv, setExportingCsv] = useState(false);

  // Estado del ciclo de 11 etapas
  const [facturaConsulta, setFacturaConsulta] = useState('');
  const [cicloData, setCicloData] = useState(null);
  const [loadingCiclo, setLoadingCiclo] = useState(false);
  const [submittingAction, setSubmittingAction] = useState(false);

  // Formularios operativos claros (sin pagos reales)
  const [instForm, setInstForm] = useState({
    pago_origen_queue_id: '',
    cuenta_bancaria_id: '',
    observaciones: '',
  });
  const [reprogForm, setReprogForm] = useState({
    pago_origen_queue_id: '',
    nueva_fecha_programada: '',
    motivo: '',
  });
  const [cancelForm, setCancelForm] = useState({
    pago_origen_queue_id: '',
    motivo: '',
  });
  const [rechazoForm, setRechazoForm] = useState({
    pago_origen_queue_id: '',
    codigo_rechazo: '',
    motivo: '',
  });
  const [reversionForm, setReversionForm] = useState({
    pago_id: '',
    motivo: '',
  });

  const cargarConciliacion = useCallback(async () => {
    setLoadingConc(true);
    try {
      const params = new URLSearchParams();
      if (selectedUnidad) params.set('unidad_negocio_pk', selectedUnidad);
      if (soloDiscrepancias) params.set('solo_discrepancias', 'true');
      if (dominioFiltro) params.set('dominio', dominioFiltro);
      const qs = params.toString() ? `?${params.toString()}` : '';
      const res = await api.get(`/finanzas/cuentas-por-pagar/conciliacion-integral${qs}`);
      setConciliacion(res.data || null);
    } catch (err) {
      toast.error(err?.response?.data?.detail || 'No se pudo cargar la conciliación integral.');
    } finally {
      setLoadingConc(false);
    }
  }, [selectedUnidad, soloDiscrepancias, dominioFiltro]);

  useEffect(() => {
    cargarConciliacion();
  }, [cargarConciliacion]);

  const handleExportarCsv = async () => {
    setExportingCsv(true);
    try {
      const params = new URLSearchParams();
      if (selectedUnidad) params.set('unidad_negocio_pk', selectedUnidad);
      if (soloDiscrepancias) params.set('solo_discrepancias', 'true');
      if (dominioFiltro) params.set('dominio', dominioFiltro);
      const qs = params.toString() ? `?${params.toString()}` : '';
      const res = await api.get(`/finanzas/cuentas-por-pagar/conciliacion-integral/export${qs}`, {
        responseType: 'blob',
      });
      const blob = new Blob([res.data], { type: 'text/csv;charset=utf-8;' });
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `conciliacion_integral_cxp_${new Date().toISOString().slice(0, 10)}.csv`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      window.URL.revokeObjectURL(url);
      toast.success('Archivo CSV de conciliación descargado.');
    } catch (err) {
      toast.error(err?.response?.data?.detail || 'No se pudo exportar el CSV de conciliación.');
    } finally {
      setExportingCsv(false);
    }
  };

  const consultarCicloFactura = async (idOverride) => {
    const fid = String(idOverride || facturaConsulta || '').trim();
    if (!fid) {
      toast.error('Escriba el número o identificador de la factura.');
      return;
    }
    setLoadingCiclo(true);
    try {
      const res = await api.get(`/finanzas/cuentas-por-pagar/ciclo/estado/${encodeURIComponent(fid)}`);
      setCicloData(res.data || null);
    } catch (err) {
      toast.error(err?.response?.data?.detail || 'No se pudo consultar el ciclo de la factura.');
      setCicloData(null);
    } finally {
      setLoadingCiclo(false);
    }
  };

  const ejecutarAccionCiclo = async (endpoint, payload, successMsg) => {
    setSubmittingAction(true);
    try {
      await api.post(endpoint, payload);
      toast.success(successMsg);
      if (facturaConsulta) {
        await consultarCicloFactura(facturaConsulta);
      }
      await cargarConciliacion();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      const msg =
        typeof detail === 'string'
          ? detail
          : detail?.bloqueos
          ? `Cierre bloqueado: ${detail.bloqueos.join(', ')}`
          : 'No se pudo completar la operación.';
      toast.error(msg);
    } finally {
      setSubmittingAction(false);
    }
  };

  const resumen = conciliacion?.resumen || {};
  const dominios = conciliacion?.dominios || [];
  const hallazgos = conciliacion?.hallazgos || [];
  const cuatro = cicloData?.cuatro_estados || null;

  return (
    <div className="space-y-4" data-testid="finanzas-ciclo-conciliacion">
      {/* Encabezado claro en lenguaje natural */}
      <Card className="border-zinc-200">
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <CardTitle className="text-lg flex items-center gap-2">
                <ShieldCheck className="h-5 w-5 text-emerald-700" />
                Ciclo Completo de Pagos y Conciliación Integral (11 Dominios)
              </CardTitle>
              <p className="text-xs text-zinc-500 mt-1">
                Seguimiento paso a paso desde la factura hasta el cierre fiscal. Las instrucciones bancarias
                se generan en modo seguro sin ejecutar transferencias reales.
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                type="button"
                variant={vista === 'conciliacion' ? 'default' : 'outline'}
                size="sm"
                onClick={() => setVista('conciliacion')}
                data-testid="tab-conciliacion-11"
              >
                <FileSpreadsheet className="h-4 w-4 mr-1" />
                Conciliación 11 Dominios
              </Button>
              <Button
                type="button"
                variant={vista === 'ciclo' ? 'default' : 'outline'}
                size="sm"
                onClick={() => setVista('ciclo')}
                data-testid="tab-ciclo-11"
              >
                <ArrowRight className="h-4 w-4 mr-1" />
                Ciclo de Pago (11 Etapas)
              </Button>
            </div>
          </div>
        </CardHeader>
      </Card>

      {/* VISTA 1: CONCILIACIÓN INTEGRAL 11 DOMINIOS */}
      {vista === 'conciliacion' && (
        <div className="space-y-4">
          <Card>
            <CardContent className="pt-4 space-y-4">
              <div className="flex flex-wrap items-end gap-3">
                <div className="min-w-48">
                  <Label className="text-xs">Unidad de Negocio</Label>
                  <select
                    aria-label="Filtrar unidad de negocio conciliación"
                    className="mt-1 w-full rounded-md border border-zinc-300 px-2.5 py-2 text-sm bg-white"
                    value={selectedUnidad}
                    onChange={(e) => onUnidadChange(e.target.value)}
                  >
                    <option value="">Todas las unidades permitidas</option>
                    {unidadesNegocio.map((u) => (
                      <option key={u.unidad_negocio_pk || u.id} value={u.unidad_negocio_pk || u.id}>
                        {u.nombre || u.codigo}
                      </option>
                    ))}
                  </select>
                </div>

                <div className="min-w-52">
                  <Label className="text-xs">Dominio</Label>
                  <select
                    aria-label="Filtrar dominio conciliación"
                    className="mt-1 w-full rounded-md border border-zinc-300 px-2.5 py-2 text-sm bg-white"
                    value={dominioFiltro}
                    onChange={(e) => setDominioFiltro(e.target.value)}
                  >
                    <option value="">Todos los dominios (11)</option>
                    {Object.entries(DOMINIO_ETIQUETAS).map(([code, label]) => (
                      <option key={code} value={code}>
                        {label}
                      </option>
                    ))}
                  </select>
                </div>

                <label className="flex items-center gap-2 text-sm text-zinc-700 pb-2 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={soloDiscrepancias}
                    onChange={(e) => setSoloDiscrepancias(e.target.checked)}
                  />
                  Mostrar solo diferencias
                </label>

                <div className="flex items-center gap-2 ml-auto">
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={cargarConciliacion}
                    disabled={loadingConc}
                  >
                    <RefreshCw className={`h-4 w-4 mr-1 ${loadingConc ? 'animate-spin' : ''}`} />
                    Actualizar
                  </Button>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={handleExportarCsv}
                    disabled={exportingCsv}
                    data-testid="exportar-conciliacion-csv"
                  >
                    <Download className="h-4 w-4 mr-1" />
                    Exportar CSV
                  </Button>
                </div>
              </div>

              {/* Resumen ejecutivo (valores autoritativos del backend) */}
              <div className="grid grid-cols-1 md:grid-cols-4 gap-3">
                <div className="rounded-lg border p-3 bg-emerald-50/50">
                  <p className="text-xs text-zinc-600">Pagos efectivos confirmados</p>
                  <p className="text-lg font-bold text-emerald-800" data-testid="kpi-pagos-efectivos">
                    {formatCurrency(resumen.monto_pagos_efectivos || 0)}
                  </p>
                  <p className="text-xs text-zinc-500">
                    {resumen.pagos_efectivos_confirmados || 0} pagos aplicados en banco
                  </p>
                </div>
                <div className="rounded-lg border p-3 bg-amber-50/60">
                  <p className="text-xs text-zinc-600">Instrucciones enviadas (NO efectivas)</p>
                  <p className="text-lg font-bold text-amber-800" data-testid="kpi-instrucciones-no-efectivas">
                    {formatCurrency(resumen.monto_instrucciones_no_efectivas || 0)}
                  </p>
                  <p className="text-xs text-amber-700">
                    {resumen.instrucciones_enviadas_no_efectivas || 0} pendientes de confirmación bancaria
                  </p>
                </div>
                <div className="rounded-lg border p-3 bg-zinc-50">
                  <p className="text-xs text-zinc-600">Dominios conciliados</p>
                  <p className="text-lg font-bold text-zinc-800">
                    {resumen.dominios_conciliados || 0} / {resumen.total_dominios || 11}
                  </p>
                  <p className="text-xs text-zinc-500">
                    {resumen.dominios_disponibles || 0} fuentes SQL activas
                  </p>
                </div>
                <div className="rounded-lg border p-3 bg-red-50/50">
                  <p className="text-xs text-zinc-600">Diferencias detectadas</p>
                  <p className="text-lg font-bold text-red-800">
                    {resumen.total_discrepancias || 0}
                  </p>
                  <p className="text-xs text-red-700">
                    {resumen.discrepancias_criticas || 0} de atención inmediata
                  </p>
                </div>
              </div>

              {/* Tarjetas de los 11 dominios */}
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2.5">
                {dominios.map((dom) => (
                  <div
                    key={dom.dominio}
                    className="rounded-lg border border-zinc-200 p-3 flex flex-col justify-between bg-white"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <span className="text-sm font-medium text-zinc-800">
                        {DOMINIO_ETIQUETAS[dom.dominio] || dom.dominio}
                      </span>
                      <Badge
                        variant="outline"
                        className={ESTADO_BADGE_CLASS[dom.estado] || ESTADO_BADGE_CLASS.PENDIENTE}
                      >
                        {dom.estado}
                      </Badge>
                    </div>
                    <div className="mt-2 flex items-center justify-between text-xs text-zinc-500">
                      <span>Revisados: {dom.registros_evaluados}</span>
                      <span className={dom.discrepancias > 0 ? 'text-red-700 font-semibold' : 'text-emerald-700'}>
                        Diferencias: {dom.discrepancias}
                      </span>
                    </div>
                  </div>
                ))}
              </div>

              {/* Tabla de hallazgos con 4 estados separados */}
              <div className="overflow-x-auto border rounded-lg">
                <table className="w-full text-xs">
                  <thead className="bg-zinc-50 border-b">
                    <tr>
                      <th className="p-2 text-left">Dominio</th>
                      <th className="p-2 text-left">Severidad</th>
                      <th className="p-2 text-left">Referencia</th>
                      <th className="p-2 text-left">4 Estados (Fin / Fis / Ban / Aut)</th>
                      <th className="p-2 text-right">Diferencia</th>
                      <th className="p-2 text-left">Qué ocurrió y qué hacer</th>
                    </tr>
                  </thead>
                  <tbody>
                    {hallazgos.length === 0 ? (
                      <tr>
                        <td colSpan={6} className="p-6 text-center text-zinc-500">
                          <CheckCircle2 className="h-5 w-5 mx-auto mb-1 text-emerald-600" />
                          Sin diferencias abiertas para los filtros seleccionados.
                        </td>
                      </tr>
                    ) : (
                      hallazgos.map((h, idx) => (
                        <tr key={`${h.codigo}-${h.referencia}-${idx}`} className="border-b hover:bg-zinc-50/70">
                          <td className="p-2 font-medium">{DOMINIO_ETIQUETAS[h.dominio] || h.dominio}</td>
                          <td className="p-2">
                            <Badge variant="outline" className={ESTADO_BADGE_CLASS[h.severidad] || ''}>
                              {h.severidad}
                            </Badge>
                          </td>
                          <td className="p-2">
                            <div className="font-mono">{h.referencia}</div>
                            {h.proveedor && <div className="text-zinc-500">{h.proveedor}</div>}
                          </td>
                          <td className="p-2 space-y-1">
                            <div className="flex flex-wrap gap-1">
                              <Badge variant="outline" className={ESTADO_BADGE_CLASS[h.estados_separados?.financiero] || ''}>
                                Fin: {h.estados_separados?.financiero}
                              </Badge>
                              <Badge variant="outline" className={ESTADO_BADGE_CLASS[h.estados_separados?.fiscal] || ''}>
                                Fis: {h.estados_separados?.fiscal}
                              </Badge>
                              <Badge variant="outline" className={ESTADO_BADGE_CLASS[h.estados_separados?.bancario] || ''}>
                                Ban: {h.estados_separados?.bancario}
                              </Badge>
                              <Badge variant="outline" className={ESTADO_BADGE_CLASS[h.estados_separados?.autorizacion] || ''}>
                                Aut: {h.estados_separados?.autorizacion}
                              </Badge>
                            </div>
                          </td>
                          <td className="p-2 text-right font-semibold">{formatCurrency(h.diferencia)}</td>
                          <td className="p-2">
                            <div className="text-zinc-800">{h.mensaje}</div>
                            <div className="text-zinc-500 mt-0.5">{h.accion_sugerida}</div>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </CardContent>
          </Card>
        </div>
      )}

      {/* VISTA 2: CICLO COMPLETO DE 11 ETAPAS + ACCIONES CONTROLADAS */}
      {vista === 'ciclo' && (
        <div className="space-y-4">
          <Card>
            <CardContent className="pt-4 space-y-4">
              <div className="flex flex-wrap items-end gap-2">
                <div className="flex-1 min-w-60">
                  <Label className="text-xs">Consultar factura por ID de obligación o Hash</Label>
                  <Input
                    value={facturaConsulta}
                    onChange={(e) => setFacturaConsulta(e.target.value)}
                    placeholder="Ejemplo: 1001"
                    className="mt-1"
                    data-testid="input-ciclo-factura-id"
                  />
                </div>
                <Button
                  type="button"
                  onClick={() => consultarCicloFactura()}
                  disabled={loadingCiclo}
                  data-testid="btn-consultar-ciclo"
                >
                  <Search className="h-4 w-4 mr-1" />
                  {loadingCiclo ? 'Consultando...' : 'Ver ciclo completo'}
                </Button>
              </div>

              {cicloData && cuatro && (
                <div className="space-y-4">
                  {/* Aviso explícito cuando hay instrucción enviada aún no confirmada */}
                  {cuatro.instruccion_enviada_sin_confirmar && (
                    <div
                      className="rounded-lg border border-amber-300 bg-amber-50 p-3 flex items-start gap-2 text-xs text-amber-900"
                      data-testid="aviso-instruccion-no-efectiva"
                    >
                      <AlertTriangle className="h-4 w-4 mt-0.5 shrink-0 text-amber-700" />
                      <div>
                        <strong>Instrucción bancaria enviada — aún NO es un pago efectivo.</strong> El saldo de la
                        factura permanece intacto hasta que se confirme la operación con referencia bancaria.
                      </div>
                    </div>
                  )}

                  {/* 4 Estados separados */}
                  <div className="grid grid-cols-2 md:grid-cols-4 gap-2.5">
                    <div className="rounded-lg border p-2.5">
                      <div className="text-[11px] text-zinc-500">Estado Financiero</div>
                      <Badge variant="outline" className={`mt-1 ${ESTADO_BADGE_CLASS[cuatro.estado_financiero] || ''}`}>
                        {cuatro.estado_financiero}
                      </Badge>
                    </div>
                    <div className="rounded-lg border p-2.5">
                      <div className="text-[11px] text-zinc-500">Estado de Autorización</div>
                      <Badge variant="outline" className={`mt-1 ${ESTADO_BADGE_CLASS[cuatro.estado_autorizacion] || ''}`}>
                        {cuatro.estado_autorizacion}
                      </Badge>
                    </div>
                    <div className="rounded-lg border p-2.5">
                      <div className="text-[11px] text-zinc-500">Estado Bancario</div>
                      <Badge variant="outline" className={`mt-1 ${ESTADO_BADGE_CLASS[cuatro.estado_bancario] || ''}`}>
                        {cuatro.estado_bancario}
                      </Badge>
                    </div>
                    <div className="rounded-lg border p-2.5">
                      <div className="text-[11px] text-zinc-500">Estado Fiscal (CFDI / PPD)</div>
                      <Badge variant="outline" className={`mt-1 ${ESTADO_BADGE_CLASS[cuatro.estado_fiscal] || ''}`}>
                        {cuatro.estado_fiscal}
                      </Badge>
                    </div>
                  </div>

                  {/* Pagos parciales */}
                  <div className="grid grid-cols-2 md:grid-cols-4 gap-2.5 text-xs">
                    <div className="rounded-lg bg-zinc-50 border p-2.5">
                      <span className="text-zinc-500 block">Monto original</span>
                      <span className="font-bold text-sm">{formatCurrency(cicloData.parciales?.monto_original)}</span>
                    </div>
                    <div className="rounded-lg bg-emerald-50 border p-2.5">
                      <span className="text-zinc-500 block">Pagado efectivo</span>
                      <span className="font-bold text-sm text-emerald-800">
                        {formatCurrency(cicloData.parciales?.monto_pagado_confirmado)} (
                        {cicloData.parciales?.porcentaje_pagado || 0}%)
                      </span>
                    </div>
                    <div className="rounded-lg bg-amber-50 border p-2.5">
                      <span className="text-zinc-500 block">En tránsito (no efectivo)</span>
                      <span className="font-bold text-sm text-amber-800">
                        {formatCurrency(cicloData.parciales?.monto_en_transito_no_efectivo)}
                      </span>
                    </div>
                    <div className="rounded-lg bg-blue-50 border p-2.5">
                      <span className="text-zinc-500 block">Saldo por programar</span>
                      <span className="font-bold text-sm text-blue-800">
                        {formatCurrency(cicloData.parciales?.saldo_disponible_para_programar)}
                      </span>
                    </div>
                  </div>

                  {/* Stepper de 11 etapas */}
                  <div>
                    <div className="text-xs font-semibold text-zinc-700 mb-2">
                      Avance de las 11 etapas del proceso
                    </div>
                    <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-2">
                      {(cicloData.etapas_11 || []).map((et) => (
                        <div key={et.codigo} className="rounded border p-2 flex items-center justify-between text-xs">
                          <span className="font-medium text-zinc-700">{et.nombre}</span>
                          <Badge variant="outline" className={ESTADO_BADGE_CLASS[et.estado] || ''}>
                            {et.estado}
                          </Badge>
                        </div>
                      ))}
                    </div>
                  </div>

                  {/* Botón de cierre fail-closed */}
                  <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border p-3 bg-zinc-50">
                    <div className="text-xs">
                      <span className="font-semibold">Estado de cierre: </span>
                      <Badge
                        variant="outline"
                        className={
                          cicloData.cierre?.cerrable
                            ? ESTADO_BADGE_CLASS.COMPLETADA
                            : ESTADO_BADGE_CLASS.BLOQUEADA
                        }
                      >
                        {cicloData.cierre?.estado_cierre}
                      </Badge>
                      {(cicloData.cierre?.bloqueos || []).length > 0 && (
                        <div className="text-red-700 mt-1">
                          Pendientes para cerrar: {cicloData.cierre.bloqueos.join(' · ')}
                        </div>
                      )}
                    </div>
                    <Button
                      type="button"
                      size="sm"
                      disabled={!(canEdit || canAdmin) || submittingAction || !cicloData.cierre?.cerrable}
                      onClick={() =>
                        ejecutarAccionCiclo(
                          '/finanzas/cuentas-por-pagar/ciclo/cierre-obligacion',
                          { factura_id: cicloData.factura_id },
                          'Obligación certificada como cerrada.'
                        )
                      }
                      data-testid="btn-cerrar-obligacion"
                    >
                      <Lock className="h-4 w-4 mr-1" />
                      Certificar cierre
                    </Button>
                  </div>
                </div>
              )}
            </CardContent>
          </Card>

          {/* Panel de operaciones controladas (respetando RBAC canEdit / canAdmin) */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-sm flex items-center gap-1.5">
                  <Send className="h-4 w-4 text-blue-700" />
                  Emitir Instrucción Bancaria (Modo Offline / Sin pago real)
                </CardTitle>
              </CardHeader>
              <CardContent className="space-y-2 text-xs">
                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <Label className="text-xs">ID Orden en Cola</Label>
                    <Input
                      type="number"
                      value={instForm.pago_origen_queue_id}
                      onChange={(e) => setInstForm({ ...instForm, pago_origen_queue_id: e.target.value })}
                    />
                  </div>
                  <div>
                    <Label className="text-xs">ID Cuenta Bancaria Autorizada</Label>
                    <Input
                      type="number"
                      value={instForm.cuenta_bancaria_id}
                      onChange={(e) => setInstForm({ ...instForm, cuenta_bancaria_id: e.target.value })}
                    />
                  </div>
                </div>
                <Input
                  placeholder="Observaciones de tesorería (opcional)"
                  value={instForm.observaciones}
                  onChange={(e) => setInstForm({ ...instForm, observaciones: e.target.value })}
                />
                <Button
                  type="button"
                  size="sm"
                  disabled={!(canEdit || canAdmin) || submittingAction || !instForm.pago_origen_queue_id || !instForm.cuenta_bancaria_id}
                  onClick={() =>
                    ejecutarAccionCiclo(
                      '/finanzas/cuentas-por-pagar/ciclo/instruccion-bancaria',
                      {
                        pago_origen_queue_id: Number(instForm.pago_origen_queue_id),
                        cuenta_bancaria_id: Number(instForm.cuenta_bancaria_id),
                        observaciones: instForm.observaciones || null,
                      },
                      'Instrucción bancaria offline generada (pendiente de confirmación bancaria).'
                    )
                  }
                >
                  Generar instrucción offline
                </Button>
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-sm flex items-center gap-1.5">
                  <CalendarClock className="h-4 w-4 text-indigo-700" />
                  Reprogramar o Cancelar Orden
                </CardTitle>
              </CardHeader>
              <CardContent className="space-y-2 text-xs">
                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <Label className="text-xs">ID Orden en Cola</Label>
                    <Input
                      type="number"
                      value={reprogForm.pago_origen_queue_id}
                      onChange={(e) => {
                        setReprogForm({ ...reprogForm, pago_origen_queue_id: e.target.value });
                        setCancelForm({ ...cancelForm, pago_origen_queue_id: e.target.value });
                      }}
                    />
                  </div>
                  <div>
                    <Label className="text-xs">Nueva fecha programada</Label>
                    <Input
                      type="date"
                      value={reprogForm.nueva_fecha_programada}
                      onChange={(e) => setReprogForm({ ...reprogForm, nueva_fecha_programada: e.target.value })}
                    />
                  </div>
                </div>
                <Input
                  placeholder="Motivo obligatorio (mín. 5 caracteres)"
                  value={reprogForm.motivo}
                  onChange={(e) => {
                    setReprogForm({ ...reprogForm, motivo: e.target.value });
                    setCancelForm({ ...cancelForm, motivo: e.target.value });
                  }}
                />
                <div className="flex gap-2">
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={!(canEdit || canAdmin) || submittingAction || !reprogForm.pago_origen_queue_id || !reprogForm.nueva_fecha_programada}
                    onClick={() =>
                      ejecutarAccionCiclo(
                        '/finanzas/cuentas-por-pagar/ciclo/reprogramar',
                        {
                          pago_origen_queue_id: Number(reprogForm.pago_origen_queue_id),
                          nueva_fecha_programada: reprogForm.nueva_fecha_programada,
                          motivo: reprogForm.motivo,
                        },
                        'Orden reprogramada correctamente.'
                      )
                    }
                  >
                    Reprogramar
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="destructive"
                    disabled={!(canEdit || canAdmin) || submittingAction || !cancelForm.pago_origen_queue_id}
                    onClick={() =>
                      ejecutarAccionCiclo(
                        '/finanzas/cuentas-por-pagar/ciclo/cancelar',
                        {
                          pago_origen_queue_id: Number(cancelForm.pago_origen_queue_id),
                          motivo: cancelForm.motivo,
                        },
                        'Orden cancelada correctamente.'
                      )
                    }
                  >
                    <XCircle className="h-4 w-4 mr-1" />
                    Cancelar orden
                  </Button>
                </div>
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-sm flex items-center gap-1.5">
                  <ShieldAlert className="h-4 w-4 text-red-700" />
                  Registrar Rechazo Bancario (Solo Administrador)
                </CardTitle>
              </CardHeader>
              <CardContent className="space-y-2 text-xs">
                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <Label className="text-xs">ID Orden en Tránsito</Label>
                    <Input
                      type="number"
                      value={rechazoForm.pago_origen_queue_id}
                      onChange={(e) => setRechazoForm({ ...rechazoForm, pago_origen_queue_id: e.target.value })}
                    />
                  </div>
                  <div>
                    <Label className="text-xs">Código de rechazo bancario</Label>
                    <Input
                      placeholder="Ej. SPEI_03"
                      value={rechazoForm.codigo_rechazo}
                      onChange={(e) => setRechazoForm({ ...rechazoForm, codigo_rechazo: e.target.value })}
                    />
                  </div>
                </div>
                <Input
                  placeholder="Motivo reportado por el banco"
                  value={rechazoForm.motivo}
                  onChange={(e) => setRechazoForm({ ...rechazoForm, motivo: e.target.value })}
                />
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={!canAdmin || submittingAction || !rechazoForm.pago_origen_queue_id || !rechazoForm.codigo_rechazo}
                  onClick={() =>
                    ejecutarAccionCiclo(
                      '/finanzas/cuentas-por-pagar/ciclo/rechazo-bancario',
                      {
                        pago_origen_queue_id: Number(rechazoForm.pago_origen_queue_id),
                        codigo_rechazo: rechazoForm.codigo_rechazo,
                        motivo: rechazoForm.motivo,
                      },
                      'Rechazo bancario registrado; la orden queda habilitada para reprogramación.'
                    )
                  }
                >
                  Registrar rechazo bancario
                </Button>
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-sm flex items-center gap-1.5">
                  <RotateCcw className="h-4 w-4 text-rose-700" />
                  Revertir Pago Confirmado (Solo Administrador · Con SoD)
                </CardTitle>
              </CardHeader>
              <CardContent className="space-y-2 text-xs">
                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <Label className="text-xs">ID Pago Confirmado</Label>
                    <Input
                      type="number"
                      value={reversionForm.pago_id}
                      onChange={(e) => setReversionForm({ ...reversionForm, pago_id: e.target.value })}
                    />
                  </div>
                  <div>
                    <Label className="text-xs">Motivo de reversión (mín. 8 car.)</Label>
                    <Input
                      placeholder="Justificación auditable"
                      value={reversionForm.motivo}
                      onChange={(e) => setReversionForm({ ...reversionForm, motivo: e.target.value })}
                    />
                  </div>
                </div>
                <Button
                  type="button"
                  size="sm"
                  variant="destructive"
                  disabled={!canAdmin || submittingAction || !reversionForm.pago_id}
                  onClick={() =>
                    ejecutarAccionCiclo(
                      '/finanzas/cuentas-por-pagar/ciclo/reversion',
                      {
                        pago_id: Number(reversionForm.pago_id),
                        motivo: reversionForm.motivo,
                      },
                      'Pago revertido con auditoría y saldo restaurado.'
                    )
                  }
                >
                  Revertir pago confirmado
                </Button>
              </CardContent>
            </Card>
          </div>
        </div>
      )}
    </div>
  );
}
