"""Pure fail-closed payment eligibility and reconciliation policy.

CLAIM_CANDIDATE is not permission to pay, a claim, or a state transition.
CONFIRMATION_REVIEW and RETRY_REVIEW are not persistence or retry commands.
A future repository must revalidate all canonical facts atomically and
persist an attempt before an authorized adapter may be called.
"""
from .models import (
    Disposition,
    Evaluation,
    EligibilitySnapshot,
    LookupOutcome,
    PaymentAttempt,
    PaymentIntent,
    QueueState,
    ReconciliationEvidence,
    DecisionSnapshot,
    SynchronizedBalance,
    AuthorizationSnapshot,
    _valid_bigint,
    valid_moneda_id,
    valid_sql_amount,
)


def _result(disposition: Disposition, reason: str) -> Evaluation:
    return Evaluation(disposition, reason)


def _reconcile(snapshot: EligibilitySnapshot, evidence: ReconciliationEvidence | None) -> Evaluation:
    # Require the exact durable attempt. A stale or ambiguous lookup never
    # authorizes a second payment, including after a queue reset to PENDIENTE.
    if snapshot.attempts == 0:
        return _result(Disposition.RECONCILE_REQUIRED, "ATTEMPT_HISTORY_MISSING")
    expected = PaymentAttempt(snapshot.intent, snapshot.attempts)
    if (
        not isinstance(evidence, ReconciliationEvidence)
        or evidence.authoritative is not True
        or evidence.attempt != expected
        or not isinstance(evidence.outcome, LookupOutcome)
    ):
        return _result(Disposition.RECONCILE_REQUIRED, "AUTHORITATIVE_EXACT_ATTEMPT_REQUIRED")
    if evidence.outcome is LookupOutcome.CONFIRMED:
        if not isinstance(evidence.external_reference, str) or not evidence.external_reference.strip():
            return _result(Disposition.RECONCILE_REQUIRED, "CONFIRMED_REFERENCE_REQUIRED")
        return _result(Disposition.CONFIRMATION_REVIEW, "AUTHORITATIVE_CONFIRMATION_REVIEW_REQUIRED")
    if evidence.outcome is LookupOutcome.DEFINITELY_NOT_EXECUTED:
        # No automatic retry: future repository must resolve the attempt,
        # revalidate authorization/balance and acquire a new atomic claim.
        if evidence.external_reference is not None:
            return _result(Disposition.RECONCILE_REQUIRED, "CONTRADICTORY_LOOKUP_EVIDENCE")
        return _result(Disposition.RETRY_REVIEW, "EXPLICIT_RETRY_REVIEW_REQUIRED")
    return _result(Disposition.RECONCILE_REQUIRED, "OUTCOME_UNKNOWN")


