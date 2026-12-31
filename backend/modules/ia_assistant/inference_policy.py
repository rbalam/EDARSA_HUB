"""Server-side, non-executable inference route preparation for IA Assistant.

The existing SQL RBAC identity and the canonical Agent Execution Gate remain
authoritative. Policy and candidate inputs must come from a trusted server-side
policy resolver for the same authenticated principal, never from a client body.
This module accepts no prompt, session history, SQL data or transport.
"""

from __future__ import annotations

from math import isfinite
from typing import Iterable, Mapping

from core.agent_capability_policy import DataClassification, PolicyContext, PolicyRequest
from core.agent_execution_gate import ExecutionGateDecision, authorize_ai_inference_execution
from core.ai_gateway_policy_adapter import ModelCandidate, ModelRouteRequest
from modules.ia_assistant import access


def _denied(reason: str) -> ExecutionGateDecision:
    return ExecutionGateDecision(False, (reason,), None)


def prepare_public_inference_route(
    *,
    current_user: dict,
    policy_usuario_id: str,
    route: ModelRouteRequest,
    request: PolicyRequest,
    context: PolicyContext,
    candidates: Iterable[ModelCandidate],
) -> ExecutionGateDecision:
    """Prepare a public-only route decision; never call a model or alter legacy chat."""
    access_context = access.build_ai_access_context(current_user)
    if (
        access_context.get("authorized") is not True
        or access_context.get("source") != "RBAC_SQL"
        or access_context.get("source_policy") != "EDARSAHUB_ONLY"
    ):
        return _denied("IA_INFERENCE_RBAC_DENIED")

    sql_user_id = str(access_context.get("usuario_id") or "").strip()
    if not sql_user_id or sql_user_id != str(policy_usuario_id or "").strip():
        return _denied("IA_INFERENCE_POLICY_IDENTITY_MISMATCH")

    if not isinstance(request, PolicyRequest) or not isinstance(context, PolicyContext):
        return _denied("IA_INFERENCE_POLICY_REQUIRED")
    if not isinstance(route, ModelRouteRequest):
        return _denied("IA_INFERENCE_ROUTE_REQUIRED")
    if request.data_classification is not DataClassification.PUBLIC:
        return _denied("EGRESS_DATA_CLASSIFICATION_FORBIDDEN")

    try:
        available = tuple(candidates)
        if not all(isinstance(item, ModelCandidate) for item in available):
            return _denied("IA_INFERENCE_CANDIDATE_INVALID")
        if not isinstance(context.budget_limits, Mapping):
            return _denied("IA_INFERENCE_BUDGET_INVALID")
        numeric = [
            request.budgets.inference_cost_usd,
            *context.budget_limits.values(),
            *(item.input_cost_per_1k_usd for item in available),
            *(item.output_cost_per_1k_usd for item in available),
        ]
        if not all(type(value) in (int, float) and isfinite(value) for value in numeric):
            return _denied("IA_INFERENCE_BUDGET_INVALID")
        if (
            type(request.budgets.external_calls) is not int
            or request.budgets.external_calls < 1
            or type(route.estimated_input_tokens) is not int
            or type(route.estimated_output_tokens) is not int
        ):
            return _denied("IA_INFERENCE_ESTIMATE_INVALID")
    except (TypeError, ValueError, OverflowError, AttributeError):
        return _denied("IA_INFERENCE_POLICY_INVALID")

    return authorize_ai_inference_execution(
        {"allowed": True},
        route,
        request,
        context,
        available,
    )
