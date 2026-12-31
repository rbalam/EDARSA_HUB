"""MMB14 — RaaS Pilot Factory Contract (5 Priority Laboratory Pilots).

Owners: COMMERCIAL_STRATEGY, BOS_CERTIFICATION & domain owners.
Reuses `value_tracker.certify_verifiable_benefit` and `governed_jarvis_policy.evaluate_governed_jarvis_action`.

Priority Pilots (strictly lab-only; zero real transactions):
1. VALIDACION_DOCUMENTAL (`fin_document_edition`)
2. CONCILIACION_FINANCIERA (`finanzas`)
3. FACTURACION_ELECTRONICA (`finanzas` / `comercial`)
4. AHORROS_COMPRAS (`compras` / `smart_sourcing`)
5. CONCILIACION_INVENTARIOS (`inventarios`)
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.agent_capability_policy import RiskLevel
from modules.comercial_benchmark.value_tracker import certify_verifiable_benefit
from modules.ia_assistant.governed_jarvis_policy import evaluate_governed_jarvis_action

PRIORITY_RAAS_PILOTS = (
    {
        "pilot_code": "VALIDACION_DOCUMENTAL",
        "owner_domain": "FIN_DOCUMENT_EDITION",
        "reused_module": "backend/modules/fin_document_edition/",
        "baseline_metric": "tasa_errores_documentales_y_tiempo_revision",
        "lab_only": True,
    },
    {
        "pilot_code": "CONCILIACION_FINANCIERA",
        "owner_domain": "FINANZAS",
        "reused_module": "backend/modules/finanzas/cxp_conciliacion_integral.py",
        "baseline_metric": "partidas_no_conciliadas_y_tiempo_cierre",
        "lab_only": True,
    },
    {
        "pilot_code": "FACTURACION_ELECTRONICA",
        "owner_domain": "FINANZAS",
        "reused_module": "backend/modules/finanzas/",
        "baseline_metric": "rechazos_cfdi_y_tiempo_validacion_fiscal",
        "lab_only": True,
    },
    {
        "pilot_code": "AHORROS_COMPRAS",
        "owner_domain": "COMPRAS",
        "reused_module": "backend/modules/comercial_benchmark/smart_sourcing.py",
        "baseline_metric": "costo_unitario_referencia_cotizaciones_autorizadas",
        "lab_only": True,
    },
    {
        "pilot_code": "CONCILIACION_INVENTARIOS",
        "owner_domain": "INVENTARIOS",
        "reused_module": "backend/modules/inventarios/",
        "baseline_metric": "variacion_teorico_vs_fisico_mermas",
        "lab_only": True,
    },
)

REQUIRED_PILOT_LIFECYCLE_FIELDS = (
    "scope",
    "baseline_value",
    "estimated_cost_usd",
    "authorization_ref",
    "execution_mode",
    "independent_evidence_ref",
    "acceptance_criteria",
    "settlement_preview_rule",
)


@dataclass(frozen=True)
class RaasPilotSpecification:
    pilot_code: str
    scope: str
    baseline_value: float | None
    observed_value: float | None
    higher_is_better: bool
    estimated_cost_usd: float
    authorization_ref: str | None
    execution_mode: str  # LAB_SIMULATION only in MMB14
    baseline_evidence_ref: str | None
    independent_evidence_ref: str | None
    acceptance_criteria: tuple[str, ...]
    settlement_preview_rule: str
    execute_real_transaction: bool = False


def evaluate_raas_pilot_readiness(spec: RaasPilotSpecification) -> dict[str, Any]:
    """Fail-closed evaluation of a RaaS pilot specification (hard blocks real transactions)."""
    known_codes = {p["pilot_code"] for p in PRIORITY_RAAS_PILOTS}
    violations: list[str] = []
    if spec.pilot_code not in known_codes:
        violations.append(f"UNKNOWN_RAAS_PILOT:{spec.pilot_code}")
    if spec.execute_real_transaction or spec.execution_mode != "LAB_SIMULATION":
        violations.append("REAL_TRANSACTIONS_FORBIDDEN_IN_LAB_PILOT")
    if not str(spec.scope or "").strip():
        violations.append("PILOT_SCOPE_REQUIRED")
    if not str(spec.authorization_ref or "").strip():
        violations.append("PILOT_AUTHORIZATION_REQUIRED")
    if spec.estimated_cost_usd < 0:
        violations.append("NEGATIVE_COST_FORBIDDEN")
    if not spec.acceptance_criteria:
        violations.append("ACCEPTANCE_CRITERIA_REQUIRED")
    if not str(spec.settlement_preview_rule or "").strip():
        violations.append("SETTLEMENT_RULE_REQUIRED")

    jarvis_check = evaluate_governed_jarvis_action(
        access_context={
            "authorized": bool(str(spec.authorization_ref or "").strip()),
            "source": "RBAC_SQL",
            "source_policy": "EDARSAHUB_ONLY",
        },
        requested_risk=RiskLevel.R2,
        is_commercial_execution=bool(spec.execute_real_transaction),
        human_consent_verified=bool(str(spec.authorization_ref or "").strip()),
        estimated_cost_usd=max(0.0, float(spec.estimated_cost_usd)),
        budget_remaining_usd=max(0.0, float(spec.estimated_cost_usd)),
    )
    if not jarvis_check.get("allowed"):
        violations.append("GOVERNED_JARVIS_POLICY_BLOCKED")

    benefit = certify_verifiable_benefit(
        initiative_id=spec.pilot_code,
        baseline_value=spec.baseline_value,
        observed_value=spec.observed_value,
        higher_is_better=spec.higher_is_better,
        baseline_evidence_ref=spec.baseline_evidence_ref,
        observed_evidence_ref=spec.independent_evidence_ref,
        pay_per_use_already_billed_usd=max(0.0, spec.estimated_cost_usd),
    )
    if not benefit["certified"]:
        violations.append(benefit["status"])

    return {
        "schema": "edarsahub.mmb14-raas-pilot.v1",
        "pilot_code": spec.pilot_code,
        "ready": len(violations) == 0,
        "violations": violations,
        "benefit_certification": benefit,
        "real_transactions_executed": False,
        "tariffs_approved": False,
        "production_touched": False,
    }
