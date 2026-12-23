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
