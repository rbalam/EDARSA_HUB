"""Server-side, non-executable planning bridge for IA Assistant.

The authenticated principal, policy snapshots, registries and exact version
references must originate from trusted server-side resolvers. This module
does not create approved agents/skills, accept client policy, load skill code,
compile jobs, dispatch tools, send prompts, or grant execution authority.
"""
from __future__ import annotations

from dataclasses import dataclass, fields
from math import isfinite
from typing import Mapping

from core.agent_capability_policy import BudgetRequest, PolicyContext, PolicyRequest
from core.agent_execution_gate import authorize_internal_capability_execution
from modules.agent_harness.planner import Plan, PlanError, PlanStep, Planner
from modules.agent_harness.registry import AgentRegistry, RegistryError, SkillRegistry
from modules.agent_harness.router import RouteDecision, RouteError, Router
from modules.ia_assistant.harness_catalog import (
    HarnessCatalogAccessDenied,
    resolve_catalog_visibility,
)


class HarnessPlanDenied(PermissionError):
    """An incomplete or unauthorized planning request cannot produce a route."""


@dataclass(frozen=True)
class HarnessPlanPreview:
    plan: Plan
    route: RouteDecision
    status: str = "PREVIEW_ONLY"
    execution_ready: bool = False


def _valid_budget(request: PolicyRequest, context: PolicyContext) -> bool:
    if not isinstance(request.budgets, BudgetRequest) or not isinstance(context.budget_limits, Mapping):
        return False
    for field in fields(BudgetRequest):
        value = getattr(request.budgets, field.name)
        limit = context.budget_limits.get(field.name)
        numeric = (int, float) if field.name == "inference_cost_usd" else (int,)
        if type(value) not in numeric or type(limit) not in (int, float):
            return False
        if not isfinite(value) or not isfinite(limit) or value < 0 or limit < 0:
            return False
    return True


def _registered_candidates(registry, refs):
    # One exact version per identity; never select an implicit latest version.
    if not isinstance(refs, tuple) or not refs:
        raise HarnessPlanDenied("IA_HARNESS_REGISTRY_REQUIRED")
    identities = set()
    candidates = []
    for ref in refs:
        if (
            not isinstance(ref, tuple)
            or len(ref) != 2
            or not all(isinstance(value, str) and value.strip() == value and value for value in ref)
            or ref[0] in identities
        ):
            raise HarnessPlanDenied("IA_HARNESS_REGISTRY_REFERENCE_INVALID")
        identities.add(ref[0])
        candidates.append(registry.get(*ref))
    return tuple(candidates)


def prepare_registered_plan(
    *,
    current_user: dict,
    policy_usuario_id: str,
    capability_code: str,
    request_id: str,
    request: PolicyRequest,
    context: PolicyContext,
    agents: AgentRegistry,
    skills: SkillRegistry,
    agent_refs: tuple[tuple[str, str], ...],
    skill_refs: tuple[tuple[str, str], ...],
    executor: str,
) -> HarnessPlanPreview:
    """Preview one native, non-egress step. Reauthorize before any execution."""
    try:
        usuario_id, visible = resolve_catalog_visibility(current_user)
    except HarnessCatalogAccessDenied as exc:
        raise HarnessPlanDenied("IA_HARNESS_PLAN_RBAC_DENIED") from exc
    if not isinstance(policy_usuario_id, str) or usuario_id != policy_usuario_id:
        raise HarnessPlanDenied("IA_HARNESS_PLAN_IDENTITY_MISMATCH")
    spec = next((item for item in visible if item.code == capability_code), None)
    if spec is None:
        raise HarnessPlanDenied("IA_HARNESS_CAPABILITY_NOT_VISIBLE")
    if not isinstance(request, PolicyRequest) or not isinstance(context, PolicyContext):
        raise HarnessPlanDenied("IA_HARNESS_POLICY_REQUIRED")
    if (
        type(request.capabilities) is not frozenset
        or request.capabilities != frozenset({spec.code})
        or type(request.scopes) is not frozenset
        or not request.scopes
        or not all(isinstance(scope, str) and scope.strip() for scope in request.scopes)
        or request.risk is not spec.risk
        or request.data_classification is not spec.data_classification
        or request.procedure != spec.procedure
        or request.external_egress is not False
        or request.production_allowed is not False
        or request.privilege_expansion is not False
        or request.approval_granted is not False
    ):
        raise HarnessPlanDenied("IA_HARNESS_POLICY_CONTRACT_MISMATCH")
    # Public research and model calls have separate procedure-specific gates.
    # This bridge is preview-only, including for worker/communications.
    if executor not in ("worker", "communications"):
        raise HarnessPlanDenied("IA_HARNESS_EXECUTOR_POLICY_REQUIRED")
    if not isinstance(agents, AgentRegistry) or not isinstance(skills, SkillRegistry):
        raise HarnessPlanDenied("IA_HARNESS_REGISTRY_REQUIRED")

    try:
        if not _valid_budget(request, context):
            raise HarnessPlanDenied("IA_HARNESS_BUDGET_INVALID")
        decision = authorize_internal_capability_execution(
            {"allowed": True}, request, context
        )
        if not decision.allowed:
            raise HarnessPlanDenied("IA_HARNESS_POLICY_DENIED")

        registered_agents = _registered_candidates(agents, agent_refs)
        registered_skills = _registered_candidates(skills, skill_refs)
        eligible_skills = tuple(
            item for item in registered_skills
            if item.source == "BOS_NATIVE"
            and item.external_egress is False
            and not item.dependencies
            and not item.conflicts
            and set(item.allowed_tools).issubset(spec.tool_codes)
        )
        step = PlanStep(
            id="step-1",
            domain=spec.domain,
            procedure=spec.procedure,
            required_capabilities=tuple(sorted(request.capabilities)),
            required_scopes=tuple(sorted(request.scopes)),
            risk=spec.risk.name,
            data_classification=spec.data_classification.value,
            executor=executor,
        )
        plan = Planner().build(request_id, [step])
        route = Router().route(step, registered_agents, eligible_skills)
        return HarnessPlanPreview(plan=plan, route=route)
    except (PlanError, RegistryError, RouteError, TypeError, ValueError, OverflowError, AttributeError) as exc:
        raise HarnessPlanDenied("IA_HARNESS_PLAN_UNAVAILABLE") from exc
