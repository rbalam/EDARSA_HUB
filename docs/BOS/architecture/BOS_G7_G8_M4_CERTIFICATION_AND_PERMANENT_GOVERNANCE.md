# EDARSAHUB BOS — Gates G7 y G8: Criterios Integrales de Certificación M4 y Gobierno Permanente

- **Estados:**
  - **G7 (Consolidación de criterios integrales M4):** `CERTIFIED` como contrato verificable y ejecutable (validado por `backend/tests/test_bos_architecture_g3_g8_governance.py`). *Nota obligatoria de transparencia:* la certificación operativa M4 de módulos individuales permanece en **0/29** y el scorecard no compensatorio de Autonomous Engineering avanzó de **4/6 P0 (66.7%)** a **5/6 P0 (83.3%)** tras reducir `unassigned_no_executor_count` de `16` a `0` en Macrolote C, quedando pendiente únicamente `autonomous_engineering_governed_provider_agnostic` y las validaciones funcionales/E2E de G6.
  - **G8 (Gobierno permanente):** `PARTIAL_ESTABLISHED` — los 8 controles permanentes quedan codificados y enlazados a infraestructura existente con pruebas de contrato PASS; pasa a `CERTIFIED` cuando cierre la adopción operativa transversal de G6 (`unassigned_handoffs=0` y verificador runtime multi-proveedor).
- **Rama:** `Edarsahub_Desarrollo`
- **Producción tocada:** `production_touched=false`
- **Fuente canónica máquina:** `docs/BOS/architecture/bos_architecture_program_manifest.json`

---

## 1. Gate G7 — Marco Integral de Certificación M4 (10 Dimensiones No Compensatorias)

### Reglas vinculantes (Fail-Closed)
1. **No compensatorio:** Un módulo **NO puede** alcanzar `M4` si falla cualquiera de las 10 dimensiones. Un `100%` en arquitectura o código no compensa una falla en RBAC, SQL, E2E o experiencia operativa.
2. **`READ_ONLY != M4`:** Ninguna auditoría `READ_ONLY` (`CERTIFIED_READ_ONLY`) certifica madurez funcional M4.
3. **`INTEGRATED != M4`:** Ninguna integración de código sin validación funcional E2E + rendimiento + experiencia operativa certifica M4.
4. **Separación de funciones:** Quien programa no autocertifica; la evidencia terminal debe ser verificada independientemente por el Universal Worker V4 / `bos_evidence_collector.py` / `evaluate_change_independently()`.

### Matriz de 10 Dimensiones M4

| ID | Dimensión | Criterio Obligatorio de Aprobación M4 | Verificador Canónico Existente |
|---|---|---|---|
| `M4-01` | **Arquitectura** | Una sola fuente de verdad por dominio; cero duplicidad de motores, colas o catálogos; lógica de negocio fuera de `backend/core`. | `backend/modules/agent_harness/autonomous_engineering.py` |
| `M4-02` | **SQL** | EDARSAHUB SQL como fuente canónica; prohibido MongoDB operativo; NO-LIVE en tableros/reportes; migración + rollback + validation; aislamiento DEV/PROD. | `backend/modules/agent_harness/sql_environment_isolation.py` |
| `M4-03` | **Backend** | Contratos deterministas, comportamiento fail-closed, cálculo de KPIs en backend (`ventas_total` con IVA), `py_compile` y `pytest` 100% PASS sin skips/xfail artificiales. | `tools/mirror_sync/universal_job_dispatcher.py` |
| `M4-04` | **Frontend** | Módulo y menús reconciliados en `dbo.Sistema_ModulosMenus`, `enterpriseNavigationRegistry.json`, `App.js` y `enterpriseTabRegistry.json`; cero `<ComingSoonPage />` en rutas activas. | `frontend/src/config/enterpriseNavigationRegistry.js` |
| `M4-05` | **RBAC** | RBAC backend autoritativo por usuario/rol/permiso/contexto (`empresa`/`unidad`/`sucursal`), fail-closed, cero fallback `SUPERADMIN` ni wildcards `*`. | `backend/core/rbac_sql/service.py` |
| `M4-06` | **Integraciones** | Adaptadores desacoplados sobre infraestructura compartida, credenciales protegidas sin secretos en repo, bitácora auditable y Scheduler canónico único. | `backend/core/scheduler/scheduler_manager.py` |
| `M4-07` | **Rendimiento** | Validación de carga aislada, latencias dentro de umbral operativo, índices SQL verificados y ausencia de consultas N+1 o bloqueos de pool. | `backend/modules/qa_stress/isolated_load_executor.py` |
| `M4-08` | **Pruebas funcionales E2E** | Flujos reales positivos y negativos autenticados (backend + UI/API), sin mocks productivos, comprobando persistencia SQL y reglas de negocio reales. | `backend/tests/test_worker_m4_integral_certification.py` |
| `M4-09` | **Experiencia operativa** | Interfaz clara en español natural, estados vacíos/error honestos, accesibilidad verificada y operabilidad validada en escenario real. | `backend/modules/agent_harness/autonomous_engineering.py` |
| `M4-10` | **Evidencia terminal** | Commit publicado en `Edarsahub_Desarrollo` (topología `0/0`), pruebas PASS, artefactos limpios (`validate_repository_artifacts.py`), trazabilidad de SHA y `production_touched=false`. | `backend/core/bos_evidence_collector.py` |

