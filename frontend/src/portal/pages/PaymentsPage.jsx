/**
 * PaymentsPage - Mis Pagos y Complementos de Pago CFDI PPD (Pagos 2.0)
 * FASE AUTH-SECURITY-01: Usa credentials: 'include' para cookie httpOnly.
 * SQL-only: consulta /api/portal/payments y permite cargar complementos PPD en /api/portal/ppd-complements/upload.
 */
import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { toast } from 'sonner';
import logger from '../../services/logger';
import {
  CreditCard, DollarSign, Calendar, CheckCircle,
  Clock, Download, Search, Upload, AlertTriangle, FileCheck2
} from 'lucide-react';

const API_URL = process.env.REACT_APP_BACKEND_URL || '';

function sanitizeCsvCell(value) {
  const str = String(value ?? '').replace(/\r?\n/g, ' ');
  const safe = /^[=+\-@\t\r]/.test(str) ? `'${str}` : str;
  return `"${safe.replace(/"/g, '""')}"`;
}

export default function PaymentsPage({ supplier, onNavigate }) {
  const [payments, setPayments] = useState([]);
  const [resumen, setResumen] = useState({
    total_pagado: 0,
    pagos_del_mes: 0,
    saldo_pendiente: 0,
    facturas_pagadas: 0,
    ppd_pendientes: 0,
    ppd_vencidos: 0,
    bloqueado_nuevas_facturas: false,
  });
  const [ppdCompliance, setPpdCompliance] = useState(null);
  const [loading, setLoading] = useState(true);
  const [filter, setFilter] = useState('all');
  const [searchTerm, setSearchTerm] = useState('');
  const [ppdXmlFile, setPpdXmlFile] = useState(null);
  const [ppdPdfFile, setPpdPdfFile] = useState(null);
  const [uploadingPpd, setUploadingPpd] = useState(false);
  const [ppdUploadResult, setPpdUploadResult] = useState(null);
  const xmlInputRef = useRef(null);
  const pdfInputRef = useRef(null);

  const loadPayments = useCallback(async () => {
    setLoading(true);
    try {
      const response = await fetch(`${API_URL}/api/portal/payments`, {
        credentials: 'include',
      });
      const data = await response.json();
      if (!response.ok) {
        const msg = typeof data?.detail === 'string' ? data.detail : data?.detail?.message;
        throw new Error(msg || 'No se pudieron cargar los pagos');
      }
      setPayments(Array.isArray(data?.payments) ? data.payments : []);
      if (data?.resumen) setResumen(data.resumen);
      setPpdCompliance(data?.ppd_compliance || null);
    } catch (error) {
      logger.error('Error cargando pagos:', error);
      toast.error(error?.message || 'Error al cargar los pagos');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadPayments();
  }, [loadPayments]);

  const filteredPayments = useMemo(() => {
    const now = new Date();
    const curYear = now.getFullYear();
    const curMonth = now.getMonth();
    const term = searchTerm.trim().toLowerCase();

    return payments.filter((p) => {
      if (filter === 'month' || filter === 'year') {
        const d = p.fecha ? new Date(`${p.fecha}T00:00:00`) : null;
        if (!d || Number.isNaN(d.getTime())) return false;
        if (filter === 'year' && d.getFullYear() !== curYear) return false;
        if (filter === 'month' && (d.getFullYear() !== curYear || d.getMonth() !== curMonth)) return false;
      }
      if (!term) return true;
      const haystack = [
        p.referencia,
        p.facturas,
        p.factura_uuid,
        p.unidad_negocio,
        p.metodo,
        p.complemento_ppd_estado,
      ].join(' ').toLowerCase();
      return haystack.includes(term);
    });
  }, [payments, filter, searchTerm]);

  const handleExportCsv = () => {
    if (filteredPayments.length === 0) {
      toast.error('No hay pagos para exportar');
      return;
    }
    const headers = [
      'Referencia', 'Fecha', 'Factura', 'UUID Factura', 'Unidad',
      'Moneda', 'Monto Pagado', 'Metodo', 'Estado Pago', 'Complemento PPD'
    ];
    const rows = filteredPayments.map((p) => [
      p.referencia, p.fecha, p.facturas, p.factura_uuid || '', p.unidad_negocio || '',
      p.moneda || 'MXN', Number(p.monto || 0).toFixed(2), p.metodo || '', p.estado || '',
      p.complemento_ppd_estado || ''
    ].map(sanitizeCsvCell).join(','));
    const csv = `\uFEFF${headers.map(sanitizeCsvCell).join(',')}\n${rows.join('\n')}`;
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `pagos_proveedor_${supplier?.rfc || 'portal'}.csv`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  };

  const handleUploadPpdComplement = async () => {
    if (!ppdXmlFile) {
      toast.error('Selecciona el archivo XML del complemento de pago PPD');
      return;
    }
    setUploadingPpd(true);
    setPpdUploadResult(null);
    try {
      const formData = new FormData();
      formData.append('xml_file', ppdXmlFile);
      if (ppdPdfFile) formData.append('pdf_file', ppdPdfFile);

      const response = await fetch(`${API_URL}/api/portal/ppd-complements/upload`, {
        method: 'POST',
        credentials: 'include',
        body: formData,
      });
      const data = await response.json();
      if (!response.ok) {
        const msg = typeof data?.detail === 'string' ? data.detail : data?.detail?.message;
        throw new Error(msg || 'No fue posible registrar el complemento PPD');
      }
      setPpdUploadResult({
        success: true,
        message: data.message || 'Complemento PPD registrado correctamente.',
        uuid: data?.complement?.uuid,
      });
      toast.success(data.message || 'Complemento PPD registrado correctamente');
      setPpdXmlFile(null);
      setPpdPdfFile(null);
      if (xmlInputRef.current) xmlInputRef.current.value = '';
      if (pdfInputRef.current) pdfInputRef.current.value = '';
      await loadPayments();
    } catch (error) {
      setPpdUploadResult({
        success: false,
        message: error?.message || 'Error al cargar complemento PPD',
      });
      toast.error(error?.message || 'Error al cargar complemento PPD');
    } finally {
      setUploadingPpd(false);
    }
  };

  const formatCurrency = (value, currency = 'MXN') => {
    const safeCur = ['MXN', 'USD', 'EUR'].includes(currency) ? currency : 'MXN';
    return new Intl.NumberFormat('es-MX', {
      style: 'currency',
      currency: safeCur,
    }).format(Number(value || 0));
  };

  if (loading) {
    return (
      <div className="flex items-center justify-center py-20">
        <div className="animate-spin rounded-full h-10 w-10 border-b-2 border-zinc-800"></div>
      </div>
    );
  }

  return (
    <div className="space-y-6" data-testid="portal-payments-page">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-zinc-900">Mis Pagos y Complementos PPD</h1>
          <p className="text-zinc-500">Historial real de pagos aplicados en EDARSAHUB y carga de complementos CFDI Pagos 2.0</p>
        </div>
        <div className="flex gap-2">
          <button
            type="button"
            onClick={handleExportCsv}
            data-testid="portal-payments-export-btn"
            className="flex items-center gap-2 px-4 py-2 border rounded-lg hover:bg-zinc-50 text-sm"
          >
            <Download className="h-4 w-4" />
            Exportar CSV
          </button>
        </div>
      </div>

      {/* Alerta de bloqueo por complementos PPD vencidos */}
      {resumen.bloqueado_nuevas_facturas && (
        <div
          className="bg-amber-50 border border-amber-300 rounded-xl p-4 flex items-start gap-3"
          data-testid="portal-ppd-overdue-alert"
        >
          <AlertTriangle className="h-5 w-5 text-amber-700 mt-0.5 shrink-0" />
          <div className="text-sm text-amber-900">
            <p className="font-semibold">
              Tienes {resumen.ppd_vencidos} complemento(s) de pago CFDI PPD vencido(s).
            </p>
            <p className="mt-1 text-amber-800">
              La carga de nuevas facturas está pausada hasta regularizarlos, pero puedes subir aquí mismo tu complemento PPD (XML tipo P) sin restricción.
            </p>
          </div>
        </div>
      )}

      {/* KPIs */}
      <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
        <div className="bg-white rounded-xl p-5 border">
          <div className="flex items-center justify-between">
            <div>
              <p className="text-sm text-zinc-500">Total Pagado</p>
              <p className="text-2xl font-bold text-green-600" data-testid="kpi-total-pagado">
                {formatCurrency(resumen.total_pagado)}
              </p>
            </div>
            <CheckCircle className="h-10 w-10 text-zinc-300" />
          </div>
        </div>
        <div className="bg-white rounded-xl p-5 border">
          <div className="flex items-center justify-between">
            <div>
              <p className="text-sm text-zinc-500">Pagos del Mes</p>
              <p className="text-2xl font-bold text-zinc-900" data-testid="kpi-pagos-mes">
                {resumen.pagos_del_mes || 0}
              </p>
            </div>
            <Calendar className="h-10 w-10 text-zinc-300" />
          </div>
        </div>
        <div className="bg-white rounded-xl p-5 border">
          <div className="flex items-center justify-between">
            <div>
              <p className="text-sm text-zinc-500">Saldo Pendiente</p>
              <p className="text-2xl font-bold text-orange-500" data-testid="kpi-saldo-pendiente">
                {formatCurrency(resumen.saldo_pendiente)}
              </p>
            </div>
            <Clock className="h-10 w-10 text-zinc-300" />
          </div>
        </div>
        <div className="bg-white rounded-xl p-5 border">
          <div className="flex items-center justify-between">
            <div>
              <p className="text-sm text-zinc-500">Complementos PPD Pendientes</p>
              <p className="text-2xl font-bold text-zinc-900" data-testid="kpi-ppd-pendientes">
                {resumen.ppd_pendientes || 0}
              </p>
            </div>
            <CreditCard className="h-10 w-10 text-zinc-300" />
          </div>
        </div>
      </div>

      {/* Carga de Complemento de Pago CFDI PPD (TipoDeComprobante='P') */}
      <div className="bg-white rounded-xl border p-6 space-y-4" data-testid="portal-ppd-upload-card">
        <div className="flex items-center gap-2">
          <FileCheck2 className="h-5 w-5 text-blue-600" />
          <div>
            <h2 className="text-lg font-semibold text-zinc-900">Cargar Complemento de Pago CFDI PPD (Pagos 2.0)</h2>
            <p className="text-xs text-zinc-500">
              Sube tu CFDI tipo P (XML obligatorio y PDF opcional). Esta carga siempre está habilitada para regularizar complementos pendientes.
            </p>
          </div>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-4 items-end">
          <div>
            <label htmlFor="ppd-xml-input" className="block text-xs font-medium text-zinc-700 mb-1">
              Archivo XML Complemento PPD *
            </label>
            <input
              id="ppd-xml-input"
              ref={xmlInputRef}
              type="file"
              accept=".xml,application/xml,text/xml"
              aria-label="Archivo XML Complemento PPD"
              onChange={(e) => setPpdXmlFile(e.target.files?.[0] || null)}
              className="block w-full text-sm border rounded-lg p-2"
            />
          </div>
          <div>
            <label htmlFor="ppd-pdf-input" className="block text-xs font-medium text-zinc-700 mb-1">
              Archivo PDF (opcional)
            </label>
            <input
              id="ppd-pdf-input"
              ref={pdfInputRef}
              type="file"
              accept=".pdf,application/pdf"
              aria-label="Archivo PDF Complemento PPD"
              onChange={(e) => setPpdPdfFile(e.target.files?.[0] || null)}
              className="block w-full text-sm border rounded-lg p-2"
            />
          </div>
          <div>
            <button
              type="button"
              onClick={handleUploadPpdComplement}
              disabled={uploadingPpd || !ppdXmlFile}
              data-testid="portal-ppd-upload-btn"
              className="w-full flex items-center justify-center gap-2 px-4 py-2.5 rounded-lg bg-blue-600 text-white text-sm font-medium hover:bg-blue-700 disabled:opacity-50"
            >
              <Upload className="h-4 w-4" />
              {uploadingPpd ? 'Validando complemento...' : 'Registrar Complemento PPD'}
            </button>
          </div>
        </div>

        {ppdUploadResult && (
          <div
            className={`p-3 rounded-lg text-sm ${ppdUploadResult.success ? 'bg-green-50 text-green-800 border border-green-200' : 'bg-red-50 text-red-800 border border-red-200'}`}
            data-testid="portal-ppd-upload-result"
          >
            {ppdUploadResult.message}
            {ppdUploadResult.uuid ? ` (UUID: ${ppdUploadResult.uuid})` : ''}
          </div>
        )}

        {(ppdCompliance?.pending_documents || []).length > 0 && (
          <div className="pt-2 border-t">
            <p className="text-xs font-semibold text-zinc-700 mb-2">
              Facturas pagadas con complemento PPD pendiente ({ppdCompliance.pending_documents.length}):
            </p>
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr className="text-left text-zinc-500 border-b">
                    <th className="py-2">Factura / UUID</th>
                    <th className="py-2">Fecha Pago</th>
                    <th className="py-2">Fecha Límite</th>
                    <th className="py-2 text-right">Pagado</th>
                    <th className="py-2 text-right">Pendiente REP</th>
                    <th className="py-2">Estado</th>
                  </tr>
                </thead>
                <tbody>
                  {ppdCompliance.pending_documents.map((doc) => (
                    <tr key={doc.uuid} className="border-b">
                      <td className="py-2 font-mono">{doc.folio || doc.uuid}</td>
                      <td className="py-2">{doc.fecha_pago}</td>
                      <td className="py-2">{doc.fecha_limite_complemento}</td>
                      <td className="py-2 text-right">{formatCurrency(doc.monto_pagado, doc.moneda)}</td>
                      <td className="py-2 text-right font-semibold">{formatCurrency(doc.monto_pendiente_complemento, doc.moneda)}</td>
                      <td className="py-2">
                        <span className={`px-2 py-0.5 rounded ${doc.vencido ? 'bg-red-100 text-red-700' : 'bg-amber-100 text-amber-800'}`}>
                          {doc.vencido ? `Vencido (${doc.dias_atraso}d)` : 'En plazo'}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>

      {/* Filtros */}
      <div className="bg-white rounded-xl border p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => setFilter('all')}
              className={`px-4 py-2 rounded-lg text-sm ${filter === 'all' ? 'bg-zinc-900 text-white' : 'bg-zinc-100 text-zinc-700 hover:bg-zinc-200'}`}
            >
              Todos
            </button>
            <button
              type="button"
              onClick={() => setFilter('month')}
              className={`px-4 py-2 rounded-lg text-sm ${filter === 'month' ? 'bg-zinc-900 text-white' : 'bg-zinc-100 text-zinc-700 hover:bg-zinc-200'}`}
            >
              Este mes
            </button>
            <button
              type="button"
              onClick={() => setFilter('year')}
              className={`px-4 py-2 rounded-lg text-sm ${filter === 'year' ? 'bg-zinc-900 text-white' : 'bg-zinc-100 text-zinc-700 hover:bg-zinc-200'}`}
            >
              Este año
            </button>
          </div>
          <div className="relative">
            <Search className="h-4 w-4 absolute left-3 top-1/2 transform -translate-y-1/2 text-zinc-400" />
            <input
              type="text"
              value={searchTerm}
              onChange={(e) => setSearchTerm(e.target.value)}
              placeholder="Buscar pago o factura..."
              aria-label="Buscar pago o factura"
              className="pl-10 pr-4 py-2 border rounded-lg text-sm w-64"
            />
          </div>
        </div>
      </div>

      {/* Lista de pagos */}
      <div className="bg-white rounded-xl border p-6">
        {filteredPayments.length === 0 ? (
          <div className="text-center py-12 text-zinc-500">
            <DollarSign className="h-16 w-16 mx-auto mb-4 opacity-30" />
            <h3 className="text-lg font-medium text-zinc-700 mb-2">No hay pagos registrados</h3>
            <p className="text-sm">
              Los pagos aplicados y confirmados aparecerán aquí cuando sean procesados en EDARSAHUB.
            </p>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-zinc-500 border-b">
                  <th className="py-3">REFERENCIA</th>
                  <th className="py-3">FECHA</th>
                  <th className="py-3">FACTURA</th>
                  <th className="py-3">UNIDAD</th>
                  <th className="py-3 text-right">MONTO</th>
                  <th className="py-3">ESTADO PAGO</th>
                  <th className="py-3">COMPLEMENTO PPD</th>
                </tr>
              </thead>
              <tbody>
                {filteredPayments.map((payment) => (
                  <tr key={payment.id || payment.referencia} className="border-b hover:bg-zinc-50">
                    <td className="py-3 font-medium">{payment.referencia}</td>
                    <td className="py-3">{payment.fecha}</td>
                    <td className="py-3">{payment.facturas}</td>
                    <td className="py-3">{payment.unidad_negocio || '-'}</td>
                    <td className="py-3 text-right font-medium text-green-600">
                      {formatCurrency(payment.monto, payment.moneda)}
                    </td>
                    <td className="py-3">
                      <span className="px-2 py-1 rounded text-xs bg-green-100 text-green-700">
                        {payment.estado}
                      </span>
                    </td>
                    <td className="py-3">
                      <span className={`px-2 py-1 rounded text-xs ${
                        payment.complemento_ppd_estado === 'PENDIENTE'
                          ? 'bg-amber-100 text-amber-800'
                          : payment.complemento_ppd_estado === 'RECIBIDO'
                            ? 'bg-blue-100 text-blue-700'
                            : 'bg-zinc-100 text-zinc-600'
                      }`}>
                        {payment.complemento_ppd_estado || 'NO_APLICA'}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
