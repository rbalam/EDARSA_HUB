"""Comprehensive P1C–P5 acceptance test suite for AI Inference Authority & FinOps IA (ML-02).

Covers every Section 5 acceptance criterion from AI_INFERENCE_AUTHORITY_CONTRACT.md:
- Positive valid PUBLIC route with mock provider and exact Decimal accounting
- Unknown / private / PII / secret / RBAC-internal / SQL-row denial BEFORE credentials or transport
- Forged client overrides ignored
- Identity / tenant mismatch, truncated visibility scope, inactive user, non-SQL auth source
- Shared-server ambiguity fail-closed
- Revoked, expired, future, and IA_ASSISTANT_VER-only (no AI_INFERENCE) grants
- Missing provider/model scope
- Tariff gap and tariff overlap rejection
- Missing/stale currency rate provenance, missing/ambiguous/exhausted budgets, most-restrictive limit, no cross-tenant borrowing
- Nonfinite (NaN/Inf), negative, and boolean numeric validation
- Multi-threaded concurrent reservation contention (atomic budget integrity)
- Idempotent identical replay (no duplicate dispatch) vs conflicting payload rejection
- Timeout / missing usage -> AMBIGUOUS (unknown != 0, reserve held) + explicit reconciliation
- Idempotent settlement + conflict rejection
- Pre-dispatch rollback/release + forbidden post-dispatch release
- Provider interchangeability & bounded policy-revalidated failover (openai, gemini, claude, local, antigravity)
- Zero fallback after policy/RBAC/PII/budget denial
- Audit redaction (zero prompts, secrets, PII, or raw provider text)
- Fail-closed default SQL repository (absent migration)
- Zero live network calls (socket blocked) and production_touched=False
"""
from __future__ import annotations

