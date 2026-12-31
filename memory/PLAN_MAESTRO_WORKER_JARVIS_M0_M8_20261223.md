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

### M2 — Calidad preventiva y no regresión funcional transversal
1. Integrar guard RBAC canónico (`scripts/agent_guardrails/validate_rbac_permission_coverage.py`, integrado en `ed5582cc4b`).
2. Agregar checks `static_lint` (ruff `F,E9` + oxlint `no-undef`/`jsx-no-undef` comparando contra `base_sha`, fallando solo ante errores nuevos y fail-closed si falta la herramienta) e `impact_analysis` (consumidores por import, tabla SQL, endpoint backend→frontend y contratos compartidos, con suites sugeridas de regresión) al catálogo de checks del bridge y dispatcher (en curso vía `WORKER-PHASE1-LINT-IMPACT-REGRESSION-CONVERGENCE-R1-20261223`).
3. Ejecutarlos en `FRONTEND_BUILD_CERTIFICATION` y en jobs de código según matriz de criticidad (CRÍTICA/ALTA exige lint + impacto + pytest de dominio y consumidores; MEDIA exige lint + build + `validate:navigation`; BAJA exige `git_diff_check`).
4. Propuesta de obligatoriedad para revisión del propietario de `WORKER_CONTROL_PLANE`: exigir `static_lint` e `impact_analysis` en todo job `MUTATION` que modifique `.py`/`.js`/`.jsx` (actualmente opt-in para no interrumpir sesiones concurrentes).
- Aceptación: un job con import faltante, variable no definida, error de lint nuevo o regresión en consumidores queda `NOT_CERTIFIED`.

### M3 — Certificación funcional y compuerta de no regresión transversal (Máxima 19 candidata)
1. Check HTTP autenticado contra QA aislado con cuenta de prueba de permisos mínimos (no SUPERADMIN).
2. Check de interfaz (Playwright) para flujos definidos; primer caso: DOGHAUS 8017 + consumidores transversales (`comercial_v2` / Tablero Ejecutivo) en QA aislado con datos sintéticos.
3. Compuerta obligatoria `regression_gate` en el resultado de toda integración: reporta pruebas aprobadas/fallidas/no ejecutadas, lint nuevo vs preexistente, consumidores sin validar y estado `functional_certification` (`REGRESION_NUEVA_SIN_RESOLVER`, `PRUEBAS_NO_EJECUTADAS`, `FUNCIONALIDAD_NO_VALIDADA`, `VALIDACION_FUNCIONAL_EJECUTADA`). La compilación y las pruebas unitarias **no constituyen certificación funcional**.
4. `CERTIFIED_FUNCTIONAL` solo se permite con evidencia HTTP/UI real ejecutada en QA aislado, cero regresiones nuevas y cero consumidores pendientes de validar.
5. **Propuesta de Máxima de Oro 19 (PREPARADA, NO incorporada aún al documento canónico):**
   > **Máxima 19 — No regresión funcional transversal.** Ninguna mejora o reparación podrá considerarse certificada si provoca la pérdida, degradación o alteración no autorizada de otra funcionalidad. Toda modificación deberá preservar los contratos canónicos, declarar su impacto sobre los dominios consumidores y superar las pruebas de regresión correspondientes. La compilación y las pruebas unitarias no constituyen certificación funcional.
   - Compuerta de promoción: se incorporará a `docs/EDARSAHUB_MAXIMAS_INQUEBRANTABLES.md` y pasará a estado certificado en el Knowledge Loop únicamente tras revisión independiente y validación funcional real en QA aislado (M3), respetando el orden normativo posterior a la compuerta de la Máxima 18 candidata.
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
3. Compuerta de promoción de Máximas candidatas (sin adelantar incorporación al documento canónico): **Máxima 18** (gobierno por capas, sujeta a M0 QA aislado + revisiones `SEC_RBAC` y `WORKER_CONTROL_PLANE`) y **Máxima 19** (no regresión funcional transversal, ligada a `LESSON-P0-CROSS-DOMAIN-FUNCTIONAL-REGRESSION-DOGHAUS-TABLERO-20261223`, sujeta a revisión independiente y M3 en QA aislado).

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

## 9. Corte de recuperación de sesión AGY, certificación recuperada y reconciliación concurrente (2026-12-23)

