/**
 * capturaMovilOffline.js — Coordinador offline para Inventarios Físicos M5-C.
 *
 * Reutiliza EXCLUSIVAMENTE localDB.js (IndexedDB edarsa_hub_local) y syncManager.js.
 * No crea otra base IndexedDB ni un gestor de sincronización paralelo.
 *
 * Garantías:
 * - Persistencia recuperable de sesiones de captura tras recarga o caída de red.
 * - Caché offline de almacenes y productos canónicos (incluyendo UoM y factor de conversión).
 * - Deduplicación determinista por client_event_id.
 * - Manejo de conflictos HTTP 409 (VERSION_CONFLICT) y reanudación automática al volver online.
 */

import localDB, { STORES } from './localDB';
import syncManager from './syncManager';

export const OP_TYPES = {
  CAPTURA_ITEM: 'M5C_CAPTURA_ITEM',
  RECONTEO_ITEM: 'M5C_RECONTEO_ITEM'
};

const SESSION_KEY_PREFIX = 'm5c_session:';
const CATALOG_ALMACENES_PREFIX = 'm5c_almacenes:';
const CATALOG_PRODUCTOS_PREFIX = 'm5c_productos:';

export function resolveUnitCacheKey(unidadRef) {
  return String(unidadRef || '').trim().toUpperCase();
}

export async function propagateSyncedSessionVersion(syncedSession) {
  if (!syncedSession?.sesion_id || typeof syncedSession.version !== 'number') return 0;
  const items = typeof syncManager.getOutboxItems === 'function'
    ? await syncManager.getOutboxItems()
    : [];
  let updated = 0;
  for (const item of items) {
    if (
      item?.session_id === syncedSession.sesion_id &&
      item?.status === 'PENDING' &&
      Number(item.expected_version || 0) < Number(syncedSession.version)
    ) {
      item.expected_version = syncedSession.version;
      if (typeof localDB.set === 'function' && STORES?.CAPTURA_OUTBOX) {
        await localDB.set(
          STORES.CAPTURA_OUTBOX,
          item.client_event_id,
          item,
          syncManager.TTL_CONFIG?.[STORES.CAPTURA_OUTBOX] || 10080
        );
      }
      updated += 1;
    }
  }
  return updated;
}

/**
 * Genera un identificador idempotente determinista o único para un evento móvil.
 */
export function buildClientEventId(prefix, sessionId, skuCode, nonce = null) {
  const cleanPrefix = String(prefix || 'evt').replace(/[^a-zA-Z0-9_-]/g, '');
  const cleanSes = String(sessionId || 'local').replace(/[^a-zA-Z0-9_-]/g, '');
  const cleanSku = String(skuCode || 'sku').replace(/[^a-zA-Z0-9_-]/g, '');
  const suffix = nonce !== null && nonce !== undefined
    ? String(nonce).replace(/[^a-zA-Z0-9_-]/g, '')
    : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
  return `${cleanPrefix}-${cleanSes}-${cleanSku}-${suffix}`.slice(0, 118);
}

/**
 * Guarda el snapshot recuperable de una sesión en localDB (STORES.CAPTURA_SESIONES).
 */
export async function saveSessionSnapshot(sesion) {
  if (!sesion?.sesion_id) return null;
  const key = `${SESSION_KEY_PREFIX}${sesion.sesion_id}`;
  const snapshot = {
    ...sesion,
    _cached_at_utc: new Date().toISOString()
  };
  await localDB.set(
    STORES.CAPTURA_SESIONES,
    key,
    snapshot,
    syncManager.TTL_CONFIG[STORES.CAPTURA_SESIONES] || 10080
  );
  return snapshot;
}

/**
 * Recupera una sesión persistida localmente por ID.
 */
export async function loadSessionSnapshot(sesionId) {
  if (!sesionId) return null;
  const rec = await localDB.get(STORES.CAPTURA_SESIONES, `${SESSION_KEY_PREFIX}${sesionId}`, true);
  return rec?.data || null;
}

/**
 * Lista todas las sesiones recuperables persistidas localmente (opcionalmente filtradas por unidad).
 */
export async function listLocalRecoverableSessions(unidadRef = null) {
  const records = await localDB.getByPrefix(STORES.CAPTURA_SESIONES, SESSION_KEY_PREFIX, true);
  const needle = String(unidadRef || '').trim().toLowerCase();
  return records
    .map((r) => r?.data)
    .filter((s) => s && s.sesion_id)
    .filter((s) => !['CERRADA', 'CONCILIADA', 'CANCELADA'].includes(String(s.estado || '').toUpperCase()))
    .filter((s) => {
      if (!needle) return true;
      return [s.unidad_negocio_pk, s.unidad_codigo, s.unidad_nombre]
        .some((val) => String(val || '').trim().toLowerCase() === needle);
    })
    .sort((a, b) => String(b.actualizado_en_utc || '').localeCompare(String(a.actualizado_en_utc || '')));
}

