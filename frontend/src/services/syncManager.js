/**
 * SyncManager - Gestiona sincronización en background
 * Coordina la actualización de datos entre servidor y caché local
 */

import localDB, { STORES } from './localDB';
import logger from './logger';

// Estado de sincronización
const syncState = {
  isOnline: typeof navigator !== 'undefined' ? navigator.onLine : true,
  isSyncing: false,
  isFlushingOutbox: false,
  lastSync: null,
  pendingSync: [],
  mutationHandlers: new Map(),
  listeners: new Set()
};

// Configuración de TTL por tipo de datos (en minutos)
const TTL_CONFIG = {
  [STORES.KPI_TABLERO]: 15,      // KPIs: 15 minutos
  [STORES.INVENTARIOS]: 60,      // Inventarios: 1 hora
  [STORES.AUDITORIAS]: 120,      // Auditorías: 2 horas
  [STORES.CATALOGOS]: 1440,      // Catálogos: 24 horas
  [STORES.PREFETCH_CACHE]: 5,    // Prefetch: 5 minutos
  [STORES.CAPTURA_SESIONES]: 10080, // Sesiones recuperables: 7 días
  [STORES.CAPTURA_OUTBOX]: 10080    // Outbox idempotente: 7 días
};

/**
 * Inicializa el SyncManager
 */
const init = () => {
  // Escuchar cambios de conectividad
  window.addEventListener('online', handleOnline);
  window.addEventListener('offline', handleOffline);

  // Limpiar caché expirado cada 5 minutos
  setInterval(() => {
    localDB.cleanAllExpired();
  }, 5 * 60 * 1000);

  // Inicializar IndexedDB
  localDB.initDB();

  logger.debug('[SyncManager] Inicializado');
};

/**
 * Maneja evento online
 */
const handleOnline = () => {
  syncState.isOnline = true;
  notifyListeners({ type: 'online' });
  logger.debug('[SyncManager] Conexión restaurada');

  // Procesar sincronizaciones pendientes (en memoria y outbox persistente)
  processPendingSync();
  flushPersistentQueue();
};

/**
 * Maneja evento offline
 */
const handleOffline = () => {
  syncState.isOnline = false;
  notifyListeners({ type: 'offline' });
  logger.debug('[SyncManager] Sin conexión');
};

/**
 * Registra un listener para cambios de estado
 * @param {Function} callback
 * @returns {Function} - Función para eliminar el listener
 */
const subscribe = (callback) => {
  syncState.listeners.add(callback);
  return () => syncState.listeners.delete(callback);
};

/**
 * Notifica a todos los listeners
 * @param {Object} event
 */
const notifyListeners = (event) => {
  syncState.listeners.forEach(callback => {
    try {
      callback(event);
    } catch (e) {
      logger.error('[SyncManager] Error en listener:', e);
    }
  });
};

/**
 * Sincroniza datos con el servidor
 * @param {string} storeName - Nombre del store
 * @param {string} key - Clave única
 * @param {Function} fetchFn - Función que obtiene datos del servidor
 * @param {Object} options - Opciones adicionales
 * @returns {Object} - { data, source: 'local'|'server', updated_at }
 */
const sync = async (storeName, key, fetchFn, options = {}) => {
  const { forceRefresh = false, ttl = TTL_CONFIG[storeName] || 30 } = options;

  // 1. Intentar leer del caché local
  let localData = null;
  try {
    localData = await localDB.get(storeName, key, true); // ignoreExpiry = true para tener fallback
  } catch (e) {
    logger.warn('[SyncManager] Error leyendo caché local:', e);
  }

  // 2. Si no hay conexión, devolver datos locales
  if (!syncState.isOnline) {
    if (localData) {
      logger.debug(`[SyncManager] Offline - usando caché: ${storeName}/${key}`);
      return {
        data: localData.data,
        source: 'local',
        updated_at: localData.updated_at,
        status: 'offline'
      };
    }
    throw new Error('Sin conexión y sin datos en caché');
  }

  // 3. Verificar si necesita actualización
  const needsRefresh = forceRefresh || !localData || await localDB.isExpired(storeName, key);

  // 4. Si tiene datos válidos y no necesita refresh, devolverlos
  if (!needsRefresh && localData) {
    logger.debug(`[SyncManager] Caché válido: ${storeName}/${key}`);
    return {
      data: localData.data,
      source: 'local',
      updated_at: localData.updated_at,
      status: 'cached'
    };
  }

  // 5. Obtener datos del servidor
  try {
    syncState.isSyncing = true;
    notifyListeners({ type: 'sync_start', store: storeName, key });

    const serverData = await fetchFn();

    // Guardar en caché
    await localDB.set(storeName, key, serverData, ttl);

    syncState.lastSync = new Date().toISOString();
    syncState.isSyncing = false;
    notifyListeners({ type: 'sync_complete', store: storeName, key });

    logger.debug(`[SyncManager] Sincronizado: ${storeName}/${key}`);

    return {
      data: serverData,
      source: 'server',
      updated_at: new Date().toISOString(),
      status: 'online'
    };

  } catch (error) {
    syncState.isSyncing = false;
    notifyListeners({ type: 'sync_error', store: storeName, key, error });

    logger.error(`[SyncManager] Error sync: ${storeName}/${key}`, error);

    // Si falla pero tenemos datos locales, usarlos
    if (localData) {
      logger.debug(`[SyncManager] Fallback a caché: ${storeName}/${key}`);
      return {
        data: localData.data,
        source: 'local',
        updated_at: localData.updated_at,
        status: 'stale'
      };
    }

    throw error;
  }
};

