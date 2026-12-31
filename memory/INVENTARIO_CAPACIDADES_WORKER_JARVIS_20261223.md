# Inventario de capacidades — Universal Worker V4 / JARVIS / Control Plane (2026-12-23)

Evidencia: lectura de código en Preview + `evaluate_dba_infra_runtime_readiness()` + suite hermética. Sin escritura SQL, sin Producción, sin 8018.

## 1. Capacidades existentes
| Componente | Capacidad | Estado |
|---|---|---|
| Worker | 6 acciones de archivo (replace_text, write_file, delete_file, insert_before/after, append_once) | Integrado |
| Worker | 11 checks (pytest, py_compile, frontend_build, git_diff_check, sql_readonly_audit, repository_contract_audit, ...) | Integrado |
| Worker | 14 modos operativos (READ_ONLY, SQL_MIGRATION_DEVELOPMENT, WORKER_SQL_BACKFILL_DEVELOPMENT, SERVER_REGISTRY_METADATA_UPDATE, resyncs, API_LOCAL_HEALTH_TEST, ...) | Integrado |
| Worker ingress | 37 perfiles SQL solo lectura, 23 suites pytest fijas | Integrado |
| Gate19 | Autorización SQL firmada, TTL, identidad, revalidación antes de preflight y antes de ejecutar | Integrado |
| SQL_MIGRATION_DEVELOPMENT | Archivo versionado + SHA-256, credencial dedicada, bloqueo de destino compartido con Producción | Integrado, NO operativo (sin credenciales ni QA) |
| QA DBA binding | Gate `LAB-EDARSAHUB-QA-DBA`: EDARSAHUB_QA en IPv4 privada, puertos ≠ 8017/8018, doble canal, SUPERADMIN, TTL 1–24 h | Integrado, NO operativo |
| JARVIS | Política gobernada: asesor R0/R1, consentimiento humano R3/R4, bloqueo R5, sin Producción ni ejecución comercial | Integrado |

## 2. Mejoras de la sesión concurrente (Jarvis + Control Plane, DOGHAUS 8017)
Máxima 17, 5 etapas de certificación (SUBMITTED → COMPLETE → INTEGRATED → CERTIFIED_CODE → CERTIFIED_FUNCTIONAL), GO no repetitivo (`repeat_go_not_required`), `plan_jarvis_handoff()` con bloqueadores accionables, avance gobernado de los handoffs SECRBAC y WORKERCONTROLP, registro Knowledge Loop.
- Suite `test_p0_jarvis_control_plane_coordination_doghaus8017.py`: 5/5 PASS.
- Estado: IMPLEMENTADO en Preview, NO INTEGRADO en GitHub (commits locales e99f622, 6130888, 5454242, f93b707).

## 3. Diagnóstico canónico de ejecución SQL (DBA Infra)
- `development_executor_operational=false`, `shared_production_risk=true`, perfiles QA soportados: 0.
- `LAB_EDARSAHUB_QA_SCHEMA_METADATA_V1` → `QA_DATABASE_UNVERIFIED` (LAB_ATTESTATION_MISSING).
- `SERVER_REGISTRY_EDARSAHUB_QA_V1` → `PRIVATE_ROUTE_NOT_PROVISIONED`.
- `DBA_INFRA_QA_PRIVATE_ROUTE_V1` → `ENVIRONMENT_MISMATCH` (Preview ≠ development).
- Base `EDARSAHUB_QA`: no existe en `ns559627`.
- Faltan: EDARSAHUB_MIGRATION_USER/PASSWORD/EXPECTED_USER, EDARSAHUB_PRODUCTION_SQL_HOST/DATABASE, EDARSAHUB_MIGRATION_ISOLATION_EVIDENCE_REF, montaje DBA `/run/secrets/edarsahub_dba_registry_host`.

## 4. Hallazgos de seguridad
- Login "solo lectura" `HRLectura` es `db_owner` en EDARSAHUB: la lectura no está limitada en la base. Requiere DBA (login de lectura real, db_datareader).
- Cambio SUPERADMIN 2026-12-23 hecho directo sobre la base compartida: registrado como cambio controlado en `/root/reconcile/CHG-RBAC-SUPERADMIN-20261223.md`.

## 5. Brechas y propietario
| Brecha | Propietario | Tipo |
|---|---|---|
| Servidor/base EDARSAHUB_QA aislada en red privada + atestación | DBA / infraestructura | Infraestructura |
| Login de lectura real y login de migración dedicado | DBA | Infraestructura |
| Integrar en GitHub los 4 commits locales (convergencia Git) | Dueño de la sesión concurrente + Worker | Reconciliación |
| Guard RBAC SUPERADMIN (Máxima 17, compuerta previa a liberación) | Worker | Job listo `/root/reconcile/RBAC-SUPERADMIN-CATALOG-GUARD-R1-20261223.json` |
| Check de lint (ruff/oxlint) en el Worker | Worker | Propuesta |
| Datos de prueba representativos para Preview | DBA + QA | Depende de EDARSAHUB_QA |
| Certificación funcional DOGHAUS 8017 | Usuario + verificación SQL | Prueba UI |