### Estado Real Actual del Scorecard M4 (Auto-Diagnóstico en Vivo)
- **Módulos empresariales SQL en M4:** `0 / 29` (`M3=10`, `M2=6`, `M1=11`, `M0=2`).
- **Autonomous Engineering Scorecard (`evaluate_autonomous_engineering_readiness`):** `5 / 6 P0` (`83.3%`, `m4_effective=false`, `autonomy_level=A2`):
  - **Cumplidos (5):** `prepared_packages_e2e_execution`, `sql_dev_prod_isolation_guard_enforced`, `qa_stress_isolated_executor_enabled`, `unassigned_handoffs_zero_backlog` (resuelto en G6: `16 → 0`), `ux_usability_accessibility_certified`.
  - **Pendiente (1):** `autonomous_engineering_governed_provider_agnostic` (falta verificador runtime metrado multi-proveedor).

---

## 2. Gate G8 — Gobierno Permanente (8 Controles sobre Infraestructura Existente)

No se crea ninguna herramienta, cola, base de datos ni motor nuevo. Los 8 controles operan exclusivamente mediante los mecanismos ya integrados en el repositorio:

| ID | Control Permanente | Regla Operativa Vinculante | Componente Canónico que lo Hace Cumplir |
|---|---|---|---|
| `GOV-01` | **Control de nuevos desarrollos** | Ningún módulo o capacidad nueva entra a `Edarsahub_Desarrollo` sin auditoría previa `REUSE -> CONSOLIDATE -> EXTRACT -> EXTEND -> CREATE`, ownership exacto de rutas y ficha actualizada en `bos_architecture_program_manifest.json`. | `backend/modules/worker_ingress/semantic_capabilities.py` |
| `GOV-02` | **Prevención de duplicidades** | Prohibido crear motores, colas, catálogos, menús, endpoints o handoffs equivalentes; dedup fail-closed por `core_fingerprint`, `request_key` y catálogo único. | `tools/mirror_sync/worker_cross_domain_handoff.py` |
| `GOV-03` | **Control de simultaneidad** | Aislamiento por worktree disjunto, máximo `1` writer por dominio y `4` mutaciones concurrentes globales; solapamiento de rutas falla cerrado (`GIT_WORKTREE_CONCURRENT_SCOPE_CONFLICT`). | `tools/mirror_sync/git_divergence_guard.py` |
| `GOV-04` | **Terminación prioritaria** | Priorizar cierre a M4 de módulos `M3`/`M2` existentes siguiendo las Olas 1–8 de G4 antes de habilitar módulos `M0` o verticales nuevos. | `tools/mirror_sync/worker_scheduling.py` |
| `GOV-05` | **Gestión de deuda técnica** | Toda discrepancia detectada (menús SQL vs Registry, rutas huérfanas, `ComingSoonPage`, excepciones LIVE temporales, legacy) queda inventariada con propietario y ola de retiro. | `docs/BOS/architecture/bos_architecture_program_manifest.json` |
| `GOV-06` | **Excepciones justificadas** | Carril 3 limitado a `10%` de capacidad (`1` slot) con justificación explícita, TTL, rollback verificado y prohibición absoluta de debilitar RBAC/NO-LIVE o tocar Producción. | `tools/mirror_sync/worker_lifecycle_recovery.py` |
| `GOV-07` | **Prevención de regresiones** | Todo cambio exige `validate_repository_artifacts.py`, `py_compile`, `git diff --check` y `pytest` hermético (incluyendo `test_bos_architecture_g3_g8_governance.py`). | `scripts/agent_guardrails/validate_repository_artifacts.py` |
| `GOV-08` | **Trazabilidad de certificación** | Cada Gate y módulo enlaza `job_id` terminal, commit SHA publicado en `Edarsahub_Desarrollo`, verificación de pruebas PASS y `production_touched=false`. | `backend/core/bos_evidence_collector.py` |
