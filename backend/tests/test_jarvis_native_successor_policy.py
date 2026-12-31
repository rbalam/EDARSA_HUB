"""Opt-in, bounded JARVIS return. No external services or SQL."""
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.mirror_sync import worker_cross_domain_handoff as hand
from tools.mirror_sync import worker_autonomous_continuity as cycle


@pytest.fixture
def returned(monkeypatch):
    jid = "SEM-REQUEST-ABCDE0123456789"
    key = "JARVIS-AUTO-EVIDENCE-TEST"
    target = "SQL_CONNECTIONS_8OF10"
    cert = "CERTIFIED_READ_ONLY"
    record = dict(
        handoff_id=hand.compute_handoff_id(source_domain="JARVIS", target_domain=target, request_key=key),
        resolution_job_id=jid, source_domain="JARVIS", target_domain=target, request_key=key,
        handoff_mode="READ_ONLY", requested_capability="REPOSITORY_CONTRACT_AUDIT_BOUNDED",
        requester_email="fixture@example.invalid", auto_dispatch=True, production_allowed=False,
        production_touched=False, grants_target_permissions=False, lifecycle_state="RETURNED_TO_SOURCE",
        acceptance_criteria=list(hand._GENERIC_ACCEPTANCE_CRITERIA), dependency_satisfied=True,
        certification=cert, evidence_link=dict(resolution_job_id=jid, acceptance_criteria_verified=True,
                                               production_touched=False, certification=cert),
        history=[dict(event="DISPATCHED", resolution_job_id=jid, auto_dispatch=True,
                      details=dict(jarvis_binding=True, job_id=jid, publication_status="SUBMITTED")),
                 dict(event="RETURNED_CERTIFIED_TO_SOURCE", resolution_job_id=jid,
                      details=dict(resolution_job_id=jid, certification=cert))])
    monkeypatch.setattr(hand, "_verify_terminal_result_certification",
                        lambda *a, **kw: dict(status="READ_ONLY_COMPLETE", certification=cert))
    monkeypatch.setattr(hand, "_read_json_safe", lambda *a, **kw: {})
    monkeypatch.setattr(hand, "_resolution_domain_matches_handoff", lambda *a, **kw: (True, target))
    return record


def test_exact_successor(returned, tmp_path):
    step = hand._native_jarvis_evidence_step(returned, tmp_path)
    assert step == hand._native_jarvis_evidence_step(returned, tmp_path)
    assert step["constraints"] == {"source_job_id": returned["resolution_job_id"]}
    assert step["capability"] == "WORKER_RESULT_SEMANTIC_EXTRACT"
    assert step["mode"] == "READ_ONLY" and not step["production_allowed"]


@pytest.mark.parametrize("change", [
    {"source_resumed": True}, {"production_allowed": True}, {"handoff_mode": "MUTATION"},
    {"successor_spec": {}}, {"requires_human_intervention": True}, {"auto_dispatch": False},
    {"request_key": "LEGACY"}, {"history": []}, {"evidence_link": {}},
    {"source_domain": "OTHER"}, {"requested_capability": "READ_ONLY_CANARY"},
])
def test_no_implicit_work(returned, tmp_path, change):
    assert hand._native_jarvis_evidence_step({**returned, **change}, tmp_path) is None


def test_actor_mismatch(returned, tmp_path, monkeypatch):
    monkeypatch.setattr(hand, "_resolve_canonical_dispatch_identity", lambda *a, **kw: {"email": "other@example.invalid"})
    with pytest.raises(hand.HandoffSecurityError):
        hand.register_native_jarvis_evidence(returned, state_root=tmp_path)


def test_revoked_evidence(returned, tmp_path, monkeypatch):
    monkeypatch.setattr(hand, "_verify_terminal_result_certification", lambda *a, **kw: None)
    assert hand._native_jarvis_evidence_step(returned, tmp_path) is None


def test_cycle_respects_publication_and_budget(returned, tmp_path, monkeypatch):
    register = Mock(return_value=None)
    monkeypatch.setattr(cycle.handoff_mod, "register_native_jarvis_evidence", register)
    monkeypatch.setattr(cycle.handoff_mod, "list_handoffs", lambda **kw: [returned])
    monkeypatch.setattr(cycle.lifecycle_mod, "list_active_gate_authorizations", lambda **kw: [])
    for publish, budget in [(False, 1), (True, 0), (True, 1)]:
        cycle.run_authorized_successor_activation_stage(
            state_root=tmp_path, repo_root=tmp_path, publish_ready=publish, max_activations_per_cycle=budget)
    register.assert_called_once()
