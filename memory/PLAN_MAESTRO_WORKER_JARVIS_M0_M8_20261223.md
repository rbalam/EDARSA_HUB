# Plan maestro — Evolución integral de Universal Worker V4 y JARVIS (macromultibloques M0–M8)

Fecha: 2026-12-23 · Base: `memory/INVENTARIO_CAPACIDADES_WORKER_JARVIS_20261223.md` · Evidencia: solo lectura en Preview.
Restricciones del GO: sin Producción, sin DOGHAUS 8018, sin credenciales, sin permisos sensibles, sin infraestructura/jobs/contratos duplicados.

## 1. Línea base medible (criterio de éxito)
| Indicador | Valor actual | Meta |
|---|---|---|
| Expedientes Control Plane | 1053 | — |
| `ESCALATED_HUMAN_REQUIRED` | 184 (17 %) | < 5 % con causa, dueño y acción |
| `UNASSIGNED_NO_EXECUTOR` | 21 | 0 |
| `RETURNED_TO_SOURCE` | 231 | reducir 50 % |
| `QUEUED_IN_TARGET_DOMAIN` | 77 | antigüedad < 24 h |
| Locks Git abandonados (`git-writer.lock.stale.*`) | 54 | 0 con limpieza gobernada |
| Commits locales sin integrar | 4 | 0 sostenido |
| Perfiles QA SQL operativos | 0 de 3 | 3 de 3 |
| Logins técnicos con `db_owner` usados por agentes | 2 (HRLectura, HUB_Escritura) | 0 |
| Pruebas backend | 1005 archivos | + guard RBAC, lint, HTTP QA |
| Certificaciones `CERTIFIED_FUNCTIONAL` reales | 0 en DOGHAUS 8017 | 1 (caso de aceptación) |

## 2. Matriz de brechas por dominio
| Dominio | Capacidad disponible | Brecha | Bloque |
|---|---|---|---|
| Infra / DBA | Gate `LAB-EDARSAHUB-QA-DBA`, diagnóstico DBA Infra | EDARSAHUB_QA inexistente; sin ruta privada; sin atestación | M0 |
| Seguridad SQL | `HUB_Lectura`, `HUB_Auditor_SQL` (solo `db_datareader`) existen | Agentes usan `HRLectura` (db_owner+securityadmin) | M0 |
| SEC_RBAC | Perfil `SEC_RBAC_SQL_PERMISSION_MATRIX_READONLY`, Máxima 17 | Guard de catálogo no integrado; 39 expedientes | M2, M6 |
| Git / Worker | Divergence guard, gate chain, 5 etapas de certificación | 4 commits sin integrar; confianza por correo del autor | M4 |
| Calidad | pytest, py_compile, frontend_build, repository_contract_audit | Sin lint (ruff/oxlint) como check | M2 |
| Certificación funcional | `API_LOCAL_HEALTH_TEST`, `qa_stress_isolated_load` | Sin HTTP/UI autenticado en QA aislado | M3 |
| SQL gobernado | `SQL_MIGRATION_DEVELOPMENT`, `WORKER_SQL_BACKFILL_DEVELOPMENT`, Gate19 | Sin credenciales de migración, sin QA, sin revisión DBA | M5 |
| Coordinación | 1053 handoffs, `plan_jarvis_handoff()`, `CONTINUE_PENDING_BY_ID` | 21 sin ejecutor; 184 escalados | M6 |
| JARVIS | Política R0–R5, planificación de handoffs (sesión concurrente) | Sin propuestas de job verificables; MCP/OAuth incompletos | M7 |
| MCP / OAuth | `/api/mcp` → 401 (correcto) | Metadatos OAuth → 503; `/.well-known` raíz → 404; Producción 502 | M7 |
| Knowledge Loop | Lecciones + Máxima 17 (sesión concurrente) | Sin enlace automático lección ↔ prueba de regresión | M8 |
| Comercial, Inventarios, Compras, RH, Finanzas, Scheduler | Perfiles SQL solo lectura, suites fijas | Certificación funcional depende de M3/M5 | M3, M5 |

## 3. Plan por macromultibloques
Regla de paralelismo: un bloque avanza en paralelo solo si no comparte archivos ni dominio de conflicto (`GLOBAL_GIT_WRITER`) y tiene autorización vigente.

