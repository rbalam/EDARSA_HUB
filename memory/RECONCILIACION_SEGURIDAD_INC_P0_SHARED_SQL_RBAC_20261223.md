# Reconciliación de seguridad y continuidad — INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223
Fecha: 2026-12-23 · Solo lectura · Estado del incidente: **ABIERTO** (sin evidencia de remediación).
Sin cambios en SQL, Producción, credenciales, permisos ni DOGHAUS 8018.
Anexos: `memory/R1_RESTAURAR_7_CONTROLES_DOBLE_AUTORIZACION_20261223.sql`, `memory/F4_CLASIFICACION_SUPERADMIN_IDS_20261223.json`, preimagen `/root/reconcile/BACKUP_SUPERADMIN_PERMISOS_BEFORE_20261223.json`.

## 1. Prioridad crítica — 7 controles de doble autorización
| ID | Módulo · Acción | Antes (preimagen) | Ahora | ADMIN / GERENCIA (misma fila) | ¿Exigido por código? |
|---|---|---|---|---|---|
| 101 | tablajeria · AUTORIZAR | Activo 0, Permitido 0, RA 1, Nivel 2 | Activo 1, Permitido 1, RA 0, Nivel NULL | Activo 0, RA 1, Nivel 2 | No |
| 112 | tablajeria.ordenes · AUTORIZAR | igual | igual | igual | No |
| 123 | tablajeria.plantillas · AUTORIZAR | igual | igual | ADMIN igual (sin GERENCIA) | No |
| 130 | tablajeria.mermas · AUTORIZAR | igual | igual | igual | No |
| 138 | tablajeria.polizas · AUTORIZAR | igual | igual | sin filas en otros roles | No |
| 300 | cava_socios · AUTORIZAR | igual | igual | igual | No |
| 325 | cava_socios.cargos · AUTORIZAR | igual | igual | igual | No |
Regla original: la autorización en Tablajería y Cava se gobierna por flujo de autorización (RequiereAutorizacion=1, nivel 2) y no como permiso directo de rol; `context_service` rechaza permisos con RA=1 (`TRANSACTIONAL_PERMISSION_CONDITION_UNVERIFIED`). `CARGOS_AUTORIZAR` (exigido por `cargos_routes.py`) pertenece al módulo `CARGOS`, no a `cava_socios.cargos`.
Propuesta R1: restaurar los 7 a la preimagen exacta con precondición, conteo esperado = 7, bitácora y reversión (anexo SQL). Revisores: SEC_RBAC, propietario Tablajería, propietario Cava Socios.

## 2. Clasificación validada (RolID 6, 3,600 filas)
| Tipo | Subclase | Filas | Propuesta |
|---|---|---|---|
| Sin cambio | — | 118 | Conservar |
| Nuevas | Exigidas por el código | 18 | R2 Conservar (Máxima 17) + bitácora |
| Nuevas | Existen en otro rol | 4 | R2 Conservar |
| Nuevas | Sin uso ni precedente | 3,356 | R4 Revertir (borrar por ID) |
| Reactivadas | Exigidas por el código | 38 | R2 Conservar con visto bueno del dominio |
| Reactivadas | Existen en otro rol | 37 | R5 Revisión individual por dominio (posible revocación intencional) |
| Reactivadas | Sin uso | 22 | R4 Revertir (volver a Activo 0 / preimagen) |
| Reactivadas con control eliminado | Doble autorización | 7 | R1 Restaurar (prioridad crítica) |
| Modificadas sin reactivar | — | 0 | — |
Total: 3,600 · Catálogo nuevo (13 módulos, 4 acciones): exigido por el código → conservar, confirmar propietarios. SUPERADMIN conserva los 86 permisos exigidos y no pierde controles transversales.

## 3. Remediación individual y verificable (nada ejecutado)
| Paso | Alcance | Verificación | Reversión | Aprobación |
|---|---|---|---|---|
| R1 | 7 filas | 7 con RA 1 / Nivel 2; guard 86/86 | Script incluido | SEC_RBAC + Tablajería + Cava |
| R2 | 60 filas conservadas | Registro en `Usuario_RBAC_Bitacora` | N/A | SEC_RBAC |
| R3 | Cuentas (sección 4) | Rol retirado por cuenta | Reasignar rol | SEC_RBAC + titular |
| R4 | 3,378 filas sin uso (por ID del anexo) | Conteo exacto por clase; guard 86/86 | Reinsertar desde preimagen/IDs | SEC_RBAC |
| R5 | 37 filas, una decisión por dominio | Decisión registrada por fila | Preimagen | Dueños de dominio |
Cada paso: respaldo previo, transacción, precondición, conteo esperado, bitácora; ejecutor distinto del aprobador.

