"""Offline tests: no DB, scheduler, or ERP adapter is invoked."""
from dataclasses import replace
from decimal import Decimal
from uuid import UUID

import pytest

from modules.finanzas.payment_executor.models import (
    AuthorizationSnapshot,
    DecisionSnapshot,
    Disposition,
    EligibilitySnapshot,
    LookupOutcome,
    OriginIdentity,
    PaymentAttempt,
    PaymentIdentity,
    PaymentIntent,
    QueueState,
    ReconciliationEvidence,
    SynchronizedBalance,
)
from modules.finanzas.payment_executor.service import evaluate


@pytest.fixture
def snapshot():
    origin = OriginIdentity("a" * 64, UUID("00000000-0000-0000-0000-000000000001"))
    intent = PaymentIntent(PaymentIdentity(1, 2, origin), Decimal("10.00"), revision=3, moneda_id=5)
    return EligibilitySnapshot(
        intent=intent, state=QueueState.PENDIENTE, attempts=0, queue_active=True,
        decision=DecisionSnapshot(2, origin, Decimal("10.00"), True, True, "AUTORIZADO", revision=3, moneda_id=5),
        balance=SynchronizedBalance(origin, Decimal("20.00"), True, True, moneda_id=5),
        authorization=AuthorizationSnapshot(4, 2, origin, 3, Decimal("10.00"), 5, "AUTORIZADA", True),
        actor_allowed=True, due_for_execution=True, idempotency_guard_ready=True,
        existing_payment=False,
    )


def test_only_clean_first_attempt_is_candidate(snapshot):
    result = evaluate(snapshot)
    assert result.disposition is Disposition.CLAIM_CANDIDATE
    assert result.reason == "ATOMIC_REVALIDATION_AND_CLAIM_REQUIRED"
    assert snapshot.intent.identity.internal_idempotency_key == "FINANZAS_CXP:1"


@pytest.mark.parametrize("value", [0, 1.2, True, Decimal("0"), Decimal("-1"), Decimal("1.001"), Decimal("NaN"), Decimal("Infinity"), Decimal("10000000000000000")])
def test_amount_must_be_positive_decimal_sql_precision(snapshot, value):
    with pytest.raises(ValueError):
        PaymentIntent(snapshot.intent.identity, value)


@pytest.mark.parametrize("field,value", [
    ("queue_active", False), ("actor_allowed", False), ("actor_allowed", 1),
    ("due_for_execution", False), ("idempotency_guard_ready", False),
    ("authorization", None), ("authorization", True), ("attempts", -1),
    ("attempts", True), ("state", "PENDIENTE"), ("existing_payment", None),
])
def test_fail_closed_missing_or_invalid_controls(snapshot, field, value):
    assert evaluate(replace(snapshot, **{field: value})).disposition is Disposition.BLOCKED


@pytest.mark.parametrize("field,value", [
    ("active", False), ("selected", False), ("authorization_state", "RECHAZADO"),
    ("decision_pago_id", 99), ("importe", Decimal("11.00")), ("importe", Decimal("NaN")),
])
def test_decision_revalidated(snapshot, field, value):
    assert evaluate(replace(snapshot, decision=replace(snapshot.decision, **{field: value}))).disposition is Disposition.BLOCKED


@pytest.mark.parametrize("field,value", [
    ("active", False), ("fresh", False), ("importe_disponible", Decimal("9.99")),
    ("importe_disponible", Decimal("Infinity")), ("importe_disponible", 20.0),
])
def test_sync_revalidated(snapshot, field, value):
    assert evaluate(replace(snapshot, balance=replace(snapshot.balance, **{field: value}))).disposition is Disposition.BLOCKED


def test_wrong_origin_and_duplicate_payment(snapshot):
    other = OriginIdentity("b" * 64, snapshot.intent.identity.origin.unidad_negocio_id)
    assert evaluate(replace(snapshot, balance=replace(snapshot.balance, origin=other))).disposition is Disposition.BLOCKED
    assert evaluate(replace(snapshot, existing_payment=True)).disposition is Disposition.ALREADY_RECORDED