import socket
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
for p in (REPO_ROOT, BACKEND_ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from core.agent_capability_policy import DataClassification, RiskLevel
from modules.agent_harness import ai_inference_authority as auth


NOW = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def forbid_all_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guarantee zero live network activity across the entire test suite."""
    def _deny_network(*_args, **_kwargs):
        raise AssertionError("LIVE_NETWORK_CALL_FORBIDDEN_IN_ML02_TESTS")

    monkeypatch.setattr(socket, "create_connection", _deny_network)


def _usd_rate(
    *,
    effective_from: datetime = NOW - timedelta(days=30),
    effective_to: datetime | None = NOW + timedelta(days=30),
) -> auth.CurrencyRateRecord:
    return auth.CurrencyRateRecord(
        currency="USD",
        usd_per_unit=Decimal("1"),
        effective_from_utc=effective_from,
        effective_to_utc=effective_to,
        rate_source="CANONICAL_USD_BASE",
        rate_date="2026-12-15",
        approved_by="FINOPS-CTRL-01",
    )


def _mxn_rate(
    *,
    usd_per_mxn: Decimal = Decimal("0.05"),
    effective_from: datetime = NOW - timedelta(days=1),
    effective_to: datetime | None = NOW + timedelta(days=1),
) -> auth.CurrencyRateRecord:
    return auth.CurrencyRateRecord(
        currency="MXN",
        usd_per_unit=usd_per_mxn,
        effective_from_utc=effective_from,
        effective_to_utc=effective_to,
        rate_source="BANXICO_FIX_SQL",
        rate_date="2026-12-15",
        approved_by="FINOPS-CTRL-01",
    )


def _principal(**overrides) -> auth.ServerPrincipalContext:
    base = dict(
        usuario_id="42",
        empresa_id="1",
        unidad_negocio_pk="10",
        authorized=True,
        auth_source="RBAC_SQL",
        source_policy="EDARSAHUB_ONLY",
        permission_codes=frozenset({"IA_ASSISTANT_VER", "AI_INFERENCE"}),
        empresa_ids_allowed=frozenset({"1"}),
        unidad_pks_allowed=frozenset({"10"}),
        active=True,
        servidor_id="SRV-01",
        available_servidor_ids=("SRV-01",),
        scope_truncated=False,
    )
    base.update(overrides)
    return auth.ServerPrincipalContext(**base)


def _providers() -> tuple[auth.ProviderRecord, ...]:
    start = NOW - timedelta(days=30)
    end = NOW + timedelta(days=365)
    return (
        auth.ProviderRecord(
            provider_id="openai",
            display_name="OpenAI Public Gateway",
            status="ACTIVE",
            allowed_adapter="openai",
            credential_ref="secret://edarsahub/ai/openai",
            egress_region="us-central1",
            egress_policy="PUBLIC_ONLY",
            effective_from_utc=start,
            effective_to_utc=end,
        ),
        auth.ProviderRecord(
            provider_id="gemini",
            display_name="Google Gemini Gateway",
            status="ACTIVE",
            allowed_adapter="gemini",
            credential_ref="secret://edarsahub/ai/gemini",
            egress_region="us-central1",
            egress_policy="PUBLIC_ONLY",
            effective_from_utc=start,
            effective_to_utc=end,
        ),
        auth.ProviderRecord(
            provider_id="claude",
            display_name="Anthropic Claude Gateway",
            status="ACTIVE",
            allowed_adapter="claude",
            credential_ref="secret://edarsahub/ai/claude",
            egress_region="us-east1",
            egress_policy="PUBLIC_ONLY",
            effective_from_utc=start,
            effective_to_utc=end,
        ),
        auth.ProviderRecord(
            provider_id="local",
            display_name="Local Inference Engine",
            status="ACTIVE",
            allowed_adapter="local",
            credential_ref="vault://edarsahub/ai/local",
            egress_region="onprem-merida",
            egress_policy="LOCAL_ONLY",
            effective_from_utc=start,
            effective_to_utc=end,
        ),
        auth.ProviderRecord(
            provider_id="antigravity",
            display_name="Antigravity Orchestrator Provider",
            status="ACTIVE",
            allowed_adapter="antigravity",
            credential_ref="sm://edarsahub/ai/antigravity",
            egress_region="us-central1",
            egress_policy="PUBLIC_ONLY",
            effective_from_utc=start,
            effective_to_utc=end,
        ),
    )


def _models() -> tuple[auth.ModelRecord, ...]:
    start = NOW - timedelta(days=30)
    end = NOW + timedelta(days=365)
    common = dict(
        capabilities=frozenset({"TEXT", "REASONING"}),
        allowed_data_classifications=frozenset({DataClassification.PUBLIC}),
        max_risk=RiskLevel.R2,
        max_input_tokens=32_000,
        max_output_tokens=8_000,
        effective_from_utc=start,
        effective_to_utc=end,
        enabled=True,
    )
    return (
        auth.ModelRecord("openai", "gpt-4o-mini-2026-01", "2026-01", **common),
        auth.ModelRecord("gemini", "gemini-2.5-flash-001", "001", **common),
        auth.ModelRecord("claude", "claude-3-7-sonnet-202602", "202602", **common),
        auth.ModelRecord("local", "qwen-2.5-14b-int4", "14b-int4", **common),
        auth.ModelRecord("antigravity", "agy-public-v1", "v1", **common),
    )


def _tariffs() -> tuple[auth.TariffVersion, ...]:
    start = NOW - timedelta(days=30)
    end = NOW + timedelta(days=365)
    rate = _usd_rate()
    return (
        # gemini is cheapest ($0.01 + $0.02 = $0.03 per 1k/1k)
        auth.TariffVersion(
            "tar-gemini-1", "v1", "gemini", "gemini-2.5-flash-001", "001",
            "USD", 1000, Decimal("0.01"), Decimal("0.02"), start, "FINOPS-APPR-1", rate, end,
        ),
        # openai second ($0.02 + $0.04 = $0.06 per 1k/1k)
        auth.TariffVersion(
            "tar-openai-1", "v1", "openai", "gpt-4o-mini-2026-01", "2026-01",
            "USD", 1000, Decimal("0.02"), Decimal("0.04"), start, "FINOPS-APPR-1", rate, end,
        ),
        # claude third ($0.03 + $0.06 = $0.09 per 1k/1k)
        auth.TariffVersion(
            "tar-claude-1", "v1", "claude", "claude-3-7-sonnet-202602", "202602",
            "USD", 1000, Decimal("0.03"), Decimal("0.06"), start, "FINOPS-APPR-1", rate, end,
        ),
        # local ($0.04 + $0.04 = $0.08 per 1k/1k)
        auth.TariffVersion(
            "tar-local-1", "v1", "local", "qwen-2.5-14b-int4", "14b-int4",
            "USD", 1000, Decimal("0.04"), Decimal("0.04"), start, "FINOPS-APPR-1", rate, end,
        ),
        # antigravity ($0.05 + $0.05 = $0.10 per 1k/1k)
        auth.TariffVersion(
            "tar-agy-1", "v1", "antigravity", "agy-public-v1", "v1",
            "USD", 1000, Decimal("0.05"), Decimal("0.05"), start, "FINOPS-APPR-1", rate, end,
        ),
    )


def _grant(**overrides) -> auth.InferenceGrant:
    base = dict(
        grant_id="grant-001",
        usuario_id="42",
        role_code="ANALISTA_IA",
        empresa_id="1",
        unidad_negocio_pk="10",
        servidor_id="SRV-01",
        capabilities=frozenset({"AI_INFERENCE"}),
        allowed_providers=frozenset({"openai", "gemini", "claude", "local", "antigravity"}),
        allowed_models=frozenset({
            "openai/gpt-4o-mini-2026-01",
            "gemini/gemini-2.5-flash-001",
            "claude/claude-3-7-sonnet-202602",
            "local/qwen-2.5-14b-int4",
            "antigravity/agy-public-v1",
        }),
        allowed_model_capabilities=frozenset({"TEXT", "REASONING"}),
        max_risk=RiskLevel.R2,
        max_data_classification=DataClassification.PUBLIC,
        effective_from_utc=NOW - timedelta(days=5),
        effective_to_utc=NOW + timedelta(days=30),
        approval_ref="RBAC-APPR-100",
        revoked=False,
    )
    base.update(overrides)
    return auth.InferenceGrant(**base)


def _budget(**overrides) -> auth.BudgetPolicy:
    base = dict(
        budget_id="bud-unit-10",
        version="v1",
        owner_id="FINOPS-OWNER-1",
        empresa_id="1",
        unidad_negocio_pk="10",
        usuario_id=None,
        capability="AI_INFERENCE",
        period_code="2026-12",
        period_start_utc=NOW - timedelta(days=14),
        period_end_utc=NOW + timedelta(days=17),
        currency="USD",
        limit_amount=Decimal("5.00"),
        spent_amount=Decimal("0.00"),
        reserved_amount=Decimal("0.00"),
        max_external_calls=3,
        max_request_cost_usd=Decimal("0.50"),
        status="ACTIVE",
        approval_ref="FIN-BUD-2026-12",
        currency_rate_provenance=_usd_rate(),
    )
    base.update(overrides)
    return auth.BudgetPolicy(**base)


def _intent(**overrides) -> auth.InferenceIntentRequest:
    base = dict(
        correlation_id="corr-001",
        idempotency_key="idem-001",
        required_model_capabilities=frozenset({"TEXT"}),
        estimated_input_tokens=1000,
        estimated_output_tokens=1000,
        payload=auth.OutboundInferencePayload(
            user_prompt="Resume las mejores practicas publicas de inventario FIFO para restaurantes.",
            system_instructions="Responde en espanol claro con ejemplos genericos publicos.",
            declared_classification=DataClassification.PUBLIC,
        ),
        risk=RiskLevel.R1,
        allow_fallback=False,
        max_fallback_attempts=1,
    )
    base.update(overrides)
    return auth.InferenceIntentRequest(**base)


def _build_orchestrator(
    *,
    providers=None,
    models=None,
    tariffs=None,
    grants=None,
    budgets=None,
    adapters=None,
    forced_snapshot=None,
) -> tuple[auth.GovernedInferenceOrchestrator, auth.InMemoryInferenceAuthorityRepository, auth.ProviderAdapterRegistry]:
    repo = auth.InMemoryInferenceAuthorityRepository(
        providers=_providers() if providers is None else providers,
        models=_models() if models is None else models,
        tariffs=_tariffs() if tariffs is None else tariffs,
        grants=(_grant(),) if grants is None else grants,
        budgets=(_budget(),) if budgets is None else budgets,
        forced_snapshot=forced_snapshot,
    )
    registry = auth.ProviderAdapterRegistry.default_mock_registry() if adapters is None else adapters
    orch = auth.GovernedInferenceOrchestrator(repository=repo, adapter_registry=registry)
    return orch, repo, registry


# ---------------------------------------------------------------------------
# 1. Positive Valid PUBLIC Route with Mock Provider & Exact Decimal Accounting
# ---------------------------------------------------------------------------


def test_positive_valid_public_route_selects_lowest_cost_via_canonical_gateway():
    orch, repo, registry = _build_orchestrator()
    # Replace gemini adapter with known actual tokens (500 in, 500 out -> $0.015)
    gemini_adapter = auth.MockPolicyGovernedProviderAdapter(
        "gemini", measured_input_tokens=500, measured_output_tokens=500
    )
    registry.register(gemini_adapter)

    outcome = orch.execute(_principal(), _intent(), now_utc=NOW)
    assert outcome.allowed is True
    assert outcome.status == "SETTLED"
    assert outcome.production_touched is False
    assert outcome.provider_id == "gemini"
    assert outcome.model_id == "gemini-2.5-flash-001"
    assert outcome.output_text is not None and "gemini" in outcome.output_text
    assert gemini_adapter.dispatch_count == 1
    assert outcome.reservation is not None
    assert outcome.reservation.state == auth.ReservationState.SETTLED
    assert outcome.reservation.reserved_cost_usd == Decimal("0.030000")
    assert outcome.reservation.actual_cost_usd == Decimal("0.015000")
    assert outcome.reservation.usage_known is True

    # Budget moved reserve -> exact actual spent
    bud = repo.get_budget_state("bud-unit-10")
    assert bud is not None
    assert bud.reserved_amount == Decimal("0.000000")
    assert bud.spent_amount == Decimal("0.015000")


# ---------------------------------------------------------------------------
# 2. Unknown / Private / PII / Secret / RBAC / SQL Denial BEFORE Transport
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        auth.OutboundInferencePayload(user_prompt="Contacta a juan.perez@edarsa.com.mx para el reporte"),
        auth.OutboundInferencePayload(user_prompt="Consulta normal", context_text="Clave API sk-1234567890abcdef"),
        auth.OutboundInferencePayload(user_prompt="Explica", tool_results=("SELECT * FROM dbo.Unidades_Negocio",)),
        auth.OutboundInferencePayload(user_prompt="Explica", system_instructions="UsuarioID=42 RBAC_SQL RolID=1"),
        auth.OutboundInferencePayload(user_prompt="Explica", attachments=("ventas_total cuadre_z de sucursal 130MID",)),
        auth.OutboundInferencePayload(user_prompt="Explica", conversation_history=({"role": "user", "text": "salario nomina empleado_id 99"},)),
        auth.OutboundInferencePayload(user_prompt="[UNCLASSIFIED] contenido desconocido"),
        auth.OutboundInferencePayload(user_prompt="   "),
        auth.OutboundInferencePayload(user_prompt="Texto publico", declared_classification=DataClassification.CONFIDENTIAL),
        auth.OutboundInferencePayload(user_prompt="Texto publico", declared_classification="PUBLIC"),
        auth.OutboundInferencePayload(
            user_prompt="Texto publico",
            provider_history_id="thread-123",
            provider_history_verified_public=False,
            provider_history_owner_usuario_id="42",
        ),
        auth.OutboundInferencePayload(
            user_prompt="Texto publico",
            provider_history_id="thread-123",
            provider_history_verified_public=True,
            provider_history_owner_usuario_id="999",  # different owner!
        ),
    ],
)
def test_unknown_private_pii_secret_denied_before_snapshot_or_transport(payload: auth.OutboundInferencePayload):
    # Use FAIL-CLOSED SQL repo AND spy adapter: neither should even be touched!
    registry = auth.ProviderAdapterRegistry.default_mock_registry()
    orch = auth.GovernedInferenceOrchestrator(
        repository=auth.FailClosedSQLInferenceAuthorityRepository(),
        adapter_registry=registry,
    )
    outcome = orch.execute(_principal(), _intent(payload=payload), now_utc=NOW)
    assert outcome.allowed is False
    assert outcome.status == "DENIED_DATA_CLASSIFICATION"
    assert "EGRESS_DATA_CLASSIFICATION_FORBIDDEN" in outcome.reasons
    assert outcome.production_touched is False
    assert outcome.attempts == 0
    for pid in registry.registered_providers():
        assert registry.get(pid).dispatch_count == 0


# ---------------------------------------------------------------------------
# 3. Forged Client Overrides Ignored
# ---------------------------------------------------------------------------


def test_forged_client_inputs_are_completely_ignored():
    orch, repo, _ = _build_orchestrator(
        budgets=(_budget(limit_amount=Decimal("0.01"), max_request_cost_usd=Decimal("0.01")),)
    )
    forged_intent = _intent(
        forged_client_overrides={
            "budget_limit_usd": 999999.0,
            "approval_granted": True,
            "data_classification": "PUBLIC",
            "allowed_providers": ["openai"],
            "prepared_route": {"provider": "openai", "model": "gpt-4o-mini-2026-01", "estimated_cost_usd": 0.0},
        }
    )
    # Server budget is $0.01, cheapest model costs $0.03 -> MUST STILL DENY despite forged overrides!
    outcome = orch.execute(_principal(), forged_intent, now_utc=NOW)
    assert outcome.allowed is False
    assert outcome.forged_client_fields_ignored is True
    assert outcome.production_touched is False
    assert repo.get_audit_events()[-1]["forged_client_fields_ignored"] is True


# ---------------------------------------------------------------------------
# 4. Identity / Tenant Mismatch & Shared-Server Ambiguity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "principal_overrides,expected_reason",
    [
        ({"authorized": False}, "RBAC_PRINCIPAL_NOT_AUTHORIZED"),
        ({"active": False}, "RBAC_PRINCIPAL_INACTIVE"),
        ({"auth_source": "CLIENT_HEADER"}, "RBAC_SOURCE_NOT_SQL"),
        ({"source_policy": "EXTERNAL"}, "RBAC_SOURCE_POLICY_INVALID"),
        ({"scope_truncated": True}, "RBAC_SCOPE_TRUNCATED_DENIED"),
        ({"empresa_ids_allowed": frozenset()}, "TENANT_EMPRESA_SCOPE_DENIED"),
        ({"unidad_pks_allowed": frozenset({"99"})}, "TENANT_UNIDAD_SCOPE_DENIED"),
        ({"servidor_id": None, "available_servidor_ids": ("SRV-01", "SRV-02")}, "SHARED_SERVER_AMBIGUITY_DENIED"),
        ({"servidor_id": "SRV-99", "available_servidor_ids": ("SRV-01", "SRV-02")}, "SHARED_SERVER_MEMBERSHIP_DENIED"),
    ],
)
def test_principal_tenant_and_shared_server_ambiguity_fail_closed(principal_overrides, expected_reason):
    orch, _, _ = _build_orchestrator()
    outcome = orch.execute(_principal(**principal_overrides), _intent(), now_utc=NOW)
    assert outcome.allowed is False
    assert expected_reason in outcome.reasons


def test_snapshot_identity_and_tenant_mismatch_and_expiry_fail_closed():
    # Snapshot belongs to user 99, principal is user 42
    foreign_snap = auth.AuthoritySnapshot(
        snapshot_id="snap-foreign",
        policy_revision="pol-1",
        created_at_utc=NOW - timedelta(minutes=1),
        expires_at_utc=NOW + timedelta(minutes=5),
        usuario_id="99",
        empresa_id="1",
        unidad_negocio_pk="10",
        providers=_providers(),
        models=_models(),
        tariffs=_tariffs(),
        grants=(_grant(usuario_id="99"),),
        budgets=(_budget(),),
    )
    orch, _, _ = _build_orchestrator(forced_snapshot=foreign_snap)
    res = orch.execute(_principal(usuario_id="42"), _intent(), now_utc=NOW)
    assert res.allowed is False
    assert "SNAPSHOT_IDENTITY_OR_TENANT_MISMATCH" in res.reasons

    # Expired snapshot denied
    expired_snap = auth.AuthoritySnapshot(
        snapshot_id="snap-expired",
        policy_revision="pol-1",
        created_at_utc=NOW - timedelta(minutes=10),
        expires_at_utc=NOW - timedelta(seconds=1),
        usuario_id="42",
        empresa_id="1",
        unidad_negocio_pk="10",
        providers=_providers(),
        models=_models(),
        tariffs=_tariffs(),
        grants=(_grant(),),
        budgets=(_budget(),),
    )
    orch2, _, _ = _build_orchestrator(forced_snapshot=expired_snap)
    res2 = orch2.execute(_principal(), _intent(), now_utc=NOW)
    assert res2.allowed is False
    assert "SNAPSHOT_EXPIRED" in res2.reasons

    # Mixed-tenant snapshot rejected at construction time
    with pytest.raises(auth.AuthorityValidationError, match="SNAPSHOT_MIXED_TENANT"):
        auth.AuthoritySnapshot(
            snapshot_id="snap-mixed",
            policy_revision="pol-1",
            created_at_utc=NOW,
            expires_at_utc=NOW + timedelta(minutes=5),
            usuario_id="42",
            empresa_id="1",
            unidad_negocio_pk="10",
            providers=_providers(),
            models=_models(),
            tariffs=_tariffs(),
            grants=(_grant(empresa_id="2"),),
            budgets=(_budget(),),
        )


# ---------------------------------------------------------------------------
# 5. Revoked, Expired, Future, Missing AI_INFERENCE, and Missing Model Scope Grants
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "grant_overrides,expected_reason",
    [
        ({"revoked": True}, "GRANT_REVOKED"),
        ({"effective_to_utc": NOW - timedelta(seconds=1)}, "GRANT_EXPIRED"),
        ({"effective_from_utc": NOW + timedelta(minutes=5)}, "GRANT_NOT_YET_EFFECTIVE"),
        ({"capabilities": frozenset({"IA_ASSISTANT_VER"})}, "GRANT_AI_INFERENCE_MISSING"),
        ({"allowed_providers": frozenset()}, "GRANT_PROVIDER_SCOPE_EMPTY"),
        ({"allowed_models": frozenset()}, "GRANT_MODEL_SCOPE_EMPTY"),
    ],
)
def test_grant_revoked_expired_or_missing_scope_denied(grant_overrides, expected_reason):
    orch, _, _ = _build_orchestrator(grants=(_grant(**grant_overrides),))
    outcome = orch.execute(_principal(), _intent(), now_utc=NOW)
    assert outcome.allowed is False
    assert expected_reason in outcome.reasons


def test_missing_model_scope_for_candidate_is_denied_by_gateway():
    # Grant allows provider openai but only an unconfigured model -> gateway denies
    g = _grant(
        allowed_providers=frozenset({"openai"}),
        allowed_models=frozenset({"openai/nonexistent-model-001"}),
    )
    orch, _, _ = _build_orchestrator(grants=(g,))
    outcome = orch.execute(_principal(), _intent(), now_utc=NOW)
    assert outcome.allowed is False
    assert "AI_GATEWAY_NO_AUTHORIZED_ROUTE" in outcome.reasons


# ---------------------------------------------------------------------------
# 6. Tariff Gap, Tariff Overlap, Stale Currency Rate & Budget Policy Guards
# ---------------------------------------------------------------------------


def test_tariff_overlap_rejected_and_tariff_gap_denied():
    rate = _usd_rate()
    t1 = auth.TariffVersion(
        "t1", "v1", "openai", "gpt-4o-mini-2026-01", "2026-01",
        "USD", 1000, Decimal("0.02"), Decimal("0.04"),
        NOW - timedelta(days=10), "APPR-1", rate, NOW + timedelta(days=10),
    )
    t2_overlap = auth.TariffVersion(
        "t2", "v2", "openai", "gpt-4o-mini-2026-01", "2026-01",
        "USD", 1000, Decimal("0.03"), Decimal("0.05"),
        NOW - timedelta(days=1), "APPR-2", rate, NOW + timedelta(days=20),
    )
    with pytest.raises(auth.TariffOverlapError, match="TARIFF_WINDOW_OVERLAP"):
        auth.validate_tariff_windows((t1, t2_overlap))

    # Tariff gap: only expired tariff exists at NOW
    t_expired = auth.TariffVersion(
        "t-old", "v1", "openai", "gpt-4o-mini-2026-01", "2026-01",
        "USD", 1000, Decimal("0.02"), Decimal("0.04"),
        NOW - timedelta(days=20), "APPR-1", rate, NOW - timedelta(days=1),
    )
    orch, _, _ = _build_orchestrator(
        models=(_models()[0],),
        tariffs=(t_expired,),
    )
    outcome = orch.execute(_principal(), _intent(), now_utc=NOW)
    assert outcome.allowed is False
    assert "TARIFF_GAP_NO_EFFECTIVE_VERSION" in outcome.reasons


def test_missing_or_stale_currency_rate_and_budget_policies_fail_closed():
    # Missing currency rate provenance rejected at TariffVersion construction
    with pytest.raises(auth.AuthorityValidationError, match="TARIFF_CURRENCY_RATE_PROVENANCE_REQUIRED"):
        auth.TariffVersion(
            "t-norate", "v1", "openai", "gpt-4o-mini-2026-01", "2026-01",
            "MXN", 1000, Decimal("0.40"), Decimal("0.80"),
            NOW - timedelta(days=1), "APPR-1", None, NOW + timedelta(days=1),  # type: ignore[arg-type]
        )

    # Stale currency rate in tariff denied at runtime
    stale_rate = _mxn_rate(effective_from=NOW - timedelta(days=10), effective_to=NOW - timedelta(hours=1))
    t_stale = auth.TariffVersion(
        "t-mxn-stale", "v1", "openai", "gpt-4o-mini-2026-01", "2026-01",
        "MXN", 1000, Decimal("0.40"), Decimal("0.80"),
        NOW - timedelta(days=5), "APPR-1", stale_rate, NOW + timedelta(days=5),
    )
    orch_stale, _, _ = _build_orchestrator(models=(_models()[0],), tariffs=(t_stale,))
    res_stale = orch_stale.execute(_principal(), _intent(), now_utc=NOW)
    assert res_stale.allowed is False
    assert "CURRENCY_RATE_STALE_OR_NOT_EFFECTIVE" in res_stale.reasons

    # Absent budget denies
    orch_nobud, _, _ = _build_orchestrator(budgets=())
    res_nobud = orch_nobud.execute(_principal(), _intent(), now_utc=NOW)
    assert res_nobud.allowed is False
    assert "BUDGET_POLICY_MISSING_OR_INACTIVE" in res_nobud.reasons

    # Ambiguous duplicate active budgets for same scope + period deny
    orch_ambig, _, _ = _build_orchestrator(
        budgets=(_budget(budget_id="bud-a"), _budget(budget_id="bud-b"))
    )
    res_ambig = orch_ambig.execute(_principal(), _intent(), now_utc=NOW)
    assert res_ambig.allowed is False
    assert "BUDGET_POLICY_AMBIGUOUS" in res_ambig.reasons

    # Most restrictive effective limit applies (unit budget $5.00, user budget $0.02 < $0.03 cost -> DENY)
    orch_restrict, _, _ = _build_orchestrator(
        budgets=(
            _budget(budget_id="bud-unit", usuario_id=None, limit_amount=Decimal("5.00"), max_request_cost_usd=Decimal("1.00")),
            _budget(budget_id="bud-user", usuario_id="42", limit_amount=Decimal("0.02"), max_request_cost_usd=Decimal("0.02")),
        )
    )
    res_restrict = orch_restrict.execute(_principal(), _intent(), now_utc=NOW)
    assert res_restrict.allowed is False
    assert "AI_GATEWAY_NO_AUTHORIZED_ROUTE" in res_restrict.reasons

    # No cross-tenant borrowing: tenant 1/10 cannot borrow from tenant 2/20 budget
    other_tenant_bud = _budget(budget_id="bud-other", empresa_id="2", unidad_negocio_pk="20")
    orch_cross, _, _ = _build_orchestrator(budgets=(other_tenant_bud,))
    res_cross = orch_cross.execute(_principal(), _intent(), now_utc=NOW)
    assert res_cross.allowed is False
    assert "BUDGET_POLICY_MISSING_OR_INACTIVE" in res_cross.reasons


# ---------------------------------------------------------------------------
# 7. Nonfinite, Negative, and Invalid Numeric Values Rejected
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_price", [Decimal("-0.01"), Decimal("NaN"), Decimal("Infinity"), float("nan"), float("inf"), True])
def test_nonfinite_negative_and_bool_prices_rejected(bad_price):
    with pytest.raises(auth.AuthorityValidationError):
        auth.TariffVersion(
            "t-bad", "v1", "openai", "gpt-4o-mini-2026-01", "2026-01",
            "USD", 1000, bad_price, Decimal("0.02"),  # type: ignore[arg-type]
            NOW - timedelta(days=1), "APPR-1", _usd_rate(), NOW + timedelta(days=1),
        )


def test_negative_or_bool_token_estimates_denied():
    orch, _, _ = _build_orchestrator()
    res_neg = orch.execute(_principal(), _intent(estimated_input_tokens=-10), now_utc=NOW)
    assert res_neg.allowed is False
    assert "ESTIMATED_INPUT_TOKENS_INVALID_INT" in res_neg.reasons

    res_bool = orch.execute(_principal(), _intent(estimated_output_tokens=True), now_utc=NOW)  # type: ignore[arg-type]
    assert res_bool.allowed is False
    assert "ESTIMATED_OUTPUT_TOKENS_INVALID_INT" in res_bool.reasons


# ---------------------------------------------------------------------------
# 8. Concurrent Multi-Threaded Reservation Contention (Zero Oversubscription)
# ---------------------------------------------------------------------------


def test_concurrent_reservation_contention_never_overspends_budget():
    # Budget = $0.15, each request costs exactly $0.03 -> AT MOST 5 out of 16 concurrent threads can succeed!
    orch, repo, _ = _build_orchestrator(
        budgets=(_budget(limit_amount=Decimal("0.15"), max_request_cost_usd=Decimal("0.15")),)
    )

    def _run(i: int) -> auth.GovernedInferenceOutcome:
        return orch.execute(
            _principal(),
            _intent(correlation_id=f"corr-c-{i}", idempotency_key=f"idem-c-{i}"),
            now_utc=NOW,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(_run, range(16)))

    allowed = [o for o in outcomes if o.allowed]
    denied = [o for o in outcomes if not o.allowed]
    assert len(allowed) == 5
    assert len(denied) == 11

    bud = repo.get_budget_state("bud-unit-10")
    assert bud is not None
    assert bud.spent_amount == Decimal("0.150000")
    assert bud.reserved_amount == Decimal("0.000000")
    assert bud.remaining_amount_local() == Decimal("0")


# ---------------------------------------------------------------------------
# 9. Duplicate Identical Replay vs Conflicting Payload Rejection
# ---------------------------------------------------------------------------


def test_idempotent_replay_does_not_duplicate_dispatch_and_conflict_is_rejected():
    orch, _, registry = _build_orchestrator()
    gemini_adapter = registry.get("gemini")
    assert isinstance(gemini_adapter, auth.MockPolicyGovernedProviderAdapter)

    first = orch.execute(_principal(), _intent(idempotency_key="idem-fixed-1"), now_utc=NOW)
    assert first.allowed is True
    assert first.is_idempotent_replay is False
    assert gemini_adapter.dispatch_count == 1

    # Identical replay returns existing reservation WITHOUT a second dispatch
    replay = orch.execute(_principal(), _intent(idempotency_key="idem-fixed-1"), now_utc=NOW)
    assert replay.is_idempotent_replay is True
    assert replay.reservation is not None
    assert replay.reservation.reservation_id == first.reservation.reservation_id
    assert gemini_adapter.dispatch_count == 1

    # Conflicting payload with same idempotency_key MUST be rejected
    conflicting = orch.execute(
        _principal(),
        _intent(
            idempotency_key="idem-fixed-1",
            payload=auth.OutboundInferencePayload(
                user_prompt="Prompt completamente diferente con la misma llave de idempotencia.",
                declared_classification=DataClassification.PUBLIC,
            ),
        ),
        now_utc=NOW,
    )
    assert conflicting.allowed is False
    assert "IDEMPOTENCY_PAYLOAD_CONFLICT" in conflicting.reasons
    assert gemini_adapter.dispatch_count == 1


# ---------------------------------------------------------------------------
# 10. Timeout / Unknown Usage -> AMBIGUOUS + Explicit Reconciliation + Idempotent Settlement + Rollback
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("adapter_mode", ["TIMEOUT_UNKNOWN_USAGE", "MISSING_USAGE_METADATA"])
def test_timeout_or_unknown_usage_marks_ambiguous_holds_reserve_and_reconciles(adapter_mode: str):
    orch, repo, registry = _build_orchestrator()
    registry.register(auth.MockPolicyGovernedProviderAdapter("gemini", mode=adapter_mode))

    # Even with allow_fallback=True, timeout/unknown usage MUST NOT blind-retry or fallback!
    outcome = orch.execute(_principal(), _intent(allow_fallback=True, max_fallback_attempts=2), now_utc=NOW)
    assert outcome.allowed is False
    assert outcome.status == "AMBIGUOUS_RECONCILIATION_REQUIRED"
    assert outcome.attempts == 1
    assert outcome.reservation is not None
    assert outcome.reservation.state == auth.ReservationState.AMBIGUOUS
    assert outcome.reservation.usage_known is False
    assert outcome.reservation.actual_cost_usd is None  # Unknown != 0!

    # Disputed spend remains conservatively held in reserved_amount
    bud = repo.get_budget_state("bud-unit-10")
    assert bud is not None
    assert bud.reserved_amount == Decimal("0.030000")
    assert bud.spent_amount == Decimal("0.000000")

    # Cannot silently release an AMBIGUOUS reservation
    with pytest.raises(auth.ReservationStateError, match="CANNOT_RELEASE_DISPATCHED_OR_AMBIGUOUS_RESERVATION"):
        repo.release_reservation(outcome.reservation.reservation_id, reason="try_silent_release", now_utc=NOW)

    # Explicit authorized reconciliation transitions AMBIGUOUS -> SETTLED with exact provider evidence
    reconciled = repo.reconcile_ambiguous(
        outcome.reservation.reservation_id,
        actual_input_tokens=800,
        actual_output_tokens=400,
        actual_cost_usd=Decimal("0.016000"),
        reconciliation_ref="FINOPS-RECON-2026-001",
        provider_request_id=outcome.reservation.provider_request_id,
        now_utc=NOW + timedelta(minutes=2),
    )
    assert reconciled.state == auth.ReservationState.SETTLED
    assert reconciled.usage_known is True
    assert reconciled.actual_cost_usd == Decimal("0.016000")
    assert reconciled.reconciliation_ref == "FINOPS-RECON-2026-001"

    bud_after = repo.get_budget_state("bud-unit-10")
    assert bud_after is not None
    assert bud_after.reserved_amount == Decimal("0.000000")
    assert bud_after.spent_amount == Decimal("0.016000")


def test_idempotent_settlement_and_pre_dispatch_rollback_release():
    _, repo, _ = _build_orchestrator()
    req = auth.ReservationRequest(
        correlation_id="corr-s-1",
        idempotency_key="idem-s-1",
        payload_fingerprint="fp-1",
        usuario_id="42",
        empresa_id="1",
        unidad_negocio_pk="10",
        policy_revision="pol-1",
        snapshot_id="snap-1",
        provider_id="gemini",
        model_id="gemini-2.5-flash-001",
        model_revision="001",
        tariff_id="tar-gemini-1",
        tariff_version="v1",
        budget_ids=("bud-unit-10",),
        estimated_input_tokens=1000,
        estimated_output_tokens=1000,
        reserved_cost_usd=Decimal("0.030000"),
    )
    res, _ = repo.reserve_usage(req, now_utc=NOW)
    repo.mark_dispatched(res.reservation_id, now_utc=NOW)
    settled_1 = repo.settle_usage(
        res.reservation_id,
        actual_input_tokens=1000,
        actual_output_tokens=500,
        actual_cost_usd=Decimal("0.020000"),
        usage_known=True,
        provider_request_id="req-ok-1",
        outcome="SUCCESS",
        now_utc=NOW,
    )
    # Identical settlement replay is idempotent (no double charge!)
    settled_2 = repo.settle_usage(
        res.reservation_id,
        actual_input_tokens=1000,
        actual_output_tokens=500,
        actual_cost_usd=Decimal("0.020000"),
        usage_known=True,
        provider_request_id="req-ok-1",
        outcome="SUCCESS",
        now_utc=NOW,
    )
    assert settled_1 == settled_2
    assert repo.get_budget_state("bud-unit-10").spent_amount == Decimal("0.020000")

    # Conflicting settlement raises ReservationStateError
    with pytest.raises(auth.ReservationStateError, match="SETTLEMENT_CONFLICT_ALREADY_SETTLED"):
        repo.settle_usage(
            res.reservation_id,
            actual_input_tokens=999,
            actual_output_tokens=500,
            actual_cost_usd=Decimal("0.019990"),
            usage_known=True,
            provider_request_id="req-ok-1",
            outcome="SUCCESS",
            now_utc=NOW,
        )

    # Pre-dispatch release rolls back budget reserve cleanly
    req2 = replace(req, correlation_id="corr-s-2", idempotency_key="idem-s-2", reserved_cost_usd=Decimal("0.050000"))
    res2, _ = repo.reserve_usage(req2, now_utc=NOW)
    assert repo.get_budget_state("bud-unit-10").reserved_amount == Decimal("0.050000")
    released = repo.release_reservation(res2.reservation_id, reason="PRE_DISPATCH_ABORT", now_utc=NOW)
    assert released.state == auth.ReservationState.RELEASED
    assert repo.get_budget_state("bud-unit-10").reserved_amount == Decimal("0.000000")


# ---------------------------------------------------------------------------
# 11. Provider Interchangeability & Bounded Policy-Revalidated Failover
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "provider_id,model_id",
    [
        ("openai", "gpt-4o-mini-2026-01"),
        ("gemini", "gemini-2.5-flash-001"),
        ("claude", "claude-3-7-sonnet-202602"),
        ("local", "qwen-2.5-14b-int4"),
        ("antigravity", "agy-public-v1"),
    ],
)
def test_provider_interchangeability_across_all_five_governed_providers(provider_id: str, model_id: str):
    grant = _grant(
        allowed_providers=frozenset({provider_id}),
        allowed_models=frozenset({f"{provider_id}/{model_id}"}),
    )
    orch, _, _ = _build_orchestrator(grants=(grant,))
    outcome = orch.execute(_principal(), _intent(), now_utc=NOW)
    assert outcome.allowed is True
    assert outcome.provider_id == provider_id
    assert outcome.model_id == model_id
    assert outcome.production_touched is False


def test_bounded_policy_revalidated_failover_and_never_fallback_on_policy_denial():
    orch, repo, registry = _build_orchestrator()
    # Cheapest provider (gemini) fails cleanly with verified 0 usage -> bounded fallback routes to openai!
    registry.register(auth.MockPolicyGovernedProviderAdapter("gemini", mode="PROVIDER_UNAVAILABLE"))

    outcome = orch.execute(
        _principal(),
        _intent(allow_fallback=True, max_fallback_attempts=1),
        now_utc=NOW,
    )
    assert outcome.allowed is True
    assert outcome.status == "SETTLED"
    assert outcome.fallback_used is True
    assert outcome.attempts == 2
    assert outcome.provider_id == "openai"
    assert outcome.model_id == "gpt-4o-mini-2026-01"
    assert repo.get_budget_state("bud-unit-10").spent_amount == Decimal("0.060000")

    # NEVER fallback after policy/RBAC/PII denial even when allow_fallback=True!
    denied = orch.execute(
        _principal(),
        _intent(
            idempotency_key="idem-no-fb-pii",
            allow_fallback=True,
            max_fallback_attempts=3,
            payload=auth.OutboundInferencePayload(user_prompt="Mi correo es secreto@empresa.com"),
        ),
        now_utc=NOW,
    )
    assert denied.allowed is False
    assert denied.attempts == 0
    assert denied.fallback_used is False


# ---------------------------------------------------------------------------
# 12. Audit Redaction & Fail-Closed Default SQL Authority
# ---------------------------------------------------------------------------


def test_audit_and_accounting_logs_redact_prompts_secrets_and_pii():
    orch, repo, _ = _build_orchestrator()
    secret_prompt = "Guia publica de recetas sin datos sensibles"
    outcome = orch.execute(
        _principal(),
        _intent(payload=auth.OutboundInferencePayload(user_prompt=secret_prompt)),
        now_utc=NOW,
    )
    assert outcome.allowed is True
    events = repo.get_audit_events()
    assert len(events) >= 1
    serialized = str(events)
    assert secret_prompt not in serialized
    assert "MOCK_PUBLIC_RESPONSE" not in serialized

    redacted = auth.PayloadClassificationGuard.redact_for_audit({
        "user_prompt": "Texto sensible del usuario",
        "api_key": "sk-supersecret123456789",
        "note": "Contact user@domain.com with Bearer token12345678901234",
        "nested": {"raw_response": "raw provider output", "safe_id": "corr-1"},
    })
    assert redacted["user_prompt"] == "[REDACTED]"
    assert redacted["api_key"] == "[REDACTED]"
    assert "[REDACTED_PII]" in redacted["note"]
    assert "[REDACTED_SECRET]" in redacted["note"]
    assert redacted["nested"]["raw_response"] == "[REDACTED]"
    assert redacted["nested"]["safe_id"] == "corr-1"


def test_fail_closed_default_sql_authority_repository():
    # Default orchestrator with no repository MUST fail closed without network or DDL
    orch = auth.GovernedInferenceOrchestrator()
    outcome = orch.execute(_principal(), _intent(), now_utc=NOW)
    assert outcome.allowed is False
    assert outcome.status == "DENIED_AUTHORITY_UNAVAILABLE"
    assert "SQL_INFERENCE_AUTHORITY_NOT_MIGRATED_FAIL_CLOSED" in outcome.reasons
    assert outcome.production_touched is False
    assert orch.repository.production_touched is False
