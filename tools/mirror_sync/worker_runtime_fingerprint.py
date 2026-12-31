"""Canonical runtime fingerprint for the EDARSAHUB Universal Worker.

This module is read-only. It computes identity and capability evidence from
the local Preview repository and runtime markers. It never mutates Git,
restarts services, touches databases, or touches Production.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

ROOT = Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
RUNTIME = ROOT / ".git" / "universal-worker-queue" / "runtime"
PROC_ROOT = Path("/proc")
DEV_BRANCH = "Edarsahub_Desarrollo"
WORKER_TREE_SPEC = "HEAD:tools/mirror_sync"
WORKER_SCRIPT = ROOT / "tools" / "mirror_sync" / "universal_job_worker.sh"
ACTIVE_WORKER_TREE = RUNTIME / "active_worker_code_tree_sha"
ACTIVE_MCP_BACKEND_TREE = RUNTIME / "active_mcp_backend_tree_sha"
ACTIVE_MCP_BACKEND_RUNTIME = RUNTIME / "active_mcp_backend_runtime.json"
# Preview loads these application modules in the backend process.
# The controller and the read-only report must fingerprint the same sources.
MCP_BACKEND_IDENTITY_PATHS = (
    "backend/modules/comercial_v2/periodos_routes.py",
    "backend/modules/comercial_v2/repository_readonly.py",
    "backend/modules/comercial_analytics/repository_operational.py",
    "backend/modules/comercial_analytics/operational_service.py",
    "backend/modules/inteligencia_comercial/routes.py",
    "backend/modules/worker_ingress",
    "backend/modules/worker_mcp",
    "tools/mirror_sync",
)
MCP_BACKEND_RUNTIME_DEPENDENCY_PATHS = MCP_BACKEND_IDENTITY_PATHS + (
    "backend/server.py",
    "backend/core",
    "backend/modules/auth/repository.py",
    "backend/modules/qa_stress/isolated_load_executor.py",
    "backend/modules/worker_console",
)
GENERATION_FILE = RUNTIME / "generation"
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_GENERATION_RE = re.compile(r'^RUNTIME_GENERATION="([^"]+)"', re.MULTILINE)

REQUIRED_CAPABILITIES = (
    "canonical_git_guard_refresh",
    "runtime_code_tree_identity",
    "runtime_generation_identity",
    "worker_heartbeat",
    "startup_selfheal",
    "wake_proof",
    "production_fail_closed",
)


class RuntimeFingerprintError(RuntimeError):
    pass


def _git(*args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=str(ROOT),
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    if completed.returncode != 0:
        raise RuntimeFingerprintError("RUNTIME_FINGERPRINT_GIT_FAILED")
    return completed.stdout.strip()


def _read(path: Path) -> str | None:
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


def expected_generation() -> str | None:
    source = _read(WORKER_SCRIPT)
    if not source:
        return None
    match = _GENERATION_RE.search(source)
    return match.group(1) if match else None


def _compute_mcp_backend_tree_identity() -> str | None:
    components: list[str] = []
    for rel in MCP_BACKEND_IDENTITY_PATHS:
        try:
            sha = _git("rev-parse", f"HEAD:{rel}").lower()
        except RuntimeFingerprintError:
            return None
        if not _SHA_RE.fullmatch(sha):
            return None
        components.append(f"{rel}={sha}")
    return hashlib.sha256(("\n".join(components) + "\n").encode("utf-8")).hexdigest()


def _inspect_proc_identity(pid: int) -> dict[str, Any]:
    """Read-only kernel procfs inspection of a live process identity."""
    if not isinstance(pid, int) or pid <= 0:
        return {"alive": False, "pid": pid, "error": "INVALID_PID"}
    proc_dir = PROC_ROOT / str(pid)
    try:
        stat_raw = (proc_dir / "stat").read_text(encoding="utf-8", errors="replace")
        rparen = stat_raw.rfind(")")
        if rparen < 0:
            return {"alive": False, "pid": pid, "error": "PROC_STAT_MALFORMED"}
        fields = stat_raw[rparen + 2 :].split()
        if len(fields) <= 19:
            return {"alive": False, "pid": pid, "error": "PROC_STAT_SHORT"}
        starttime_ticks = int(fields[19])
        cmdline_bytes = (proc_dir / "cmdline").read_bytes()
        if not cmdline_bytes:
            return {"alive": False, "pid": pid, "error": "PROC_CMDLINE_EMPTY"}
        cmdline_sha256 = hashlib.sha256(cmdline_bytes).hexdigest()
        cwd_resolved = (proc_dir / "cwd").resolve()
        root_resolved = ROOT.resolve()
        cwd_canonical = cwd_resolved == root_resolved or root_resolved in cwd_resolved.parents
    except (OSError, ValueError) as exc:
        return {"alive": False, "pid": pid, "error": f"PROC_UNREADABLE:{type(exc).__name__}"}

    return {
        "alive": True,
        "pid": pid,
        "proc_starttime_ticks": starttime_ticks,
        "cmdline_sha256": cmdline_sha256,
        "cwd": str(cwd_resolved),
        "cwd_canonical": cwd_canonical,
        "error": None,
    }


def _check_dependency_paths_clean() -> tuple[bool, list[str], str | None]:
    """Fail-closed read-only check that runtime dependency closure has no unauthorized local edits."""
    try:
        raw = _git("status", "--porcelain", "--untracked-files=all", "--", *MCP_BACKEND_RUNTIME_DEPENDENCY_PATHS)
    except RuntimeFingerprintError:
        return False, [], "DEPENDENCY_STATUS_UNVERIFIABLE"
    dirty: list[str] = []
    for line in raw.splitlines():
        cleaned = line.strip()
        if not cleaned:
            continue
        path_part = re.sub(r"^[MADRCU?!]{1,2}\s+", "", cleaned).strip()
        if " -> " in path_part:
            for seg in path_part.split(" -> "):
                if seg.strip():
                    dirty.append(seg.strip().strip('"'))
        elif path_part:
            dirty.append(path_part.strip('"'))
    if dirty:
        return False, sorted(set(dirty)), "UNAUTHORIZED_LOCAL_DEPENDENCIES_PRESENT"
    return True, [], None


def verify_live_mcp_backend_process_identity(
    *,
    expected_mcp_backend_tree_sha: str | None,
) -> dict[str, Any]:
    """Verify effective live Backend+MCP process identity (never trusting Git markers alone)."""
    expected = (expected_mcp_backend_tree_sha or "").strip().lower() or None
    if not expected or not _SHA256_RE.fullmatch(expected):
        return {
            "schema": "edarsahub.mcp-backend-process-verification.v1",
            "verified": False,
            "status": "UNVERIFIABLE_BACKEND_MCP_IDENTITY",
            "reason": "EXPECTED_TREE_SHA_UNAVAILABLE",
            "workspace_clean_for_identity_paths": False,
            "unauthorized_local_dependencies": [],
            "backend": None,
            "mcp": None,
            "production_touched": False,
        }

    deps_clean, dirty_deps, dep_err = _check_dependency_paths_clean()
    if not deps_clean:
        return {
            "schema": "edarsahub.mcp-backend-process-verification.v1",
            "verified": False,
            "status": "UNAUTHORIZED_LOCAL_DEPENDENCIES",
            "reason": dep_err or "UNAUTHORIZED_LOCAL_DEPENDENCIES_PRESENT",
            "workspace_clean_for_identity_paths": False,
            "unauthorized_local_dependencies": dirty_deps,
            "backend": None,
            "mcp": None,
            "production_touched": False,
        }

    raw_att = _read(ACTIVE_MCP_BACKEND_RUNTIME)
    if not raw_att:
        return {
            "schema": "edarsahub.mcp-backend-process-verification.v1",
            "verified": False,
            "status": "UNATTESTED_BACKEND_MCP_RUNTIME",
            "reason": "RUNTIME_ATTESTATION_MISSING",
            "workspace_clean_for_identity_paths": True,
            "unauthorized_local_dependencies": [],
            "backend": None,
            "mcp": None,
            "production_touched": False,
        }

    try:
        att = json.loads(raw_att)
    except ValueError:
        att = None
    if not isinstance(att, dict) or att.get("schema") != "edarsahub.mcp-backend-runtime-identity.v1":
        return {
            "schema": "edarsahub.mcp-backend-process-verification.v1",
            "verified": False,
            "status": "UNATTESTED_BACKEND_MCP_RUNTIME",
            "reason": "RUNTIME_ATTESTATION_INVALID_SCHEMA",
            "workspace_clean_for_identity_paths": True,
            "unauthorized_local_dependencies": [],
            "backend": None,
            "mcp": None,
            "production_touched": False,
        }

    att_tree = str(att.get("expected_mcp_backend_tree_sha") or "").strip().lower()
    if att_tree != expected:
        return {
            "schema": "edarsahub.mcp-backend-process-verification.v1",
            "verified": False,
            "status": "STALE_BACKEND_MCP_RUNTIME",
            "reason": "RUNTIME_ATTESTATION_TREE_MISMATCH",
            "workspace_clean_for_identity_paths": True,
            "unauthorized_local_dependencies": [],
            "backend": None,
            "mcp": None,
            "production_touched": False,
        }

    if att.get("workspace_clean_for_identity_paths") is not True:
        return {
            "schema": "edarsahub.mcp-backend-process-verification.v1",
            "verified": False,
            "status": "UNAUTHORIZED_LOCAL_DEPENDENCIES",
            "reason": "RUNTIME_ATTESTATION_DIRTY_WORKSPACE",
            "workspace_clean_for_identity_paths": False,
            "unauthorized_local_dependencies": [],
            "backend": None,
            "mcp": None,
            "production_touched": False,
        }

    verified_services: dict[str, Any] = {}
    for key, health_field in (("backend", "health_ok"), ("mcp", "running")):
        entry = att.get(key)
        if not isinstance(entry, dict):
            return {
                "schema": "edarsahub.mcp-backend-process-verification.v1",
                "verified": False,
                "status": "UNATTESTED_BACKEND_MCP_RUNTIME",
                "reason": f"{key.upper()}_ATTESTATION_ENTRY_MISSING",
                "workspace_clean_for_identity_paths": True,
                "unauthorized_local_dependencies": [],
                "backend": verified_services.get("backend"),
                "mcp": verified_services.get("mcp"),
                "production_touched": False,
            }
        pid = entry.get("pid")
        att_ticks = entry.get("proc_starttime_ticks")
        att_cmd = str(entry.get("cmdline_sha256") or "").strip().lower()
        if (
            not isinstance(pid, int)
            or pid <= 0
            or not isinstance(att_ticks, int)
            or att_ticks < 0
            or not _SHA256_RE.fullmatch(att_cmd)
            or entry.get(health_field) is not True
        ):
            return {
                "schema": "edarsahub.mcp-backend-process-verification.v1",
                "verified": False,
                "status": "UNATTESTED_BACKEND_MCP_RUNTIME",
                "reason": f"{key.upper()}_ATTESTATION_FIELDS_INVALID",
                "workspace_clean_for_identity_paths": True,
                "unauthorized_local_dependencies": [],
                "backend": verified_services.get("backend"),
                "mcp": verified_services.get("mcp"),
                "production_touched": False,
            }
        live = _inspect_proc_identity(pid)
        verified_services[key] = {
            "pid": pid,
            "attested_starttime_ticks": att_ticks,
            "live_starttime_ticks": live.get("proc_starttime_ticks"),
            "alive": bool(live.get("alive")),
            "cwd_canonical": bool(live.get("cwd_canonical")),
            "cmdline_match": live.get("cmdline_sha256") == att_cmd,
        }
        if not live.get("alive"):
            return {
                "schema": "edarsahub.mcp-backend-process-verification.v1",
                "verified": False,
                "status": "STALE_OR_MISMATCHED_BACKEND_MCP_PROCESS",
                "reason": f"{key.upper()}_PROCESS_NOT_RUNNING",
                "workspace_clean_for_identity_paths": True,
                "unauthorized_local_dependencies": [],
                "backend": verified_services.get("backend"),
                "mcp": verified_services.get("mcp"),
                "production_touched": False,
            }
        if live.get("proc_starttime_ticks") != att_ticks:
            return {
                "schema": "edarsahub.mcp-backend-process-verification.v1",
                "verified": False,
                "status": "STALE_OR_MISMATCHED_BACKEND_MCP_PROCESS",
                "reason": f"{key.upper()}_PROCESS_STARTTIME_MISMATCH",
                "workspace_clean_for_identity_paths": True,
                "unauthorized_local_dependencies": [],
                "backend": verified_services.get("backend"),
                "mcp": verified_services.get("mcp"),
                "production_touched": False,
            }
        if live.get("cmdline_sha256") != att_cmd:
            return {
                "schema": "edarsahub.mcp-backend-process-verification.v1",
                "verified": False,
                "status": "STALE_OR_MISMATCHED_BACKEND_MCP_PROCESS",
                "reason": f"{key.upper()}_PROCESS_CMDLINE_MISMATCH",
                "workspace_clean_for_identity_paths": True,
                "unauthorized_local_dependencies": [],
                "backend": verified_services.get("backend"),
                "mcp": verified_services.get("mcp"),
                "production_touched": False,
            }
        if live.get("cwd_canonical") is not True:
            return {
                "schema": "edarsahub.mcp-backend-process-verification.v1",
                "verified": False,
                "status": "STALE_OR_MISMATCHED_BACKEND_MCP_PROCESS",
                "reason": f"{key.upper()}_PROCESS_CWD_NON_CANONICAL",
                "workspace_clean_for_identity_paths": True,
                "unauthorized_local_dependencies": [],
                "backend": verified_services.get("backend"),
                "mcp": verified_services.get("mcp"),
                "production_touched": False,
            }

    # In-process check: if executing inside a backend server process, PID must match attested backend PID.
    self_proc = _inspect_proc_identity(os.getpid())
    attested_backend_cmd = str((att.get("backend") or {}).get("cmdline_sha256") or "").strip().lower()
    attested_backend_pid = (att.get("backend") or {}).get("pid")
    if (
        self_proc.get("alive")
        and attested_backend_cmd
        and self_proc.get("cmdline_sha256") == attested_backend_cmd
        and os.getpid() != attested_backend_pid
    ):
        return {
            "schema": "edarsahub.mcp-backend-process-verification.v1",
            "verified": False,
            "status": "STALE_OR_MISMATCHED_BACKEND_MCP_PROCESS",
            "reason": "BACKEND_IN_PROCESS_PID_MISMATCH",
            "workspace_clean_for_identity_paths": True,
            "unauthorized_local_dependencies": [],
            "backend": verified_services.get("backend"),
            "mcp": verified_services.get("mcp"),
            "production_touched": False,
        }

    return {
        "schema": "edarsahub.mcp-backend-process-verification.v1",
        "verified": True,
        "status": "VERIFIED_LIVE_PROCESS_IDENTITY",
        "reason": None,
        "workspace_clean_for_identity_paths": True,
        "unauthorized_local_dependencies": [],
        "backend": verified_services.get("backend"),
        "mcp": verified_services.get("mcp"),
        "production_touched": False,
    }


def diagnose_mcp_backend_runtime(
    *,
    expected_mcp_backend_tree_sha: str | None,
    active_mcp_backend_tree_sha: str | None,
    head_aligned: bool,
    process_identity: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fail-closed read-only autonomous diagnosis of Backend+MCP code-tree and process convergence."""
    expected = (expected_mcp_backend_tree_sha or "").strip().lower() or None
    active = (active_mcp_backend_tree_sha or "").strip().lower() or None
    proc_verified = bool(isinstance(process_identity, dict) and process_identity.get("verified") is True)
    proc_status = (
        str(process_identity.get("status") or "").strip()
        if isinstance(process_identity, dict)
        else "UNVERIFIABLE_BACKEND_MCP_PROCESS_IDENTITY"
    )
    proc_reason = (
        process_identity.get("reason")
        if isinstance(process_identity, dict)
        else "PROCESS_IDENTITY_NOT_PROVIDED"
    )
    unauthorized_deps = (
        list(process_identity.get("unauthorized_local_dependencies") or [])
        if isinstance(process_identity, dict)
        else []
    )

    if expected is None or not _SHA256_RE.fullmatch(expected):
        return {
            "status": "UNVERIFIABLE_BACKEND_MCP_IDENTITY",
            "reason": "EXPECTED_TREE_SHA_UNAVAILABLE",
            "expected_mcp_backend_tree_sha": None,
            "active_mcp_backend_tree_sha": active,
            "mcp_backend_tree_aligned": False,
            "mcp_backend_runtime_verified": False,
            "unauthorized_local_dependencies": unauthorized_deps,
            "requires_backend_mcp_recovery": True,
            "recommended_action": "RECOVER_MCP_BACKEND_RUNTIME",
            "production_touched": False,
        }

    tree_match = bool(active and _SHA256_RE.fullmatch(active) and active == expected)
    fully_aligned = bool(head_aligned and tree_match and proc_verified)

    if not head_aligned:
        status = "DEFERRED_HEAD_NOT_ALIGNED"
        reason = "HEAD_NOT_ALIGNED"
        requires_recovery = True
        recommended = "ALIGN_HEAD_FIRST"
    elif proc_status == "UNAUTHORIZED_LOCAL_DEPENDENCIES":
        status = "UNAUTHORIZED_LOCAL_DEPENDENCIES"
        reason = str(proc_reason or "UNAUTHORIZED_LOCAL_DEPENDENCIES_PRESENT")
        requires_recovery = True
        recommended = "RECONCILE_UNAUTHORIZED_LOCAL_DEPENDENCIES"
    elif not active or not _SHA256_RE.fullmatch(active):
        status = "BASELINE_NOT_RECORDED"
        reason = "ACTIVE_TREE_MARKER_MISSING"
        requires_recovery = True
        recommended = "RECOVER_MCP_BACKEND_RUNTIME"
    elif not tree_match:
        status = "STALE_BACKEND_MCP_RUNTIME"
        reason = "ACTIVE_TREE_SHA_MISMATCH"
        requires_recovery = True
        recommended = "RECOVER_MCP_BACKEND_RUNTIME"
    elif not proc_verified:
        status = proc_status or "UNVERIFIABLE_BACKEND_MCP_PROCESS_IDENTITY"
        reason = str(proc_reason or "PROCESS_IDENTITY_UNVERIFIED")
        requires_recovery = True
        recommended = "RECOVER_MCP_BACKEND_RUNTIME"
    else:
        status = "ALIGNED"
        reason = None
        requires_recovery = False
        recommended = "NONE"

    return {
        "status": status,
        "reason": reason,
        "expected_mcp_backend_tree_sha": expected,
        "active_mcp_backend_tree_sha": active,
        "mcp_backend_tree_aligned": fully_aligned,
        "mcp_backend_runtime_verified": proc_verified,
        "unauthorized_local_dependencies": unauthorized_deps,
        "requires_backend_mcp_recovery": requires_recovery,
        "recommended_action": recommended,
        "production_touched": False,
    }


