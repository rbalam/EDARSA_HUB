import { useCallback, useEffect, useRef, useState } from "react";
import { fetchAccessContext, selectAccessUnit } from "../services/accessContextService";
import { isTransientError } from "../lib/authRecovery";

export function useAccessContext() {
  const [context, setContext] = useState(null);
  const [loading, setLoading] = useState(true);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState(null);
  const lastUnitRef = useRef(null);
  const errorRef = useRef(null);
  const contextRef = useRef(null);
  errorRef.current = error;
  contextRef.current = context;

  const loadContext = useCallback(async (unidadNegocioId = null) => {
    lastUnitRef.current = unidadNegocioId;
    setLoading(true);
    setError(null);
    try {
      const data = await fetchAccessContext(unidadNegocioId);
      setContext(data);

      if (data?.unidad_activa) {
        try {
          sessionStorage.setItem("edarsahub_unidad_activa", data.unidad_activa);
          localStorage.setItem("edarsahub_unidad_activa", data.unidad_activa);
        } catch (e) {}
      }
    } catch (err) {
      setError(err);
      // Fail-closed ante rechazo real de autenticación; ante error transitorio preservar contexto válido previo
      if (!isTransientError(err)) {
        setContext(null);
      }
    } finally {
      setLoaded(true);
      setLoading(false);
    }
  }, []);

  const changeUnit = useCallback(async (unidadNegocioId) => {
    lastUnitRef.current = unidadNegocioId;
    setLoading(true);
    setError(null);
    try {
      const data = await selectAccessUnit(unidadNegocioId);
      setContext(data);

      if (data?.unidad_activa) {
        try {
          sessionStorage.setItem("edarsahub_unidad_activa", data.unidad_activa);
          localStorage.setItem("edarsahub_unidad_activa", data.unidad_activa);
        } catch (e) {}
      }
    } catch (err) {
      setError(err);
      if (!isTransientError(err)) {
        setContext(null);
      }
    } finally {
      setLoaded(true);
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let unidadGuardada = null;
    try {
      unidadGuardada =
        sessionStorage.getItem("edarsahub_unidad_activa") ||
        localStorage.getItem("edarsahub_unidad_activa");
    } catch (e) {}
    loadContext(unidadGuardada || null);
  }, [loadContext]);

  useEffect(() => {
    if (typeof window === "undefined") {
      return undefined;
    }
    const handleReconnect = () => {
      if (errorRef.current || !contextRef.current) {
        loadContext(lastUnitRef.current || null);
      }
    };
    window.addEventListener("online", handleReconnect);
    window.addEventListener("edarsa:session-resumed", handleReconnect);
    return () => {
      window.removeEventListener("online", handleReconnect);
      window.removeEventListener("edarsa:session-resumed", handleReconnect);
    };
  }, [loadContext]);

  return {
    context,
    loading,
    loaded,
    error,
    reloadContext: loadContext,
    changeUnit,
  };
}
