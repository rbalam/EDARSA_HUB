"""Non-executable, public-only Agent Reach preflight for IA Assistant.

All arguments must be resolved by trusted server-side code. In particular, the
policy snapshot and confirmed query digest must belong to the authenticated
principal and explicit research intent; a browser-supplied classification or
digest is not an authority. Never concatenate business context, session
history, private records, secrets, or system prompts to the research query.
This module never calls a network executor or launches a process.
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from hashlib import sha256
from math import isfinite
from typing import Mapping

from core.agent_capability_policy import BudgetRequest, DataClassification, PolicyContext, PolicyRequest, RiskLevel
from core.agent_execution_gate import authorize_external_research_execution
from core.agent_reach_policy_adapter import AGENT_REACH_PROCEDURE
from core.agent_runtime_activation import (
    RuntimeActivationMode,
    RuntimeActivationRequest,
    RuntimeEnvironment,
    authorize_runtime_activation,
)
from modules.ia_assistant import access


@dataclass(frozen=True)
class ExternalResearchPreview:
    allowed: bool
    reasons: tuple[str, ...]
    query_sha256: str | None = None
    procedure: str | None = None
    effective_scopes: tuple[str, ...] = ()
    execution_ready: bool = field(default=False, init=False)
    status: str = field(default="PREVIEW_ONLY", init=False)


def _deny(reason: str) -> ExternalResearchPreview:
    return ExternalResearchPreview(False, (reason,))


def _research_budget_valid(request: PolicyRequest, context: PolicyContext) -> bool:
    budget = request.budgets
    if not isinstance(budget, BudgetRequest) or not isinstance(context.budget_limits, Mapping):
        return False
    for item in fields(BudgetRequest):
        value = getattr(budget, item.name)
        limit = context.budget_limits.get(item.name)
        numeric_types = (int, float) if item.name == "inference_cost_usd" else (int,)
        if type(value) not in numeric_types or type(limit) not in (int, float):
            return False
        if not isfinite(value) or not isfinite(limit) or value < 0 or limit < 0:
            return False
    # The existing public search executor supports a single request and
    # a bounded timeout. The preview must not advertise a wider operation.
    return (
        budget.external_calls == 1
        and 0 < budget.runtime_seconds <= 30
        and budget.files_changed == 0
        and budget.lines_changed == 0
        and budget.sql_rows == 0
        and budget.inference_cost_usd == 0
    )


def prepare_public_research(
    *,
    current_user: dict,
    policy_usuario_id: str,
    query: str,
    confirmed_public_query_sha256: str,
    request: PolicyRequest,
    context: PolicyContext,
    environment: RuntimeEnvironment,
) -> ExternalResearchPreview:
    """Evaluate an exact, independently confirmed public query in DRY_RUN only."""
    if environment is not RuntimeEnvironment.DEVELOPMENT:
        return _deny("IA_RESEARCH_DEVELOPMENT_ONLY")
    try:
        principal = access.build_ai_access_context(current_user)
        if (
            not isinstance(principal, Mapping)
            or principal.get("authorized") is not True
            or principal.get("source") != "RBAC_SQL"
            or principal.get("source_policy") != "EDARSAHUB_ONLY"
        ):
            return _deny("IA_RESEARCH_RBAC_DENIED")
        user_id = str(principal.get("usuario_id") or "").strip()
        if not user_id or type(policy_usuario_id) is not str or user_id != policy_usuario_id:
            return _deny("IA_RESEARCH_IDENTITY_MISMATCH")
        if type(query) is not str or not query.strip() or len(query) > 2000:
            return _deny("IA_RESEARCH_QUERY_INVALID")
        digest = sha256(query.encode("utf-8")).hexdigest()
        if type(confirmed_public_query_sha256) is not str or digest != confirmed_public_query_sha256:
            return _deny("IA_RESEARCH_EXACT_QUERY_CONFIRMATION_REQUIRED")
        if not isinstance(request, PolicyRequest) or not isinstance(context, PolicyContext):
            return _deny("IA_RESEARCH_POLICY_REQUIRED")
        if (
            request.data_classification is not DataClassification.PUBLIC
            or type(request.risk) is not RiskLevel
            or request.risk > AGENT_REACH_PROCEDURE.max_risk
            or request.external_egress is not True
            or request.production_allowed is not False
            or request.privilege_expansion is not False
            or request.approval_granted is not False
            or type(request.capabilities) is not frozenset
            or request.capabilities != AGENT_REACH_PROCEDURE.required_capabilities
            or type(request.scopes) is not frozenset
            or request.scopes != frozenset({"external:web"})
            or request.procedure != AGENT_REACH_PROCEDURE.name
        ):
            return _deny("IA_RESEARCH_POLICY_CONTRACT_MISMATCH")
        if not _research_budget_valid(request, context):
            return _deny("IA_RESEARCH_BUDGET_INVALID")
        gate = authorize_external_research_execution(
            {"allowed": True}, query, request, context
        )
        if not gate.allowed or gate.downstream is None or gate.downstream.prepared is None:
            return ExternalResearchPreview(False, gate.reasons or ("IA_RESEARCH_GATE_DENIED",))
        activation = authorize_runtime_activation(
            gate,
            RuntimeActivationRequest(
                environment=environment,
                mode=RuntimeActivationMode.DRY_RUN,
                external_execution_enabled=False,
            ),
        )
        if not activation.allowed or activation.ready_for_executor:
            return _deny("IA_RESEARCH_DRY_RUN_REQUIRED")
        prepared = gate.downstream.prepared
        return ExternalResearchPreview(
            True,
            (),
            query_sha256=digest,
            procedure=prepared.procedure,
            effective_scopes=tuple(sorted(prepared.effective_scopes)),
        )
    except (TypeError, ValueError, OverflowError, AttributeError):
        return _deny("IA_RESEARCH_POLICY_INVALID")
