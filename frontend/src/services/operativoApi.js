/**
 * Servicio API para el Módulo Operativo Fase 2A
 * CAB-003 | EDARSA HUB
 *
 * FASE AUTH-SECURITY-01 / FASE 4:
 * - Migrado a cookie httpOnly (credentials: 'include')
 * - getAccessToken ya no se usa
 *
 * Centraliza las llamadas a los endpoints /api/v2/*
 */

import logger from './logger';
import { getToken } from '../lib/api';

const API_BASE = process.env.REACT_APP_BACKEND_URL || '';
const API_V2 = `${API_BASE}/api/v2`;

/**
 * fetch canónico autenticado para Operaciones v2.
 * Inyecta el Authorization Bearer usando getToken() de lib/api.js (FUENTE ÚNICA
 * del token; no se duplica lógica de auth) y mantiene credentials:'include'.
 * Retorna el Response crudo (para JSON o blob).
 */
/**
 * Espera (poll corto) a que el token canónico esté disponible. En recarga dura,
 * el dashboard puede montar y hacer fetch ANTES de que la sesión rehidrate el
 * token (carrera => 401/403). Esperamos hasta maxWaitMs para evitarlo.
 */
async function _resolveToken(maxWaitMs = 2500) {
  let token = getToken();
  const start = Date.now();
  while (!token && Date.now() - start < maxWaitMs) {
    await new Promise((r) => setTimeout(r, 100));
    token = getToken();
  }
  return token;
}

export async function authedFetch(url, options = {}) {
  const token = await _resolveToken();
  const headers = { ...(options.headers || {}) };
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  return fetch(url, {
    credentials: 'include',
    ...options,
    headers,
  });
}

/**
 * Helper para hacer requests con manejo de errores y autenticación
 * FASE AUTH-V2-ALIGN: Auth viaja en header Bearer canónico (+ cookie httpOnly)
 */
async function apiRequest(url, options = {}) {
  try {
    const response = await authedFetch(url, {
      ...options,
      headers: {
        'Content-Type': 'application/json',
        ...(options.headers || {}),
      },
    });

    if (!response.ok) {
      const errorData = await response.json().catch(() => ({}));
      const detail = errorData?.detail;
      const message =
        typeof detail === 'string'
          ? detail
          : detail?.message || `Error ${response.status}`;
      const apiError = new Error(message);
      apiError.status = response.status;
      apiError.payload = errorData;
      apiError.detail = detail;
      throw apiError;
    }

    return await response.json();
  } catch (error) {
    logger.error(`API Error [${url}]:`, error);
    throw error;
  }
}

// ============================================
// HEALTH CHECK
// ============================================

export async function checkHealth() {
  return apiRequest(`${API_V2}/health`);
}

// ============================================
// DASHBOARD
// ============================================

export async function getDashboardResumen(unidad = null) {
  const q = unidad ? `?unidad=${encodeURIComponent(unidad)}` : '';
  return apiRequest(`${API_V2}/dashboard/resumen${q}`);
}

export async function getDashboardAlertas(unidad = null) {
  const q = unidad ? `?unidad=${encodeURIComponent(unidad)}` : '';
  return apiRequest(`${API_V2}/dashboard/alertas${q}`);
}

export async function getDashboardKPIs() {
  return apiRequest(`${API_V2}/dashboard/kpis`);
}

export async function getWorkflowsPorEstado() {
  return apiRequest(`${API_V2}/dashboard/workflows/por-estado`);
}

export async function getTareasPorEstado() {
  return apiRequest(`${API_V2}/dashboard/tareas/por-estado`);
}

// ============================================
// WORKFLOWS
// ============================================

export async function getWorkflows(params = {}) {
  const queryParams = new URLSearchParams();
  if (params.estado) queryParams.append('estado', params.estado);
  if (params.procesado_id) queryParams.append('procesado_id', params.procesado_id);
  if (params.unidad) queryParams.append('unidad', params.unidad);
  if (params.skip) queryParams.append('skip', params.skip);
  if (params.limit) queryParams.append('limit', params.limit);

  const query = queryParams.toString();
  return apiRequest(`${API_V2}/workflows${query ? `?${query}` : ''}`);
}

