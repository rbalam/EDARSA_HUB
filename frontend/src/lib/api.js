/**
 * EDARSA HUB - API Client
 * =======================
 * Cliente axios centralizado para todas las llamadas API.
 * 
 * FASE AUTH-SECURITY-01:
 * - withCredentials: true para enviar cookies httpOnly automáticamente
 * - Fallback: token en memoria/sessionStorage + Authorization header (para CORS restrictivo)
 * - FASE TAB-FIX: Token en sessionStorage para persistir entre pestañas
 */

import axios from 'axios';
import { clearSession } from '../services/authStorage';

const normalizeApiBaseUrl = (rawUrl) => {
  const baseUrl = String(rawUrl || '').trim().replace(/[/]+$/, '');
  if (!baseUrl) {
    return '/api';
  }
  return baseUrl.endsWith('/api') ? baseUrl : baseUrl + '/api';
};

const API_URL = normalizeApiBaseUrl(process.env.REACT_APP_BACKEND_URL);

// Token key en sessionStorage
const TOKEN_STORAGE_KEY = 'edarsa_memory_token';

// Token en memoria como fallback adicional
let memoryToken = null;

// Fallback restringido a Preview/Emergent.
// sessionStorage no se comparte entre ventanas; localStorage sí.
// No usar como mecanismo primario en producción.
const shouldUsePreviewTokenFallback = () => {
  try {
    const host = window.location.hostname || "";
    return host.includes("preview.emergentagent.com") || host.includes("emergentagent.com");
  } catch (e) {
    return false;
  }
};

/**
 * Obtener token (sessionStorage primero, luego memoria)
 */
export const getToken = () => {
  // Primero intentar sessionStorage (persiste entre pestañas)
  try {
    const storedToken = sessionStorage.getItem(TOKEN_STORAGE_KEY);
    if (storedToken) {
      return storedToken;
    }
  } catch (e) {
    // sessionStorage no disponible
  }

  try {
    if (shouldUsePreviewTokenFallback()) {
      const storedPreviewToken = localStorage.getItem(TOKEN_STORAGE_KEY);
      if (storedPreviewToken) {
        return storedPreviewToken;
      }
    }
  } catch (e) {
    // localStorage no disponible
  }

  // Fallback a memoria
  return memoryToken;
};

/**
 * Setear token en memoria Y sessionStorage (usado por AuthContext después del login)
 * FASE TAB-FIX: Ahora también guarda en sessionStorage para nueva pestaña
 */
export const setMemoryToken = (token) => {
  memoryToken = token;
  try {
    if (token) {
      sessionStorage.setItem(TOKEN_STORAGE_KEY, token);
    } else {
      sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    }
  } catch (e) {
    // sessionStorage no disponible
  }

  try {
    if (shouldUsePreviewTokenFallback()) {
      if (token) {
        localStorage.setItem(TOKEN_STORAGE_KEY, token);
      } else {
        localStorage.removeItem(TOKEN_STORAGE_KEY);
      }
    }
  } catch (e) {
    // localStorage no disponible
  }
};

/**
 * Limpiar token de memoria y sessionStorage (usado por logout)
 */
export const clearMemoryToken = () => {
  memoryToken = null;
  try {
    sessionStorage.removeItem(TOKEN_STORAGE_KEY);
  } catch (e) {
    // sessionStorage no disponible
  }

  try {
    localStorage.removeItem(TOKEN_STORAGE_KEY);
  } catch (e) {
    // localStorage no disponible
  }
};

const api = axios.create({
  baseURL: API_URL,
  timeout: 15000, // Aumentamos a 15 segundos para dar margen a consultas pesadas
  headers: {
    'Content-Type': 'application/json',
    'X-Requested-With': 'XMLHttpRequest'
  },
  // FASE AUTH-SECURITY-01: Enviar cookies httpOnly en todas las requests
  withCredentials: true,
});

