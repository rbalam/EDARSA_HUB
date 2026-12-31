# P0 — Protocolo de Validación Funcional DOGHAUS 8017 y Diseño del Reporte de Permisos en Usuarios

**Fecha:** 2026-12-23
**Rama:** `Edarsahub_Desarrollo`
**Naturaleza del documento:** **PROPUESTA / PROTOCOLO AUTORIZABLE** (no ejecuta escrituras SQL, no modifica Producción, no modifica DOGHAUS 8018 ni concede permisos adicionales).

---

## Parte 1 (Ítem 10) — Protocolo de Validación Funcional de DOGHAUS 8017 en Entorno Autorizado

### Precondiciones obligatorias (fail-closed)
1. **Aislamiento y entorno autorizado:** Ejecutar exclusivamente en el entorno autorizado de Preview / Desarrollo (conociendo explícitamente que `EDARSAHUB` SQL es compartido con Producción; prohibida cualquier escritura sobre DOGHAUS 8018 o sobre otros servidores/empresas).
2. **Convergencia de código en Preview:** Publicar y converger `Edarsahub_Desarrollo` con los commits verificados (`5df949e874`, `6de07d6674` y la reconciliación de coordinación/guardias RBAC) y confirmar `/health -> 200`.
3. **Actor autorizado:** Sesión autenticada de un `SUPERADMIN` productivo autorizado (`ricardo@edarsa.com.mx` o `carlosruz@edarsa.com.mx`, nunca cuentas QA).

### Pasos controlados de aceptación (DOGHAUS 8017)
1. **Estado previo (`HRLectura` READ_ONLY):** Registrar snapshot de `EmpresaServidorID=8` (DOGHAUS 8017) y `EmpresaServidorID=9` (DOGHAUS 8018) antes de la prueba.
2. **Asignación y guardado UI (Preview -> Servidores -> DOGHAUS 8017):**
   - Seleccionar Empresa `6` y Unidad `DOGHAUS MERIDA` (`6CF84F45-3B33-4CCA-AA92-CCB444C09B9B`).
   - Pulsar **«Guardar Cambios»** y verificar respuesta HTTP `200` sin errores de consola/red.
3. **Verificación de lectura posterior y recarga (Lecciones 1 y 2):**
   - Recargar completamente la página (`F5` / hard reload).
   - Reabrir DOGHAUS 8017 y comprobar que Empresa `6` y `DOGHAUS MERIDA` persisten visibles.
4. **Prueba de consulta (`Probar consulta` -> `POST /api/api-connections/{id}/universal-query-test`):**
   - Confirmar ausencia de `403 SERVIDORES_EJECUTAR` y respuesta funcional válida de DOGHAUS 8017 (sin tocar 8018).
5. **Re-auditoría independiente SQL (`HRLectura` READ_ONLY):**
   - Comprobar en `dbo.Sistema_EmpresasServidores` que fila `8` (DOGHAUS 8017) persiste `NombreSucursalSistema='DOGHAUS MERIDA'` y `Activo=1`.
   - Comprobar que fila `9` (DOGHAUS 8018) y `Servidores_Conexiones` (`F70E4C12-00EF-452F-8E00-AF79BBFCF112`) mantienen exactamente los mismos valores y `updated_at='2026-12-10T15:50:43.057'`.
6. **Cierre formal (`CERTIFIED_FUNCTIONAL`):**
   - Emitir evidencia operativa SHA-bound en `.git/universal-worker-queue/preview_validations/<job_id>.json` (`edarsahub.preview-operational-validation.v1`, `preview_activated=true`, `operational_tests="PASS"`, `functional_result="PASS"`, `production_touched=false`).
   - Solo entonces promover `LESSON-P0-DOGHAUS-8017-RBAC-PERSISTENCE-COORDINATION` de `RESOLUCION_PENDIENTE` a `CERTIFIED_FUNCTIONAL`.

---

## Parte 2 (Ítem 12) — Diseño Propuesto: Reporte de Permisos en el Menú de Usuarios (SOLO PROPUESTA)