### M4 — Git y concurrencia (primero: desbloquea todo lo demás)
1. Inventariar commits locales por archivo y propietario (sesión concurrente, E1, plataforma). ✔ hecho (solo lectura).
2. Reconciliación por contenido, no por autor: manifiesto con diff origin..HEAD, SHA-256 por archivo, dominio propietario y resultado de pruebas; firmado vía Gate (aprobación humana). El Worker publica solo lo atestado.
3. Limpieza gobernada de los 54 locks abandonados (verificar PID inexistente y antigüedad, con registro).
4. Regla preventiva: sesiones de agente que editen `/app` declaran sus rutas; el Worker rechaza integración si hay escritor activo en las mismas rutas.
- Aceptación: `ab=0 0` sostenido 24 h; ningún commit integrado sin manifiesto; locks stale = 0.
- Dueños: Worker Control Plane + dueño de la sesión concurrente + aprobación humana.

### M0 — Seguridad e infraestructura
1. DBA: crear EDARSAHUB_QA en servidor separado con ruta IPv4 privada; emitir atestación `LAB-EDARSAHUB-QA-DBA`.
2. DBA: identidad de agentes para lectura = `HUB_Lectura`/`HUB_Auditor_SQL`; retirar `HRLectura` y `HUB_Escritura` como identidad habitual (quedan solo para cambio controlado).
3. DBA: login de migración dedicado solo en QA (`EDARSAHUB_MIGRATION_*`), sin acceso a EDARSAHUB canónica.
4. Configurar `EDARSAHUB_PRODUCTION_SQL_HOST/DATABASE` como referencia de bloqueo.
- Aceptación: `evaluate_dba_infra_runtime_readiness()` → `development_executor_operational=true`, `shared_production_risk=false`, 3/3 perfiles QA.
- Fuera de este GO: cambio de credenciales (requiere aprobación específica).

### M1 — Capacidades de inspección
1. Nuevo check acotado de inspección de repositorio reutilizando `repository_contract_audit`: búsqueda por patrón, AST, `git log`/`blame` en rutas permitidas, con redacción de secretos y límite de salida.
2. Perfiles SQL de contratos (esquema, índices, FKs) sobre `HUB_Auditor_SQL`, reutilizando `sql_readonly_audit`.
- Aceptación: pruebas herméticas de redacción (ningún valor de `.env` en salida) y de límites.

### M2 — Calidad preventiva
1. Integrar guard RBAC (job listo `RBAC-SUPERADMIN-CATALOG-GUARD-R1-20261223`).
2. Agregar checks `ruff` (F821/F811/F402) y `oxlint` (no-undef) al catálogo de checks del bridge y dispatcher.
3. Ejecutarlos en `FRONTEND_BUILD_CERTIFICATION` y en jobs de código.
- Aceptación: un job con import faltante o variable no definida queda `NOT_CERTIFIED`.

### M3 — Certificación funcional
1. Check HTTP autenticado contra QA aislado con cuenta de prueba de permisos mínimos (no SUPERADMIN).
2. Check de interfaz (Playwright) para flujos definidos; primer caso: DOGHAUS 8017 en QA con datos sintéticos.
3. `CERTIFIED_FUNCTIONAL` solo con evidencia HTTP/UI real.
- Depende de: M0 (QA) y M4.

### M5 — Cambios SQL gobernados (diseño, no habilitación)
1. Extender `SQL_MIGRATION_DEVELOPMENT` para cambios de datos de catálogo en QA: respaldo previo, filas esperadas, reversión firmada, auditoría posterior.
2. Clasificación de riesgo por dominio y sensibilidad (no por número de filas).
3. Revisión independiente DBA + seguridad antes de habilitar.
- Base compartida con Producción: sin escritura del Worker.

### M6 — Coordinación por dominio
1. Asignar ejecutor a los 21 expedientes `UNASSIGNED_NO_EXECUTOR` reutilizando capacidades compatibles.
2. Clasificar los 184 escalados: causa, dueño, acción concreta; cerrar duplicados como `SUPERSEDED`.
3. Mapa dominio → dueño → capacidad → autorización vigente.

### M7 — Planificación inteligente de JARVIS
1. JARVIS genera propuestas `worker-job.v2` validadas por `universal_job_bridge.validate` antes de enviarlas; Control Plane valida alcance; humano aprueba lo sensible.
2. Prohibido: autoautorización, terminal libre, ampliar privilegios, publicar en Producción.
3. MCP/OAuth: diagnóstico autorizado del 503 de metadatos OAuth y 404 de `/.well-known` raíz; Producción 502 mediante el procedimiento de diagnóstico de despliegue.

### M8 — Knowledge Loop
1. Cada lección verificada enlaza su prueba de regresión.
2. Máxima 17 como criterio de aceptación en M2 (guard RBAC).

