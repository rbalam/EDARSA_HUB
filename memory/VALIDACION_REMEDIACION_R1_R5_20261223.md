# Validación de remediación R1–R5 — INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223
Fecha: 2026-12-23 · Solo lectura · Incidente: **ABIERTO** · Sin cambios en SQL, permisos, credenciales, Producción ni DOGHAUS 8018.
Base: `memory/RECONCILIACION_SEGURIDAD_INC_P0_SHARED_SQL_RBAC_20261223.md` (propuestas R1–R5, sin duplicar).

## 1. R1 — Doble autorización
### 1.1 Controles originales (verificados contra SQL y preimagen)
- 7 filas SUPERADMIN (101, 112, 123, 130, 138, 300, 325) modificadas el **2026-12-22 20:44:05** (hora del servidor) por `P0-SUPERADMIN-FULL-ACCESS-20261223`.
- Preimagen: `Activo=0, Permitido=0, RequiereAutorizacion=1, NivelAutorizacionRequerido=2, ModifiedBy=admin-sql (2026-07-29)`.
- Mismo patrón vigente en ADMIN y GERENCIA (ids 112/113/123/130 tablajería; 335 cava_socios; cargos) → regla de negocio original confirmada.

### 1.2 Impacto durante el periodo modificado (2026-12-22 20:44 → revisión)
| Evidencia | Resultado |
|---|---|
| `Operaciones_Tablaje_Autorizaciones` solicitadas | 0 |
| `Operaciones_Tablaje_Autorizaciones` resueltas | 0 |
| `CavaSocios_Cargos` creados o modificados | 0 |
| `Usuario_Autorizaciones` solicitadas o resueltas | 0 |
| `Usuario_RBAC_Bitacora` eventos | 0 (el cambio no dejó bitácora: hallazgo) |
| Endpoints que exigen los 7 códigos | 0 |
Conclusión: sin uso ni efecto operativo observable; el riesgo fue de exposición, no materializado. Restaurar no afecta flujos (guard 86/86 se mantiene).

### 1.3 Solicitud de autorización específica (lista para firma)
- Cambio: `memory/R1_RESTAURAR_7_CONTROLES_DOBLE_AUTORIZACION_20261223.sql` (precondición 7 filas, conteo esperado 7, bitácora, reversión).
- Entorno: EDARSAHUB compartido con Producción → procedimiento de cambio controlado.
- Aprobadores requeridos: SEC_RBAC, propietario Tablajería, propietario Cava Socios. Ejecutor distinto de los aprobadores.
- Estado de revisión: **PENDIENTE**. No se obtuvo revisión: el registro de handoffs exige sesión autenticada del solicitante; payloads en `memory/F3_HANDOFF_REQUESTS_DBA_SECRBAC_20261223.json`.

## 2. R2–R5 — Revisión de propuestas
| Paso | Filas | Validación | Ajuste |
|---|---|---|---|
| R2 Conservar | 60 (18+38 exigidas, 4 otro rol) | Cobertura Máxima 17 intacta: 86/86 | Registrar en bitácora (el cambio original no la tuvo) |
| R3 Cuentas | 8 | Sección 3 | Justificación individual con evidencia de uso |
| R4 Revertir sin uso | 3,378 | Ningún código ni rol las usa | Ejecutar después de R1; por ID; guard 86/86 posterior |
| R5 Revisión por dominio | 37 | Revocación previa posiblemente intencional | Una decisión por fila y dominio |
Las 13 entradas de catálogo nuevas (módulos economia.* / production_quality.*, acciones LEER, ADMINISTRAR, CREAR_ORDEN, CERRAR_ORDEN) son exigidas por el código: conservar y asignar propietario.

