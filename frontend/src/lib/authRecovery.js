/**
 * EDARSA HUB - Auth Recovery Pure Error Classifiers (M3 P0 Hardened)
 * ==================================================================
 * Módulo puro y sin efectos secundarios (sin instancias axios, sin BroadcastChannel,
 * sin dependencias circulares) para garantizar coherencia total bajo Webpack HMR,
 * React Fast Refresh y bundles de producción.
 *
 * Reglas de seguridad (fail-closed):
 * - Fallas transitorias (5xx incluyendo Cloudflare 520-530, 408, 429, red/timeout)
 *   NUNCA se interpretan como autenticación revocada ni cierran sesión.
 * - Rechazos explícitos de autenticación (401/403) SÍ se clasifican como revocados.
 */

const TRANSIENT_NON_5XX_STATUSES = new Set([408, 429]);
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
    error.__CANCEL__ === true
  );
}

/**
 * Clasifica fallas transitorias (red/timeout/5xx/Cloudflare 520-530/408/429)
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
    if (status >= 500 && status < 600) {
      return true;
    }
    return TRANSIENT_NON_5XX_STATUSES.has(status);
  }
  if (TRANSIENT_NETWORK_CODES.has(error.code)) {
    return true;
  }
  return !error.response;
}

/**
 * Identifica rechazo real de autenticación (401/403) donde el servidor confirmó
 * que la sesión no es válida, expiró o fue revocada.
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

export function markTransientPreservedError(err) {
  if (err && typeof err === 'object') {
    err.isTransientRecoveryError = true;
    err.authPreserved = true;
  }
  return err;
}

/**
 * Extrae un mensaje legible seguro (string) desde respuestas FastAPI/Cloudflare/Axios
 * evitando pasar objetos o arreglos a toasts o componentes React.
 */
export function extractAuthErrorMessage(error, fallback = 'Error al iniciar sesión') {
  if (!error) return fallback;
  const detail = error.response?.data?.detail;
  if (typeof detail === 'string' && detail.trim()) {
    return detail.trim();
  }
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    if (typeof detail.message === 'string' && detail.message.trim()) {
      return detail.message.trim();
    }
  }
  if (Array.isArray(detail) && detail.length > 0) {
    const firstMsg = detail[0]?.msg || detail[0]?.message;
    if (typeof firstMsg === 'string' && firstMsg.trim()) {
      return firstMsg.trim();
    }
  }
  if (isTransientError(error)) {
    return 'Servicio temporalmente no disponible. Intenta nuevamente en unos segundos.';
  }
  return fallback;
}