## 4. Dependencias y propietarios
| Bloque | Depende de | Dueño | Aprobación |
|---|---|---|---|
| M4 | — | Worker Control Plane + sesión concurrente | Humana (manifiesto) |
| M0 | — | DBA / infraestructura | Humana + DBA |
| M1 | M4 | Worker | Por macromultibloque |
| M2 | M4 | Worker / SEC_RBAC | Por macromultibloque |
| M3 | M0, M4 | Worker + QA | Por macromultibloque |
| M5 | M0 | Worker + DBA + Seguridad | Revisión independiente |
| M6 | M4 | Control Plane | Por macromultibloque |
| M7 | M2, M6 | JARVIS + Control Plane | Humana para R3+ |
| M8 | M2 | Knowledge Loop | Por macromultibloque |

## 5. Riesgos
| Riesgo | Mitigación |
|---|---|
| Integrar trabajo ajeno sin propietario | Manifiesto por contenido y aprobación (M4) |
| Escritura accidental en base compartida | Worker sin escritura canónica; bloqueo por referencia de Producción (M0/M5) |
| Agentes con `db_owner` | Identidad `HUB_Lectura` (M0) |
| Reintentos improductivos | Diagnóstico de bloqueo de infraestructura y clasificación de escalados (M6) |
| Autoampliación de JARVIS | Política R0–R5 y validación independiente (M7) |
| Certificar por compilación | `CERTIFIED_FUNCTIONAL` solo con HTTP/UI (M3) |

## 6. Evidencia actual (honesta)
| Elemento | Implementado | Integrado | Certificado código | Certificado funcional |
|---|---|---|---|---|
| Coordinación JARVIS/Control Plane (sesión concurrente) | Sí | No | Suite local 5/5 | No |
| Guard RBAC SUPERADMIN | Sí (fuera del repo) | No | 2/2 local | No |
| Fix lint 9 archivos + RhNominas | Sí | No | ruff/oxlint OK | No |
| SUPERADMIN 3600/3600 (cambio controlado) | Sí (SQL) | N/A | Consulta estricta PASS | Pendiente UI |
| QA aislado / SQL gobernado | No | — | — | — |

## 7. Comparación de alcance
| Área | Antes | Después (al completar M0–M8) |
|---|---|---|
| SQL | Solo lectura con login `db_owner`; migración no operativa | Lectura con `db_datareader`; cambios en QA aislado con Gate19 |
| Calidad | Compilación y pytest | + lint, guard RBAC, arquitectura |
| Certificación | Código | Código + HTTP/UI real en QA |
| Git | Bloqueos por autor y commits automáticos | Reconciliación por contenido atestado |
| JARVIS | Asesor | Planificador de jobs validados, sin ejecución |
| Coordinación | 184 escalados, 21 sin ejecutor | Escalados con causa/dueño/acción; 0 sin ejecutor |

## 8. Corte de continuidad P0 M0–M8 (2026-12-23 · M0 prioritario, M4 en paralelo, modelo por capas en M0 y M6)

- **Reglas del corte:** se conserva la numeración original **M0–M8**; se reutilizan evidencias y expedientes existentes sin duplicidades; **cero modificaciones en Producción** (`production_touched=false`); **no se habilitan nuevas capacidades de escritura** (M3/M5 permanecen bloqueados) hasta acreditar los requisitos de seguridad y aislamiento de **M0**.

