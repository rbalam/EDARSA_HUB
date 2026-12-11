"""ERP adapter protocol only. No implementation, credentials, or live connections."""
from typing import Protocol

from ..models import PaymentAttempt, PaymentIntent, ReconciliationEvidence


class PaymentAdapter(Protocol):
    def validate(self, intent: PaymentIntent) -> None:
        """Reject unsupported payment terms without executing a payment."""
        ...

    def find_existing(self, attempt: PaymentAttempt) -> ReconciliationEvidence:
        """Resolve an exact persisted attempt using authoritative ERP evidence."""
        ...

    def execute(self, attempt: PaymentAttempt) -> ReconciliationEvidence:
        """Future authorized caller only: requires a durable atomic claim and all gates."""
        ...

    def confirm(
        self, attempt: PaymentAttempt, external_reference: str
    ) -> ReconciliationEvidence:
        """Verify the exact attempt and external reference; never infer success."""
        ...
