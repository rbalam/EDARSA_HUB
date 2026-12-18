# MB41 Adaptive BOS (M5A–M5E) — Hybrid Commercial, Governance & Certification Contract V1

Status: `DESIGN_AND_COORDINATION_CERTIFIED` (Desarrollo only; `TARIFFS_NOT_APPROVED`; `production_touched=false`).
Owner: `ARCHITECTURE` in governed coordination with `COMMERCIAL_STRATEGY`, `BILLING`, `IA_ASSISTANT`, and `BOS_CERTIFICATION`.

## 1. Certified Evidence Reused (Zero Repeated Audits)

- Platform self-diagnosis: `SEM-REQUEST-6C8399C7100C23E56FFFFE1C` (`CERTIFIED_READ_ONLY`, `work_completion=COMPLETE`).
- Detailed recovery & handoff triage: `SEM-REQUEST-CD01D11422010C03AE3C1467` (`CERTIFIED_READ_ONLY`, `work_completion=COMPLETE`).
- Cross-domain handoffs reconciled without duplication:
  1. `HO-ARCHITECTURE-COMMERCIALSTRA-860C1F6C770A1653` (`COMMERCIAL_STRATEGY` / `MB41-ADAPTIVE-BOS-COMMERCIAL_STRATEGY-R1`) — commercial executor assigned (`REPOSITORY_CONTRACT_AUDIT_BOUNDED`) and reconciled.
  2. `HO-ARCHITECTURE-BILLING-DEC2659999C8FEEA` (`BILLING` / `MB41-ADAPTIVE-BOS-BILLING-R1`) — reuses certified `SEM-REQUEST-37E8C336FC9F91D802ACE0A7` (30 verified files, zero duplicate audit).
  3. `HO-ARCHITECTURE-IAASSISTANT-EEEBFBA729C30952` (`IA_ASSISTANT` / `MB41-ADAPTIVE-BOS-IA_ASSISTANT-R1`) — reuses certified `SEM-REQUEST-370D80A7AB664A135C284EBC` (30 verified files, zero duplicate audit).
  4. `HO-ARCHITECTURE-BOSCERTIFICATI-C5A9EE4C1E84600D` (`BOS_CERTIFICATION` / `MB41-ADAPTIVE-BOS-BOS_CERTIFICATION-R1`) — reuses certified `SEM-REQUEST-A2243443E5F9D0068D8E82E9` (30 verified files, zero duplicate audit).

## 2. M5A — Commercial Strategy (`COMMERCIAL_STRATEGY`): Hybrid Model Architecture

EDARSAHUB Adaptive BOS adopts a single, unified hybrid commercial model with **zero parallel infrastructure** and **zero approved commercial tariffs** in this phase (`TARIFFS_NOT_APPROVED`):

1. **Open Full (Base Functional Surface):**
   - Full access to core BOS modules without artificial feature fragmentation, governed strictly by SQL canonical RBAC (`dbo.Usuario_*`, contextual empresa/unidad/sucursal) and explicit FinOps ceilings.
   - Freemium / evaluation tiers reuse existing tenant/unit scoping and read-only/sandbox boundaries rather than creating a separate edition codebase.
2. **SaaS + Pay per Use (Metered Consumption Layer):**
   - Metered consumption for AI inference, automated workflows, and high-volume connectors reuses `backend/modules/agent_harness/AI_INFERENCE_AUTHORITY_CONTRACT.md`, `ai_inference_authority.py`, and `FinOpsTracker` (`autonomous_engineering.py`).
   - Pricing intelligence and benchmarking reuse existing `backend/modules/comercial/services/benchmark_service.py`, `pricing_ai_service.py`, `pricing_sugerido_service.py`, `metricas_ia_service.py`, and `backend/modules/fabric_marketplace/`.
3. **RaaS + Pay per Result (Optional Outcome-Linked Tier):**
   - Strictly optional layer activated only where verifiable operational outcomes and baseline attribution exist (e.g., `bos_executive/causal_service.py`, `bos_executive/action_bridge.py`, `agent_harness/evidence.py`).
   - Every outcome claim MUST be backed by tamper-evident, reproducible evidence (never self-reported or inferred without verifiable baseline).

