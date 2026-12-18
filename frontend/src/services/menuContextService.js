import api from "../lib/api";

export const MAX_MENU_FAVORITES = 12;
const FAVORITES_STORAGE_PREFIX = "edarsahub_menu_favorites:v2:";

/**
 * Resuelve una clave determinista y estrictamente aislada por usuario para
 * cachear favoritos localmente sin fugas entre cuentas.
 * Si no hay usuario autenticado, devuelve null (fail-closed).
 */
export function resolveFavoriteUserScopeKey(user) {
  if (!user || typeof user !== "object") return null;

  const numericId = user.usuario_id ?? user.UsuarioID ?? user._sql_usuario_id;
  if (numericId !== undefined && numericId !== null && String(numericId).trim() !== "") {
    return `uid:${String(numericId).trim()}`;
  }

  const publicUuid = user.public_uuid ?? user.PublicUUID;
  if (publicUuid && String(publicUuid).trim()) {
    return `uuid:${String(publicUuid).trim().toLowerCase()}`;
  }

  const id = user.id ?? user.user_id;
  if (id !== undefined && id !== null && String(id).trim() !== "") {
    return `id:${String(id).trim().toLowerCase()}`;
  }

  const email = user.email ?? user.Email;
  if (email && String(email).trim()) {
    return `email:${String(email).trim().toLowerCase()}`;
  }

  return null;
}

export function getFavoritesStorageKey(userScopeKey) {
  const clean = String(userScopeKey || "").trim();
  return clean ? `${FAVORITES_STORAGE_PREFIX}${clean}` : null;
}

export function normalizeFavoriteRoutes(routes = [], maxItems = MAX_MENU_FAVORITES) {
  if (!Array.isArray(routes)) return [];
  const cap = Math.max(1, Number(maxItems) || MAX_MENU_FAVORITES);
  const seen = new Set();
  const normalized = [];

  for (const raw of routes) {
    const clean = String(raw ?? "").trim();
    if (!clean || seen.has(clean)) continue;
    seen.add(clean);
    normalized.push(clean);
    if (normalized.length >= cap) break;
  }

  return normalized;
}

export function toggleFavoriteRoute(
  currentRoutes = [],
  targetKey,
  { aliasKeys = [], maxItems = MAX_MENU_FAVORITES } = {}
) {
  const cleanTarget = String(targetKey ?? "").trim();
  const current = normalizeFavoriteRoutes(currentRoutes, maxItems);
  if (!cleanTarget) {
    return { nextRoutes: current, added: false, changed: false };
  }

  const matchSet = new Set([
    cleanTarget,
    ...(Array.isArray(aliasKeys)
      ? aliasKeys.map(k => String(k ?? "").trim()).filter(Boolean)
      : []),
  ]);

  const exists = current.some(route => matchSet.has(route));
  const nextRoutes = exists
    ? current.filter(route => !matchSet.has(route))
    : normalizeFavoriteRoutes([cleanTarget, ...current], maxItems);

  return {
    nextRoutes,
    added: !exists,
    changed: true,
  };
}

export function readCachedMenuFavorites(userScopeKey, storage = null) {
  const storageKey = getFavoritesStorageKey(userScopeKey);
  if (!storageKey) return null;

  try {
    const targetStorage =
      storage || (typeof localStorage !== "undefined" ? localStorage : null);
    if (!targetStorage) return null;
    const raw = targetStorage.getItem(storageKey);
    if (raw === null || raw === undefined) return null;
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? normalizeFavoriteRoutes(parsed) : null;
  } catch {
    return null;
  }
}

export function writeCachedMenuFavorites(userScopeKey, routes = [], storage = null) {
  const storageKey = getFavoritesStorageKey(userScopeKey);
  if (!storageKey) return;

  try {
    const targetStorage =
      storage || (typeof localStorage !== "undefined" ? localStorage : null);
    if (!targetStorage) return;
    targetStorage.setItem(
      storageKey,
      JSON.stringify(normalizeFavoriteRoutes(routes))
    );
  } catch {
    // SQL conserva la fuente canónica.
  }
}