/**
 * Sincronización optimista: devuelve local inmediatamente y actualiza en background
 * @param {string} storeName
 * @param {string} key
 * @param {Function} fetchFn
 * @param {Function} onUpdate - Callback cuando hay nuevos datos
 */
const syncOptimistic = async (storeName, key, fetchFn, onUpdate) => {
  // 1. Devolver datos locales inmediatamente
  let localData = null;
  try {
    localData = await localDB.get(storeName, key, true);
  } catch (e) {
    logger.warn('[SyncManager] Error leyendo caché:', e);
  }

  const initialResult = localData ? {
    data: localData.data,
    source: 'local',
    updated_at: localData.updated_at,
    status: localData.expires_at && new Date(localData.expires_at) < new Date() ? 'stale' : 'cached'
  } : null;

  // 2. Actualizar en background si hay conexión
  if (syncState.isOnline) {
    // No esperar - ejecutar en background
    (async () => {
      try {
        const serverData = await fetchFn();
        await localDB.set(storeName, key, serverData, TTL_CONFIG[storeName] || 30);

        // Notificar solo si los datos son diferentes
        if (onUpdate && JSON.stringify(serverData) !== JSON.stringify(localData?.data)) {
          onUpdate({
            data: serverData,
            source: 'server',
            updated_at: new Date().toISOString(),
            status: 'online'
          });
        }
      } catch (e) {
        logger.warn(`[SyncManager] Background sync failed: ${storeName}/${key}`, e);
      }
    })();
  }

  return initialResult;
};

/**
 * Agrega una sincronización pendiente (para cuando vuelva la conexión)
 * @param {Object} syncTask
 */
const addPendingSync = (syncTask) => {
  syncState.pendingSync.push({
    ...syncTask,
    added_at: new Date().toISOString()
  });
};

/**
 * Procesa sincronizaciones pendientes
 */
const processPendingSync = async () => {
  if (!syncState.isOnline || syncState.pendingSync.length === 0) return;

  logger.debug(`[SyncManager] Procesando ${syncState.pendingSync.length} syncs pendientes`);

  const pending = [...syncState.pendingSync];
  syncState.pendingSync = [];

  for (const task of pending) {
    try {
      await task.fetchFn();
      logger.debug(`[SyncManager] Sync pendiente completada: ${task.key}`);
    } catch (e) {
      logger.error(`[SyncManager] Error en sync pendiente: ${task.key}`, e);
      // Re-agregar si falla
      syncState.pendingSync.push(task);
    }
  }
};

/**
 * Registra un manejador persistente para reanudar mutaciones offline por tipo de operación
 * @param {string} opType
 * @param {Function} handlerFn - async (entry) => response
 */
const registerMutationHandler = (opType, handlerFn) => {
  if (!opType || typeof handlerFn !== 'function') return;
  syncState.mutationHandlers.set(String(opType), handlerFn);
};

/**
 * Encola una mutación persistente en IndexedDB (STORES.CAPTURA_OUTBOX) con control estricto de duplicados.
 * Si el mismo client_event_id ya existe en estado PENDING o SYNCED, no lo duplica.
 */
