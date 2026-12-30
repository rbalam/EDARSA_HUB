import json
import pytest
from tools.mirror_sync import worker_preview_binding as pv
from tools.mirror_sync.worker_lifecycle_recovery import GateAuthorizationError


def test_preview_scope_and_record(tmp_path, monkeypatch):
    scope = dict(operation=pv.OP, handoff_id="HO-TEST-CONTROL-1234567890ABCDEF", job_id="SEM-REQUEST-" + "A"*24, commit_sha="a"*40,
                 checks=[dict(browser="Chrome", observation="Persisted after reload", source="browser", result="PASS")])
    for bad in [dict(scope, checks=[]), dict(scope, job_id="../other"), dict(scope, production_touched=False),
                dict(scope, checks=[dict(scope["checks"][0], result="FAIL")])]:
        with pytest.raises(GateAuthorizationError):
            pv.normalize(bad)
    from tools.mirror_sync import worker_cross_domain_handoff as hm
    handoff = dict(handoff_id=scope["handoff_id"], source_job_id=scope["job_id"], target_domain="WORKER_CONTROL_PLANE")
    monkeypatch.setattr(hm, "load_handoff", lambda *args, **kwargs: handoff)
    with pytest.raises(GateAuthorizationError):
        pv.normalize({k: v for k, v in scope.items() if k != "handoff_id"})
    with pytest.raises(GateAuthorizationError):
        pv.verify(dict(scope, job_id="SEM-REQUEST-" + "B"*24), tmp_path, tmp_path)
    truth = dict(job_id=scope["job_id"], terminal_result_valid=True, code_certified=True,
                 production_touched=False, status="INTEGRATED", tests="PASS", quality_gate="PASS",
                 certification="CERTIFIED", commit_sha=scope["commit_sha"], certified_source_sha=scope["commit_sha"])
    monkeypatch.setattr(pv, "read_canonical_result", lambda *a, **kw: object())
    monkeypatch.setattr(pv, "build_job_status", lambda **kw: truth)
    monkeypatch.setattr(pv, "_git_is_ancestor", lambda *a: False)
    with pytest.raises(GateAuthorizationError):
        pv.verify(scope, tmp_path, tmp_path)
    monkeypatch.setattr(pv, "_git_is_ancestor", lambda *a: True)
    for key, value in [("code_certified", False), ("production_touched", True), ("tests", "FAIL"),
                       ("terminal_result_valid", False), ("quality_gate", "FAIL"), ("job_id", "other"),
                       ("certified_source_sha", "b"*40), ("commit_sha", "b"*40)]:
        old = truth[key]
        truth[key] = value
        with pytest.raises(GateAuthorizationError):
            pv.verify(scope, tmp_path, tmp_path)
        truth[key] = old
    target = pv.verify(scope, tmp_path, tmp_path)
    pv.record(scope, tmp_path, tmp_path, "GO-TEST", "2026-12-29T12:00:00Z", 1)
    doc = json.loads(target.read_text())
    assert doc["checks_passed"] == 1 and len(doc["evidence_sha256"]) == 64
    assert {"authorization_id", "actor_id", "checks"}.isdisjoint(doc)
    assert "GO-TEST" not in target.read_text()
    with pytest.raises(GateAuthorizationError):
        pv.verify(scope, tmp_path, tmp_path)