- **Reglas del corte:** sin republicar jobs existentes ni repetir pruebas certificadas; preservación íntegra de todos los trabajos concurrentes; **cero modificaciones en SQL compartido, credenciales, DOGHAUS 8018 ni Producción** (`production_touched=false`, `doghaus_8018_touched=false`).

### 9.1 Evidencia recuperada y certificación cerrada de `P0-M0-M4-M6-CONTINUITY-SECURITY-CONVERGENCE-R1-20261223`
- **Commit integrado:** `ed5582cc4bd2868df8e3c865351defed9028ba25` en `origin/Edarsahub_Desarrollo` y `origin/mirror/emergent-live` (`quality_gate=PASS`, `tests=PASS` con `30 passed, 1 skipped`, `production_touched=false`).
- **Causa del retraso temporal en `PENDING_AUDIT_EVIDENCE` (95%):** timeouts transitorios de 30s al clonar GitHub en `universal_job_result_publisher.py` entre `18:47Z` y `18:54Z` durante picos concurrentes de ejecución.
- **Evidencia terminal recuperada sin republicar ni re-ejecutar pruebas:**
  - Pasada 1 (`18:55:53Z`, `origin/worker/results` commit `365e9d735946e5a196be8569adb3ddd196a51622`): publicación inicial `PENDING_AUDIT_EVIDENCE` (95%) + atestación SHA-bound.
  - Pasada 2 (`18:56:55Z`, `origin/worker/results` commit `c5fd6b9f908c00a34ea6e3a2dfa2873af329b100`): promoción automática a **`CERTIFIED`** (`percent_complete=100`, `work_completion=COMPLETE`, `certification_basis=SHA_BOUND_ATTESTATION_PLUS_ARTIFACT_CONVERGENCE`, `certified_source_sha=ed5582cc4bd2868df8e3c865351defed9028ba25`, `converged_head=ed5582cc4bd2868df8e3c865351defed9028ba25`).

### 9.2 Reconciliación y estado real del trabajo concurrente `GOV-CONSOLIDATION-M1-M5-R1-20261223`
- **Estado real verificado:** `BLOCKED` / `NOT_CERTIFIED` (`0%`), resultado publicado en `origin/worker/results` commit `f3eb823846fbe84f2459e31f180d30daf405085d`.
- **Causa exacta verificada:** `CONCURRENT_SCOPE_CONFLICT:expected=c98ef5ada22ac3b71d97437afd21b64cfa29d0f7:actual=ed5582cc4bd2868df8e3c865351defed9028ba25:paths=memory/F3_HANDOFF_REQUESTS_DBA_SECRBAC_20261223.json,memory/PRD.md`.
- **Trabajo preservado íntegro (0 pérdida):** los **15 archivos** (+1,695/−21 líneas) siguen intactos en la rama local `agent/worker/GOV-CONSOLIDATION-M1-M5-R1-20261223` (`3a6a81d24309ae89bb1b9a44c14f107ec7c84c66`) y en `.git/universal-worker-queue/rejected/GOV-CONSOLIDATION-M1-M5-R1-20261223.json`, cubriendo: evaluación `qa_isolation_readiness()` en 4 pilares (M1), solicitudes M2 de revisión independiente a `SEC_RBAC` y `WORKER_CONTROL_PLANE`, extensión del clasificador único `change_risk.py` a 9 dominios BOS en modo advisory (M3), `governance_notifications.py` reutilizando `NotificationOrchestratorService`/SLA/Scheduler (M4), compuerta `maxima_18_promotion_gate` + evidencia `memory/M1_M5_CONSOLIDACION_GOBIERNO_EVIDENCIA_20261223.md` + `backend/tests/test_governance_consolidation_m1_m5.py` (M5).
- **Matriz de reconciliación 3-vías (sin sobrescribir trabajos concurrentes):**
  - `ed5582cc4b` (`P0-M0-M4-M6`, `CERTIFIED` 100%): modificó `memory/F3_HANDOFF_REQUESTS_DBA_SECRBAC_20261223.json` y `memory/PRD.md`.
  - `WORKER-PHASE1-LINT-IMPACT-REGRESSION-CONVERGENCE-R1-20261223` (sesión concurrente activa en `/app` con 16 archivos en borrador sobre `ed5582cc4b`, evidencia `memory/FASE1_NO_REGRESION_M1_M2_M4_20261223.md`): modifica `backend/modules/worker_console/governance_routes.py`, `docs/agent-governance/lessons/ARCHITECTURAL_FAILURES_AND_LESSONS.md`, `memory/PRD.md` y `tools/mirror_sync/worker_repair_auto_loop.py` además de los 12 archivos nuevos/propios de M1/M2/M4.
  - `GOV-CONSOLIDATION-M1-M5-R1-20261223` (`3a6a81d243`): comparte **5 archivos** con los dos frentes anteriores (`F3_HANDOFF_REQUESTS_DBA_SECRBAC_20261223.json`, `PRD.md`, `governance_routes.py`, `ARCHITECTURAL_FAILURES_AND_LESSONS.md`, `worker_repair_auto_loop.py`) y tiene **10 archivos propios disjuntos** (`change_risk.py`, `governance_notifications.py`, `governance_review.py`, `PostReviewAlert.jsx`, `sla_job.py`, `notifications/schemas.py`, `template_service.py`, `test_governance_consolidation_m1_m5.py`, `M1_M5_CONSOLIDACION_GOBIERNO_EVIDENCIA_20261223.md`, `REVISION_MODELO_AUTORIZACIONES_R1_20261223.md`).