const enqueuePersistentMutation = async (mutation) => {
  const clientEventId = String(mutation?.client_event_id || '').trim();
  if (!clientEventId) {
    throw new Error('client_event_id es obligatorio para encolar mutaciones offline.');
  }
  const key = `outbox:${clientEventId}`;
  const existingRec = await localDB.get(STORES.CAPTURA_OUTBOX, key, true);
  if (existingRec?.data && ['PENDING', 'SYNCED'].includes(existingRec.data.status)) {
    return { deduplicated: true, entry: existingRec.data };
  }

  const now = new Date().toISOString();
  const entry = {
    client_event_id: clientEventId,
    op_type: String(mutation.op_type || 'CAPTURA_ITEM'),
    session_id: String(mutation.session_id || ''),
    unidad_negocio_pk: String(mutation.unidad_negocio_pk || ''),
    almacen_id: String(mutation.almacen_id || ''),
    expected_version: mutation.expected_version ?? null,
    payload: mutation.payload || {},
    status: 'PENDING',
    retry_count: 0,
    conflict_detail: null,
    last_error: null,
    created_at_utc: now,
    updated_at_utc: now
  };
  await localDB.set(
    STORES.CAPTURA_OUTBOX,
    key,
    entry,
    TTL_CONFIG[STORES.CAPTURA_OUTBOX] || 10080
  );
  notifyListeners({ type: 'outbox_enqueued', entry });
  return { deduplicated: false, entry };
};

/**
 * Lista eventos persistidos en STORES.CAPTURA_OUTBOX (opcionalmente filtrados por session_id)
 */
const getOutboxItems = async (sessionId = null) => {
  const records = await localDB.getAll(STORES.CAPTURA_OUTBOX, true);
  const items = records
    .map((r) => r?.data)
    .filter((d) => d && d.client_event_id)
    .filter((d) => (!sessionId ? true : d.session_id === String(sessionId)))
    .sort((a, b) => String(a.created_at_utc || '').localeCompare(String(b.created_at_utc || '')));
  return items;
};

/**
 * Resumen de cola persistente offline (pendientes, conflictos 409 y sincronizados)
 */
const getOutboxSummary = async (sessionId = null) => {
  const items = await getOutboxItems(sessionId);
  return {
    total: items.length,
    pending: items.filter((i) => i.status === 'PENDING').length,
    conflicts: items.filter((i) => i.status === 'CONFLICT').length,
    synced: items.filter((i) => i.status === 'SYNCED').length,
    resolved: items.filter((i) => String(i.status || '').startsWith('RESOLVED_')).length,
    items
  };
};

/**
 * Resuelve explícitamente un conflicto HTTP 409 detectado en la cola offline.
 * - ACCEPT_SERVER: marca el evento local obsoleto como RESOLVED_SERVER sin reenviar.
 * - SUBMIT_RECOUNT: actualiza payload/versión y reencola como PENDING para envío seguro.
 */
const resolveOutboxConflict = async (clientEventId, strategy, updatedFields = {}) => {
  const key = `outbox:${String(clientEventId || '').trim()}`;
  const rec = await localDB.get(STORES.CAPTURA_OUTBOX, key, true);
  if (!rec?.data) {
    throw new Error(`Evento de outbox no encontrado: ${clientEventId}`);
  }
  const now = new Date().toISOString();
  const current = { ...rec.data };
  if (strategy === 'ACCEPT_SERVER') {
    current.status = 'RESOLVED_SERVER';
    current.conflict_detail = null;
    current.updated_at_utc = now;
  } else if (strategy === 'SUBMIT_RECOUNT') {
    current.status = 'PENDING';
    current.op_type = updatedFields.op_type || 'RECONTEO_ITEM';
    current.expected_version = updatedFields.expected_version ?? current.expected_version;
    current.payload = { ...(current.payload || {}), ...(updatedFields.payload || {}) };
    current.conflict_detail = null;
    current.last_error = null;
    current.updated_at_utc = now;
  } else {
    throw new Error(`Estrategia de conflicto no soportada: ${strategy}`);
  }

  await localDB.set(
    STORES.CAPTURA_OUTBOX,
    key,
    current,
    TTL_CONFIG[STORES.CAPTURA_OUTBOX] || 10080
  );
  notifyListeners({ type: 'outbox_conflict_resolved', entry: current, strategy });
  return current;
};

/**
 * Procesa la cola persistente offline (IndexedDB) en orden cronológico, con protección anti-reentrada,
 * control de duplicados y captura estructurada de conflictos HTTP 409.
 */
