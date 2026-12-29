# EDARSAHUB — Checkpoint Persistente: P0 Continuidad MMB2–MMB5 R4

- **WORKSTREAM:** `WORKER_P0_MMB2_MMB5_R4_CONTINUITY`
- **BRANCH:** `Edarsahub_Desarrollo` (`production_allowed=false`, `production_touched=false`)
- **BASE_HEAD:** `0af61f293d450314a37d5d54eab66a29768bf312`
- **PRIOR_CERTIFIED_PRESERVED:** `WORKER-ALIGN-HEAD-R2-MMB3-MMB5-CONVERGENCE-R1-20261229` (`d3470c8ea52b`, NO repetido), `M0-SCHEDULER-COMERCIAL-RECOVERY-R6-20261229` (`0af61f293d`, cambios concurrentes preservados)
- **PRESERVED_BACKUP_REF:** `recovery/preserved-local-7c3e989ba9e9` (`7c3e989ba9e977d92acf5a7cdcdf6d13dccd3aa6`)
- **WORKER_JOB_ID:** `WORKER-MMB2-MMB5-R4-TRANSPORT-M6-M0-UNBLOCK-20261229`
- **CXP_CURRENT_MD_PRESERVED:** `YES` (intacto)
- **MCP_UNIVERSAL_WORKER_MD_PRESERVED:** `YES` (intacto)
- **DOGHAUS_8018_TOUCHED:** `NO`
- **SHARED_SQL_MODIFIED:** `NO`
- **CREDENTIALS_MODIFIED:** `NO`
- **PRODUCTION_TOUCHED:** `NO`

## Alcance consolidado (R3 recuperado + R4 completado)

1. **Recuperación R3 sin duplicidad:** Reconstruidos exactamente los cambios de R3 (`32859fc1-b2be-48bc-8ef7-38d404811075`, `task-126`) sobre clon aislado en `21ffa20229`, preservando `M0-SCHEDULER-COMERCIAL-RECOVERY-R4-20261229` (`f3905829dc`) y `SEM-REQUEST-5474BEB7C7050747DF117A17` (`21ffa20229`).
2. **Resolución de `Transport closed` en Control Plane MCP:**
   - Causa raíz: `summarize_handoffs_for_domain("WORKER_CONTROL_PLANE")` serializaba 493 handoffs (`4.39 MB`), doblemente serializados por MCP StreamableHTTP (`~8.8 MB` SSE frame).
   - Optimización: resumen acotado y priorizado con `objective_hint` (`4.39 MB → 130 KB`, reducción 33.7x) conservando conteos exactos; guard MCP defense-in-depth `_enforce_mcp_context_transport_budget` (`<= 220 KB`) en `backend/modules/worker_mcp/server.py` (6 herramientas MCP preservadas); acotación por `mtime` en `_load_certified_domain_results()` (`8.45 s → 3.69 s`).
3. **Controles obligatorios de no regresión y 22/22 pruebas históricas:**
   - Acreditados `static_lint`, `impact_analysis` y `consumer_regression_tests` auto-inyectados por `regression_gate.augment_mandatory_checks()` en todo cambio de código.
   - Reconciliadas las 2 últimas de las 22 pruebas históricas (`test_worker_authorization_consent_bridge_g1.py` alineada con commits certificados `590ddafb88` y `39a05cfa6c`, más siembra de scripts obligatorios en `_bootstrap_real_worker_env` para AAP06C2).
4. **M6 completo y desbloqueo de las 3 solicitudes M0 (`DBA_INFRA` y `SEC_RBAC`):**
   - Fuente canónica única `find_cycle_blocking_handoffs()` en `tools/mirror_sync/worker_cross_domain_handoff.py`, delegada por `governance_review.blockers_for()`.
   - Las 3 solicitudes M0 (`INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223-M0-DBA-REVIEW`, `INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223-R1R5-SECRBAC-REVIEW`, `M0-M6-LAYERED-GOVERNANCE-MODEL-SECRBAC-REVIEW`) pasan a `LISTA` (`blockers=0`) sin tocar los 8 expedientes escalados y preservando bloqueo fail-closed para mutaciones, `auto_dispatch=True`, ausencia de `incident_id`, linaje compartido y handoffs activos no escalados.
5. **Knowledge Loop actualizado:**
   - `LESSON-P0-MCP-CONTROL-PLANE-TRANSPORT-BUDGET-AND-M6-CYCLE-GUARD-20261229` registrada y `LESSON-P0-HANDOFF-CYCLE-GUARD-DOMAIN-GRANULARITY-20261223` actualizada en `tools/mirror_sync/worker_repair_auto_loop.py` y `docs/agent-governance/lessons/ARCHITECTURAL_FAILURES_AND_LESSONS.md`.
   - Documentación actualizada en `memory/VERIFICACIONES_OBLIGATORIAS_Y_22_PRUEBAS_20261223.md` y `memory/MATRIZ_HANDOFFS_ESCALADOS_Y_CICLOS_20261223.md`.
6. **Publicación, MCP real, convergencia y certificación terminal:**
   - Publicación única mediante Universal Worker V4 (`gate_chain_publisher.submit()`), verificación MCP real en `get_go_context(domain="WORKER_CONTROL_PLANE")`, convergencia `overall_converged=true` y certificación terminal.