def build_runtime_fingerprint() -> dict[str, Any]:
    branch = _git("branch", "--show-current")
    development_sha = _git("rev-parse", "HEAD").lower()
    worker_code_tree_sha = _git("rev-parse", WORKER_TREE_SPEC).lower()

    if branch != DEV_BRANCH:
        raise RuntimeFingerprintError("RUNTIME_FINGERPRINT_WRONG_BRANCH")
    if not _SHA_RE.fullmatch(development_sha):
        raise RuntimeFingerprintError("RUNTIME_FINGERPRINT_HEAD_INVALID")
    if not _SHA_RE.fullmatch(worker_code_tree_sha):
        raise RuntimeFingerprintError("RUNTIME_FINGERPRINT_WORKER_TREE_INVALID")

    active_worker_code_tree_sha = (_read(ACTIVE_WORKER_TREE) or "").lower() or None
    if active_worker_code_tree_sha and not _SHA_RE.fullmatch(active_worker_code_tree_sha):
        raise RuntimeFingerprintError("RUNTIME_FINGERPRINT_ACTIVE_TREE_INVALID")

    expected_mcp_backend_tree_sha = _compute_mcp_backend_tree_identity()
    active_mcp_backend_tree_sha = (_read(ACTIVE_MCP_BACKEND_TREE) or "").lower() or None
    if active_mcp_backend_tree_sha and not _SHA256_RE.fullmatch(active_mcp_backend_tree_sha):
        active_mcp_backend_tree_sha = None
    proc_identity = verify_live_mcp_backend_process_identity(
        expected_mcp_backend_tree_sha=expected_mcp_backend_tree_sha,
    )
    mcp_backend_runtime_verified = bool(proc_identity.get("verified") is True)
    mcp_backend_tree_aligned = bool(
        expected_mcp_backend_tree_sha
        and active_mcp_backend_tree_sha == expected_mcp_backend_tree_sha
        and mcp_backend_runtime_verified
    )

    expected = expected_generation()
    actual = _read(GENERATION_FILE)

    return {
        "schema": "edarsahub.worker-runtime-fingerprint.v1",
        "branch": branch,
        "development_sha": development_sha,
        "worker_code_tree_sha": worker_code_tree_sha,
        "active_worker_code_tree_sha": active_worker_code_tree_sha,
        "worker_code_tree_aligned": active_worker_code_tree_sha == worker_code_tree_sha,
        "mcp_backend_tree_sha": expected_mcp_backend_tree_sha,
        "active_mcp_backend_tree_sha": active_mcp_backend_tree_sha,
        "mcp_backend_runtime_verified": mcp_backend_runtime_verified,
        "mcp_backend_process_identity": proc_identity,
        "mcp_backend_tree_aligned": mcp_backend_tree_aligned,
        "expected_generation": expected,
        "actual_generation": actual,
        "generation_aligned": bool(expected and actual == expected),
        "required_capabilities": list(REQUIRED_CAPABILITIES),
        "production_touched": False,
    }


