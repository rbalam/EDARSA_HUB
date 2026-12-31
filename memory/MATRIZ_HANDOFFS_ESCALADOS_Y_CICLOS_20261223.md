# Gobernanza de dependencias — 8 handoffs escalados y HANDOFF_CIRCULAR_DEPENDENCY
Fecha: 2026-12-23 · Solo lectura · Incidente: INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223 (ABIERTO)
Ningún expediente fue cerrado, reemplazado ni devuelto. Sin cambios en SQL, permisos, credenciales, Producción ni DOGHAUS 8018.
Todas las decisiones son **recomendaciones** para el propietario; se ejecutan solo desde Worker Console → Revisiones con sesión RBAC_ADMIN y validación canónica.

## 1. Matriz individual
Comunes a los 8: estado `ESCALATED_HUMAN_REQUIRED`, `executor_status=ASSIGNED_PENDING_TARGET_DELIVERY`, excepción `HANDOFF_SEMANTIC_CRITERIA_UNMET`, destino/propietario `WORKER_CONTROL_PLANE`, sin relación con este incidente.

| # | Handoff | Origen | Objetivo original | Evidencia certificada | Pendiente | Decisión recomendada | Justificación |
|---|---|---|---|---|---|---|---|
| 1 | `HO-DBAINFRA-WORKERCONTROLP-C158D88EF0D10332` (2026-12-20) | DBA_INFRA | Identificar el ejecutor inicial de DBA_INFRA y devolver la ruta autorizada de atestación QA o el bloqueo exacto | `SEM-REQUEST-51065A52…` READ_ONLY_COMPLETE / CERTIFIED_READ_ONLY | DBA_INFRA sin ejecutor; atestación QA inexistente | **Devolver** con bloqueo exacto | El criterio admite “bloqueo exacto”: `EDARSAHUB_QA` no existe y no hay atestación `LAB-EDARSAHUB-QA-DBA` (M4/M0 §5). Lo resuelve de fondo la solicitud M0 a DBA_INFRA |
| 2 | `HO-SECRBAC-WORKERCONTROLP-016DD376CA8A93DC` (2026-12-16) | SEC_RBAC | Causa del cambio de alcance del gate `SEC-RBAC-USUARIOS-P1-P2-TREE-FILTER-HOTFIX-R1` y resolver el guard vencido por flujo canónico | Resolución `SEM-REQUEST-4E6E…` CERTIFIED_READ_ONLY; origen `SEM-REQUEST-71EF…` INTEGRATED / PENDING_AUDIT_EVIDENCE | 2 criterios: causa del cambio y resolución del guard vencido | **Mantener** | No hay evidencia certificada de ambos criterios; el origen no tiene certificación terminal |
| 3 | `HO-SECRBAC-WORKERCONTROLP-2D07C66B42D517FA` (2026-12-17) | SEC_RBAC | Contrato de lectura actual del resultado del job WK14 y disponibilidad sin re-ejecutar | Resolución `SEM-REQUEST-4D57…` CERTIFIED_READ_ONLY; origen `SEM-SEC_RBAC-WORKER_RESULT_SEMANTIC_EXTRACT-3C12…` BLOCKED / NOT_CERTIFIED | Los 3 criterios de dominio | **Devolver** con observaciones | El origen falló y no es certificable; WK14-P0-USUARIOS-JSX-FIX-R2 ya se integró por otra vía; SEC_RBAC debe decidir si el objetivo sigue vigente |
| 4 | `HO-SECRBAC-WORKERCONTROLP-2D6CF0D42A377FF1` (2026-12-01) | SEC_RBAC | Ownership exacto de 2 migraciones SEC_RBAC, perfil SQL pre/post y garantías de migración futura | Resolución `SEM-REQUEST-15AD…` INTEGRATED / PENDING_AUDIT_EVIDENCE (commit 3e87b0ac) | Perfil SQL pre/post independiente y garantías de migración | **Mantener** | Dependencia real: el perfil `sec_rbac_remote_access_migration_state_v1` existe, pero la evidencia independiente pre/post no está; relacionado con M0 (QA aislado) |
| 5 | `HO-SECRBAC-WORKERCONTROLP-40C0B0AD10B546A8` (2026-12-08) | SEC_RBAC | Propietario y autorización de `frontend/src/pages/Usuarios.js` y causa de `SEMANTIC_DEV_PATH_FORBIDDEN` | `SEM-WORKER_CONTROL_PLANE-REPOSITORY_CONTRACT_AUDIT_BOUNDE-32E1…` CERTIFIED_READ_ONLY: la ruta ya está permitida en `_G3_ROOTS` | Confirmar los 4 criterios | **Resolver**, previa confirmación del propietario | La evidencia certificada responde propietario, autorización y causa; falta que SEC_RBAC confirme el cuarto criterio (preservar análisis sin duplicados) |
| 6 | `HO-SECRBAC-WORKERCONTROLP-655664978510C668` (2026-12-16) | SEC_RBAC | Exigir compilación real del frontend antes de integrar y rechazar JSX roto | Resolución `SEM-REQUEST-0061…` CERTIFIED_READ_ONLY; origen INTEGRATED / PENDING_AUDIT_EVIDENCE | Evidencia de build ligada a revisión | **Reemplazar**, con GO del propietario | El Worker ya ejecuta `frontend_build` como verificación obligatoria (p. ej. `WORKER-CONSOLE-GOVERNANCE-REVIEW-R1-20261223`: PASS); `WK14-P0-MANDATORY-FRONTEND-BUILD-GATE-R1` quedó GIT_LOCK_BUSY / NOT_CERTIFIED, así que el sustituto debe ser un job certificado que lo acredite |
| 7 | `HO-SECRBAC-WORKERCONTROLP-6D7A318051033FB6` (2026-12-17) | SEC_RBAC | Reproducción hermética de revocación de sesiones en Usuarios con 3 cuentas sintéticas | Resolución READ_ONLY reutilizada (auditoría de propiedad) | Reproducción con cuentas sintéticas, traza y prueba que falle antes de corregir | **Mantener** | Dependencia real de QA aislado: no se permiten cuentas sintéticas ni escrituras en la base compartida |
| 8 | `HO-SECRBAC-WORKERCONTROLP-B897DB2680970A42` (2026-12-17) | SEC_RBAC | Mecanismo existente de diagnóstico individual de permisos efectivos | Resolución `SEM-REQUEST-17AA…` CERTIFIED_READ_ONLY; origen CERTIFIED_READ_ONLY | Demostrar los 3 criterios | **Resolver**, previa confirmación del propietario | Existe la capacidad canónica `SEC_RBAC_SQL_PERMISSION_MATRIX_READONLY` y el guard `validate_rbac_permission_coverage.py`; cumple “identificar mecanismo existente” con mínimo privilegio |