@pytest.mark.parametrize("state", [QueueState.PENDIENTE, QueueState.EN_PROCESO, QueueState.ERROR, QueueState.ENVIADO, QueueState.CANCELADO])
def test_previous_attempt_never_automatically_retries(snapshot, state):
    attempted = replace(snapshot, state=state, attempts=1)
    assert evaluate(attempted).disposition is Disposition.RECONCILE_REQUIRED
    attempt = PaymentAttempt(snapshot.intent, 1)
    unknown = ReconciliationEvidence(attempt, LookupOutcome.UNKNOWN, True)
    assert evaluate(attempted, unknown).disposition is Disposition.RECONCILE_REQUIRED
    negative = ReconciliationEvidence(attempt, LookupOutcome.DEFINITELY_NOT_EXECUTED, True)
    assert evaluate(attempted, negative).disposition is Disposition.RETRY_REVIEW
    confirmed = ReconciliationEvidence(attempt, LookupOutcome.CONFIRMED, True, "ERP-REF")
    assert evaluate(attempted, confirmed).disposition is Disposition.CONFIRMATION_REVIEW


def test_non_authoritative_stale_mismatched_and_incomplete_evidence(snapshot):
    attempted = replace(snapshot, state=QueueState.ERROR, attempts=2)
    attempt = PaymentAttempt(snapshot.intent, 2)
    valid = ReconciliationEvidence(attempt, LookupOutcome.CONFIRMED, True, "ERP-REF")
    for evidence in (
        replace(valid, authoritative=False),
        replace(valid, attempt=PaymentAttempt(snapshot.intent, 1)),
        replace(valid, attempt=PaymentAttempt(replace(snapshot.intent, importe=Decimal("9.00")), 2)),
        replace(valid, external_reference=" "),
        replace(valid, outcome=LookupOutcome.DEFINITELY_NOT_EXECUTED),
        replace(valid, outcome="CONFIRMED"),
    ):
        assert evaluate(attempted, evidence).disposition is Disposition.RECONCILE_REQUIRED


def test_cancelled_and_inconsistent_history(snapshot):
    assert evaluate(replace(snapshot, state=QueueState.CANCELADO)).disposition is Disposition.CANCELLED
    for state in (QueueState.ERROR, QueueState.EN_PROCESO, QueueState.ENVIADO):
        assert evaluate(replace(snapshot, state=state)).disposition is Disposition.RECONCILE_REQUIRED


@pytest.mark.parametrize("field,value", [
    ("autorizacion_id", 0), ("autorizacion_id", True),
    ("decision_pago_id", 99), ("decision_pago_id", True),
    ("revision", 4), ("revision", None), ("revision", True),
    ("moneda_id", 6), ("moneda_id", None), ("moneda_id", True),
    ("moneda_id", 32768), ("importe", Decimal("9.99")),
    ("importe", Decimal("NaN")), ("importe", 10),
    ("state", "PENDIENTE"), ("active", False), ("active", 1),
])
def test_authorization_binding_requires_exact_canonical_facts(snapshot, field, value):
    assert evaluate(replace(snapshot, authorization=replace(
        snapshot.authorization, **{field: value}
    ))).disposition is Disposition.BLOCKED


@pytest.mark.parametrize("part,field,value", [
    ("intent", "revision", None), ("intent", "revision", 4),
    ("intent", "moneda_id", None), ("intent", "moneda_id", 6),
    ("decision", "revision", None), ("decision", "revision", 4),
    ("decision", "moneda_id", None), ("decision", "moneda_id", 6),
    ("balance", "moneda_id", None), ("balance", "moneda_id", 6),
])
def test_missing_or_stale_binding_is_never_claimable(snapshot, part, field, value):
    assert evaluate(replace(snapshot, **{
        part: replace(getattr(snapshot, part), **{field: value})
    })).disposition is Disposition.BLOCKED


def test_authorization_origin_and_unit_must_match(snapshot):
    for origin in (
        OriginIdentity("b" * 64, snapshot.intent.identity.origin.unidad_negocio_id),
        OriginIdentity("a" * 64, UUID("00000000-0000-0000-0000-000000000002")),
    ):
        assert evaluate(replace(snapshot, authorization=replace(
            snapshot.authorization, origin=origin
        ))).disposition is Disposition.BLOCKED


def test_legacy_attempt_without_binding_still_requires_reconciliation(snapshot):
    legacy = replace(snapshot.intent, revision=None, moneda_id=None)
    attempted = replace(snapshot, intent=legacy, authorization=None,
                        state=QueueState.ERROR, attempts=1)
    assert evaluate(attempted).disposition is Disposition.RECONCILE_REQUIRED
    evidence = ReconciliationEvidence(PaymentAttempt(legacy, 1),
                                      LookupOutcome.DEFINITELY_NOT_EXECUTED, True)
    assert evaluate(attempted, evidence).disposition is Disposition.RETRY_REVIEW
