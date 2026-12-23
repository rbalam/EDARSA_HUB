"""AAP-06D Integral Certification & Regression Suite:
Fail-closed effective Backend/MCP process identity, dependency closure safety,
autonomous recovery, RBAC, active-job, cooldown, disjoint dirty preservation,
and Production protection.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
for _p in (REPO_ROOT, BACKEND_ROOT, REPO_ROOT / "tools" / "mirror_sync"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from modules.worker_ingress import routes as ingress_routes
from tools.mirror_sync import worker_control_plane as wcp
from tools.mirror_sync import worker_runtime_fingerprint as wrf


def _make_fake_proc(
    proc_root: Path,
    *,
    pid: int,
    comm: str,
    starttime_ticks: int,
    cmdline: str,
    cwd: Path,
) -> dict:
    pdir = proc_root / str(pid)
    pdir.mkdir(parents=True, exist_ok=True)
    # 19 fields after ') ' before index 19 (starttime_ticks)
    padding = " ".join(["0"] * 19)
    (pdir / "stat").write_text(f"{pid} ({comm}) {padding} {starttime_ticks} 0\n", encoding="utf-8")
    raw_cmd = cmdline.encode("utf-8")
    (pdir / "cmdline").write_bytes(raw_cmd)
    cwd_link = pdir / "cwd"
    if cwd_link.exists() or cwd_link.is_symlink():
        cwd_link.unlink()
    cwd_link.symlink_to(cwd)
    return {
        "pid": pid,
        "proc_starttime_ticks": starttime_ticks,
        "cmdline_sha256": hashlib.sha256(raw_cmd).hexdigest(),
        "cwd": str(cwd.resolve()),
    }


def _init_mini_repo(tmp_path: Path) -> tuple[Path, Path, str]:
    remote = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-b", "Edarsahub_Desarrollo"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@edarsa.com.mx"], check=True)

    for rel, content in (
        ("backend/modules/worker_ingress/semantic_capabilities.py", "V = 1\n"),
        ("backend/modules/worker_mcp/server.py", "M = 1\n"),
        ("backend/server.py", "APP = 1\n"),
        ("backend/core/security.py", "SEC = 1\n"),
        ("tools/mirror_sync/universal_job_worker.sh", 'RUNTIME_GENERATION="v4-test"\n'),
        ("other_domain.py", "OTHER = 1\n"),
    ):
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", str(remote)], check=True)
    subprocess.run(["git", "-C", str(repo), "push", "-u", "origin", "Edarsahub_Desarrollo"], check=True, capture_output=True)
    head_sha = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    return repo, remote, head_sha


def _push_remote_change(tmp_path: Path, remote: Path, rel: str, content: str, tag: str) -> str:
    clone = tmp_path / f"upstream_{tag}"
    subprocess.run(["git", "clone", "-b", "Edarsahub_Desarrollo", str(remote), str(clone)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(clone), "config", "user.name", "Worker"], check=True)
    subprocess.run(["git", "-C", str(clone), "config", "user.email", "worker@edarsahub.local"], check=True)
    target = clone / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(clone), "add", rel], check=True)
    subprocess.run(["git", "-C", str(clone), "commit", "-m", f"update {rel}"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(clone), "push", "origin", "Edarsahub_Desarrollo"], check=True, capture_output=True)
    return subprocess.check_output(["git", "-C", str(clone), "rev-parse", "HEAD"], text=True).strip()


def _write_attestation(
    runtime_dir: Path,
    *,
    expected_tree: str,
    head_sha: str,
    backend_info: dict,
    mcp_info: dict,
    clean: bool = True,
) -> None:
    (runtime_dir / "active_mcp_backend_tree_sha").write_text(expected_tree + "\n", encoding="utf-8")
    (runtime_dir / "active_mcp_backend_runtime.json").write_text(
        json.dumps(
            {
                "schema": "edarsahub.mcp-backend-runtime-identity.v1",
                "expected_mcp_backend_tree_sha": expected_tree,
                "head_sha": head_sha,
                "recorded_at_utc": "2026-12-09T06:00:00Z",
                "workspace_clean_for_identity_paths": clean,
                "backend": {**backend_info, "service": "backend", "health_ok": True},
                "mcp": {**mcp_info, "service": "edarsahub-worker-mcp", "running": True},
                "production_touched": False,
            }
        ),
        encoding="utf-8",
    )


def test_01_fingerprint_fail_closed_on_unknown_unattested_and_stale_process_identity(tmp_path, monkeypatch):
    repo, _remote, head_sha = _init_mini_repo(tmp_path)
    runtime_dir = repo / ".git" / "universal-worker-queue" / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir()

    worker_tree = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD:tools/mirror_sync"], text=True).strip()
    (runtime_dir / "active_worker_code_tree_sha").write_text(worker_tree + "\n", encoding="utf-8")
    (runtime_dir / "generation").write_text("v4-test\n", encoding="utf-8")

    monkeypatch.setattr(wrf, "ROOT", repo)
    monkeypatch.setattr(wrf, "RUNTIME", runtime_dir)
    monkeypatch.setattr(wrf, "PROC_ROOT", fake_proc)
    monkeypatch.setattr(wrf, "WORKER_SCRIPT", repo / "tools" / "mirror_sync" / "universal_job_worker.sh")
    monkeypatch.setattr(wrf, "ACTIVE_WORKER_TREE", runtime_dir / "active_worker_code_tree_sha")
    monkeypatch.setattr(wrf, "ACTIVE_MCP_BACKEND_TREE", runtime_dir / "active_mcp_backend_tree_sha")
    monkeypatch.setattr(wrf, "ACTIVE_MCP_BACKEND_RUNTIME", runtime_dir / "active_mcp_backend_runtime.json")
    monkeypatch.setattr(wrf, "GENERATION_FILE", runtime_dir / "generation")
    monkeypatch.setattr(wrf, "_load_registered_capabilities", lambda: (("READ_ONLY_CANARY",), None))

    expected_sha = wrf._compute_mcp_backend_tree_identity()
    assert expected_sha and len(expected_sha) == 64

    # A. Git marker alone (NO live process attestation) MUST fail closed
    (runtime_dir / "active_mcp_backend_tree_sha").write_text(expected_sha + "\n", encoding="utf-8")
    unattested = wrf.build_mcp_runtime_convergence_report(loaded_capabilities=("READ_ONLY_CANARY",))
    assert unattested["mcp_backend_runtime_verified"] is False
    assert unattested["mcp_backend_tree_aligned"] is False
    assert unattested["overall_converged"] is False
    assert unattested["recommended_action"] == "RECOVER_MCP_BACKEND_RUNTIME"
    assert unattested["backend_autonomous_diagnosis"]["reason"] == "RUNTIME_ATTESTATION_MISSING"
    assert unattested["production_touched"] is False

    # B. Valid live process attestation -> overall_converged is True
    backend_info = _make_fake_proc(
        fake_proc, pid=4101, comm="uvicorn", starttime_ticks=5000, cmdline="uvicorn\x00server:app", cwd=repo / "backend"
    )
    mcp_info = _make_fake_proc(
        fake_proc, pid=4102, comm="python", starttime_ticks=5010, cmdline="python\x00worker_mcp.app:app", cwd=repo
    )
    _write_attestation(
        runtime_dir,
        expected_tree=expected_sha,
        head_sha=head_sha,
        backend_info=backend_info,
        mcp_info=mcp_info,
    )
    aligned = wrf.build_mcp_runtime_convergence_report(loaded_capabilities=("READ_ONLY_CANARY",))
    assert aligned["mcp_backend_runtime_verified"] is True
    assert aligned["mcp_backend_tree_aligned"] is True
    assert aligned["overall_converged"] is True
    assert aligned["recommended_action"] == "NONE"
    assert aligned["backend_autonomous_diagnosis"]["status"] == "ALIGNED"

    # C. Backend process starttime changes (PID reused / unattested restart) -> MUST fail closed
    _make_fake_proc(
        fake_proc, pid=4101, comm="uvicorn", starttime_ticks=9999, cmdline="uvicorn\x00server:app", cwd=repo / "backend"
    )
    stale_proc = wrf.build_mcp_runtime_convergence_report(loaded_capabilities=("READ_ONLY_CANARY",))
    assert stale_proc["mcp_backend_runtime_verified"] is False
    assert stale_proc["overall_converged"] is False
    assert stale_proc["backend_autonomous_diagnosis"]["reason"] == "BACKEND_PROCESS_STARTTIME_MISMATCH"

    # Restore backend, tamper MCP cmdline -> MUST fail closed
    _make_fake_proc(
        fake_proc, pid=4101, comm="uvicorn", starttime_ticks=5000, cmdline="uvicorn\x00server:app", cwd=repo / "backend"
    )
    _make_fake_proc(
        fake_proc, pid=4102, comm="python", starttime_ticks=5010, cmdline="python\x00other_service", cwd=repo
    )
    bad_cmd = wrf.build_mcp_runtime_convergence_report(loaded_capabilities=("READ_ONLY_CANARY",))
    assert bad_cmd["mcp_backend_runtime_verified"] is False
    assert bad_cmd["overall_converged"] is False
    assert bad_cmd["backend_autonomous_diagnosis"]["reason"] == "MCP_PROCESS_CMDLINE_MISMATCH"

    # Restore MCP, dirty an unauthorized dependency (backend/core/security.py) -> MUST fail closed
    _make_fake_proc(
        fake_proc, pid=4102, comm="python", starttime_ticks=5010, cmdline="python\x00worker_mcp.app:app", cwd=repo
    )
    (repo / "backend/core/security.py").write_text("SEC = 999\n", encoding="utf-8")
    dirty_dep = wrf.build_mcp_runtime_convergence_report(loaded_capabilities=("READ_ONLY_CANARY",))
    assert dirty_dep["mcp_backend_runtime_verified"] is False
    assert dirty_dep["overall_converged"] is False
    assert dirty_dep["backend_autonomous_diagnosis"]["status"] == "UNAUTHORIZED_LOCAL_DEPENDENCIES"
    assert "backend/core/security.py" in dirty_dep["backend_autonomous_diagnosis"]["unauthorized_local_dependencies"]
    assert dirty_dep["recommended_action"] == "RECONCILE_UNAUTHORIZED_LOCAL_DEPENDENCIES"
    (repo / "backend/core/security.py").write_text("SEC = 1\n", encoding="utf-8")

    # D. Unverifiable / unknown expected tree identity (None) -> MUST fail closed
    monkeypatch.setattr(wrf, "_compute_mcp_backend_tree_identity", lambda: None)
    unknown = wrf.build_mcp_runtime_convergence_report(loaded_capabilities=("READ_ONLY_CANARY",))
    assert unknown["mcp_backend_tree_aligned"] is False
    assert unknown["mcp_backend_runtime_verified"] is False
    assert unknown["overall_converged"] is False
    assert unknown["backend_autonomous_diagnosis"]["status"] == "UNVERIFIABLE_BACKEND_MCP_IDENTITY"

    # E. Legacy fingerprint dict omitting mcp_backend_* fields -> MUST fail closed
    monkeypatch.setattr(
        wrf,
        "build_runtime_fingerprint",
        lambda: {
            "schema": "edarsahub.worker-runtime-fingerprint.v1",
            "branch": "Edarsahub_Desarrollo",
            "development_sha": head_sha,
            "worker_code_tree_sha": worker_tree,
            "active_worker_code_tree_sha": worker_tree,
            "worker_code_tree_aligned": True,
            "expected_generation": "v4-test",
            "actual_generation": "v4-test",
            "generation_aligned": True,
            "required_capabilities": [],
            "production_touched": False,
        },
    )
    legacy = wrf.build_mcp_runtime_convergence_report(loaded_capabilities=("READ_ONLY_CANARY",))
    assert legacy["mcp_backend_tree_aligned"] is False
    assert legacy["mcp_backend_runtime_verified"] is False
    assert legacy["overall_converged"] is False


def _setup_control_plane_env(tmp_path: Path, monkeypatch):
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    monkeypatch.setattr(wcp, "ROOT", tmp_path)
    monkeypatch.setattr(wcp, "RUNTIME", runtime_dir)
    monkeypatch.setattr(wcp, "STATE", state_dir)
    monkeypatch.setattr(wcp, "AUDIT", state_dir / "audit.jsonl")
    monkeypatch.setattr(wcp, "AUTOCONVERGENCE_STATE", runtime_dir / "autoconvergence_state.json")
    monkeypatch.setattr(wcp, "ACTIVE_MCP_BACKEND_TREE", runtime_dir / "active_mcp_backend_tree_sha")
    monkeypatch.setattr(wcp, "ACTIVE_MCP_BACKEND_RUNTIME", runtime_dir / "active_mcp_backend_runtime.json")

    head_sha = "a" * 40
    worker_tree = "b" * 40
    (runtime_dir / "active_worker_code_tree_sha").write_text(worker_tree + "\n", encoding="utf-8")

    def fake_run(args, timeout=30, check=False):
        out = ""
        if args[:3] == ["git", "branch", "--show-current"]:
            out = "Edarsahub_Desarrollo\n"
        elif args[:2] == ["git", "rev-parse"] and args[2] == "HEAD:tools/mirror_sync":
            out = worker_tree + "\n"
        elif args[:2] == ["git", "rev-parse"]:
            out = head_sha + "\n"
        return SimpleNamespace(returncode=0, stdout=out)

    monkeypatch.setattr(wcp, "run", fake_run)
    return runtime_dir, head_sha, worker_tree


def test_02_unauthorized_local_dependencies_block_recovery_while_preserving_other_domains(tmp_path, monkeypatch):
    runtime_dir, head_sha, _worker_tree = _setup_control_plane_env(tmp_path, monkeypatch)
    expected_tree = "9" * 64
    (runtime_dir / "active_mcp_backend_tree_sha").write_text("0" * 64 + "\n", encoding="utf-8")

    proc_state = {
        "backend_pid": 5001,
        "backend_ticks": 100,
        "mcp_pid": 5002,
        "mcp_ticks": 105,
    }

    def fake_inspect(svc: str) -> dict:
        if svc == wcp.BACKEND_SERVICE:
            return {
                "service": svc,
                "pid": proc_state["backend_pid"],
                "alive": True,
                "proc_starttime_ticks": proc_state["backend_ticks"],
                "proc_start_epoch": 1700000000.0,
                "cmdline_sha256": "1" * 64,
                "cwd": str(tmp_path),
                "cwd_canonical": True,
                "error": None,
            }
        return {
            "service": svc,
            "pid": proc_state["mcp_pid"],
            "alive": True,
            "proc_starttime_ticks": proc_state["mcp_ticks"],
            "proc_start_epoch": 1700000000.0,
            "cmdline_sha256": "2" * 64,
            "cwd": str(tmp_path),
            "cwd_canonical": True,
            "error": None,
        }

    restarted: list[tuple[str, str]] = []

    def fake_restart(svc: str, reason: str) -> bool:
        restarted.append((svc, reason))
        if svc == wcp.BACKEND_SERVICE:
            proc_state["backend_pid"] += 10
            proc_state["backend_ticks"] += 500
        else:
            proc_state["mcp_pid"] += 10
            proc_state["mcp_ticks"] += 500
        return True

    monkeypatch.setattr(wcp, "_compute_mcp_backend_tree_identity", lambda: expected_tree)
    monkeypatch.setattr(wcp, "_inspect_live_service_process", fake_inspect)
    monkeypatch.setattr(wcp, "_probe_local_backend_health", lambda: True)
    monkeypatch.setattr(wcp, "_supervisor_service_running", lambda _svc: True)
    monkeypatch.setattr(wcp, "_restart_service", fake_restart)

    # A. Dirty tools/mirror_sync -> MUST BLOCK restart (no loading unauthorized local mirror_sync code!)
    for dirty_line, expected_path in (
        (" M tools/mirror_sync/worker_lifecycle_recovery.py", "tools/mirror_sync/worker_lifecycle_recovery.py"),
        (" M backend/core/security.py", "backend/core/security.py"),
        (" M backend/server.py", "backend/server.py"),
        (" M backend/modules/auth/repository.py", "backend/modules/auth/repository.py"),
        (" M backend/modules/worker_ingress/semantic_capabilities.py", "backend/modules/worker_ingress/semantic_capabilities.py"),
    ):
        restarted.clear()
        monkeypatch.setattr(wcp, "effective_git_status", lambda line=dirty_line: line)
        out = wcp.converge_runtime_permanently(ff={"ff": "ALREADY_ALIGNED"}, runtime={})
        assert out["mcp_backend_action"] == "DEFERRED_UNAUTHORIZED_LOCAL_DEPENDENCIES"
        assert out["mcp_backend_tree_aligned"] is False
        assert out["mcp_backend_runtime_verified"] is False
        assert out["overall_autoconverged"] is False
        assert expected_path in out["unauthorized_local_dependencies"]
        assert restarted == []
        assert out["production_touched"] is False

    # Direct recover_mcp_backend_runtime call with unauthorized deps MUST also fail closed
    rec_blocked = wcp.recover_mcp_backend_runtime(
        reason="DIRECT_CALL_TEST",
        expected_mcp_tree=expected_tree,
        head_sha=head_sha,
        dependency_paths_clean=False,
        unauthorized_dependencies=["tools/mirror_sync/worker_control_plane.py"],
    )
    assert rec_blocked["recovered"] is False
    assert rec_blocked["action"] == "BLOCKED_UNAUTHORIZED_LOCAL_DEPENDENCIES"
    assert restarted == []

    # B. Disjoint dirty file of another domain (catalogos) -> allowed, restarts & attests new live PIDs
    monkeypatch.setattr(wcp, "effective_git_status", lambda: " M backend/modules/catalogos/service.py")
    out_ok = wcp.converge_runtime_permanently(ff={"ff": "ALREADY_ALIGNED"}, runtime={})
    assert out_ok["mcp_backend_action"] == "RECOVERED_AUTO"
    assert out_ok["mcp_backend_tree_aligned"] is True
    assert out_ok["mcp_backend_runtime_verified"] is True
    assert out_ok["overall_autoconverged"] is True
    assert out_ok["unauthorized_local_dependencies"] == []
    assert [s for s, _ in restarted] == [wcp.BACKEND_SERVICE, wcp.MCP_SERVICE]
    att = json.loads((runtime_dir / "active_mcp_backend_runtime.json").read_text(encoding="utf-8"))
    assert att["backend"]["pid"] == proc_state["backend_pid"]
    assert att["mcp"]["pid"] == proc_state["mcp_pid"]
    assert att["expected_mcp_backend_tree_sha"] == expected_tree


def test_03_effective_process_baseline_post_restart_accreditation_and_unknown_identity(tmp_path, monkeypatch):
    runtime_dir, head_sha, _worker_tree = _setup_control_plane_env(tmp_path, monkeypatch)
    expected_tree = "7" * 64

    proc_state = {"backend_pid": 6101, "backend_ticks": 100, "mcp_pid": 6102, "mcp_ticks": 100, "start_epoch": 1700000050.0}

    def fake_inspect(svc: str) -> dict:
        if svc == wcp.BACKEND_SERVICE:
            return {
                "service": svc,
                "pid": proc_state["backend_pid"],
                "alive": True,
                "proc_starttime_ticks": proc_state["backend_ticks"],
                "proc_start_epoch": proc_state["start_epoch"],
                "cmdline_sha256": "3" * 64,
                "cwd": str(tmp_path),
                "cwd_canonical": True,
                "error": None,
            }
        return {
            "service": svc,
            "pid": proc_state["mcp_pid"],
            "alive": True,
            "proc_starttime_ticks": proc_state["mcp_ticks"],
            "proc_start_epoch": proc_state["start_epoch"],
            "cmdline_sha256": "4" * 64,
            "cwd": str(tmp_path),
            "cwd_canonical": True,
            "error": None,
        }

    restarted: list[str] = []
    monkeypatch.setattr(wcp, "effective_git_status", lambda: "")
    monkeypatch.setattr(wcp, "_inspect_live_service_process", fake_inspect)
    monkeypatch.setattr(wcp, "_probe_local_backend_health", lambda: True)
    monkeypatch.setattr(wcp, "_supervisor_service_running", lambda _svc: True)
    monkeypatch.setattr(wcp, "_compute_mcp_backend_tree_identity", lambda: None)

    # A. Unknown expected tree identity -> UNVERIFIABLE_IDENTITY, fail-closed, zero restarts
    out_unk = wcp.converge_runtime_permanently(ff={"ff": "ALREADY_ALIGNED"}, runtime={})
    assert out_unk["mcp_backend_action"] == "UNVERIFIABLE_IDENTITY"
    assert out_unk["mcp_backend_tree_aligned"] is False
    assert out_unk["overall_autoconverged"] is False

    # B. Missing attestation & process started BEFORE latest code change -> MUST NOT blindly baseline; MUST restart
    monkeypatch.setattr(wcp, "_compute_mcp_backend_tree_identity", lambda: expected_tree)
    monkeypatch.setattr(wcp, "_latest_identity_change_epoch", lambda: 1700000500.0)

    def fake_restart_advance(svc: str, _reason: str) -> bool:
        restarted.append(svc)
        if svc == wcp.BACKEND_SERVICE:
            proc_state["backend_pid"] += 1
            proc_state["backend_ticks"] += 200
        else:
            proc_state["mcp_pid"] += 1
            proc_state["mcp_ticks"] += 200
        return True

    monkeypatch.setattr(wcp, "_restart_service", fake_restart_advance)
    out_rec = wcp.converge_runtime_permanently(ff={"ff": "ALREADY_ALIGNED"}, runtime={})
    assert out_rec["mcp_backend_action"] == "RECOVERED_AUTO"
    assert out_rec["mcp_backend_runtime_verified"] is True
    assert restarted == [wcp.BACKEND_SERVICE, wcp.MCP_SERVICE]

    # C. Missing attestation & process started AFTER latest code change -> BASELINE_ATTESTED without restart
    restarted.clear()
    (runtime_dir / "active_mcp_backend_runtime.json").unlink()
    (runtime_dir / "autoconvergence_state.json").unlink(missing_ok=True)
    proc_state["start_epoch"] = 1700000900.0
    out_base = wcp.converge_runtime_permanently(ff={"ff": "ALREADY_ALIGNED"}, runtime={})
    assert out_base["mcp_backend_action"] == "BASELINE_ATTESTED"
    assert out_base["mcp_backend_runtime_verified"] is True
    assert out_base["overall_autoconverged"] is True
    assert restarted == []

    # D. Wedged process (PID + starttime did NOT advance on restart) -> recover_mcp_backend_runtime fails closed
    monkeypatch.setattr(wcp, "_restart_service", lambda _svc, _reason: True)
    wedged = wcp.recover_mcp_backend_runtime(
        reason="TEST_WEDGED_PID",
        expected_mcp_tree=expected_tree,
        head_sha=head_sha,
        dependency_paths_clean=True,
    )
    assert wedged["recovered"] is False
    assert wedged["action"] == "RESTART_INCOMPLETE"
    assert wedged["attestation_written"] is False


def test_04_unhealthy_recovery_respects_active_job_cooldown_and_production_guard(tmp_path, monkeypatch):
    runtime_dir, head_sha, _worker_tree = _setup_control_plane_env(tmp_path, monkeypatch)
    expected_tree = "8" * 64
    proc_state = {"backend_pid": 7101, "backend_ticks": 300, "mcp_pid": 7102, "mcp_ticks": 300}

    def fake_inspect(svc: str) -> dict:
        if svc == wcp.BACKEND_SERVICE:
            return {
                "service": svc,
                "pid": proc_state["backend_pid"],
                "alive": True,
                "proc_starttime_ticks": proc_state["backend_ticks"],
                "proc_start_epoch": 1700001000.0,
                "cmdline_sha256": "5" * 64,
                "cwd": str(tmp_path),
                "cwd_canonical": True,
                "error": None,
            }
        return {
            "service": svc,
            "pid": proc_state["mcp_pid"],
            "alive": True,
            "proc_starttime_ticks": proc_state["mcp_ticks"],
            "proc_start_epoch": 1700001000.0,
            "cmdline_sha256": "6" * 64,
            "cwd": str(tmp_path),
            "cwd_canonical": True,
            "error": None,
        }

    wcp._write_mcp_backend_runtime_attestation(
        expected_mcp_tree=expected_tree,
        head_sha=head_sha,
        backend_proc=fake_inspect(wcp.BACKEND_SERVICE),
        mcp_proc=fake_inspect(wcp.MCP_SERVICE),
        backend_healthy=True,
        mcp_running=True,
    )

    restarted: list[str] = []

    def fake_restart(svc: str, _reason: str) -> bool:
        restarted.append(svc)
        if svc == wcp.BACKEND_SERVICE:
            proc_state["backend_pid"] += 1
            proc_state["backend_ticks"] += 100
        else:
            proc_state["mcp_pid"] += 1
            proc_state["mcp_ticks"] += 100
        return True

    monkeypatch.setattr(wcp, "effective_git_status", lambda: "")
    monkeypatch.setattr(wcp, "_compute_mcp_backend_tree_identity", lambda: expected_tree)
    monkeypatch.setattr(wcp, "_inspect_live_service_process", fake_inspect)
    monkeypatch.setattr(wcp, "_supervisor_service_running", lambda _svc: True)
    monkeypatch.setattr(wcp, "_restart_service", fake_restart)

    # Active job MUST defer even when backend is unhealthy
    monkeypatch.setattr(wcp, "_probe_local_backend_health", lambda: False)
    monkeypatch.setattr(wcp, "active_execution_ownership", lambda *_a, **_kw: {"active": True})
    busy = wcp.converge_runtime_permanently(ff={"ff": "ALREADY_ALIGNED"}, runtime={"current_job_id": "JOB-BUSY-1"})
    assert busy["mcp_backend_action"] == "DEFERRED_ACTIVE_JOB"
    assert busy["overall_autoconverged"] is False
    assert restarted == []

    # Idle + unhealthy backend -> autonomous restart & re-attestation
    calls = {"n": 0}

    def fake_health() -> bool:
        calls["n"] += 1
        return calls["n"] >= 2

    monkeypatch.setattr(wcp, "_probe_local_backend_health", fake_health)
    rec = wcp.converge_runtime_permanently(ff={"ff": "ALREADY_ALIGNED"}, runtime={})
    assert rec["mcp_backend_action"] == "RECOVERED_UNHEALTHY_AUTO"
    assert rec["mcp_backend_runtime_verified"] is True
    assert rec["overall_autoconverged"] is True
    assert restarted == [wcp.BACKEND_SERVICE, wcp.MCP_SERVICE]

    # Immediate repeat failure inside cooldown -> COOLDOWN (zero restarts)
    restarted.clear()
    monkeypatch.setattr(wcp, "_probe_local_backend_health", lambda: False)
    cool = wcp.converge_runtime_permanently(ff={"ff": "ALREADY_ALIGNED"}, runtime={})
    assert cool["mcp_backend_action"] == "COOLDOWN"
    assert restarted == []

    # Production guard -> BLOCKED_PRODUCTION_ENV
    monkeypatch.setattr(wcp, "_is_production_env", lambda: True)
    prod = wcp.recover_mcp_backend_runtime(
        reason="PROD_GUARD_TEST",
        expected_mcp_tree=expected_tree,
        head_sha=head_sha,
        dependency_paths_clean=True,
    )
    assert prod["recovered"] is False
    assert prod["action"] == "BLOCKED_PRODUCTION_ENV"
    assert prod["production_touched"] is False
    assert restarted == []


def test_05_bounded_recovery_disjoint_dirty_worktree_and_rbac_preserved(tmp_path, monkeypatch):
    repo, remote, sha1 = _init_mini_repo(tmp_path)
    qroot = repo / ".git" / "universal-worker-queue"
    runtime_dir = qroot / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    sha2 = _push_remote_change(
        tmp_path,
        remote,
        "backend/modules/worker_ingress/semantic_capabilities.py",
        "V = 2\n",
        "r2",
    )
    subprocess.run(["git", "-C", str(repo), "fetch", "origin", "Edarsahub_Desarrollo"], check=True, capture_output=True)

    monkeypatch.setattr(wcp, "_is_production_env", lambda: False)
    monkeypatch.setattr(wcp, "ROOT", repo)
    monkeypatch.setattr(wcp, "STATE", qroot)
    monkeypatch.setattr(wcp, "RUNTIME", runtime_dir)
    monkeypatch.setattr(wcp, "AUDIT", qroot / "audit.jsonl")
    monkeypatch.setattr(wrf, "ROOT", repo)
    monkeypatch.setattr(wrf, "RUNTIME", runtime_dir)
    monkeypatch.setattr(wrf, "WORKER_SCRIPT", repo / "tools" / "mirror_sync" / "universal_job_worker.sh")
    monkeypatch.setattr(wrf, "ACTIVE_WORKER_TREE", runtime_dir / "active_worker_code_tree_sha")
    monkeypatch.setattr(wrf, "ACTIVE_MCP_BACKEND_TREE", runtime_dir / "active_mcp_backend_tree_sha")
    monkeypatch.setattr(wrf, "ACTIVE_MCP_BACKEND_RUNTIME", runtime_dir / "active_mcp_backend_runtime.json")
    monkeypatch.setattr(wrf, "GENERATION_FILE", runtime_dir / "generation")
    monkeypatch.setattr(wrf, "_load_registered_capabilities", lambda: (("READ_ONLY_CANARY",), None))

    # A. Overlapping dirty file -> MUST fail closed
    (repo / "backend/modules/worker_ingress/semantic_capabilities.py").write_text("V = 999\n", encoding="utf-8")
    blocked = wcp.execute_bounded_runtime_convergence_recovery(
        incident_id="INC-AAP06D-CONFLICT",
        requester_email="ricardo@edarsa.com.mx",
        repo_root=repo,
        state_root=qroot,
        dry_run=True,
    )
    assert blocked["status"] == "BLOCKED_HUMAN_REQUIRED"
    assert blocked["reason"] == "HUMAN_INTERVENTION_REQUIRED:GIT_TOPOLOGY_DIRTY_WORKTREE_SCOPE_CONFLICT"
    assert "backend/modules/worker_ingress/semantic_capabilities.py" in blocked["scope_conflicts"]
    assert blocked["production_touched"] is False

    # B. Disjoint dirty file -> fast-forwards cleanly preserving other_domain.py untouched
    (repo / "backend/modules/worker_ingress/semantic_capabilities.py").write_text("V = 1\n", encoding="utf-8")
    (repo / "other_domain.py").write_text("OTHER = 777\n", encoding="utf-8")
    dry = wcp.execute_bounded_runtime_convergence_recovery(
        incident_id="INC-AAP06D-DISJOINT-DRY",
        requester_email="ricardo@edarsa.com.mx",
        repo_root=repo,
        state_root=qroot,
        dry_run=True,
    )
    assert dry["status"] == "PREFLIGHT_READY"
    assert dry["git_recovery"]["status"] == "ELIGIBLE_DISJOINT_DIRTY_FAST_FORWARD"
    assert dry["git_recovery"]["dirty_paths_preserved"] == ["other_domain.py"]

    live = wcp.execute_bounded_runtime_convergence_recovery(
        incident_id="INC-AAP06D-DISJOINT-LIVE",
        requester_email="ricardo@edarsa.com.mx",
        repo_root=repo,
        state_root=qroot,
        dry_run=False,
    )
    assert live["git_recovery"]["recovered"] is True
    assert subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip() == sha2
    assert (repo / "backend/modules/worker_ingress/semantic_capabilities.py").read_text(encoding="utf-8") == "V = 2\n"
    assert (repo / "other_domain.py").read_text(encoding="utf-8") == "OTHER = 777\n"
    assert sha1 != sha2

    # C. RBAC scope guard on /internal/worker/runtime-convergence remains fail-closed
    def _deny(**_kw):
        raise ingress_routes.OAuthValidationError("INSUFFICIENT_SCOPE")

    monkeypatch.setattr(ingress_routes, "enforce_internal_jwt_mcp_scope", _deny)
    with pytest.raises(HTTPException) as exc_info:
        ingress_routes.read_worker_runtime_convergence(
            current_user={"id": "99", "email": "op@edarsa.com.mx", "role": "Operador"},
            authorization="Bearer denied",
        )
    assert exc_info.value.status_code == 403


def test_06_in_process_backend_pid_mismatch_and_non_canonical_cwd_fail_closed(tmp_path, monkeypatch):
    repo, _remote, head_sha = _init_mini_repo(tmp_path)
    runtime_dir = repo / ".git" / "universal-worker-queue" / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir()
    outside_dir = tmp_path / "stray_checkout"
    outside_dir.mkdir()

    monkeypatch.setattr(wrf, "ROOT", repo)
    monkeypatch.setattr(wrf, "RUNTIME", runtime_dir)
    monkeypatch.setattr(wrf, "PROC_ROOT", fake_proc)
    monkeypatch.setattr(wrf, "ACTIVE_MCP_BACKEND_TREE", runtime_dir / "active_mcp_backend_tree_sha")
    monkeypatch.setattr(wrf, "ACTIVE_MCP_BACKEND_RUNTIME", runtime_dir / "active_mcp_backend_runtime.json")

    expected_sha = wrf._compute_mcp_backend_tree_identity()
    assert expected_sha

    # A. Non-canonical cwd (process running outside repo ROOT) -> MUST fail closed
    b_bad_cwd = _make_fake_proc(
        fake_proc, pid=8101, comm="uvicorn", starttime_ticks=700, cmdline="uvicorn\x00server:app", cwd=outside_dir
    )
    m_ok = _make_fake_proc(
        fake_proc, pid=8102, comm="python", starttime_ticks=705, cmdline="python\x00worker_mcp.app:app", cwd=repo
    )
    _write_attestation(
        runtime_dir, expected_tree=expected_sha, head_sha=head_sha, backend_info=b_bad_cwd, mcp_info=m_ok
    )
    res_cwd = wrf.verify_live_mcp_backend_process_identity(expected_mcp_backend_tree_sha=expected_sha)
    assert res_cwd["verified"] is False
    assert res_cwd["reason"] == "BACKEND_PROCESS_CWD_NON_CANONICAL"

    # B. In-process PID mismatch (current executing process has backend cmdline but different PID) -> MUST fail closed
    b_ok = _make_fake_proc(
        fake_proc, pid=8101, comm="uvicorn", starttime_ticks=700, cmdline="uvicorn\x00server:app", cwd=repo / "backend"
    )
    _write_attestation(
        runtime_dir, expected_tree=expected_sha, head_sha=head_sha, backend_info=b_ok, mcp_info=m_ok
    )
    _make_fake_proc(
        fake_proc,
        pid=999999,
        comm="uvicorn",
        starttime_ticks=650,
        cmdline="uvicorn\x00server:app",
        cwd=repo / "backend",
    )
    monkeypatch.setattr(wrf.os, "getpid", lambda: 999999)
    res_self = wrf.verify_live_mcp_backend_process_identity(expected_mcp_backend_tree_sha=expected_sha)
    assert res_self["verified"] is False
    assert res_self["reason"] == "BACKEND_IN_PROCESS_PID_MISMATCH"


def test_07_toctou_dirty_dependency_injected_during_restart_blocks_attestation(tmp_path, monkeypatch):
    runtime_dir, head_sha, _worker_tree = _setup_control_plane_env(tmp_path, monkeypatch)
    expected_tree = "6" * 64
    proc_state = {"backend_pid": 8201, "backend_ticks": 100, "mcp_pid": 8202, "mcp_ticks": 100}

    def fake_inspect(svc: str) -> dict:
        is_be = svc == wcp.BACKEND_SERVICE
        return {
            "service": svc,
            "pid": proc_state["backend_pid"] if is_be else proc_state["mcp_pid"],
            "alive": True,
            "proc_starttime_ticks": proc_state["backend_ticks"] if is_be else proc_state["mcp_ticks"],
            "proc_start_epoch": 1700002000.0,
            "cmdline_sha256": ("a" if is_be else "b") * 64,
            "cwd": str(tmp_path),
            "cwd_canonical": True,
            "error": None,
        }

    def fake_restart(svc: str, _reason: str) -> bool:
        if svc == wcp.BACKEND_SERVICE:
            proc_state["backend_pid"] += 1
            proc_state["backend_ticks"] += 50
        else:
            proc_state["mcp_pid"] += 1
            proc_state["mcp_ticks"] += 50
        return True

    monkeypatch.setattr(wcp, "_inspect_live_service_process", fake_inspect)
    monkeypatch.setattr(wcp, "_restart_service", fake_restart)
    monkeypatch.setattr(wcp, "_probe_local_backend_health", lambda: True)
    monkeypatch.setattr(wcp, "_supervisor_service_running", lambda _svc: True)
    # Simulate unauthorized local dependency appearing right before attestation write
    monkeypatch.setattr(wcp, "effective_git_status", lambda: " M backend/core/rbac/middleware.py")

    rec = wcp.recover_mcp_backend_runtime(
        reason="TOCTOU_TEST",
        expected_mcp_tree=expected_tree,
        head_sha=head_sha,
        dependency_paths_clean=True,
    )
    assert rec["recovered"] is False
    assert rec["action"] == "BLOCKED_UNAUTHORIZED_LOCAL_DEPENDENCIES"
    assert rec["attestation_written"] is False
    assert "backend/core/rbac/middleware.py" in rec["unauthorized_local_dependencies"]
    assert not (runtime_dir / "active_mcp_backend_runtime.json").exists()


def test_08_unverifiable_git_status_fails_closed_everywhere(tmp_path, monkeypatch):
    # A. Fingerprint fails closed when dependency status cannot be verified
    monkeypatch.setattr(wrf, "_git", lambda *_a: (_ for _ in ()).throw(wrf.RuntimeFingerprintError("GIT_ERR")))
    v = wrf.verify_live_mcp_backend_process_identity(expected_mcp_backend_tree_sha="f" * 64)
    assert v["verified"] is False
    assert v["status"] == "UNAUTHORIZED_LOCAL_DEPENDENCIES"
    assert v["reason"] == "DEPENDENCY_STATUS_UNVERIFIABLE"

    # B. Control plane fails closed when effective_git_status raises
    _runtime_dir, _head_sha, _worker_tree = _setup_control_plane_env(tmp_path, monkeypatch)
    monkeypatch.setattr(wcp, "_compute_mcp_backend_tree_identity", lambda: "f" * 64)
    monkeypatch.setattr(wcp, "effective_git_status", lambda: (_ for _ in ()).throw(RuntimeError("STATUS_FAIL")))
    monkeypatch.setattr(wcp, "_inspect_live_service_process", lambda svc: {"service": svc, "alive": True, "pid": 1, "proc_starttime_ticks": 1, "cmdline_sha256": "a" * 64, "cwd": str(tmp_path), "cwd_canonical": True})
    monkeypatch.setattr(wcp, "_probe_local_backend_health", lambda: True)
    monkeypatch.setattr(wcp, "_supervisor_service_running", lambda _svc: True)
    restarted: list[str] = []
    monkeypatch.setattr(wcp, "_restart_service", lambda svc, _r: (restarted.append(svc), True)[1])

    out = wcp.converge_runtime_permanently(ff={"ff": "ALREADY_ALIGNED"}, runtime={})
    assert out["mcp_backend_action"] == "DEFERRED_UNAUTHORIZED_LOCAL_DEPENDENCIES"
    assert out["mcp_backend_tree_aligned"] is False
    assert out["overall_autoconverged"] is False
    assert restarted == []
