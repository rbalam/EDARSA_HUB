import json
import pytest
from tools.mirror_sync import worker_preview_binding as pv
from tools.mirror_sync.worker_lifecycle_recovery import GateAuthorizationError


def test_preview_scope_and_record(tmp_path, monkeypatch):
    scope = dict(operation=pv.OP, job_id="SEM-REQUEST-" + "A"*24, commit_sha="a"*40,
                 checks=[dict(browser="Chrome", observation="Persisted after reload", source="browser", result="PASS")])
    for bad in [dict(scope, checks=[]), dict(scope, job_id="../other"), dict(scope, production_touched=False),
                dict(scope, checks=[dict(scope["checks"][0], result="FAIL")])]:
        with pytest.raises(GateAuthorizationError):
            pv.normalize(bad)
    truth = dict(certified=True, git_in_dev_head=True, production_touched=False, result_status="INTEGRATED",
                 published_certification="CERTIFIED", commit_sha=scope["commit_sha"])
    monkeypatch.setattr(pv, "reconcile_job_certification_truth", lambda *a, **kw: truth)
    for key, value in [("certified", False), ("production_touched", True), ("git_in_dev_head", False),
                       ("commit_sha", "b"*40)]:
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
