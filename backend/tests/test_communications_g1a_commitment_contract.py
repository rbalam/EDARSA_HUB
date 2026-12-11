"""G1A contract tests. No database, network, provider or task side effects."""
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from modules.integrations_center.meeting_commitment_contract import (
    CommitmentIdentity, CommitmentProposal, ConfirmationReference,
)


def proposal():
    return CommitmentProposal(
        CommitmentIdentity("company-a", "meeting", "meeting-a", "commitment-a"),
        1, "minutes-evidence-a", "finance", "user-a", "Follow up",
        datetime(2027, 1, 5, 15, tzinfo=timezone.utc),
    )


def test_stable_correlation_and_company_isolation():
    p = proposal()
    assert replace(p, revision=2, description="Updated").identity.correlation_key == p.identity.correlation_key
    assert replace(p.identity, company_ref="company-b").correlation_key != p.identity.correlation_key
    assert replace(p.identity, source_ref="meeting-b").correlation_key != p.identity.correlation_key
    assert replace(p.identity, commitment_ref="commitment-b").correlation_key != p.identity.correlation_key


def test_confirmation_matches_only_identity_and_revision():
    p = proposal()
    c = ConfirmationReference(p.identity.correlation_key, p.revision, "record-a", "actor-a", p.due_at)
    assert c.references(p)
    assert not c.references(replace(p, revision=2))
    assert not c.references(replace(p, identity=replace(p.identity, company_ref="company-b")))
    assert not hasattr(c, "authorized")
    assert not hasattr(p, "execute")


@pytest.mark.parametrize("field,value", [
    ("evidence_ref", ""), ("responsible_user_ref", " "), ("target_domain_ref", None),
    ("revision", 0), ("revision", True), ("description", " "),
    ("due_at", datetime(2027, 1, 5, 15)),
])
def test_invalid_proposal_rejected(field, value):
    with pytest.raises(ValueError):
        replace(proposal(), **{field: value})


def test_reject_noncanonical_references_and_invalid_confirmation():
    with pytest.raises(ValueError):
        CommitmentIdentity(" company-a", "meeting", "a", "b")
    p = proposal()
    with pytest.raises(ValueError):
        ConfirmationReference("bad", 1, "record-a", "actor-a", p.due_at)
    with pytest.raises(ValueError):
        ConfirmationReference(p.identity.correlation_key, 1, "", "actor-a", p.due_at)