Resultado si se aplican las recomendaciones: 2 resueltos (5, 8), 2 devueltos (1, 3), 1 reemplazado (6), 3 mantenidos (2, 4, 7). Con 3 mantenidos sigue existiendo la arista SEC_RBAC → WORKER_CONTROL_PLANE, por lo que la solicitud SEC_RBAC seguiría bloqueada (ver §2 y §3). La solicitud DBA_INFRA se desbloquea cuando la decisión sobre el #1 lo saque de los estados activos del grafo (lo determina la validación canónica).

## 2. ¿Dependencia real o limitación del diseño?
- **Limitación del diseño.** `_check_circular_and_recursive_delegation` arma el grafo **por dominio** con todo handoff en `NON_TERMINAL_CYCLE_STATES` (incluye `ESCALATED_HUMAN_REQUIRED`), sin mirar `incident_id`, `dependency_id` ni linaje.
- Las 2 solicitudes son de solo revisión (`READ_ONLY`, `auto_dispatch=false`) y no dependen de los 8 expedientes, ni ellos de ellas.
- `reconcile_handoff_backlog_and_unblock_cycles` (simulación sobre copia) detecta **0 ciclos reales** y no toca los 8: el bloqueo es preventivo sobre una arista que todavía no existe.
- Es un comportamiento **explícito y probado** (`test_cycle_prevention_blocks_reverse_edge_when_prior_handoff_is_escalated`), no un error de implementación: cambiarlo es decisión del propietario de WORKER_CONTROL_PLANE.

