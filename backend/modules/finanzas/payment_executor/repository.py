"""Offline transaction port and first-attempt claim coordinator.

A concrete SQL implementation must acquire the canonical queue, decision,
authorization, sync and payment-provenance locks in one transaction and
provide a trusted snapshot. No SQL connection is opened by this module.
"""
from dataclasses import dataclass
from enum import Enum
from typing import ContextManager, Protocol

from .models import Disposition, EligibilitySnapshot, PaymentAttempt, PaymentIdentity
from .service import evaluate


class ClaimStatus(str, Enum):
    CLAIMED = "CLAIMED"
    BLOCKED = "BLOCKED"
    CONFLICT = "CONFLICT"
    RECONCILE_REQUIRED = "RECONCILE_REQUIRED"


@dataclass(frozen=True)
class ClaimResult:
    status: ClaimStatus
    reason: str
    attempt: PaymentAttempt | None = None


class ClaimTransaction(Protocol):
    """One exclusive transaction; no external calls or automatic retry."""

    def load_locked(self, identity: PaymentIdentity) -> EligibilitySnapshot | None:
        """Resolve canonical identity and all eligibility facts under locks.

        Scope includes RBAC for the authenticated execution identity, exact
        authorization amount and unit, sync freshness and canonical guards.
        Missing, ambiguous or unverifiable facts must not be treated as true.
        Locks must survive until commit or rollback.
        """
        ...

    def compare_and_set_first_attempt(self, snapshot: EligibilitySnapshot) -> int:
        """Atomically match the exact locked identity and amount.

        Require PENDIENTE, Activo=1, Intentos=0 and still-valid canonical
        facts. Set EN_PROCESO, Intentos=1 and canonical UTC attempt timestamps.
        Return the affected row count; exactly one row is required.
        Do not commit here.
        """
        ...

    def commit(self) -> bool:
        """Return exactly True only after a positively acknowledged commit.

        False, an exception or lost acknowledgement is an uncertain result.
        """
        ...


class PaymentRepository(Protocol):
    def transaction(self) -> ContextManager[ClaimTransaction]:
        """Provide an isolated transaction, rollback uncommitted work on exit.

        Never suppress exceptions, share connections or retry automatically.
        Release resources on exit. Acknowledged commits cannot be rolled back.
        """
        ...


class _ClaimAbort(Exception):
    def __init__(self, result: ClaimResult) -> None:
        super().__init__(result.reason)
        self.result = result


def claim_first_attempt(repository: PaymentRepository, identity: PaymentIdentity) -> ClaimResult:
    """Return an attempt only after exclusive acquisition and acknowledged commit.

    A claimed attempt is not permission to invoke an ERP or evidence of payment.
    Uncertain results require authoritative reconciliation, never blind retry.
    """
    if not isinstance(identity, PaymentIdentity):
        return ClaimResult(ClaimStatus.BLOCKED, "INVALID_CANONICAL_IDENTITY")

    committed = False
    candidate = None
    try:
        with repository.transaction() as transaction:
            snapshot = transaction.load_locked(identity)
            if not isinstance(snapshot, EligibilitySnapshot):
                raise _ClaimAbort(ClaimResult(ClaimStatus.BLOCKED, "CANONICAL_SNAPSHOT_MISSING"))
            if snapshot.intent.identity != identity:
                raise _ClaimAbort(ClaimResult(ClaimStatus.BLOCKED, "CANONICAL_IDENTITY_MISMATCH"))
            evaluation = evaluate(snapshot)
            if evaluation.disposition is not Disposition.CLAIM_CANDIDATE:
                status = (
                    ClaimStatus.RECONCILE_REQUIRED
                    if evaluation.disposition in (
                        Disposition.RECONCILE_REQUIRED,
                        Disposition.CONFIRMATION_REVIEW,
                        Disposition.RETRY_REVIEW,
                    )
                    else ClaimStatus.BLOCKED
                )
                raise _ClaimAbort(ClaimResult(status, evaluation.reason))

            affected = transaction.compare_and_set_first_attempt(snapshot)
            if type(affected) is not int or affected != 1:
                raise _ClaimAbort(ClaimResult(ClaimStatus.CONFLICT, "EXACT_CLAIM_NOT_ACQUIRED"))
            candidate = PaymentAttempt(snapshot.intent, 1)
            if transaction.commit() is not True:
                raise _ClaimAbort(ClaimResult(ClaimStatus.RECONCILE_REQUIRED, "COMMIT_NOT_ACKNOWLEDGED"))
            committed = True
    except _ClaimAbort as exc:
        return exc.result
    except Exception:
        # Do not leak SQL/driver details or allow a retry after uncertain I/O.
        return ClaimResult(ClaimStatus.RECONCILE_REQUIRED, "TRANSACTION_OUTCOME_UNCERTAIN")

    if not committed or candidate is None:
        return ClaimResult(ClaimStatus.RECONCILE_REQUIRED, "TRANSACTION_CONTRACT_VIOLATION")
    return ClaimResult(ClaimStatus.CLAIMED, "FIRST_ATTEMPT_COMMITTED", candidate)