def diagnose_capability_failure(
    *,
    capability_code: str,
    registered_capabilities: tuple[str, ...] | list[str] | set[str],
    loaded_capabilities: tuple[str, ...] | list[str] | set[str],
    runtime_aligned: bool,
    error_code: str = "",
) -> dict[str, Any]:
    """Differentiate capability, runtime drift, contract, request, RBAC, context, and transient errors.

    Never misclassifies INVALID_ARGUMENT as stale runtime.
    """
    code = str(capability_code or "").strip().upper()
    err = str(error_code or "").strip().upper()
    reg = {str(c).strip().upper() for c in registered_capabilities if str(c).strip()}
    loaded = {str(c).strip().upper() for c in loaded_capabilities if str(c).strip()}

    if any(tok in err for tok in ("RBAC", "INSUFFICIENT_SCOPE", "FORBIDDEN", "UNAUTHORIZED", "ACCESS_DENIED")):
        classification = "RBAC_INSUFFICIENT"
        requires_runtime_recovery = False
    elif any(tok in err for tok in ("BOUNDED_CONTEXT", "CONTEXT_INVALID")):
        classification = "CONTEXT_INVALID"
        requires_runtime_recovery = False
    elif any(tok in err for tok in ("CONSTRAINTS_UNSUPPORTED", "MODE_MISMATCH", "SCHEMA", "CONTRACT")):
        classification = "CONTRACT_INCOMPATIBLE"
        requires_runtime_recovery = False
    elif any(tok in err for tok in ("INVALID_ARGUMENT", "INVALID_JOB_ID", "JOB_ID_INVALID", "OBJECTIVE_REQUIRED", "VALIDATION_ERROR")):
        classification = "INVALID_REQUEST"
        requires_runtime_recovery = False
    elif any(tok in err for tok in ("TIMEOUT", "CONNECTION", "LOCK_BUSY", "TEMPORARY", "TRANSIENT")):
        classification = "TRANSIENT_ERROR"
        requires_runtime_recovery = False
    elif code and code in reg and code not in loaded:
        classification = "CAPABILITY_NOT_LOADED_STALE_RUNTIME"
        requires_runtime_recovery = True
    elif code and code not in reg:
        classification = "CAPABILITY_UNKNOWN"
        requires_runtime_recovery = False
    elif not runtime_aligned:
        classification = "RUNTIME_STALE"
        requires_runtime_recovery = True
    else:
        classification = "HEALTHY_OR_UNCLASSIFIED"
        requires_runtime_recovery = False

    return {
        "capability_code": code,
        "error_code": err,
        "classification": classification,
        "requires_runtime_recovery": requires_runtime_recovery,
        "in_registered_catalog": code in reg if code else False,
        "in_loaded_runtime": code in loaded if code else False,
        "runtime_aligned": bool(runtime_aligned),
        "production_touched": False,
    }


