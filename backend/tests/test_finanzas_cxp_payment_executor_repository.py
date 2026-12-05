"""Hermetic transaction-port tests; no database, ERP or Scheduler access."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal
from threading import Lock
from uuid import UUID

import pytest

from modules.finanzas.payment_executor.models import (
    AuthorizationSnapshot, DecisionSnapshot, EligibilitySnapshot, OriginIdentity, PaymentIdentity,
    PaymentIntent, QueueState, SynchronizedBalance,
)
from modules.finanzas.payment_executor.repository import (
    ClaimStatus, claim_first_attempt,
)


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


class FakeRepository:
    def __init__(self, snapshot, affected=1, commit_mode="ok"):
        self.row = snapshot
        self.affected = affected
        self.commit_mode = commit_mode
        self.lock = Lock()
        self.cas_calls = 0
        self.commit_calls = 0
        self.rollbacks = 0

    @contextmanager
    def transaction(self):
        with self.lock:
            tx = FakeTransaction(self)
            try:
                yield tx
            finally:
                if not tx.persisted:
                    self.rollbacks += 1


class FakeTransaction:
    def __init__(self, repo):
        self.repo = repo
        self.staged = None
        self.persisted = False

    def load_locked(self, identity):
        return self.repo.row

    def compare_and_set_first_attempt(self, snapshot):
        self.repo.cas_calls += 1
        if self.repo.row != snapshot:
            return 0
        if self.repo.affected == 1:
            self.staged = replace(snapshot, state=QueueState.EN_PROCESO, attempts=1)
        return self.repo.affected

    def commit(self):
        self.repo.commit_calls += 1
        if self.repo.commit_mode == "false":
            return False
        if self.repo.commit_mode == "raise_before":
            raise RuntimeError("simulated connection failure")
        assert self.staged is not None
        self.repo.row = self.staged
        self.persisted = True
        if self.repo.commit_mode == "lost_ack":
            raise RuntimeError("simulated lost acknowledgement")
        return True


def test_first_claim_only_after_commit(snapshot):
    repo = FakeRepository(snapshot)
    result = claim_first_attempt(repo, snapshot.intent.identity)
    assert result.status is ClaimStatus.CLAIMED
    assert result.attempt.intent == snapshot.intent
    assert result.attempt.number == 1
    assert repo.row.state is QueueState.EN_PROCESO
    assert repo.row.attempts == 1
    assert repo.commit_calls == 1


@pytest.mark.parametrize("affected", [0, 2, -1, True])
def test_compare_and_set_conflict_rolls_back(snapshot, affected):
    repo = FakeRepository(snapshot, affected=affected)
    result = claim_first_attempt(repo, snapshot.intent.identity)
    assert result.status is ClaimStatus.CONFLICT
    assert result.attempt is None
    assert repo.commit_calls == 0
    assert repo.rollbacks == 1
    assert repo.row == snapshot


@pytest.mark.parametrize("field,value", [
    ("actor_allowed", False), ("authorization", None),
    ("idempotency_guard_ready", False), ("existing_payment", True),
    ("due_for_execution", False), ("queue_active", False),
])
def test_ineligible_never_claims(snapshot, field, value):
    repo = FakeRepository(replace(snapshot, **{field: value}))
    result = claim_first_attempt(repo, snapshot.intent.identity)
    assert result.status is ClaimStatus.BLOCKED
    assert result.attempt is None
    assert repo.cas_calls == repo.commit_calls == 0
    assert repo.rollbacks == 1


def test_canonical_identity_mismatch(snapshot):
    repo = FakeRepository(snapshot)
    wrong = replace(snapshot.intent.identity, pago_origen_queue_id=99)
    result = claim_first_attempt(repo, wrong)
    assert result.status is ClaimStatus.BLOCKED
    assert result.attempt is None
    assert repo.cas_calls == 0


@pytest.mark.parametrize("mode", ["false", "raise_before", "lost_ack"])
def test_uncertain_commit_never_returns_attempt(snapshot, mode):
    repo = FakeRepository(snapshot, commit_mode=mode)
    result = claim_first_attempt(repo, snapshot.intent.identity)
    assert result.status is ClaimStatus.RECONCILE_REQUIRED
    assert result.attempt is None
    assert repo.commit_calls == 1
    if mode == "lost_ack":
        assert repo.row.state is QueueState.EN_PROCESO
        again = claim_first_attempt(repo, snapshot.intent.identity)
        assert again.status is ClaimStatus.RECONCILE_REQUIRED
        assert again.attempt is None
        assert repo.cas_calls == repo.commit_calls == 1
    else:
        assert repo.row == snapshot
        assert repo.rollbacks == 1


def test_two_workers_only_one_claim(snapshot):
    repo = FakeRepository(snapshot)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda _: claim_first_attempt(repo, snapshot.intent.identity), range(2)
        ))
    assert sum(r.status is ClaimStatus.CLAIMED for r in results) == 1
    assert sum(r.status is ClaimStatus.RECONCILE_REQUIRED for r in results) == 1
    assert sum(r.attempt is not None for r in results) == 1
    assert repo.cas_calls == repo.commit_calls == 1


def test_stale_authorization_never_acquires_claim(snapshot):
    repo = FakeRepository(replace(snapshot, authorization=replace(
        snapshot.authorization, revision=4
    )))
    result = claim_first_attempt(repo, snapshot.intent.identity)
    assert result.status is ClaimStatus.BLOCKED
    assert result.attempt is None
    assert repo.cas_calls == repo.commit_calls == 0