## 3. M5B — Billing & Anti-Double-Charge Reuse (`BILLING`)

Grounded in `SEM-REQUEST-37E8C336FC9F91D802ACE0A7`:
- **Reuse first:** Atomic pre-dispatch reservation, scoped idempotency keys, Decimal accounting, budget ceilings, and reconciliation states (`reserved`, `dispatched`, `settled`, `released`, `ambiguous`, `expired`) are inherited from `backend/modules/agent_harness/ai_inference_authority.py` and `AI_INFERENCE_AUTHORITY_CONTRACT.md`.
- **No double billing:** Scoped idempotency patterns already verified in `bos_executive/action_bridge.py`, `compras/native_e2e_contracts.py`, and `cava_socios/*` prevent duplicate charges across retries, failovers, or hybrid SaaS+RaaS boundaries.
- **Strict non-overlap rule:** Any event already billed under `Pay per Use` MUST carry an explicit attribution marker so `Pay per Result` settlement deducts or excludes already-metered usage according to approved commercial rules (pending future tariff approval).
- **No unauthorized DDL/billing daemon:** No physical billing tables, payment gateways, or tariff rows are created by this contract.

## 4. M5C — JARVIS & Agent Delegation Governance (`IA_ASSISTANT`)

Grounded in `SEM-REQUEST-370D80A7AB664A135C284EBC`:
- **Canonical ownership:** JARVIS (`backend/modules/ia_assistant/`: `access.py`, `inference_policy.py`, `harness_planner.py`, `harness_catalog.py`, `external_research_policy.py`) + `backend/modules/agent_harness/` (`router.py`, `ai_inference_authority.py`, `autonomous_engineering.py`, `transversal_capability_registry.py`, `sql_environment_isolation.py`).
- **Delegation & Risk Levels (`R0–R5`):** Reuses canonical `core.agent_capability_policy.RiskLevel` via `reconcile_risk_policy_levels()` (zero parallel RBAC matrix):
  - `R0–R1`: Read-only discovery, analytics, and bounded audits (SQL RBAC + `worker:status`).
  - `R2`: Preparation (`PREPARE`), independent review, and dry-run simulation without mutating state.
  - `R3–R4`: Governed mutations in Development / isolated lab requiring verifiable human consent (`GATE_AUTHORIZATION_LIFECYCLE`).
  - `R5`: Production and irreversible financial/tariff commitments — hard-blocked from autonomous execution.
- **RBAC & Cost Accountability:** `IA_ASSISTANT_VER` alone NEVER grants `AI_INFERENCE` or paid provider/model execution. Every delegated call records provider/model revision, token/cost telemetry (`FinOpsTracker`), and verifiable evidence without leaking prompts or secrets.

## 5. M5D — BOS V1.0 Certification & RaaS Pilot Alignment (`BOS_CERTIFICATION`)

Grounded in `SEM-REQUEST-A2243443E5F9D0068D8E82E9`:
- **Zero delay to BOS V1.0:** RaaS pilots run strictly in isolated/governed scope (`Edarsahub_Desarrollo` / Preview / isolated labs) and MUST NEVER block, alter, or weaken BOS V1.0 certification gates.
- **Honest fail-closed certification:** Reuses `backend/modules/agent_harness/evidence.py`, `autonomous_engineering.py` (`evaluate_objective_alignment`), `tools/mirror_sync/worker_cross_domain_handoff.py` (`verify_domain_acceptance_criteria_from_evidence`), and SHA-bound test attestations. Uncertified capabilities remain explicitly `NOT_CERTIFIED` or `DIAGNOSTIC_ONLY_NOT_CERTIFIED`.

## 6. M5E — Boundaries, Non-Duplication & Rollback

- **No parallel infrastructure:** Zero new workers, queues, schedulers, databases, or MongoDB runtime stores.
- **No tariff approval / no Production change:** `TARIFFS_NOT_APPROVED=true`, `production_allowed=false`, `production_touched=false`.
- **Rollback:** `git revert <commit_sha>` on `Edarsahub_Desarrollo`.