export function extractFavoritesErrorMessage(
  error,
  fallback = "Error temporal al sincronizar favoritos. Intenta nuevamente."
) {
  const status = error?.response?.status;
  const detail = error?.response?.data?.detail;

  if (detail && typeof detail === "object" && detail.message) {
    return String(detail.message);
  }
  if (typeof detail === "string" && detail.trim()) {
    return detail.trim();
  }
  if (status === 503 || status === 502 || status === 504) {
    return "Servicio temporalmente no disponible al sincronizar favoritos.";
  }
  if (error?.code === "ERR_NETWORK" || error?.code === "ECONNABORTED") {
    return "Error temporal de conexión al sincronizar favoritos.";
  }
  return fallback;
}

function isAbortError(error) {
  return (
    error?.name === "AbortError" ||
    error?.name === "CanceledError" ||
    error?.code === "ERR_CANCELED"
  );
}

/**
 * Menús del usuario filtrados por la UNIDAD DE NEGOCIO activa (contexto RBAC).
 * Usa el MISMO endpoint canónico que el menú Enterprise: /api/sistema/menus/usuario
 * (no duplica flujos). La autenticación va por el interceptor de `api` (token real).
 *
 * @param {string|null} unidadNegocioId UUID de la unidad activa (opcional).
 * @returns {Promise<Array>} arreglo de módulos (data.modulos del endpoint).
 */
export async function fetchMenusUsuario(unidadNegocioId = null, options = {}) {
  const params = {};
  if (unidadNegocioId) {
    params.unidad_negocio_id = unidadNegocioId;
  }

  const config = { params };
  if (options?.signal) {
    config.signal = options.signal;
  }

  const { data } = await api.get("/sistema/menus/usuario", config);

  // El endpoint Enterprise responde { modulos, total, es_super_admin, ... }
  return Array.isArray(data?.modulos) ? data.modulos : [];
}

export async function fetchMenuFavoritos(options = {}) {
  const config = {};
  if (options?.signal) {
    config.signal = options.signal;
  }

  const { data } = await api.get("/sistema/menus/favoritos", config);

  return {
    rutas: normalizeFavoriteRoutes(data?.rutas),
    total: Number(data?.total || 0),
    has_configuracion: Boolean(data?.has_configuracion),
    source: data?.source || "SQL_USUARIO_MENU_FAVORITOS",
    usuario_id: data?.usuario_id != null ? String(data.usuario_id) : null,
  };
}

export async function saveMenuFavoritos(rutas = [], options = {}) {
  const payload = {
    rutas: normalizeFavoriteRoutes(rutas),
  };
  if (Number.isInteger(options?.clientSeq)) {
    payload.client_seq = options.clientSeq;
  }

  const config = {};
  if (options?.signal) {
    config.signal = options.signal;
  }

  const { data } = await api.put("/sistema/menus/favoritos", payload, config);

  return {
    rutas: normalizeFavoriteRoutes(data?.rutas),
    total: Number(data?.total || 0),
    has_configuracion: Boolean(data?.has_configuracion),
    source: data?.source || "SQL_USUARIO_MENU_FAVORITOS",
    usuario_id: data?.usuario_id != null ? String(data.usuario_id) : null,
    client_seq: data?.client_seq ?? options?.clientSeq ?? null,
  };
}

/**
 * Coordinador canónico, determinista y libre de efectos secundarios en updaters de React
 * para carga, aislamiento por usuario, cola serializada en SQL Server, descarte de
 * respuestas obsoletas y recuperación ante fallas temporales de favoritos.
 */
