"""M9: Contrato de reutilización de AGENT_STORAGE_POLICY_V1 para prevención de saturación,
gestión segura de cachés efímeras y protección estricta de código, evidencias y worktrees activos.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.mirror_sync import agent_guard_telemetry as ag_tel


def _build_isolated_workspace(tmp_path: Path):
    repo = tmp_path / "repo"
    qroot = repo / ".git" / "universal-worker-queue"
    wt = repo / ".git" / "agent-worktrees" / "active-wt"
    troot = tmp_path / "tmp"
    for d in (
        repo / "backend" / "core",
        repo / "frontend" / "src",
        repo / "frontend" / "node_modules" / ".cache" / "default-development",
        repo / "frontend" / "node_modules" / ".cache" / "babel-loader",
        qroot / "published",
        qroot / "maintenance" / "handoffs",
        wt,
        troot / "edarsahub-worker-result-publish-stale1",
        troot / "edarsahub-worker-health-publish-fresh1",
        troot / "unrelated-user-dir",
    ):
        d.mkdir(parents=True, exist_ok=True)

    # Operational code, evidence, and active worktree files that MUST NEVER be deleted
    (repo / "backend" / "core" / "app.py").write_text("# canonical\n", encoding="utf-8")
    (repo / "frontend" / "src" / "index.js").write_text("// canonical\n", encoding="utf-8")
    (qroot / "published" / "EVIDENCE.json").write_text("certification=CERTIFIED\n", encoding="utf-8")
    (wt / "dirty.txt").write_text("active worktree change\n", encoding="utf-8")
    (troot / "unrelated-user-dir" / "keep.txt").write_text("keep\n", encoding="utf-8")

    # Ephemeral caches
    old_ts = time.time() - 3600
    dev_file = repo / "frontend" / "node_modules" / ".cache" / "default-development" / "0.pack"
    dev_file.write_bytes(b"x" * 4096)
    os.utime(dev_file, (old_ts, old_ts))
    os.utime(dev_file.parent, (old_ts, old_ts))

    babel_file = repo / "frontend" / "node_modules" / ".cache" / "babel-loader" / "a.json"
    babel_file.write_bytes(b"y" * 2048)
    os.utime(babel_file, (old_ts, old_ts))
    os.utime(babel_file.parent, (old_ts, old_ts))

    stale_tmp_file = troot / "edarsahub-worker-result-publish-stale1" / "pack"
    stale_tmp_file.write_bytes(b"z" * 1024)
    os.utime(stale_tmp_file, (old_ts, old_ts))
    os.utime(stale_tmp_file.parent, (old_ts, old_ts))

    fresh_tmp_file = troot / "edarsahub-worker-health-publish-fresh1" / "pack"
    fresh_tmp_file.write_bytes(b"w" * 512)
    return repo, qroot, wt, troot


def test_storage_hygiene_noop_below_trigger(tmp_path):
    repo, qroot, wt, troot = _build_isolated_workspace(tmp_path)
    res = ag_tel.enforce_storage_policy_ephemeral_hygiene(
        repo_root=repo,
        state_root=qroot,
        storage_snapshot={"used_percent": 75.0},
        tmp_root=troot,
    )
    assert res["policy_code"] == "AGENT_STORAGE_POLICY_V1"
    assert res["action"] == "NOOP_BELOW_TRIGGER"
    assert res["reclaimed_bytes"] == 0
    assert res["production_touched"] is False
    assert (repo / "frontend/node_modules/.cache/default-development/0.pack").is_file()


def test_storage_hygiene_cleans_idle_ephemeral_caches_and_protects_operational_assets(tmp_path):
    repo, qroot, wt, troot = _build_isolated_workspace(tmp_path)
    res = ag_tel.enforce_storage_policy_ephemeral_hygiene(
        repo_root=repo,
        state_root=qroot,
        storage_snapshot={"used_percent": 87.5},
        tmp_root=troot,
    )
    assert res["policy_code"] == "AGENT_STORAGE_POLICY_V1"
    assert res["action"] == "CLEANED_EPHEMERAL_CACHES"
    assert res["reclaimed_bytes"] >= 4096 + 2048 + 1024
    assert res["production_touched"] is False

    # Allowlisted idle ephemeral caches cleaned
    assert not (repo / "frontend/node_modules/.cache/default-development").exists()
    assert not (repo / "frontend/node_modules/.cache/babel-loader").exists()
    assert not (troot / "edarsahub-worker-result-publish-stale1").exists()

    # Recent publisher temp dir & unrelated tmp dir preserved
    assert (troot / "edarsahub-worker-health-publish-fresh1").is_dir()
    assert (troot / "unrelated-user-dir/keep.txt").is_file()

    # Protected operational code, evidences, and active worktrees 100% preserved
    assert (repo / "backend/core/app.py").is_file()
    assert (repo / "frontend/src/index.js").is_file()
    assert (qroot / "published/EVIDENCE.json").is_file()
    assert (wt / "dirty.txt").is_file()


def test_storage_hygiene_respects_active_compile_cooldown_and_rejects_symlinks(tmp_path):
    repo, qroot, _wt, troot = _build_isolated_workspace(tmp_path)
    # Mark babel-loader as actively compiling right now
    now = time.time()
    babel_file = repo / "frontend/node_modules/.cache/babel-loader/a.json"
    os.utime(babel_file, (now, now))
    os.utime(babel_file.parent, (now, now))

    # Replace default-development with a symlink pointing outside -> MUST be refused fail-closed
    outside = tmp_path / "outside_protected"
    outside.mkdir()
    (outside / "important.txt").write_text("do not delete\n", encoding="utf-8")
    dev_dir = repo / "frontend/node_modules/.cache/default-development"
    for child in dev_dir.iterdir():
        child.unlink()
    dev_dir.rmdir()
    dev_dir.symlink_to(outside)

    res = ag_tel.enforce_storage_policy_ephemeral_hygiene(
        repo_root=repo,
        state_root=qroot,
        storage_snapshot={"used_percent": 86.0},
        tmp_root=troot,
        now_epoch=now,
    )
    assert res["production_touched"] is False
    # Active compile cache was skipped, NOT deleted
    assert babel_file.is_file()
    assert any(s["reason"] == "ACTIVE_COMPILE_COOLDOWN" for s in res["skipped_targets"])
    # Symlink target outside repo was NEVER touched
    assert (outside / "important.txt").is_file()


def test_control_plane_reuses_agent_storage_policy_v1_hygiene():
    cp_src = (REPO_ROOT / "tools/mirror_sync/worker_control_plane.py").read_text(encoding="utf-8")
    assert "enforce_storage_policy_ephemeral_hygiene" in cp_src
    assert '"storage_policy_hygiene": storage_policy_hygiene' in cp_src