/**
 * Guarda/recupera caché offline de almacenes canónicos para una unidad.
 */
export async function cacheAlmacenesOffline(unidadRef, almacenes) {
  if (!unidadRef) return;
  await localDB.set(
    STORES.CATALOGOS,
    `${CATALOG_ALMACENES_PREFIX}${String(unidadRef).trim()}`,
    Array.isArray(almacenes) ? almacenes : [],
    syncManager.TTL_CONFIG[STORES.CATALOGOS] || 1440
  );
}

export async function loadAlmacenesOffline(unidadRef) {
  if (!unidadRef) return [];
  const rec = await localDB.get(
    STORES.CATALOGOS,
    `${CATALOG_ALMACENES_PREFIX}${String(unidadRef).trim()}`,
    true
  );
  return Array.isArray(rec?.data) ? rec.data : [];
}

/**
 * Guarda/recupera caché offline de productos canónicos para unidad + almacén.
 */
export async function cacheProductosOffline(unidadRef, almacenId, productos) {
  if (!unidadRef) return;
  const key = `${CATALOG_PRODUCTOS_PREFIX}${String(unidadRef).trim()}:${String(almacenId || 'ALL').trim()}`;
  await localDB.set(
    STORES.CATALOGOS,
    key,
    Array.isArray(productos) ? productos : [],
    syncManager.TTL_CONFIG[STORES.CATALOGOS] || 1440
  );
}

export async function loadProductosOffline(unidadRef, almacenId) {
  if (!unidadRef) return [];
  const key = `${CATALOG_PRODUCTOS_PREFIX}${String(unidadRef).trim()}:${String(almacenId || 'ALL').trim()}`;
  const rec = await localDB.get(STORES.CATALOGOS, key, true);
  return Array.isArray(rec?.data) ? rec.data : [];
}

/**
 * Aplica actualización local optimista al snapshot de sesión mientras el evento vive en outbox.
 */
export async function applyOptimisticCaptureLocally(sesion, itemPayload) {
  if (!sesion?.sesion_id) return sesion;
  const partidas = { ...(sesion.partidas || {}) };
  const cantidad = Number(itemPayload.cantidad ?? 0);
  const factor = Number(itemPayload.factor_conversion ?? 1) || 1;
  const cantidadBase = Math.round(cantidad * factor * 1e6) / 1e6;
  partidas[itemPayload.codigo_producto] = {
    ...(partidas[itemPayload.codigo_producto] || {}),
    codigo_producto: itemPayload.codigo_producto,
    nombre_producto: itemPayload.nombre_producto || itemPayload.codigo_producto,
    cantidad_capturada: cantidad,
    unidad_captura: itemPayload.unidad_captura,
    unidad_base: itemPayload.unidad_base,
    factor_conversion: factor,
    cantidad_base: cantidadBase,
    requiere_reconteo: Boolean(itemPayload.requiere_reconteo),
    _pending_offline_sync: true,
    ultimo_client_event_id: itemPayload.client_event_id
  };
  const nextSession = {
    ...sesion,
    estado: Boolean(itemPayload.requiere_reconteo) ? 'EN_RECONTEO' : 'EN_CAPTURA',
    partidas,
    partidas_lista: Object.values(partidas).sort((a, b) =>
      String(a.codigo_producto || '').localeCompare(String(b.codigo_producto || ''))
    ),
    actualizado_en_utc: new Date().toISOString()
  };
  await saveSessionSnapshot(nextSession);
  return nextSession;
}

/**
 * Encola una captura o reconteo offline en syncManager (IndexedDB STORES.CAPTURA_OUTBOX)
 * garantizando deduplicación por client_event_id.
 */
export async function queueCapturaMutation({
  opType = OP_TYPES.CAPTURA_ITEM,
  sesion,
  payload,
  clientEventId = null
}) {
  const eventId = clientEventId || payload?.client_event_id || buildClientEventId(
    opType === OP_TYPES.RECONTEO_ITEM ? 'rec' : 'cap',
    sesion?.sesion_id,
    payload?.codigo_producto
  );
  const enrichedPayload = {
    ...payload,
    client_event_id: eventId
  };
  const queued = await syncManager.enqueuePersistentMutation({
    client_event_id: eventId,
    op_type: opType,
    session_id: sesion?.sesion_id || '',
    unidad_negocio_pk: sesion?.unidad_negocio_pk || '',
    almacen_id: sesion?.almacen_id || '',
    expected_version: sesion?.version ?? 1,
    payload: enrichedPayload
  });

  let updatedSession = sesion;
  if (!queued.deduplicated && opType === OP_TYPES.CAPTURA_ITEM && sesion?.sesion_id) {
    updatedSession = await applyOptimisticCaptureLocally(sesion, enrichedPayload);
  }
  return {
    ...queued,
    sesion: updatedSession
  };
}