## 3. Refinamiento M6 implementado (2026-12-29 R4 — `WORKER-MMB2-MMB5-R4-TRANSPORT-M6-M0-UNBLOCK-20261229`)
Opción recomendada implementada en `tools/mirror_sync/worker_cross_domain_handoff.py` (`find_cycle_blocking_handoffs()`, `_handoffs_share_lineage()`, `_is_pure_readonly_incident_review()`, `_handoff_forms_cycle_edge()`) y delegada desde `backend/modules/worker_console/governance_review.py` (`blockers_for()`):
1. Un handoff nuevo forma arista en el grafo de ciclos si comparte linaje con el existente: mismo `incident_id`, `dependency_id` declarado, o `source_job_id`/`resolution_job_id` encadenado.
2. Para solicitudes puras `READ_ONLY` con `auto_dispatch=false`, `incident_id` explícito y sin capacidad mutante (solo revisión), los escalados `ESCALATED_HUMAN_REQUIRED` sin linaje común no forman arista.
3. Se conservan sin cambios: `SELF_DELEGATION`, `CHAIN_REPEAT`, `SOURCE_REPEAT`, `TARGET_IN_CHAIN`, profundidad máxima, límite de tasa, restricción de `RESTRICTED_DOMAINS`, bloqueo ante handoffs activos no escalados y bloqueo completo para `MUTATION`, `auto_dispatch=True`, ausencia de `incident_id` y linaje compartido.
4. Resultado verificado sobre los 1,055 handoffs vivos: las **3 solicitudes M0** (`DBA_INFRA` + 2 `SEC_RBAC`) pasan a estado **`LISTA` (`blockers=0`)** sin tocar ninguno de los 8 expedientes escalados ni debilitar controles (`backend/tests/test_p0_mmb2_mmb5_r4_transport_m6_m0_regression.py`).

## 4. Formulario canónico en Worker Console
- **Ya existe** (job `WORKER-CONSOLE-GOVERNANCE-REVIEW-R1-20261223`, integrado): pestaña **Revisiones**, botón **Presentar revisión** por solicitud preparada.
- Autenticado (sesión), RBAC (`RBAC_ADMIN` obligatorio), trazable (ingress canónico `submit_objective` con la identidad humana, `request_key` idempotente), y muestra el aviso de bloqueos con los expedientes concretos.
- Reutiliza las 3 solicitudes preparadas (`memory/F3_HANDOFF_REQUESTS_DBA_SECRBAC_20261223.json`); no crea expedientes nuevos.
- El script de consola (`memory/PRESENTAR_SOLICITUDES_INC_P0_SHARED_SQL_RBAC_20261223.js`) queda **obsoleto** y no es procedimiento operativo.
- Brecha pendiente: el formulario solo presenta solicitudes preparadas; un formulario de solicitudes libres requiere validar con el propietario los campos permitidos por `CROSS_DOMAIN_HANDOFF_REGISTER`.

## 5. R1 — canal autorizado
Prioridad de seguridad. Canal: Worker Console → Revisiones → R1 (3 aprobaciones SUPERADMIN: SEC_RBAC, Tablajería, Cava Socios; ejecución por RBAC_ADMIN distinto). Además, la solicitud SEC_RBAC (prioridad 1 = R1) queda lista para presentarse en cuanto una persona la envíe; R1 **no depende** de esa solicitud para aprobarse.

## 6. Knowledge Loop
Lecciones actualizadas: `LESSON-P0-HANDOFF-CYCLE-GUARD-DOMAIN-GRANULARITY-20261223` (`CERTIFIED_CODE_PENDING_QA_M0`) y `LESSON-P0-MCP-CONTROL-PLANE-TRANSPORT-BUDGET-AND-M6-CYCLE-GUARD-20261229` (`CERTIFIED_CODE_PENDING_QA_M0`).