## 3. Cuentas SUPERADMIN — justificación individual (sesiones en `dbo.Sesiones`)
| ID | Cuenta | Activa | Sesiones (30 días) | Última actividad | Vigentes | Recomendación |
|---|---|---|---|---|---|---|
| 8 | ricardo@edarsa.com.mx | Sí | 5,238 | 2026-12-23 06:47 | 163 | Necesaria (titular). Activar MFA; revisar 163 sesiones vigentes (incluye tokens MCP/servicio): separar identidad de servicio MCP |
| 3 | carlosruz@edarsa.com.mx | Sí | 57 | 2026-12-22 00:11 | 11 | Uso real; confirmar con titular si requiere SUPERADMIN o ADMIN; activar MFA |
| 1 | admin@edarsa.com | Sí | 0 | 2026-08-06 | 0 | Genérica sin uso en 4 meses: retirar SUPERADMIN y desactivar |
| 22 | qa.superadmin@edarsa.com | Sí | 19 | 2026-12-10 | 0 | QA en base compartida: retirar SUPERADMIN; recrear en QA aislado |
| 37 | qa9882@e.mx | Sí | 0 | 2026-09-20 | 0 | QA sin uso: retirar rol y desactivar |
| 2 | admin@inventario.com | No | 0 | — | 0 | Retirar asignación de rol |
| 18 | superadmin@test.com | No | 0 | — | 0 | Retirar asignación de rol |
| 19 | superadmin2@test.com | No | 0 | — | 0 | Retirar asignación de rol |
Hallazgo: las 163 sesiones vigentes de la cuenta 8 incluyen sesiones `mcp_oauth_refresh` y `mcp_service`: la identidad humana SUPERADMIN se usa también como identidad de servicio MCP (separación pendiente, dominio SEC_RBAC + MCP).

## 4. M0 — Identidades técnicas y QA aislado
Sin cambios desde `memory/M4_M0_MANIFIESTO_Y_DIAGNOSTICO_20261223.md` §4–§6: `EDARSAHUB_QA` inexistente; `HRLectura`/`HUB_Escritura` con privilegios de administración; propuesta de cuentas y del guard con `HUB_Auditor_SQL` pendiente de DBA y SEC_RBAC. Prioridad: (1) QA aislado atestado, (2) identidad de lectura real para agentes y guard, (3) identidad de aplicación sin privilegios de seguridad/esquema.

## 5. M4 — Causa de 552b6656 y solución estructural
- Causa: la plataforma vacía `.emergent/system_deps.txt` al iniciar el entorno (05:12) y crea un auto-commit al final de cada turno de agente (autor `github@emergent.sh`, mensaje = resumen del agente). `552b6656` (05:49) solo eliminó la línea `git`.
- Resolución observada: el Control Plane (`worker_control_plane.py` → `git_divergence_guard.recover_platform_only_local_ahead`) lo preservó en `recovery/preserved-platform-552b66564279` y realineó con `reset --mixed` (06:52) sin pérdida; luego fast-forward a `673dbb3f`. Estado actual: `HEAD = origin = 673dbb3f`, solo drift local tolerado de `system_deps.txt`.
- Validación de confianza: la elegibilidad se decide por **contenido** (solo rutas `PLATFORM_MANAGED_ONLY_PATHS`; cualquier otro archivo falla cerrado); el correo del autor es verificación adicional, no criterio suficiente.
- Solución estructural: **ya existe y opera**; no crear otra. Brechas menores propuestas (dueño WORKER_CONTROL_PLANE):
  1. `test_mb_p0_07_system_deps_clean_for_production` lee el worktree y falla con el drift esperado; debe evaluar el contenido canónico (`HEAD:`) cuando el drift es el esperado.
  2. Retención de ramas `recovery/preserved-platform-*` (hoy 5) con archivo de evidencia antes de depurar.
  3. Causa raíz en plataforma (vaciado de `system_deps.txt`): consultar a soporte de Emergent; fuera del alcance de los agentes.

## 6. Knowledge Loop
Se conservan `LESSON-P0-SQL-TECHNICAL-IDENTITY-SEGREGATION-AND-QA-ISOLATION` y sus evidencias. Nuevas evidencias anexadas aquí: impacto nulo en el periodo, falta de bitácora del cambio, identidad SUPERADMIN usada como servicio MCP. Incidente abierto hasta verificar R1 ejecutado, R3 aplicado y guard 86/86 posterior.
