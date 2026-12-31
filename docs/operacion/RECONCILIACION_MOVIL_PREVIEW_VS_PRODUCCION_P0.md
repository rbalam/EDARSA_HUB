# EDARSAHUB BOS — Reconciliación P0 Continuidad Operativa Móvil (Preview vs Producción)

- **Esquema:** `edarsahub.mobile-continuity-reconciliation.v1`
- **Fecha UTC:** `2026-12-19`
- **Job recuperado (sin republicar):** `SEM-REQUEST-826040B31F4628667820C9FA` (`CERTIFIED_READ_ONLY`, commit resultado `3607f7c1f0574a92a398b484be2b9888d5fd2cd0`)
- **Handoffs coordinados:**
  - `HO-UX-MOBILE-1D078213251519FD` (`UX -> MOBILE`, P0 continuidad móvil)
  - `HO-UX-WORKERCONTROLP-344A139DE94D477B` (`UX -> WORKER_CONTROL_PLANE`, incidente P0 disponibilidad Producción `UX-P0-DASHBOARD-AVAILABILITY-20261218`)
  - `HO-UX-MOBILE-E6AB1C0C55824DCD` (`UX -> MOBILE`, validación móvil de `bc67d5c2b3470d5f28500ffa4fece81f2747766b`)
  - `HO-UX-MOBILE-BF477438AC0CAB00` (`UX -> MOBILE`, defecto responsive Android Tablero Ejecutivo)
- **Estado de Producción:** `Edarsahub_Produccion` **NO MODIFICADA** (`production_allowed=false`, `production_touched=false`).

## 1. Reconciliación de Versión Desplegada (Preview vs Producción)

