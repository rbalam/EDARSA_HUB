# EDARSAHUB - Architectural Failures and Lessons

## No asumir schema
Auditar sys.columns / INFORMATION_SCHEMA antes de usar columnas desconocidas.

## No source backend/.env
Nunca tratar .env como script Bash.

## No inventar imports
Buscar la implementación real antes de importar helpers/factories.

## No fallback de identidad
Identidad/autorizador no resuelto => fail-closed.

## No crear acciones sin auditar
Se propuso LIBERAR sin auditar Usuario_Acciones.
EJECUTAR ya existe y debe reutilizarse cuando corresponda.

## No perder evidencia entre sesiones
Hashes, contratos, decisiones y NEXT deben persistirse en el repo.

## No repetir auditorías después de reconexión
Leer CURRENT.md y continuar desde NEXT.

## No MongoDB paralelo
SQL EDARSAHUB es fuente canónica.

## Backend authoritative
No duplicar reglas críticas en frontend.

## No fuentes paralelas
Una única fuente canónica por dominio.

## No patches a ciegas
Error + archivo/línea + causa + evidencia antes de parchear.

## Workspace compartido
No reset/clean/stash global.

## Schema no implica runtime
Separar SCHEMA_EXISTS de RUNTIME_CONSUMER_EXISTS.

## Queue no implica worker
Comprobar consumidor, retries, locks e idempotencia.

## Estados abiertos
Un resultado desconocido nunca debe convertirse implícitamente en éxito.

## Propagar overrides Git useHttpPath en publishers
Si git credential reject borra credenciales con path y queda entrada host-only, los publishers deben propagar credential.<url>.useHttpPath=false sin tocar credenciales.

## Dos venvs Python en MCP vs Backend
Backend y Worker usan /root/.venv; edarsahub-worker-mcp y Gate2B usan /app/.runtime/worker_mcp/venv (mcp 2.x con ToolAnnotations snake_case).

## Aislamiento de stubs en pruebas de gateway MCP
Nunca mutar atributos de gateway_router sin restaurar en finally; stubs async deben reflejar Discovery V2 y scopes worker:status/worker:submit.

## Claims huerfanos queue-publisher-* bloquean worker_queue_publication
reconcile_agent_guard_orphans debe reconocer tanto prefijo worker-* como queue-publisher-* y remover solo worktrees limpios para evitar bloqueos transversales entre dominios.

## Indice en memoria invalidado por firma de directorios en resolve_go_context
resolve_go_context no debe re-parsear miles de archivos JSON en cada llamada; usar snapshot cache invalidado por mtime/conteo de directorios evita timeouts HTTP 504 en MCP multichat.

## Familia de incidentes de errores internos del conector MCP
Errores internos del conector MCP (504 timeout, 502/503 upstream, JSON-RPC -32603, protocolo) se registran sin secretos en mcp_connector_incidents.jsonl, se clasifican en la taxonomia canonica y se aislan por herramienta/dominio sin detener todo el proyecto.

## Autoconvergencia permanente del runtime sin intervencion externa
universal_job_worker.sh debe registrar HEAD:tools/mirror_sync en runtime/active_worker_code_tree_sha al iniciar, worker_control_plane.py debe auto-converger Worker/Mirror/Backend/MCP cuando el arbol de codigo cambia sin jobs activos, y edarsahub_bootstrap_watchdog.py debe incluir worker_lifecycle_recovery.py, git_divergence_guard.py, worker_repair_auto_loop.py y worker_runtime_fingerprint.py en CONTROL_PLANE_IDENTITY_PATHS.

## Indice incremental persistente en disco para cold-cache MCP
Un cache solo en memoria sigue provocando latencia alta tras reinicios de backend o MCP cuando existen miles de resultados historicos (~230 MB); persistir runtime/go_context_snapshot_index.v1.json validado por (mtime_ns, size) y evitar parsear resultados sin bounded_context reduce cold-cache en mas de 10x sin servir datos obsoletos.

