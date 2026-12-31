import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  MAX_MENU_FAVORITES,
  createMenuFavoritesCoordinator,
  getFavoritesStorageKey,
  resolveFavoriteUserScopeKey,
} from "../services/menuContextService";

const INITIAL_FAVORITES_STATE = Object.freeze({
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

/**
 * Hook canónico compartido para favoritos de navegación.
 * Reutilizado por EnterpriseNavigationMenu y EnterpriseSidebarMenu sin duplicar lógica,
 * sin efectos secundarios dentro de updaters de React y con aislamiento estricto por usuario.
 */
export function useMenuFavorites({
  user = null,
  defaultRoutes = [],
  maxItems = MAX_MENU_FAVORITES,
  savedIndicatorMs = 2200,
} = {}) {
  const userScopeKey = useMemo(
    () => resolveFavoriteUserScopeKey(user),
    [user]
  );

  const defaultRoutesKey = useMemo(
    () => JSON.stringify(Array.isArray(defaultRoutes) ? defaultRoutes : []),
    [defaultRoutes]
  );

  const stableDefaults = useMemo(
    () => JSON.parse(defaultRoutesKey),
    [defaultRoutesKey]
  );

  const [syncState, setSyncState] = useState(INITIAL_FAVORITES_STATE);
  const coordinatorRef = useRef(null);

  if (!coordinatorRef.current) {
    coordinatorRef.current = createMenuFavoritesCoordinator({
      maxItems,
      onStateChange: nextSnapshot => {
        setSyncState(nextSnapshot);
      },
    });
  }

  useEffect(() => {
    const coordinator = coordinatorRef.current;
    return () => {
      coordinator?.dispose();
    };
  }, []);

  useEffect(() => {
    coordinatorRef.current?.setUserScope(userScopeKey, {
      defaultRoutes: stableDefaults,
    });
  }, [userScopeKey, stableDefaults]);

  // Sincronización multi-pestaña estrictamente aislada por usuario (storage event).
  useEffect(() => {
    if (!userScopeKey || typeof window === "undefined") {
      return undefined;
    }

    const expectedKey = getFavoritesStorageKey(userScopeKey);
    if (!expectedKey) {
      return undefined;
    }

    const handleStorage = event => {
      if (!event || event.key !== expectedKey || typeof event.newValue !== "string") {
        return;
      }
      try {
        const parsed = JSON.parse(event.newValue);
        if (Array.isArray(parsed)) {
          coordinatorRef.current?.applyExternalRoutes(parsed);
        }
      } catch {
        // Ignorar payloads malformados; SQL conserva la fuente canónica.
      }
    };

    window.addEventListener("storage", handleStorage);
    return () => {
      window.removeEventListener("storage", handleStorage);
    };
  }, [userScopeKey]);

  useEffect(() => {
    if (syncState.saveStatus !== "saved" || savedIndicatorMs <= 0) {
      return undefined;
    }

    const timerId = setTimeout(() => {
      coordinatorRef.current?.clearSavedStatus();
    }, savedIndicatorMs);

    return () => {
      clearTimeout(timerId);
    };
  }, [syncState.saveStatus, syncState.lastSavedSeq, savedIndicatorMs]);

  const toggleFavorite = useCallback((targetKey, options = {}) => {
    return coordinatorRef.current?.toggle(targetKey, options);
  }, []);

  const retrySave = useCallback(() => {
    return coordinatorRef.current?.retrySave();
  }, []);

  const discardPendingChanges = useCallback(() => {
    return coordinatorRef.current?.discardPendingChanges();
  }, []);

  const reloadFavorites = useCallback(() => {
    return coordinatorRef.current?.load();
  }, []);

  return {
    favoriteRoutes: syncState.routes,
    confirmedFavoriteRoutes: syncState.confirmedRoutes,
    userScopeKey: syncState.userScopeKey,
    loadStatus: syncState.loadStatus,
    saveStatus: syncState.saveStatus,
    errorMessage: syncState.errorMessage,
    isSaving: syncState.saveStatus === "saving",
    hasPendingChanges: syncState.hasPendingChanges,
    toggleFavorite,
    retrySave,
    discardPendingChanges,
    reloadFavorites,
  };
}
