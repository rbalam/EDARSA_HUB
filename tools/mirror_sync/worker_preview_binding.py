"""Consent-bound human Preview evidence. Never edits job results or published markers."""
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from tools.mirror_sync.worker_result_status import validate_operational_preview_evidence
from tools.mirror_sync.worker_v43_certification import reconcile_job_certification_truth

OP = "PREVIEW_OPERATIONAL_VALIDATION"


def require(ok):
    if not ok:
        from tools.mirror_sync.worker_lifecycle_recovery import GateAuthorizationError
        raise GateAuthorizationError("PREVIEW_EVIDENCE_INVALID")


def normalize(scope):
    require(isinstance(scope, dict) and set(scope) == {"operation", "job_id", "commit_sha", "checks"})
    require(scope["operation"] == OP)
    require(isinstance(scope["job_id"], str) and re.fullmatch(r"SEM-REQUEST-[0-9A-F]{24}", scope["job_id"]))
    require(isinstance(scope["commit_sha"], str) and re.fullmatch(r"[a-f0-9]{40}", scope["commit_sha"]))
    checks = scope["checks"]
    require(isinstance(checks, list) and 1 <= len(checks) <= 32)
    for check in checks:
        require(isinstance(check, dict) and set(check) == {"browser", "observation", "source", "result"})
        require(check["source"] in ("operator", "browser") and check["result"] == "PASS")
        for k in ("browser", "observation"):
            v = check[k]
            require(isinstance(v, str) and v.isprintable() and 1 <= len(v.strip()) <= 400 and v == v.strip())
    require(len({c["observation"] for c in checks}) == len(checks))
    return scope


def verify(scope, queue, repo):
    scope = normalize(scope)
    jid = scope["job_id"]
    truth = reconcile_job_certification_truth(jid, state_root=queue, repo_root=repo)
    require(truth.get("certified") is True and truth.get("git_in_dev_head") is True
            and truth.get("production_touched") is False and truth.get("result_status") == "INTEGRATED"
            and truth.get("commit_sha") == scope["commit_sha"]
            and truth.get("published_certification") == "CERTIFIED")
    target = queue / "preview_validations" / (jid + ".json")
    require(not target.parent.is_symlink() and not os.path.lexists(target))
    return target


def record(scope, queue, repo, authorization_id, timestamp, actor_id):
    target = verify(scope, queue, repo)
    n = len(scope["checks"])
    evidence = dict(scope, authorization_id=authorization_id, actor_id=actor_id,
                    validated_at_utc=timestamp, kind="signed_preview_observations")
    digest = hashlib.sha256(json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    doc = dict(job_id=scope["job_id"], commit_sha=scope["commit_sha"],
               validated_at_utc=timestamp, schema="edarsahub.preview-operational-validation.v1",
               evidence_sha256=digest, production_touched=False, preview_activated=True,
               operational_tests="PASS", functional_result="PASS", checks_passed=n, checks_total=n)
    verdict = validate_operational_preview_evidence(doc, expected_job_id=scope["job_id"],
                                                     expected_commit_sha=scope["commit_sha"])
    require(verdict.get("valid") is True and verdict.get("status") == "ACTIVE_IN_PREVIEW")
    target.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=target.parent, delete=False) as tmp:
        try:
            json.dump(doc, tmp, sort_keys=True)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.link(tmp.name, target)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
