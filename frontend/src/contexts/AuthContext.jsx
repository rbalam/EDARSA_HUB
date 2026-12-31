/**
 * EDARSA HUB - AuthContext
 * ========================
 * Contexto centralizado para manejo de autenticación.
 * 
 * FASE AUTH-SECURITY-01:
 * - Intenta usar cookies httpOnly como método primario
 * - Fallback: token en memoria + header Authorization (para entornos donde CORS bloquea cookies)
 * - El token NUNCA se guarda en localStorage/sessionStorage (seguridad XSS)
 * - Solo se cachea 'user' para UI mientras se verifica con servidor
 * 
 * P0-CACHE-PREVIEW:
 * - En modo preview, limpia cachés automáticamente al iniciar
 * - Evita estados corruptos de filtros, unidades, servidores
 * 
 * Uso:
 *   import { useAuth } from '@/contexts/AuthContext';
 *   const { user, login, logout, isAuthenticated } = useAuth();
 */

import React, { createContext, useContext, useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { getSessionUser, setSessionUser, clearSession } from '../services/authStorage';
import api, {
  setMemoryToken,
  clearMemoryToken,
  broadcastLogoutAllTabs,
} from '../lib/api';
import { isTransientError } from '../lib/authRecovery';
import { hasMinimumRole, isAdminRole } from '../lib/roleUtils';
import { isPreviewMode, clearPreviewFrontendCache, clearCacheOnLogout, clearPreviewBackendCache } from '../lib/previewCacheUtils';

// Crear el contexto
const AuthContext = createContext(null);

/**
 * AuthProvider - Componente que envuelve la app y provee el contexto de auth
 */
export function AuthProvider({ children }) {
  // Estado del usuario (cache para UI)
  const [user, setUser] = useState(() => getSessionUser());
  const [loading, setLoading] = useState(true);
  const [authError, setAuthError] = useState(null);
  const [sessionDegraded, setSessionDegraded] = useState(false);
  const cacheResetDone = useRef(false);
  const verifyInFlightRef = useRef(null);
  const lastVerifiedAtRef = useRef(0);
  const sessionDegradedRef = useRef(false);
  sessionDegradedRef.current = sessionDegraded;

  /**
   * P0-CACHE-PREVIEW: Limpiar cachés al montar en modo preview
   */
  useEffect(() => {
    const initPreviewCache = async () => {
      if (isPreviewMode() && !cacheResetDone.current) {
        console.log('[PREVIEW_CACHE_RESET] Initializing cache cleanup on app mount...');
        const result = await clearPreviewFrontendCache({ force: false });
        console.log('[PREVIEW_CACHE_RESET] Initial cleanup result:', result);
        cacheResetDone.current = true;
      }
    };
    
    initPreviewCache();
  }, []);

  /**
   * Verificar sesión contra el servidor (/api/auth/me)
   * FASE AUTH-SECURITY-01: Verificar con /api/auth/me (lee cookie httpOnly)
   * FASE FILTRO-FIX: También setea token en memoria para CORS fallback
   * M3 RECUPERACIÓN AUTOMÁTICA:
   * - Ante falla transitoria (502/503/504/red/timeout) y usuario previamente cacheado,
   *   preserva la sesión sin expulsar al usuario (backend sigue fail-closed en cada request)
   *   y permite recuperación automática al restablecerse la conectividad.
   * - Ante rechazo real de autenticación (401/403) o ausencia de usuario cacheado,
   *   limpia estado inmediatamente (fail-closed).
   */
  const verifySession = useCallback(async ({ reason = 'initial' } = {}) => {
    if (verifyInFlightRef.current) {
      return verifyInFlightRef.current;
    }
    const wasDegraded = sessionDegradedRef.current;
    const run = (async () => {
      try {
        // Intentar obtener usuario desde el servidor (usa cookie httpOnly)
        const response = await api.get('/auth/me');
        const serverUser = response.data;

        // Actualizar cache y estado
        setSessionUser(serverUser);
        setUser(serverUser);
        setAuthError(null);
        setSessionDegraded(false);
        lastVerifiedAtRef.current = Date.now();

        // FASE FILTRO-FIX: Si el servidor retorna un token, setearlo en memoria
        // Esto permite que las llamadas API funcionen sin cookies (CORS fallback)
        if (serverUser.token) {
          setMemoryToken(serverUser.token);
        }

        // P0-CACHE-PREVIEW: Limpiar caché del backend si es admin en preview
        if (isPreviewMode() && isAdminRole(serverUser)) {
          try {
            await clearPreviewBackendCache(api);
          } catch (e) {
            // No es crítico si falla
            console.debug('[PREVIEW_CACHE_RESET] Backend cache clear skipped:', e.message);
          }
        }

        if (typeof window !== 'undefined' && (wasDegraded || reason !== 'initial')) {
          try {
            window.dispatchEvent(
              new CustomEvent('edarsa:session-resumed', {
                detail: { reason, recoveredFromDegraded: wasDegraded },
              })
            );
          } catch (e) {}
        }
        return { verified: true, transient: false, user: serverUser };
      } catch (error) {
        const cachedUser = getSessionUser();
        const transientFailure =
          typeof isTransientError === 'function'
            ? isTransientError(error)
            : Boolean(error?.isTransientRecoveryError);
        if (transientFailure && cachedUser) {
          // Error temporal de red/backend: no cerrar sesión innecesariamente.
          console.warn('[AuthContext] Falla transitoria verificando /auth/me; preservando sesión cacheada para recuperación.');
          setUser(cachedUser);
          setSessionDegraded(true);
          setAuthError('Conexión temporalmente interrumpida. Reintentando verificación de sesión...');
          return { verified: false, transient: true, user: cachedUser };
        }

        // Sesión revocada/expirada (401/403) o sin sesión previa: limpiar fail-closed.
        clearMemoryToken();
        clearSession();
        setUser(null);
        setSessionDegraded(false);
        setAuthError(null);
        return { verified: false, transient: false, user: null };
      } finally {
        setLoading(false);
        verifyInFlightRef.current = null;
      }
    })();
    verifyInFlightRef.current = run;
    return run;
  }, []);

  useEffect(() => {
    verifySession({ reason: 'initial' });
  }, [verifySession]);

  // M3 + P0 Móvil: Recuperación automática al reconectar o reanudar desde segundo plano / bfcache
  useEffect(() => {
    if (typeof window === 'undefined' || typeof document === 'undefined') {
      return undefined;
    }
    const MOBILE_RESUME_REVERIFY_COOLDOWN_MS = 30000;
    const triggerResumeVerify = (reason, force = false) => {
      if (!getSessionUser()) {
        return;
      }
      const elapsed = Date.now() - lastVerifiedAtRef.current;
      if (force || sessionDegradedRef.current || elapsed >= MOBILE_RESUME_REVERIFY_COOLDOWN_MS) {
        verifySession({ reason });
      }
    };
    const handleOffline = () => {
      if (getSessionUser()) {
        setSessionDegraded(true);
      }
    };
    const handleOnline = () => {
      triggerResumeVerify('online', true);
    };
    const handleVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        triggerResumeVerify('visibilitychange', false);
      }
    };
    const handlePageShow = (event) => {
      if (event?.persisted) {
        triggerResumeVerify('pageshow', true);
      }
    };
    window.addEventListener('offline', handleOffline);
    window.addEventListener('online', handleOnline);
    document.addEventListener('visibilitychange', handleVisibilityChange);
    window.addEventListener('pageshow', handlePageShow);
    return () => {
      window.removeEventListener('offline', handleOffline);
      window.removeEventListener('online', handleOnline);
      document.removeEventListener('visibilitychange', handleVisibilityChange);
      window.removeEventListener('pageshow', handlePageShow);
    };
  }, [verifySession]);

  // Sincronizar cierre de sesión legítimo propagado desde otra pestaña (never triggered on transient errors)
  useEffect(() => {
    if (typeof window === 'undefined') {
      return undefined;
    }
    const handleRemoteLogout = () => {
      clearMemoryToken();
      clearSession();
      setUser(null);
      setSessionDegraded(false);
      setAuthError(null);
    };
    window.addEventListener('edarsa:remote-logout', handleRemoteLogout);
    return () => {
      window.removeEventListener('edarsa:remote-logout', handleRemoteLogout);
    };
  }, []);

  /**
   * Login - Envía credenciales y maneja tanto cookie como token en memoria
   * FASE AUTH-SECURITY-01: Cookie httpOnly como primario, memoria como fallback
   */
  const login = useCallback(async (email, password) => {
    try {
      // El servidor setea la cookie httpOnly en la respuesta
      // También retorna el token para fallback cuando CORS bloquea cookies
      const response = await api.post('/auth/login', { email, password });
      const userData = response.data.user;
      const token = response.data.token;
      
      // Guardar token en memoria (NO en storage) como fallback para CORS
      if (token) {
        setMemoryToken(token);
      }
      
      // Cachear user para UI (no el token)
      setSessionUser(userData);
      setUser(userData);
      
      return { success: true, user: userData };
    } catch (error) {
      throw error;
    }
  }, []);

  /**
   * Login legacy - Para compatibilidad con Login.js actual
   * Recibe token y user directamente
   * P0-CACHE-PREVIEW: Limpia cachés antes de cargar datos frescos
   */
  const loginWithData = useCallback(async (token, userData) => {
    // P0-CACHE-PREVIEW: Limpiar cachés antes de login para estado limpio
    if (isPreviewMode()) {
      await clearPreviewFrontendCache({ force: true });
    }
    
    // Guardar token en memoria como fallback para CORS
    if (token) {
      setMemoryToken(token);
    }
    // Cachear user para UI
    setSessionUser(userData);
    setUser(userData);
    
    // P0-CACHE-PREVIEW: Intentar limpiar caché del backend
    if (isPreviewMode() && isAdminRole(userData)) {
      try {
        await clearPreviewBackendCache(api);
      } catch (e) {
        console.debug('[PREVIEW_CACHE_RESET] Backend cache clear on login skipped:', e.message);
      }
    }
  }, []);

  /**
   * Logout - Limpia sesión llamando al backend
   * FASE AUTH-SECURITY-01: El backend elimina la cookie httpOnly
   * P0-CACHE-PREVIEW: Limpia cachés en modo preview
   */
  const logout = useCallback(async () => {
    try {
      // P0-CACHE-PREVIEW: Limpiar cachés antes de logout
      if (isPreviewMode()) {
        clearCacheOnLogout();
      }
      
      // Llamar al backend para eliminar la cookie httpOnly
      await api.post('/auth/logout');
    } catch (error) {
      // Ignorar errores de logout (ej: ya no hay sesión)
      console.debug('Logout request failed, clearing local state anyway');
    } finally {
      // Siempre limpiar estado local Y token en memoria y propagar a otras pestañas
      clearMemoryToken();
      if (typeof broadcastLogoutAllTabs === 'function') {
        broadcastLogoutAllTabs();
      }
      clearSession();
      setUser(null);
      setSessionDegraded(false);
      setAuthError(null);
    }
  }, []);

  /**
   * Actualizar usuario (ej: después de editar perfil)
   */
  const updateUser = useCallback((updatedUser) => {
    setSessionUser(updatedUser);
    setUser(updatedUser);
  }, []);

  /**
   * Verificar si está autenticado
   * NOTA: Esto solo verifica si hay user cacheado
   * La autenticación real la verifica el servidor con la cookie
   */
  const isAuthenticated = useMemo(() => !!user, [user]);

  /**
   * Verificar roles
   */
  const hasRole = useCallback((requiredRole) => {
    return hasMinimumRole(user, requiredRole);
  }, [user]);

  /**
   * Verificar si es admin
   */
  const isAdmin = useMemo(() => {
    return isAdminRole(user);
  }, [user]);

  // Valor del contexto
  const value = useMemo(() => ({
    // Estado
    user,
    loading,
    isAuthenticated,
    isAdmin,
    authError,
    sessionDegraded,
    
    // Acciones
    login: loginWithData,  // Para compatibilidad con Login.js actual
    loginAsync: login,     // Nuevo método async
    logout,
    updateUser,
    hasRole,
    retryVerifySession: verifySession,
    // FASE AUTH-SECURITY-01 / FASE 4.2: Funciones deprecated eliminadas
    // token, getToken, authHeaders, getAuthHeaders ya no existen
  }), [user, loading, isAuthenticated, isAdmin, authError, sessionDegraded, loginWithData, login, logout, updateUser, hasRole, verifySession]);

  return (
    <AuthContext.Provider value={value}>
      {children}
    </AuthContext.Provider>
  );
}

/**
 * useAuth - Hook para acceder al contexto de auth
 * 
 * Uso:
 *   const { user, login, logout } = useAuth();
 */
export function useAuth() {
  const context = useContext(AuthContext);
  
  if (!context) {
    throw new Error('useAuth debe usarse dentro de un AuthProvider');
  }
  
  return context;
}

/**
 * withAuth - HOC para componentes de clase (legacy)
 */
export function withAuth(Component) {
  return function AuthenticatedComponent(props) {
    const auth = useAuth();
    return <Component {...props} auth={auth} />;
  };
}

// Export default para compatibilidad
export default AuthContext;
