# GO P0 — M4 (Git y concurrencia) y M0 (DBA y seguridad) · 2026-12-23
Todo en solo lectura. Sin publicar commits, sin cambiar credenciales ni privilegios, sin Producción, sin DOGHAUS 8018.
Anexos: `/root/reconcile/M4_LOCKS_STATE_20261223.json`, `/root/reconcile/M0_SQL_PRIVILEGES_PREIMAGE_20261223.json`, `/root/reconcile/M0_PROPUESTA_NORMALIZACION_CUENTAS_20261223.sql`.

## 1. Manifiesto M4 de integración
Estado Git al corte: `origin/Edarsahub_Desarrollo = 3948c0c9`, `HEAD = d9c28ad9` (padre: 3948c0c9), divergencia 1/0, árbol limpio.

### 1a. Commits ya reconciliados (no requieren publicación)
| Commit local | Autor | Estado | Evidencia |
|---|---|---|---|
| e99f622 | github@emergent.sh (plataforma) | Superado por 3948c0c9 | `system_deps.txt` en GitHub conserva `git` |
| 6130888 | github@emergent.sh (sesión JARVIS/Control Plane) | Contenido integrado | Archivos idénticos en 3948c0c9 |
| 5454242 | github@emergent.sh (mixto: JARVIS + E1 lint) | Contenido integrado | 14/14 archivos idénticos |
| f93b707 | worker-publisher@edarsahub.local | Contenido integrado y ampliado | 3948c0c9 añade lección `LESSON-P0-SHARED-SQL-RBAC-INTEGRITY-AND-SUPERADMIN-GOVERNANCE` |
Integrador: `worker@edarsahub.local`, job `P0-JARVIS-CONTROL-PLANE-RECONCILE-INTEGRATE-20261223-R1` (24 archivos, +2044/−41). 16/20 archivos idénticos byte a byte; los 4 distintos son ampliaciones del integrador (system_deps, lección, PRD, `worker_repair_auto_loop.py` +43). Ninguna pérdida de contenido.

### 1b. Pendiente de publicación (propietario: sesión E1)
| Archivo | SHA-256 (HEAD) | Cambio | Prueba |
|---|---|---|---|
| frontend/src/pages/cava-socios/SociosList.jsx | b90dbff3…2861797 | Import `CavaNavHeader` + `getEstatusColor` faltantes (pantalla rota) | oxlint 0 errores; parse OK; Preview compila |
| memory/PLAN_MAESTRO_WORKER_JARVIS_M0_M8_20261223.md | f26cb74d…ae8ea8 | Documento | N/A |
| memory/PRD.md | 3701ee56…831c18 | Bitácora | N/A |
Fuera del repo y listo: guard `RBAC-SUPERADMIN-CATALOG-GUARD-R1-20261223` (validate PASS, 2/2 local).

### 1c. Pruebas en HEAD
135 PASS / 2 FAIL en suites JARVIS, Gate19, MCP gate B y login. Las 2 fallas también ocurren en 6de07d6 (anterior a cualquier cambio E1): preexistentes.
- `test_worker_gate19_sql_dispatch_authorization::test_native_sql_records_two_validations_and_only_calls_intercepted_executor` (quality_gate FAIL)
- `test_worker_mcp_dev_ingress_gate_b::test_development_mutation_builds_valid_v2_job_and_publishes_once` (expected_mcp_tree None)
Dueños: SQL_MIGRATION / WORKER_INGRESS.

## 2. Inventario de cambios y propietarios
| Propietario | Alcance | Estado |
|---|---|---|
| Sesión JARVIS/Control Plane (ChatGPT vía MCP) | Coordinación handoffs, 5 etapas de certificación, GO no repetitivo, Máxima 17, lecciones | Integrado (3948c0c9) |
| Sesión E1 | Lint 9 archivos, RhNominas (integrados); SociosList + docs (pendiente) | Mixto |
| Plataforma Emergent | Auto-commits de cada paso de agente | Causa estructural de divergencia |
| Cambio SQL SUPERADMIN (E1) | 3 escrituras directas en base compartida | Clasificado por la sesión JARVIS como incidente `INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223`; pendiente decisión humana |

