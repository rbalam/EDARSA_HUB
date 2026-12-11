"""G1A: pure contract for meeting commitments; no execution or authorization."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json


def _reference(value: str, name: str) -> None:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name}: canonical nonblank reference required")


def _instant(value: datetime, name: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name}: timezone-aware datetime required")


def _revision(value: int) -> None:
    if type(value) is not int or value < 1:
        raise ValueError("positive revision required")


@dataclass(frozen=True)
class CommitmentIdentity:
    company_ref: str
    source_kind_ref: str
    source_ref: str
    commitment_ref: str

    def __post_init__(self) -> None:
        for name in ("company_ref", "source_kind_ref", "source_ref", "commitment_ref"):
            _reference(getattr(self, name), name)

    @property
    def correlation_key(self) -> str:
        """Stable across revisions; identifiers must be resolved by the caller."""
        fields = [self.company_ref, self.source_kind_ref, self.source_ref, self.commitment_ref]
        return sha256(json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CommitmentProposal:
    identity: CommitmentIdentity
    revision: int
    evidence_ref: str
    target_domain_ref: str
    responsible_user_ref: str
    description: str
    due_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.identity, CommitmentIdentity):
            raise ValueError("commitment identity required")
        _revision(self.revision)
        for name in ("evidence_ref", "target_domain_ref", "responsible_user_ref"):
            _reference(getattr(self, name), name)
        if not isinstance(self.description, str) or not self.description.strip():
            raise ValueError("description required")
        _instant(self.due_at, "due_at")


@dataclass(frozen=True)
class ConfirmationReference:
    """Reference only; never proof of permission or a grant to execute.

    The caller must load the confirmation from the canonical store and verify
    actor, tenant, scope, revision and permissions before any dispatch.
    """
    correlation_key: str
    revision: int
    confirmation_ref: str
    confirmed_by_ref: str
    confirmed_at: datetime

    def __post_init__(self) -> None:
        if (not isinstance(self.correlation_key, str) or len(self.correlation_key) != 64
                or any(ch not in "0123456789abcdef" for ch in self.correlation_key)):
            raise ValueError("invalid correlation key")
        _revision(self.revision)
        _reference(self.confirmation_ref, "confirmation_ref")
        _reference(self.confirmed_by_ref, "confirmed_by_ref")
        _instant(self.confirmed_at, "confirmed_at")

    def references(self, proposal: CommitmentProposal) -> bool:
        """Structural match only; does not validate authority or permit action."""
        return (self.correlation_key == proposal.identity.correlation_key
                and self.revision == proposal.revision)
