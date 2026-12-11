"""Regression tests for the non-executable IA Assistant inference bridge."""

from dataclasses import replace

import pytest

from core.agent_capability_policy import (
    BudgetRequest,
    DataClassification,
    PolicyContext,
    PolicyRequest,
    RiskLevel,
)
from core.ai_gateway_policy_adapter import ModelCandidate, ModelRouteRequest
from modules.ia_assistant import inference_policy


@pytest.fixture
def parameters(monkeypatch):
    monkeypatch.setattr(
        inference_policy.access,
        "build_ai_access_context",
        lambda _user: {
            "authorized": True,
            "source": "RBAC_SQL",
            "source_policy": "EDARSAHUB_ONLY",
            "usuario_id": "7",
        },
    )
    caps = frozenset({"AI_INFERENCE"})
    scopes = frozenset({
        "ai:provider:provider-a",
        "ai:model:provider-a/model-cheap",
        "ai:model:provider-a/model-expensive",
    })
    context = PolicyContext(
        user_allowed_capabilities=caps,
        agent_allowed_capabilities=caps,
        environment_allowed_capabilities=caps,
        policy_allowed_capabilities=caps,
        user_allowed_scopes=scopes,
        agent_allowed_scopes=scopes,
        environment_allowed_scopes=scopes,
        policy_allowed_scopes=scopes,
        budget_limits={
            "runtime_seconds": 60,
            "files_changed": 0,
            "lines_changed": 0,
            "external_calls": 1,
            "sql_rows": 0,
            "inference_cost_usd": 1.0,
        },
    )
    request = PolicyRequest(
        capabilities=caps,
        scopes=scopes,
        risk=RiskLevel.R1,
        data_classification=DataClassification.PUBLIC,
        budgets=BudgetRequest(external_calls=1, inference_cost_usd=0.50),
        external_egress=True,
        procedure="ai-model-routing",
    )
    common = {
        "capabilities": frozenset({"TEXT"}),
        "allowed_data_classifications": frozenset({DataClassification.PUBLIC}),
        "max_risk": RiskLevel.R2,
    }
    candidates = (
        ModelCandidate("provider-a", "model-expensive", input_cost_per_1k_usd=0.05,
                       output_cost_per_1k_usd=0.10, **common),
        ModelCandidate("provider-a", "model-cheap", input_cost_per_1k_usd=0.01,
                       output_cost_per_1k_usd=0.02, **common),
    )
    return dict(
        current_user={"email": "test@example.com"},
        policy_usuario_id="7",
        route=ModelRouteRequest(frozenset({"TEXT"}), 1000, 1000),
        request=request,
        context=context,
        candidates=candidates,
    )


def test_prepares_canonical_lowest_cost_route_without_transport(parameters):
    decision = inference_policy.prepare_public_inference_route(**parameters)
    assert decision.allowed is True
    assert decision.downstream.prepared.provider == "provider-a"
    assert decision.downstream.prepared.model == "model-cheap"
    assert decision.downstream.prepared.estimated_cost_usd == pytest.approx(0.03)


def test_denies_rbac_before_model_routing(parameters, monkeypatch):
    monkeypatch.setattr(
        inference_policy.access, "build_ai_access_context",
        lambda _user: {"authorized": False, "source": "RBAC_SQL"},
    )
    monkeypatch.setattr(
        inference_policy, "authorize_ai_inference_execution",
        lambda *_args: pytest.fail("gateway reached without RBAC"),
    )
    decision = inference_policy.prepare_public_inference_route(**parameters)
    assert decision.allowed is False
    assert decision.downstream is None


def test_denies_policy_for_different_sql_principal(parameters):
    parameters["policy_usuario_id"] = "8"
    decision = inference_policy.prepare_public_inference_route(**parameters)
    assert decision.allowed is False
    assert "IA_INFERENCE_POLICY_IDENTITY_MISMATCH" in decision.reasons


@pytest.mark.parametrize("classification", [
    DataClassification.INTERNAL,
    DataClassification.CONFIDENTIAL,
    DataClassification.PII,
    DataClassification.FINANCIAL_PRIVATE,
    DataClassification.SECRET,
    "PUBLIC",
])
def test_denies_nonpublic_or_untyped_classification(parameters, classification):
    parameters["request"] = replace(
        parameters["request"], data_classification=classification,
    )
    decision = inference_policy.prepare_public_inference_route(**parameters)
    assert decision.allowed is False
    assert "EGRESS_DATA_CLASSIFICATION_FORBIDDEN" in decision.reasons
    assert decision.downstream is None


def test_denies_missing_authoritative_policy_context(parameters):
    parameters["context"] = None
    assert inference_policy.prepare_public_inference_route(**parameters).allowed is False


def test_respects_missing_effective_provider_scope(parameters):
    parameters["context"] = replace(
        parameters["context"], user_allowed_scopes=frozenset(),
    )
    decision = inference_policy.prepare_public_inference_route(**parameters)
    assert decision.allowed is False
    assert "SCOPE_NOT_EFFECTIVE" in decision.reasons


def test_respects_canonical_cost_budget(parameters):
    parameters["request"] = replace(
        parameters["request"],
        budgets=BudgetRequest(external_calls=1, inference_cost_usd=0.001),
    )
    decision = inference_policy.prepare_public_inference_route(**parameters)
    assert decision.allowed is False
    assert "AI_GATEWAY_NO_AUTHORIZED_ROUTE" in decision.reasons


def test_rejects_nonfinite_candidate_cost(parameters):
    parameters["candidates"] = (
        replace(parameters["candidates"][0], input_cost_per_1k_usd=float("nan")),
    )
    decision = inference_policy.prepare_public_inference_route(**parameters)
    assert decision.allowed is False
    assert "IA_INFERENCE_BUDGET_INVALID" in decision.reasons


def test_rejects_no_external_call_budget(parameters):
    parameters["request"] = replace(
        parameters["request"],
        budgets=BudgetRequest(external_calls=0, inference_cost_usd=0.50),
    )
    decision = inference_policy.prepare_public_inference_route(**parameters)
    assert decision.allowed is False
    assert "IA_INFERENCE_ESTIMATE_INVALID" in decision.reasons