/**
 * Registra los handlers de sincronización M5-C contra operativoApi en syncManager.
 */
export function registerCapturaOfflineHandlers({
  submitCapturaFn,
  submitReconteoFn,
  onSessionSynced = null
}) {
  syncManager.registerMutationHandler(OP_TYPES.CAPTURA_ITEM, async (entry) => {
    const res = await submitCapturaFn(entry.session_id, {
      expected_version: entry.expected_version,
      items: [entry.payload]
    });
    const syncedSession = res?.data?.sesion || res?.data;
    if (syncedSession?.sesion_id) {
      await saveSessionSnapshot(syncedSession);
      await propagateSyncedSessionVersion(syncedSession);
      onSessionSynced?.(syncedSession);
    }
    return res;
  });

  syncManager.registerMutationHandler(OP_TYPES.RECONTEO_ITEM, async (entry) => {
    const res = await submitReconteoFn(entry.session_id, {
      ...entry.payload,
      expected_version: entry.expected_version
    });
    const syncedSession = res?.data;
    if (syncedSession?.sesion_id) {
      await saveSessionSnapshot(syncedSession);
      await propagateSyncedSessionVersion(syncedSession);
      onSessionSynced?.(syncedSession);
    }
    return res;
  });
}

/**
 * Resuelve un conflicto 409 en la cola offline y dispara sincronización si corresponde.
 */
export async function resolveCapturaConflict({
  clientEventId,
  strategy,
  serverSession = null,
  motivoReconteo = 'Resolución de conflicto offline mediante reconteo verificado'
}) {
  if (strategy === 'ACCEPT_SERVER') {
    const entry = await syncManager.resolveOutboxConflict(clientEventId, 'ACCEPT_SERVER');
    if (serverSession?.sesion_id) {
      await saveSessionSnapshot(serverSession);
    }
    return { entry, sesion: serverSession };
  }

  if (strategy === 'SUBMIT_RECOUNT') {
    const outboxItems = await syncManager.getOutboxItems();
    const target = outboxItems.find((i) => i.client_event_id === clientEventId);
    if (!target) {
      throw new Error(`Evento conflictivo no encontrado: ${clientEventId}`);
    }
    const serverVersion =
      serverSession?.version ??
      target.conflict_detail?.server_version ??
      Number(target.expected_version || 1) + 1;

    const entry = await syncManager.resolveOutboxConflict(clientEventId, 'SUBMIT_RECOUNT', {
      op_type: OP_TYPES.RECONTEO_ITEM,
      expected_version: serverVersion,
      payload: {
        client_event_id: buildClientEventId('resrec', target.session_id, target.payload?.codigo_producto),
        codigo_producto: target.payload?.codigo_producto,
        cantidad_reconteo: Number(target.payload?.cantidad ?? target.payload?.cantidad_reconteo ?? 0),
        unidad_captura: target.payload?.unidad_captura || 'PZA',
        unidad_base: target.payload?.unidad_base || 'PZA',
        factor_conversion: Number(target.payload?.factor_conversion || 1),
        motivo: motivoReconteo,
        resolver_alerta_reconteo: true
      }
    });
    const flushResult = await syncManager.flushPersistentQueue(target.session_id);
    return { entry, flushResult };
  }

  throw new Error(`Estrategia de resolución desconocida: ${strategy}`);
}

export async function resumeAndFlushSession(sesionId) {
  const localSession = await loadSessionSnapshot(sesionId);
  const summaryBefore = await syncManager.getOutboxSummary(sesionId);
  let flushResult = { flushed: 0, conflicts: 0, deferred: 0, skipped: true };
  if (syncManager.getState().isOnline && summaryBefore.pending > 0) {
    flushResult = await syncManager.flushPersistentQueue(sesionId);
  }
  const latestSession = await loadSessionSnapshot(sesionId);
  const summaryAfter = await syncManager.getOutboxSummary(sesionId);
  return {
    sesion: latestSession || localSession,
    flushResult,
    outbox: summaryAfter
  };
}

const capturaMovilOffline = {
  OP_TYPES,
  resolveUnitCacheKey,
  propagateSyncedSessionVersion,
  buildClientEventId,
  saveSessionSnapshot,
  loadSessionSnapshot,
  listLocalRecoverableSessions,
  cacheAlmacenesOffline,
  loadAlmacenesOffline,
  cacheProductosOffline,
  loadProductosOffline,
  applyOptimisticCaptureLocally,
  queueCapturaMutation,
  registerCapturaOfflineHandlers,
  resolveCapturaConflict,
  resumeAndFlushSession
};

export default capturaMovilOffline;
