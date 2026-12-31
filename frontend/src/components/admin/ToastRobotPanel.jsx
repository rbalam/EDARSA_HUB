import React, { useState, useEffect, useCallback } from 'react';
import api from '../../lib/api';
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Checkbox } from '@/components/ui/checkbox';
import {
  CheckCircle2,
  AlertTriangle,
  Upload,
  RefreshCw,
  ShieldCheck,
  FileSpreadsheet,
  Clock,
  Loader2,
  Play,
  Info,
} from 'lucide-react';

/**
 * Panel administrativo del Robot Universal Toast POS.
 *
 * Disenado para personal sin conocimientos informaticos:
 * - Muestra estado de conexion, canal activo (Costo cero prioritario) y frescura.
 * - Permite subir archivos CSV/Excel descargados de Toast Web y validarlos antes de importar.
 * - Reutiliza el Scheduler y Centro de Control existentes sin duplicar sistemas.
 */
export default function ToastRobotPanel() {
  const [statusData, setStatusData] = useState(null);
  const [loadingStatus, setLoadingStatus] = useState(false);
  const [selectedFiles, setSelectedFiles] = useState([]);
  const [connectionId, setConnectionId] = useState('');
  const [empresaId, setEmpresaId] = useState('1');
  const [unidadPk, setUnidadPk] = useState('');
  const [unidadCodigo, setUnidadCodigo] = useState('');
  const [reprocessAuthorized, setReprocessAuthorized] = useState(false);

  const [validating, setValidating] = useState(false);
  const [importing, setImporting] = useState(false);
  const [validationResult, setValidationResult] = useState(null);
  const [importResult, setImportResult] = useState(null);
  const [errorMsg, setErrorMsg] = useState(null);

  const fetchStatus = useCallback(async () => {
    setLoadingStatus(true);
    setErrorMsg(null);
    try {
      const resp = await api.get('/integrations-runtime/toast/status');
      setStatusData(resp.data?.data || null);
    } catch (err) {
      setErrorMsg(err?.response?.data?.detail || 'No fue posible consultar el estado del Robot Toast POS.');
    } finally {
      setLoadingStatus(false);
    }
  }, []);

  useEffect(() => {
    fetchStatus();
  }, [fetchStatus]);

  const handleFileChange = (e) => {
    const list = Array.from(e.target.files || []);
    setSelectedFiles(list);
    setValidationResult(null);
    setImportResult(null);
    setErrorMsg(null);
  };

  const handleValidateFiles = async () => {
    if (!selectedFiles.length) {
      setErrorMsg('Selecciona al menos el archivo OrderDetails.csv o .xlsx de Toast Web.');
      return;
    }
    if (!unidadPk.trim()) {
      setErrorMsg('Indica el identificador de la unidad de negocio antes de validar.');
      return;
    }
    setValidating(true);
    setErrorMsg(null);
    setValidationResult(null);
    try {
      const formData = new FormData();
      formData.append('unidad_negocio_pk', unidadPk.trim());
      formData.append('empresa_id', String(Number(empresaId) || 1));
      selectedFiles.forEach((f) => formData.append('files', f));
      const resp = await api.post('/integrations-runtime/toast/validate-files', formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
      });
      setValidationResult(resp.data?.data || null);
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setErrorMsg(typeof detail === 'object' ? detail.message_es || JSON.stringify(detail) : detail || 'Error validando archivos.');
    } finally {
      setValidating(false);
    }
  };

  const fileToBase64 = (file) =>
    new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const result = String(reader.result || '');
        const idx = result.indexOf(',');
        resolve(idx >= 0 ? result.slice(idx + 1) : result);
      };
      reader.onerror = () => reject(new Error(`No se pudo leer ${file.name}`));
      reader.readAsDataURL(file);
    });

  const handleImportManual = async () => {
    if (!selectedFiles.length) {
      setErrorMsg('Selecciona los archivos descargados de Toast Web.');
      return;
    }
    if (!connectionId.trim() || !unidadPk.trim() || !unidadCodigo.trim()) {
      setErrorMsg('Completa Conexión, Unidad PK y Código de Unidad antes de importar.');
      return;
    }
    setImporting(true);
    setErrorMsg(null);
    setImportResult(null);
    try {
      const encodedFiles = await Promise.all(
        selectedFiles.map(async (f) => ({
          filename: f.name,
          content_base64: await fileToBase64(f),
        }))
      );
      const resp = await api.post('/integrations-runtime/toast/import-manual', {
        connection_id: connectionId.trim(),
        empresa_id: Number(empresaId) || 1,
        unidad_negocio_pk: unidadPk.trim(),
        unidad_codigo: unidadCodigo.trim().toUpperCase(),
        dry_run: false,
        require_complete_bundle: false,
        reprocess_authorized: reprocessAuthorized,
        files: encodedFiles,
      });
      setImportResult(resp.data?.data || null);
      fetchStatus();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setErrorMsg(typeof detail === 'object' ? detail.error_message || JSON.stringify(detail) : detail || 'Error importando archivos.');
    } finally {
      setImporting(false);
    }
  };

  return (
    <div className="space-y-6" data-testid="toast-robot-panel">
      {/* Encabezado sencillo para personal no tecnico */}
      <Card className="border-emerald-200 bg-emerald-50/40">
        <CardHeader className="pb-3">
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
            <div>
              <CardTitle className="text-lg flex items-center gap-2 text-zinc-900">
                <ShieldCheck className="w-5 h-5 text-emerald-600" />
                Robot Universal Toast POS
              </CardTitle>
              <CardDescription className="mt-1 text-zinc-600">
                {statusData?.human_guide_es ||
                  'Carga tus archivos CSV o Excel descargados desde Toast Web sin costo adicional. El sistema revisa totales, duplicados y fechas antes de guardar.'}
              </CardDescription>
            </div>
            <Button variant="outline" size="sm" onClick={fetchStatus} disabled={loadingStatus}>
              <RefreshCw className={`w-4 h-4 mr-1 ${loadingStatus ? 'animate-spin' : ''}`} />
              Actualizar estado
            </Button>
          </div>
        </CardHeader>
        <CardContent>
          <div className="grid grid-cols-1 md:grid-cols-4 gap-3 text-sm">
            <div className="rounded-lg bg-white border p-3">
              <div className="text-xs text-zinc-500">Canal prioritario</div>
              <div className="font-semibold text-emerald-700 mt-1">Canal A — Costo cero</div>
              <div className="text-xs text-zinc-500 mt-0.5">Exportaciones CSV / Excel</div>
            </div>
            <div className="rounded-lg bg-white border p-3">
              <div className="text-xs text-zinc-500">Retencion Toast SFTP</div>
              <div className="font-semibold text-zinc-900 mt-1 flex items-center gap-1">
                <Clock className="w-4 h-4 text-amber-600" />
                {statusData?.sftp_retention_days ?? 7} dias
              </div>
              <div className="text-xs text-zinc-500 mt-0.5">Descargar antes de vencer</div>
            </div>
            <div className="rounded-lg bg-white border p-3">
              <div className="text-xs text-zinc-500">API oficial (Canal B)</div>
              <div className="mt-1">
                <Badge variant="outline" className="bg-zinc-50 text-zinc-700">
                  Opt-in con autorizacion
                </Badge>
              </div>
              <div className="text-xs text-zinc-500 mt-1">Nunca se activa con costo automatico</div>
            </div>
            <div className="rounded-lg bg-white border p-3">
              <div className="text-xs text-zinc-500">MCP oficial Toast (Canal C)</div>
              <div className="mt-1">
                <Badge variant="outline" className="bg-amber-50 text-amber-700 border-amber-200">
                  {statusData?.official_mcp_available ? 'Disponible' : 'No publicado por Toast'}
                </Badge>
              </div>
              <div className="text-xs text-zinc-500 mt-1">Contrato listo para futuro soporte</div>
            </div>
          </div>
        </CardContent>
      </Card>

      {/* Carga guiada paso a paso */}
      <Card>
        <CardHeader>
          <CardTitle className="text-base flex items-center gap-2">
            <FileSpreadsheet className="w-5 h-5 text-blue-600" />
            Paso 1 y 2: Validar e Importar archivos de Toast Web
          </CardTitle>
          <CardDescription>
            Archivos oficiales soportados: OrderDetails.csv, PaymentDetails.csv, ItemSelectionDetails.csv y ModifiersSelectionDetails.csv (o Excel .xlsx).
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="grid grid-cols-1 md:grid-cols-4 gap-3">
            <div>
              <Label htmlFor="toast-empresa-id">Empresa ID</Label>
              <Input
                id="toast-empresa-id"
                value={empresaId}
                onChange={(e) => setEmpresaId(e.target.value)}
                placeholder="Ej. 1"
              />
            </div>
            <div>
              <Label htmlFor="toast-unidad-codigo">Codigo de Unidad</Label>
              <Input
                id="toast-unidad-codigo"
                value={unidadCodigo}
                onChange={(e) => setUnidadCodigo(e.target.value)}
                placeholder="Ej. TOAST_MID"
              />
            </div>
            <div>
              <Label htmlFor="toast-unidad-pk">Unidad de Negocio (UUID)</Label>
              <Input
                id="toast-unidad-pk"
                value={unidadPk}
                onChange={(e) => setUnidadPk(e.target.value)}
                placeholder="UUID de Unidades_Negocio"
              />
            </div>
            <div>
              <Label htmlFor="toast-connection-id">Conexion (UUID)</Label>
              <Input
                id="toast-connection-id"
                value={connectionId}
                onChange={(e) => setConnectionId(e.target.value)}
                placeholder="UUID de Servidores_Conexiones"
              />
            </div>
          </div>

          <div className="rounded-lg border border-dashed border-zinc-300 p-4 bg-zinc-50/50">
            <Label htmlFor="toast-files-input" className="text-sm font-medium block mb-2">
              Selecciona tus archivos descargados de Toast Web
            </Label>
            <Input
              id="toast-files-input"
              type="file"
              multiple
              accept=".csv,.xlsx"
              onChange={handleFileChange}
              data-testid="toast-files-input"
            />
            {selectedFiles.length > 0 && (
              <div className="mt-2 flex flex-wrap gap-2">
                {selectedFiles.map((f) => (
                  <Badge key={f.name} variant="secondary">
                    {f.name} ({Math.max(1, Math.round(f.size / 1024))} KB)
                  </Badge>
                ))}
              </div>
            )}
          </div>

          <div className="flex items-center space-x-2">
            <Checkbox
              id="toast-reprocess"
              checked={reprocessAuthorized}
              onCheckedChange={(v) => setReprocessAuthorized(Boolean(v))}
            />
            <Label htmlFor="toast-reprocess" className="text-sm text-zinc-600 cursor-pointer">
              Autorizo reprocesar archivos ya cargados anteriormente (si hubo ajustes o devoluciones posteriores)
            </Label>
          </div>

          <div className="flex flex-wrap gap-3">
            <Button
              variant="outline"
              onClick={handleValidateFiles}
              disabled={validating || !selectedFiles.length}
              data-testid="toast-validate-btn"
            >
              {validating ? <Loader2 className="w-4 h-4 mr-2 animate-spin" /> : <Info className="w-4 h-4 mr-2" />}
              1. Validar archivos (sin guardar)
            </Button>
            <Button
              onClick={handleImportManual}
              disabled={importing || !selectedFiles.length}
              data-testid="toast-import-btn"
            >
              {importing ? <Loader2 className="w-4 h-4 mr-2 animate-spin" /> : <Upload className="w-4 h-4 mr-2" />}
              2. Importar ventas autorizadas
            </Button>
          </div>

          {errorMsg && (
            <div className="rounded-md border border-red-200 bg-red-50 p-3 text-sm text-red-700 flex items-start gap-2">
              <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" />
              <span>{errorMsg}</span>
            </div>
          )}

          {validationResult && (
            <div className="rounded-md border border-blue-200 bg-blue-50/50 p-4 space-y-2 text-sm">
              <div className="font-semibold text-blue-900 flex items-center gap-2">
                <CheckCircle2 className="w-4 h-4 text-blue-600" />
                Validacion previa completada ({validationResult.orders_count} ordenes detectadas)
              </div>
              <div className="text-xs text-zinc-600">
                Completitud: <strong>{validationResult.completeness_status}</strong>
                {validationResult.missing_files?.length > 0 && (
                  <> — Faltan opcionales: {validationResult.missing_files.join(', ')}</>
                )}
              </div>
              {validationResult.daily_summary?.length > 0 && (
                <div className="grid grid-cols-1 md:grid-cols-3 gap-2 pt-2">
                  {validationResult.daily_summary.map((d) => (
                    <div key={`${d.fecha_operacion}-${d.currency}`} className="bg-white border rounded p-2 text-xs">
                      <div className="font-semibold">{d.fecha_operacion} ({d.currency})</div>
                      <div>Ventas (c/IVA): <strong>${d.ventas_total_con_iva}</strong></div>
                      <div>Ordenes activas: {d.ordenes_activas} | PAX: {d.pax_total}</div>
                      <div>Ticket prom.: ${d.cheque_promedio} | Propinas: ${d.propinas_total}</div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {importResult && (
            <div className="rounded-md border border-emerald-200 bg-emerald-50 p-4 space-y-1 text-sm">
              <div className="font-semibold text-emerald-900 flex items-center gap-2">
                <Play className="w-4 h-4 text-emerald-600" />
                Importacion finalizada: {importResult.run_status} (Run: {importResult.sync_run_id})
              </div>
              <div className="text-xs text-emerald-800">
                Procesadas: {importResult.records_processed} | Insertadas: {importResult.records_inserted} |
                Actualizadas: {importResult.records_updated} | Sin cambio: {importResult.records_unchanged} |
                Incidencias homologacion: {importResult.records_blocked_homologation}
              </div>
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
