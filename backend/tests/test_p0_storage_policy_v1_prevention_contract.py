"""P0 M3: Contrato de fortalecimiento preventivo de AGENT_STORAGE_POLICY_V1.

Verifica que la prevención automática reutiliza exclusivamente los mecanismos existentes
(agent_guard_telemetry.py + worker_control_plane.py), mantiene los umbrales canónicos
(80% warning, 85% recuperación preventiva, 90% bloqueo, 2% histéresis), limpia únicamente
cachés efímeras autorizadas, logs rotados cerrados, temporales abandonados de publishers y
registros huérfanos de worktrees inexistentes, y protege estrictamente archivos activos,
evidencias, backups, credenciales, Git y worktrees compartidos.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.mirror_sync import agent_guard_telemetry as ag_tel
from tools.mirror_sync import worker_repair_auto_loop as repair_loop


def _build_full_storage_sandbox(tmp_path: Path):
    repo = tmp_path / "repo"
    qroot = repo / ".git" / "universal-worker-queue"
    wt_active = repo / ".git" / "agent-worktrees" / "shared-active-wt"
    wt_regs = repo / ".git" / "agent-guard" / "state" / "worktrees"
    backups = repo / ".git" / "agent-guard" / "backups"
    troot = tmp_path / "tmp"
    lroot = tmp_path / "supervisor_logs"

    for d in (
        repo / "backend" / "core",
        repo / "frontend" / "src",
        repo / "frontend" / "node_modules" / ".cache" / "default-development",
        repo / "frontend" / "node_modules" / ".cache" / "babel-loader",
        repo / ".ruff_cache" / "0.17.7",
        repo / ".pytest_cache" / "v",
        qroot / "published",
        qroot / "results",
        wt_active,
        wt_regs,
        backups,
        troot / "edarsahub-worker-result-publish-stale99",
        troot / "edarsahub-worker-health-publish-fresh99",
        troot / "keep-unrelated",
        lroot,
    ):
        d.mkdir(parents=True, exist_ok=True)

    # Protected operational assets
    (repo / "backend" / "core" / "service.py").write_text("# protected\n", encoding="utf-8")
    (repo / "frontend" / "src" / "App.js").write_text("// protected\n", encoding="utf-8")
    (qroot / "published" / "CERT-001.json").write_text('{"ok": true}\n', encoding="utf-8")
    (qroot / "results" / "CERT-001.json").write_text('{"status": "CERTIFIED"}\n', encoding="utf-8")
    (wt_active / "wip.txt").write_text("shared worktree\n", encoding="utf-8")
    (backups / "important.patch").write_text("backup\n", encoding="utf-8")
    (troot / "keep-unrelated" / "user.txt").write_text("keep\n", encoding="utf-8")

    old_ts = time.time() - 7200
    very_old_ts = time.time() - 172800

    # Allowlisted idle ephemeral caches
    for rel, size in (
        ("frontend/node_modules/.cache/default-development/6.pack", 8192),
        ("frontend/node_modules/.cache/babel-loader/chunk.json", 4096),
        (".ruff_cache/0.17.7/cache.bin", 2048),
        (".pytest_cache/v/lastfailed", 1024),
    ):
        fp = repo / rel
        fp.write_bytes(b"a" * size)
        os.utime(fp, (old_ts, old_ts))
        os.utime(fp.parent, (old_ts, old_ts))
        os.utime(repo / rel.split("/")[0], (old_ts, old_ts))
    os.utime(repo / "frontend/node_modules/.cache/default-development", (old_ts, old_ts))
    os.utime(repo / "frontend/node_modules/.cache/babel-loader", (old_ts, old_ts))

    # Stale vs fresh publisher temp dirs
    stale_tmp = troot / "edarsahub-worker-result-publish-stale99" / "pack.bin"
    stale_tmp.write_bytes(b"t" * 4096)
    os.utime(stale_tmp, (old_ts, old_ts))
    os.utime(stale_tmp.parent, (old_ts, old_ts))

    fresh_tmp = troot / "edarsahub-worker-health-publish-fresh99" / "pack.bin"
    fresh_tmp.write_bytes(b"f" * 512)

    # Supervisor logs: active .out.log MUST be preserved; old rotated .out.log.1/.2 cleaned; recent .out.log.3 skipped
    active_log = lroot / "edarsahub-worker-control-plane.out.log"
    active_log.write_bytes(b"L" * 2048)
    os.utime(active_log, (old_ts, old_ts))

    rotated_old_1 = lroot / "edarsahub-worker-control-plane.out.log.1"
    rotated_old_1.write_bytes(b"R" * 4096)
    os.utime(rotated_old_1, (old_ts, old_ts))

    rotated_old_err = lroot / "backend.err.log.2"
    rotated_old_err.write_bytes(b"E" * 2048)
    os.utime(rotated_old_err, (old_ts, old_ts))

    rotated_recent = lroot / "edarsahub-universal-worker.out.log.1"
    rotated_recent.write_bytes(b"N" * 1024)

    # Worktree registration metadata: one orphaned (target missing, >24h), one existing (MUST stay), one recent orphaned (MUST stay)
    orphan_reg = wt_regs / "dead0001.json"
    orphan_reg.write_text(json.dumps({"worktree": str(tmp_path / "does-not-exist-wt")}), encoding="utf-8")
    os.utime(orphan_reg, (very_old_ts, very_old_ts))

    active_reg = wt_regs / "live0001.json"
    active_reg.write_text(json.dumps({"worktree": str(wt_active)}), encoding="utf-8")
    os.utime(active_reg, (very_old_ts, very_old_ts))

    recent_orphan_reg = wt_regs / "recent0001.json"
    recent_orphan_reg.write_text(json.dumps({"worktree": str(tmp_path / "also-missing")}), encoding="utf-8")

    return repo, qroot, wt_active, backups, troot, lroot


def test_canonical_thresholds_preserved():
    assert ag_tel.STORAGE_WARN_PERCENT == 80.0
    assert ag_tel.STORAGE_PREVENTIVE_CLEANUP_PERCENT == 85.0
    assert ag_tel.STORAGE_BLOCK_PERCENT == 90.0
    assert ag_tel.STORAGE_HYSTERESIS_CLEAR_DELTA == 2.0


def test_inspect_storage_helper_works_without_explicit_snapshot(tmp_path, monkeypatch):
    """Regresión: storage_snapshot=None debe usar _inspect_storage/_disk_storage_snapshot sin NameError."""
    repo, qroot, _wt, _bk, troot, lroot = _build_full_storage_sandbox(tmp_path)
    monkeypatch.setattr(
        ag_tel,
        "_disk_storage_snapshot",
        lambda _root: {
            "path": str(repo),
            "used_percent": 73.2,
            "bucket_percent": 73,
            "total_gib": 9.75,
            "used_gib": 7.14,
            "available_gib": 2.61,
            "warn_threshold_percent": 80.0,
            "block_threshold_percent": 90.0,
            "hysteresis_clear_delta_percent": 2.0,
        },
    )
    res = ag_tel.enforce_storage_policy_ephemeral_hygiene(
        repo_root=repo,
        state_root=qroot,
        storage_snapshot=None,
        tmp_root=troot,
        log_root=lroot,
    )
    assert res["policy_code"] == "AGENT_STORAGE_POLICY_V1"
    assert res["action"] == "NOOP_BELOW_TRIGGER"
    assert res["before_percent"] == 73.2
    assert res["before_status"] == "OK"
    assert res["production_touched"] is False


def test_preventive_cleanup_covers_caches_rotated_logs_tmp_and_orphaned_regs_safely(tmp_path):
    repo, qroot, wt_active, backups, troot, lroot = _build_full_storage_sandbox(tmp_path)

    res = ag_tel.enforce_storage_policy_ephemeral_hygiene(
        repo_root=repo,
        state_root=qroot,
        storage_snapshot={"used_percent": 86.5},
        tmp_root=troot,
        log_root=lroot,
    )
    assert res["policy_code"] == "AGENT_STORAGE_POLICY_V1"
    assert res["action"] == "CLEANED_EPHEMERAL_CACHES"
    assert res["production_touched"] is False
    scopes = {item["scope"] for item in res["cleaned_targets"]}
    assert scopes == {
        "REPO_EPHEMERAL_CACHE",
        "TMP_STALE_PUBLISHER_DIR",
        "ROTATED_SUPERVISOR_LOG_BACKUP",
        "ORPHANED_WORKTREE_REGISTRATIONS",
    }

    # Allowlisted ephemeral caches cleaned
    assert not (repo / "frontend/node_modules/.cache/default-development").exists()
    assert not (repo / "frontend/node_modules/.cache/babel-loader").exists()
    assert not (repo / ".ruff_cache").exists()
    assert not (repo / ".pytest_cache").exists()

    # Stale tmp cleaned; fresh & unrelated preserved
    assert not (troot / "edarsahub-worker-result-publish-stale99").exists()
    assert (troot / "edarsahub-worker-health-publish-fresh99").is_dir()
    assert (troot / "keep-unrelated/user.txt").is_file()

    # Rotated closed logs cleaned; active .out.log and recent rotated backup preserved
    assert not (lroot / "edarsahub-worker-control-plane.out.log.1").exists()
    assert not (lroot / "backend.err.log.2").exists()
    assert (lroot / "edarsahub-worker-control-plane.out.log").is_file()
    assert (lroot / "edarsahub-universal-worker.out.log.1").is_file()

    # Orphaned worktree registration (>24h, missing target) pruned; existing & recent preserved
    wt_regs = repo / ".git/agent-guard/state/worktrees"
    assert not (wt_regs / "dead0001.json").exists()
    assert (wt_regs / "live0001.json").is_file()
    assert (wt_regs / "recent0001.json").is_file()

    # Protected operational assets 100% preserved
    assert (repo / "backend/core/service.py").is_file()
    assert (repo / "frontend/src/App.js").is_file()
    assert (qroot / "published/CERT-001.json").is_file()
    assert (qroot / "results/CERT-001.json").is_file()
    assert (wt_active / "wip.txt").is_file()
    assert (backups / "important.patch").is_file()


def test_symlinks_rejected_fail_closed_in_logs_and_registrations(tmp_path):
    repo, qroot, _wt, _bk, troot, lroot = _build_full_storage_sandbox(tmp_path)
    outside = tmp_path / "protected_outside.txt"
    outside.write_text("DO_NOT_DELETE\n", encoding="utf-8")

    sym_log = lroot / "sym.out.log.9"
    sym_log.symlink_to(outside)

    sym_reg = repo / ".git/agent-guard/state/worktrees/symreg.json"
    sym_reg.symlink_to(outside)

    ag_tel.enforce_storage_policy_ephemeral_hygiene(
        repo_root=repo,
        state_root=qroot,
        storage_snapshot={"used_percent": 91.0},
        tmp_root=troot,
        log_root=lroot,
    )
    assert outside.is_file()
    assert sym_log.is_symlink()
    assert sym_reg.is_symlink()


def test_knowledge_loop_and_control_plane_wiring_registered():
    lesson_ids = {item["lesson_id"] for item in repair_loop.CANONICAL_KNOWLEDGE_LESSONS}
    assert "LESSON-P0-STORAGE-NVME0N6-SHARED-VOLUME-PREVENTION" in lesson_ids

    lessons_md = (
        REPO_ROOT / "docs/agent-governance/lessons/ARCHITECTURAL_FAILURES_AND_LESSONS.md"
    ).read_text(encoding="utf-8")
    assert "AGENT_STORAGE_POLICY_V1" in lessons_md
    assert "/dev/nvme0n6" in lessons_md

    cp_src = (REPO_ROOT / "tools/mirror_sync/worker_control_plane.py").read_text(encoding="utf-8")
    assert "enforce_storage_policy_ephemeral_hygiene" in cp_src
    assert "STORAGE_POLICY_EPHEMERAL_HYGIENE_APPLIED" in cp_src