export async function getWorkflow(workflowId) {
  return apiRequest(`${API_V2}/workflows/${workflowId}`);
}

export async function getWorkflowResumen(workflowId) {
  return apiRequest(`${API_V2}/workflows/${workflowId}/resumen`);
}

export async function createWorkflow(data) {
  return apiRequest(`${API_V2}/workflows`, {
    method: 'POST',
    body: JSON.stringify(data),
  });
}

export async function cambiarEstadoWorkflow(workflowId, nuevoEstado) {
  return apiRequest(`${API_V2}/workflows/${workflowId}/estado`, {
    method: 'PATCH',
    body: JSON.stringify({ nuevo_estado: nuevoEstado }),
  });
}

export async function escalarWorkflow(workflowId, motivo, usuarioId) {
  return apiRequest(`${API_V2}/workflows/${workflowId}/escalar`, {
    method: 'POST',
    body: JSON.stringify({ motivo, usuario_id: usuarioId }),
  });
}

// ============================================
// TAREAS
// ============================================

export async function getTareas(params = {}) {
  const queryParams = new URLSearchParams();
  if (params.usuario_id) queryParams.append('usuario_id', params.usuario_id);
  if (params.workflow_id) queryParams.append('workflow_id', params.workflow_id);
  if (params.estado) queryParams.append('estado', params.estado);
  if (params.vencidas) queryParams.append('vencidas', 'true');
  if (params.pendientes) queryParams.append('pendientes', 'true');
  if (params.unidad) queryParams.append('unidad', params.unidad);
  if (params.limit) queryParams.append('limit', params.limit);

  const query = queryParams.toString();
  return apiRequest(`${API_V2}/tareas${query ? `?${query}` : ''}`);
}

export async function getTarea(tareaId) {
  return apiRequest(`${API_V2}/tareas/${tareaId}`);
}

export async function asignarTarea(tareaId, usuarioAsignadoId, asignadoPorId) {
  return apiRequest(`${API_V2}/tareas/${tareaId}/asignar`, {
    method: 'PATCH',
    body: JSON.stringify({
      usuario_asignado_id: usuarioAsignadoId,
      asignado_por_id: asignadoPorId,
    }),
  });
}

export async function completarTarea(tareaId) {
  return apiRequest(`${API_V2}/tareas/${tareaId}/completar`, {
    method: 'PATCH',
  });
}

export async function marcarTareaEnProgreso(tareaId) {
  return apiRequest(`${API_V2}/tareas/${tareaId}/en-progreso`, {
    method: 'PATCH',
  });
}

export async function getHistorialTarea(tareaId) {
  return apiRequest(`${API_V2}/tareas/${tareaId}/historial`);
}

// ============================================
// JUSTIFICACIONES
// ============================================

export async function getJustificaciones(params = {}) {
  const queryParams = new URLSearchParams();
  if (params.workflow_id) queryParams.append('workflow_id', params.workflow_id);
  if (params.diferencia_id) queryParams.append('diferencia_id', params.diferencia_id);
  if (params.tipo) queryParams.append('tipo', params.tipo);

  const query = queryParams.toString();
  return apiRequest(`${API_V2}/justificaciones${query ? `?${query}` : ''}`);
}

export async function getJustificacionesWorkflow(workflowId) {
  return apiRequest(`${API_V2}/justificaciones/workflow/${workflowId}`);
}

