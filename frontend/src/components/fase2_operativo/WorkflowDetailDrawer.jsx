/**
 * WorkflowDetailDrawer.jsx - Panel guiado de Workflow, Justificaciones, Auditoría y Documentos
 * EDARSA HUB | M4 Frente B
 *
 * Diseñado para que cualquier persona sin conocimientos técnicos pueda:
 * 1) Consultar diferencias detectadas.
 * 2) Registrar justificaciones con validación automática de evidencia.
 * 3) Dictaminar auditoría (Aprobar / Devolver / Rechazar) respetando RBAC backend.
 * 4) Descargar reportes Excel/PDF y revisar historial documental y de notificaciones.
 */

import { useState, useEffect, useCallback } from 'react';
import {
  X,
  FileSpreadsheet,
  FileText,
  CheckCircle2,
  AlertTriangle,
  ClipboardCheck,
  History,
  Loader2,
  Send,
  ShieldCheck,
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import localDB, { STORES } from '@/services/localDB';
import syncManager from '@/services/syncManager';
import {
  getWorkflowResumen,
  getJustificacionesWorkflow,
  getDecisionesWorkflow,
  getTareas,
  getHistorialDocumentos,
  getNotificationLog,
  registrarJustificacion,
  procesarDecisionAuditoria,
  completarTarea,
  marcarTareaEnProgreso,
  descargarDocumentoWorkflow,
  getUmbralJustificacion,
} from '@/services/operativoApi';

const PASO_TABS = [
  { id: 'diferencias', label: '1. Diferencias', icon: AlertTriangle },
  { id: 'justificaciones', label: '2. Justificaciones', icon: ClipboardCheck },
  { id: 'auditoria', label: '3. Revisión y Auditoría', icon: ShieldCheck },
  { id: 'documentos', label: '4. Reportes e Historial', icon: History },
];

const WorkflowDetailDrawer = ({ workflowId, onClose, onUpdated }) => {
  const [activeTab, setActiveTab] = useState('diferencias');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [feedback, setFeedback] = useState(null);

  const [workflow, setWorkflow] = useState(null);
  const [estadoJust, setEstadoJust] = useState(null);
  const [justificaciones, setJustificaciones] = useState([]);
  const [decisiones, setDecisiones] = useState([]);
  const [tareas, setTareas] = useState([]);
  const [documentos, setDocumentos] = useState([]);
  const [notificaciones, setNotificaciones] = useState([]);
  const [umbral, setUmbral] = useState(500);

  // Formulario de justificación
  const [selectedDifId, setSelectedDifId] = useState('');
  const [textoJust, setTextoJust] = useState('');
  const [cantidadParcial, setCantidadParcial] = useState('');
  const [evidenciaUrl, setEvidenciaUrl] = useState('');
  const [savingJust, setSavingJust] = useState(false);
  const [syncStatus, setSyncStatus] = useState(() => syncManager.getState());
  const [draftRecovered, setDraftRecovered] = useState(false);

  // Formulario de auditoría
  const [decisionVal, setDecisionVal] = useState('APROBADO');
  const [comentariosAud, setComentariosAud] = useState('');
  const [savingAud, setSavingAud] = useState(false);
  const [downloadingTipo, setDownloadingTipo] = useState(null);

  const cargarDetalle = useCallback(async () => {
    if (!workflowId) return;
    setLoading(true);
    setError(null);
    try {
      const [resumenRes, justRes, decRes, tareasRes, docsRes, notifRes, umbralRes] = await Promise.all([
        getWorkflowResumen(workflowId),
        getJustificacionesWorkflow(workflowId).catch(() => ({ items: [] })),
        getDecisionesWorkflow(workflowId).catch(() => ({ items: [] })),
        getTareas({ workflow_id: workflowId, limit: 50 }).catch(() => ({ items: [] })),
        getHistorialDocumentos({ workflow_id: workflowId, limit: 20 }).catch(() => ({ items: [] })),
        getNotificationLog({ workflow_id: workflowId, limit: 20 }).catch(() => ({ items: [] })),
        getUmbralJustificacion().catch(() => ({ umbral_justificacion_simple: 500 })),
      ]);

      const wf = resumenRes?.workflow || resumenRes;
      setWorkflow(wf);
      setEstadoJust(resumenRes?.estado_justificacion || null);
      setJustificaciones(justRes?.items || []);
      setDecisiones(decRes?.items || []);
      setTareas(Array.isArray(tareasRes) ? tareasRes : tareasRes?.items || tareasRes?.tareas || []);
      setDocumentos(docsRes?.items || []);
      setNotificaciones(notifRes?.items || []);
      setUmbral(Number(umbralRes?.umbral_justificacion_simple ?? 500));

      const difs = wf?.diferencias || [];
      if (difs.length > 0) {
        const firstId = String(difs[0].id || difs[0]._id || difs[0].detalle_id || '');
        setSelectedDifId((prev) => prev || firstId);
      }
    } catch (err) {
      setError(err.message || 'No se pudo cargar el detalle del workflow');
    } finally {
      setLoading(false);
    }
  }, [workflowId]);

  useEffect(() => {
    cargarDetalle();
  }, [cargarDetalle]);

  useEffect(() => {
    const onKeyDown = (e) => {
      if (e.key === 'Escape' && onClose) onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [onClose]);

  useEffect(() => {
    const unsub = syncManager.subscribe(() => {
      setSyncStatus(syncManager.getState());
    });
    return unsub;
  }, []);

  useEffect(() => {
    if (!workflowId) return;
    const draftKey = `inv_fis_draft:${workflowId}`;
    localDB.get(STORES.INVENTARIOS, draftKey, true).then((rec) => {
      if (rec?.data && (rec.data.textoJust || rec.data.evidenciaUrl || rec.data.cantidadParcial)) {
        if (rec.data.selectedDifId) setSelectedDifId(rec.data.selectedDifId);
        if (rec.data.textoJust) setTextoJust(rec.data.textoJust);
        if (rec.data.cantidadParcial) setCantidadParcial(rec.data.cantidadParcial);
        if (rec.data.evidenciaUrl) setEvidenciaUrl(rec.data.evidenciaUrl);
        setDraftRecovered(true);
      }
    }).catch(() => {});
  }, [workflowId]);

  useEffect(() => {
    if (!workflowId) return;
    const draftKey = `inv_fis_draft:${workflowId}`;
    if (textoJust || evidenciaUrl || cantidadParcial) {
      localDB.set(
        STORES.INVENTARIOS,
        draftKey,
        { selectedDifId, textoJust, cantidadParcial, evidenciaUrl },
        240
      ).catch(() => {});
    }
  }, [workflowId, selectedDifId, textoJust, cantidadParcial, evidenciaUrl]);

  const diferencias = workflow?.diferencias || [];
  const selectedDif = diferencias.find(
    (d) => String(d.id || d._id || d.detalle_id || '') === String(selectedDifId)
  );
  const difValorAbs = Math.abs(Number(selectedDif?.diferencia_valor ?? selectedDif?.diferencia_costo ?? 0));
  const requiereEvidencia = difValorAbs > umbral;

  const handleGuardarJustificacion = async (e) => {
    e.preventDefault();
    setFeedback(null);
    if (!selectedDifId) {
      setFeedback({ type: 'error', text: 'Seleccione primero un producto con diferencia.' });
      return;
    }
    if (textoJust.trim().length < 20) {
      setFeedback({ type: 'error', text: 'Escriba una explicación clara de al menos 20 caracteres.' });
      return;
    }
    if (requiereEvidencia && !evidenciaUrl.trim()) {
      setFeedback({
        type: 'error',
        text: `Esta diferencia supera $${umbral.toLocaleString('es-MX')} MXN y requiere evidencia documental.`,
      });
      return;
    }
    setSavingJust(true);
    try {
      const payload = {
        workflow_id: workflowId,
        diferencia_id: selectedDifId,
        texto_justificacion: textoJust.trim(),
        evidencia_documental: evidenciaUrl.trim() ? { url: evidenciaUrl.trim() } : null,
        ...(cantidadParcial !== '' && !Number.isNaN(Number(cantidadParcial))
          ? { cantidad_justificada: Number(cantidadParcial) }
          : {}),
      };
      if (!syncManager.getState().isOnline) {
        syncManager.addPendingSync({
          key: `just:${workflowId}:${selectedDifId}`,
          fetchFn: () => registrarJustificacion(payload),
        });
        setFeedback({
          type: 'success',
          text: 'Sin conexión: borrador resguardado en IndexedDB y encolado para sincronización automática.',
        });
        return;
      }
      await registrarJustificacion(payload);
      await localDB.remove(STORES.INVENTARIOS, `inv_fis_draft:${workflowId}`).catch(() => {});
      setTextoJust('');
      setCantidadParcial('');
      setEvidenciaUrl('');
      setDraftRecovered(false);
      setFeedback({ type: 'success', text: 'Justificación guardada correctamente.' });
      await cargarDetalle();
      onUpdated?.();
    } catch (err) {
      setFeedback({ type: 'error', text: err.message || 'No se pudo guardar la justificación.' });
    } finally {
      setSavingJust(false);
    }
  };

  const tareaAuditoriaActiva = tareas.find((t) => {
    const tipo = String(t.tipo_tarea || t.tipo || '').toUpperCase();
    const est = String(t.estado_tarea || t.estado || '').toUpperCase();
    return tipo === 'AUDITAR' && est !== 'COMPLETADA' && est !== 'CANCELADA';
  });

  const handleProcesarAuditoria = async (e) => {
    e.preventDefault();
    setFeedback(null);
    if (!tareaAuditoriaActiva) {
      setFeedback({ type: 'error', text: 'No hay una tarea de auditoría activa para dictaminar.' });
      return;
    }
    if (comentariosAud.trim().length < 10) {
      setFeedback({ type: 'error', text: 'Ingrese comentarios de auditoría (mínimo 10 caracteres).' });
      return;
    }
    setSavingAud(true);
    try {
      const tareaId = tareaAuditoriaActiva.id || tareaAuditoriaActiva._id;
      await procesarDecisionAuditoria(tareaId, {
        workflow_id: workflowId,
        decision: decisionVal,
        comentarios_auditor: comentariosAud.trim(),
        requiere_accion_adicional: decisionVal !== 'APROBADO',
      });
      setComentariosAud('');
      setFeedback({ type: 'success', text: `Decisión ${decisionVal} registrada correctamente.` });
      await cargarDetalle();
      onUpdated?.();
    } catch (err) {
      setFeedback({ type: 'error', text: err.message || 'No se pudo procesar la decisión.' });
    } finally {
      setSavingAud(false);
    }
  };

  const handleAccionTarea = async (tarea, accion) => {
    setFeedback(null);
    const tid = tarea.id || tarea._id;
    try {
      if (accion === 'iniciar') {
        await marcarTareaEnProgreso(tid);
      } else {
        await completarTarea(tid);
      }
      setFeedback({ type: 'success', text: 'Estado de tarea actualizado.' });
      await cargarDetalle();
      onUpdated?.();
    } catch (err) {
      setFeedback({ type: 'error', text: err.message || 'No se pudo actualizar la tarea.' });
    }
  };

  const handleDownload = async (tipo) => {
    setFeedback(null);
    setDownloadingTipo(tipo);
    try {
      await descargarDocumentoWorkflow(workflowId, tipo);
      setFeedback({ type: 'success', text: `Reporte ${tipo.toUpperCase()} descargado.` });
      await cargarDetalle();
    } catch (err) {
      setFeedback({ type: 'error', text: err.message || `Error al descargar ${tipo.toUpperCase()}.` });
    } finally {
      setDownloadingTipo(null);
    }
  };

  if (!workflowId) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end bg-black/40"
      role="dialog"
      aria-modal="true"
      aria-label="Detalle de Workflow de Inventario"
      data-testid="workflow-detail-drawer"
    >
      <div className="w-full max-w-3xl bg-white h-full shadow-2xl flex flex-col overflow-hidden">
        {/* Header */}
        <div className="flex items-center justify-between px-6 py-4 border-b border-zinc-200 bg-zinc-50">
          <div>
            <h2 className="text-lg font-bold text-zinc-900">
              Seguimiento de Inventario {workflow?.folio_inventario ? `· Folio ${workflow.folio_inventario}` : ''}
            </h2>
            <p className="text-xs text-zinc-500">
              Estado: <strong>{workflow?.estado_workflow || workflow?.estado || '-'}</strong>
              {' · '}
              <span data-testid="drawer-sync-state">{syncStatus.isOnline ? 'En línea' : 'Modo offline (borrador local)'}</span>
              {workflow?.almacen_nombre ? ` · Almacén: ${workflow.almacen_nombre}` : ''}
              {workflow?.sucursal_nombre ? ` · Unidad: ${workflow.sucursal_nombre}` : ''}
            </p>
          </div>
          <button
            onClick={onClose}
            aria-label="Cerrar panel de detalle"
            className="p-2 rounded-md text-zinc-500 hover:text-zinc-800 hover:bg-zinc-200"
            data-testid="close-workflow-drawer"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        {/* Paso tabs */}
        <div className="flex border-b border-zinc-200 bg-white px-4 overflow-x-auto" role="tablist">
          {PASO_TABS.map((tab) => {
            const Icon = tab.icon;
            const active = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                role="tab"
                data-enterprise-tab-id="operaciones.workflow-detail.pasos"
                aria-selected={active}
                onClick={() => setActiveTab(tab.id)}
                className={`flex items-center gap-2 px-4 py-3 text-sm font-medium border-b-2 whitespace-nowrap transition-colors ${
                  active
                    ? 'border-blue-600 text-blue-700'
                    : 'border-transparent text-zinc-500 hover:text-zinc-800'
                }`}
                data-testid={`drawer-tab-${tab.id}`}
              >
                <Icon className="h-4 w-4" />
                {tab.label}
              </button>
            );
          })}
        </div>

        {/* Feedback */}
        {feedback && (
          <div
            role="alert"
            className={`mx-6 mt-4 p-3 rounded-md text-sm ${
              feedback.type === 'error'
                ? 'bg-red-50 border border-red-200 text-red-700'
                : 'bg-green-50 border border-green-200 text-green-700'
            }`}
            data-testid="drawer-feedback"
          >
            {feedback.text}
          </div>
        )}

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-6 space-y-6">
          {loading ? (
            <div className="flex items-center justify-center py-16 text-zinc-500 gap-2">
              <Loader2 className="h-5 w-5 animate-spin" />
              Cargando información del inventario...
            </div>
          ) : error ? (
            <div role="alert" className="p-4 rounded-lg border border-red-200 bg-red-50 text-red-700 text-sm flex items-center justify-between gap-3">
              <span>{error}</span>
              <button
                type="button"
                onClick={cargarDetalle}
                className="font-medium underline hover:text-red-900"
              >
                Reintentar
              </button>
            </div>
          ) : (
            <>
              {activeTab === 'diferencias' && (
                <div className="space-y-3">
                  <p className="text-sm text-zinc-600">
                    Total de productos con diferencia: <strong>{diferencias.length}</strong>
                    {estadoJust ? ` · Pendientes de justificar: ${estadoJust.pendientes ?? 0}` : ''}
                  </p>
                  {diferencias.length === 0 ? (
                    <p className="text-sm text-zinc-500">No hay diferencias registradas en este workflow.</p>
                  ) : (
                    <div className="border rounded-lg overflow-x-auto">
                      <table className="w-full text-sm">
                        <thead className="bg-zinc-50 border-b">
                          <tr>
                            <th className="px-3 py-2 text-left text-xs font-semibold text-zinc-600">Producto</th>
                            <th className="px-3 py-2 text-right text-xs font-semibold text-zinc-600">Dif. Cantidad</th>
                            <th className="px-3 py-2 text-right text-xs font-semibold text-zinc-600">Dif. MXN</th>
                            <th className="px-3 py-2 text-left text-xs font-semibold text-zinc-600">Estado</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y">
                          {diferencias.map((d, idx) => (
                            <tr key={d.id || d._id || idx} className="hover:bg-zinc-50">
                              <td className="px-3 py-2">
                                <div className="font-medium text-zinc-800">{d.nombre_producto || d.codigo_producto || d.producto_id || '-'}</div>
                                <div className="text-xs text-zinc-400">{d.codigo_producto || d.producto_id || ''}</div>
                              </td>
                              <td className="px-3 py-2 text-right font-mono">{d.diferencia_cantidad ?? 0}</td>
                              <td className="px-3 py-2 text-right font-mono">
                                ${Number(d.diferencia_valor ?? d.diferencia_costo ?? 0).toLocaleString('es-MX', { minimumFractionDigits: 2 })}
                              </td>
                              <td className="px-3 py-2 text-xs">{d.estado_justificacion || 'PENDIENTE'}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
              )}

              {activeTab === 'justificaciones' && (
                <div className="space-y-6">
                  <form onSubmit={handleGuardarJustificacion} className="space-y-4 border rounded-lg p-4 bg-zinc-50">
                    <h3 className="font-semibold text-zinc-800 text-sm">Registrar nueva justificación</h3>
                    <div>
                      <label className="block text-xs font-medium text-zinc-600 mb-1">Producto con diferencia</label>
                      <select
                        value={selectedDifId}
                        onChange={(e) => setSelectedDifId(e.target.value)}
                        className="w-full h-9 px-3 rounded-md border border-zinc-200 bg-white text-sm"
                        data-testid="justificacion-dif-select"
                      >
                        {diferencias.map((d, idx) => {
                          const did = String(d.id || d._id || d.detalle_id || idx);
                          return (
                            <option key={did} value={did}>
                              {d.nombre_producto || d.codigo_producto} (Dif: ${Number(d.diferencia_valor ?? d.diferencia_costo ?? 0).toFixed(2)})
                            </option>
                          );
                        })}
                      </select>
                    </div>
                    <div>
                      <label className="block text-xs font-medium text-zinc-600 mb-1">
                        Explicación clara (mínimo 20 caracteres · actual: {textoJust.trim().length})
                      </label>
                      <textarea
                        rows={3}
                        value={textoJust}
                        onChange={(e) => setTextoJust(e.target.value)}
                        placeholder="Explique la causa de la diferencia encontrada..."
                        className="w-full p-2.5 rounded-md border border-zinc-200 bg-white text-sm"
                        data-testid="justificacion-texto"
                      />
                    </div>
                    {draftRecovered && (
                      <div className="p-2 rounded bg-blue-50 border border-blue-200 text-xs text-blue-700" data-testid="draft-recovered-banner">
                        Se recuperó automáticamente tu borrador local guardado ante una interrupción previa.
                      </div>
                    )}
                    <div>
                      <label className="block text-xs font-medium text-zinc-600 mb-1">
                        Cantidad a justificar (opcional · dejar vacío para justificación total)
                      </label>
                      <input
                        type="number"
                        step="any"
                        value={cantidadParcial}
                        onChange={(e) => setCantidadParcial(e.target.value)}
                        placeholder="Ej. -1.5 para justificación parcial (no altera la diferencia física original)"
                        className="w-full h-9 px-3 rounded-md border border-zinc-200 bg-white text-sm"
                        data-testid="justificacion-cantidad-parcial"
                      />
                    </div>
                    <div>
                      <label className="block text-xs font-medium text-zinc-600 mb-1">
                        Evidencia documental {requiereEvidencia ? '(Obligatoria por monto)' : '(Opcional)'}
                      </label>
                      <input
                        type="text"
                        value={evidenciaUrl}
                        onChange={(e) => setEvidenciaUrl(e.target.value)}
                        placeholder="Enlace o folio de soporte documental..."
                        className="w-full h-9 px-3 rounded-md border border-zinc-200 bg-white text-sm"
                        data-testid="justificacion-evidencia"
                      />
                    </div>
                    <Button type="submit" disabled={savingJust} size="sm" data-testid="submit-justificacion">
                      {savingJust ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : <Send className="h-4 w-4 mr-1" />}
                      Guardar Justificación
                    </Button>
                  </form>

                  <div className="space-y-2">
                    <h4 className="font-semibold text-sm text-zinc-700">Justificaciones registradas ({justificaciones.length})</h4>
                    {justificaciones.length === 0 ? (
                      <p className="text-sm text-zinc-500">Aún no hay justificaciones registradas.</p>
                    ) : (
                      justificaciones.map((j, idx) => (
                        <div key={j.id || j._id || idx} className="p-3 rounded-lg border border-zinc-200 bg-white text-sm">
                          <div className="flex justify-between text-xs text-zinc-500 mb-1">
                            <span>Tipo: <strong>{j.tipo_justificacion || '-'}</strong></span>
                            <span>Estado: <strong>{j.estado || 'PENDIENTE'}</strong></span>
                          </div>
                          <p className="text-zinc-800">{j.texto_justificacion || j.descripcion}</p>
                        </div>
                      ))
                    )}
                  </div>
                </div>
              )}

              {activeTab === 'auditoria' && (
                <div className="space-y-6">
                  <div className="space-y-2">
                    <h4 className="font-semibold text-sm text-zinc-700">Tareas del workflow ({tareas.length})</h4>
                    {tareas.map((t, idx) => {
                      const est = String(t.estado_tarea || t.estado || '').toUpperCase();
                      return (
                        <div key={t.id || t._id || idx} className="flex items-center justify-between p-3 rounded-lg border border-zinc-200">
                          <div>
                            <p className="text-sm font-medium text-zinc-800">{t.titulo || t.tipo_tarea || t.tipo}</p>
                            <p className="text-xs text-zinc-500">Estado: {est}</p>
                          </div>
                          {est !== 'COMPLETADA' && est !== 'CANCELADA' && (
                            <div className="flex gap-2">
                              {est === 'PENDIENTE' && (
                                <Button size="sm" variant="outline" onClick={() => handleAccionTarea(t, 'iniciar')}>
                                  Iniciar
                                </Button>
                              )}
                              <Button size="sm" onClick={() => handleAccionTarea(t, 'completar')}>
                                <CheckCircle2 className="h-4 w-4 mr-1" />
                                Completar
                              </Button>
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>

                  <form onSubmit={handleProcesarAuditoria} className="space-y-4 border rounded-lg p-4 bg-zinc-50">
                    <h3 className="font-semibold text-zinc-800 text-sm">Dictamen de Auditoría</h3>
                    <div>
                      <label className="block text-xs font-medium text-zinc-600 mb-1">Resolución</label>
                      <select
                        value={decisionVal}
                        onChange={(e) => setDecisionVal(e.target.value)}
                        className="w-full h-9 px-3 rounded-md border border-zinc-200 bg-white text-sm"
                        data-testid="auditoria-decision-select"
                      >
                        <option value="APROBADO">Aprobar y cerrar workflow</option>
                        <option value="DEVUELTO_PARA_CORRECCION">Devolver para corrección</option>
                        <option value="RECHAZADO">Rechazar (procede responsabilidad económica)</option>
                      </select>
                    </div>
                    <div>
                      <label className="block text-xs font-medium text-zinc-600 mb-1">Comentarios del auditor (mínimo 10 caracteres)</label>
                      <textarea
                        rows={3}
                        value={comentariosAud}
                        onChange={(e) => setComentariosAud(e.target.value)}
                        placeholder="Indique el fundamento de la resolución..."
                        className="w-full p-2.5 rounded-md border border-zinc-200 bg-white text-sm"
                        data-testid="auditoria-comentarios"
                      />
                    </div>
                    <Button type="submit" disabled={savingAud || !tareaAuditoriaActiva} size="sm" data-testid="submit-auditoria">
                      {savingAud ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : <ShieldCheck className="h-4 w-4 mr-1" />}
                      Registrar Dictamen
                    </Button>
                  </form>

                  <div className="space-y-2">
                    <h4 className="font-semibold text-sm text-zinc-700">Historial de decisiones ({decisiones.length})</h4>
                    {decisiones.map((d, idx) => (
                      <div key={d.id || d._id || idx} className="p-3 rounded-lg border border-zinc-200 text-sm">
                        <div className="font-semibold text-zinc-800">{d.decision}</div>
                        <p className="text-zinc-600">{d.comentarios_auditor || d.comentario}</p>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {activeTab === 'documentos' && (
                <div className="space-y-6">
                  <div className="flex flex-wrap gap-3">
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={downloadingTipo === 'excel'}
                      onClick={() => handleDownload('excel')}
                      data-testid="drawer-download-excel"
                    >
                      {downloadingTipo === 'excel' ? <Loader2 className="h-4 w-4 mr-2 animate-spin" /> : <FileSpreadsheet className="h-4 w-4 mr-2 text-green-600" />}
                      Descargar Excel Completo
                    </Button>
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={downloadingTipo === 'pdf'}
                      onClick={() => handleDownload('pdf')}
                      data-testid="drawer-download-pdf"
                    >
                      {downloadingTipo === 'pdf' ? <Loader2 className="h-4 w-4 mr-2 animate-spin" /> : <FileText className="h-4 w-4 mr-2 text-red-600" />}
                      Descargar Resumen PDF
                    </Button>
                  </div>

                  <div>
                    <h4 className="font-semibold text-sm text-zinc-700 mb-2">Documentos generados ({documentos.length})</h4>
                    {documentos.length === 0 ? (
                      <p className="text-sm text-zinc-500">Sin documentos previos registrados.</p>
                    ) : (
                      <ul className="space-y-1.5 text-sm">
                        {documentos.map((doc, idx) => (
                          <li key={doc.id || idx} className="p-2.5 rounded border border-zinc-200 flex justify-between">
                            <span>{doc.nombre_archivo} ({doc.tipo_documento})</span>
                            <span className="text-xs text-zinc-500">{doc.estado}</span>
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>

                  <div>
                    <h4 className="font-semibold text-sm text-zinc-700 mb-2">Bitácora de envíos y notificaciones ({notificaciones.length})</h4>
                    {notificaciones.length === 0 ? (
                      <p className="text-sm text-zinc-500">Sin notificaciones registradas para este workflow.</p>
                    ) : (
                      <ul className="space-y-1.5 text-sm">
                        {notificaciones.map((n, idx) => (
                          <li key={n.id || idx} className="p-2.5 rounded border border-zinc-200">
                            <div className="flex justify-between text-xs text-zinc-500">
                              <span>{n.tipo_evento}</span>
                              <span>{n.estado}</span>
                            </div>
                            <p className="text-zinc-800">{n.titulo || n.mensaje}</p>
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
};

export default WorkflowDetailDrawer;