## 4. Cuentas privilegiadas en SQL compartido con Producción
| UsuarioID | Cuenta | Estado | Propuesta individual |
|---|---|---|---|
| 8 | ricardo@edarsa.com.mx | Activa, sin MFA | Conservar SUPERADMIN; activar MFA |
| 3 | carlosruz@edarsa.com.mx | Activa, sin MFA | Confirmar necesidad; activar MFA |
| 1 | admin@edarsa.com | Activa, genérica | Retirar SUPERADMIN o desactivar |
| 22 | qa.superadmin@edarsa.com | Activa, QA | Retirar SUPERADMIN; recrear en QA aislado |
| 37 | qa9882@e.mx | Activa, QA, sin PublicUUID | Retirar SUPERADMIN; desactivar |
| 2, 18, 19 | admin@inventario.com, superadmin@test.com, superadmin2@test.com | Inactivas con rol | Retirar asignación |

## 5. M0 — Dependencia del guard RBAC
- `validate_rbac_permission_coverage.py` exige `SUSER_SNAME()='HRLectura'` (db_owner/securityadmin) para la verificación SQL, que además solo corre con `EDARSAHUB_VERIFY_SQL_RBAC_GUARD=1`.
- Propuesta (revisión DBA + SEC_RBAC): identidad esperada configurable con valor por defecto `HUB_Auditor_SQL` (solo `db_datareader`), fallo cerrado si la identidad tiene `db_owner`, `db_securityadmin` o `db_ddladmin` (verificable con `IS_ROLEMEMBER`), y ejecución obligatoria en certificación de código. Requiere que DBA entregue la credencial de `HUB_Auditor_SQL` al Worker (cambio de credenciales: autorización específica).
- QA aislado: sin cambios; requisitos en `memory/M4_M0_MANIFIESTO_Y_DIAGNOSTICO_20261223.md` §5.

## 6. M4 — Convergencia (HEAD local d2a510c3 vs remoto 96c19263)
- `d2a510c3` (github@emergent.sh, auto-commit de plataforma) solo elimina la línea `git` de `.emergent/system_deps.txt`.
- Decisión: **no integrar** (eliminaría `git` del canónico, del que depende el Worker); **no revertir** (es comportamiento recurrente de la plataforma); preservado en Preview. La integración de este expediente es disjunta de esa ruta, permitida por el guard de divergencia.
- Riesgo recurrente: cada turno de agente puede generar un auto-commit similar; regla: integrar por contenido y excluir `.emergent/system_deps.txt`.

## 7. Pruebas preexistentes fallidas (no contabilizadas como aprobadas)
| Prueba | Síntoma | Propietario | Criterio de resolución |
|---|---|---|---|
| `test_worker_gate19_sql_dispatch_authorization.py::test_native_sql_records_two_validations_and_only_calls_intercepted_executor` | `quality_gate == 'FAIL'` | SQL_MIGRATION (Gate19) | PASS en HEAD canónico sin red ni SQL; confirmar si el contrato de dispatch cambió o la prueba quedó obsoleta |
| `test_worker_mcp_dev_ingress_gate_b.py::test_development_mutation_builds_valid_v2_job_and_publishes_once` | `expected_mcp_tree is None` | WORKER_INGRESS / MCP | PASS; árbol MCP esperado resoluble en el repositorio de prueba |
| `test_worker_operational_parity_rbac_knowledge_align3.py::test_m05_rbac_authorized_and_unauthorized_fail_closed_before_publish` | `REPAIR_PUBLICATION_JOB_MISMATCH` | WORKER_CONTROL_PLANE (repair publication) | PASS; job de publicación de reparación coincide con el esperado |
Las 3 fallan igual en la versión anterior a los cambios E1 (verificado en copia aislada de `6de07d6` y con la versión de GitHub).

## 8. Knowledge Loop
Lección reutilizada: `LESSON-P0-SQL-TECHNICAL-IDENTITY-SEGREGATION-AND-QA-ISOLATION` — se incorpora la eliminación inadvertida de 7 controles de doble autorización y la regla de preservación. Estado: `RESOLUCION_PENDIENTE`.