## Incidente transversal: interrupcion de sesion del agente y recuperacion via checkpoints persistentes
Cuando una sesion de agente se interrumpe antes de integrar cambios preparados (por ejemplo al detenerse un intento de push directo a Edarsahub_Desarrollo), la recuperacion debe preservar el estado sin reset/stash/checkout destructivos, registrar el incidente transversal en maintenance/session_interruption_incidents.jsonl, evaluar elegibilidad fail-closed contra el checkpoint persistente y la autorizacion materializada vigente (evaluate_interrupted_objective_recovery), y entregar el cambio exclusivamente via gate_chain_publisher.submit() para ejecucion y certificacion en Universal Worker V4.

## Coordinacion multichat y handoff autonomo entre dominios sin escalacion de privilegios
Para eliminar al usuario como intermediario manual entre chats de dominios distintos sin crear infraestructura paralela ni ampliar las 6 herramientas MCP autorizadas, el registro de necesidades transversales vive como capacidad declarativa (`CROSS_DOMAIN_HANDOFF_REGISTER`) en el Capability Registry existente con persistencia canonica unica en `.git/universal-worker-queue/maintenance/handoffs/`. Una solicitud entre dominios nunca concede permisos al dominio receptor (`grants_target_permissions=False`), el desarrollo funcional nunca se traslada a Worker, toda publicacion pasa exclusivamente por `gate_chain_publisher.submit()`, y las resoluciones certificadas se devuelven automaticamente en `get_go_context` y Centro de Control (`/api/centro-control/worker-handoffs`).

## Handoff autonomo sin fallback SUPERADMIN ni espera indefinida sin ejecutor
Nunca fabricar identidades sinteticas (`role=SUPERADMIN`, `permissions=["*"]`, `worker@edarsahub.local`) al despachar un handoff desde el Control Plane: `_build_dispatch_job_for_handoff()` y `dispatch_handoff_resolution()` deben resolver identidad canonica y permisos efectivos desde SQL RBAC (`AuthRepository`, `RBACSQLService`, `worker_requester_rbac`, `resolve_identity_scopes`), revalidar autorizaciones vigentes al momento de despachar y fallar cerrado ante identidad o autorizacion no verificable. Ademas, ninguna solicitud sin ejecutor ni capacidad compatible debe quedar indefinidamente en `WAIT` / `WAIT_FOR_IN_FLIGHT_JOB`: resolver capacidades compatibles contra Capability Registry, registrar excepcion concreta (`NO_COMPATIBLE_CAPABILITY` / `HANDOFF_NO_EXECUTOR_STALLED`), permitir enriquecer handoffs pendientes preservando identidad/historial/`request_key`/`dependency_id` sin duplicarlos, y vincular la resolucion certificada al handoff original.

## Autorizacion autonoma verificable, validacion semantica y sucesores acotados (P2)
Para eliminar la dependencia manual en la materializacion de autorizaciones sin abrir privilegios globales ni ampliar las 6 herramientas MCP, `GATE_AUTHORIZATION_LIFECYCLE` exige consentimiento verificable criptograficamente o mediante artefacto out-of-band ligado a usuario SQL canonico y `scope_digest` exacto (nunca texto libre inventado por un agente, nunca auto-concesion del Worker ni permisos wildcard `*`), con revalidacion fail-closed antes de publicar, ejecutar e integrar. Asimismo, una auditoria generica o `READ_ONLY_CANARY` nunca debe marcar una dependencia como satisfecha si no cumple los criterios semanticos de aceptacion reales (`evaluate_handoff_semantic_satisfaction`); cuando existe bloqueo real se conserva `dependency_satisfied=false` con evidencia certificada y causa concreta, y solo se ejecutan sucesores explicitamente predefinidos y autorizados (`execute_handoff_successor`, sin inventar sucesores ni duplicar jobs).