def evaluate(
    snapshot: EligibilitySnapshot, evidence: ReconciliationEvidence | None = None
) -> Evaluation:
    if (
        not isinstance(snapshot, EligibilitySnapshot)
        or not isinstance(snapshot.intent, PaymentIntent)
        or not isinstance(snapshot.state, QueueState)
        or type(snapshot.attempts) is not int
        or snapshot.attempts < 0
        or type(snapshot.existing_payment) is not bool
    ):
        return _result(Disposition.BLOCKED, "INVALID_CANONICAL_SNAPSHOT")

    if snapshot.existing_payment is True:
        return _result(Disposition.ALREADY_RECORDED, "PAYMENT_REFERENCE_ALREADY_EXISTS")

    if snapshot.state is QueueState.ENVIADO:
        # An ENVIADO row without canonical payment provenance is inconsistent.
        return _reconcile(snapshot, evidence)

    if snapshot.state is QueueState.CANCELADO:
        if snapshot.attempts > 0 or evidence is not None:
            return _reconcile(snapshot, evidence)
        return _result(Disposition.CANCELLED, "QUEUE_CANCELLED")

    if (
        snapshot.state in (QueueState.EN_PROCESO, QueueState.ERROR)
        or snapshot.attempts > 0
        or evidence is not None
    ):
        return _reconcile(snapshot, evidence)

    if snapshot.state is not QueueState.PENDIENTE:
        return _result(Disposition.BLOCKED, "QUEUE_STATE_NOT_ELIGIBLE")

    if snapshot.queue_active is not True:
        return _result(Disposition.BLOCKED, "QUEUE_INACTIVE")
    if snapshot.idempotency_guard_ready is not True:
        return _result(Disposition.BLOCKED, "IDEMPOTENCY_GUARD_NOT_READY")
    if snapshot.actor_allowed is not True:
        return _result(Disposition.BLOCKED, "ACTOR_NOT_AUTHORIZED")
    if snapshot.due_for_execution is not True:
        return _result(Disposition.BLOCKED, "NOT_DUE_FOR_EXECUTION")

    decision, balance, intent = snapshot.decision, snapshot.balance, snapshot.intent
    if not isinstance(decision, DecisionSnapshot) or not isinstance(balance, SynchronizedBalance):
        return _result(Disposition.BLOCKED, "CANONICAL_DECISION_OR_SYNC_MISSING")
    if (
        type(decision.decision_pago_id) is not int
        or decision.decision_pago_id != intent.identity.decision_pago_id
        or decision.origin != intent.identity.origin
        or balance.origin != intent.identity.origin
    ):
        return _result(Disposition.BLOCKED, "IDENTITY_MISMATCH")
    if (
        decision.active is not True
        or decision.selected is not True
        or decision.authorization_state != "AUTORIZADO"
    ):
        return _result(Disposition.BLOCKED, "CANONICAL_AUTHORIZATION_NOT_VALID")
    authorization = snapshot.authorization
    if (
        not isinstance(authorization, AuthorizationSnapshot)
        or not _valid_bigint(authorization.autorizacion_id)
        or authorization.active is not True
        or authorization.state != "AUTORIZADA"
    ):
        return _result(Disposition.BLOCKED, "CANONICAL_AUTHORIZATION_NOT_VALID")
    if (
        not _valid_bigint(authorization.decision_pago_id)
        or authorization.decision_pago_id != intent.identity.decision_pago_id
        or not isinstance(authorization.origin, type(intent.identity.origin))
        or authorization.origin != intent.identity.origin
    ):
        return _result(Disposition.BLOCKED, "AUTHORIZATION_IDENTITY_MISMATCH")
    if (
        not all(_valid_bigint(v) for v in (intent.revision, decision.revision, authorization.revision))
        or not (intent.revision == decision.revision == authorization.revision)
    ):
        return _result(Disposition.BLOCKED, "AUTHORIZATION_REVISION_MISMATCH")
    if (
        not all(valid_moneda_id(v) for v in (
            intent.moneda_id, decision.moneda_id, authorization.moneda_id, balance.moneda_id
        ))
        or not (intent.moneda_id == decision.moneda_id == authorization.moneda_id == balance.moneda_id)
    ):
        return _result(Disposition.BLOCKED, "AUTHORIZATION_CURRENCY_MISMATCH")
    if (
        not valid_sql_amount(decision.importe)
        or not valid_sql_amount(authorization.importe)
        or not (decision.importe == intent.importe == authorization.importe)
    ):
        return _result(Disposition.BLOCKED, "AUTHORIZED_AMOUNT_MISMATCH")
    if balance.active is not True or balance.fresh is not True:
        return _result(Disposition.BLOCKED, "SYNC_NOT_ELIGIBLE")
    if not valid_sql_amount(balance.importe_disponible, positive=False) or balance.importe_disponible < intent.importe:
        return _result(Disposition.BLOCKED, "INSUFFICIENT_OR_INVALID_SYNC_BALANCE")

    return _result(Disposition.CLAIM_CANDIDATE, "ATOMIC_REVALIDATION_AND_CLAIM_REQUIRED")
