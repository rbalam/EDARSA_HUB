"""WK14 Stream 5: Git Concurrency, PID-Reuse Writer Lock Recovery, Safe FF, and File Reservation Enforcement."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "tools" / "mirror_sync"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from tools.mirror_sync import gate_chain_publisher as gcp
from tools.mirror_sync import git_divergence_guard as gdg


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(["git", *args], cwd=repo, text=True, capture_output=True, check=True)
    return res.stdout.strip()


def _init_origin_and_clone(tmp_path: Path) -> tuple[Path, Path]:
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "init", "-b", "Edarsahub_Desarrollo", str(seed)], check=True, capture_output=True)
    _git(seed, "config", "user.name", "Test")
    _git(seed, "config", "user.email", "test@edarsa.com.mx")
    (seed / "README.md").write_text("base\n", encoding="utf-8")
    _git(seed, "add", ".")
    _git(seed, "commit", "-m", "base")
    _git(seed, "remote", "add", "origin", str(origin))
    _git(seed, "push", "-u", "origin", "Edarsahub_Desarrollo")

    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-b", "Edarsahub_Desarrollo", str(origin), str(clone)], check=True, capture_output=True)
    _git(clone, "config", "user.name", "Test")
    _git(clone, "config", "user.email", "test@edarsa.com.mx")
    return origin, clone


@pytest.mark.parametrize("metadata", [None, "{"])
def test_fresh_incomplete_writer_is_never_reclaimed(tmp_path, monkeypatch, metadata):
    monkeypatch.setattr(gdg, "_git_dir", lambda _: tmp_path)
    lock = tmp_path / "universal-worker-queue" / gdg.LOCK_NAME
    lock.mkdir(parents=True)
    if metadata:
        (lock / "owner.json").write_text(metadata, encoding="utf-8")
    before = lock.stat().st_ino
    with pytest.raises(gdg.GitGuardError) as failure:
        gdg.acquire_writer_lock(tmp_path, job_id="NEW", owner="test")
    assert failure.value.code == "GIT_LOCK_BUSY"
    assert lock.stat().st_ino == before
    assert not list(lock.parent.glob("*.stale.*"))


def test_unknown_writer_requires_expired_ttl(tmp_path, monkeypatch):
    monkeypatch.setattr(gdg, "_git_dir", lambda _: tmp_path)
    lock = tmp_path / "universal-worker-queue" / gdg.LOCK_NAME
    lock.mkdir(parents=True)
    old = time.time() - gdg.DEFAULT_LOCK_TTL_SECONDS - 120
    os.utime(lock, (old, old))
    token = gdg.acquire_writer_lock(tmp_path, job_id="NEW", owner="test")
    try:
        assert token["stale_lock_recovered"]["recovery_reason"] == "TTL_EXPIRED_OWNER_UNKNOWN"
    finally:
        gdg.release_writer_lock(tmp_path, token)


def test_changed_owner_prevents_stale_recovery(tmp_path, monkeypatch):
    monkeypatch.setattr(gdg, "_git_dir", lambda _: tmp_path)
    lock = tmp_path / "universal-worker-queue" / gdg.LOCK_NAME
    lock.mkdir(parents=True)
    old = time.time() - gdg.DEFAULT_LOCK_TTL_SECONDS - 120
    os.utime(lock, (old, old))
    reads = iter([{}, {"owner_pid": os.getpid()}])
    monkeypatch.setattr(gdg, "_read_json", lambda _: next(reads))
    with pytest.raises(gdg.GitGuardError) as failure:
        gdg.acquire_writer_lock(tmp_path, job_id="NEW", owner="test")
    assert failure.value.code == "GIT_LOCK_BUSY"
    assert failure.value.evidence["reason"] == "LOCK_CHANGED"
    assert lock.is_dir()


def test_writer_lock_persists_boot_id_and_proc_start_metadata(tmp_path: Path):
    _, repo = _init_origin_and_clone(tmp_path)
    tok = gdg.acquire_writer_lock(repo, job_id="WK14-META", owner="test", owner_pid=os.getpid())
    try:
        owner_doc = json.loads((Path(tok["lock_dir"]) / "owner.json").read_text(encoding="utf-8"))
        assert owner_doc["owner_pid"] == os.getpid()
        assert owner_doc["owner_boot_id"] == gdg._current_boot_id()
        assert isinstance(owner_doc["owner_proc_starttime_ticks"], int)
        assert isinstance(owner_doc["owner_proc_start_epoch"], float)
    finally:
        gdg.release_writer_lock(repo, tok)


def test_writer_lock_blocks_live_current_owner(tmp_path: Path):
    _, repo = _init_origin_and_clone(tmp_path)
    tok = gdg.acquire_writer_lock(repo, job_id="WK14-LIVE", owner="test", owner_pid=os.getpid())
    try:
        with pytest.raises(gdg.GitGuardError) as exc:
            gdg.acquire_writer_lock(repo, job_id="WK14-CHALLENGER", owner="test", owner_pid=os.getpid())
        assert exc.value.code == "GIT_LOCK_BUSY"
    finally:
        gdg.release_writer_lock(repo, tok)


def test_writer_lock_recovers_legacy_pid_reuse_started_after_lock(tmp_path: Path):
    """Reproduces exact container restart PID-90 reuse incident with legacy owner.json."""
    _, repo = _init_origin_and_clone(tmp_path)
    lock_dir = repo / ".git" / "universal-worker-queue" / gdg.LOCK_NAME
    lock_dir.mkdir(parents=True)
    live_info = gdg._proc_start_info(os.getpid())
    stale_created = float(live_info["proc_start_epoch"]) - 3600.0
    (lock_dir / "owner.json").write_text(
        json.dumps(
            {
                "job_id": "CONTROL-PLANE-AUTOCONVERGENCE",
                "owner": "worker-control-plane",
                "owner_pid": os.getpid(),
                "created_at_utc": "2026-12-17T00:52:53Z",
                "created_epoch": stale_created,
                "lock_dir": str(lock_dir),
            }
        ),
        encoding="utf-8",
    )
    tok = gdg.acquire_writer_lock(repo, job_id="WK14-RECOVER", owner="universal-worker", owner_pid=os.getpid())
    try:
        assert tok["stale_lock_recovered"]["recovery_reason"] == "OWNER_PID_REUSED_STARTED_AFTER_LOCK"
        assert Path(tok["stale_lock_recovered"]["preserved_at"]).is_dir()
    finally:
        gdg.release_writer_lock(repo, tok)


def test_writer_lock_recovers_when_boot_id_or_starttime_ticks_mismatch(tmp_path: Path):
    _, repo = _init_origin_and_clone(tmp_path)
    lock_dir = repo / ".git" / "universal-worker-queue" / gdg.LOCK_NAME
    lock_dir.mkdir(parents=True)
    (lock_dir / "owner.json").write_text(
        json.dumps(
            {
                "job_id": "OLD-BOOT-JOB",
                "owner": "worker-control-plane",
                "owner_pid": os.getpid(),
                "owner_boot_id": "00000000-0000-0000-0000-000000000000",
                "owner_proc_starttime_ticks": 1,
                "created_epoch": time.time(),
            }
        ),
        encoding="utf-8",
    )
    tok = gdg.acquire_writer_lock(repo, job_id="WK14-BOOT", owner="universal-worker", owner_pid=os.getpid())
    try:
        assert tok["stale_lock_recovered"]["recovery_reason"] == "OWNER_BOOT_ID_CHANGED"
    finally:
        gdg.release_writer_lock(repo, tok)

    # Starttime ticks mismatch under same boot_id
    lock_dir.mkdir(parents=True)
    (lock_dir / "owner.json").write_text(
        json.dumps(
            {
                "job_id": "OLD-TICKS-JOB",
                "owner": "worker-control-plane",
                "owner_pid": os.getpid(),
                "owner_boot_id": gdg._current_boot_id(),
                "owner_proc_starttime_ticks": 1,
                "created_epoch": time.time(),
            }
        ),
        encoding="utf-8",
    )
    tok2 = gdg.acquire_writer_lock(repo, job_id="WK14-TICKS", owner="universal-worker", owner_pid=os.getpid())
    try:
        assert tok2["stale_lock_recovered"]["recovery_reason"] == "OWNER_PID_REUSED_STARTTIME_MISMATCH"
    finally:
        gdg.release_writer_lock(repo, tok2)


def test_fast_forward_refresh_with_held_lock_advances_remote_ahead_and_fails_closed(tmp_path: Path):
    origin, clone = _init_origin_and_clone(tmp_path)
    pusher = tmp_path / "pusher"
    subprocess.run(["git", "clone", "-b", "Edarsahub_Desarrollo", str(origin), str(pusher)], check=True, capture_output=True)
    _git(pusher, "config", "user.name", "Test")
    _git(pusher, "config", "user.email", "test@edarsa.com.mx")
    (pusher / "new_file.txt").write_text("remote-ahead\n", encoding="utf-8")
    _git(pusher, "add", ".")
    _git(pusher, "commit", "-m", "remote ahead")
    _git(pusher, "push", "origin", "Edarsahub_Desarrollo")
    remote_sha = _git(pusher, "rev-parse", "HEAD")

    # Wrong/missing lock must fail closed
    with pytest.raises(gdg.GitGuardError) as exc:
        gdg.fast_forward_refresh_with_held_lock(clone, expected_remote=remote_sha, token={"job_id": "FAKE", "owner": "x", "lock_dir": str(clone / "missing")})
    assert exc.value.code == "GIT_LOCK_BUSY"

    # With held lock on clean checkout -> fast-forwards cleanly to SYNC
    tok = gdg.acquire_writer_lock(clone, job_id="WK14-FF", owner="universal-worker", owner_pid=os.getpid())
    try:
        state = gdg.fast_forward_refresh_with_held_lock(clone, expected_remote=remote_sha, token=tok)
        assert state["classification"] == "SYNC"
        assert state["local_head"] == remote_sha
        assert (clone / "new_file.txt").read_text(encoding="utf-8") == "remote-ahead\n"
    finally:
        gdg.release_writer_lock(clone, tok)


def test_publisher_enforces_active_file_reservations_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    qroot = tmp_path / ".git" / "universal-worker-queue"
    for sub in ("drafts", "pending", "processing", "done", "rejected", "results", "maintenance/file_reservations"):
        (qroot / sub).mkdir(parents=True, exist_ok=True)
    future_exp = (datetime.now(timezone.utc) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    res_doc = {
        "schema": "edarsahub.file-reservation.v1",
        "reservation_id": "RES-OTHER_DOMAIN-111122223333",
        "domain": "OTHER_DOMAIN",
        "status": "ACTIVE",
        "paths": ["backend/modules/demo_shared.py"],
        "created_at_utc": "2026-12-17T00:00:00Z",
        "expires_at_utc": future_exp,
    }
    (qroot / "maintenance" / "file_reservations" / "RES-OTHER_DOMAIN-111122223333.json").write_text(
        json.dumps(res_doc), encoding="utf-8"
    )

    monkeypatch.setattr(gcp, "STATE", qroot)
    monkeypatch.setattr(gcp, "DRAFTS", qroot / "drafts")
    monkeypatch.setattr(gcp, "PENDING", qroot / "pending")
    monkeypatch.setattr(gcp, "PROCESSING", qroot / "processing")
    monkeypatch.setattr(gcp, "DONE", qroot / "done")
    monkeypatch.setattr(gcp, "REJECTED", qroot / "rejected")
    monkeypatch.setattr(gcp, "RESULTS", qroot / "results")
    monkeypatch.setattr(gcp, "_submit_remote_exists", lambda *a, **k: False)
    monkeypatch.setattr("tools.mirror_sync.universal_job_bridge.validate_prepublish_contract", lambda tpl: [])
    monkeypatch.setattr("tools.mirror_sync.worker_requester_rbac.authorize_requester", lambda req: {"allowed": True})

    job_spec = {
        "schema": "edarsahub.worker-job.v2",
        "job_id": "WK14-RES-CONFLICT-TEST-1",
        "mode": "DEVELOPMENT_REPO_CHANGE",
        "target_repo": "rbalam/EDARSA_HUB",
        "target_branch": "Edarsahub_Desarrollo",
        "base_sha": "a" * 40,
        "production_allowed": False,
        "human_summary_language": "es",
        "objective": "Test reservation conflict enforcement",
        "requester": {"email": "ricardo@edarsa.com.mx", "source": "ANTIGRAVITY", "project": "EDARSAHUB", "chat": "TEST"},
        "scheduling": {"bounded_context": "MY_DOMAIN", "conflict_domains": ["GLOBAL_GIT_WRITER"]},
        "actions": [{"type": "write_file", "path": "backend/modules/demo_shared.py", "content": "x = 1\n"}],
        "checks": [{"type": "git_diff_check"}],
    }
    out = gcp.submit(job_spec)
    assert out["status"] == "FILE_RESERVATION_CONFLICT"
    assert out["production_touched"] is False
    assert out["conflicts"][0]["reservation_id"] == "RES-OTHER_DOMAIN-111122223333"