## Aislamiento puro de clasificadores M3 (`isTransientError`) y compatibilidad real Chromium + WebKit/Safari
Exportar `isTransientError` dentro del cliente stateful `frontend/src/lib/api.js` (axios + BroadcastChannel + interceptores) bajo cache HMR obsoleta de Webpack provoco `TypeError: isTransientError is not a function` en `/login` de Preview; ademas los codigos Cloudflare 5xx (520-530) deben tratarse como fallas transitorias y en Safari/WebKit cualquier request API despachado tras iniciar `window.location.href = '/login'` falla con `XMLHttpRequest ... due to access control checks`. Regla permanente: mantener clasificadores puros en `frontend/src/lib/authRecovery.js`, cancelar fail-closed requests salientes cuando `authRedirectInProgress=true` en `api.js` y exigir regresion ejecutable en navegadores reales (`backend/tests/test_ux_m03_browser_login_regression.py`, Chromium + WebKit/Safari) (`ec9e576c1d76a27b44f944c10eed7faa5d521c4a`).

## Audit Relay con credenciales canonicas GitHub y control de presion de disco por cache Webpack
`/data/db/edarsahub-audit-relay/repository` perdio acceso a GitHub al conservar un `credential.helper=cache` hacia un socket muerto tras reinicios, en lugar de reutilizar `/root/.git-credentials` con `credential.https://github.com/rbalam/EDARSAHUB_AUDIT_EVIDENCE.git.useHttpPath=false`; en paralelo, 925 MB en `frontend/node_modules/.cache` elevaron `/app` por encima de 90% activando `AGENT_STORAGE_POLICY_V1`. Regla permanente: alinear Audit Relay exclusivamente al store canonico mediante `tools/bootstrap/recover_preview_runtime.sh` (verificado por `backend/tests/test_audit_relay_canonical_credentials_contract.py`, `e96ca3cacc5c0cff81417812b760bf445831296e`) sin crear credenciales paralelas ni imprimir secretos, y limpiar cache efimera `frontend/node_modules/.cache` cuando `/app` se acerque al umbral de almacenamiento.

## Prevencion de saturacion en volumen compartido `/dev/nvme0n6` (`AGENT_STORAGE_POLICY_V1`)
`/app`, `/root`, `/var/log`, `/data/db` y `/etc/supervisor` comparten el mismo volumen ext4 `/dev/nvme0n6` (9.75 GiB), por lo que el crecimiento en `/root` o `/var/log` impacta directamente el porcentaje de `/app` y puede disparar el bloqueo de `AGENT_STORAGE_POLICY_V1` (>=90%) deteniendo publicaciones del Worker. Causas raiz medidas el 2026-12-18 (86.05% -> 73.31%, ~1.25 GiB recuperados en `/dev/nvme0n6` + 3.14 GB en `/tmp`): cache Webpack/Babel (525 MB), Playwright WebKit en `/root/.cache` (281 MB, reubicado transparentemente a `/pw-browsers` en overlay con >180 GB libres), freelist/logs antiguos de `/root/.codex/logs_2.sqlite` (102 MB), outputs efimeros de conversaciones cerradas (211 MB), logs rotados de supervisor (63 MB), 4,967 registros huerfanos de worktrees inexistentes y 12 clones temporales abandonados en `/tmp`. Regla permanente: fortalecer `enforce_storage_policy_ephemeral_hygiene()` en `tools/mirror_sync/agent_guard_telemetry.py` reutilizando `worker_control_plane.py` y los umbrales canonicos (`80%` advertencia, `85%` recuperacion preventiva, `90%` bloqueo, `2%` histeresis) sin crear servicios ni schedulers paralelos, depurando en modo fail-closed exclusivamente caches efimeras autorizadas, temporales abandonados de publishers, logs rotados cerrados (`*.log.[1-9]*`) y registros huerfanos de worktrees inexistentes, protegiendo siempre codigo, dependencias activas, Git, evidencias, backups, credenciales y worktrees compartidos (`backend/tests/test_p0_storage_policy_v1_prevention_contract.py`).