### Principios arquitectónicos (Máximas 1–17)
- **Una sola fuente de verdad:** SQL Server `EDARSAHUB` (`dbo.Usuario_Roles`, `dbo.Usuario_Modulos`, `dbo.Usuario_Acciones`, `dbo.Usuario_PermisosRolModulo`, `dbo.Usuario_RolesAsignacion`, `dbo.Usuario_Catalogo`) consultado exclusivamente vía `HRLectura` (`POOL_CONTEXT_WEB` / `asyncio.to_thread`, sin DDL, sin MongoDB, sin cachés paralelas).
- **Reutilización máxima (cero tablas nuevas, cero RBAC paralelo):**
  - **UI:** Agregar pestaña **`Reporte de Permisos`** (`value="reporte-permisos"`) en [Usuarios.js](file:///app/frontend/src/pages/Usuarios.js) junto a las pestañas existentes (`usuarios`, `roles`, `permisos-catalogos`, `estructura`, `bitacora`), replicando el patrón de solo lectura de `BitacoraRBAC.jsx`.
  - **Permiso de acceso (RBAC existente, sin crear permisos nuevos):** `RBAC_VER` (lectura de matriz y cobertura) y restricción a `SUPERADMIN` / `RBAC_ADMIN` para vistas de auditoría de brechas y cuentas privilegiadas; fail-closed `403` si falta el permiso.
  - **Backend propietario:** Extender un endpoint `GET` de solo lectura en el dominio RBAC existente (por ejemplo `GET /api/rbac/reporte-cobertura` en `backend/core/rbac/routes.py` o `backend/modules/admin_sql/rbac_audit_routes.py` — sin crecer `backend/core` si vive en `modules/admin_sql/rbac_audit_routes.py`), reutilizando:
    1. Consulta SQL agregada única (Máxima 12) sobre `dbo.Usuario_Roles`, `dbo.Usuario_PermisosRolModulo`, `dbo.Usuario_Modulos`, `dbo.Usuario_Acciones` y `dbo.Usuario_RolesAsignacion`.
    2. El inventario estático AST de `scripts/agent_guardrails/validate_rbac_permission_coverage.py` (`collect_required_permission_inventory()`).

### Estructura de datos del reporte (`GET /api/admin-sql/rbac-audit/permissions-coverage`, READ_ONLY)
1. **Tarjetas resumen (KPIs de integridad):**
   - Total de permisos exigidos por el backend (`86`), desglosados en: **Controles Transversales de Seguridad** (`19`), **Restricciones Operativas** (`11`) y **Permisos Funcionales** (`56`).
   - Cobertura de `SUPERADMIN` (`X / 86`, alerta roja si `< 100%` — Máxima 17).
   - Cuentas `SUPERADMIN` activas (destacando cuentas de prueba/sin `PublicUUID`/sin MFA).
   - Permisos con `RequiereAutorizacion`, `RestriccionSucursal` o `RestriccionPropietario`.
2. **Matriz por Rol vs Permisos Exigidos por Código:**
   - Filtros por rol, categoría (`TRANSVERSAL_SECURITY` / `OPERATIONAL_RESTRICTION` / `FUNCTIONAL_BUSINESS`), estado (`PERMITIDO` / `DENEGADO_EXPLICITO` / `NO_ASIGNADO` / `FALTANTE_EN_CATALOGO`) y búsqueda por código/módulo.
   - Columnas: `Código de Permiso`, `Categoría`, `Módulo`, `Acción`, `Estado por Rol`, `Restricciones Operativas`, `Origen en Backend (archivo:línea)`, `Última modificación / CreatedBy`.
3. **Panel de Higiene de Cuentas Privilegiadas y Trazabilidad (solo `SUPERADMIN`):**
   - Listado sin secretos ni hashes de cuentas `SUPERADMIN` activas/inactivas, sesiones vigentes, `TienePublicUUID`, `RequiereMFA` y fecha de último evento en `dbo.Usuario_RBAC_Bitacora`.
4. **Exportación segura (CSV/JSON sin secretos ni PII sensible):** controlada por `REPORTES_EXPORTAR` + `RBAC_VER`.

### Pruebas requeridas antes de implementar esta propuesta (Máxima 17)
- Pruebas RBAC positivas/negativas (`SUPERADMIN` con `RBAC_VER` -> `200`; `OPERADOR` sin `RBAC_VER` -> `403`; token revocado -> `401`).
- Prueba de solo lectura (`HRLectura`) y verificación de cero exposición de secretos/hashes.
- Prueba de navegador real (Chromium + WebKit, escritorio + móvil, Máxima 15) cuando se implemente la pestaña en Preview.
