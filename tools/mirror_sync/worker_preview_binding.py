"""Consent-bound human Preview evidence. Never edits job results or published markers."""
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from tools.mirror_sync.worker_result_status import validate_operational_preview_evidence
from tools.mirror_sync.worker_result_reader import read_canonical_result
from tools.mirror_sync.worker_result_status import build_job_status
from tools.mirror_sync.worker_v43_certification import _git_is_ancestor

OP = "PREVIEW_OPERATIONAL_VALIDATION"


def require(ok):
    if not ok:
        from tools.mirror_sync.worker_lifecycle_recovery import GateAuthorizationError
        raise GateAuthorizationError("PREVIEW_EVIDENCE_INVALID")


def normalize(scope):
    require(isinstance(scope, dict) and set(scope) == {"operation", "job_id", "commit_sha", "checks", "handoff_id"})
    require(isinstance(scope["handoff_id"], str) and re.fullmatch(r"HO-[A-Z0-9_-]{3,115}", scope["handoff_id"]))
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
    from tools.mirror_sync.worker_cross_domain_handoff import load_handoff
    jid = scope["job_id"]
    handoff = load_handoff(scope["handoff_id"], state_root=queue)
    require(handoff and handoff.get("handoff_id") == scope["handoff_id"]
            and handoff.get("source_job_id") == jid
            and handoff.get("target_domain") == "WORKER_CONTROL_PLANE")
    result = read_canonical_result(queue / "results" / (jid + ".json"), expected_job_id=jid)
    truth = build_job_status(result_read=result)
    from tools.mirror_sync.worker_lifecycle_recovery import GateAuthorizationError
    required = {"job_id": jid, "status": "INTEGRATED", "terminal_result_valid": True,
                "code_certified": True, "certification": "CERTIFIED", "production_touched": False,
                "tests": "PASS", "quality_gate": "PASS", "commit_sha": scope["commit_sha"],
                "certified_source_sha": scope["commit_sha"]}
    for key, expected in required.items():
        actual = truth.get(key)
        if type(actual) is not type(expected) or actual != expected:
            raise GateAuthorizationError("PREVIEW_RESULT_MISMATCH_" + key.upper())
    if _git_is_ancestor(repo, scope["commit_sha"]) is not True:
        raise GateAuthorizationError("PREVIEW_COMMIT_NOT_IN_DEVELOPMENT")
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