## Endurecimiento fail-closed del evaluador M12 (`readiness.py`) y brecha operativa E2E de `reporte_fallos`
La primera version de `backend/modules/reporte_fallos/readiness.py` (M12 R1) generaba falsos positivos `READY_FOR_HUMAN_TESTING` por cinco deficiencias arquitectonicas: (1) omitia prerequisitos obligatorios M8–M12 y P0 Storage Prevention R2; (2) solo revisaba `published/*.json` sin contrastar resultados operativos `results/*.json`, convergencia Git en `Edarsahub_Desarrollo` ni atestaciones SHA-bound en `origin/worker/results`; (3) hacia fail-open ante telemetria ausente/invalida (`used_percent or 0.0 -> PASS`) y omitia vigencia/convergencia de `control_plane_status.json`; (4) validaba solo `.is_file()` para pruebas de navegador y accesibilidad en vez de evidencia operativa real; y (5) ejercitaba solo `contract.py` en memoria sin verificar que `reporte_fallos` carece aun en Preview de montaje UI en la app, endpoint backend con RBAC vivo, clasificacion, persistencia SQL canonica (requiere autorizacion DDL), trazabilidad y entrega al Knowledge Loop. Regla permanente: `evaluate_human_testing_readiness()` debe fallar cerrado ante cualquier telemetria ausente/invalida/obsoleta, exigir atestaciones + convergencia + resultados operativos reales de navegadores (Chromium/WebKit, escritorio 1440x900 y movil 390x844) y emitir `READY_FOR_HUMAN_TESTING` exclusivamente cuando el recorrido E2E completo de `reporte_fallos` opere en Preview (`backend/tests/test_ux_m12_human_testing_readiness_certification.py`).

## Verificacion semantica basada en evidencia de dominio (MB14) y paridad operativa `ACTIVE_IN_PREVIEW` (MB16)
La certificacion tecnica generica de un job Worker no demuestra por si sola criterios semanticos de dominio en handoffs `READ_ONLY` ni sustituye la validacion operativa en Preview (`PENDING_PREVIEW_VALIDATION`). Regla permanente: usar `verify_domain_acceptance_criteria_from_evidence()` en `tools/mirror_sync/worker_cross_domain_handoff.py` (`f74e1f5ef99221913168d8ffd3229f197f260752`) para comprobar cada criterio contra blobs de commits certificados y atestaciones SHA-bound sin forzar `dependency_satisfied=true`, aislar las pruebas E2E sinteticas de `reporte_fallos` fuera de `/app` (`backend/modules/reporte_fallos/pipeline.py`, `b49e0d3171105ed78e912baa5d1fb97f67a582b2`) mientras no exista tabla SQL/endpoint con aislamiento de escritura autorizado, y emitir evidencias operativas SHA-bound en `preview_validations/<job_id>.json` (`ACTIVE_IN_PREVIEW`) verificadas por `worker_result_status.validate_operational_preview_evidence()`.

## Resolucion P0 V4.1: Reconciliacion `PREPARED_SOURCE_SHA256_MISMATCH`, ejecutor compatible y honestidad semantica de `AUTONOMOUS_ENGINEERING_SELF_DIAGNOSE` (MB24)
En el handoff `HO-UX-WORKERCONTROLP-0E846FCB26EF4D7E` y el resultado `SEM-REQUEST-8E84C3232DB3BBBA48414342` (MB24 V4.1) se detectaron tres brechas transversales: (1) `_validate_prepared_change_spec_against_repo()` en `tools/mirror_sync/worker_lifecycle_recovery.py` y `semantic_capabilities.py` disparaban `PREPARED_SOURCE_SHA256_MISMATCH` en ediciones encadenadas sobre un mismo archivo o archivos CRLF y no ofrecian una accion `READ_ONLY` `INSPECT_SOURCE_HASHES` ni diagnostico especifico en `service.py` para reconciliar `base_head_sha`, hashes reales y reservas activas sin repetir auditorias completas; (2) `worker_cross_domain_handoff.py` dejaba handoffs de reconciliacion en `UNASSIGNED_NO_EXECUTOR` al no reconocer acciones `READ_ONLY` de `PREPARED_CHANGE_LIFECYCLE`; y (3) `AUTONOMOUS_ENGINEERING_SELF_DIAGNOSE` certificaba comprobaciones genericas de plataforma como `CERTIFIED_READ_ONLY` / `100% COMPLETE` sin evaluar ni acreditar la resolucion del objetivo especifico solicitado. Regla permanente: usar `PREPARED_CHANGE_LIFECYCLE action=INSPECT_SOURCE_HASHES` (`READ_ONLY`) para reconciliar hashes/reservas y habilitar preparacion de macrolotes paralelos disjuntos (MB24-A/B/C/D) con pruebas y rollback sin aplicar sin consentimiento; exigir `evaluate_objective_alignment()` en `autonomous_engineering.py`, `universal_job_dispatcher.py` y `universal_job_result_publisher.py` para fallar cerrado (`DIAGNOSTIC_ONLY_NOT_CERTIFIED`, nunca `100% COMPLETE`) cuando el objetivo pida resolver una incidencia concreta no acreditada por comprobaciones genericas (`backend/tests/test_p0_v41_prepared_sha256_self_diagnose_mb24.py`).

