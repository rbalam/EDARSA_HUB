"""Hermetic planning bridge regressions; no model, SQL business read or executor."""

from dataclasses import replace

import pytest

from core.agent_capability_policy import (
    BudgetRequest, DataClassification, PolicyContext, PolicyRequest, RiskLevel,
)
from modules.agent_harness.registry import AgentRegistry, AgentSpec, SkillRegistry, SkillSpec
from modules.agent_harness.transversal_capability_registry import get_domain_capability
from modules.ia_assistant import harness_catalog, harness_planner


SPEC = get_domain_capability("COMMERCIAL_KPI_ANALYZE")
CAPS = frozenset({SPEC.code})
SCOPES = frozenset({"empresa:1", "unidad:1", "domain:comercial"})
LIMITS = {
    "runtime_seconds": 30,
    "files_changed": 0,
    "lines_changed": 0,
    "external_calls": 0,
    "sql_rows": 20,
    "inference_cost_usd": 0,
}


def _setup(monkeypatch, *, permissions=("COMERCIAL_VER",), skill_overrides=None, agent_overrides=None):
    monkeypatch.setattr(harness_catalog.access, "build_ai_access_context", lambda _user: {
        "authorized": True, "source": "RBAC_SQL", "source_policy": "EDARSAHUB_ONLY",
        "usuario_id": "7", "permission_codes": list(permissions),
    })
    skill_values = {
        "id": SPEC.procedure, "version": "1", "source": "BOS_NATIVE",
        "origin": "BOS", "domain": SPEC.domain, "description": "Native test procedure",
        "entrypoint": "worker", "provenance": "BOS_NATIVE", "lifecycle": "APPROVED",
        "required_capabilities": tuple(CAPS), "allowed_scopes": tuple(sorted(SCOPES)),
        "max_risk": SPEC.risk.name,
        "allowed_data_classifications": (SPEC.data_classification.value,),
        "allowed_executors": ("worker",), "allowed_tools": SPEC.tool_codes,
    }
    skill_values.update(skill_overrides or {})
    skill = SkillSpec(**skill_values)
    agent_values = {
        "id": "test-agent", "version": "1", "role": "commercial",
        "domains": (SPEC.domain,), "status": "APPROVED",
        "allowed_skills": (skill.id,), "capability_ceiling": tuple(CAPS),
        "scope_ceiling": tuple(sorted(SCOPES)), "max_risk": SPEC.risk.name,
        "allowed_data_classifications": (SPEC.data_classification.value,),
    }
    agent_values.update(agent_overrides or {})
    agent = AgentSpec(**agent_values)
    agents, skills = AgentRegistry(), SkillRegistry()
    agents.register(agent)
    skills.register(skill)
    return dict(
        current_user={"email": "user@example.com"}, policy_usuario_id="7",
        capability_code=SPEC.code, request_id="req-1",
        request=PolicyRequest(
            capabilities=CAPS, scopes=SCOPES, risk=SPEC.risk,
            data_classification=SPEC.data_classification,
            budgets=BudgetRequest(runtime_seconds=1, sql_rows=10),
            procedure=SPEC.procedure,
        ),
        context=PolicyContext(
            user_allowed_capabilities=CAPS, agent_allowed_capabilities=CAPS,
            environment_allowed_capabilities=CAPS, policy_allowed_capabilities=CAPS,
            user_allowed_scopes=SCOPES, agent_allowed_scopes=SCOPES,
            environment_allowed_scopes=SCOPES, policy_allowed_scopes=SCOPES,
            budget_limits=LIMITS.copy(),
        ),
        agents=agents, skills=skills, agent_refs=((agent.id, agent.version),),
        skill_refs=((skill.id, skill.version),), executor="worker",
    )


def test_preview_routes_exact_registered_versions_without_execution(monkeypatch):
    args = _setup(monkeypatch)
    preview = harness_planner.prepare_registered_plan(**args)
    assert preview.status == "PREVIEW_ONLY"
    assert preview.execution_ready is False
    step = preview.plan.topological_steps()[0]
    assert step.procedure == SPEC.procedure
    assert step.data_classification == SPEC.data_classification.value
    assert frozenset(step.required_capabilities) == CAPS
    assert frozenset(step.required_scopes) == SCOPES
    assert preview.route.agent_version == "1"
    assert preview.route.skill_version == "1"


