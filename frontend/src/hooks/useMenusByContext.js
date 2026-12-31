import { useCallback, useEffect, useRef, useState } from "react";
import { fetchMenusUsuario } from "../services/menuContextService";
import { isTransientError } from "../lib/authRecovery";

/**
 * Carga los módulos del menú según la unidad de negocio activa.
 * Recarga automáticamente cuando cambia `unidadNegocioId`, preserva menús válidos
 * del mismo contexto ante fallas transitorias (fail-closed en 401/403) y se
 * recupera automáticamente tras reconexión o reanudación móvil.
 */
export function useMenusByContext(unidadNegocioId, enabled = true) {
  const [menus, setMenus] = useState([]);
  const [loading, setLoading] = useState(Boolean(enabled));
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState(null);
  const lastLoadedScopeRef = useRef(null);
  const errorRef = useRef(null);
  const menusRef = useRef([]);
  errorRef.current = error;
  menusRef.current = menus;

  const scopeKey = String(unidadNegocioId || "__default__");

  const loadMenus = useCallback(async () => {
    if (!enabled) {
      setLoading(false);
      return;
    }

    setLoading(true);
    setError(null);
    try {
      const data = await fetchMenusUsuario(unidadNegocioId || null);
      const nextMenus = Array.isArray(data) ? data : [];
      setMenus(nextMenus);
      lastLoadedScopeRef.current = scopeKey;
    } catch (err) {
      setError(err);
      // Ante fallo transitorio de red/5xx preservar menús previamente autorizados para el mismo contexto;
      // ante rechazo real de auth/RBAC o contexto distinto, fallar cerrado limpiando menús.
      const sameScope = lastLoadedScopeRef.current === scopeKey;
      if (!isTransientError(err) || !sameScope) {
        setMenus([]);
      }
    } finally {
      setLoaded(true);
      setLoading(false);
    }
  }, [unidadNegocioId, enabled, scopeKey]);

  useEffect(() => {
    if (!enabled) {
      setMenus([]);
      setLoaded(false);
      setLoading(false);
      setError(null);
      lastLoadedScopeRef.current = null;
      return;
    }
    loadMenus();
  }, [enabled, loadMenus]);

  useEffect(() => {
    if (!enabled || typeof window === "undefined") {
      return undefined;
    }
    const handleReconnect = () => {
      if (errorRef.current || menusRef.current.length === 0) {
        loadMenus();
      }
    };
    window.addEventListener("online", handleReconnect);
    window.addEventListener("edarsa:session-resumed", handleReconnect);
    return () => {
      window.removeEventListener("online", handleReconnect);
      window.removeEventListener("edarsa:session-resumed", handleReconnect);
    };
  }, [enabled, loadMenus]);

  return {
    menus,
    loading,
    loaded,
    error,
    reloadMenus: loadMenus,
  };
}