| Entorno | Rama | Commit SHA | Fecha | Brecha |
|---|---|---|---|---|
| **Producción** (solo lectura) | `origin/Edarsahub_Produccion` | `e1daa7fdc075b6404c071d9ec160da477cc85c02` | `2026-10-10` (PR #47) | Base desplegada (sin correcciones de oct–dic 2026) |
| **Preview** (Desarrollo) | `Edarsahub_Desarrollo` | `1999f603c453fb71f7d64dd8c842a96268a9a5f8` + paquete P0 continuidad móvil | `2026-12-19` | **2,023+ commits adelante** de Producción |

### Correcciones certificadas en Preview ausentes en Producción (`e1daa7fdc075`)

1. `653a8663b8` (`EDARSAHUB-BOS-SEC-P1-SESSION-REVOCATION-R4-20261120`) — Validación fail-closed de `SesionID` (`sid`) y rotación atómica de refresh tokens en `dbo.Sesiones`.
2. `5d3554cd65` (`SEM-REQUEST-3E42CDB1ABADCF8C2695D101`, `UX-RBAC-P0-001` / Preview Cert R3) — Recuperación backend de permisos efectivos, contexto RBAC por unidad y menús SQL.
3. `bc67d5c2b3` (`SEM-REQUEST-7DC85F7A82A628A127CEAD77`) — Ajuste responsive de drawer/sidebar móvil en `Layout.js` (`w-80 max-w-full`, `top-16 bottom-0 lg:top-0`, `aria-expanded`).
4. `29f781b03a` (`SEM-REQUEST-FEC76EA94D07EE259CA25072`) — Propiedad de requests (`AbortController`) en `PresupuestoVentasPanel.jsx`.
5. `9d351a9652` (`EDARSAHUB-P0-PERF-TABLERO-PROGRESSIVE-KPIS-R1-20261218`) — Carga progresiva de KPIs en `TableroEjecutivo.js`.
6. `32297ccd65` (`EDARSAHUB-UX-M03-AUTH-RECOVERY-R1-20261218`) — Recuperación M3 en `api.js` y `AuthContext.jsx` sin falsos cierres de sesión por fallas transitorias 5xx/red.
7. `ec9e576c1d` (`EDARSAHUB-UX-M03-PREVIEW-SAFARI-HARDENING-R1-20261218`) — Aislamiento puro de clasificadores (`frontend/src/lib/authRecovery.js`, cobertura Cloudflare 520–530 y cancelación fail-closed en WebKit/Safari).
8. `2f67975791` & `1999f603c4` (`EDARSAHUB-P0-MEGAMULTIBLOQUES-RECOVERY-BROADCAST-R1/R2-20261219`) — Contrato canónico Megamultibloques V1 (`edarsahub.megamultiblocks-contract.v1`), resiliencia `HOME=/root`, difusión a 123/123 dominios y convergencia `overall_converged=true`.
9. **Paquete P0 Continuidad Operativa Móvil y Resiliencia MCP (`EDARSAHUB-P0-V43-MCP-RESILIENCE-MOBILE-CONTINUITY-R2-20261219`)** — Cierra las 4 brechas residuales en Preview (ver sección 2).

## 2. Brechas Residuales Identificadas y Resueltas en Preview

1. **Falsos mensajes RBAC en móvil (`EnterpriseNavigationMenu.jsx`, `Layout.js`, `useMenusByContext.js`, `useAccessContext.js`):**
   - *Causa raíz:* Cuando el contexto de acceso o los menús SQL aún estaban cargando o fallaban transitoriamente tras reconectar, `useMenusByContext` ejecutaba `setMenus([])` y `EnterpriseNavigationMenu` mostraba `"No hay menús autorizados para este contexto."`.
   - *Solución fail-closed:* Distinguir estrictamente 3 estados (`enterprise-menu-rbac-pending`, `enterprise-menu-connection-error` con reintento manual/automático, y `enterprise-menu-no-authorized` únicamente tras respuesta confirmada del servidor), preservando menús previamente autorizados para el mismo usuario y unidad durante cortes transitorios y limpiando fail-closed ante 401/403 reales.
2. **Pérdida de datos visibles al actualizar o reconectar (`PresupuestoVentasPanel.jsx`, `useMenusByContext.js`, `TableroEjecutivo.js`):**
   - *Causa raíz:* `PresupuestoVentasPanel.jsx` ejecutaba `setData(null)` antes de cada carga; ante fallo transitorio en móvil dejaba la vista en blanco. Además `TableroEjecutivo.js` ejecutaba `clearSession(); window.location.href = '/login'` ante cualquier `statusCode === 401` sin validar `isAuthRevokedError(error)`.
   - *Solución:* Preservar `data` visible durante recargas y errores transitorios (con indicador de actualización y alerta recuperable), exigir `isAuthRevokedError(error)` antes de limpiar sesión, y auto-reintentar al evento `online` / `edarsa:session-resumed`.
3. **Reanudación de sesión móvil incompleta (`AuthContext.jsx`, `useAccessContext.js`, `useMenusByContext.js`):**
   - *Causa raíz:* `AuthContext.jsx` solo escuchaba `window.online` cuando `sessionDegraded=true`, omitiendo `document.visibilitychange` (`visible`) y `window.pageshow` (`persisted` / bfcache en Android Chrome e iOS Safari).
   - *Solución:* Revalidación silenciosa con cooldown anti-tormentas (`30s` en estado sano, inmediata si `sessionDegraded`) al volver de segundo plano o reconectar, emitiendo evento canónico `edarsa:session-resumed` para auto-recuperar contexto RBAC, menús, Tablero y Presupuestos sin expulsar al usuario.
4. **Resiliencia del conector MCP / Worker (`worker_runtime_wake/routes.py`, `worker_ingress/routes.py`):**
   - *Causa raíz:* Carrera concurrente en archivo temporal fijo `preferred_job.tmp` (`FileNotFoundError` HTTP 500) y excepción no manejada ante timeout transitorio SQL Server (`20009`) en `/api/internal/worker/auth/exchange` (HTTP 500 opaco para ChatGPT).
   - *Solución:* Archivo temporal único por PID/UUID en `_register_preferred_job` y respuesta fail-closed clasificada HTTP 503 (`AUTH_EXCHANGE_SQL_UNAVAILABLE`, `retryable=True`) ante indisponibilidad transitoria SQL.

## 3. Plan de Validación Android Chrome / iOS Safari y Plan de Rollback

### Matriz de validación móvil (Preview, 390x844 y 1440x900)
1. **Reanudación tras suspensión (`visibilitychange` / `pageshow`):** Bloquear pantalla o cambiar de app > 60s y volver; confirmar preservación de KPIs y presupuestos visibles, revalidación silenciosa `/api/auth/me` y cero redirecciones espurias a `/login`.
2. **Microcorte y reconexión (`offline` -> `online` / 503 / Cloudflare 520):** Confirmar que no se cierra la sesión, que `PresupuestoVentasPanel` y `TableroEjecutivo` conservan últimos datos válidos con alerta recuperable y se refrescan automáticamente al reconectar.
3. **Contexto RBAC pendiente vs error transitorio vs denegación real:**
   - Durante carga de `/api/sistema/menus/usuario`: debe mostrarse `enterprise-menu-rbac-pending` (nunca "No hay menús autorizados").
   - Ante error 503/red sin menú previo: debe mostrarse `enterprise-menu-connection-error` con botón Reintentar (fail-closed, cero menús inventados).
   - Ante respuesta HTTP 200 vacía confirmada: debe mostrarse `enterprise-menu-no-authorized`.
   - Ante 401/403 real (sesión revocada): limpieza inmediata fail-closed y redirección a `/login`.
4. **Operabilidad responsive Android Chrome e iOS Safari:** Menú lateral abierto (`w-80 max-w-full`, `top-16 bottom-0`) y cerrado sin recortes ni overflow horizontal.

### Plan de Rollback
- **En Preview (`Edarsahub_Desarrollo`):** Revertir exclusivamente el commit atómico de `EDARSAHUB-P0-V43-MCP-RESILIENCE-MOBILE-CONTINUITY-R2-20261219` vía Universal Worker V4 (`gate_chain_publisher.submit()`), manteniendo intactos los commits previos certificados (`1999f603c4`, `ec9e576c1d`, `32297ccd65`, `5d3554cd65`).
- **En Producción (`Edarsahub_Produccion`):** No se requiere rollback porque Producción permanece intacta en `e1daa7fdc075b6404c071d9ec160da477cc85c02`. Cualquier futura promoción a Producción requiere ventana y autorización humana explícita independiente.
