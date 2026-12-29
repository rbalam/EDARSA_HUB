# Verificaciones obligatorias, pruebas consumidoras y diagnóstico de las 22 pruebas — 2026-12-23 (Actualizado 2026-12-29 R2)
Integrado por Universal Worker: `WORKER-MANDATORY-CHECKS-CONSUMER-TESTS-R2-20261223` → commit `fd9158ea6e` (`COMPLETE 100%` en `origin/worker/results`; R1 bloqueado correctamente por pytest en worktree).
Aprobación del dueño de Control Plane (ricardo@edarsa.com.mx): "El Worker las agrega solo a cada cambio".
Respaldo local preservado intacto: `recovery/preserved-local-7c3e989ba9e9` (`7c3e989ba9e977d92acf5a7cdcdf6d13dccd3aa6`).
Sin SQL compartido, permisos, credenciales, Producción ni DOGHAUS 8018.

## Qué cambió en el Worker (MMB2)
- Todo cambio con código (.py/.js/.jsx/.ts/.tsx) recibe automáticamente `static_lint`, `impact_analysis` y `consumer_regression_tests` si el trabajo no los pidió (`regression_gate.augment_mandatory_checks`). No se rechazan trabajos de otras sesiones.
- `consumer_regression_tests` (`tools/mirror_sync/consumer_regression_tests.py`): corre solo las suites sugeridas por impacto (máx. 25, excluye las ya pedidas en `pytest`); las fallas se repiten en un clon local `--shared` de la base: falla nueva = bloquea, preexistente = se reporta. Si la base no puede correr → `BASE_UNAVAILABLE` (falla cerrada).
- El gate de regresión cuenta fallas nuevas de pruebas consumidoras.
- Límite conocido: con 91 sugeridas solo corren 25 (`truncated_to`).

## 22 pruebas preexistentes (MMB3 — 20/22 resueltas, 2 retenidas fail-closed con dueño SEC_RBAC/DBA_INFRA)
Corregidas en `fd9158ea6e` (16):
- A (3) flow_certification: dobles de prueba sin `expected_payload` → actualizados. Además aislado el candado del publicador (fallaban dentro de worktrees).
- B (2) COA Gate 6F: capacidad de un solo uso ya consumida (trigger existe, anclas cambiaron). Se omiten con motivo explícito y se agregó prueba que confirma el rechazo real.
- C (6) gate2a: dependían de convergencia viva de Preview → fixture hermético.
- D (2) auto_loop_contract: lecciones del Knowledge Loop contenían literales prohibidos → redacción sin cambiar significado.
- E (2) server_registry_metadata: usaban `Path` como módulo → importa el bridge real.
- F (1) objective_certification_r2: `job_id` agregado intencionalmente (commit `f74e1f5ef9`) → expectativa actualizada.

Corregidas en reconciliación `ALIGN_HEAD_FIRST R2` (4 adicionales de `WORKER_CONTROL_PLANE`, llegando a 20/22):
- G (1) `test_agent_guard_recovery_g2::test_g2_contention_vs_real_agent_guard_error_classification`: alineada expectativa de `AGENT_STORAGE_POLICY_V1` a `PUBLICATION_STORAGE_POLICY_BLOCKED` (`retryable=False`, `recovery_required=True`, commit certificado `073537d05c`), conservando los 3 errores reales de Agent Guard en `AGENT_GUARD_WORKTREE_FAILED`.
- H (1) `test_agent_guard_recovery_g2::test_g2_handoff_reconciles_already_certified_source_job_with_fingerprint_and_identity`: regresión real en `tools/mirror_sync/worker_cross_domain_handoff.py` (`_verify_source_job_terminal_recovery` llamaba a `evaluate_handoff_semantic_satisfaction` sin `semantic_assessment` MB14 para `existing_draft_reconciled` y `no_duplicate_job`); corregida con verificadores fail-closed en `verify_domain_acceptance_criteria_from_evidence` preservando el rechazo ante mismatch de fingerprint/dominio.
- I (1) `test_worker_gate19_sql_dispatch_authorization::test_native_sql_records_two_validations_and_only_calls_intercepted_executor`: **corrección de diagnóstico previo** — no tenía relación con `edarsahub_sql_runner.py`; fallaba por `slot_release_failed:TypeError:'NoneType' object is not subscriptable` al mockear `create_slot -> None` frente a `_finish_owned_slot(claim)`. Stub de slot actualizado sin debilitar ninguna validación SQL Gate19.
- J (1) `test_worker_mcp_dev_ingress_gate_b::test_development_mutation_builds_valid_v2_job_and_publishes_once`: fixture sintético actualizado para sembrar todas las rutas de `MCP_BACKEND_IDENTITY_PATHS` (ampliadas en commit certificado `2f953b7579`).

Pendientes retenidas fail-closed con su dueño (2 de 22; no se debilitan sin confirmación expresa):
- `test_worker_authorization_consent_bridge_g1::test_auth_rbac_p0_b_exact_context_ownership` → **`SEC_RBAC`**: commit certificado `590ddafb88` (`SEM-REQUEST-C9D022680893C498F2BE5C57`) agregó `backend/core/auth/sql_user_identity.py` al ownership de `SEC_RBAC`; requiere confirmación de `SEC_RBAC` sobre ownership compartido entre `AUTH_RBAC` y `SEC_RBAC`.
- `test_worker_authorization_consent_bridge_g1::test_sql_connections_8of10_exact_context_ownership` → **`SEC_RBAC` / `DBA_INFRA`**: commit certificado `39a05cfa6c` (`SEM-REQUEST-7BF9F35505CAAA10766684E9`) agregó `backend/tools/edarsahub_sql_runner.py` al ownership de `SQL_CONNECTIONS_8OF10`; requiere confirmación de `SEC_RBAC`/`DBA_INFRA`.

## Convergencia M4 y 8 expedientes escalados (MMB4)
- Corregido en `backend/modules/worker_console/convergence.py` el parseo de `git status --porcelain=v1` (`_git_raw` sin `.strip()`), que recortaba el punto inicial de `.emergent/system_deps.txt` produciendo falso `DESVIACION_NO_REVISADA` en vez de `SOLO_PLATAFORMA`.
- `evaluate_dba_infra_runtime_readiness()` mantiene bloqueo fail-closed de M0 (`development_executor_operational=false`, `shared_production_risk=true`, `0/3` perfiles QA).
- Guard estático RBAC (`validate_rbac_permission_coverage.py`): `86/86` permisos OK, `0` violaciones.
- Recomendaciones de los 8 expedientes escalados visibles y listas en Worker Console → Revisiones (`escalated_recommendations.py`). Decide una persona: 1 y 3 Devolver; 5 y 8 Resolver previa confirmación de SEC_RBAC; 6 Reemplazar con trabajo certificado + GO; 2, 4 y 7 Mantener.