export function createMenuFavoritesCoordinator({
  fetchFn = fetchMenuFavoritos,
  saveFn = saveMenuFavoritos,
  readCacheFn = readCachedMenuFavorites,
  writeCacheFn = writeCachedMenuFavorites,
  onStateChange = () => {},
  maxItems = MAX_MENU_FAVORITES,
} = {}) {
  let disposed = false;
  let userScopeKey = null;
  let defaultRoutes = [];
  let epoch = 0;
  let mutationVersion = 0;
  let saveInFlight = false;
  let queuedTargetRoutes = null;
  let queuedVersion = 0;

  let state = {
    userScopeKey: null,
    routes: [],
    confirmedRoutes: [],
    hasConfiguracion: false,
    loadStatus: "idle", // idle | loading | ready | error
    saveStatus: "idle", // idle | saving | saved | error
    errorMessage: null,
    hasPendingChanges: false,
    lastSavedSeq: 0,
  };

  const emit = (patch) => {
    state = { ...state, ...patch };
    if (!disposed) {
      onStateChange({ ...state });
    }
    return state;
  };

  const getState = () => ({ ...state });

  const load = async () => {
    if (disposed || !userScopeKey) return getState();

    const activeEpoch = epoch;
    const activeScope = userScopeKey;
    const startMutationVersion = mutationVersion;

    emit({
      loadStatus: "loading",
      errorMessage: state.saveStatus === "error" ? state.errorMessage : null,
    });

    try {
      const result = await fetchFn();

      if (disposed || epoch !== activeEpoch || userScopeKey !== activeScope) {
        return getState();
      }

      const sqlRoutes = normalizeFavoriteRoutes(result?.rutas, maxItems);
      const hasConfig = Boolean(result?.has_configuracion) || sqlRoutes.length > 0;
      const authoritativeRoutes = hasConfig
        ? sqlRoutes
        : normalizeFavoriteRoutes(defaultRoutes, maxItems);

      // Si el usuario ya mutó favoritos mientras esta carga estaba en vuelo,
      // descartar la respuesta obsoleta para no sobreescribir el estado más reciente.
      if (mutationVersion > startMutationVersion) {
        emit({
          loadStatus: "ready",
          hasConfiguracion: state.hasConfiguracion || hasConfig,
        });
        return getState();
      }

      if (hasConfig) {
        writeCacheFn(activeScope, authoritativeRoutes);
      }

      emit({
        routes: authoritativeRoutes,
        confirmedRoutes: authoritativeRoutes,
        hasConfiguracion: hasConfig,
        loadStatus: "ready",
        errorMessage: state.saveStatus === "error" ? state.errorMessage : null,
      });
      return getState();
    } catch (error) {
      if (
        disposed ||
        epoch !== activeEpoch ||
        userScopeKey !== activeScope ||
        isAbortError(error)
      ) {
        return getState();
      }

      emit({
        loadStatus: "error",
        errorMessage: extractFavoritesErrorMessage(
          error,
          "No se pudieron cargar los favoritos desde SQL. Intenta nuevamente."
        ),
      });
      return getState();
    }
  };

  const flushQueue = async () => {
    if (disposed || saveInFlight || !userScopeKey || queuedTargetRoutes === null) {
      return getState();
    }

    saveInFlight = true;
    try {
      while (!disposed && queuedTargetRoutes !== null && userScopeKey) {
        const activeEpoch = epoch;
        const activeScope = userScopeKey;
        const targetRoutes = normalizeFavoriteRoutes(queuedTargetRoutes, maxItems);
        const sentVersion = queuedVersion;

        queuedTargetRoutes = null;

        emit({
          saveStatus: "saving",
          errorMessage: null,
          hasPendingChanges: true,
        });

        try {
          const result = await saveFn(targetRoutes, { clientSeq: sentVersion });

          // Descartar respuesta si cambió el usuario o el coordinador se desmontó.
          if (disposed || epoch !== activeEpoch || userScopeKey !== activeScope) {
            return getState();
          }

          // Descartar respuesta obsoleta si entraron nuevos cambios mientras guardaba;
          // el bucle continuará inmediatamente con la versión más reciente.
          if (mutationVersion > sentVersion || queuedTargetRoutes !== null) {
            continue;
          }

          const sqlRoutes = normalizeFavoriteRoutes(result?.rutas, maxItems);
          const effectiveRoutes =
            result?.has_configuracion || sqlRoutes.length > 0 || targetRoutes.length === 0
              ? sqlRoutes
              : targetRoutes;

          writeCacheFn(activeScope, effectiveRoutes);

          emit({
            routes: effectiveRoutes,
            confirmedRoutes: effectiveRoutes,
            hasConfiguracion: true,
            saveStatus: "saved",
            errorMessage: null,
            hasPendingChanges: false,
            lastSavedSeq: sentVersion,
          });
        } catch (error) {
          if (
            disposed ||
            epoch !== activeEpoch ||
            userScopeKey !== activeScope ||
            isAbortError(error)
          ) {
            return getState();
          }

          // Si el usuario ya hizo otro cambio después del intento fallido, continuar con el nuevo.
          if (mutationVersion > sentVersion && queuedTargetRoutes !== null) {
            continue;
          }

          emit({
            saveStatus: "error",
            errorMessage: extractFavoritesErrorMessage(
              error,
              "No se pudieron guardar los favoritos. Puedes reintentar sin perder tus cambios."
            ),
            hasPendingChanges: true,
          });
          return getState();
        }
      }
    } finally {
      saveInFlight = false;
    }

    return getState();
  };

  const setUserScope = (nextScopeKey, options = {}) => {
    const cleanScope = nextScopeKey ? String(nextScopeKey).trim() : null;
    const nextDefaults = normalizeFavoriteRoutes(options?.defaultRoutes, maxItems);
    const scopeChanged = cleanScope !== userScopeKey;

    defaultRoutes = nextDefaults;
    if (!scopeChanged && state.loadStatus !== "idle") {
      return Promise.resolve(getState());
    }

    // Invalidar toda operación en vuelo del usuario anterior.
    epoch += 1;
    mutationVersion = 0;
    queuedTargetRoutes = null;
    queuedVersion = 0;
    userScopeKey = cleanScope;

    if (!cleanScope) {
      emit({
        userScopeKey: null,
        routes: [],
        confirmedRoutes: [],
        hasConfiguracion: false,
        loadStatus: "idle",
        saveStatus: "idle",
        errorMessage: null,
        hasPendingChanges: false,
        lastSavedSeq: 0,
      });
      return Promise.resolve(getState());
    }

    const cached = readCacheFn(cleanScope);
    const initialRoutes = Array.isArray(cached) ? cached : nextDefaults;

    emit({
      userScopeKey: cleanScope,
      routes: initialRoutes,
      confirmedRoutes: initialRoutes,
      hasConfiguracion: Array.isArray(cached),
      loadStatus: "loading",
      saveStatus: "idle",
      errorMessage: null,
      hasPendingChanges: false,
      lastSavedSeq: 0,
    });

    return load();
  };

  const toggle = (targetKey, options = {}) => {
    if (disposed || !userScopeKey) {
      return Promise.resolve(getState());
    }

    const { nextRoutes, changed } = toggleFavoriteRoute(state.routes, targetKey, {
      aliasKeys: options?.aliasKeys || [],
      maxItems,
    });

    if (!changed) {
      return Promise.resolve(getState());
    }

    mutationVersion += 1;
    queuedTargetRoutes = nextRoutes;
    queuedVersion = mutationVersion;

    writeCacheFn(userScopeKey, nextRoutes);

    emit({
      routes: nextRoutes,
      saveStatus: "saving",
      errorMessage: null,
      hasPendingChanges: true,
    });

    return flushQueue();
  };

  const retrySave = () => {
    if (disposed || !userScopeKey || !state.hasPendingChanges) {
      return Promise.resolve(getState());
    }
    mutationVersion += 1;
    queuedTargetRoutes = normalizeFavoriteRoutes(state.routes, maxItems);
    queuedVersion = mutationVersion;
    return flushQueue();
  };

  const discardPendingChanges = () => {
    if (disposed) return getState();
    const restored = normalizeFavoriteRoutes(state.confirmedRoutes, maxItems);
    mutationVersion += 1;
    queuedTargetRoutes = null;
    queuedVersion = mutationVersion;
    if (userScopeKey) {
      writeCacheFn(userScopeKey, restored);
    }
    return emit({
      routes: restored,
      saveStatus: "idle",
      errorMessage: null,
      hasPendingChanges: false,
    });
  };

  const applyExternalRoutes = externalRoutes => {
    if (disposed || !userScopeKey) return getState();
    // No sobrescribir ediciones locales pendientes o en curso en esta pestaña.
    if (saveInFlight || state.hasPendingChanges || queuedTargetRoutes !== null) {
      return getState();
    }
    const normalized = normalizeFavoriteRoutes(externalRoutes, maxItems);
    const sameOrder =
      normalized.length === state.routes.length &&
      normalized.every((route, idx) => route === state.routes[idx]);
    if (sameOrder && state.hasConfiguracion) {
      return getState();
    }
    return emit({
      routes: normalized,
      confirmedRoutes: normalized,
      hasConfiguracion: true,
      loadStatus: "ready",
      errorMessage: null,
    });
  };

  const clearSavedStatus = () => {
    if (disposed || state.saveStatus !== "saved") return getState();
    return emit({ saveStatus: "idle" });
  };

  const dispose = () => {
    disposed = true;
    epoch += 1;
    queuedTargetRoutes = null;
  };

  return {
    getState,
    setUserScope,
    load,
    toggle,
    retrySave,
    discardPendingChanges,
    applyExternalRoutes,
    clearSavedStatus,
    dispose,
  };
}