export async function registrarJustificacion(payload) {
  return apiRequest(`${API_V2}/justificaciones`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function verificarJustificacionesWorkflow(workflowId) {
  return apiRequest(`${API_V2}/justificaciones/workflow/${workflowId}/verificar`, {
    method: 'POST',
  });
}

export async function getUmbralJustificacion() {
  return apiRequest(`${API_V2}/justificaciones/umbral`);
}

// ============================================
// AUDITORÍA
// ============================================

export async function getAuditoriaPendientes() {
  return apiRequest(`${API_V2}/auditoria/pendientes`);
}

export async function getDecisionesWorkflow(workflowId) {
  return apiRequest(`${API_V2}/auditoria/workflow/${workflowId}/decisiones`);
}

export async function getUltimaDecision(workflowId) {
  return apiRequest(`${API_V2}/auditoria/workflow/${workflowId}/ultima-decision`);
}

export async function getResumenAuditoria() {
  return apiRequest(`${API_V2}/auditoria/resumen`);
}

export async function registrarDecisionAuditoria(payload) {
  return apiRequest(`${API_V2}/auditoria/decisiones`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function procesarDecisionAuditoria(tareaId, payload) {
  const q = new URLSearchParams({ tarea_id: String(tareaId) }).toString();
  return apiRequest(`${API_V2}/auditoria/decisiones/procesar?${q}`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

// ============================================
// DOCUMENTOS Y NOTIFICACIONES (M4 Frente B/D)
// ============================================

export async function getHistorialDocumentos(params = {}) {
  const queryParams = new URLSearchParams();
  if (params.workflow_id) queryParams.append('workflow_id', params.workflow_id);
  if (params.tipo) queryParams.append('tipo', params.tipo);
  if (params.limit) queryParams.append('limit', params.limit);
  const query = queryParams.toString();
  return apiRequest(`${API_V2}/documentos/historial${query ? `?${query}` : ''}`);
}

export async function descargarDocumentoWorkflow(workflowId, tipo) {
  const ext = tipo === 'excel' ? 'xlsx' : 'pdf';
  const response = await authedFetch(`${API_V2}/documentos/workflow/${workflowId}/${tipo}`);
  if (!response.ok) {
    const errData = await response.json().catch(() => ({}));
    throw new Error(errData.detail || `Error al descargar archivo ${tipo.toUpperCase()}`);
  }
  const blob = await response.blob();
  const url = window.URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  const cd = response.headers.get('Content-Disposition');
  let filename = `workflow_${workflowId}.${ext}`;
  if (cd) {
    const match = cd.match(/filename=([^;]+)/i);
    if (match) filename = match[1].replace(/"/g, '').trim();
  }
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  if (a.parentNode) a.parentNode.removeChild(a);
  window.URL.revokeObjectURL(url);
  return { filename };
}

export async function getNotificationStatus() {
  return apiRequest(`${API_V2}/notificaciones/status`);
}

export async function getNotificationLog(params = {}) {
  const queryParams = new URLSearchParams();
  if (params.workflow_id) queryParams.append('workflow_id', params.workflow_id);
  if (params.tipo_evento) queryParams.append('tipo_evento', params.tipo_evento);
  if (params.estado) queryParams.append('estado', params.estado);
  if (params.limit) queryParams.append('limit', params.limit);
  const query = queryParams.toString();
  return apiRequest(`${API_V2}/notificaciones/log${query ? `?${query}` : ''}`);
}

// ============================================
// CONFIGURACIÓN
// ============================================

export async function getConfiguracion() {
  return apiRequest(`${API_V2}/configuracion`);
}

export async function getTodasConfiguraciones() {
  return apiRequest(`${API_V2}/configuracion/todas`);
}

export async function actualizarConfiguracion(clave, valor, descripcion = null) {
  return apiRequest(`${API_V2}/configuracion/${clave}`, {
    method: 'PATCH',
    body: JSON.stringify({ valor, descripcion }),
  });
}

// ============================================
// RESPONSABILIDAD ECONÓMICA (Fase 2C.1)
// ============================================

export async function getResponsabilidadMetricas() {
  return apiRequest(`${API_V2}/responsabilidad/metricas`);
}

export async function getResponsabilidadLista(params = {}) {
  const queryParams = new URLSearchParams();
  if (params.sucursal_id) queryParams.append('sucursal_id', params.sucursal_id);
  if (params.estado) queryParams.append('estado', params.estado);
  if (params.excede_minimo !== undefined) queryParams.append('excede_minimo', params.excede_minimo);
  if (params.skip) queryParams.append('skip', params.skip);
  if (params.limit) queryParams.append('limit', params.limit);

  const query = queryParams.toString();
  return apiRequest(`${API_V2}/responsabilidad${query ? `?${query}` : ''}`);
}

export async function getResponsabilidadWorkflow(workflowId) {
  return apiRequest(`${API_V2}/responsabilidad/workflow/${workflowId}`);
}

export async function getResponsabilidadConfiguracion() {
  return apiRequest(`${API_V2}/responsabilidad/configuracion`);
}

export async function actualizarResponsabilidadConfiguracion(config) {
  return apiRequest(`${API_V2}/responsabilidad/configuracion`, {
    method: 'PUT',
    body: JSON.stringify(config),
  });
}

export async function calcularResponsabilidad(workflowId, usuarioId, forzar = false) {
  const params = new URLSearchParams({ usuario_id: usuarioId });
  if (forzar) params.append('forzar_recalculo', 'true');
  return apiRequest(`${API_V2}/responsabilidad/calcular/${workflowId}?${params.toString()}`, {
    method: 'POST',
  });
}

// Fase 2C.2 - Acciones de aprobación
export async function proponerResponsabilidad(responsabilidadId, usuarioId, usuarioRol, comentario) {
  return apiRequest(`${API_V2}/responsabilidad/${responsabilidadId}/proponer`, {
    method: 'POST',
    body: JSON.stringify({ usuario_id: usuarioId, usuario_rol: usuarioRol, comentario }),
  });
}

export async function aprobarResponsabilidad(responsabilidadId, usuarioId, usuarioRol, comentario) {
  return apiRequest(`${API_V2}/responsabilidad/${responsabilidadId}/aprobar`, {
    method: 'POST',
    body: JSON.stringify({ usuario_id: usuarioId, usuario_rol: usuarioRol, comentario }),
  });
}

export async function rechazarResponsabilidad(responsabilidadId, usuarioId, usuarioRol, comentario) {
  return apiRequest(`${API_V2}/responsabilidad/${responsabilidadId}/rechazar`, {
    method: 'POST',
    body: JSON.stringify({ usuario_id: usuarioId, usuario_rol: usuarioRol, comentario }),
  });
}

export async function exonerarResponsabilidad(responsabilidadId, usuarioId, usuarioRol, comentario) {
  return apiRequest(`${API_V2}/responsabilidad/${responsabilidadId}/exonerar`, {
    method: 'POST',
    body: JSON.stringify({ usuario_id: usuarioId, usuario_rol: usuarioRol, comentario }),
  });
}

export async function disputarResponsabilidad(responsabilidadId, usuarioId, usuarioRol, comentario) {
  return apiRequest(`${API_V2}/responsabilidad/${responsabilidadId}/disputar`, {
    method: 'POST',
    body: JSON.stringify({ usuario_id: usuarioId, usuario_rol: usuarioRol, comentario }),
  });
}

export async function resolverDisputaResponsabilidad(responsabilidadId, usuarioId, usuarioRol, comentario) {
  return apiRequest(`${API_V2}/responsabilidad/${responsabilidadId}/resolver-disputa`, {
    method: 'POST',
    body: JSON.stringify({ usuario_id: usuarioId, usuario_rol: usuarioRol, comentario }),
  });
}

export async function getPendientesAprobacion() {
  return apiRequest(`${API_V2}/responsabilidad/pendientes-aprobacion`);
}

export async function getEnDisputa() {
  return apiRequest(`${API_V2}/responsabilidad/en-disputa`);
}

export async function getResponsabilidadHistorial(responsabilidadId) {
  return apiRequest(`${API_V2}/responsabilidad/${responsabilidadId}/historial`);
}

// ============================================
// INVENTARIOS FÍSICOS M5-C: CAPTURA MÓVIL
// ============================================

export async function getCapturaAlmacenes(unidad) {
  const q = new URLSearchParams({ unidad: String(unidad || '') }).toString();
  return apiRequest(`${API_V2}/captura-movil/almacenes?${q}`);
}

export async function getCapturaProductos(params = {}) {
  const queryParams = new URLSearchParams();
  if (params.unidad) queryParams.append('unidad', params.unidad);
  if (params.almacen_id) queryParams.append('almacen_id', params.almacen_id);
  if (params.q) queryParams.append('q', params.q);
  if (params.codigo_barras) queryParams.append('codigo_barras', params.codigo_barras);
  if (params.limit) queryParams.append('limit', String(params.limit));
  return apiRequest(`${API_V2}/captura-movil/productos?${queryParams.toString()}`);
}

export async function getCapturaSesiones(params = {}) {
  const queryParams = new URLSearchParams();
  if (params.unidad) queryParams.append('unidad', params.unidad);
  if (params.almacen_id) queryParams.append('almacen_id', params.almacen_id);
  if (params.solo_recuperables) queryParams.append('solo_recuperables', 'true');
  const query = queryParams.toString();
  return apiRequest(`${API_V2}/captura-movil/sesiones${query ? `?${query}` : ''}`);
}

export async function crearRecuperarSesionCaptura(payload) {
  return apiRequest(`${API_V2}/captura-movil/sesiones`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function getSesionCapturaDetalle(sesionId) {
  return apiRequest(`${API_V2}/captura-movil/sesiones/${encodeURIComponent(sesionId)}`);
}

export async function registrarCapturaItems(sesionId, payload) {
  return apiRequest(`${API_V2}/captura-movil/sesiones/${encodeURIComponent(sesionId)}/capturas`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function registrarReconteoCaptura(sesionId, payload) {
  return apiRequest(`${API_V2}/captura-movil/sesiones/${encodeURIComponent(sesionId)}/reconteos`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function cerrarSesionCaptura(sesionId, payload) {
  return apiRequest(`${API_V2}/captura-movil/sesiones/${encodeURIComponent(sesionId)}/cerrar`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function conciliarSesionCapturaM4(sesionId, payload) {
  return apiRequest(`${API_V2}/captura-movil/sesiones/${encodeURIComponent(sesionId)}/conciliar-m4`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function cancelarSesionCaptura(sesionId, payload) {
  return apiRequest(`${API_V2}/captura-movil/sesiones/${encodeURIComponent(sesionId)}/cancelar`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

// ============================================
// INVENTARIOS M6 OLA 2C: EXISTENCIAS SQL-FIRST
// ============================================

export async function getExistenciasAlmacenes(unidad) {
  const q = new URLSearchParams({ unidad: String(unidad || '') }).toString();
  return apiRequest(`${API_V2}/existencias/almacenes?${q}`);
}

export async function getExistencias(params = {}) {
  const queryParams = new URLSearchParams();
  if (params.unidad) queryParams.append('unidad', params.unidad);
  if (params.almacen_id) queryParams.append('almacen_id', params.almacen_id);
  if (params.q) queryParams.append('q', params.q);
  if (params.incluir_cero !== undefined) queryParams.append('incluir_cero', String(Boolean(params.incluir_cero)));
  if (params.solo_cero) queryParams.append('solo_cero', 'true');
  if (params.solo_negativas) queryParams.append('solo_negativas', 'true');
  if (params.limit) queryParams.append('limit', String(params.limit));
  if (params.offset) queryParams.append('offset', String(params.offset));
  return apiRequest(`${API_V2}/existencias?${queryParams.toString()}`);
}

export async function getExistenciasResumen(unidad, almacenId = null) {
  const queryParams = new URLSearchParams({ unidad: String(unidad || '') });
  if (almacenId) queryParams.append('almacen_id', almacenId);
  return apiRequest(`${API_V2}/existencias/resumen?${queryParams.toString()}`);
}

// Export default para conveniencia
export default {
  checkHealth,
  getDashboardResumen,
  getDashboardAlertas,
  getDashboardKPIs,
  getWorkflows,
  getWorkflow,
  getTareas,
  getTarea,
  getConfiguracion,
  // Responsabilidad Económica
  getResponsabilidadMetricas,
  getResponsabilidadLista,
  getResponsabilidadWorkflow,
  getResponsabilidadConfiguracion,
  actualizarResponsabilidadConfiguracion,
  calcularResponsabilidad,
  // Captura Móvil M5-C
  getCapturaAlmacenes,
  getCapturaProductos,
  getCapturaSesiones,
  crearRecuperarSesionCaptura,
  getSesionCapturaDetalle,
  registrarCapturaItems,
  registrarReconteoCaptura,
  cerrarSesionCaptura,
  conciliarSesionCapturaM4,
  cancelarSesionCaptura,
  // Existencias M6 Ola 2C
  getExistenciasAlmacenes,
  getExistencias,
  getExistenciasResumen,
};