- **Ruta segura de integración posterior (sin republicar R1):** (1) permitir el cierre de `WORKER-PHASE1-LINT-IMPACT-REGRESSION-CONVERGENCE-R1-20261223` preservando sus 16 archivos intactos; (2) construir sucesor reconciliado `GOV-CONSOLIDATION-M1-M5-R2` sobre el `HEAD` resultante integrando los 5 archivos compartidos sin perder ninguna solicitud de `F3_HANDOFF_REQUESTS_DBA_SECRBAC_20261223.json`, ninguna lección del Knowledge Loop ni ningún endpoint de `governance_routes.py`.

### 9.3 Continuación P0 de M0 y M4 (estado verificado al corte)
- **M0 (Prioridad #1 — Seguridad, QA aislado e identidades SQL):**
  - `evaluate_dba_infra_runtime_readiness()` confirma en vivo: `runtime_environment=preview`, `development_executor_operational=false`, `shared_production_risk=true`, `canonical_dba_mount=MISSING`, `0/3` perfiles QA operativos (`ENVIRONMENT_MISMATCH`, `QA_DATABASE_UNVERIFIED`, `PRIVATE_ROUTE_NOT_PROVISIONED`).
  - Las 3 solicitudes preparadas en `memory/F3_HANDOFF_REQUESTS_DBA_SECRBAC_20261223.json` permanecen `BLOQUEADA` en Worker Console → Revisiones por los 8 escalados previos (`HO-DBAINFRA-WORKERCONTROLP-C158D88EF0D10332` sobre `DBA_INFRA` y 7 escalados `SEC_RBAC -> WORKER_CONTROL_PLANE`), listos para decisión humana conforme a `memory/MATRIZ_HANDOFFS_ESCALADOS_Y_CICLOS_20261223.md`.
  - Se mantiene bloqueo estricto fail-closed: **0 pruebas con escritura sobre SQL compartido**, **0 cambios de credenciales/privilegios**, `VIGENTE_PRODUCCION` activo en R1 y M3/M5 bloqueados hasta acreditación `LAB-EDARSAHUB-QA-DBA`.
- **M4 (Prioridad #2 en paralelo — Convergencia Git, Worker, JARVIS y MCP):**
  - Salud verificada: `/health` HTTP `200` (`build_sha=ed5582cc4bd2868df8e3c865351defed9028ba25`), `/api/mcp` HTTP `401` fail-closed, `active_lock=false` (escritor Git libre), `58` copias forenses `git-writer.lock.stale.*` (pendiente archivo gobernado por job, sin borrado manual), `/app` al `81.89%` (`WARNING` < `85%`), `187` expedientes `ESCALATED_HUMAN_REQUIRED` (`8` bloqueantes).
  - Concurrencia preservada intacta: `WORKER-PHASE1-LINT-IMPACT-REGRESSION-CONVERGENCE-R1-20261223` (16 archivos locales en `/app`), rama `agent/worker/GOV-CONSOLIDATION-M1-M5-R1-20261223` (`3a6a81d243`), y claim activo externo `p0-comercial-opcion-a-builder` (`/tmp/edarsahub-p0-opcion-a-candidate-20261223`).