## Cierre multi-job MB23-E, resolucion de `/pw-browsers` en Playwright WebKit y verificacion semantica fail-closed
Durante el cierre consolidado MB23-E (`HO-UX-WORKERCONTROLP-D28E3E94BEB6D8E7`) sobre los cuatro trabajos certificados (`SEM-REQUEST-C25EEEDBC43E0E3AFDD1F6F2`, `SEM-REQUEST-860358DF8F3F3897C8E047EB`, `SEM-REQUEST-A2383A399F2EE1488DB890CD` y la reutilizacion sin repeticion de `SEM-REQUEST-F1D87767FB8003937B3F6A92`), se confirmo que: (1) al residir WebKit en `/pw-browsers` (para proteger `/dev/nvme0n15` bajo `AGENT_STORAGE_POLICY_V1`), las suites Playwright deben propagar `PLAYWRIGHT_BROWSERS_PATH=/pw-browsers` cuando exista ese directorio; y (2) los handoffs que agrupan multiples commits certificados requieren verificadores semanticos fail-closed (`four_existing_jobs_attested`, `preview_activation_verified`, `browser_functional_regression_pass`, `production_touched_false`) respaldados por las cuatro atestaciones SHA-bound, las cuatro validaciones `ACTIVE_IN_PREVIEW` y la evidencia real de Chromium y WebKit en escritorio y movil (`backend/tests/test_ux_mb23e_closure_regression.py`).