## 3. Estado verificable de bloqueos Git
- Bloqueo activo `git-writer.lock.d`: no existe. Escritor Git libre.
- 54 directorios `git-writer.lock.stale.*`: 54/54 con `owner_pid` inexistente, 0 en `processing`, antigüedad 1.2–96.6 días; 9 con `recovery_reason=OWNER_PID_DEAD`.
- Son copias forenses ya recuperadas por el Worker, no bloqueos. Ninguno protege ejecución activa. No se eliminó nada.
- Procesos vivos: control plane, 6 workers, dispatcher y publisher (ejecución en curso; no se interfirió).
- Propuesta: archivar (no borrar) los 54 en `maintenance/stale-lock-archive/` mediante job del Worker con lista exacta.

## 4. Matriz efectiva de privilegios SQL (ns559627)
| Principal | EDARSAHUB | Otras bases | Uso real |
|---|---|---|---|
| HRLectura | db_owner, db_securityadmin, db_accessadmin, db_ddladmin, db_backupoperator, db_datawriter, db_datareader | HR2020: **db_owner**; CENTRAL2020, EMPRESAS, tablajeria_mpro: db_datareader | Login por defecto de la app (`EDARSAHUB_SQL_USER`, 77 archivos; 155 módulos escriben con él), Worker, JARVIS y E1 |
| HUB_Escritura (login GptEscritura) | db_owner, db_securityadmin, db_accessadmin, db_ddladmin, db_datawriter | — | `edarsahub_writer_connection` (escritor canónico) |
| HUB_Lectura | db_datareader + INSERT/UPDATE/DELETE en 3 tablas `Compras_Inventarios_*_Sync` | — | Sin uso en código; probable Sync Agent externo (propietario por confirmar) |
| HUB_Auditor_SQL | db_datareader | — | Sin uso en código; candidato a identidad de agentes |
| sa | sysadmin (habilitado) | todas | Debe quedar solo para DBA |
Nivel servidor de HRLectura: sin sysadmin/securityadmin/CONTROL SERVER; VIEW ANY DATABASE = sí.

## 5. Estado del aislamiento QA
- `EDARSAHUB_QA`: no existe. `TESTINVENTARIO` y `MODELO` existen en la misma instancia que Producción: no aislados.
- La instancia aloja bases operativas reales (CENTRAL2020, HR2020, TABLAJERIA, DOGHOUSE, cavas_www…).
- Diagnóstico DBA Infra: `development_executor_operational=false`, `shared_production_risk=true`, 0/3 perfiles QA.
- Requisitos pendientes (DBA): servidor separado con IPv4 privada, base EDARSAHUB_QA, atestación `LAB-EDARSAHUB-QA-DBA`, login de migración solo en QA, referencia `EDARSAHUB_PRODUCTION_SQL_HOST/DATABASE`, evidencia de aislamiento, montaje `/run/secrets/edarsahub_dba_registry_host`.

## 6. Plan de normalización y reversión
Ver `M0_PROPUESTA_NORMALIZACION_CUENTAS_20261223.sql` (borrador, no ejecutado).
1. Fase A (aditiva): `HUB_App` (datareader+datawriter, sin owner/DDL/seguridad) para la app; `HUB_Auditor_SQL` para agentes; login de migración solo en QA.
2. Validación en Preview con la nueva identidad (smoke HTTP + suites) antes de retirar nada.
3. Fase B: retirar owner/seguridad/DDL de HRLectura y HUB_Escritura; retirar db_owner de HRLectura en HR2020; documentar HUB_Lectura; restringir `sa`.
4. Reversión: script incluido que restaura la preimagen exacta.

## 7. MCP — fallos conciliados
| Entorno | Endpoint | Resultado | Interpretación |
|---|---|---|---|
| Preview público | /api/mcp | 401 + `WWW-Authenticate` con `resource_metadata` | Correcto |
| Preview público | metadatos recurso y servidor OAuth | 200 | Correcto |
| Preview local (localhost) | metadatos | 503 `temporarily_unavailable` | Correcto: fail-closed sin origen HTTPS público |
| Raíz `/.well-known/...` | todos | HTML del frontend | El ingress solo envía `/api` al backend; los clientes usan la URL explícita del encabezado |
| Producción (stock-tracker y hub.edarsa.com.mx) | metadatos OAuth | 200 | Correcto |
| Producción | /api/mcp (GET/POST) | **502 Bad gateway** | Solo transporte MCP; backend vivo. Diagnóstico de despliegue solicitado (solo lectura) |
OAuth y controles preservados; no se modificó nada.

