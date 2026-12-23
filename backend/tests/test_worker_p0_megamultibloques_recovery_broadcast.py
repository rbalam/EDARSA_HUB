"""Regression & contract tests for P0 Megamultibloques Recovery, Convergence, Broadcast & Prevention (MB0-MB6)."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "backend", ROOT / "tools" / "mirror_sync"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tools.mirror_sync import git_divergence_guard as gdg
from tools.mirror_sync import worker_cross_domain_handoff as wch
from tools.mirror_sync import worker_lifecycle_recovery as wlr
from tools.mirror_sync import worker_repair_auto_loop as wral


def _init_mini_repo(tmp_path: Path) -> tuple[Path, Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {
        **os.environ,
        "HOME": "/root",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@edarsa.local",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@edarsa.local",
    }

    def git(*args: str) -> str:
        proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env=env)
        return proc.stdout.strip()

    git("init", "-b", "Edarsahub_Desarrollo")
    (repo / "a.py").write_text("v1\n", encoding="utf-8")
    git("add", "a.py")
    git("commit", "-m", "initial")
    c1 = git("rev-parse", "HEAD")

    (repo / "a.py").write_text("v2\n", encoding="utf-8")
    git("add", "a.py")
    git("commit", "-m", "integrated successor")
    c2 = git("rev-parse", "HEAD")

    # Create origin/Edarsahub_Desarrollo ref pointing to c2
    git("update-ref", "refs/remotes/origin/Edarsahub_Desarrollo", c2)
    git("update-ref", "refs/remotes/origin/mirror/emergent-live", c2)

    qroot = repo / ".git" / "universal-worker-queue"
    for sub in ("drafts", "results", "done", "rejected", "pending", "processing", "published", "maintenance/handoffs"):
        (qroot / sub).mkdir(parents=True, exist_ok=True)
    return repo, qroot, c2


def test_mb1_reconcile_superseded_revision_and_integrated_mutation_drafts_fail_closed(tmp_path: Path):
    repo, qroot, c2 = _init_mini_repo(tmp_path)
    claims_dir = repo / ".git" / "agent-guard" / "state" / "claims"
    claims_dir.mkdir(parents=True, exist_ok=True)

    # 1. R1 draft superseded by certified R3 (< 72h old)
    r1_draft = qroot / "drafts" / "UX-RBAC-P0-001-PREVIEW-CERT-READONLY-R1.json"
    r1_draft.write_text(json.dumps({
        "job_id": "UX-RBAC-P0-001-PREVIEW-CERT-READONLY-R1",
        "mode": "READ_ONLY",
        "scheduling": {"bounded_context": "WORKER_CONTROL_PLANE"},
    }), encoding="utf-8")
    (qroot / "results" / "UX-RBAC-P0-001-PREVIEW-CERT-READONLY-R3.json").write_text(json.dumps({
        "job_id": "UX-RBAC-P0-001-PREVIEW-CERT-READONLY-R3",
        "status": "READ_ONLY_COMPLETE",
        "certification": "CERTIFIED_READ_ONLY",
        "production_touched": False,
    }), encoding="utf-8")

    # 2. Stale MUTATION draft superseded by integrated commit c2 on same path a.py (< 72h old)
    old_sha256 = hashlib.sha256(b"v1\n").hexdigest()
    mut_draft = qroot / "drafts" / "SEM-REQUEST-D23FF73957024E18D6FC5DD8.json"
    mut_draft.write_text(json.dumps({
        "job_id": "SEM-REQUEST-D23FF73957024E18D6FC5DD8",
        "mode": "MUTATION",
        "actions": [{"path": "a.py", "type": "replace_text", "source_sha256": old_sha256}],
        "scheduling": {"bounded_context": "WORKER_CONTROL_PLANE"},
    }), encoding="utf-8")
    (qroot / "results" / "SEM-REQUEST-72F060BC12FFE8ED87AC7BCD.json").write_text(json.dumps({
        "job_id": "SEM-REQUEST-72F060BC12FFE8ED87AC7BCD",
        "status": "INTEGRATED",
        "development_sha": c2,
        "files_changed": ["a.py"],
        "tests": "PASS",
        "quality_gate": "PASS",
        "production_touched": False,
    }), encoding="utf-8")

    # 3. Genuine fresh active draft (NO successor, < 72h old) -> MUST NOT be classified
    fresh_draft = qroot / "drafts" / "SEM-REQUEST-FRESH-ACTIVE-001.json"
    fresh_draft.write_text(json.dumps({
        "job_id": "SEM-REQUEST-FRESH-ACTIVE-001",
        "mode": "READ_ONLY",
        "scheduling": {"bounded_context": "WORKER_CONTROL_PLANE"},
    }), encoding="utf-8")

    # 4. Dead initializing queue-publisher worktree attached to superseded R1
    env = {**os.environ, "HOME": "/root"}
    wt_path = repo / ".git" / "agent-worktrees" / "queue-publisher-UX-RBAC-P0-001-PREVIEW-CERT-READONLY-R1"
    wt_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-b", "agent/queue-publisher/UX-RBAC-P0-001-PREVIEW-CERT-READONLY-R1", str(wt_path), c2],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    lock_file = repo / ".git" / "worktrees" / wt_path.name / "locked"
    lock_file.write_text("initializing\n", encoding="utf-8")
    old_ts = time.time() - 7200
    os.utime(lock_file, (old_ts, old_ts))

    ledger = wlr.reconcile_historical_queue_artifacts(
        repo_root=repo,
        state_root=qroot,
        claims_dir=claims_dir,
        force_refresh=True,
    )

    classified = ledger["historical_drafts_classified"]
    assert classified["UX-RBAC-P0-001-PREVIEW-CERT-READONLY-R1"]["classification"] == "SUPERSEDED_BY_CERTIFIED_SUCCESSOR"
    assert classified["UX-RBAC-P0-001-PREVIEW-CERT-READONLY-R1"]["superseded_by_job_id"] == "UX-RBAC-P0-001-PREVIEW-CERT-READONLY-R3"
    assert classified["UX-RBAC-P0-001-PREVIEW-CERT-READONLY-R1"]["preserved_untouched"] is True

    assert classified["SEM-REQUEST-D23FF73957024E18D6FC5DD8"]["classification"] == "SUPERSEDED_BY_INTEGRATED_COMMIT"
    assert classified["SEM-REQUEST-D23FF73957024E18D6FC5DD8"]["superseded_by_sha"] == c2
    assert classified["SEM-REQUEST-D23FF73957024E18D6FC5DD8"]["preserved_untouched"] is True

    # Fail-closed: fresh active draft NOT classified
    assert "SEM-REQUEST-FRESH-ACTIVE-001" not in classified
    # Non-destructive: draft files remain untouched on disk
    assert r1_draft.is_file() and mut_draft.is_file() and fresh_draft.is_file()

    # Dead initializing worktree retired with manifest and branch pruned
    assert not wt_path.exists()
    assert len(ledger.get("dead_worktrees_retired") or []) == 1
    manifest_p = Path(ledger["dead_worktrees_retired"][0]["manifest_path"])
    assert manifest_p.is_file()
    manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
    assert manifest["preserved_sha"] == c2
    assert manifest["production_touched"] is False


def test_mb5_home_env_fallback_in_git_guard_and_runtime_scripts(tmp_path: Path):
    repo, _, _ = _init_mini_repo(tmp_path)
    env_no_home = {k: v for k, v in os.environ.items() if k != "HOME"}
    res = gdg._run(repo, "rev-parse", "--abbrev-ref", "HEAD", env=env_no_home)
    assert res.returncode == 0
    assert res.stdout.strip() == "Edarsahub_Desarrollo"
    assert "HOME" not in env_no_home  # caller dict not mutated

    assert 'export HOME="${HOME:-/root}"' in (ROOT / "tools" / "mirror_sync" / "universal_job_worker.sh").read_text(encoding="utf-8")
    assert 'os.environ["HOME"] = "/root"' in (ROOT / "tools" / "mirror_sync" / "worker_control_plane.py").read_text(encoding="utf-8")
    assert 'os.environ["HOME"] = "/root"' in (ROOT / "tools" / "bootstrap" / "edarsahub_bootstrap_watchdog.py").read_text(encoding="utf-8")


def _seed_domain6_evidence(tmp_path: Path) -> tuple[Path, Path, dict, dict]:
    repo = tmp_path / "repo"
    (repo / "docs" / "operacion").mkdir(parents=True, exist_ok=True)
    (repo / "docs" / "operacion" / "MEGAMULTIBLOQUES_CANONICAL_CONTRACT_V1.md").write_text("# Contract\n", encoding="utf-8")

    qroot = repo / ".git" / "universal-worker-queue"
    for sub in ("results", "published", "maintenance/handoffs"):
        (qroot / sub).mkdir(parents=True, exist_ok=True)

    (qroot / "maintenance" / "historical_reconciliation_ledger.json").write_text(json.dumps({
        "schema": "edarsahub.worker-historical-reconciliation.v1",
        "production_touched": False,
        "historical_drafts_classified": {
            "SEM-REQUEST-D23FF73957024E18D6FC5DD8": {
                "classification": "SUPERSEDED_BY_INTEGRATED_COMMIT",
                "preserved_untouched": True,
            },
            "UX-RBAC-P0-001-PREVIEW-CERT-READONLY-R1": {
                "classification": "SUPERSEDED_BY_CERTIFIED_SUCCESSOR",
                "preserved_untouched": True,
            },
        },
    }), encoding="utf-8")

    (qroot / "results" / "SEM-REQUEST-46B4F5DADC6B67FCFE5E7ECA.json").write_text(json.dumps({
        "job_id": "SEM-REQUEST-46B4F5DADC6B67FCFE5E7ECA",
        "status": "READ_ONLY_COMPLETE",
        "certification": "DIAGNOSTIC_ONLY_NOT_CERTIFIED",
        "production_touched": False,
    }), encoding="utf-8")

    (qroot / "maintenance" / "megamultiblocks_contract_certification.json").write_text(json.dumps({
        "schema": "edarsahub.megamultiblocks-contract-certification.v1",
        "contract_version": "edarsahub.megamultiblocks-contract.v1",
        "evidence_sha256": "a" * 64,
        "tests_passed": True,
        "all_pillars_verified": True,
        "production_touched": False,
        "runtime_convergence": {
            "overall_converged": True,
            "head_aligned": True,
            "worker_code_tree_aligned": True,
            "mcp_backend_tree_aligned": True,
            "mcp_backend_runtime_verified": True,
            "generation_aligned": True,
            "catalog_aligned": True,
            "local_head": "b" * 40,
            "production_touched": False,
        },
        "pillars": {
            k: {"verified": True}
            for k in ("concurrency", "parallelism", "grouped_authorizations", "reservations", "idempotency", "recovery", "certification")
        },
        "ux_continuity": {
            "reconciled": True,
            "pending_drafts_count": 0,
            "preserved_authorizations": ["GO-UX-MB26-A-ACTIVE-FORM-R1"],
            "certified_work_preserved": True,
            "production_touched": False,
        },
    }), encoding="utf-8")

    b_hid = "HO-WORKERCONTROLP-UX-1111222233334444"
    (qroot / "maintenance" / "handoffs" / f"{b_hid}.json").write_text(json.dumps({
        "handoff_id": b_hid,
        "lifecycle_state": "ACKNOWLEDGED_NON_BLOCKING",
        "production_touched": False,
    }), encoding="utf-8")

    (qroot / "maintenance" / "megamultiblocks_broadcast_ledger.json").write_text(json.dumps({
        "schema": "edarsahub.megamultiblocks-broadcast-ledger.v1",
        "production_touched": False,
        "deduplicated": True,
        "independent_of_wk_worker_15": True,
        "authorized_domains_total": 1,
        "dispatched_count": 1,
        "acknowledged_count": 1,
        "deliveries": [{"domain": "UX", "handoff_id": b_hid, "lifecycle_state": "ACKNOWLEDGED_NON_BLOCKING"}],
        "unreachable_external_chats": [{"chat_name": "WK Worker 15.0", "reason": "BLOCKED_UNTIL_2026_12_22"}],
    }), encoding="utf-8")

    handoff = {
        "handoff_id": "HO-UX-WORKERCONTROLP-DA477AC8F8341175",
        "source_domain": "UX",
        "target_domain": "WORKER_CONTROL_PLANE",
        "acceptance_criteria": [
            "existing_drafts_reconciled_without_duplicates",
            "runtime_convergence_verified",
            "canonical_megamultiblock_contract_verified",
            "authorized_domain_broadcast_coverage_and_acknowledgements",
            "ux_continuity_plan_reconciled",
            "production_touched_false",
        ],
    }
    certified_evidence = {
        "job_id": "EDARSAHUB-P0-MEGAMULTIBLOQUES-RECOVERY-BROADCAST-R1-20261219",
        "status": "READ_ONLY_COMPLETE",
        "certification": "CERTIFIED_READ_ONLY",
        "published_result_commit": "c" * 40,
        "production_touched": False,
    }
    return repo, qroot, handoff, certified_evidence


def test_mb1_mb3_mb4_domain6_handoff_verifier_positive_and_fail_closed(tmp_path: Path):
    repo, qroot, handoff, cert_ev = _seed_domain6_evidence(tmp_path)

    ok_res = wch.verify_domain_acceptance_criteria_from_evidence(
        handoff, cert_ev, repo_root=repo, state_root=qroot
    )
    assert ok_res is not None
    assert ok_res["satisfied"] is True
    assert len(ok_res["met_criteria"]) == 6
    assert ok_res["unmet_criteria"] == []

    # Negative 1: runtime_convergence overall_converged=False -> fail-closed
    cert_path = qroot / "maintenance" / "megamultiblocks_contract_certification.json"
    cert_doc = json.loads(cert_path.read_text(encoding="utf-8"))
    cert_doc["runtime_convergence"]["overall_converged"] = False
    cert_path.write_text(json.dumps(cert_doc), encoding="utf-8")
    bad_rc = wch.verify_domain_acceptance_criteria_from_evidence(
        handoff, cert_ev, repo_root=repo, state_root=qroot
    )
    assert bad_rc is not None and bad_rc["satisfied"] is False
    assert "runtime_convergence_verified" in bad_rc["unmet_criteria"]

    # Negative 2: broadcast handoff not acknowledged -> fail-closed
    cert_doc["runtime_convergence"]["overall_converged"] = True
    cert_path.write_text(json.dumps(cert_doc), encoding="utf-8")
    hpath = qroot / "maintenance" / "handoffs" / "HO-WORKERCONTROLP-UX-1111222233334444.json"
    hpath.write_text(json.dumps({"handoff_id": "HO-WORKERCONTROLP-UX-1111222233334444", "lifecycle_state": "QUEUED_IN_TARGET_DOMAIN"}), encoding="utf-8")
    bad_bc = wch.verify_domain_acceptance_criteria_from_evidence(
        handoff, cert_ev, repo_root=repo, state_root=qroot
    )
    assert bad_bc is not None and bad_bc["satisfied"] is False
    assert "authorized_domain_broadcast_coverage_and_acknowledgements" in bad_bc["unmet_criteria"]

    # Positive 2: draft settled and certified terminally (removed from unclassified drafts) -> accepted
    hpath.write_text(json.dumps({"handoff_id": "HO-WORKERCONTROLP-UX-1111222233334444", "lifecycle_state": "ACKNOWLEDGED_NON_BLOCKING"}), encoding="utf-8")
    lpath = qroot / "maintenance" / "historical_reconciliation_ledger.json"
    ldoc = json.loads(lpath.read_text(encoding="utf-8"))
    ldoc["historical_drafts_classified"].pop("UX-RBAC-P0-001-PREVIEW-CERT-READONLY-R1", None)
    lpath.write_text(json.dumps(ldoc), encoding="utf-8")
    (qroot / "results" / "UX-RBAC-P0-001-PREVIEW-CERT-READONLY-R1.json").write_text(json.dumps({
        "job_id": "UX-RBAC-P0-001-PREVIEW-CERT-READONLY-R1",
        "status": "READ_ONLY_COMPLETE",
        "certification": "CERTIFIED_READ_ONLY",
        "production_touched": False,
    }), encoding="utf-8")
    (qroot / "published" / "UX-RBAC-P0-001-PREVIEW-CERT-READONLY-R1.json").write_text(
        "published=2026-12-19T03:53:54Z\ncommit=e3fb531e512ab67573242826bf6d704f735e6a76\ncertification=CERTIFIED_READ_ONLY\n",
        encoding="utf-8",
    )
    ok_settled = wch.verify_domain_acceptance_criteria_from_evidence(
        handoff, cert_ev, repo_root=repo, state_root=qroot
    )
    assert ok_settled is not None and ok_settled["satisfied"] is True


def test_mb4_broadcast_deduplication_and_non_blocking_ack(tmp_path: Path, monkeypatch):
    qroot = tmp_path / "queue"
    (qroot / "maintenance" / "handoffs").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(wch, "_verify_caller_rbac_and_scope", lambda **kwargs: "ricardo@edarsa.com.mx")

    req = {
        "bounded_context": "WORKER_CONTROL_PLANE",
        "mode": "READ_ONLY",
        "objective": "Notificación canónica P0 — Contrato Megamultibloques Universal Worker V4 (edarsahub.megamultiblocks-contract.v1) verificado para UX.",
        "request_key": "P0-MEGAMULTIBLOQUES-CONTRACT-V1-BROADCAST-TEST-UX",
        "constraints": {
            "target_domain": "UX",
            "acceptance_criteria": ["production_touched_false"],
            "auto_dispatch": False,
        },
    }
    actor = {"id": "1", "email": "ricardo@edarsa.com.mx", "role": "SuperAdministrador", "permissions": ["*"]}
    first = wch.register_cross_domain_handoff(req, current_user=actor, state_root=qroot)
    second = wch.register_cross_domain_handoff(req, current_user=actor, state_root=qroot)
    assert second["duplicate_prevented"] is True
    assert second["status"] == "EXISTS"
    assert first["handoff"]["handoff_id"] == second["handoff"]["handoff_id"]

    rec = wch.reconcile_handoff_backlog_and_unblock_cycles(state_root=qroot, repo_root=ROOT)
    hid = first["handoff"]["handoff_id"]
    assert hid in rec["acknowledged_notices"]
    loaded = wch.load_handoff(hid, state_root=qroot)
    assert loaded["lifecycle_state"] == "ACKNOWLEDGED_NON_BLOCKING"
    assert loaded["requires_human_intervention"] is False
    assert loaded["production_touched"] is False


def test_mb5_knowledge_loop_lesson_and_session_interruption_persistence(tmp_path: Path):
    lessons = {l["lesson_id"]: l for l in wral.CANONICAL_KNOWLEDGE_LESSONS}
    assert "LESSON-P0-MEGAMULTIBLOQUES-RECOVERY-HOME-SESSION-BROADCAST" in lessons
    lesson = lessons["LESSON-P0-MEGAMULTIBLOQUES-RECOVERY-HOME-SESSION-BROADCAST"]
    assert lesson["certification"] == "CERTIFIED"
    assert lesson["production_touched"] is False
    assert "HOME" in lesson["prevention_rule"]

    qroot = tmp_path / "queue"
    rec = wlr.record_agent_session_interruption_incident(
        incident_id="AGENT-SESSION-INTERRUPTION-12A0BB8B-20261219",
        interrupted_session_id="12a0bb8b-e05c-4294-8476-7ffd1827ee1c",
        base_head_sha="709829c6fcd29c950615f1c8198c29a57c32fd79",
        checkpoint_ref="docs/agent-governance/checkpoints/WORKER_P0_MEGAMULTIBLOQUES_RECOVERY.md",
        interrupted_command_class="READ_ONLY_HANDOFF_HISTORICAL_DIFF",
        status="RECOVERED_CERTIFIED",
        state_root=qroot,
    )
    assert rec["production_touched"] is False
    listed = wlr.list_agent_session_interruption_incidents(state_root=qroot)
    assert any(x["incident_id"] == "AGENT-SESSION-INTERRUPTION-12A0BB8B-20261219" and x["status"] == "RECOVERED_CERTIFIED" for x in listed)