const flushPersistentQueue = async (sessionId = null) => {
  if (!syncState.isOnline || syncState.isFlushingOutbox) {
    return { flushed: 0, conflicts: 0, deferred: 0, skipped: true };
  }

  syncState.isFlushingOutbox = true;
  syncState.isSyncing = true;
  notifyListeners({ type: 'outbox_flush_start', sessionId });

  let flushed = 0;
  let conflicts = 0;
  let deferred = 0;
  const results = [];

  try {
    const items = await getOutboxItems(sessionId);
    const pendingItems = items.filter((item) => item.status === 'PENDING');

    for (const item of pendingItems) {
      const handler = syncState.mutationHandlers.get(item.op_type);
      if (!handler) {
        deferred += 1;
        continue;
      }

      const key = `outbox:${item.client_event_id}`;
      try {
        const response = await handler(item);
        const syncedEntry = {
          ...item,
          status: 'SYNCED',
          last_error: null,
          conflict_detail: null,
          server_response_version: response?.data?.sesion?.version ?? response?.data?.version ?? null,
          updated_at_utc: new Date().toISOString()
        };
        await localDB.set(
          STORES.CAPTURA_OUTBOX,
          key,
          syncedEntry,
          TTL_CONFIG[STORES.CAPTURA_OUTBOX] || 10080
        );
        flushed += 1;
        results.push({ client_event_id: item.client_event_id, status: 'SYNCED', response });
        notifyListeners({ type: 'outbox_item_synced', entry: syncedEntry, response });
      } catch (err) {
        const statusCode = Number(err?.status || err?.response?.status || 0);
        const detail = err?.payload?.detail || err?.detail || null;
        const isConflict = statusCode === 409 || detail?.code === 'VERSION_CONFLICT';
        if (isConflict) {
          const conflictEntry = {
            ...item,
            status: 'CONFLICT',
            conflict_detail: detail || { code: 'VERSION_CONFLICT', message: err?.message || 'Conflicto 409' },
            last_error: err?.message || 'Conflicto de concurrencia (409)',
            updated_at_utc: new Date().toISOString()
          };
          await localDB.set(
            STORES.CAPTURA_OUTBOX,
            key,
            conflictEntry,
            TTL_CONFIG[STORES.CAPTURA_OUTBOX] || 10080
          );
          conflicts += 1;
          results.push({ client_event_id: item.client_event_id, status: 'CONFLICT', detail: conflictEntry.conflict_detail });
          notifyListeners({ type: 'outbox_item_conflict', entry: conflictEntry });
        } else {
          const retryEntry = {
            ...item,
            status: 'PENDING',
            retry_count: Number(item.retry_count || 0) + 1,
            last_error: err?.message || 'Error de red temporal',
            updated_at_utc: new Date().toISOString()
          };
          await localDB.set(
            STORES.CAPTURA_OUTBOX,
            key,
            retryEntry,
            TTL_CONFIG[STORES.CAPTURA_OUTBOX] || 10080
          );
          deferred += 1;
          results.push({ client_event_id: item.client_event_id, status: 'PENDING', error: retryEntry.last_error });
        }
      }
    }

    if (flushed > 0) {
      syncState.lastSync = new Date().toISOString();
    }
  } finally {
    syncState.isFlushingOutbox = false;
    syncState.isSyncing = false;
    notifyListeners({ type: 'outbox_flush_complete', sessionId, flushed, conflicts, deferred });
  }

  return { flushed, conflicts, deferred, skipped: false, results };
};

/**
 * Obtiene el estado actual de sincronización
 */
const getState = () => ({
  isOnline: syncState.isOnline,
  isSyncing: syncState.isSyncing,
  isFlushingOutbox: syncState.isFlushingOutbox,
  lastSync: syncState.lastSync,
  pendingCount: syncState.pendingSync.length
});

/**
 * Fuerza limpieza y re-sincronización de un store
 * @param {string} storeName
 */
const invalidate = async (storeName) => {
  await localDB.clearStore(storeName);
  logger.debug(`[SyncManager] Store invalidado: ${storeName}`);
};

// Exportar
const syncManager = {
  init,
  subscribe,
  sync,
  syncOptimistic,
  addPendingSync,
  registerMutationHandler,
  enqueuePersistentMutation,
  flushPersistentQueue,
  getOutboxItems,
  getOutboxSummary,
  resolveOutboxConflict,
  getState,
  invalidate,
  TTL_CONFIG
};

export default syncManager;