### RCA del 502 en Producción (diagnóstico de despliegue, solo lectura)
- El 502 lo genera el propio backend (`mcp_gateway()` en `gateway_router.py`), no Cloudflare: el proxy apunta a `EDARSAHUB_MCP_UPSTREAM_URL=http://127.0.0.1:32913` y en Producción nada escucha ahí → `httpx.RequestError` → 502 "MCP upstream unavailable".
- El proceso MCP solo existe en Preview (`.runtime/worker_mcp/run.sh`, excluido de Git); `entrypoint.sh` de Producción solo arranca backend + nginx.
- Modo en proceso inactivo: `EDARSAHUB_MCP_INPROCESS` ausente y el SDK `mcp` no está en `backend/requirements.txt`.
- Secundario: OOMKilled (exit 137), 1 reinicio el 2026-12-22T12:19:54Z.
- Corrección propuesta (requiere GO, Worker y redeploy): modo en proceso. Riesgo: `mcp 2.x` fue incompatible con FastAPI 0.110 / Starlette 0.37 del backend; el prototipo compatible usó `mcp 1.12.4`. Validar versión antes de fijarla.

## 8. Riesgos y autorizaciones pendientes
| Riesgo | Severidad | Autorización requerida |
|---|---|---|
| Login de la app es db_owner + securityadmin (y db_owner en HR2020) | Alta | DBA + SEC_RBAC para Fases A/B |
| Agentes usan la misma identidad privilegiada que la app | Alta | Credencial HUB_Auditor_SQL para el Worker (cambio de credenciales: aprobación específica) |
| Sin QA aislado: toda prueba con escritura toca la base compartida | Alta | DBA: infraestructura QA |
| `sa` habilitado | Media | DBA |
| HUB_Lectura con escritura sin propietario documentado | Media | Dueño del Sync Agent |
| Auto-commits de plataforma generan divergencia en cada sesión de agente | Media | Regla operativa: integrar por contenido (como 3948c0c9) |
| 2 pruebas preexistentes fallando | Media | Dueños SQL_MIGRATION y WORKER_INGRESS |
| Incidente SUPERADMIN en base compartida | Media | Decisión humana sobre mantener/revertir y cuentas QA |
| MCP 502 en Producción | Media | Resultado del diagnóstico de despliegue |
Publicación pendiente: SociosList + docs (E1) y guard RBAC → requiere tu GO de publicación.

## 9. Continuación (GO P0 continuación M4/M0)
- Guard RBAC: se usa el canónico ya integrado (`scripts/agent_guardrails/validate_rbac_permission_coverage.py` + test). El de E1 se descarta para no duplicar. Prueba con permiso ficticio y marcador: detecta ambos; 0 sentencias de escritura; repo real 86/86. Brechas: la verificación SQL solo corre con `EDARSAHUB_VERIFY_SQL_RBAC_GUARD=1` y exige identidad `HRLectura` (dependencia de M0).
- Pruebas preexistentes fallidas: no afectan el alcance (no tocan SociosList, docs ni lecciones); dueños SQL_MIGRATION y WORKER_INGRESS.
- Bloqueos: evidencia `/root/reconcile/M4_STALE_LOCKS_EVIDENCE_20261223.json` (SHA-256 por `owner.json`): sin lock activo, `processing` vacío, 0/54 asociados a ejecución activa. Nada movido ni borrado.
- Incidente SUPERADMIN: `memory/F4_INCIDENTE_SUPERADMIN_RECOMENDACION_20261223.md`.
- Traslado a DBA/SEC_RBAC: `memory/F3_HANDOFF_REQUESTS_DBA_SECRBAC_20261223.json` (requiere sesión autenticada).
- Knowledge Loop: `LESSON-P0-SQL-TECHNICAL-IDENTITY-SEGREGATION-AND-QA-ISOLATION` (RESOLUCION_PENDIENTE).
- Cava Socios: corrección de código, sin certificación funcional.
