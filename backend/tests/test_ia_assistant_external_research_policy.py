"""No-network regression tests for exact-intent Agent Reach preview."""

from dataclasses import replace
from hashlib import sha256

import pytest

from core.agent_capability_policy import BudgetRequest, DataClassification, PolicyContext, PolicyRequest, RiskLevel
from core.agent_runtime_activation import RuntimeEnvironment
from modules.ia_assistant import external_research_policy as bridge


CAPS = frozenset({"EXTERNAL_RESEARCH"})
SCOPES = frozenset({"external:web"})
QUERY = "public tourism trends"
LIMITS = {
    "runtime_seconds": 30, "files_changed": 0, "lines_changed": 0,
    "external_calls": 1, "sql_rows": 0, "inference_cost_usd": 0,
}


def _args(monkeypatch):
    monkeypatch.setattr(bridge.access, "build_ai_access_context", lambda user: {
        "authorized": True, "source": "RBAC_SQL",
        "source_policy": "EDARSAHUB_ONLY", "usuario_id": "7",
    })

    def forbidden(*args, **kwargs):
        pytest.fail("preview attempted external execution")

    monkeypatch.setattr("core.agent_external_research_service.execute_external_research", forbidden)
    monkeypatch.setattr("core.agent_reach_public_search_executor.subprocess.run", forbidden)
    return dict(
        current_user={"email": "user@example.com"}, policy_usuario_id="7",
        query=QUERY,
        confirmed_public_query_sha256=sha256(QUERY.encode()).hexdigest(),
        request=PolicyRequest(
            capabilities=CAPS, scopes=SCOPES, risk=RiskLevel.R1,
            data_classification=DataClassification.PUBLIC,
            budgets=BudgetRequest(runtime_seconds=20, external_calls=1),
            external_egress=True, procedure="agent-reach-external-research",
        ),
        context=PolicyContext(
            user_allowed_capabilities=CAPS, agent_allowed_capabilities=CAPS,
            environment_allowed_capabilities=CAPS, policy_allowed_capabilities=CAPS,
            user_allowed_scopes=SCOPES, agent_allowed_scopes=SCOPES,
            environment_allowed_scopes=SCOPES, policy_allowed_scopes=SCOPES,
            budget_limits=LIMITS.copy(),
        ),
        environment=RuntimeEnvironment.DEVELOPMENT,
    )


def test_exact_public_intent_can_be_previewed_without_execution(monkeypatch):
    result = bridge.prepare_public_research(**_args(monkeypatch))
    assert result.allowed is True
    assert result.status == "PREVIEW_ONLY"
    assert result.execution_ready is False
    assert result.query_sha256 == sha256(QUERY.encode()).hexdigest()
    assert result.effective_scopes == ("external:web",)
    assert result.procedure == "agent-reach-external-research"
    assert QUERY not in repr(result)


def test_changed_query_requires_new_confirmation(monkeypatch):
    args = _args(monkeypatch)
    args["query"] += " changed"
    result = bridge.prepare_public_research(**args)
    assert not result.allowed
    assert result.reasons == ("IA_RESEARCH_EXACT_QUERY_CONFIRMATION_REQUIRED",)
    assert result.query_sha256 is None


def test_canonical_query_policy_still_rejects_sensitive_pattern(monkeypatch):
    args = _args(monkeypatch)
    query = "password: example"
    args.update(query=query, confirmed_public_query_sha256=sha256(query.encode()).hexdigest())
    result = bridge.prepare_public_research(**args)
    assert not result.allowed
    assert "AGENT_REACH_SENSITIVE_OR_DATA_ACCESS_PATTERN" in result.reasons
    assert query not in repr(result)


@pytest.mark.parametrize("principal", [
    {"authorized": False},
    {"authorized": "true", "source": "RBAC_SQL", "source_policy": "EDARSAHUB_ONLY", "usuario_id": "7"},
    {"authorized": True, "source": "OTHER", "source_policy": "EDARSAHUB_ONLY", "usuario_id": "7"},
])
def test_untrusted_rbac_context_denied(monkeypatch, principal):
    args = _args(monkeypatch)
    monkeypatch.setattr(bridge.access, "build_ai_access_context", lambda user: principal)
    result = bridge.prepare_public_research(**args)
    assert not result.allowed
    assert result.reasons == ("IA_RESEARCH_RBAC_DENIED",)


def test_principal_mismatch_denied(monkeypatch):
    args = _args(monkeypatch)
    args["policy_usuario_id"] = "8"
    assert bridge.prepare_public_research(**args).reasons == ("IA_RESEARCH_IDENTITY_MISMATCH",)


@pytest.mark.parametrize("changes", [
    {"data_classification": DataClassification.CONFIDENTIAL},
    {"data_classification": "PUBLIC"},
    {"risk": RiskLevel.R2},
    {"risk": 1},
    {"external_egress": False},
    {"production_allowed": True},
    {"privilege_expansion": True},
    {"approval_granted": True},
    {"capabilities": frozenset({"EXTERNAL_RESEARCH", "CODE_WRITE"})},
    {"scopes": frozenset({"external:web", "sql:all"})},
    {"procedure": "other"},
])
def test_policy_cannot_expand_or_reclassify_research(monkeypatch, changes):
    args = _args(monkeypatch)
    args["request"] = replace(args["request"], **changes)
    result = bridge.prepare_public_research(**args)
    assert not result.allowed
    assert result.reasons == ("IA_RESEARCH_POLICY_CONTRACT_MISMATCH",)


@pytest.mark.parametrize("budget", [
    BudgetRequest(runtime_seconds=20, external_calls=2),
    BudgetRequest(runtime_seconds=20, external_calls=True),
    BudgetRequest(runtime_seconds=0, external_calls=1),
    BudgetRequest(runtime_seconds=31, external_calls=1),
    BudgetRequest(runtime_seconds=20, external_calls=1, sql_rows=1),
    BudgetRequest(runtime_seconds=20, external_calls=1, files_changed=1),
    BudgetRequest(runtime_seconds=20, external_calls=1, inference_cost_usd=float("nan")),
])
def test_exact_search_budget_required(monkeypatch, budget):
    args = _args(monkeypatch)
    args["request"] = replace(args["request"], budgets=budget)
    assert bridge.prepare_public_research(**args).reasons == ("IA_RESEARCH_BUDGET_INVALID",)


def test_canonical_policy_denies_missing_capabilities_scope_and_budget(monkeypatch):
    args = _args(monkeypatch)
    args["context"] = replace(args["context"], user_allowed_capabilities=frozenset())
    result = bridge.prepare_public_research(**args)
    assert not result.allowed
    assert "CAPABILITY_NOT_EFFECTIVE" in result.reasons
    args = _args(monkeypatch)
    args["context"] = replace(args["context"], agent_allowed_scopes=frozenset())
    assert "SCOPE_NOT_EFFECTIVE" in bridge.prepare_public_research(**args).reasons
    args = _args(monkeypatch)
    args["context"] = replace(args["context"], budget_limits={**LIMITS, "external_calls": 0})
    assert "BUDGET_EXCEEDED:external_calls" in bridge.prepare_public_research(**args).reasons


@pytest.mark.parametrize("environment", [RuntimeEnvironment.PRODUCTION, RuntimeEnvironment.STAGING, "development"])
def test_only_explicit_development_preview(monkeypatch, environment):
    args = _args(monkeypatch)
    args["environment"] = environment
    assert bridge.prepare_public_research(**args).reasons == ("IA_RESEARCH_DEVELOPMENT_ONLY",)