## Recuperacion transversal P0 Megamultibloques, continuidad ante perdida de sesion AGY, resiliencia de `HOME` y reconciliacion sin duplicacion (`HO-UX-WORKERCONTROLP-DA477AC8F8341175`)
Durante la recuperacion transversal P0 del Universal Worker V4 (`HO-UX-WORKERCONTROLP-DA477AC8F8341175`) tras la interrupcion de la sesion AGY `12a0bb8b-e05c-4294-8476-7ffd1827ee1c` y con el chat `WK Worker 15.0` bloqueado hasta el 22 de diciembre, se detectaron seis vectores de falla recurrentes: (1) perdida de sesion AGY sin reanudar desde transcript/checkpoint persistente; (2) ausencia de la variable `HOME` en subprocesos Git/Worker/Watchdog/ControlPlane; (3) borradores superados menores a 72h (`SEM-REQUEST-D23FF73957024E18D6FC5DD8` superado por `SEM-REQUEST-72F060BC12FFE8ED87AC7BCD`/`c063d5476a`, y `UX-RBAC-P0-001-PREVIEW-CERT-READONLY-R1` superado por `R3` certificado con worktree muerto en estado `initializing`) bloqueando `WORKER_CONTROL_PLANE` en `RECOVER_PENDING_DRAFT`; (4) `UPSTREAM_TIMEOUT_504` en `submit_objective` (`UX-MEGA-HANDOFF-FOCUSED-DIAG-R1`) cuando el servidor ya creo y completo el trabajo `SEM-REQUEST-46B4F5DADC6B67FCFE5E7ECA`; (5) divergencia Git (`ALIGN_HEAD_FIRST`) y validacion `HANDOFF_SUCCESSOR_ID_FIELDS_INVALID` ante campos no permitidos; y (6) dependencia de un solo chat humano/agente para difusion transversal. Regla permanente: registrar interrupciones en `session_interruption_incidents.jsonl` y checkpoint persistente (`docs/agent-governance/checkpoints/WORKER_P0_MEGAMULTIBLOQUES_RECOVERY.md`); garantizar `HOME=/root` por defecto en `universal_job_worker.sh`, `worker_control_plane.py`, `edarsahub_bootstrap_watchdog.py`, `git_divergence_guard.py` y `worker_lifecycle_recovery.py`; clasificar fail-closed borradores superados por sucesores certificados o commits integrados y retirar forensemente worktrees `initializing` sin claim en `reconcile_historical_queue_artifacts()`; inspeccionar resultados/borradores existentes antes de reintentar tras HTTP 504; difundir contratos por `CROSS_DOMAIN_HANDOFF_REGISTER` en modo `ACKNOWLEDGED_NON_BLOCKING` independiente de chats individuales; y acreditar `HO-UX-WORKERCONTROLP-DA477AC8F8341175` exclusivamente mediante verificadores de evidencia fail-closed en `verify_domain_acceptance_criteria_from_evidence()` (`backend/tests/test_worker_p0_megamultibloques_recovery_broadcast.py`).

## Resiliencia MCP (`/wake` + `/auth/exchange`) y Continuidad Operativa Móvil P0 (`SEM-REQUEST-826040B31F4628667820C9FA` / `HO-UX-MOBILE-1D078213251519FD`)
Durante la recuperación transversal P0 del conector MCP y el incidente móvil `SEM-REQUEST-826040B31F4628667820C9FA` (`HO-UX-MOBILE-1D078213251519FD`) se verificaron seis causas raíz: (1) reinicio controlado por autoconvergencia en Preview tras integrar `1999f603c4`; (2) carrera concurrente en archivo temporal fijo `preferred_job.tmp` en `backend/modules/worker_runtime_wake/routes.py` produciendo `FileNotFoundError` HTTP 500; (3) timeout SQL Server `20009` no manejado en `POST /api/internal/worker/auth/exchange` propagando HTTP 500 opaco al conector MCP en lugar de HTTP 503 clasificado (`AUTH_EXCHANGE_SQL_UNAVAILABLE`); (4) falso mensaje RBAC `"No hay menús autorizados para este contexto."` en `EnterpriseNavigationMenu.jsx` + `Layout.js` + `useMenusByContext.js` mientras el contexto RBAC estaba cargando o tras error transitorio (`setMenus([])`); (5) pérdida de datos visibles por `setData(null)` en `PresupuestoVentasPanel.jsx` y cierre de sesión por `statusCode === 401` sin validar `isAuthRevokedError` en `TableroEjecutivo.js`; y (6) ausencia de reanudación móvil en `visibilitychange`/`pageshow` en `AuthContext.jsx`. Regla permanente: usar archivos temporales únicos PID+UUID para escritura atómica en endpoints concurrentes; responder HTTP 503 fail-closed clasificado ante indisponibilidad transitoria SQL en `/auth/exchange`; distinguir estrictamente estado RBAC pendiente (`enterprise-menu-rbac-pending`), error temporal de conexión (`enterprise-menu-connection-error`) y ausencia confirmada (`enterprise-menu-no-authorized`); preservar datos/menús visibles del mismo contexto ante cortes transitorios manteniendo fail-closed en 401/403 reales; y revalidar sesión en `visibilitychange`/`pageshow`/`online` emitiendo `edarsa:session-resumed` (`backend/tests/test_p0_mobile_continuity_and_mcp_resilience.py`, `docs/operacion/RECONCILIACION_MOVIL_PREVIEW_VS_PRODUCCION_P0.md`).