### 8.1 Estado verificado de M0 (Prioridad #1 — Seguridad, identidades técnicas SQL y QA aislado)
- **Aislamiento `EDARSAHUB_QA` (verificado en vivo en `ns559627` vía `HRLectura`, solo lectura):** `EDARSAHUB_QA` **no existe** (`EDARSAHUB`, `HR2020`, `MODELO`, `TESTINVENTARIO` coexisten en la instancia compartida). `evaluate_dba_infra_runtime_readiness()` confirma `development_executor_operational=false`, `shared_production_risk=true`, `0/3` perfiles QA operativos (`ENVIRONMENT_MISMATCH`, `QA_DATABASE_UNVERIFIED`, `PRIVATE_ROUTE_NOT_PROVISIONED`) y `/run/secrets/edarsahub_dba_registry_host=MISSING`.
- **Privilegios SQL efectivos (verificado en vivo):** `HRLectura` sigue en `db_owner`/`db_securityadmin`/`db_ddladmin`/`db_accessadmin`/`db_backupoperator`/`db_datawriter`/`db_datareader` en `EDARSAHUB` (y `db_owner` en `HR2020`); `HUB_Escritura` sigue en `db_owner`/`db_securityadmin`/`db_ddladmin`/`db_accessadmin`/`db_datawriter`; `HUB_Auditor_SQL` conserva únicamente `db_datareader`; `HUB_App` aún no existe.
- **Inventario estático de dependencias por identidad SQL para revisión DBA (M0 criterio #3):**
  - `34` archivos referencian literalmente `HRLectura` (guards, auditorías solo lectura, fábricas de conexión y `agent_harness`) que transicionarán a identidad configurable (`HUB_Auditor_SQL` por defecto cuando DBA entregue credenciales).
  - `16` archivos usan el perfil `writer` (`edarsahub_writer_connection` / `EDARSAHUB_SQL_WRITER_*`).
  - `11` archivos ejecutan procedimientos almacenados (`EXEC dbo.sp_*`), confirmando que `HUB_App` requerirá `GRANT EXECUTE` en Fase A de `M0_PROPUESTA_NORMALIZACION_CUENTAS_20261223.sql`.
  - `0` archivos del backend escriben en `HR2020` (`4` referencias son exclusiones de staging `WHERE Fuente != 'MPro_HR2020'`, mapeo de empresa o lecciones), respaldando el retiro de `db_owner`/`db_datawriter` de `HRLectura` en `HR2020` (Fase B, sujeto a confirmación DBA de procesos externos).
  - `59` archivos contienen patrones DDL (mayoritariamente scripts históricos en `backend/migrations/*`; el DDL en runtime queda bloqueado por `sql_environment_isolation.is_runtime_ddl_allowed()`).
- **Guard preventivo RBAC endurecido en solo lectura (`scripts/agent_guardrails/validate_rbac_permission_coverage.py`):** acepta `HUB_Auditor_SQL` y `HRLectura` vía allowlist configurable (`EDARSAHUB_RBAC_GUARD_ALLOWED_LOGINS`), consulta `IS_ROLEMEMBER` en solo lectura para reportar `privileged_roles_detected` y `least_privilege_compliant`, e incorpora compuerta `--strict-least-privilege` fail-closed para acreditación M0. Hoy verifica `86/86` PASS en catálogo `SUPERADMIN` con `least_privilege_compliant=false` evidenciado.
- **Incidente `INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223` (ABIERTO):** los 7 controles de doble autorización de R1 (`101, 112, 123, 130, 138, 300, 325`) siguen pendientes de restauración en `EDARSAHUB`.

### 8.2 Revisión del modelo de gobierno por capas (parte de M0 y M6)
- Implementado en `657c152af2` (`GOV-LAYERED-AUTHORIZATION-MODEL-R1-20261223`, `change_risk.py`, `r1_restore.py`, `R1Panel.jsx`), probado en entorno controlado (`23/23` PASS), **NO certificado** y con **Máxima 18 preparada y no incorporada** (`memory/REVISION_MODELO_AUTORIZACIONES_R1_20261223.md`).
- Fail-closed verificado: en SQL compartido rige exclusivamente `VIGENTE_PRODUCCION`; `CAPAS` solo se activa cuando `evaluate_dba_infra_runtime_readiness()` acredita `EDARSAHUB_QA` aislado (M0).
- Se incorpora la solicitud preparada `M0-M6-LAYERED-GOVERNANCE-MODEL-SECRBAC-REVIEW` (solo lectura, `auto_dispatch=false`) en `memory/F3_HANDOFF_REQUESTS_DBA_SECRBAC_20261223.json` para su presentación desde **Worker Console → Revisiones** junto con `M0-DBA-REVIEW` y `R1R5-SECRBAC-REVIEW`, cubriendo tanto el modelo por capas (M0) como la granularidad del guard de ciclos de handoffs (M6, `memory/MATRIZ_HANDOFFS_ESCALADOS_Y_CICLOS_20261223.md`).

### 8.3 Estado verificado de M4 (en paralelo — Convergencia Git, Worker, JARVIS y MCP)
- **Convergencia en vivo:** `HEAD = origin/Edarsahub_Desarrollo = origin/mirror/emergent-live` (`ab = 0 0`), `overall_autoconverged=true`, Worker/Mirror/Backend/MCP alineados; `/health` operativo; `/api/mcp` fail-closed `401` con `WWW-Authenticate` + `resource_metadata`.
- **Cierre de brecha M4 verificada:** `test_mb_p0_07_system_deps_clean_for_production` valida el blob canónico `HEAD:.emergent/system_deps.txt` cuando existe el drift esperado de Preview mientras conserva el fallo cerrado en worktree vacío o contaminado con paquetes GUI (`release_manifest.py` intacto).
- **Indicadores observados pendientes de atención gobernada (sin borrar manualmente):** `57` copias forenses `git-writer.lock.stale.*` (0 PIDs vivos, 0 lock activo), `/app` al `81.14%` (`WARNING` < umbral preventivo `85%`), `1055` expedientes de Control Plane (`186` `ESCALATED_HUMAN_REQUIRED`, `21` `UNASSIGNED_NO_EXECUTOR`, `8` bloqueantes de las revisiones preparadas), y `3` pruebas preexistentes con dueño identificado (`test_worker_gate19_sql_dispatch_authorization`, `test_worker_mcp_dev_ingress_gate_b`, `test_worker_operational_parity_rbac_knowledge_align3`).
