"""End-to-end hermetic certification for ML-00, ML-01 (ChatGPT MCP lifecycle independence), and ML-03 (concurrency/reservations)."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[2]
for p in (str(ROOT), str(ROOT / "backend"), str(ROOT / "backend" / "modules")):
    if p not in sys.path:
        sys.path.insert(0, p)

from modules.worker_ingress import routes as ingress_routes  # noqa: E402
from modules.worker_ingress import semantic_capabilities as sem_caps  # noqa: E402
from modules.worker_ingress import service as ingress_service  # noqa: E402
from tools.mirror_sync import worker_control_plane as wcp  # noqa: E402
from tools.mirror_sync import worker_lifecycle_recovery as wlr  # noqa: E402


def _init_temp_git_repo(tmp_path: Path) -> tuple[Path, Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "Edarsahub_Desarrollo", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@edarsa.local"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)

    target_a = repo / "backend/tests/test_ml01_demo_target.py"
    target_a.parent.mkdir(parents=True, exist_ok=True)
    target_a.write_text('"""Demo target A."""\n\ndef test_demo_a():\n    assert 1 + 1 == 2\n', encoding="utf-8")

    target_b = repo / "backend/tests/test_ml03_disjoint_target.py"
    target_b.write_text('"""Demo target B."""\n\ndef test_demo_b():\n    assert 2 + 2 == 4\n', encoding="utf-8")

    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)
    head_sha = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    state_root = repo / ".git" / "universal-worker-queue"
    state_root.mkdir(parents=True, exist_ok=True)
    return repo, state_root, head_sha


def _actor() -> dict:
    return {
        "id": "1e18a085-4092-40d8-aefa-bbafd1cdb939",
        "usuario_id": 8,
        "email": "ricardo@edarsa.com.mx",
        "rol": "SUPERADMIN",
        "roles": ["SUPERADMIN"],
        "permisos": ["RBAC_ADMIN", "WORKER_ADMIN"],
        "permissions": ["RBAC_ADMIN", "WORKER_ADMIN"],
        "activo": True,
        "auth_source": "SQL_CANONICAL_RBAC",
    }


def _sha256_bytes(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_ml01_routes_preserves_diagnostic_http_status(monkeypatch):
    """Bug 4: routes.py must preserve 403/409/422/429 http_status from diagnostic instead of flattening to HTTP 400."""
    monkeypatch.setattr(ingress_routes, "_require_ingress_mcp_scope", lambda **kwargs: None)

    for code, expected_http in [
        ("RUNTIME_NOT_CONVERGED", 409),
        ("RBAC_MUTATION_FORBIDDEN", 403),
        ("FILE_RESERVATION_CONFLICT:backend/x.py:RES-1:CRM", 409),
        ("SEMANTIC_REQUIRED_CONSTRAINTS_MISSING", 422),
    ]:
        monkeypatch.setattr(
            ingress_routes,
            "submit_objective",
            lambda payload, current_user, _c=code: (_ for _ in ()).throw(ingress_service.WorkerIngressError(_c)),
        )
        req = ingress_routes.WorkerObjectiveRequest(
            objective="Test diagnostic HTTP mapping",
            bounded_context="WORKER_CONTROL_PLANE",
            mode="MUTATION",
            capability="PREPARED_CHANGE_LIFECYCLE",
            constraints={"action": "PREPARE"},
        )
        with pytest.raises(HTTPException) as exc_info:
            ingress_routes.submit_worker_objective(req, current_user=_actor(), authorization="Bearer tok")
        assert exc_info.value.status_code == expected_http, f"{code} expected {expected_http}, got {exc_info.value.status_code}"


def test_ml01_full_11_step_lifecycle_and_non_code_convergence_bypass(tmp_path, monkeypatch):
    """Bugs 3, 5, 6 + Full 11-step ChatGPT lifecycle (PREPARE -> GET(top-level request_key) -> REQUEST_CONSENT -> CONSENT_STATUS(no gate_id) -> MATERIALIZE -> INSPECT(auth_id only) -> SUBMIT -> REVOKE(auth_id only))."""
    repo, state_root, head_sha = _init_temp_git_repo(tmp_path)
    monkeypatch.setattr(ingress_service, "REPO_ROOT", repo)
    monkeypatch.setattr(ingress_service, "STATE_ROOT", state_root)
    monkeypatch.setattr(sem_caps, "_DEV_REPO_ROOT", repo)
    monkeypatch.setattr(wlr, "_validate_authorized_actor_identity", lambda user, identity_resolver=None: {
        "usuario_id": 8,
        "email": "ricardo@edarsa.com.mx",
        "role": "SUPERADMIN",
        "role_code": "SUPERADMIN",
        "roles": ["SUPERADMIN"],
        "permissions": ["RBAC_ADMIN", "WORKER_ADMIN"],
        "effective_permissions": ["RBAC_ADMIN", "WORKER_ADMIN"],
        "effective_scopes": ["worker:status", "worker:submit"],
        "id": "1e18a085-4092-40d8-aefa-bbafd1cdb939",
        "auth_source": "SQL_CANONICAL_RBAC",
    })
    # Simulate runtime NOT converged initially: non-code lifecycle actions must STILL succeed,
    # while executable SUBMIT / DEVELOPMENT_MUTATION_BOUNDED MUST stay fail-closed!
    converged = {"ok": False}

    def fake_require_conv():
        if not converged["ok"]:
            raise ingress_service.WorkerIngressError("RUNTIME_NOT_CONVERGED")

    monkeypatch.setattr(ingress_service, "_require_mutation_runtime_convergence", fake_require_conv)

    rel_path = "backend/tests/test_ml01_demo_target.py"
    src_sha = _sha256_bytes(repo / rel_path)
    actor = _actor()
    req_key = "ML01-E2E-DEMO-KEY-001"

    # Step 3: PREPARE succeeds even when runtime convergence is temporarily False
    prep_res = ingress_service.submit_objective(
        {
            "objective": "ML-01 bounded demo change in Development",
            "bounded_context": "WORKER_CONTROL_PLANE",
            "mode": "MUTATION",
            "capability": "PREPARED_CHANGE_LIFECYCLE",
            "request_key": req_key,
            "constraints": {
                "action": "PREPARE",
                "base_head_sha": head_sha,
                "reserve_files": True,
                "change_spec": [
                    {
                        "operation": "replace_text",
                        "path": rel_path,
                        "old_text": "assert 1 + 1 == 2\n",
                        "replacement": "assert 1 + 1 == 2  # ML-01 verified\n",
                        "expected_occurrences": 1,
                        "source_sha256": src_sha,
                    }
                ],
                "verification_tests": [rel_path],
                "rollback_plan": "Revert single comment line in test_ml01_demo_target.py",
            },
        },
        current_user=actor,
    )
    assert prep_res["status"] == "PREPARED"
    assert prep_res["prepared_id"]
    assert prep_res["package_sha256"]
    assert prep_res["executable"] is False
    assert prep_res["prepared_only"] is True

    # Bug 6: GET resolves via top-level request_key without requiring constraints.prepared_id
    get_res = ingress_service.submit_objective(
        {
            "objective": "Read prepared package by top-level request_key",
            "bounded_context": "WORKER_CONTROL_PLANE",
            "mode": "READ_ONLY",
            "capability": "PREPARED_CHANGE_LIFECYCLE",
            "request_key": req_key,
            "constraints": {"action": "GET"},
        },
        current_user=actor,
    )
    assert get_res["prepared_id"] == prep_res["prepared_id"]
    assert get_res["package_sha256"] == prep_res["package_sha256"]
    assert get_res["live_sha_intact"] is True

    # Step 4a: REQUEST_CONSENT (non-code metadata mutation works without convergence)
    gate_id = "ML01-E2E-DEMO-GATE-R1"
    consent_req = ingress_service.submit_objective(
        {
            "objective": "Request verifiable human consent for ML-01 demo",
            "bounded_context": "WORKER_CONTROL_PLANE",
            "mode": "MUTATION",
            "capability": "GATE_AUTHORIZATION_LIFECYCLE",
            "constraints": {
                "action": "REQUEST_CONSENT",
                "gate_id": gate_id,
                "allowed_paths": [rel_path],
                "authorized_operations": ["replace_text"],
                "base_head_sha": head_sha,
                "source_sha256": {rel_path: src_sha},
                "verification_tests": [rel_path],
                "rollback_plan": "Revert single comment line in test_ml01_demo_target.py",
            },
        },
        current_user=actor,
    )
    cid = consent_req["consent_request_id"]
    assert cid
    assert consent_req["human_action_required"] is True
    assert consent_req["auto_approved"] is False

    # Bug 3: CONSENT_STATUS works with ONLY consent_request_id (no gate_id required!)
    pf_cs = ingress_service.preflight_semantic_objective(
        {
            "objective": "Check consent status by consent_request_id only",
            "bounded_context": "WORKER_CONTROL_PLANE",
            "mode": "READ_ONLY",
            "capability": "GATE_AUTHORIZATION_LIFECYCLE",
            "constraints": {"action": "CONSENT_STATUS", "consent_request_id": cid},
        },
        current_user=actor,
    )
    assert pf_cs["ok"] is True

    # Step 4b: Human reviews & approves out-of-band via canonical challenge token
    human_actor = {**actor, "auth_type": "human_session"}
    review = wlr.load_human_consent_request_for_review(
        cid,
        human_user=human_actor,
        session_id="test-human-session-001",
        state_root=state_root,
    )
    approved = wlr.record_human_consent_decision(
        cid,
        decision="approve",
        human_user=human_actor,
        session_id="test-human-session-001",
        confirm_scope_digest=review["scope_digest"],
        challenge_token=review["challenge_token"],
        decision_note="Approved in ML-01 hermetic E2E test",
        state_root=state_root,
        repo_root=repo,
    )
    assert approved["status"] == "APPROVED"

    # Step 4c: MATERIALIZE using consent_request_id with exact bound objective/scope (succeeds even before convergence)
    mat_res = ingress_service.submit_objective(
        {
            "objective": "Request verifiable human consent for ML-01 demo",
            "bounded_context": "WORKER_CONTROL_PLANE",
            "mode": "MUTATION",
            "capability": "GATE_AUTHORIZATION_LIFECYCLE",
            "constraints": {
                "action": "MATERIALIZE",
                "gate_id": gate_id,
                "consent_request_id": cid,
                "allowed_paths": [rel_path],
                "authorized_operations": ["replace_text"],
                "base_head_sha": head_sha,
                "source_sha256": {rel_path: src_sha},
                "verification_tests": [rel_path],
                "rollback_plan": "Revert single comment line in test_ml01_demo_target.py",
            },
        },
        current_user=actor,
    )
    auth_id = mat_res["authorization_id"]
    assert auth_id == f"GO-{gate_id}"
    assert mat_res["status"] in {"MATERIALIZED", "ACTIVE"}
    assert mat_res["mutation_authorized"] is True

    # Bug 3: INSPECT works with ONLY authorization_id (no gate_id required!)
    insp_res = ingress_service.submit_objective(
        {
            "objective": "Inspect materialized authorization by authorization_id only",
            "bounded_context": "WORKER_CONTROL_PLANE",
            "mode": "READ_ONLY",
            "capability": "GATE_AUTHORIZATION_LIFECYCLE",
            "constraints": {"action": "INSPECT", "authorization_id": auth_id},
        },
        current_user=actor,
    )
    assert insp_res["active"] is True
    assert insp_res["authorization_id"] == auth_id

    # Step 5: SUBMIT MUST STILL FAIL CLOSED while runtime is NOT converged!
    with pytest.raises(ingress_service.WorkerIngressError, match="RUNTIME_NOT_CONVERGED"):
        ingress_service.submit_objective(
            {
                "objective": "Submit prepared package while not converged",
                "bounded_context": "WORKER_CONTROL_PLANE",
                "mode": "MUTATION",
                "capability": "PREPARED_CHANGE_LIFECYCLE",
                "constraints": {
                    "action": "SUBMIT",
                    "prepared_id": prep_res["prepared_id"],
                    "package_sha256": prep_res["package_sha256"],
                    "authorization_ref": auth_id,
                    "request_key": req_key,
                },
            },
            current_user=actor,
        )

    # Step 6: Once converged, SUBMIT expands cleanly to DEVELOPMENT_MUTATION_BOUNDED and publishes via gate_chain_publisher.submit()
    converged["ok"] = True
    published_jobs: list[dict] = []

    def fake_publish(job_payload: dict):
        published_jobs.append(job_payload)
        return {"status": "PUBLISHED", "job_id": job_payload["job_id"], "production_touched": False}

    monkeypatch.setattr(ingress_service.gate_chain_publisher, "submit", fake_publish)
    monkeypatch.setattr(ingress_service.gate_chain_publisher, "validate_template", lambda job: job)
    monkeypatch.setattr(ingress_service, "_assert_development_branch_clean_head", lambda: None, raising=False)

    sub_res = ingress_service.submit_objective(
        {
            "objective": "Submit prepared package once converged",
            "bounded_context": "WORKER_CONTROL_PLANE",
            "mode": "MUTATION",
            "capability": "PREPARED_CHANGE_LIFECYCLE",
            "constraints": {
                "action": "SUBMIT",
                "prepared_id": prep_res["prepared_id"],
                "package_sha256": prep_res["package_sha256"],
                "authorization_ref": auth_id,
                "request_key": req_key,
            },
        },
        current_user=actor,
    )
    assert sub_res["status"] == "PUBLISHED"
    assert len(published_jobs) == 1
    assert published_jobs[0]["schema"] == "edarsahub.worker-job.v2"
    assert published_jobs[0]["actions"][0]["path"] == rel_path

    # Bug 3: REVOKE works with ONLY authorization_id (no gate_id required!)
    rev_res = ingress_service.submit_objective(
        {
            "objective": "Revoke authorization by authorization_id only",
            "bounded_context": "WORKER_CONTROL_PLANE",
            "mode": "MUTATION",
            "capability": "GATE_AUTHORIZATION_LIFECYCLE",
            "constraints": {
                "action": "REVOKE",
                "authorization_id": auth_id,
                "revocation_reason": "Completed E2E demo lifecycle test",
            },
        },
        current_user=actor,
    )
    assert rev_res["revoked"] is True


def test_ml03_concurrent_reservations_overlap_disjoint_idempotent_and_dryrun(tmp_path, monkeypatch):
    """ML-03: Concurrent overlapping, disjoint, idempotent EXISTS, and dry_run reservation contract."""
    repo, state_root, head_sha = _init_temp_git_repo(tmp_path)
    monkeypatch.setattr(wlr, "_validate_authorized_actor_identity", lambda user, identity_resolver=None: {
        "usuario_id": 8,
        "email": "ricardo@edarsa.com.mx",
        "role": "SUPERADMIN",
        "role_code": "SUPERADMIN",
        "roles": ["SUPERADMIN"],
        "permissions": ["RBAC_ADMIN"],
        "id": "1e18a085-4092-40d8-aefa-bbafd1cdb939",
        "auth_source": "SQL_CANONICAL_RBAC",
    })
    path_a = "backend/tests/test_ml01_demo_target.py"
    path_b = "backend/tests/test_ml03_disjoint_target.py"
    sha_a = _sha256_bytes(repo / path_a)
    sha_b = _sha256_bytes(repo / path_b)
    actor = _actor()

    def make_req(domain: str, req_key: str, path: str, sha: str) -> dict:
        return {
            "objective": f"Reserve {path}",
            "bounded_context": domain,
            "mode": "MUTATION",
            "capability": "PREPARED_CHANGE_LIFECYCLE",
            "request_key": req_key,
            "constraints": {
                "action": "RESERVE",
                "paths": [path],
                "base_head_sha": head_sha,
                "source_sha256": {path: sha},
            },
        }

    # 1. Dry-run returns normalized executable=False, prepared_only=True
    dr = wlr.reserve_files_preventively(
        make_req("WORKER_INGRESS", "ML03-DRYRUN-001", path_a, sha_a),
        current_user=actor,
        state_root=state_root,
        repo_root=repo,
        dry_run=True,
    )
    assert dr["status"] == "PREFLIGHT_READY"
    assert dr["executable"] is False
    assert dr["prepared_only"] is True

    # 2. Simultaneous overlapping reservations from two domains: exactly 1 succeeds, 1 fails with FILE_RESERVATION_CONFLICT
    barrier = threading.Barrier(2)

    def race_reserve(domain: str, rk: str):
        barrier.wait()
        return wlr.reserve_files_preventively(
            make_req(domain, rk, path_a, sha_a),
            current_user=actor,
            state_root=state_root,
            repo_root=repo,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(race_reserve, "WORKER_INGRESS", "ML03-RACE-A")
        f2 = pool.submit(race_reserve, "WORKER_CONTROL_PLANE", "ML03-RACE-B")
        outcomes = []
        for f in (f1, f2):
            try:
                outcomes.append(("OK", f.result()))
            except wlr.GateAuthorizationConflictError as exc:
                outcomes.append(("CONFLICT", str(exc)))

    ok_results = [o[1] for o in outcomes if o[0] == "OK"]
    conflict_results = [o[1] for o in outcomes if o[0] == "CONFLICT"]
    assert len(ok_results) == 1
    assert len(conflict_results) == 1
    assert "FILE_RESERVATION_CONFLICT" in conflict_results[0]
    winner = ok_results[0]

    # 3. Idempotent replay by winner returns EXISTS with executable=False, prepared_only=True, duplicate_prevented=True
    replay = wlr.reserve_files_preventively(
        make_req(winner["domain"], winner["request_key"], path_a, sha_a),
        current_user=actor,
        state_root=state_root,
        repo_root=repo,
    )
    assert replay["status"] == "EXISTS"
    assert replay["duplicate_prevented"] is True
    assert replay["executable"] is False
    assert replay["prepared_only"] is True
    assert replay["reservation_id"] == winner["reservation_id"]

    # 4. Disjoint reservation on path_b succeeds concurrently without interference
    disjoint = wlr.reserve_files_preventively(
        make_req("COMERCIAL_ANALYTICS", "ML03-DISJOINT-B", path_b, sha_b),
        current_user=actor,
        state_root=state_root,
        repo_root=repo,
    )
    assert disjoint["status"] == "ACTIVE"
    assert disjoint["paths"] == [path_b]


def test_ml00_orphan_publisher_worktree_and_runtime_tmp_hygiene(tmp_path, monkeypatch):
    """ML-00: Verify bounded orphan queue-publisher worktree retirement & 0-byte runtime tmp* cleanup."""
    qroot = tmp_path / "queue"
    (qroot / "results").mkdir(parents=True)
    (qroot / "processing").mkdir(parents=True)
    (qroot / "runtime").mkdir(parents=True)
    monkeypatch.setattr(wcp, "RESULTS", qroot / "results")
    monkeypatch.setattr(wcp, "PROCESSING", qroot / "processing")
    monkeypatch.setattr(wcp, "RUNTIME", qroot / "runtime")
    monkeypatch.setattr(wcp, "claim_candidates", lambda: [])

    wt_root = tmp_path / "agent-worktrees"
    wt_root.mkdir()
    now_ts = time.time()

    # Terminal stale publisher worktree -> eligible
    stale_wt = wt_root / "queue-publisher-SEM-REQUEST-OLD123"
    stale_wt.mkdir()
    (stale_wt / ".git").write_text("gitdir: /tmp/fake\n", encoding="utf-8")
    os.utime(stale_wt, (now_ts - 7200, now_ts - 7200))
    (qroot / "results" / "SEM-REQUEST-OLD123.json").write_text(json.dumps({"status": "READ_ONLY_COMPLETE"}), encoding="utf-8")

    eligible, job_id, reason = wcp._is_safe_terminal_publisher_worktree(stale_wt, now_ts=now_ts)
    assert eligible is True
    assert job_id == "SEM-REQUEST-OLD123"
    assert reason == "TERMINAL_ORPHAN_PUBLISHER"

    # Non-publisher worktree -> NEVER eligible
    other_wt = wt_root / "custom-user-worktree"
    other_wt.mkdir()
    os.utime(other_wt, (now_ts - 7200, now_ts - 7200))
    eligible_other, _, reason_other = wcp._is_safe_terminal_publisher_worktree(other_wt, now_ts=now_ts)
    assert eligible_other is False
    assert reason_other == "NOT_QUEUE_PUBLISHER"

    # Worktree with terminal job still in processing -> NEVER eligible
    (qroot / "processing" / "SEM-REQUEST-OLD123.json").write_text("{}", encoding="utf-8")
    eligible_proc, _, reason_proc = wcp._is_safe_terminal_publisher_worktree(stale_wt, now_ts=now_ts)
    assert eligible_proc is False
    assert reason_proc == "JOB_IN_PROCESSING"

    # Stale 0-byte tmp* cleaned, non-empty or recent tmp* preserved
    old_empty = qroot / "runtime" / "tmp_old_empty"
    old_empty.write_bytes(b"")
    os.utime(old_empty, (now_ts - 7200, now_ts - 7200))

    old_nonempty = qroot / "runtime" / "tmp_old_data"
    old_nonempty.write_bytes(b"keep-me")
    os.utime(old_nonempty, (now_ts - 7200, now_ts - 7200))

    recent_empty = qroot / "runtime" / "tmp_recent"
    recent_empty.write_bytes(b"")

    removed = wcp._cleanup_stale_runtime_tmp_files(now_ts)
    assert removed == 1
    assert not old_empty.exists()
    assert old_nonempty.exists()
    assert recent_empty.exists()