def load_semantic_capability_catalog_module():
    """Load one canonical registry from the repository backend, without HTTP bootstrap."""
    import importlib
    import sys

    module_repo_root = Path(__file__).resolve().parents[2]
    module_cap_file = (
        module_repo_root / "backend" / "modules" / "worker_ingress" / "semantic_capabilities.py"
    ).resolve()
    root_cap_file = (
        ROOT / "backend" / "modules" / "worker_ingress" / "semantic_capabilities.py"
    ).resolve()
    canonical_cap_file = module_cap_file if module_cap_file.is_file() else root_cap_file
    if not canonical_cap_file.is_file():
        raise RuntimeFingerprintError("CAPABILITY_CATALOG_MISSING")
    backend_root = canonical_cap_file.parents[2]
    allowed_cap_files = {p for p in (module_cap_file, root_cap_file) if p.is_file()}

    # Isolated interpreters do not inherit an implicit backend import path.
    # Resolve the canonical package root without masking dependency errors.
    previous_path = list(sys.path)
    try:
        sys.path.insert(0, str(backend_root))
        mod = importlib.import_module("modules.worker_ingress.semantic_capabilities")
        module_file = getattr(mod, "__file__", None)
        if not module_file or Path(module_file).resolve() not in allowed_cap_files:
            raise RuntimeFingerprintError("CAPABILITY_CATALOG_NON_CANONICAL_ORIGIN")
        resolved_file = Path(module_file).resolve()
        try:
            st = resolved_file.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        if sig is not None:
            cached_sig = getattr(mod, "_edarsahub_catalog_file_sig", None)
            if cached_sig is not None and cached_sig != sig:
                mod = importlib.reload(mod)
            setattr(mod, "_edarsahub_catalog_file_sig", sig)
        return mod
    finally:
        sys.path[:] = previous_path

