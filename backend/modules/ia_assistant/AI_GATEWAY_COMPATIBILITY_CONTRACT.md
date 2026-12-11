# IA Assistant - AI Gateway Compatibility Contract

Gate: JARVIS-IMP01A3B-GATEWAY-COMPATIBILITY-DOCUMENT
Domain: IA_ASSISTANT
Environment: Edarsahub_Desarrollo
Status: design contract only; this document does not authorize runtime implementation.

## 1. Canonical architecture
Reuse backend/core/ai_gateway_policy_adapter.py and backend/core/agent_execution_gate.py. Do not create a second provider router, policy engine, secret store, or model-selection path. Existing direct IA Assistant LLM callers are to be aligned incrementally.

## 2. Server-side authority
The server derives authenticated requester/session identity, effective SQL RBAC, company and business-unit scope, capability, procedure, risk, data classification, and budget from canonical trusted sources. The client may express intent but cannot supply or override PolicyContext, PolicyRequest, ModelCandidate, provider/model authorization, scopes, risk, classification, budget, or execution status.

No productive dynamic model selection until an authoritative approved provider/model registry or bounded server-side configuration source is identified and certified. Proveedor_Catalogo is a supplier catalog, not an AI model registry. Comercial_PreciosSugeridos has pricing traceability fields such as ModeloIAUsado, TipoMotorPrecio, and VersionRegla; it is not an inference registry or token-cost ledger.

## 3. Classification and external egress
Classify the complete outbound payload: user prompt, retrieved SQL context, memory, tool results, attachments, derived summaries, and conversation history. Private, confidential, sensitive, or unknown content must fail closed for external-provider egress. SQL read permission does not authorize external disclosure. Public-only egress still requires effective scope, purpose, capability, procedure, risk, and budget approval via the canonical policy and execution gate.

## 4. Budget and routing
The server must resolve an authoritative budget envelope scoped to requester, company/business unit, capability, and time window. Missing, stale, mismatched, cross-company, non-finite, or client-supplied budgets deny execution; never guess a default. The canonical gateway selects only candidates authorized for effective scope, capability, risk, classification, and budget. Provider/model preference is not authorization.

## 5. Provider compatibility
Preserve IA Assistant sessions, response shape, planner behavior, timeouts, and error semantics. Wrap the existing LlmChat transport in an adapter that accepts only a PreparedModelRoute produced by the canonical gateway and execution gate. Reject provider/model mismatches and all client routing values. Migrate _send_llm, enviar_mensaje, plan_system_queries, and plan_contextual_actions incrementally. Keep current provider behavior until mocked adapter compatibility tests pass. No provider call is part of this Gate.

## 6. Secrets
Reuse the existing canonical secret/config abstraction only after its owner verifies the exact interface and authorization contract. Secrets must not enter frontend code, domain tables, prompts, logs, errors, diagnostics, or handoffs. No secret migration is authorized here.

## 7. Usage and FinOps
An approved design should distinguish estimated from actual usage and capture trusted SDK usage where available: actual provider/model, input/output tokens, estimated/actual cost, currency, latency, outcome, bounded retry/fallback count, correlation ID, and timestamps. Do not claim metering when trusted usage is absent. This document authorizes no SQL schema, DDL/DML, table, or endpoint.

## 8. Fallback
Fallback remains disabled until every candidate is independently authorized under the same or narrower classification, scope, risk, purpose, and budget. Bound attempts, prevent loops, preserve correlation, and audit reasons. Never fallback after policy denial.

## 9. Implementation Gates
A. This contract only.
B. Identify and certify authoritative provider/model candidates, scopes, pricing, and budgets; reuse existing catalogs before proposing persistence.
C. Mocked adapter tests: prepared-route enforcement, response normalization, errors, timeouts, and usage parsing.
D. One IA Assistant message caller canary in Development, public-only egress, feature-gated.
E. Planner and action-planner migration after Gate D certification.
F. FinOps and fallback only after separate data contract, RBAC, and any required SQL authorization.

Each implementation Gate requires its own scope, tests, consent where applicable, rollback, and certification. This document grants none of those permissions.

## 10. Required tests
Requester/session mismatch; missing or expired SQL RBAC; client policy/candidate/budget injection; private or unknown context egress; provider/model mismatch; absent scope; missing/stale budget; non-finite and over-budget costs; bounded timeout/retry; no fallback after policy denial; response/session compatibility; secret redaction; Production disabled.

## 11. Rollout and rollback
Enable one Development caller at a time behind a server-side flag. Verify response compatibility and telemetry before advancing. The legacy direct path may remain only for already-approved public-only usage; private or unclassified content remains fail-closed. Rollback disables the new adapter flag and restores the prior caller binding only for already-approved public-only usage. Preserve concurrent changes; do not reset shared worktrees or broadly revert.

## 12. Non-goals
No runtime implementation, provider calls, new router, SQL schema/data changes, endpoints, secret migration, Production deployment, or authorization for later Gates.
