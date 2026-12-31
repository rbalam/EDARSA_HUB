# EDARSAHUB BOS — Contrato Canónico de Megamultibloques (Universal Worker V4)

- **Versión del contrato:** `edarsahub.megamultiblocks-contract.v1`
- **Entorno autorizado:** Exclusivamente `Edarsahub_Desarrollo` y `Preview` (`production_allowed=false`, `production_touched=false`).
- **Autoridad de ejecución única:** Universal Worker V4 (`gate_chain_publisher.submit()` + `universal_job_dispatcher.py` + `worker_lifecycle_recovery.py` + `worker_control_plane.py` + `worker_cross_domain_handoff.py`). Prohibido crear Workers, colas, publicadores u orquestadores paralelos.

## 1. Propósito

Permitir la preparación, autorización agrupada, ejecución concurrente segura, recuperación idempotente y certificación auditable de **megamultibloques** (macrolotes compuestos por múltiples slices o gates cohesivos) a través de todos los dominios autorizados de EDARSAHUB sin depender de un solo chat humano o agente.

## 2. Pilares Canónicos Obligatorios

### 2.1 Concurrencia y aislamiento de alcance
- **Aislamiento por dominio y rutas:** `universal_job_dispatcher.py` y `git_divergence_guard.py` validan `scheduling.bounded_context`, `scheduling.conflict_domains` y `scheduling.resource_claims`.
- **Worktree disjunto fail-closed:** Cuando el worktree compartido tiene cambios concurrentes de otro dominio, el dispatcher aísla únicamente rutas disjuntas y rechaza cualquier solapamiento con `GIT_WORKTREE_CONCURRENT_SCOPE_CONFLICT`.
- **Locks seguros:** `git-writer.lock.d` protege las escrituras Git; los worktrees huérfanos en estado `initializing` sin claim activo se retiran con manifiesto forense en `maintenance/worktree_retirement/`.

### 2.2 Paralelismo controlado
- **Límites explícitos:** `scheduling.max_parallelism` y `gate_chain_orchestrator.py` controlan paralelismo seguro entre bloques disjuntos.
- **Preparación en paralelo:** Múltiples paquetes disjuntos pueden prepararse simultáneamente mediante `PREPARED_CHANGE_LIFECYCLE` (`action=PREPARE`, `action=INSPECT_SOURCE_HASHES`) sin bloquearse mientras no compartan rutas reservadas.
- **Publicación y despacho paralelo de handoffs:** `worker_cross_domain_handoff.py` despacha handoffs independientes con llaves de despacho vinculadas a revisión, preservando `GLOBAL_GIT_WRITER` serializado para commits Git.

### 2.3 Autorizaciones agrupadas (Gate Packages firmados)
- **Capacidad canónica:** `GATE_AUTHORIZATION_LIFECYCLE` (`REQUEST_CONSENT`, `CONSENT_STATUS`, `INVALIDATE_STALE`, `PREFLIGHT`, `MATERIALIZE`, `INSPECT`, `REVOKE`).
- **Paquetes agrupados (`gate_package`):** `_validate_and_normalize_gate_package()` y `compute_chain_package_digest()` en `gate_chain_controller.py` + `advance_signed_gate_package()` en `worker_lifecycle_recovery.py` permiten una autorización verificable y acotada por tiempo (`ttl_hours`) que cubre múltiples gates/slices del mismo dominio bajo un único `package_digest` SHA-256.
- **Fail-closed:** Sin wildcards de dominio (`*`), sin texto libre como consentimiento, sin auto-concesión del Worker, y `production_allowed=false` inmutable.

### 2.4 Reservas de archivos (`file_reservations`)
- **Capacidad canónica:** `PREPARED_CHANGE_LIFECYCLE` (`reserve_files=true`, `ttl_minutes`, `INSPECT`, `INSPECT_SOURCE_HASHES`, `RELEASE`).
- **Prevención de colisiones:** Las reservas viven en `.git/universal-worker-queue/maintenance/file_reservations/` y bloquean fail-closed cualquier solapamiento de rutas entre paquetes concurrentes (`FILE_RESERVATION_CONFLICT`), soportando ediciones encadenadas sobre un mismo archivo dentro del mismo paquete sin falsos `PREPARED_SOURCE_SHA256_MISMATCH`.