// Request interceptor - Agrega Authorization header si hay token
/** Keep authorization mandatory; allow slow permission reads only on Servidores. */
export function applyServerPermissionTimeout(request, defaultMs, pathname) {
  if (!/^\/servidores\/?$/.test(pathname) ||
      request.method?.toLowerCase() !== 'get') return request;

  const path = (request.url || '').split(/[?#]/, 1)[0];
  if (!/^\/?(?:api\/)?auth\/(?:effective-permissions|menu-permissions)\/?$/.test(path)) {
    return request;
  }

  const maxWaitMs = 30_000;
  if (Number.isFinite(defaultMs) && defaultMs > 0 &&
      defaultMs < maxWaitMs && request.timeout === defaultMs) {
    request.timeout = Math.min(defaultMs * 2, maxWaitMs);
  }
  return request;
}

api.interceptors.request.use((request) => applyServerPermissionTimeout(
  request, api.defaults.timeout, typeof window === 'undefined' ? '' : window.location.pathname
));

api.interceptors.request.use(
  (config) => {
    // Obtener token (sessionStorage o memoria)
    const token = getToken();
    if (token) {
      config.headers.Authorization = `Bearer ${token}`;
    }
    return config;
  },
  (error) => {
    return Promise.reject(error);
  }
);

// AUTH-REFRESH: Coordinación de refresco entre pestañas.
// Web Locks asegura que SOLO una pestaña del mismo origen refresque a la vez;
// BroadcastChannel propaga el token nuevo a las demás pestañas (sessionStorage
// no se comparte entre pestañas). Esto elimina la carrera multi-pestaña que
// disparaba falsos "replay" y cerraba la sesión.
let authChannel = null;
try {
  if (typeof BroadcastChannel !== 'undefined') {
    authChannel = new BroadcastChannel('edarsa-auth');
    authChannel.onmessage = (ev) => {
      const data = (ev && ev.data) || {};
      if (data.type === 'token' && data.token) {
        // Actualizar token local sin re-emitir (evita bucles de broadcast).
        memoryToken = data.token;
        try { sessionStorage.setItem(TOKEN_STORAGE_KEY, data.token); } catch (e) {}
      } else if (data.type === 'logout') {
        clearMemoryToken();
        // Notificar a la app (AuthContext) para limpiar estado y redirigir.
        try { window.dispatchEvent(new CustomEvent('edarsa:remote-logout')); } catch (e) {}
      }
    };
  }
} catch (e) {
  authChannel = null;
}

const broadcastToken = (token) => {
  try { if (authChannel && token) authChannel.postMessage({ type: 'token', token }); } catch (e) {}
};
const broadcastLogout = () => {
  try { if (authChannel) authChannel.postMessage({ type: 'logout' }); } catch (e) {}
};

// Exponer para que AuthContext propague el cierre de sesión a las demás pestañas.
export const broadcastLogoutAllTabs = () => broadcastLogout();

// Single-flight dentro de la pestaña.
let inflightRefresh = null;

const doRefresh = async () => {
  // withCredentials envía la cookie httpOnly del refresh token (7 días).
  const resp = await axios.post(
    `${API_URL}/auth/refresh`,
    {},
    { withCredentials: true, headers: { 'X-Requested-With': 'XMLHttpRequest' } }
  );
  const t = resp.data?.token;
  if (t) {
    setMemoryToken(t);
    broadcastToken(t);
  }
  return t || null;
};

const refreshOnce = async (tokenAtFailure) => {
  // Si otra pestaña/otra request ya renovó el token, reutilizarlo sin re-llamar.
  const current = getToken();
  if (current && tokenAtFailure && current !== tokenAtFailure) {
    return current;
  }
  return await doRefresh();
};

const coordinatedRefresh = async (tokenAtFailure) => {
  if (inflightRefresh) {
    return inflightRefresh;
  }
  const run = async () => {
    if (navigator.locks && typeof navigator.locks.request === 'function') {
      // Candado compartido entre pestañas del mismo origen.
      return await navigator.locks.request('edarsa-auth-refresh', async () => refreshOnce(tokenAtFailure));
    }
    return await refreshOnce(tokenAtFailure);
  };
  inflightRefresh = run().finally(() => { inflightRefresh = null; });
  return inflightRefresh;
};

const redirectToLoginIfNeeded = () => {
  const currentPath = window.location.pathname;
  const isInteligenciaPortal = currentPath.startsWith('/inteligencia-comercial');
  const isPortalProveedores = currentPath.startsWith('/portal');
  const isLoginPage = currentPath.startsWith('/login');
  const isAuthFlowPage = currentPath.startsWith('/forgot-password') ||
                         currentPath.startsWith('/reset-password');
  if (!isInteligenciaPortal && !isPortalProveedores && !isLoginPage && !isAuthFlowPage) {
    window.location.href = '/login';
  }
};

const TRANSIENT_HTTP_STATUSES = new Set([408, 429, 500, 502, 503, 504]);
const TRANSIENT_NETWORK_CODES = new Set([
  'ECONNABORTED',
  'ERR_NETWORK',
  'ETIMEDOUT',
  'ECONNRESET',
  'ENETUNREACH',
  'EHOSTUNREACH',
]);

export function isCanceledRequestError(error) {
  if (!error) return false;
  return (
    error.code === 'ERR_CANCELED' ||
    error.name === 'CanceledError' ||
    error.name === 'AbortError' ||
    (typeof axios.isCancel === 'function' && axios.isCancel(error))
  );
}

/**
 * M3 Recuperación automática: clasifica fallas transitorias (red/timeout/5xx/429)
 * que NUNCA deben interpretarse como autenticación revocada ni cerrar sesión.
 */
export function isTransientError(error) {
  if (!error || isCanceledRequestError(error)) {
    return false;
  }
  if (error.isTransientRecoveryError === true) {
    return true;
  }
  const status = error.response?.status;
  if (typeof status === 'number') {
    return TRANSIENT_HTTP_STATUSES.has(status);
  }
  // Sin respuesta HTTP (pérdida de red, timeout, backend reiniciando, CORS de gateway 502/503)
  if (TRANSIENT_NETWORK_CODES.has(error.code)) {
    return true;
  }
  return !error.response;
}

/**
 * M3 Recuperación automática: identifica rechazo real de autenticación (401/403)
 * donde el servidor confirmó que la sesión no es válida o fue revocada.
 */
export function isAuthRevokedError(error) {
  if (!error || isCanceledRequestError(error)) {
    return false;
  }
  if (error.authPreserved === true || error.isTransientRecoveryError === true) {
    return false;
  }
  const status = error.response?.status;
  return status === 401 || status === 403;
}

export function classifyAuthRecoveryOutcome(error) {
  if (isTransientError(error)) return 'TRANSIENT';
  if (isAuthRevokedError(error)) return 'AUTH_REVOKED';
  return 'OTHER';
}

const markTransientPreservedError = (err) => {
  if (err && typeof err === 'object') {
    err.isTransientRecoveryError = true;
    err.authPreserved = true;
  }
  return err;
};

// Response interceptor for error handling
api.interceptors.response.use(
  (response) => response,
  async (error) => {
    const originalRequest = error.config || {};
    const status = error.response?.status;
    const url = originalRequest.url || '';

    // Los propios endpoints de auth NO deben intentar refrescarse (evita bucles).
    const isAuthEndpoint = url.includes('/auth/login') ||
                           url.includes('/auth/refresh') ||
                           url.includes('/auth/logout') ||
                           url.includes('/auth/logout-all');

    // M3: Mantener la sesión ante fallas transitorias (500/502/503/504/429/red/timeout),
    // propagando siempre el error real (fail-closed: nunca fabricar respuestas vacías).
    if (isTransientError(error)) {
      console.warn(
        `[API] Fallo transitorio de backend/red (${status || error.code || 'NETWORK'}), manteniendo sesión y propagando error...`
      );
      return Promise.reject(markTransientPreservedError(error));
    }

    if (status === 401 && !isAuthEndpoint && !originalRequest._retry) {
      originalRequest._retry = true;

      const authHeader =
        (originalRequest.headers &&
          originalRequest.headers.Authorization) ||
        '';

      const tokenAtFailure =
        authHeader.startsWith('Bearer ')
          ? authHeader.slice(7)
          : null;

      const currentToken = getToken();

      // La solicitud pudo salir antes de que terminara un login o refresh.
      // Si ahora existe un token distinto, reintentar con la sesión vigente
      // y no permitir que una respuesta 401 obsoleta la elimine.
      if (
        currentToken &&
        currentToken !== tokenAtFailure
      ) {
        originalRequest.headers =
          originalRequest.headers || {};

        originalRequest.headers.Authorization =
          `Bearer ${currentToken}`;

        return api(originalRequest);
      }

      let refreshFailureError = null;
      try {
        const newToken =
          await coordinatedRefresh(tokenAtFailure);

        if (newToken) {
          originalRequest.headers =
            originalRequest.headers || {};

          originalRequest.headers.Authorization =
            `Bearer ${newToken}`;

          return api(originalRequest);
        }
      } catch (refreshErr) {
        // El refresh falló. Clasificar causa antes de decidir si revocar sesión.
        refreshFailureError = refreshErr;
      }

      const tokenAfterRefreshFailure = getToken();

      if (
        tokenAfterRefreshFailure &&
        tokenAfterRefreshFailure !== tokenAtFailure
      ) {
        originalRequest.headers =
          originalRequest.headers || {};

        originalRequest.headers.Authorization =
          `Bearer ${tokenAfterRefreshFailure}`;

        return api(originalRequest);
      }

      // M3 FAIL-CLOSED + ZERO FALSE LOGOUTS:
      // Si /auth/refresh falló por causa transitoria (502/503/504/500/red/timeout),
      // rechazar la operación (fail-closed) SIN limpiar sesión ni cerrar otras pestañas.
      if (refreshFailureError && isTransientError(refreshFailureError)) {
        console.warn(
          '[API] Refresh falló por error transitorio; preservando sesión y rechazando operación (fail-closed).'
        );
        return Promise.reject(markTransientPreservedError(refreshFailureError));
      }

      // Solo cerrar cuando /auth/refresh confirmó rechazo de autenticación (401/403)
      // o no devolvió token para la sesión vigente.
      clearMemoryToken();
      broadcastLogout();
      clearSession();
      redirectToLoginIfNeeded();
      return Promise.reject(refreshFailureError || error);
    }

    if (status === 401 && !url.includes('/auth/login') && error?.authPreserved !== true) {
      // 401 confirmado en /auth/refresh, /auth/logout o tras retry fallido -> limpiar y redirigir.
      clearMemoryToken();
      clearSession();
      redirectToLoginIfNeeded();
    }

    return Promise.reject(error);
  }
);

export default api;