def test_sql_permission_and_policy_principal_required(monkeypatch):
    args = _setup(monkeypatch, permissions=("RH_VER",))
    with pytest.raises(harness_planner.HarnessPlanDenied, match="CAPABILITY_NOT_VISIBLE"):
        harness_planner.prepare_registered_plan(**args)
    args = _setup(monkeypatch)
    args["policy_usuario_id"] = "other"
    with pytest.raises(harness_planner.HarnessPlanDenied, match="IDENTITY_MISMATCH"):
        harness_planner.prepare_registered_plan(**args)


@pytest.mark.parametrize("overrides", [
    {"data_classification": DataClassification.PUBLIC},
    {"risk": RiskLevel.R0},
    {"procedure": "arbitrary"},
    {"capabilities": frozenset({"CODE_WRITE"})},
    {"external_egress": True},
    {"production_allowed": True},
    {"privilege_expansion": True},
])
def test_policy_cannot_downgrade_registry_contract(monkeypatch, overrides):
    args = _setup(monkeypatch)
    args["request"] = replace(args["request"], **overrides)
    with pytest.raises(harness_planner.HarnessPlanDenied, match="POLICY_CONTRACT_MISMATCH"):
        harness_planner.prepare_registered_plan(**args)


def test_canonical_gate_denies_scope_and_budget(monkeypatch):
    args = _setup(monkeypatch)
    args["context"] = replace(args["context"], user_allowed_scopes=frozenset({"empresa:2"}))
    with pytest.raises(harness_planner.HarnessPlanDenied, match="POLICY_DENIED"):
        harness_planner.prepare_registered_plan(**args)
    args = _setup(monkeypatch)
    args["request"] = replace(args["request"], budgets=BudgetRequest(sql_rows=21))
    with pytest.raises(harness_planner.HarnessPlanDenied, match="POLICY_DENIED"):
        harness_planner.prepare_registered_plan(**args)


def test_budget_nan_is_rejected(monkeypatch):
    args = _setup(monkeypatch)
    args["request"] = replace(args["request"], budgets=BudgetRequest(inference_cost_usd=float("nan")))
    with pytest.raises(harness_planner.HarnessPlanDenied, match="BUDGET_INVALID"):
        harness_planner.prepare_registered_plan(**args)


@pytest.mark.parametrize("skill_overrides", [
    {"lifecycle": "DRAFT"},
    {"external_egress": True},
    {"dependencies": ("other-skill",)},
    {"allowed_tools": ("unregistered-tool",)},
    {"required_capabilities": (SPEC.code, "CODE_WRITE")},
])
def test_unapproved_or_incompatible_skill_cannot_be_routed(monkeypatch, skill_overrides):
    args = _setup(monkeypatch, skill_overrides=skill_overrides)
    with pytest.raises(harness_planner.HarnessPlanDenied, match="PLAN_UNAVAILABLE"):
        harness_planner.prepare_registered_plan(**args)


def test_unregistered_version_and_unapproved_agent_cannot_be_routed(monkeypatch):
    args = _setup(monkeypatch)
    args["skill_refs"] = ((SPEC.procedure, "999"),)
    with pytest.raises(harness_planner.HarnessPlanDenied, match="PLAN_UNAVAILABLE"):
        harness_planner.prepare_registered_plan(**args)
    args = _setup(monkeypatch, agent_overrides={"status": "DRAFT"})
    with pytest.raises(harness_planner.HarnessPlanDenied, match="PLAN_UNAVAILABLE"):
        harness_planner.prepare_registered_plan(**args)


@pytest.mark.parametrize("executor", ["ai_gateway", "agent_reach", "shell"])
def test_external_or_unknown_executor_requires_separate_policy(monkeypatch, executor):
    args = _setup(monkeypatch)
    args["executor"] = executor
    with pytest.raises(harness_planner.HarnessPlanDenied, match="EXECUTOR_POLICY_REQUIRED"):
        harness_planner.prepare_registered_plan(**args)