### 2.5 Idempotencia y anti-duplicación
- **Llave de idempotencia:** Todo objetivo usa `request_key` y huella canónica de borrador (`draft_fingerprint`).
- **Reconciliación tras HTTP 504 (`UPSTREAM_TIMEOUT_504`):** Antes de reintentar un `submit_objective` que recibió 504, todo dominio debe inspeccionar `get_go_context` / `results/` / `drafts/` para evitar duplicar trabajos que ya fueron aceptados en servidor.
- **Reconciliación automática de borradores superados:** `reconcile_historical_queue_artifacts()` clasifica sin borrar evidencia tanto borradores antiguos como borradores ya superados por sucesores certificados (`-R<N> -> -R<M>`) o por commits `INTEGRATED` verificados sobre las mismas rutas.

### 2.6 Recuperación y continuidad ante interrupciones
- **Autoconvergencia permanente:** `worker_control_plane.py` + `worker_runtime_fingerprint.py` (`overall_converged=true`, `head_aligned=true`, `worker_code_tree_aligned=true`, `mcp_backend_tree_aligned=true`, `mcp_backend_runtime_verified=true`, `catalog_aligned=true`).
- **Continuidad ante desconexión de sesión:** Incidentes registrados en `maintenance/session_interruption_incidents.jsonl` y checkpoints persistentes bajo `docs/agent-governance/checkpoints/`, garantizando reanudación desde el último paso validado sin repetir trabajos certificados.
- **Resiliencia de entorno:** `HOME` respaldado por defecto (`/root`) en `universal_job_worker.sh`, `worker_control_plane.py`, `edarsahub_bootstrap_watchdog.py`, `git_divergence_guard.py` y `worker_lifecycle_recovery.py`.

### 2.7 Certificación y verificación semántica
- **Criterio `JOB != DONE`:** Todo cambio integrado requiere `py_compile`, pruebas `pytest` relevantes en `PASS`, `validate_repository_artifacts.py`, commit publicado en `Edarsahub_Desarrollo`, atestación SHA-bound y `production_touched=false`.
- **Honestidad semántica:** `AUTONOMOUS_ENGINEERING_SELF_DIAGNOSE` emite `DIAGNOSTIC_ONLY_NOT_CERTIFIED` si el objetivo pide resolver una incidencia no acreditada por comprobaciones genéricas; los handoffs transversales solo se cierran mediante verificadores de evidencia en `verify_domain_acceptance_criteria_from_evidence()`.

## 3. Procedimiento de Adopción para Dominios Autorizados

1. Consultar `get_go_context(domain=<DOMINIO>)` y `get_runtime_convergence()` (`overall_converged=true`).
2. Inspeccionar hashes reales y reservas con `PREPARED_CHANGE_LIFECYCLE action=INSPECT_SOURCE_HASHES` (`READ_ONLY`).
3. Preparar bloques disjuntos con `PREPARED_CHANGE_LIFECYCLE action=PREPARE` (`reserve_files=true`, `rollback_plan`, `verification_tests`).
4. Solicitar consentimiento específico o paquete agrupado mediante `GATE_AUTHORIZATION_LIFECYCLE` (`REQUEST_CONSENT` -> `MATERIALIZE`).
5. Ejecutar mediante `PREPARED_CHANGE_LIFECYCLE action=SUBMIT` o `DEVELOPMENT_MUTATION_BOUNDED` vía Universal Worker V4.
6. Coordinar dependencias entre dominios mediante `CROSS_DOMAIN_HANDOFF_REGISTER` (`READ_ONLY` por defecto) y avisos no bloqueantes `Notificación canónica P0 ...` (`ACKNOWLEDGED_NON_BLOCKING`).
7. Nunca modificar `Edarsahub_Produccion` ni crear infraestructura paralela.