def _load_registered_capabilities() -> tuple[tuple[str, ...], str | None]:
    """Load registered semantic capabilities fail-closed without requiring database bootstrap."""
    try:
        mod = load_semantic_capability_catalog_module()
        caps = tuple(sorted(str(c).strip().upper() for c in mod.registered_capabilities() if str(c).strip()))
        return (caps, None) if caps else ((), "CAPABILITY_CATALOG_EMPTY")
    except Exception as exc:
        return (), f"CAPABILITY_CATALOG_LOAD_FAILED:{type(exc).__name__}"


def _read_preview_storage_diagnostics(branch: str) -> dict[str, Any]:
    try:
        from tools.mirror_sync.agent_guard_telemetry import read_preview_storage_diagnostics

        return read_preview_storage_diagnostics(root=ROOT, branch=branch)
    except Exception:
        return {
            "schema": "edarsahub.preview-storage-diagnostics.v1",
            "status": "UNAVAILABLE_TELEMETRY",
            "measurement_valid": False,
            "production_touched": False,
        }


def build_mcp_runtime_convergence_report(
    *,
    loaded_capabilities: tuple[str, ...] | list[str] | set[str] | None = None,
) -> dict[str, Any]:
    """Read-only convergence snapshot across Git HEAD, Worker runtime, Python import tree, and MCP catalog."""
    import sys

    fp = build_runtime_fingerprint()

    def _safe_rev(ref: str) -> str | None:
        try:
            val = _git("rev-parse", ref).lower()
            return val if _SHA_RE.fullmatch(val) else None
        except RuntimeFingerprintError:
            return None

    remote_dev_sha = _safe_rev(f"origin/{DEV_BRANCH}")
    worker_health_sha = _safe_rev("origin/worker/health")
    head_aligned = bool(remote_dev_sha and fp["development_sha"] == remote_dev_sha)

    registered, catalog_load_error = _load_registered_capabilities()

    loaded = (
        tuple(sorted({str(c).strip().upper() for c in loaded_capabilities if str(c).strip()}))
        if loaded_capabilities is not None
        else registered
    )
    missing_in_runtime = sorted(set(registered) - set(loaded))
    catalog_loaded = catalog_load_error is None and len(registered) > 0
    catalog_aligned = catalog_loaded and len(missing_in_runtime) == 0

    mcp_backend_tree_sha = fp.get("mcp_backend_tree_sha")
    active_mcp_backend_tree_sha = fp.get("active_mcp_backend_tree_sha")
    proc_identity = fp.get("mcp_backend_process_identity")
    mcp_backend_runtime_verified = bool(fp.get("mcp_backend_runtime_verified") is True)
    mcp_backend_tree_aligned = bool(
        fp.get("mcp_backend_tree_aligned") is True and mcp_backend_runtime_verified
    )
    backend_diagnosis = diagnose_mcp_backend_runtime(
        expected_mcp_backend_tree_sha=mcp_backend_tree_sha,
        active_mcp_backend_tree_sha=active_mcp_backend_tree_sha,
        head_aligned=head_aligned,
        process_identity=proc_identity if isinstance(proc_identity, dict) else None,
    )
    mcp_backend_tree_aligned = bool(
        mcp_backend_tree_aligned and backend_diagnosis.get("mcp_backend_tree_aligned") is True
    )

    overall_converged = bool(
        head_aligned
        and fp["worker_code_tree_aligned"]
        and mcp_backend_tree_aligned
        and mcp_backend_runtime_verified
        and fp["generation_aligned"]
        and catalog_aligned
    )
    if overall_converged:
        recommended_action = "NONE"
    elif not head_aligned:
        recommended_action = "ALIGN_HEAD_FIRST"
    elif (
        not mcp_backend_tree_aligned
        and fp["worker_code_tree_aligned"]
        and fp["generation_aligned"]
        and catalog_aligned
    ):
        recommended_action = str(
            backend_diagnosis.get("recommended_action") or "RECOVER_MCP_BACKEND_RUNTIME"
        )
    else:
        recommended_action = "RECOVER_PREVIEW_RUNTIME"

    return {
        "schema": "edarsahub.worker-runtime-convergence.v1",
        "branch": fp["branch"],
        "local_head": fp["development_sha"],
        "remote_development_head": remote_dev_sha,
        "head_aligned": head_aligned,
        "worker_code_tree_sha": fp["worker_code_tree_sha"],
        "active_worker_code_tree_sha": fp["active_worker_code_tree_sha"],
        "worker_code_tree_aligned": fp["worker_code_tree_aligned"],
        "mcp_backend_tree_sha": mcp_backend_tree_sha,
        "active_mcp_backend_tree_sha": active_mcp_backend_tree_sha,
        "mcp_backend_runtime_verified": mcp_backend_runtime_verified,
        "mcp_backend_process_identity": proc_identity,
        "mcp_backend_tree_aligned": mcp_backend_tree_aligned,
        "backend_autonomous_diagnosis": backend_diagnosis,
        "expected_generation": fp["expected_generation"],
        "actual_generation": fp["actual_generation"],
        "generation_aligned": fp["generation_aligned"],
        "worker_health_ref": worker_health_sha,
        "python_executable": sys.executable,
        "pythonpath": os.environ.get("PYTHONPATH", ""),
        "virtual_env": os.environ.get("VIRTUAL_ENV", ""),
        "import_root": str(ROOT),
        "registered_capabilities": list(registered),
        "loaded_capabilities": list(loaded),
        "missing_in_runtime": missing_in_runtime,
        "catalog_load_error": catalog_load_error,
        "catalog_aligned": catalog_aligned,
        "overall_converged": overall_converged,
        "storage_diagnostics": _read_preview_storage_diagnostics(fp["branch"]),
        "recommended_action": recommended_action,
        "recovery_script": "tools/bootstrap/recover_preview_runtime.sh",
        "production_touched": False,
    }
