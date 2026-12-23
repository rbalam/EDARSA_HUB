#!/usr/bin/env python3
"""Deterministic dispatcher for EDARSAHUB ChatGPT-controlled worker jobs.

ChatGPT decides the exact repository changes and sends them as structured
``edarsahub.worker-job.v2`` actions. This dispatcher applies only those actions,
runs only allow-listed validations, verifies the exact changed-file scope,
creates one commit, and integrates it into ``Edarsahub_Desarrollo``.

No secondary AI executor is called. No shell command supplied by a job is ever
executed.
"""

from __future__ import annotations

# WORKER_DELIVERABLE_IMPORT_COMPAT_V1
try:
    from tools.mirror_sync.worker_deliverable_contract import evaluate_deliverables, materialize_deliverables, normalize_deliverable_specs, normalize_required_deliverables
    from tools.mirror_sync.worker_mutation_materializer import V2_ACTIONS, apply_mutation, is_v2_mutation_action
except ModuleNotFoundError:
    from worker_deliverable_contract import evaluate_deliverables, materialize_deliverables, normalize_deliverable_specs, normalize_required_deliverables
    from worker_mutation_materializer import V2_ACTIONS, apply_mutation, is_v2_mutation_action

import fcntl
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from tools.mirror_sync.readonly_audit_profiles import build_readonly_audit_checks, is_allowed_readonly_audit_profile
    from tools.mirror_sync.regression_gate import augment_mandatory_checks, build_regression_gate, fill_consumer_test_paths
except ModuleNotFoundError:
    from readonly_audit_profiles import build_readonly_audit_checks, is_allowed_readonly_audit_profile
    from regression_gate import augment_mandatory_checks, build_regression_gate, fill_consumer_test_paths

from worker_concurrency import evaluate_scope_advance
from worker_scheduling import normalize_metadata
from worker_slot_runtime import (
    create_slot,
    heartbeat_slot,
    load_slot,
    reclaim_stale_slot,
    release_slot,
    update_slot_state,
)
from contextvars import ContextVar
from worker_slot_runtime import SlotRuntimeError

_ACTIVE_SLOT = ContextVar("dispatcher_active_slot", default=None)
from git_divergence_guard import (GitGuardError, _expected_platform_system_deps_drift, acquire_writer_lock, compare_and_swap, inspect_repository, mutation_policy, post_push_verify, recover_authorized_local_ahead, release_writer_lock, requires_writer_lock, scoped_push_env, validate_commit_scope)

ROOT = Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
STATE = ROOT / ".git" / "universal-worker-queue"
PENDING = STATE / "pending"
PROCESSING = STATE / "processing"
DONE = STATE / "done"
REJECTED = STATE / "rejected"
RESULTS = STATE / "results"
RUNTIME = STATE / "runtime"
WORKTREES = Path(os.environ.get("EDARSAHUB_JOB_WORKTREES", "/tmp/edarsahub-worker-jobs"))
LOCK_FILE = STATE / "dispatcher.lock"
PREFERRED_JOB_PATH = RUNTIME / "preferred_job.json"
REMOTE = os.environ.get("EDARSAHUB_QUEUE_REMOTE", "origin")
DEV_BRANCH = "Edarsahub_Desarrollo"
MAX_SECONDS = int(os.environ.get("EDARSAHUB_JOB_MAX_SECONDS", "1800"))
MAX_CONCURRENCY_REPLAY_ATTEMPTS = int(os.environ.get("EDARSAHUB_CONCURRENCY_REPLAY_ATTEMPTS", "3"))
JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,120}$")
ALLOWED_ACTIONS = {"replace_text", "write_file", "delete_file", "insert_before", "insert_after", "append_once"}
ALLOWED_CHECKS = {"git_diff_check", "py_compile", "pytest", "frontend_build", "sql_readonly_audit", "repository_contract_audit", "worker_result_semantic_extract", "worker_maintenance_history_readonly", "worker_result_detail_read", "qa_stress_isolated_load", "autonomous_engineering_audit", "static_lint", "impact_analysis", "consumer_regression_tests"}
READ_ONLY_MODE = "READ_ONLY"
READ_ONLY_CHECKS = {"git_diff_check", "py_compile", "pytest", "sql_readonly_audit", "repository_contract_audit", "worker_result_semantic_extract", "worker_maintenance_history_readonly", "worker_result_detail_read", "qa_stress_isolated_load", "autonomous_engineering_audit", "static_lint", "impact_analysis", "consumer_regression_tests"}
SOFTRESTAURANT_FULL_HISTORY_MODE = "SOFTRESTAURANT_FULL_HISTORY_RESYNC"
MPRO_FULL_HISTORY_MODE = "MPRO_FULL_HISTORY_RESYNC"
COMERCIAL_RANGE_RESYNC_MODE = "COMERCIAL_RANGE_RESYNC"
COMERCIAL_OPEN_DAY_SYNC_MODE = "COMERCIAL_OPEN_DAY_SYNC"
COMERCIAL_RANGE_AUDIT_PROFILE = "closed_ticket_metadata"
COMERCIAL_OPEN_DAY_AUDIT_PROFILE = "open_day_ticket_metadata"
ISCAM_DETAIL_BACKFILL_MODE = "ISCAM_DETAIL_BACKFILL"
ISCAM_PAYMENTS_ONLY_RESYNC_MODE = "ISCAM_PAYMENTS_ONLY_RESYNC"
SERVER_REGISTRY_METADATA_UPDATE_MODE = "SERVER_REGISTRY_METADATA_UPDATE"
API_LOCAL_HEALTH_TEST_MODE = "API_LOCAL_HEALTH_TEST"
SQL_MIGRATION_DEVELOPMENT_MODE = "SQL_MIGRATION_DEVELOPMENT"
WORKER_SQL_BACKFILL_DEVELOPMENT_MODE = "WORKER_SQL_BACKFILL_DEVELOPMENT"
FRONTEND_BUILD_CERTIFICATION_MODE = "FRONTEND_BUILD_CERTIFICATION"
SYNC_HISTORICAL_PARENT_MODE = "SYNC_HISTORICAL_PARENT"
SYNC_HISTORICAL_ATOMIC_MODE = "SYNC_HISTORICAL_ATOMIC"
SYNC_HISTORICAL_PARENT_AUDIT_PROFILE = "sync_historical_parent_status_v1"
SYNC_HISTORICAL_ATOMIC_AUDIT_PROFILE = "sync_historical_atomic_status_v1"
UNIT_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,31}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SOFTRESTAURANT_RESYNC_MAX_SECONDS = int(os.environ.get("EDARSAHUB_SOFTRESTAURANT_RESYNC_MAX_SECONDS", "21600"))

RUNTIME_PYTHON = Path("/root/.venv/bin/python")


def resolve_canonical_python() -> str:
    repo_python = ROOT / ".venv" / "bin" / "python"
    repo_venv_config = ROOT / ".venv" / "pyvenv.cfg"
    if repo_venv_config.is_file() and repo_python.is_file() and os.access(repo_python, os.X_OK):
        return str(repo_python)
    if RUNTIME_PYTHON.is_file() and os.access(RUNTIME_PYTHON, os.X_OK):
        return str(RUNTIME_PYTHON)
    return sys.executable


PYTHON_BIN = resolve_canonical_python()


def load_backend_runtime_env() -> dict[str, str]:
    env_file = ROOT / "backend" / ".env"
    loaded: dict[str, str] = {}
    if not env_file.is_file():
        return loaded
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        if key in os.environ:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        loaded[key] = value
    return loaded


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_comercial_audit_checks(job: dict[str, Any]) -> list[dict[str, Any]]:
    """Materializa auditorias SQL preaprobadas sin aceptar SQL desde el job."""
    mode = str(job.get("mode") or "")
    profile = str(job.get("audit_profile") or "").strip()

    if mode == COMERCIAL_RANGE_RESYNC_MODE and profile == COMERCIAL_RANGE_AUDIT_PROFILE:
        fecha_inicio = str(job.get("fecha_inicio") or "")
        fecha_fin = str(job.get("fecha_fin") or "")
        units = [
            str(unit).strip().upper()
            for unit in (job.get("units") or [])
            if str(unit).strip()
        ]
        quoted_units = ",".join("'" + unit.replace("'", "''") + "'" for unit in units)
        return [{
            "type": "sql_readonly_audit",
            "source": "EDARSAHUB",
            "queries": [{
                "name": "closed_ticket_metadata_post_backfill",
                "sql": (
                    "SELECT unidad_negocio_id, COUNT(*) AS lineas, "
                    "COUNT(partida_origen_id) AS con_partida_origen, "
                    "COUNT(ticket_fecha) AS con_ticket_fecha, "
                    "COUNT(cliente_id) AS con_cliente_id, "
                    "COUNT(cliente_rfc) AS con_cliente_rfc, "
                    "COUNT(precio_unitario) AS con_precio_unitario, "
                    "COUNT(importe_bruto) AS con_importe_bruto "
                    "FROM dbo.Comercial_Inteligencia_VentasDetalleProducto "
                    f"WHERE fecha_operacion>='{fecha_inicio}' "
                    f"AND fecha_operacion<='{fecha_fin}' "
                    f"AND unidad_negocio_id IN ({quoted_units}) "
                    "AND ISNULL(activo,1)=1 "
                    "GROUP BY unidad_negocio_id ORDER BY unidad_negocio_id"
                ),
            }],
        }]

    if mode == COMERCIAL_OPEN_DAY_SYNC_MODE and profile == COMERCIAL_OPEN_DAY_AUDIT_PROFILE:
        fecha_operacion = str(job.get("fecha_operacion") or "")
        return [{
            "type": "sql_readonly_audit",
            "source": "EDARSAHUB",
            "queries": [{
                "name": "ticket_open_day_metadata_latest",
                "sql": (
                    "WITH x AS ("
                    "SELECT unidad_negocio_id,sucursal_id,fecha_operacion,"
                    "snapshot_timestamp,ventas_abiertas,ventas_cerradas_dia,"
                    "detalle_abiertas_json,"
                    "ROW_NUMBER() OVER(PARTITION BY unidad_negocio_id "
                    "ORDER BY snapshot_timestamp DESC) AS rn "
                    "FROM dbo.Comercial_Ventas_Dia_Abiertas_v2 "
                    f"WHERE fecha_operacion='{fecha_operacion}') "
                    "SELECT unidad_negocio_id,sucursal_id,fecha_operacion,"
                    "snapshot_timestamp,ventas_abiertas,ventas_cerradas_dia,"
                    "CASE WHEN ISJSON(detalle_abiertas_json)=1 THEN 1 ELSE 0 END AS json_valido,"
                    "CASE WHEN ISJSON(detalle_abiertas_json)=1 "
                    "THEN (SELECT COUNT(*) FROM OPENJSON(detalle_abiertas_json)) ELSE -1 END AS detalle_filas,"
                    "CASE WHEN detalle_abiertas_json LIKE '%\"partida_origen_id\"%' THEN 1 ELSE 0 END AS tiene_partida_origen,"
                    "CASE WHEN detalle_abiertas_json LIKE '%\"cliente_id\"%' THEN 1 ELSE 0 END AS tiene_cliente_id,"
                    "CASE WHEN detalle_abiertas_json LIKE '%\"cliente_rfc\"%' THEN 1 ELSE 0 END AS tiene_cliente_rfc,"
                    "CASE WHEN detalle_abiertas_json LIKE '%\"precio_unitario\"%' THEN 1 ELSE 0 END AS tiene_precio_unitario,"
                    "CASE WHEN detalle_abiertas_json LIKE '%\"importe_bruto\"%' THEN 1 ELSE 0 END AS tiene_importe_bruto "
                    "FROM x WHERE rn=1 ORDER BY unidad_negocio_id"
                ),
            }],
        }]

    if mode == SYNC_HISTORICAL_PARENT_MODE and profile == SYNC_HISTORICAL_PARENT_AUDIT_PROFILE:
        parent_id = int(job.get("parent_sync_control_id") or 0)
        return [{
            "type": "sql_readonly_audit",
            "source": "EDARSAHUB",
            "queries": [{
                "name": "sync_historical_parent_post_status",
                "sql": (
                    "SELECT p.SyncControlID,p.Status,p.CorrelationID,"
                    "COUNT(c.SyncControlID) AS total_hijos,"
                    "SUM(CASE WHEN c.Status='SUCCESS' THEN 1 ELSE 0 END) AS exitosos,"
                    "SUM(CASE WHEN c.Status='PERMANENT_FAILURE' THEN 1 ELSE 0 END) AS fallos_permanentes,"
                    "SUM(CASE WHEN c.Status='CANCELLED_SAFE' THEN 1 ELSE 0 END) AS cancelados "
                    "FROM dbo.Sync_Control_Ejecuciones p "
                    "LEFT JOIN dbo.Sync_Control_Ejecuciones c "
                    "ON c.ParentSyncControlID=p.SyncControlID AND c.RunKind='ATOMIC' "
                    f"WHERE p.SyncControlID={parent_id} AND p.RunKind='PARENT' "
                    "GROUP BY p.SyncControlID,p.Status,p.CorrelationID"
                ),
            }],
        }]

    if mode == SYNC_HISTORICAL_ATOMIC_MODE and profile == SYNC_HISTORICAL_ATOMIC_AUDIT_PROFILE:
        control_id = int(job.get("sync_control_id") or 0)
        return [{
            "type": "sql_readonly_audit",
            "source": "EDARSAHUB",
            "queries": [{
                "name": "sync_historical_atomic_post_status",
                "sql": (
                    "SELECT SyncControlID,ParentSyncControlID,Status,CodigoSync,"
                    "UnidadNegocioID,ConexionID,AttemptCount,MaxAttempts,"
                    "RegistrosProcesados,RegistrosInsertados,RegistrosActualizados,RegistrosError "
                    "FROM dbo.Sync_Control_Ejecuciones "
                    f"WHERE SyncControlID={control_id} AND RunKind='ATOMIC'"
                ),
            }],
        }]

    return []


def summarize_softrestaurant_output(output: str) -> dict[str, Any]:
    summary: dict[str, Any] = {"results": []}
    for raw_line in reversed((output or "").splitlines()):
        try:
            payload = json.loads(raw_line)
        except Exception:
            continue
        if not isinstance(payload, dict) or payload.get("event") != "summary":
            continue
        rows = payload.get("results") or []
        if not isinstance(rows, list):
            return summary
        sanitized = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            error_domains = []
            error_types = []
            errors = row.get("errors") or []
            if isinstance(errors, list):
                for error in errors:
                    if isinstance(error, dict):
                        domain = str(error.get("domain") or "").strip()
                        if domain:
                            error_domains.append(domain)
                        value = error.get("error")
                        error_types.append(type(value).__name__)
                    elif isinstance(error, str):
                        error_types.append(error.split(":", 1)[0][:80])
            sanitized.append({
                "unidad": str(row.get("unidad") or ""),
                "status": str(row.get("status") or ""),
                "payment_windows": int(row.get("payment_windows") or 0),
                "corte_windows": int(row.get("corte_windows") or 0),
                "pagos_insertados": int(row.get("pagos_insertados") or 0),
                "error_domains": sorted(set(error_domains)),
                "error_types": sorted(set(error_types)),
            })
        return {"results": sanitized}
    return summary


def summarize_iscam_detail_backfill_output(output: str) -> dict[str, Any]:
    summary: dict[str, Any] = {"unidades": []}
    for raw_line in reversed((output or "").splitlines()):
        try:
            payload = json.loads(raw_line)
        except Exception:
            continue
        if not isinstance(payload, dict) or not isinstance(payload.get("unidades"), list):
            continue
        units = []
        for unit in payload.get("unidades") or []:
            if not isinstance(unit, dict):
                continue
            days = []
            for day in unit.get("dias") or []:
                if not isinstance(day, dict):
                    continue
                days.append({
                    key: day.get(key)
                    for key in (
                        "fecha_operacion", "status",
                        "ventas_runtime", "ventas_pos", "delta_ventas",
                        "tickets_runtime", "tickets_pos", "delta_tickets",
                        "pax_runtime", "pax_pos", "delta_pax",
                        "filas_insertadas", "error_type", "error_code",
                    )
                    if key in day
                })
            units.append({
                "unidad": str(unit.get("unidad") or ""),
                "ya_ok": int(unit.get("ya_ok") or 0),
                "candidatos": int(unit.get("candidatos") or 0),
                "reparables": int(unit.get("reparables") or 0),
                "bloqueados": int(unit.get("bloqueados") or 0),
                "sin_runtime": int(unit.get("sin_runtime") or 0),
                "filas_insertadas": int(unit.get("filas_insertadas") or 0),
                "dias": days,
            })
        return {
            "modo": str(payload.get("modo") or ""),
            "fecha_inicio": str(payload.get("fecha_inicio") or ""),
            "fecha_fin_exclusivo": str(payload.get("fecha_fin_exclusivo") or ""),
            "dias_evaluados": int(payload.get("dias_evaluados") or 0),
            "dias_ya_ok": int(payload.get("dias_ya_ok") or 0),
            "dias_candidatos": int(payload.get("dias_candidatos") or 0),
            "dias_reparables": int(payload.get("dias_reparables") or 0),
            "dias_bloqueados": int(payload.get("dias_bloqueados") or 0),
            "dias_sin_runtime": int(payload.get("dias_sin_runtime") or 0),
            "filas_insertadas": int(payload.get("filas_insertadas") or 0),
            "unidades": units,
        }
    return summary


def run(args: list[str], cwd: Path | None = None, check: bool = False, timeout: int | None = None, env_extra: dict[str, str] | None = None):
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if env_extra:
        env.update(env_extra)
    return subprocess.run(args, cwd=str(cwd or ROOT), text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=check, timeout=timeout, env=env)


def git(*args: str, cwd: Path | None = None, check: bool = True):
    result = run(["git", *args], cwd=cwd, check=False)
    if check and result.returncode != 0:
        raise RuntimeError(f"GIT_FAILED:{' '.join(args)}:{result.stdout[-2000:]}")
    return result


def git_changed_paths(base_sha: str, head_sha: str) -> list[str]:
    result = git("diff", "--name-only", base_sha, head_sha, "--")
    return sorted({line.strip() for line in result.stdout.splitlines() if line.strip()})


def git_is_ancestor(base_sha: str, head_sha: str) -> bool:
    return git("merge-base", "--is-ancestor", base_sha, head_sha, check=False).returncode == 0


def resolve_repository_credential_helper() -> str:
    result = git("config", "--local", "--get", "credential.helper", cwd=ROOT, check=False)
    return result.stdout.strip() if result.returncode == 0 else ""


def ensure_dirs() -> None:
    for path in (PENDING, PROCESSING, DONE, REJECTED, RESULTS, WORKTREES):
        path.mkdir(parents=True, exist_ok=True)
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        temp_name = handle.name
    os.replace(temp_name, path)


def load_envelope(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or not isinstance(data.get("job"), dict):
        raise ValueError("INVALID_PENDING_ENVELOPE")
    return data


def safe_path(worktree: Path, relative: str) -> Path:
    rel = Path(relative)
    if rel.is_absolute() or ".." in rel.parts or (rel.parts and rel.parts[0] == ".git"):
        raise ValueError(f"UNSAFE_PATH:{relative}")
    target = (worktree / rel).resolve()
    root = worktree.resolve()
    if target != root and root not in target.parents:
        raise ValueError(f"PATH_ESCAPES_WORKTREE:{relative}")
    return target


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_expected_hash(path: Path, action: dict[str, Any]) -> None:
    expected = action.get("expected_sha256")
    if expected is None:
        return
    if not path.is_file():
        raise RuntimeError(f"EXPECTED_FILE_MISSING:{action['path']}")
    actual = sha256_file(path)
    if actual != expected:
        raise RuntimeError(f"EXPECTED_SHA256_MISMATCH:{action['path']}:{actual}")


def _cleanup_residual_worker_worktree(path: Path, branch: str) -> None:
    # Remove stale worktree registrations before deleting the per-job branch.
    # This is intentionally scoped to the exact deterministic branch/path of
    # the current job and never touches unrelated worktrees.
    git("worktree", "prune", check=False)

    if path.exists():
        status = git(
            "status",
            "--porcelain=v1",
            "--untracked-files=all",
            cwd=path,
            check=False,
        )
        if status.returncode == 0 and status.stdout.strip():
            raise RuntimeError(
                f"AGENT_GUARD_RESIDUAL_WORKTREE_DIRTY:{path}"
            )
        git("worktree", "remove", "--force", str(path), check=False)
        shutil.rmtree(path, ignore_errors=True)

    git("worktree", "prune", check=False)
    deleted = git("branch", "-D", branch, check=False)

    still_exists = git(
        "show-ref",
        "--verify",
        "--quiet",
        f"refs/heads/{branch}",
        check=False,
    )
    if still_exists.returncode == 0:
        detail = (deleted.stdout or "")[-1200:]
        raise RuntimeError(
            "AGENT_GUARD_RESIDUAL_BRANCH_BUSY:"
            + branch
            + ":"
            + detail
        )


def prepare_worktree(job_id: str, base_sha: str, allowed_paths: list[str]) -> tuple[Path, str]:
    safe_id = re.sub(r"[^A-Za-z0-9._-]", "-", job_id)
    branch = f"agent/worker/{safe_id}"
    path = WORKTREES / safe_id
    agent_id = f"worker-{safe_id}"

    _cleanup_residual_worker_worktree(path, branch)

    git("branch", branch, base_sha)
    guard = ROOT / ".git" / "agent-guard" / "bin" / "agent_guard.py"
    if not guard.is_file():
        git("branch", "-D", branch, check=False)
        raise RuntimeError("AGENT_GUARD_NOT_FOUND")
    if not allowed_paths:
        git("branch", "-D", branch, check=False)
        raise RuntimeError("AGENT_GUARD_PATHS_REQUIRED")
    command = [PYTHON_BIN, str(guard), "worktree-create", "--agent-id", agent_id, "--task-id", safe_id, "--description", f"ChatGPT deterministic worker job {job_id}", "--domain", f"worker_job_{safe_id}", "--branch", branch, "--directory", str(path)]
    for allowed_path in allowed_paths:
        command.extend(["--path", allowed_path])
    created = run(command, cwd=ROOT)
    if created.returncode != 0:
        # A failed Agent Guard worktree creation must not poison the next retry
        # with a checked-out branch or stale worktree registration.
        git("worktree", "remove", "--force", str(path), check=False)
        shutil.rmtree(path, ignore_errors=True)
        git("worktree", "prune", check=False)
        git("branch", "-D", branch, check=False)
        raise RuntimeError(f"AGENT_GUARD_WORKTREE_CREATE_FAILED:{created.stdout[-2000:]}")
    if not path.is_dir():
        git("worktree", "prune", check=False)
        git("branch", "-D", branch, check=False)
        raise RuntimeError("AGENT_GUARD_WORKTREE_NOT_CREATED")
    head = git("rev-parse", "HEAD", cwd=path).stdout.strip()
    if head != base_sha:
        git("worktree", "remove", "--force", str(path), check=False)
        shutil.rmtree(path, ignore_errors=True)
        git("worktree", "prune", check=False)
        git("branch", "-D", branch, check=False)
        raise RuntimeError(f"WORKTREE_BASE_MISMATCH:expected={base_sha}:actual={head}")
    return path, branch


def apply_action(worktree: Path, action: dict[str, Any]) -> str:
    kind = str(action.get("type"))
    if kind not in ALLOWED_ACTIONS:
        raise ValueError(f"UNSUPPORTED_ACTION:{kind}")
    relative = str(action.get("path") or "")
    target = safe_path(worktree, relative)
    repo_path = Path(relative)
    if (
        kind == "write_file"
        and repo_path.parts[:2] == ("backend", "core")
        and not target.exists()
    ):
        raise RuntimeError(f"CORE_GROWTH_FORBIDDEN:{relative}")
    is_v2 = is_v2_mutation_action(action)

    if is_v2:
        evidence = apply_mutation(target, action)
        return {
            "path": relative,
            **evidence,
        }

    verify_expected_hash(target, action)
    if kind == "replace_text":
        if not target.is_file():
            raise RuntimeError(f"REPLACE_TARGET_MISSING:{relative}")
        old = action["old"]
        new = action["new"]
        expected_count = int(action.get("expected_count", 1))
        text = target.read_text(encoding="utf-8")
        actual_count = text.count(old)
        if actual_count != expected_count:
            raise RuntimeError(f"REPLACE_COUNT_MISMATCH:{relative}:expected={expected_count}:actual={actual_count}")
        target.write_text(text.replace(old, new), encoding="utf-8")
        return relative
    if kind == "write_file":
        content = action["content"]
        if target.exists():
            if "expected_sha256" not in action:
                raise RuntimeError(f"WRITE_EXISTING_REQUIRES_EXPECTED_SHA256:{relative}")
            current_size = target.stat().st_size
            new_size = len(content.encode("utf-8"))
            if current_size >= 4096 and new_size < int(current_size * 0.75):
                raise RuntimeError(f"WRITE_FILE_LARGE_SHRINK_BLOCKED:{relative}:current={current_size}:new={new_size}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return relative
    if kind == "delete_file":
        if not target.is_file():
            raise RuntimeError(f"DELETE_TARGET_MISSING:{relative}")
        target.unlink()
        return relative
    raise ValueError(f"UNSUPPORTED_ACTION:{kind}")


def _acquire_initial_writer(job_id: str, result: dict[str, Any]) -> dict[str, Any]:
    """Only wait for initial acquisition. No worktree, mutation or replay has started."""
    limit = max(1, min(MAX_CONCURRENCY_REPLAY_ATTEMPTS, 4))
    for attempt in range(1, limit + 1):
        result["writer_acquire_attempts"] = attempt
        try:
            return acquire_writer_lock(ROOT, job_id=job_id, owner="universal-worker", owner_pid=os.getpid())
        except GitGuardError as exc:
            if (exc.code != "GIT_LOCK_BUSY" or attempt == limit
                    or exc.evidence.get("reason") not in (None, "LOCK_CHANGED")):
                raise
            time.sleep(0.5 * attempt)
    raise AssertionError("UNREACHABLE_WRITER_ACQUIRE")


def _owned_slot(claim: dict[str, Any]) -> bool:
    slot = load_slot(claim["slot_id"])
    if slot is None:
        raise SlotRuntimeError("SLOT_NOT_FOUND")
    return (
        slot.get("state") in {"CLAIMED", "RUNNING", "TERMINALIZING"}
        and slot.get("worker_pid") == slot.get("execution_pid") == os.getpid()
        and all(slot.get(k) == claim[k] for k in ("slot_id", "job_id", "claimed_at_utc"))
    )


def heartbeat_active_slot() -> bool:
    """Refresh only this execution's slot, independent of the legacy projection."""
    claim = _ACTIVE_SLOT.get()
    if claim is None:
        return False
    with LOCK_FILE.open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            if not _owned_slot(claim):
                return False
            heartbeat_slot(claim["slot_id"], execution_pid=os.getpid())
        except SlotRuntimeError:
            return False
    return True


def _finish_owned_slot(claim: dict[str, Any]) -> None:
    with LOCK_FILE.open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        if not _owned_slot(claim):
            raise SlotRuntimeError("SLOT_OWNERSHIP_MISMATCH")
        slot_id = claim["slot_id"]
        update_slot_state(slot_id, "TERMINALIZING", execution_pid=os.getpid())
        release_slot(slot_id)


def run_check_process(
    args: list[str],
    *,
    cwd: Path,
    timeout: int,
    env_extra: dict[str, str] | None = None,
    clean_env: bool = False,
    preexec_fn: Any = None,
):
    """Run one validation while keeping slot ownership fresh."""
    if clean_env:
        env = dict(env_extra or {})
        env.setdefault("GIT_TERMINAL_PROMPT", "0")
    else:
        env = {
            **os.environ,
            "GIT_TERMINAL_PROMPT": "0",
        }
        if env_extra:
            env.update(env_extra)

    effective_timeout = max(1, int(timeout))
    deadline = time.monotonic() + effective_timeout

    with tempfile.TemporaryFile(
        mode="w+",
        encoding="utf-8",
    ) as output:
        popen_kwargs: dict[str, Any] = {
            "cwd": str(cwd),
            "text": True,
            "stdout": output,
            "stderr": subprocess.STDOUT,
            "env": env,
        }
        if preexec_fn is not None:
            popen_kwargs["preexec_fn"] = preexec_fn
        proc = subprocess.Popen(args, **popen_kwargs)

        while True:
            heartbeat_active_slot()

            remaining = deadline - time.monotonic()

            if remaining <= 0:
                proc.kill()
                proc.wait()
                output.seek(0)
                captured = output.read()
                raise subprocess.TimeoutExpired(
                    args,
                    effective_timeout,
                    output=captured,
                )

            try:
                returncode = proc.wait(
                    timeout=min(20.0, remaining)
                )
                break
            except subprocess.TimeoutExpired:
                continue

        heartbeat_active_slot()
        output.seek(0)

        return subprocess.CompletedProcess(
            args=args,
            returncode=returncode,
            stdout=output.read(),
        )


def run_check(
    worktree: Path,
    check: dict[str, Any],
    readonly: bool = False,
    base_sha: str | None = None,
    job_objective: str | None = None,
) -> dict[str, Any]:
    kind = str(check.get("type"))
    started = now()
    env_extra: dict[str, str] = {}
    clean_env = False
    check_timeout = MAX_SECONDS
    preexec_fn: Any = None
    hermetic_tmpdir: tempfile.TemporaryDirectory[str] | None = None
    isolation_profile: str | None = None
    if kind == "git_diff_check":
        cmd = (
            ["git", "diff", "--check", base_sha, "HEAD"]
            if base_sha
            else ["git", "diff", "--check"]
        )
        cwd = worktree
    elif kind == "py_compile":
        paths = [str(p) for p in check.get("paths") or []]
        cmd = [PYTHON_BIN, "-m", "py_compile", *paths]
        cwd = worktree
        if readonly:
            env_extra["PYTHONPYCACHEPREFIX"] = str(Path(tempfile.gettempdir()) / "edarsahub-worker-readonly-pyc")
    elif kind == "pytest":
        backend = worktree / "backend"
        if not backend.is_dir():
            raise RuntimeError("PYTEST_BACKEND_NOT_FOUND")
        paths = []
        for raw_path in check.get("paths") or []:
            path = str(raw_path)
            if path == "backend":
                path = "."
            elif path.startswith("backend/"):
                path = path[len("backend/"):]
            paths.append(path)
        hermetic = str(check.get("isolation") or "").strip().upper() == "HERMETIC_READONLY"
        pytest_args = ["-q"]
        if readonly or hermetic:
            pytest_args.extend(["-p", "no:cacheprovider"])
        cwd = backend
        python_path = os.pathsep.join(
            (
                str(backend),
                str(worktree),
            )
        )
        if hermetic:
            try:
                from tools.mirror_sync.hermetic_pytest_plugin import (
                    HERMETIC_ISOLATION_PROFILE,
                    HERMETIC_PYTEST_MAX_SECONDS,
                    build_hermetic_pytest_env,
                    make_hermetic_preexec_fn,
                )
            except ModuleNotFoundError:
                from hermetic_pytest_plugin import (
                    HERMETIC_ISOLATION_PROFILE,
                    HERMETIC_PYTEST_MAX_SECONDS,
                    build_hermetic_pytest_env,
                    make_hermetic_preexec_fn,
                )
            pytest_args.extend(["-p", "tools.mirror_sync.hermetic_pytest_plugin"])
            hermetic_tmpdir = tempfile.TemporaryDirectory(prefix="edarsahub-hermetic-pytest-")
            env_extra = build_hermetic_pytest_env(
                pythonpath=python_path,
                tmpdir=hermetic_tmpdir.name,
                path_env=os.environ.get("PATH", ""),
            )
            clean_env = True
            check_timeout = min(MAX_SECONDS, HERMETIC_PYTEST_MAX_SECONDS)
            preexec_fn = make_hermetic_preexec_fn(check_timeout)
            isolation_profile = HERMETIC_ISOLATION_PROFILE
        else:
            env_extra = {
                **load_backend_runtime_env(),
                "PYTHONPATH": python_path,
            }
            if readonly:
                env_extra["PYTHONDONTWRITEBYTECODE"] = "1"
        cmd = [PYTHON_BIN, "-m", "pytest", *pytest_args, *paths]
    elif kind == "repository_contract_audit":
        helper = worktree / "tools" / "mirror_sync" / "repository_contract_audit.py"
        if not helper.is_file():
            helper = ROOT / "tools" / "mirror_sync" / "repository_contract_audit.py"
        cmd = [PYTHON_BIN, str(helper), "--request-json", json.dumps(check.get("request") or {}, ensure_ascii=False)]
        cwd = worktree
        env_extra = {"PYTHONDONTWRITEBYTECODE": "1"}
    elif kind == "worker_maintenance_history_readonly":
        # Local Git common-dir Maintenance history; only the canonical Worker
        # host can access it. The only optional selector is a validated
        # source_job_id; arbitrary paths and commands remain impossible.
        helper = worktree / "tools" / "mirror_sync" / "worker_maintenance_history_readonly.py"
        if not helper.is_file():
            raise RuntimeError("G4_HISTORY_HELPER_UNAVAILABLE")
        cmd = [PYTHON_BIN, str(helper)]
        request = check.get("request") or {}
        source_job_id = str(
            request.get("source_job_id") or ""
        ).strip()
        if source_job_id:
            cmd.extend(["--source-job-id", source_job_id])
        cwd = worktree
        env_extra = {"PYTHONDONTWRITEBYTECODE": "1"}
    elif kind == "worker_result_detail_read":
        helper = (
            worktree
            / "tools"
            / "mirror_sync"
            / "worker_result_detail_read.py"
        )
        if not helper.is_file():
            helper = (
                ROOT
                / "tools"
                / "mirror_sync"
                / "worker_result_detail_read.py"
            )
        request = check.get("request") or {}
        cmd = [
            PYTHON_BIN,
            str(helper),
            "--job-id",
            str(request.get("job_id") or ""),
        ]
        cwd = worktree
        env_extra = {
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": str(ROOT),
        }
    elif kind == "worker_result_semantic_extract":
        helper = worktree / "tools" / "mirror_sync" / "worker_result_semantic_extract.py"
        if not helper.is_file():
            helper = ROOT / "tools" / "mirror_sync" / "worker_result_semantic_extract.py"
        cmd = [PYTHON_BIN, str(helper), "--request-json", json.dumps(check.get("request") or {}, ensure_ascii=False)]
        cwd = worktree
        env_extra = {"PYTHONDONTWRITEBYTECODE": "1"}
    elif kind == "qa_stress_isolated_load":
        helper = worktree / "backend" / "modules" / "qa_stress" / "isolated_load_executor.py"
        if not helper.is_file():
            helper = ROOT / "backend" / "modules" / "qa_stress" / "isolated_load_executor.py"
        backend = worktree / "backend"
        if not backend.is_dir():
            backend = ROOT / "backend"
        cmd = [PYTHON_BIN, str(helper), "--request-json", json.dumps(check.get("request") or {}, ensure_ascii=False)]
        cwd = worktree
        env_extra = {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(backend)}
    elif kind == "autonomous_engineering_audit":
        helper = worktree / "backend" / "modules" / "agent_harness" / "autonomous_engineering.py"
        if not helper.is_file():
            helper = ROOT / "backend" / "modules" / "agent_harness" / "autonomous_engineering.py"
        backend = worktree / "backend"
        if not backend.is_dir():
            backend = ROOT / "backend"
        cmd = [PYTHON_BIN, str(helper), "--repo-root", str(worktree), "--state-root", str(STATE)]
        if job_objective:
            cmd.extend(["--objective", str(job_objective)])
        if isinstance(check.get("request"), dict) and check.get("request"):
            cmd.extend(["--request-json", json.dumps(check.get("request"), ensure_ascii=False)])
        cwd = worktree
        env_extra = {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": f"{worktree}:{backend}"}
    elif kind == "sql_readonly_audit":
        helper = worktree / "tools" / "mirror_sync" / "sql_readonly_audit.py"
        if not helper.is_file():
            helper = ROOT / "tools" / "mirror_sync" / "sql_readonly_audit.py"
        backend = worktree / "backend"
        if not backend.is_dir():
            backend = ROOT / "backend"
        cmd = [PYTHON_BIN, str(helper), "--queries-json", json.dumps(check.get("queries") or [], ensure_ascii=False)]
        source = str(check.get("source") or "EDARSAHUB").strip().upper()
        cmd.extend(["--source", source])
        if check.get("units") is not None:
            cmd.extend(["--units-json", json.dumps(check.get("units"), ensure_ascii=False)])
        if check.get("system_types") is not None:
            cmd.extend(["--system-types-json", json.dumps(check.get("system_types"), ensure_ascii=False)])
        if check.get("server_id") is not None:
            cmd.extend(["--server-id", str(check.get("server_id"))])
        if check.get("include_inactive") is True:
            cmd.append("--include-inactive")
        cwd = worktree
        env_extra = {**load_backend_runtime_env(), "PYTHONPATH": str(backend)}
    elif kind in {"static_lint", "impact_analysis", "consumer_regression_tests"}:
        helper_name = {"static_lint": "static_lint_check.py", "impact_analysis": "impact_analysis.py",
                       "consumer_regression_tests": "consumer_regression_tests.py"}[kind]
        helper = worktree / "tools" / "mirror_sync" / helper_name
        if not helper.is_file():
            helper = ROOT / "tools" / "mirror_sync" / helper_name
        cmd = [PYTHON_BIN, str(helper), "--repo-root", str(worktree)]
        if base_sha:
            cmd.extend(["--base-sha", base_sha])
        if check.get("paths"):
            cmd.extend(["--paths-json", json.dumps([str(p) for p in check.get("paths")], ensure_ascii=False)])
        cwd = worktree
        env_extra = {"PYTHONDONTWRITEBYTECODE": "1"}
        if kind == "consumer_regression_tests":
            if not check.get("paths"):
                cmd.extend(["--paths-json", "[]"])
            env_extra.update(load_backend_runtime_env())
    elif kind == "frontend_build":
        directory = safe_path(worktree, str(check.get("directory", "frontend")))
        canonical_node_modules = ROOT / "frontend" / "node_modules"
        canonical_bin = canonical_node_modules / ".bin"
        env_extra = {}
        if canonical_node_modules.is_dir():
            env_extra["NODE_PATH"] = str(canonical_node_modules)
        if canonical_bin.is_dir():
            current_path = os.environ.get("PATH", "")
            env_extra["PATH"] = f"{canonical_bin}:{current_path}" if current_path else str(canonical_bin)
        cmd = ["yarn", "build"]
        cwd = directory
    else:
        raise ValueError(f"UNSUPPORTED_CHECK:{kind}")
    try:
        proc_kwargs: dict[str, Any] = {
            "cwd": cwd,
            "timeout": check_timeout,
            "env_extra": env_extra or None,
        }
        if clean_env:
            proc_kwargs["clean_env"] = True
        if preexec_fn is not None:
            proc_kwargs["preexec_fn"] = preexec_fn
        result = run_check_process(cmd, **proc_kwargs)
        full_output = result.stdout or ""
        response = {"type": kind, "status": "PASS" if result.returncode == 0 else "FAIL", "returncode": result.returncode, "started_at_utc": started, "completed_at_utc": now(), "output": full_output[-12000:]}
        if isolation_profile is not None:
            response["isolation"] = isolation_profile
        if kind in {"sql_readonly_audit", "repository_contract_audit", "worker_result_semantic_extract", "worker_maintenance_history_readonly", "worker_result_detail_read", "qa_stress_isolated_load", "autonomous_engineering_audit", "static_lint", "impact_analysis", "consumer_regression_tests"}:
            try:
                structured_evidence = json.loads(full_output.strip())
            except (json.JSONDecodeError, TypeError):
                structured_evidence = None
            if isinstance(structured_evidence, dict):
                if kind == "sql_readonly_audit":
                    response["sql_evidence"] = structured_evidence
                elif kind == "repository_contract_audit":
                    response["repository_evidence"] = structured_evidence
                elif kind == "worker_maintenance_history_readonly":
                    response["maintenance_history_evidence"] = structured_evidence
                elif kind == "worker_result_detail_read":
                    response["result_detail_evidence"] = structured_evidence
                elif kind == "qa_stress_isolated_load":
                    response["qa_stress_evidence"] = structured_evidence
                elif kind == "autonomous_engineering_audit":
                    response["autonomous_engineering_evidence"] = structured_evidence
                elif kind == "static_lint":
                    response["lint_evidence"] = structured_evidence
                elif kind == "impact_analysis":
                    response["impact_evidence"] = structured_evidence
                elif kind == "consumer_regression_tests":
                    response["consumer_tests_evidence"] = structured_evidence
                else:
                    response["semantic_evidence"] = structured_evidence
        return response
    except subprocess.TimeoutExpired as exc:
        text = exc.stdout if isinstance(exc.stdout, str) else ""
        timeout_resp = {"type": kind, "status": "FAIL", "returncode": 124, "started_at_utc": started, "completed_at_utc": now(), "output": f"TIMEOUT\n{text[-8000:]}"}
        if isolation_profile is not None:
            timeout_resp["isolation"] = isolation_profile
        return timeout_resp
    finally:
        if hermetic_tmpdir is not None:
            hermetic_tmpdir.cleanup()


def changed_files(worktree: Path, base_sha: str) -> list[str]:
    result = git("diff", "--name-only", base_sha, "--", cwd=worktree)
    staged_or_untracked = git("status", "--porcelain=v1", "--untracked-files=all", cwd=worktree).stdout.splitlines()
    names = {line.strip() for line in result.stdout.splitlines() if line.strip()}
    for line in staged_or_untracked:
        if len(line) >= 4:
            name = line[3:]
            if " -> " in name:
                name = name.split(" -> ", 1)[1]
            names.add(name)
    return sorted(names)


def validate_scope(worktree: Path, base_sha: str, allowed: set[str]) -> list[str]:
    actual = set(changed_files(worktree, base_sha)); extra = sorted(actual - allowed); missing = sorted(allowed - actual); blockers: list[str] = []
    if extra or missing: blockers.append("GIT_SCOPE_VIOLATION:extra=" + ",".join(extra) + ";missing=" + ",".join(missing))
    return blockers


def create_commit(worktree: Path, job_id: str, files: list[str]) -> str:
    git("add", "--", *files, cwd=worktree)
    staged = git("diff", "--cached", "--name-only", cwd=worktree).stdout.splitlines()
    if sorted(staged) != sorted(files):
        raise RuntimeError("STAGED_SCOPE_MISMATCH")
    message = f"worker({job_id}): apply ChatGPT deterministic changes"
    git("-c", "user.name=EDARSAHUB Worker", "-c", "user.email=worker@edarsahub.local", "commit", "-m", message, cwd=worktree)
    return git("rev-parse", "HEAD", cwd=worktree).stdout.strip()


def integrate(worktree: Path, branch: str, head: str, base_sha: str, write_scope: set[str], job_id: str, remote_at_start: str) -> tuple[bool, str, str, list[dict[str, Any]]]:
    candidate=head; evidence=[]; credential_helper=resolve_repository_credential_helper()
    if not credential_helper: return False,"GIT_PUSH_FAILED:credential_helper_missing",candidate,evidence
    step={"candidate_base_sha":base_sha,"candidate_sha_before":candidate,"remote_at_start":remote_at_start,"push_attempted":False}
    try: remote_dev=compare_and_swap(ROOT,remote_at_start)
    except GitGuardError as exc:
        step["decision"]=exc.code; step.update(exc.evidence); evidence.append(step); return False,exc.code,candidate,evidence
    step["remote_before_push"]=remote_dev
    if remote_dev != base_sha: step["decision"]="GIT_DIVERGENCE_BLOCKED"; evidence.append(step); return False,"GIT_DIVERGENCE_BLOCKED:base_no_longer_remote_tip",candidate,evidence
    merge_base=git("merge-base",remote_dev,candidate,check=False).stdout.strip(); step["merge_base_before_push"]=merge_base
    if merge_base != remote_dev: step["decision"]="GIT_DIVERGENCE_BLOCKED"; evidence.append(step); return False,"GIT_DIVERGENCE_BLOCKED:candidate_not_fast_forward",candidate,evidence
    try: validate_commit_scope(worktree,base_sha,candidate,write_scope)
    except GitGuardError as exc:
        step["decision"]=exc.code; step["scope_evidence"]=exc.evidence; evidence.append(step); return False,exc.code,candidate,evidence
    guard=ROOT/"scripts"/"agent_guardrails"/"validate_repository_artifacts.py"
    if guard.is_file():
        check=run([PYTHON_BIN,str(guard),"--range",base_sha,candidate],cwd=ROOT)
        if check.returncode != 0: step["artifact_guard"]="FAIL"; step["artifact_guard_output"]=check.stdout[-1000:]; evidence.append(step); return False,"GIT_SCOPE_VIOLATION:repository_artifact_guard_failed",candidate,evidence
        step["artifact_guard"]="PASS"
    # Release only this worker job's own Agent Guard claim right before pushing from ROOT
    # (git-writer.lock is held and compare_and_swap + scope + artifact checks already passed).
    # This prevents pre-push from self-blocking when ROOT holds matching staged files while
    # preserving fail-closed blocking against any other agent's active claim.
    own_rel_ok, own_rel_detail = release_agent_guard_claim(job_id)
    step["pre_push_own_claim_release"] = "PASS" if own_rel_ok else f"FAIL:{own_rel_detail}"
    if not own_rel_ok:
        step["decision"] = "GIT_PUSH_FAILED"
        step["push_output"] = f"pre_push_own_claim_release_failed:{own_rel_detail}"
        evidence.append(step)
        return False, "GIT_PUSH_FAILED:pre_push_own_claim_release_failed", candidate, evidence
    push_env=scoped_push_env(job_id,"universal-worker",os.environ); push=run(["git","-c","credential.helper=","-c",f"credential.helper={credential_helper}","push",REMOTE,f"{candidate}:refs/heads/{DEV_BRANCH}"],cwd=ROOT,env_extra={k:push_env[k] for k in ("EDARSA_ALLOW_PUSH","EDARSA_PUSH_JOB_ID","EDARSA_PUSH_OWNER")})
    step["push_attempted"]=True; step["push_returncode"]=push.returncode; step["push_result"]="PASS" if push.returncode==0 else "FAIL"
    if push.returncode != 0: step["push_output"]=(push.stdout or "")[-1000:]; step["decision"]="GIT_PUSH_FAILED"; evidence.append(step); return False,"GIT_PUSH_FAILED",candidate,evidence
    try: post=post_push_verify(worktree,candidate)
    except GitGuardError as exc:
        step["decision"]=exc.code; step.update(exc.evidence); evidence.append(step); return False,exc.code,candidate,evidence
    step.update(post); step["decision"]="CERTIFIED_GIT_SYNC"; evidence.append(step); return True,candidate,candidate,evidence


def release_agent_guard_claim(job_id: str) -> tuple[bool, str]:
    safe_id = re.sub(r"[^A-Za-z0-9._-]", "-", job_id)
    agent_id = f"worker-{safe_id}"
    guard = ROOT / ".git" / "agent-guard" / "bin" / "agent_guard.py"
    if not guard.is_file():
        return False, "AGENT_GUARD_NOT_FOUND"
    released = run([PYTHON_BIN, str(guard), "release", "--agent-id", agent_id], cwd=ROOT)
    if released.returncode != 0:
        detail = released.stdout[-1000:]
        if "Claim no encontrado" in detail or "claim not found" in detail.lower():
            return True, "ALREADY_RELEASED"
        return False, detail
    return True, released.stdout[-1000:]



def _effective_readonly_tracked_status(repo: Path, raw_status: str) -> str:
    lines = raw_status.splitlines()
    if _expected_platform_system_deps_drift(repo):
        lines = [line for line in lines if line != " M .emergent/system_deps.txt"]
    return "\n".join(lines).strip()


def _native_decision_contract_required(job):
    expected = job.get("expected_native_decision")
    return isinstance(expected, dict) and bool(expected)


def _semantic_extract_payload(check_result):
    for key in (
        "semantic_evidence",
        "worker_result_semantic_extract",
        "repository_evidence",
    ):
        value = check_result.get(key)
        if isinstance(value, dict):
            return value

    output = check_result.get("output")
    if isinstance(output, str) and output.strip():
        try:
            decoded = json.loads(output)
        except json.JSONDecodeError:
            return None
        if isinstance(decoded, dict):
            return decoded
    return None



def _native_decision_from_repository_contract_audit(result, check_results):
    repository_reports = []

    for check_result in check_results:
        if (
            check_result.get("type") == "repository_contract_audit"
            and check_result.get("status") == "PASS"
        ):
            evidence = check_result.get("repository_evidence")
            if not isinstance(evidence, dict):
                output = check_result.get("output")
                if isinstance(output, str) and output.strip():
                    try:
                        decoded = json.loads(output)
                    except json.JSONDecodeError:
                        decoded = None
                    if isinstance(decoded, dict):
                        evidence = decoded
            if isinstance(evidence, dict):
                repository_reports.append(evidence)

    if not repository_reports:
        return None

    matched_terms = set()
    matched_paths = []
    scanned_files = 0
    matched_files = 0

    for report in repository_reports:
        summary = report.get("summary")
        if isinstance(summary, dict):
            scanned_files += int(summary.get("scanned_files") or 0)
            matched_files += int(summary.get("matched_files") or 0)

        evidence_items = report.get("evidence")
        if not isinstance(evidence_items, list):
            continue

        for item in evidence_items:
            if not isinstance(item, dict):
                continue

            path = item.get("path")
            if isinstance(path, str) and path:
                matched_paths.append(path)

            for term in item.get("matched_terms") or []:
                if isinstance(term, str) and term:
                    matched_terms.add(term)

    gate_label = "GATE3" if "GATE3" in str(result.get("job_id", "")).upper() else "GATE"

    return {
        "gate3_allowed": False,
        "last_gate_executed": result.get("job_id"),
        "last_gate_certified": False,
        "real_implementation_percent": None,
        "next_allowed_gate": gate_label + "_HOLD_PENDING_NATIVE_DECISION_REVIEW",
        "blocking_reason_if_any": "NATIVE_REPOSITORY_EVIDENCE_REQUIRES_REVIEW",
        "source_semantic_fields_complete": False,
        "semantic_fields_complete": True,
        "bridge_verdict": "NATIVE_REPOSITORY_EVIDENCE_DERIVED_FAIL_CLOSED",
        "native_decision_evidence": {
            "source": "repository_contract_audit",
            "matched_files": matched_files,
            "scanned_files": scanned_files,
            "matched_paths_sample": sorted(set(matched_paths))[:25],
            "matched_terms_sample": sorted(matched_terms)[:50],
            "reason": "repository evidence is present but does not by itself authorize opening the gate",
        },
    }

def _promote_native_decision_from_semantic_extract(result, check_results):
    semantic_report = None

    for check_result in check_results:
        if (
            check_result.get("type") == "worker_result_semantic_extract"
            and check_result.get("status") == "PASS"
        ):
            semantic_report = _semantic_extract_payload(check_result)
            if semantic_report is not None:
                break

    if semantic_report is None:
        result["blockers"].append(
            "expected_native_decision_requires_worker_result_semantic_extract"
        )
        return

    result["native_decision_evidence"] = semantic_report

    semantic_fields = semantic_report.get("semantic_fields")
    if not isinstance(semantic_fields, dict):
        semantic_fields = {}

    for field in (
        "gate3_allowed",
        "last_gate_executed",
        "last_gate_certified",
        "real_implementation_percent",
        "next_allowed_gate",
        "blocking_reason_if_any",
        "evidence_by_file",
        "evidence_by_module",
    ):
        if field in semantic_fields:
            result[field] = semantic_fields[field]
        elif field in semantic_report:
            result[field] = semantic_report[field]

    if "blockers" in semantic_fields:
        result["native_decision_blockers"] = semantic_fields["blockers"]
    elif "blockers" in semantic_report:
        result["native_decision_blockers"] = semantic_report["blockers"]

    result["semantic_fields"] = dict(semantic_fields)
    result["source_semantic_fields_complete"] = semantic_report.get(
        "source_semantic_fields_complete"
    )
    result["semantic_fields_complete"] = semantic_report.get(
        "semantic_fields_complete"
    )
    result["bridge_verdict"] = semantic_report.get("bridge_verdict")

    if semantic_report.get("source_semantic_fields_complete") is False:
        native_repository_decision = _native_decision_from_repository_contract_audit(result, check_results)
        if native_repository_decision is not None:
            semantic_fields = {
                "gate3_allowed": native_repository_decision.get("gate3_allowed"),
                "last_gate_executed": native_repository_decision.get("last_gate_executed"),
                "last_gate_certified": native_repository_decision.get("last_gate_certified"),
                "real_implementation_percent": native_repository_decision.get("real_implementation_percent"),
                "next_allowed_gate": native_repository_decision.get("next_allowed_gate"),
                "blocking_reason_if_any": native_repository_decision.get("blocking_reason_if_any"),
            }
            result["native_decision_evidence"] = native_repository_decision.get("native_decision_evidence")
            result["semantic_fields"] = dict(semantic_fields)
            for field, value in semantic_fields.items():
                result[field] = value
            result["source_semantic_fields_complete"] = native_repository_decision.get(
                "source_semantic_fields_complete"
            )
            result["semantic_fields_complete"] = native_repository_decision.get(
                "semantic_fields_complete"
            )
            result["bridge_verdict"] = native_repository_decision.get("bridge_verdict")
            return

    if semantic_report.get("semantic_fields_complete") is False:
        result["blockers"].append(
            "expected_native_decision_semantic_fields_incomplete"
        )

def _revalidate_sql_migration_authorization(
    job: dict[str, Any],
    *,
    current_head: str,
    stage: str,
) -> dict[str, Any]:
    """Require the current SQL-specific grant before any SQL audit or migration.

    Code-edit and administrative grants never authorize this native operation.
    The canonical validator also rechecks the signed rollback source without
    executing it. No legacy authorization or writer fallback is permitted.
    """
    if job.get("confirm_use_existing_sql_writer") is not False:
        raise RuntimeError("SQL_MIGRATION_CANONICAL_WRITER_FORBIDDEN")
    authorization_ref = str(job.get("authorization_ref") or "").strip()
    if not authorization_ref:
        raise RuntimeError("SQL_MIGRATION_AUTHORIZATION_REF_REQUIRED")
    scheduling = job.get("scheduling")
    if not isinstance(scheduling, dict):
        raise RuntimeError("SQL_MIGRATION_AUTHORIZATION_DOMAIN_REQUIRED")
    domain = str(scheduling.get("bounded_context") or "").strip().upper()
    if not domain:
        raise RuntimeError("SQL_MIGRATION_AUTHORIZATION_DOMAIN_REQUIRED")
    try:
        try:
            from tools.mirror_sync.worker_lifecycle_recovery import revalidate_gate_authorization_for_sql_migration
        except ModuleNotFoundError:
            from worker_lifecycle_recovery import revalidate_gate_authorization_for_sql_migration
        checked = revalidate_gate_authorization_for_sql_migration(
            authorization_ref,
            domain=domain,
            migration_path=str(job.get("migration_path") or ""),
            migration_sha256=str(job.get("migration_sha256") or ""),
            preflight_audit_profile=str(job.get("preflight_audit_profile") or ""),
            post_audit_profile=str(job.get("post_audit_profile") or ""),
            expected_base_head_sha=current_head,
            state_root=STATE,
            repo_root=ROOT,
        )
    except Exception as exc:
        raise RuntimeError(
            f"SQL_MIGRATION_AUTHORIZATION_UNVERIFIABLE:{stage}:{type(exc).__name__}"
        ) from exc
    if not isinstance(checked, dict) or checked.get("authorized") is not True:
        reason = str(checked.get("reason") or "AUTHORIZATION_DENIED") if isinstance(checked, dict) else "AUTHORIZATION_RESULT_INVALID"
        raise RuntimeError(f"SQL_MIGRATION_AUTHORIZATION_DENIED:{stage}:{reason}")
    expected_job_id = checked.get("expected_job_id")
    if (
        not isinstance(expected_job_id, str)
        or not JOB_ID_RE.fullmatch(expected_job_id)
        or job.get("job_id") != expected_job_id
    ):
        raise RuntimeError(f"SQL_MIGRATION_AUTHORIZATION_JOB_ID_MISMATCH:{stage}")
    requester = job.get("requester")
    requester_email = requester.get("email") if isinstance(requester, dict) else None
    authorized_email = checked.get("authorized_actor_email")
    if (
        not isinstance(requester_email, str) or not requester_email.strip()
        or not isinstance(authorized_email, str) or not authorized_email
        or requester_email.strip().lower() != authorized_email
    ):
        raise RuntimeError(f"SQL_MIGRATION_AUTHORIZATION_IDENTITY_MISMATCH:{stage}")
    return checked


def _compute_matching_target_dirty_paths(
    repo: Path,
    job: dict[str, Any],
    *,
    dirty_paths: list[str] | tuple[str, ...] | set[str] | None,
    requested_paths: list[str] | tuple[str, ...] | set[str] | None,
    base_ref: str,
) -> list[str]:
    """Return dirty requested paths whose local disk bytes match the exact post-action target of job.

    Fail-closed: any mismatch, unreadable file, unsupported op, or git error excludes the path so
    mutation_policy blocks with GIT_WORKTREE_CONCURRENT_SCOPE_CONFLICT.
    """
    dirty_set = {str(p or "").strip().replace("\\", "/").lstrip("./") for p in (dirty_paths or ()) if str(p or "").strip()}
    req_set = {str(p or "").strip().replace("\\", "/").lstrip("./") for p in (requested_paths or ()) if str(p or "").strip()}
    overlap = dirty_set & req_set
    if not overlap:
        return []
    actions = job.get("actions") or []
    if not isinstance(actions, list) or not actions:
        return []
    virtual_files: dict[str, bytes] = {}
    poisoned: set[str] = set()
    for action in actions:
        if not isinstance(action, dict):
            continue
        op = str(action.get("type") or "").strip()
        rel = str(action.get("path") or "").strip().replace("\\", "/").lstrip("./")
        if rel not in overlap or rel in poisoned:
            continue
        if op == "write_file":
            content = action.get("content")
            if not isinstance(content, str):
                poisoned.add(rel)
                continue
            virtual_files[rel] = content.encode("utf-8")
            continue
        if op not in {"replace_text", "insert_before", "insert_after", "append_once"}:
            poisoned.add(rel)
            continue
        if rel not in virtual_files:
            blob = subprocess.run(
                ["git", "-C", str(repo), "cat-file", "blob", f"{base_ref}:{rel}"],
                capture_output=True,
                check=False,
                timeout=10,
            )
            if blob.returncode != 0:
                poisoned.add(rel)
                continue
            virtual_files[rel] = blob.stdout
        try:
            text = virtual_files[rel].decode("utf-8")
            if op == "replace_text":
                old_text = str(action.get("old_text") or "")
                replacement = str(action.get("replacement") or "")
                expected_occ = int(action.get("expected_occurrences", 1))
                if not old_text or text.count(old_text) != expected_occ:
                    poisoned.add(rel)
                    continue
                text = text.replace(old_text, replacement, expected_occ)
            elif op == "insert_before":
                anchor = str(action.get("anchor") or "")
                replacement = str(action.get("replacement") or "")
                if not anchor or text.count(anchor) != 1:
                    poisoned.add(rel)
                    continue
                text = text.replace(anchor, replacement + anchor, 1)
            elif op == "insert_after":
                anchor = str(action.get("anchor") or "")
                replacement = str(action.get("replacement") or "")
                if not anchor or text.count(anchor) != 1:
                    poisoned.add(rel)
                    continue
                text = text.replace(anchor, anchor + replacement, 1)
            elif op == "append_once":
                replacement = str(action.get("replacement") or "")
                if not replacement or replacement in text:
                    poisoned.add(rel)
                    continue
                text = text + replacement
            virtual_files[rel] = text.encode("utf-8")
        except Exception:
            poisoned.add(rel)
    matched: list[str] = []
    for rel in sorted(overlap - poisoned):
        target_bytes = virtual_files.get(rel)
        disk_target = repo / rel
        if target_bytes is None or not disk_target.is_file():
            continue
        try:
            if hashlib.sha256(disk_target.read_bytes()).hexdigest() == hashlib.sha256(target_bytes).hexdigest():
                matched.append(rel)
        except OSError:
            continue
    return matched


def _revalidate_signed_package_hop_for_dispatcher(
    job: dict[str, Any],
    *,
    job_id: str,
    mode: str,
    requested_paths: list[str],
    target_sha: str,
) -> dict[str, Any]:
    """Fail-closed revalidation of signed AAP-06C2 package hop including exact actions, checks, and mode."""
    job_auth_ref = str(job.get("authorization_ref") or "").strip()
    pkg_binding = job.get("signed_package_binding") if isinstance(job.get("signed_package_binding"), dict) else None
    if pkg_binding is None:
        return {"authorized": False, "reason": "PACKAGE_BINDING_MISSING"}
    if not job_auth_ref or str(pkg_binding.get("target_job_id") or "").strip() != job_id:
        return {"authorized": False, "reason": "PACKAGE_BINDING_JOB_MISMATCH"}
    bound_auth_id = str(pkg_binding.get("authorization_id") or "").strip()
    if bound_auth_id and bound_auth_id != job_auth_ref:
        return {"authorized": False, "reason": "PACKAGE_BINDING_AUTH_MISMATCH"}
    try:
        from tools.mirror_sync.worker_lifecycle_recovery import revalidate_signed_package_hop_authorization
    except ModuleNotFoundError:
        from worker_lifecycle_recovery import revalidate_signed_package_hop_authorization
    job_domain = str((job.get("scheduling") or {}).get("bounded_context") or "").strip().upper()
    raw_actions = job.get("actions")
    raw_checks = job.get("checks")
    job_ops = [str(a.get("type") or "").strip() for a in (raw_actions or []) if isinstance(a, dict)]
    check = revalidate_signed_package_hop_authorization(
        job_auth_ref,
        domain=job_domain,
        successor_gate_id=str(pkg_binding.get("target_gate_id") or "").strip(),
        expected_package_digest=str(pkg_binding.get("package_digest") or "").strip(),
        expected_job_id=job_id,
        requested_paths=requested_paths,
        requested_operations=job_ops,
        requested_actions=list(raw_actions) if isinstance(raw_actions, list) else [],
        requested_checks=list(raw_checks) if isinstance(raw_checks, list) else [],
        requested_mode=mode,
        target_sha=target_sha,
        state_root=STATE,
        repo_root=ROOT,
    )
    if check.get("authorized") is not True:
        return check
    bound_actions_sha = str(pkg_binding.get("actions_sha256") or "").strip().lower()
    signed_actions_sha = str(check.get("signed_actions_sha256") or "").strip().lower()
    if bound_actions_sha and (
        not re.fullmatch(r"[0-9a-f]{64}", bound_actions_sha)
        or not hmac.compare_digest(bound_actions_sha, signed_actions_sha)
    ):
        return {"authorized": False, "reason": "PACKAGE_BINDING_ACTIONS_DIGEST_MISMATCH"}
    bound_checks_sha = str(pkg_binding.get("checks_sha256") or "").strip().lower()
    signed_checks_sha = str(check.get("signed_checks_sha256") or "").strip().lower()
    if bound_checks_sha and (
        not re.fullmatch(r"[0-9a-f]{64}", bound_checks_sha)
        or not hmac.compare_digest(bound_checks_sha, signed_checks_sha)
    ):
        return {"authorized": False, "reason": "PACKAGE_BINDING_CHECKS_DIGEST_MISMATCH"}
    return check


def process_one(path: Path, *, already_claimed: bool = False) -> int:
    envelope = load_envelope(path)
    job = envelope["job"]
    job_id = str(job.get("job_id") or "")
    if not JOB_ID_RE.fullmatch(job_id):
        raise ValueError("INVALID_JOB_ID")
    processing = path if already_claimed else PROCESSING / path.name
    if already_claimed:
        if path.parent != PROCESSING:
            raise ValueError("CLAIMED_JOB_NOT_IN_PROCESSING")
    else:
        os.replace(path, processing)
    RUNTIME.mkdir(parents=True, exist_ok=True)
    (RUNTIME / "current_job_id").write_text(job_id + "\n", encoding="utf-8")
    result: dict[str, Any] = {"schema": "edarsahub.worker-result.v2", "job_id": job_id, "started_at_utc": now(), "status": "BLOCKED", "executor": "chatgpt-deterministic", "production_touched": False, "blockers": [], "summary_es": "El worker recibio una orden exacta de ChatGPT y la proceso sin pedir instrucciones a otra inteligencia artificial."}

    if "required_deliverables" in job:
        result["required_deliverables"] = list(
            normalize_required_deliverables(
                job.get("required_deliverables")
            )
        )
        result["deliverables"] = {}
        result["missing_deliverables"] = list(
            result["required_deliverables"]
        )

        if "deliverable_specs" in job:
            result["deliverable_specs"] = (
                normalize_deliverable_specs(
                    job.get("deliverable_specs"),
                    job.get("required_deliverables"),
                )
            )
    worktree: Path | None = None
    branch = ""
    agent_guard_claim_created = False
    git_writer_lock: dict[str, Any] | None = None
    slot_token = None
    try:
        if job.get("schema") != "edarsahub.worker-job.v2":
            raise ValueError("UNSUPPORTED_JOB_SCHEMA")

        requested_paths = sorted({str(action.get("path")) for action in (job.get("actions") or []) if action.get("path")})
        mode = str(job.get("mode") or "MUTATION").upper().strip()
        scheduling = normalize_metadata(job)
        slot_class = "READ_ONLY" if mode in {READ_ONLY_MODE, "READ_ONLY_SQL", FRONTEND_BUILD_CERTIFICATION_MODE} else "MUTATION"
        slot_id = "readonly-1" if slot_class == "READ_ONLY" else "mutation-1"
        with LOCK_FILE.open("a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            result["slot_recovery"] = reclaim_stale_slot(
                slot_id,
                heartbeat_stale_seconds=90,
            )
            claim = create_slot(
                slot_id=slot_id,
                slot_class=slot_class,
                job_id=job_id,
                mode=mode,
                project_id=scheduling.project_id,
                bounded_context=scheduling.bounded_context,
                resource_claims=list(scheduling.resource_claims),
                conflict_domains=list(scheduling.conflict_domains),
                worker_pid=os.getpid(),
                execution_pid=os.getpid(),
                legacy_defaults=scheduling.legacy_defaults,
            )
            slot_token = _ACTIVE_SLOT.set(claim)
            update_slot_state(slot_id, "RUNNING", execution_pid=os.getpid())
        result["slot_id"] = slot_id
        result["slot_class"] = slot_class
        result["parallel_execution_enabled"] = False
        git_mutating = requires_writer_lock(mode)
        if mode in {READ_ONLY_MODE, "READ_ONLY_SQL", FRONTEND_BUILD_CERTIFICATION_MODE}:
            current_head = git("rev-parse", f"{REMOTE}/{DEV_BRANCH}").stdout.strip()
        elif git_mutating:
            try:
                git_writer_lock = _acquire_initial_writer(job_id, result)
            except GitGuardError as exc:
                result["status"] = exc.code; result["git_guard_error"] = exc.evidence; raise RuntimeError(exc.code) from exc
            git_state = inspect_repository(ROOT, fetch=True)
            result.update({"git_guard_start":git_state,"branch":git_state["current_branch"],"remote_at_start":git_state["remote_head"],"local_at_start":git_state["local_head"],"merge_base_at_start":git_state["merge_base"],"ahead_at_start":git_state["ahead_count"],"behind_at_start":git_state["behind_count"],"dirty_state":{"worktree_dirty":git_state["worktree_dirty"],"staged_count":git_state["staged_count"],"unstaged_count":git_state["unstaged_count"],"untracked_count":git_state["untracked_count"]},"lock_owner":{k:git_writer_lock.get(k) for k in ("job_id","owner","owner_pid","created_at_utc")}})
            if git_state["classification"] == "LOCAL_AHEAD_ONLY":
                try:
                    result["local_ahead_recovery"] = recover_authorized_local_ahead(ROOT, git_state, job_id=job_id, owner="universal-worker")
                    git_state = inspect_repository(ROOT, fetch=True)
                except GitGuardError as exc:
                    result["status"] = exc.code
                    result["git_guard_error"] = exc.evidence
                    raise RuntimeError(exc.code) from exc
            matching_target_paths = _compute_matching_target_dirty_paths(
                ROOT,
                job,
                dirty_paths=git_state.get("dirty_paths"),
                requested_paths=requested_paths,
                base_ref=str(git_state.get("remote_head") or "HEAD"),
            )
            git_policy = mutation_policy(
                git_state,
                requested_paths=requested_paths,
                isolated_worktree=True,
                matching_target_paths=matching_target_paths,
            )
            result["multiagent_concurrency_isolation"] = {
                "isolated_worktree": True,
                "decision": git_policy.get("terminal_status"),
                "reason": git_policy.get("reason"),
                "local_checkout_refresh_deferred": bool(git_policy.get("local_checkout_refresh_deferred")),
                "dirty_paths_preserved": list(git_policy.get("dirty_paths_preserved") or []),
                "matching_target_paths": list(git_policy.get("matching_target_paths") or []),
                "scope_conflicts": list(git_policy.get("scope_conflicts") or []),
            }
            if not git_policy["allowed"]:
                result["status"] = git_policy["terminal_status"]; result["git_guard_reason"] = git_policy["reason"]; raise RuntimeError(git_policy["reason"])
            current_head = git_state["remote_head"]
        else:
            git("fetch", REMOTE, DEV_BRANCH); current_head = git("rev-parse", f"{REMOTE}/{DEV_BRANCH}").stdout.strip()
        expected_base = str(job.get("base_sha") or "").strip() or None
        pickup_policy: dict[str, Any]
        if expected_base and expected_base != current_head:
            if not git_is_ancestor(expected_base, current_head):
                raise RuntimeError(f"BASE_NOT_ANCESTOR:expected={expected_base}:actual={current_head}")
            changed = git_changed_paths(expected_base, current_head)
            pickup_policy = evaluate_scope_advance(expected_base, current_head, requested_paths, changed, allow_empty_scope_advance=(mode in {"READ_ONLY_SQL", READ_ONLY_MODE, FRONTEND_BUILD_CERTIFICATION_MODE}))
            if pickup_policy["decision"] not in {"SAFE_REPLAY", "EXACT_BASE"}:
                conflicts = ",".join(pickup_policy.get("scope_conflicts") or [])
                raise RuntimeError(f"CONCURRENT_SCOPE_CONFLICT:expected={expected_base}:actual={current_head}:paths={conflicts}")
        else:
            pickup_policy = evaluate_scope_advance(expected_base, current_head, requested_paths, [], allow_empty_scope_advance=(mode in {"READ_ONLY_SQL", READ_ONLY_MODE, FRONTEND_BUILD_CERTIFICATION_MODE}))
        base_sha = current_head
        result["requested_base_sha"] = expected_base
        result["base_sha"] = base_sha
        result["initial_base_sha"] = expected_base or base_sha
        result["execution_base_sha"] = base_sha
        result["integration_attempts"] = 0
        result["concurrency_replays"] = 0
        result["concurrent_head_changes"] = []
        result["concurrency"] = {"pickup": pickup_policy, "integration": []}

        if mode == READ_ONLY_MODE:
            if isinstance(job.get("signed_package_binding"), dict):
                try:
                    auth_ro_check = _revalidate_signed_package_hop_for_dispatcher(
                        job,
                        job_id=job_id,
                        mode=mode,
                        requested_paths=requested_paths,
                        target_sha=base_sha,
                    )
                except Exception as exc:
                    auth_ro_check = {"authorized": False, "reason": f"AUTHORIZATION_REVALIDATION_ERROR:{type(exc).__name__}"}
                if auth_ro_check.get("authorized") is not True:
                    result["status"] = "AUTHORIZATION_REVOKED_OR_INVALID"
                    result["blockers"].append(f"pre_execute_authorization_denied:{auth_ro_check.get('reason')}")
                    result["quality_gate"] = "FAIL"
                    result["tests"] = "NOT_RUN"
                    result["percent_complete"] = 0
                    result["certification"] = "NOT_CERTIFIED"
                    return 0
            if job.get("actions") != []:
                raise RuntimeError("READ_ONLY_ACTIONS_MUST_BE_EMPTY_LIST")
            checks = job.get("checks") or []
            if not checks or any(not isinstance(c, dict) or c.get("type") not in READ_ONLY_CHECKS for c in checks):
                raise RuntimeError("READ_ONLY_ONLY_NON_MUTATING_CHECKS_ALLOWED")
            readonly_head_before = git("rev-parse", "HEAD", cwd=ROOT).stdout.strip()
            tracked_before = git("status", "--porcelain=v1", "--untracked-files=no", cwd=ROOT).stdout
            readonly_tracked_before = tracked_before
            effective_tracked_before = _effective_readonly_tracked_status(ROOT, tracked_before)
            check_results = []
            for check in checks:
                # A READ_ONLY pytest result must certify the exact recorded revision.
                # When the shared checkout has concurrent parallel-domain dirty edits or differs from base_sha,
                # execute pytest inside an ephemeral clean detached worktree pinned to base_sha (never against dirty files).
                if check.get("type") == "pytest" and (
                    readonly_head_before != base_sha or effective_tracked_before
                ):
                    ro_wt_dir = Path(tempfile.mkdtemp(prefix="edarsahub-ro-pytest-"))
                    ro_wt = ro_wt_dir / "wt"
                    try:
                        wt_add = git("worktree", "add", "--detach", str(ro_wt), base_sha, cwd=ROOT, check=False)
                        if wt_add.returncode != 0 or not ro_wt.is_dir():
                            raise RuntimeError(
                                "READONLY_PYTEST_REVISION_MISMATCH:"
                                f"recorded={base_sha}:checkout={readonly_head_before}:"
                                f"tracked_dirty={bool(effective_tracked_before)}"
                            )
                        wt_head = git("rev-parse", "HEAD", cwd=ro_wt, check=False).stdout.strip()
                        wt_dirty = git("status", "--porcelain=v1", "--untracked-files=no", cwd=ro_wt, check=False).stdout.strip()
                        if wt_head != base_sha or wt_dirty:
                            raise RuntimeError(
                                "READONLY_PYTEST_REVISION_MISMATCH:"
                                f"recorded={base_sha}:checkout={wt_head}:"
                                f"tracked_dirty={bool(wt_dirty)}"
                            )
                        check_result = run_check(
                            ro_wt, check, readonly=True, job_objective=str(job.get("objective") or "") or None
                        )
                        check_result["isolated_readonly_worktree"] = True
                        check_result["certified_revision"] = wt_head
                    finally:
                        git("worktree", "remove", "--force", str(ro_wt), cwd=ROOT, check=False)
                        shutil.rmtree(ro_wt_dir, ignore_errors=True)
                else:
                    check_result = run_check(
                        ROOT, check, readonly=True, job_objective=str(job.get("objective") or "") or None
                    )
                check_results.append(check_result)
                if check_result["status"] != "PASS":
                    result["blockers"].append(f"check_failed:{check.get('type')}")
                    break
            readonly_head_after = git("rev-parse", "HEAD", cwd=ROOT).stdout.strip()
            tracked_after = git("status", "--porcelain=v1", "--untracked-files=no", cwd=ROOT).stdout
            readonly_tracked_after = tracked_after
            if tracked_after != tracked_before:
                result["readonly_mutation_evidence"] = {
                    "version": "r1",
                    "head_before": readonly_head_before,
                    "head_after": readonly_head_after,
                    "tracked_before": readonly_tracked_before,
                    "tracked_after": readonly_tracked_after,
                    "diff_names": git("diff", "--name-only", cwd=ROOT, check=False).stdout,
                    "diff_stat": git("diff", "--stat", cwd=ROOT, check=False).stdout,
                    "diff_porcelain": readonly_tracked_after,
                    "check_types": [str(c.get("type")) for c in checks if isinstance(c, dict)],
                    "cwd": str(ROOT),
                }
                result["blockers"].append("readonly_tracked_repo_mutation_detected")
            result["checks"] = check_results
            if _native_decision_contract_required(job):
                _promote_native_decision_from_semantic_extract(result, check_results)
            if (
                result.get("required_deliverables")
                and result.get("deliverable_specs")
            ):
                try:
                    result["deliverables"] = (
                        materialize_deliverables(
                            result.get(
                                "required_deliverables"
                            ),
                            result.get(
                                "deliverable_specs"
                            ),
                            check_results,
                        )
                    )
                except ValueError as exc:
                    result["blockers"].append(
                        "deliverable_materialization_failed:"
                        + str(exc)
                    )
            result["files_changed"] = []
            result["tests"] = "PASS" if check_results and all(x["status"] == "PASS" for x in check_results) else "FAIL"
            result["quality_gate"] = "PASS" if not result["blockers"] else "FAIL"
            result["work_completion"] = "COMPLETE" if not result["blockers"] else "INCOMPLETE"
            def evaluate_objective_criteria(criteria, check_results, blockers):
                """Fail-closed evaluation of explicit check evidence."""
                evidence = []

                for criterion in criteria:
                    index = criterion["check_index"]
                    key = criterion["evidence_key"]
                    expected = criterion["expected_value"]

                    check = (
                        check_results[index]
                        if index < len(check_results)
                        else {}
                    )

                    actual = check.get(key)

                    satisfied = (
                        check.get("status") == "PASS"
                        and key in check
                        and type(actual) is type(expected)
                        and actual == expected
                    )

                    evidence.append({
                        "id": criterion["id"],
                        "check_index": index,
                        "evidence_key": key,
                        "satisfied": satisfied,
                    })

                certified = (
                    bool(evidence)
                    and all(item["satisfied"] for item in evidence)
                    and not blockers
                )

                return (
                    "OBJECTIVE_CERTIFIED"
                    if certified
                    else "OBJECTIVE_PENDING",
                    evidence,
                )

            criteria = job.get("acceptance_criteria")
            if criteria is not None:
                objective_status, objective_evidence = (
                    evaluate_objective_criteria(
                        criteria,
                        check_results,
                        result["blockers"],
                    )
                )
                result["objective_status"] = objective_status
                result["objective_evidence"] = objective_evidence

            if result.get("required_deliverables"):
                deliverable_evaluation = evaluate_deliverables(
                    result.get("required_deliverables"),
                    result.get("deliverables"),
                )
                result["missing_deliverables"] = list(
                    deliverable_evaluation.missing
                )
                if not deliverable_evaluation.complete:
                    result["work_completion"] = "PENDING_DELIVERABLES"
            deliverables_complete = (
                not result.get("required_deliverables")
                or not result.get("missing_deliverables")
            )
            self_diagnose_objective_unaccredited = False
            for chk in check_results:
                if not isinstance(chk, dict) or chk.get("type") != "autonomous_engineering_audit":
                    continue
                ae_ev = chk.get("autonomous_engineering_evidence")
                if isinstance(ae_ev, dict):
                    align = ae_ev.get("objective_alignment")
                    if isinstance(align, dict) and align.get("objective_resolution_verified") is False:
                        self_diagnose_objective_unaccredited = True
                        result["objective_status"] = "OBJECTIVE_NOT_ACCREDITED_BY_GENERIC_DIAGNOSIS"
                        result["objective_evidence"] = align
                        break
            if (
                not result["blockers"]
                and deliverables_complete
                and not self_diagnose_objective_unaccredited
                and result.get("objective_status") != "OBJECTIVE_PENDING"
            ):
                result["status"] = "READ_ONLY_COMPLETE"
                result["percent_complete"] = 100
                result["certification"] = "CERTIFIED_READ_ONLY"
                result["certification_basis"] = "NON_MUTATING_CHECKS_PLUS_DELIVERABLES"
                result["summary_es"] = "El Worker universal ejecuto exclusivamente checks genericos de solo lectura permitidos, materializo todos los entregables requeridos, no cambio archivos tracked y no toco Produccion."
            elif not result["blockers"] and self_diagnose_objective_unaccredited:
                result["status"] = "READ_ONLY_COMPLETE"
                result["percent_complete"] = 50
                result["certification"] = "DIAGNOSTIC_ONLY_NOT_CERTIFIED"
                result["work_completion"] = "DIAGNOSTIC_ONLY"
                result["certification_basis"] = "GENERIC_SELF_DIAGNOSE_DOES_NOT_ACCREDIT_SPECIFIC_OBJECTIVE"
                result["summary_es"] = (
                    "El autodiagnostico generico de solo lectura se ejecuto sin modificar archivos ni Produccion, "
                    "pero sus comprobaciones genericas no acreditan la resolucion del objetivo especifico solicitado; "
                    "el resultado queda en DIAGNOSTIC_ONLY_NOT_CERTIFIED."
                )
            elif not result["blockers"]:
                result["status"] = "READ_ONLY_COMPLETE"
                result["percent_complete"] = 95
                objective_pending = (
                    result.get("objective_status") == "OBJECTIVE_PENDING"
                )
                result["certification"] = (
                    "OBJECTIVE_PENDING"
                    if objective_pending else "PENDING_DELIVERABLES"
                )
                result["work_completion"] = (
                    "OBJECTIVE_PENDING"
                    if objective_pending else "PENDING_DELIVERABLES"
                )
                result["summary_es"] = "Los checks de solo lectura terminaron, pero faltan entregables requeridos; el resultado no se certifica."
            else:
                result["percent_complete"] = 0
                result["certification"] = "NOT_CERTIFIED"
            return 0

        if mode == "READ_ONLY_SQL":
            if job.get("actions") not in (None, []):
                raise RuntimeError("READ_ONLY_SQL_ACTIONS_FORBIDDEN")
            audit_profile = str(job.get("audit_profile") or "").strip()
            checks = job.get("checks") or []
            if audit_profile:
                if not is_allowed_readonly_audit_profile(audit_profile):
                    raise RuntimeError("READ_ONLY_SQL_AUDIT_PROFILE_INVALID")
                if job.get("checks") not in (None, []):
                    raise RuntimeError("READ_ONLY_SQL_AUDIT_PROFILE_WITH_INLINE_CHECKS_FORBIDDEN")
                checks = build_readonly_audit_checks(audit_profile)
            if not checks or any(not isinstance(c, dict) or c.get("type") != "sql_readonly_audit" for c in checks):
                raise RuntimeError("READ_ONLY_SQL_ONLY_AUDIT_CHECKS_ALLOWED")
            check_results = []
            for check in checks:
                check_result = run_check(ROOT, check)
                check_results.append(check_result)
                if check_result["status"] != "PASS":
                    result["blockers"].append("check_failed:sql_readonly_audit")
                    break
            result["checks"] = check_results
            if _native_decision_contract_required(job):
                _promote_native_decision_from_semantic_extract(result, check_results)
            if (
                result.get("required_deliverables")
                and result.get("deliverable_specs")
            ):
                try:
                    result["deliverables"] = (
                        materialize_deliverables(
                            result.get(
                                "required_deliverables"
                            ),
                            result.get(
                                "deliverable_specs"
                            ),
                            check_results,
                        )
                    )
                except ValueError as exc:
                    result["blockers"].append(
                        "deliverable_materialization_failed:"
                        + str(exc)
                    )
            result["files_changed"] = []
            result["tests"] = "PASS" if check_results and all(x["status"] == "PASS" for x in check_results) else "FAIL"
            result["quality_gate"] = "PASS" if not result["blockers"] else "FAIL"
            if result.get("required_deliverables"):
                deliverable_evaluation = evaluate_deliverables(
                    result.get("required_deliverables"),
                    result.get("deliverables"),
                )
                result["missing_deliverables"] = list(
                    deliverable_evaluation.missing
                )
            else:
                deliverable_evaluation = None

            deliverables_complete = (
                deliverable_evaluation is None
                or deliverable_evaluation.complete
            )

            if not result["blockers"] and deliverables_complete:
                result["status"] = "READ_ONLY_COMPLETE"
                result["percent_complete"] = 100
                result["certification"] = "CERTIFIED_READ_ONLY"
                result["work_completion"] = "COMPLETE"
                result["summary_es"] = "El Worker universal ejecuto exclusivamente auditorias SQL de solo lectura mediante la conexion canonica HRLectura, materializo todos los entregables requeridos y no modifico repositorio, base ni Produccion."
            elif not result["blockers"]:
                result["status"] = "READ_ONLY_COMPLETE"
                result["percent_complete"] = 95
                result["certification"] = "PENDING_DELIVERABLES"
                result["work_completion"] = "PENDING_DELIVERABLES"
                result["summary_es"] = "Las auditorias SQL terminaron, pero faltan entregables requeridos; el resultado no se certifica."
            else:
                result["percent_complete"] = 0
                result["certification"] = "NOT_CERTIFIED"
            return 0

        if mode == FRONTEND_BUILD_CERTIFICATION_MODE:
            if job.get("actions") not in (None, []):
                raise RuntimeError("FRONTEND_BUILD_CERTIFICATION_ACTIONS_FORBIDDEN")
            checks = job.get("checks") or []
            allowed_frontend_cert_checks = {"frontend_build", "git_diff_check", "repository_contract_audit"}
            if not checks:
                raise RuntimeError("FRONTEND_BUILD_CERTIFICATION_CHECK_REQUIRED")
            if not any(isinstance(c, dict) and c.get("type") == "frontend_build" for c in checks):
                raise RuntimeError("FRONTEND_BUILD_CERTIFICATION_FRONTEND_BUILD_REQUIRED")
            if any(not isinstance(c, dict) or c.get("type") not in allowed_frontend_cert_checks for c in checks):
                raise RuntimeError("FRONTEND_BUILD_CERTIFICATION_ONLY_ALLOWED_CHECKS")
            status_before = git("status", "--porcelain=v1", "--untracked-files=all", cwd=ROOT).stdout
            check_results = []
            for check in checks:
                check_result = run_check(ROOT, check, readonly=True)
                check_results.append(check_result)
                if check_result["status"] != "PASS":
                    result["blockers"].append(f"check_failed:{check.get('type')}")
                    break
            status_after = git("status", "--porcelain=v1", "--untracked-files=all", cwd=ROOT).stdout
            if status_after != status_before:
                result["blockers"].append("frontend_build_certification_repo_mutation_detected")
            result["checks"] = check_results
            if _native_decision_contract_required(job):
                _promote_native_decision_from_semantic_extract(result, check_results)
            if (
                result.get("required_deliverables")
                and result.get("deliverable_specs")
            ):
                try:
                    result["deliverables"] = (
                        materialize_deliverables(
                            result.get(
                                "required_deliverables"
                            ),
                            result.get(
                                "deliverable_specs"
                            ),
                            check_results,
                        )
                    )
                except ValueError as exc:
                    result["blockers"].append(
                        "deliverable_materialization_failed:"
                        + str(exc)
                    )
            result["files_changed"] = []
            result["tests"] = "PASS" if check_results and all(x["status"] == "PASS" for x in check_results) else "FAIL"
            result["quality_gate"] = "PASS" if not result["blockers"] else "FAIL"
            result["work_completion"] = "COMPLETE" if not result["blockers"] else "INCOMPLETE"
            if not result["blockers"]:
                result["status"] = "FRONTEND_BUILD_CERTIFIED"
                result["percent_complete"] = 100
                result["certification"] = "CERTIFIED_FRONTEND_BUILD"
                result["certification_basis"] = "FRONTEND_BUILD_CERTIFICATION_NON_PRODUCT_MUTATING"
                result["summary_es"] = "El Worker universal ejecuto frontend_build como certificacion no mutante de frontend, sin acciones de producto, sin cambios tracked/untracked del repositorio y sin tocar Produccion."
            else:
                result["status"] = "FRONTEND_BUILD_FAILED"
                result["percent_complete"] = 0
                result["certification"] = "NOT_CERTIFIED"
            return 0


        if mode == COMERCIAL_OPEN_DAY_SYNC_MODE:
            if expected_base and expected_base != current_head:
                raise RuntimeError(
                    f"BASE_SHA_MISMATCH_OPERATIONAL_MODE:"
                    f"expected={expected_base}:actual={current_head}"
                )
            if job.get("actions") not in (None, []):
                raise RuntimeError(
                    "COMERCIAL_OPEN_DAY_SYNC_ACTIONS_FORBIDDEN"
                )
            for forbidden_field in (
                "sql",
                "command",
                "shell",
                "script",
                "path",
            ):
                if job.get(forbidden_field) is not None:
                    raise RuntimeError(
                        "COMERCIAL_OPEN_DAY_SYNC_FORBIDDEN_FIELD:"
                        + forbidden_field
                    )

            fecha_operacion = str(
                job.get("fecha_operacion") or ""
            )
            if not DATE_RE.fullmatch(fecha_operacion):
                raise RuntimeError(
                    "COMERCIAL_OPEN_DAY_SYNC_FECHA_INVALID"
                )
            if (
                job.get("confirm_comercial_open_day_sync")
                is not True
            ):
                raise RuntimeError(
                    "COMERCIAL_OPEN_DAY_SYNC_CONFIRMATION_REQUIRED"
                )

            checks = job.get("checks") or []
            if not checks and job.get("audit_profile"):
                checks = build_comercial_audit_checks(job)
            if (
                not checks
                or any(
                    not isinstance(c, dict)
                    or c.get("type") != "sql_readonly_audit"
                    for c in checks
                )
            ):
                raise RuntimeError(
                    "COMERCIAL_OPEN_DAY_SYNC_SQL_AUDIT_REQUIRED"
                )

            script = (
                ROOT
                / "backend"
                / "scripts"
                / "run_comercial_open_day_sync_worker.py"
            )
            if not script.is_file():
                raise RuntimeError(
                    "COMERCIAL_OPEN_DAY_SYNC_SCRIPT_NOT_FOUND"
                )

            backend = ROOT / "backend"
            execution = run(
                [
                    PYTHON_BIN,
                    str(script),
                    "--fecha",
                    fecha_operacion,
                ],
                cwd=ROOT,
                timeout=MAX_SECONDS,
                env_extra={
                    **load_backend_runtime_env(),
                    "PYTHONPATH": str(backend),
                },
            )

            summary = {}
            for raw_line in reversed(
                (execution.stdout or "").splitlines()
            ):
                try:
                    candidate = json.loads(raw_line)
                except Exception:
                    continue
                if (
                    isinstance(candidate, dict)
                    and candidate.get("event")
                    == "comercial_open_day_summary"
                ):
                    summary = candidate
                    break

            result["operation"] = (
                COMERCIAL_OPEN_DAY_SYNC_MODE
            )
            result["fecha_operacion"] = fecha_operacion
            result["canonical_sql_mutation"] = True
            result["operation_output"] = (
                execution.stdout or ""
            )[-20000:]
            result["operation_summary"] = summary
            result["files_changed"] = []

            failed_units = int(
                summary.get("unidades_fallidas") or 0
            )
            processed_units = int(
                summary.get("unidades_procesadas") or 0
            )
            if (
                execution.returncode != 0
                or processed_units <= 0
                or failed_units > 0
            ):
                result["blockers"].append(
                    "comercial_open_day_sync_failed:"
                    f"rc={execution.returncode}:"
                    f"processed={processed_units}:"
                    f"failed={failed_units}"
                )

            check_results = []
            if not result["blockers"]:
                for check in checks:
                    check_result = run_check(
                        ROOT,
                        check,
                    )
                    check_results.append(check_result)
                    if check_result["status"] != "PASS":
                        result["blockers"].append(
                            "check_failed:sql_readonly_audit"
                        )
                        break

            result["checks"] = check_results
            if _native_decision_contract_required(job):
                _promote_native_decision_from_semantic_extract(result, check_results)
            result["tests"] = (
                "PASS"
                if (
                    not result["blockers"]
                    and check_results
                    and all(
                        item["status"] == "PASS"
                        for item in check_results
                    )
                )
                else "FAIL"
            )
            result["quality_gate"] = (
                "PASS"
                if not result["blockers"]
                else "FAIL"
            )

            if not result["blockers"]:
                result["status"] = "OPERATIONAL_COMPLETE"
                result["percent_complete"] = 100
                result["certification"] = (
                    "CERTIFIED_OPERATIONAL"
                )
                result["summary_es"] = (
                    "El Worker forzo el sincronizador canonico "
                    "sync_comercial_abiertas_v2 para la fecha "
                    "autorizada, proceso las unidades activas, "
                    "certifico el snapshot con SQL de solo lectura "
                    "y no toco Produccion."
                )
            else:
                result["status"] = "BLOCKED"
                result["percent_complete"] = 0
                result["certification"] = "NOT_CERTIFIED"
            return 0

        if mode == COMERCIAL_RANGE_RESYNC_MODE:
            if expected_base and expected_base != current_head:
                raise RuntimeError(f"BASE_SHA_MISMATCH_OPERATIONAL_MODE:expected={expected_base}:actual={current_head}")
            if job.get("actions") not in (None, []):
                raise RuntimeError("COMERCIAL_RANGE_RESYNC_ACTIONS_FORBIDDEN")
            units = job.get("units", [])
            if not isinstance(units, list) or not units or len(units) > 32 or not all(isinstance(u, str) and UNIT_CODE_RE.fullmatch(u.strip()) for u in units):
                raise RuntimeError("COMERCIAL_RANGE_RESYNC_UNITS_INVALID")
            fecha_inicio = str(job.get("fecha_inicio") or "")
            fecha_fin = str(job.get("fecha_fin") or "")
            if not DATE_RE.fullmatch(fecha_inicio) or not DATE_RE.fullmatch(fecha_fin):
                raise RuntimeError("COMERCIAL_RANGE_RESYNC_DATES_INVALID")
            inicio_dt = datetime.strptime(fecha_inicio, "%Y-%m-%d")
            fin_dt = datetime.strptime(fecha_fin, "%Y-%m-%d")
            dias = (fin_dt - inicio_dt).days + 1
            if dias < 1 or dias > 31:
                raise RuntimeError("COMERCIAL_RANGE_RESYNC_DATE_RANGE_INVALID")
            dry_run = job.get("dry_run", True)
            if not isinstance(dry_run, bool):
                raise RuntimeError("COMERCIAL_RANGE_RESYNC_DRY_RUN_INVALID")
            if dry_run is False and job.get("confirm_comercial_range_resync") is not True:
                raise RuntimeError("COMERCIAL_RANGE_RESYNC_CONFIRMATION_REQUIRED")
            checks = job.get("checks") or []
            if not checks and job.get("audit_profile"):
                checks = build_comercial_audit_checks(job)
            if not checks or any(not isinstance(c, dict) or c.get("type") != "sql_readonly_audit" for c in checks):
                raise RuntimeError("COMERCIAL_RANGE_RESYNC_SQL_AUDIT_REQUIRED")
            script = ROOT / "backend" / "scripts" / "resync_comercial_range_worker.py"
            if not script.is_file():
                raise RuntimeError("COMERCIAL_RANGE_RESYNC_SCRIPT_NOT_FOUND")

            normalized_units = [u.strip().upper() for u in units]
            backend = ROOT / "backend"
            unit_results = []
            operation_outputs = []
            failed_units = []

            for unit in normalized_units:
                cmd = [PYTHON_BIN, str(script), "--unidad", unit, "--fecha-inicio", fecha_inicio, "--fecha-fin", fecha_fin]
                if dry_run is False:
                    cmd.append("--commit")
                execution = run(
                    cmd,
                    cwd=ROOT,
                    timeout=SOFTRESTAURANT_RESYNC_MAX_SECONDS,
                    env_extra={**load_backend_runtime_env(), "PYTHONPATH": str(backend)},
                )
                summary = {}
                for raw_line in reversed((execution.stdout or "").splitlines()):
                    try:
                        candidate = json.loads(raw_line)
                    except Exception:
                        continue
                    if isinstance(candidate, dict) and candidate.get("event") == "comercial_range_summary":
                        summary = candidate
                        break
                unit_results.append({
                    "unidad": unit,
                    "returncode": execution.returncode,
                    "success": bool(summary.get("success")),
                    "header_success": bool(summary.get("header_success")),
                    "detail_success": bool(summary.get("detail_success")),
                    "records_processed": int(summary.get("records_processed") or 0),
                    "records_inserted": int(summary.get("records_inserted") or 0),
                    "records_updated": int(summary.get("records_updated") or 0),
                    "records_skipped": int(summary.get("records_skipped") or 0),
                    "records_errored": int(summary.get("records_errored") or 0),
                    "stage": summary.get("stage"),
                    "warning": str(summary.get("warning") or ""),
                })
                operation_outputs.append(f"===== {unit} =====\n{(execution.stdout or '')[-12000:]}")
                if execution.returncode != 0:
                    failed_units.append(unit)

            result["operation"] = COMERCIAL_RANGE_RESYNC_MODE
            result["dry_run"] = dry_run
            result["units"] = normalized_units
            result["canonical_sql_mutation"] = not dry_run
            result["operation_output"] = "\n".join(operation_outputs)[-40000:]
            result["operation_summary"] = {
                "fecha_inicio": fecha_inicio,
                "fecha_fin": fecha_fin,
                "unidades": unit_results,
                "unidades_total": len(normalized_units),
                "unidades_ok": len(normalized_units) - len(failed_units),
                "unidades_fallidas": failed_units,
            }
            result["files_changed"] = []
            if failed_units:
                result["blockers"].append(
                    "comercial_range_resync_failed_units:" + ",".join(failed_units)
                )

            check_results = []
            if not result["blockers"]:
                for check in checks:
                    check_result = run_check(ROOT, check)
                    check_results.append(check_result)
                    if check_result["status"] != "PASS":
                        result["blockers"].append("check_failed:sql_readonly_audit")
                        break
            result["checks"] = check_results
            if _native_decision_contract_required(job):
                _promote_native_decision_from_semantic_extract(result, check_results)
            result["tests"] = "PASS" if not failed_units and check_results and all(x["status"] == "PASS" for x in check_results) else "FAIL"
            result["quality_gate"] = "PASS" if not result["blockers"] else "FAIL"
            if not result["blockers"]:
                result["status"] = "OPERATIONAL_COMPLETE"
                result["percent_complete"] = 100
                result["certification"] = "CERTIFIED_OPERATIONAL"
                result["summary_es"] = "El Worker ejecuto la re-sincronizacion comercial cerrada para todas las unidades y el rango autorizados usando el handler oficial; proceso cada sucursal de forma secuencial, valido header KPI y detalle ISCAM y certifico el bloque con SQL de solo lectura. No toco Produccion."
            else:
                result["status"] = "BLOCKED"
                result["percent_complete"] = int(100 * (len(normalized_units) - len(failed_units)) / len(normalized_units))
                result["certification"] = "NOT_CERTIFIED"
            return 0

        if mode == ISCAM_DETAIL_BACKFILL_MODE:
            if expected_base and expected_base != current_head:
                raise RuntimeError(f"BASE_SHA_MISMATCH_OPERATIONAL_MODE:expected={expected_base}:actual={current_head}")
            if job.get("actions") not in (None, []):
                raise RuntimeError("ISCAM_DETAIL_BACKFILL_ACTIONS_FORBIDDEN")
            units = job.get("units", [])
            if not isinstance(units, list) or not units or len(units) > 32 or not all(isinstance(u, str) and UNIT_CODE_RE.fullmatch(u.strip()) for u in units):
                raise RuntimeError("ISCAM_DETAIL_BACKFILL_UNITS_INVALID")
            fecha_inicio = str(job.get("fecha_inicio") or "")
            fecha_fin = str(job.get("fecha_fin") or "")
            if not DATE_RE.fullmatch(fecha_inicio) or not DATE_RE.fullmatch(fecha_fin):
                raise RuntimeError("ISCAM_DETAIL_BACKFILL_DATES_INVALID")
            inicio_dt = datetime.strptime(fecha_inicio, "%Y-%m-%d")
            fin_dt = datetime.strptime(fecha_fin, "%Y-%m-%d")
            if fin_dt <= inicio_dt:
                raise RuntimeError("ISCAM_DETAIL_BACKFILL_DATE_RANGE_INVALID")
            dry_run = job.get("dry_run", True)
            if not isinstance(dry_run, bool):
                raise RuntimeError("ISCAM_DETAIL_BACKFILL_DRY_RUN_INVALID")
            if dry_run is False and job.get("confirm_detail_backfill") is not True:
                raise RuntimeError("ISCAM_DETAIL_BACKFILL_CONFIRMATION_REQUIRED")
            checks = job.get("checks") or []
            if not checks or any(not isinstance(c, dict) or c.get("type") != "sql_readonly_audit" for c in checks):
                raise RuntimeError("ISCAM_DETAIL_BACKFILL_SQL_AUDIT_REQUIRED")
            script = ROOT / "backend" / "scripts" / "backfill_detalle_producto_pendientes.py"
            if not script.is_file():
                raise RuntimeError("ISCAM_DETAIL_BACKFILL_SCRIPT_NOT_FOUND")
            cmd = [PYTHON_BIN, str(script), "--fecha-inicio", fecha_inicio, "--fecha-fin", fecha_fin]
            for unit in units:
                cmd.extend(["--unidad", unit.strip().upper()])
            if dry_run is False:
                cmd.append("--commit")
            backend = ROOT / "backend"
            execution = run(cmd, cwd=ROOT, timeout=SOFTRESTAURANT_RESYNC_MAX_SECONDS, env_extra={**load_backend_runtime_env(), "PYTHONPATH": str(backend)})
            result["operation"] = ISCAM_DETAIL_BACKFILL_MODE
            result["dry_run"] = dry_run
            result["units"] = [u.strip().upper() for u in units]
            result["fecha_inicio"] = fecha_inicio
            result["fecha_fin"] = fecha_fin
            result["operation_output"] = execution.stdout[-20000:]
            result["operation_summary"] = summarize_iscam_detail_backfill_output(execution.stdout or "")
            result["files_changed"] = []
            if execution.returncode != 0:
                result["blockers"].append(f"iscam_detail_backfill_failed:rc={execution.returncode}")
            check_results = []
            if not result["blockers"]:
                for check in checks:
                    check_result = run_check(ROOT, check)
                    check_results.append(check_result)
                    if check_result["status"] != "PASS":
                        result["blockers"].append("check_failed:sql_readonly_audit")
                        break
            result["checks"] = check_results
            if _native_decision_contract_required(job):
                _promote_native_decision_from_semantic_extract(result, check_results)
            result["tests"] = "PASS" if check_results and all(x["status"] == "PASS" for x in check_results) else "FAIL"
            result["quality_gate"] = "PASS" if not result["blockers"] else "FAIL"
            if not result["blockers"]:
                result["status"] = "OPERATIONAL_COMPLETE"
                result["percent_complete"] = 100
                result["certification"] = "CERTIFIED_OPERATIONAL"
                result["summary_es"] = "El Worker ejecuto el backfill cerrado de detalle ISCAM para las unidades y fechas autorizadas y certifico el resultado con SQL de solo lectura. No acepto shell, rutas ni comandos externos y no toco Produccion."
            else:
                result["percent_complete"] = 0
                result["certification"] = "NOT_CERTIFIED"
            return 0

        if mode == ISCAM_PAYMENTS_ONLY_RESYNC_MODE:
            if expected_base and expected_base != current_head:
                raise RuntimeError(f"BASE_SHA_MISMATCH_OPERATIONAL_MODE:expected={expected_base}:actual={current_head}")
            if job.get("actions") not in (None, []):
                raise RuntimeError("ISCAM_PAYMENTS_ONLY_ACTIONS_FORBIDDEN")
            units = job.get("units", [])
            if not isinstance(units, list) or len(units) != 1 or not all(isinstance(u, str) and UNIT_CODE_RE.fullmatch(u.strip()) for u in units):
                raise RuntimeError("ISCAM_PAYMENTS_ONLY_EXACTLY_ONE_UNIT_REQUIRED")
            fecha_inicio = str(job.get("fecha_inicio") or "")
            fecha_fin = str(job.get("fecha_fin") or "")
            if not DATE_RE.fullmatch(fecha_inicio) or not DATE_RE.fullmatch(fecha_fin):
                raise RuntimeError("ISCAM_PAYMENTS_ONLY_DATES_INVALID")
            inicio_dt = datetime.strptime(fecha_inicio, "%Y-%m-%d")
            fin_dt = datetime.strptime(fecha_fin, "%Y-%m-%d")
            if fin_dt <= inicio_dt:
                raise RuntimeError("ISCAM_PAYMENTS_ONLY_DATE_RANGE_INVALID")
            dry_run = job.get("dry_run", True)
            if not isinstance(dry_run, bool):
                raise RuntimeError("ISCAM_PAYMENTS_ONLY_DRY_RUN_INVALID")
            if dry_run is False and job.get("confirm_payments_only_resync") is not True:
                raise RuntimeError("ISCAM_PAYMENTS_ONLY_CONFIRMATION_REQUIRED")
            checks = job.get("checks") or []
            if not checks or any(not isinstance(c, dict) or c.get("type") != "sql_readonly_audit" for c in checks):
                raise RuntimeError("ISCAM_PAYMENTS_ONLY_SQL_AUDIT_REQUIRED")
            script = ROOT / "backend" / "scripts" / "resync_iscam_pagos_unidad.py"
            if not script.is_file():
                raise RuntimeError("ISCAM_PAYMENTS_ONLY_SCRIPT_NOT_FOUND")
            unit = units[0].strip().upper()
            cmd = [PYTHON_BIN, str(script), "--unit", unit, "--fi", fecha_inicio, "--ff", fecha_fin]
            if dry_run is False:
                cmd.append("--execute")
            backend = ROOT / "backend"
            execution = run(cmd, cwd=ROOT, timeout=SOFTRESTAURANT_RESYNC_MAX_SECONDS, env_extra={**load_backend_runtime_env(), "PYTHONPATH": str(backend)})
            result["operation"] = ISCAM_PAYMENTS_ONLY_RESYNC_MODE
            result["dry_run"] = dry_run
            result["units"] = [unit]
            result["fecha_inicio"] = fecha_inicio
            result["fecha_fin"] = fecha_fin
            result["canonical_sql_mutation"] = not dry_run
            result["operation_output"] = execution.stdout[-20000:]
            result["files_changed"] = []
            if execution.returncode != 0:
                result["blockers"].append(f"iscam_payments_only_resync_failed:rc={execution.returncode}")
            check_results = []
            if not result["blockers"]:
                for check in checks:
                    check_result = run_check(ROOT, check)
                    check_results.append(check_result)
                    if check_result["status"] != "PASS":
                        result["blockers"].append("check_failed:sql_readonly_audit")
                        break
            result["checks"] = check_results
            if _native_decision_contract_required(job):
                _promote_native_decision_from_semantic_extract(result, check_results)
            result["tests"] = "PASS" if check_results and all(x["status"] == "PASS" for x in check_results) else "FAIL"
            result["quality_gate"] = "PASS" if not result["blockers"] else "FAIL"
            if not result["blockers"]:
                result["status"] = "OPERATIONAL_COMPLETE"
                result["percent_complete"] = 100
                result["certification"] = "CERTIFIED_OPERATIONAL"
                result["summary_es"] = "El Worker resincronizo exclusivamente Pagos por Ticket para una unidad y rango autorizados y certifico el resultado con SQL de solo lectura. No modifico Sync_Sales, Cuentas, Comandas, Cortes ni Produccion."
            else:
                result["percent_complete"] = 0
                result["certification"] = "NOT_CERTIFIED"
            return 0

        if mode == SERVER_REGISTRY_METADATA_UPDATE_MODE:
            if expected_base and expected_base != current_head:
                raise RuntimeError(f"BASE_SHA_MISMATCH_OPERATIONAL_MODE:expected={expected_base}:actual={current_head}")
            if job.get("actions") not in (None, []):
                raise RuntimeError("SERVER_REGISTRY_METADATA_UPDATE_ACTIONS_FORBIDDEN")
            for forbidden_field in ("sql", "command", "shell", "script", "path", "password", "secret", "username"):
                if job.get(forbidden_field) is not None:
                    raise RuntimeError(f"SERVER_REGISTRY_METADATA_UPDATE_FORBIDDEN_FIELD:{forbidden_field}")
            server_id = str(job.get("server_id") or "").strip()
            database_name = str(job.get("database_name") or "").strip()
            disable_operations = job.get("disable_operations") is True
            if not re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", server_id):
                raise RuntimeError("SERVER_REGISTRY_METADATA_UPDATE_SERVER_ID_INVALID")
            if database_name and not re.fullmatch(r"[A-Za-z0-9_]{1,128}", database_name):
                raise RuntimeError("SERVER_REGISTRY_METADATA_UPDATE_DATABASE_NAME_INVALID")
            if not database_name and not disable_operations:
                raise RuntimeError("SERVER_REGISTRY_METADATA_UPDATE_CHANGE_REQUIRED")
            if job.get("confirm_server_registry_metadata_update") is not True:
                raise RuntimeError("SERVER_REGISTRY_METADATA_UPDATE_CONFIRMATION_REQUIRED")
            preflight_profile = str(job.get("preflight_audit_profile") or "").strip()
            post_profile = str(job.get("post_audit_profile") or "").strip()
            if not is_allowed_readonly_audit_profile(preflight_profile):
                raise RuntimeError("SERVER_REGISTRY_METADATA_UPDATE_PREFLIGHT_PROFILE_REQUIRED")
            if not is_allowed_readonly_audit_profile(post_profile):
                raise RuntimeError("SERVER_REGISTRY_METADATA_UPDATE_POST_PROFILE_REQUIRED")
            if job.get("preflight_checks") not in (None, []) or job.get("checks") not in (None, []):
                raise RuntimeError("SERVER_REGISTRY_METADATA_UPDATE_INLINE_SQL_FORBIDDEN")
            preflight_checks = build_readonly_audit_checks(preflight_profile)
            preflight_results = []
            for check in preflight_checks:
                check_result = run_check(ROOT, check)
                preflight_results.append(check_result)
                if check_result["status"] != "PASS":
                    result["blockers"].append("check_failed:server_registry_metadata_preflight")
                    break
            result["preflight_checks"] = preflight_results
            script = ROOT / "backend" / "scripts" / "update_server_registry_metadata.py"
            if not script.is_file():
                raise RuntimeError("SERVER_REGISTRY_METADATA_UPDATE_SCRIPT_NOT_FOUND")
            backend = ROOT / "backend"
            if not result["blockers"]:
                execution = run(
                    [PYTHON_BIN, str(script), "--server-id", server_id] + (["--database-name", database_name] if database_name else []) + (["--disable-operations"] if disable_operations else []) + ["--confirm"],
                    cwd=ROOT,
                    timeout=MAX_SECONDS,
                    env_extra={**load_backend_runtime_env(), "PYTHONPATH": str(backend)},
                )
                result["operation"] = SERVER_REGISTRY_METADATA_UPDATE_MODE
                result["canonical_sql_mutation"] = True
                result["operation_output"] = (execution.stdout or "")[-12000:]
                if execution.returncode != 0:
                    result["blockers"].append(f"server_registry_metadata_update_failed:rc={execution.returncode}")
            result["files_changed"] = []
            checks = build_readonly_audit_checks(post_profile)
            check_results = []
            if not result["blockers"]:
                if not checks:
                    result["blockers"].append("SERVER_REGISTRY_METADATA_UPDATE_POST_AUDIT_REQUIRED")
                else:
                    for check in checks:
                        check_result = run_check(ROOT, check)
                        check_results.append(check_result)
                        if check_result["status"] != "PASS":
                            result["blockers"].append("check_failed:server_registry_metadata_post_audit")
                            break
            result["checks"] = check_results
            if _native_decision_contract_required(job):
                _promote_native_decision_from_semantic_extract(result, check_results)
            result["tests"] = "PASS" if (preflight_results and check_results and all(x["status"] == "PASS" for x in preflight_results + check_results)) else "FAIL"
            result["quality_gate"] = "PASS" if not result["blockers"] else "FAIL"
            if not result["blockers"]:
                result["status"] = "OPERATIONAL_COMPLETE"
                result["percent_complete"] = 100
                result["certification"] = "CERTIFIED_OPERATIONAL"
                result["summary_es"] = "El Worker actualizo exclusivamente metadata permitida de Servidores_Conexiones mediante server_registry, con preflight y post-audit SQL de solo lectura, sin SQL inline, secretos ni Produccion."
            else:
                result["percent_complete"] = 0
                result["certification"] = "NOT_CERTIFIED"
            return 0

        if mode == API_LOCAL_HEALTH_TEST_MODE:
            if expected_base and expected_base != current_head:
                raise RuntimeError(f"BASE_SHA_MISMATCH_OPERATIONAL_MODE:expected={expected_base}:actual={current_head}")
            if job.get("actions") not in (None, []):
                raise RuntimeError("API_LOCAL_HEALTH_TEST_ACTIONS_FORBIDDEN")
            for forbidden_field in ("sql", "command", "shell", "script", "path", "url", "api_key", "password", "secret", "username"):
                if job.get(forbidden_field) is not None:
                    raise RuntimeError(f"API_LOCAL_HEALTH_TEST_FORBIDDEN_FIELD:{forbidden_field}")
            connection_ids = [str(value).strip() for value in (job.get("connection_ids") or [])]
            uuid_re = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
            if (
                not connection_ids
                or len(connection_ids) > 8
                or not all(uuid_re.fullmatch(value) for value in connection_ids)
                or len({value.lower() for value in connection_ids}) != len(connection_ids)
            ):
                raise RuntimeError("API_LOCAL_HEALTH_TEST_CONNECTION_IDS_INVALID")
            if job.get("confirm_api_local_health_test") is not True:
                raise RuntimeError("API_LOCAL_HEALTH_TEST_CONFIRMATION_REQUIRED")
            preflight_profile = str(job.get("preflight_audit_profile") or "").strip()
            post_profile = str(job.get("post_audit_profile") or "").strip()
            if not is_allowed_readonly_audit_profile(preflight_profile):
                raise RuntimeError("API_LOCAL_HEALTH_TEST_PREFLIGHT_PROFILE_REQUIRED")
            if not is_allowed_readonly_audit_profile(post_profile):
                raise RuntimeError("API_LOCAL_HEALTH_TEST_POST_PROFILE_REQUIRED")
            if job.get("preflight_checks") not in (None, []) or job.get("checks") not in (None, []):
                raise RuntimeError("API_LOCAL_HEALTH_TEST_INLINE_SQL_FORBIDDEN")

            preflight_checks = build_readonly_audit_checks(preflight_profile)
            preflight_results = []
            for check in preflight_checks:
                check_result = run_check(ROOT, check)
                preflight_results.append(check_result)
                if check_result["status"] != "PASS":
                    result["blockers"].append("check_failed:api_local_health_test_preflight")
                    break
            result["preflight_checks"] = preflight_results
            result["operation"] = API_LOCAL_HEALTH_TEST_MODE
            result["canonical_health_mutation"] = True
            result["files_changed"] = []
            health_results = []

            if not result["blockers"]:
                backend = ROOT / "backend"
                backend_text = str(backend)
                if backend_text not in sys.path:
                    sys.path.insert(0, backend_text)
                for key, value in load_backend_runtime_env().items():
                    os.environ.setdefault(key, value)
                import asyncio
                from modules.api_connections.repository import test_api_connection_health

                for connection_id in connection_ids:
                    try:
                        raw = asyncio.run(test_api_connection_health(api_id=connection_id))
                        health_results.append({
                            "connection_id": connection_id,
                            "success": bool(raw.get("success")),
                            "status_code": raw.get("status_code"),
                            "response_time_ms": raw.get("response_time_ms"),
                            "health_persisted": bool(raw.get("health_persisted")),
                            "error_class": None if raw.get("success") else (
                                "HTTP_ERROR" if raw.get("status_code") else "CONNECTION_ERROR"
                            ),
                        })
                    except Exception as exc:
                        health_results.append({
                            "connection_id": connection_id,
                            "success": False,
                            "status_code": None,
                            "response_time_ms": None,
                            "health_persisted": False,
                            "error_class": type(exc).__name__,
                        })
                        result["blockers"].append(
                            f"api_local_health_test_exception:{connection_id}:{type(exc).__name__}"
                        )

            result["health_tests"] = health_results
            checks = build_readonly_audit_checks(post_profile)
            check_results = []
            if not result["blockers"]:
                for check in checks:
                    check_result = run_check(ROOT, check)
                    check_results.append(check_result)
                    if check_result["status"] != "PASS":
                        result["blockers"].append("check_failed:api_local_health_test_post_audit")
                        break
            result["checks"] = check_results
            if _native_decision_contract_required(job):
                _promote_native_decision_from_semantic_extract(result, check_results)

            post_health_ids = set()
            for check_result in check_results:
                payload = check_result.get("sql_evidence") if isinstance(check_result, dict) else None
                if not isinstance(payload, dict):
                    continue
                for entry in payload.get("evidence") or []:
                    if not isinstance(entry, dict):
                        continue
                    columns = [str(value) for value in (entry.get("columns") or [])]
                    if "connection_id" not in columns:
                        continue
                    if not any(name in columns for name in ("EstadoConexion", "UltimaPruebaUTC", "FechaActualizacionUTC")):
                        continue
                    idx = columns.index("connection_id")
                    for row in entry.get("rows") or []:
                        if isinstance(row, list) and idx < len(row) and row[idx]:
                            post_health_ids.add(str(row[idx]).strip().lower())

            expected_health_ids = {value.lower() for value in connection_ids}
            post_audit_complete = post_health_ids == expected_health_ids
            if not post_audit_complete:
                result["blockers"].append("API_LOCAL_HEALTH_TEST_POST_AUDIT_INCOMPLETE")

            persisted_all = (
                len(health_results) == len(connection_ids)
                and all(item.get("health_persisted") for item in health_results)
            )
            result["tests"] = "PASS" if (
                preflight_results
                and check_results
                and all(item["status"] == "PASS" for item in preflight_results + check_results)
                and persisted_all
                and post_audit_complete
            ) else "FAIL"
            result["quality_gate"] = "PASS" if not result["blockers"] and persisted_all and post_audit_complete else "FAIL"
            if not result["blockers"] and persisted_all and post_audit_complete:
                result["status"] = "OPERATIONAL_COMPLETE"
                result["percent_complete"] = 100
                result["certification"] = "CERTIFIED_OPERATIONAL"
                result["summary_es"] = "El Worker probo exclusivamente conexiones API_LOCAL canonicas por connection_id, persistio health en la tabla existente y certifico el estado con auditorias de solo lectura. No ejecuto sync, no expuso secretos y no toco Produccion."
            else:
                result["percent_complete"] = 0
                result["certification"] = "NOT_CERTIFIED"
            return 0

        if mode == WORKER_SQL_BACKFILL_DEVELOPMENT_MODE:
            if expected_base and expected_base != current_head:
                raise RuntimeError(f"BASE_SHA_MISMATCH_OPERATIONAL_MODE:expected={expected_base}:actual={current_head}")
            if job.get("actions") not in (None, []):
                raise RuntimeError("WORKER_SQL_BACKFILL_ACTIONS_FORBIDDEN")
            for forbidden_field in ("sql", "command", "shell", "script", "path"):
                if job.get(forbidden_field) is not None:
                    raise RuntimeError(f"WORKER_SQL_BACKFILL_FORBIDDEN_FIELD:{forbidden_field}")
            if job.get("confirm_sql_backfill") is not True:
                raise RuntimeError("WORKER_SQL_BACKFILL_CONFIRMATION_REQUIRED")
            batch_size = job.get("batch_size", 200)
            if not isinstance(batch_size, int) or isinstance(batch_size, bool) or batch_size < 1 or batch_size > 1000:
                raise RuntimeError("WORKER_SQL_BACKFILL_BATCH_SIZE_INVALID")
            preflight_profile = str(job.get("preflight_audit_profile") or "").strip()
            post_profile = str(job.get("post_audit_profile") or "").strip()
            if not preflight_profile or not is_allowed_readonly_audit_profile(preflight_profile):
                raise RuntimeError("WORKER_SQL_BACKFILL_PREFLIGHT_PROFILE_REQUIRED")
            if not post_profile or not is_allowed_readonly_audit_profile(post_profile):
                raise RuntimeError("WORKER_SQL_BACKFILL_POST_PROFILE_REQUIRED")
            if job.get("preflight_checks") not in (None, []) or job.get("checks") not in (None, []):
                raise RuntimeError("WORKER_SQL_BACKFILL_INLINE_SQL_FORBIDDEN")
            preflight_checks = build_readonly_audit_checks(preflight_profile)
            checks = build_readonly_audit_checks(post_profile)
            preflight_results = []
            for check in preflight_checks:
                check_result = run_check(ROOT, check)
                preflight_results.append(check_result)
                if check_result["status"] != "PASS":
                    result["blockers"].append("check_failed:worker_sql_backfill_preflight")
                    break
            result["preflight_checks"] = preflight_results
            result["operation"] = WORKER_SQL_BACKFILL_DEVELOPMENT_MODE
            result["canonical_sql_mutation"] = True
            result["files_changed"] = []
            if result["blockers"]:
                result["checks"] = []
                result["tests"] = "FAIL"
                result["quality_gate"] = "FAIL"
                result["percent_complete"] = 0
                result["certification"] = "NOT_CERTIFIED"
                return 0
            helper = ROOT / "tools" / "mirror_sync" / "worker_sql_projection.py"
            if not helper.is_file():
                raise RuntimeError("WORKER_SQL_PROJECTION_HELPER_NOT_FOUND")
            backend = ROOT / "backend"
            backfill_cmd = [
                PYTHON_BIN,
                str(helper),
                "--confirm",
                "--batch-size",
                str(batch_size),
                "--verify-idempotency",
            ]
            execution = run(
                backfill_cmd,
                cwd=ROOT,
                timeout=MAX_SECONDS,
                env_extra={**load_backend_runtime_env(), "PYTHONPATH": f"{ROOT}:{backend}"},
            )
            raw_backfill_output = execution.stdout or ""
            result["operation_output"] = raw_backfill_output[-12000:]
            safe_backfill_summary = {"returncode": execution.returncode}
            for raw_line in reversed(raw_backfill_output.splitlines()):
                try:
                    payload = json.loads(raw_line)
                except (json.JSONDecodeError, TypeError):
                    continue
                if isinstance(payload, dict) and payload.get("status") in {"PASS", "FAIL"}:
                    for safe_key in (
                        "status",
                        "mode",
                        "database",
                        "server_name",
                        "login_name",
                        "batch_size",
                        "counts_before",
                        "counts_after_pass1",
                        "counts_after_pass2",
                        "jobs_reconciled",
                        "incidents_reconciled",
                        "capabilities_reconciled",
                        "rejected_count",
                        "inconsistent_count",
                        "idempotency_verified",
                        "idempotency_delta",
                    ):
                        if safe_key in payload:
                            safe_backfill_summary[safe_key] = payload[safe_key]
                    break
            result["operation_summary"] = safe_backfill_summary
            if execution.returncode != 0 or safe_backfill_summary.get("status") != "PASS":
                result["blockers"].append(f"worker_sql_backfill_failed:rc={execution.returncode}")
            check_results = []
            if not result["blockers"]:
                for check in checks:
                    check_result = run_check(ROOT, check)
                    check_results.append(check_result)
                    if check_result["status"] != "PASS":
                        result["blockers"].append("check_failed:worker_sql_backfill_post_audit")
                        break
            result["checks"] = check_results
            _promote_native_decision_from_semantic_extract(result, check_results)
            result["tests"] = "PASS" if (preflight_results and check_results and all(x["status"] == "PASS" for x in preflight_results + check_results)) else "FAIL"
            result["quality_gate"] = "PASS" if not result["blockers"] else "FAIL"
            if not result["blockers"]:
                result["status"] = "OPERATIONAL_COMPLETE"
                result["percent_complete"] = 100
                result["certification"] = "CERTIFIED_OPERATIONAL"
                result["summary_es"] = "El Worker ejecuto preflight SQL HRLectura, backfill historico por lotes e idempotente via SPs estrechos en Desarrollo y post-audit SQL HRLectura. Produccion no fue tocada."
            else:
                result["percent_complete"] = 0
                result["certification"] = "NOT_CERTIFIED"
            return 0

        if mode == SQL_MIGRATION_DEVELOPMENT_MODE:
            if expected_base and expected_base != current_head:
                raise RuntimeError(f"BASE_SHA_MISMATCH_OPERATIONAL_MODE:expected={expected_base}:actual={current_head}")
            if job.get("actions") not in (None, []):
                raise RuntimeError("SQL_MIGRATION_ACTIONS_FORBIDDEN")
            for forbidden_field in ("sql", "command", "shell", "script", "path"):
                if job.get(forbidden_field) is not None:
                    raise RuntimeError(f"SQL_MIGRATION_FORBIDDEN_FIELD:{forbidden_field}")
            migration_path = str(job.get("migration_path") or "")
            migration_parts = Path(migration_path).parts
            if (
                not migration_path
                or Path(migration_path).is_absolute()
                or ".." in migration_parts
                or len(migration_parts) < 4
                or migration_parts[:3] != ("backend", "database", "migrations")
                or not migration_path.lower().endswith(".sql")
            ):
                raise RuntimeError("SQL_MIGRATION_PATH_INVALID")
            migration_sha256 = str(job.get("migration_sha256") or "").lower()
            if not re.fullmatch(r"[0-9a-f]{64}", migration_sha256):
                raise RuntimeError("SQL_MIGRATION_SHA256_INVALID")
            if job.get("confirm_sql_migration") is not True:
                raise RuntimeError("SQL_MIGRATION_CONFIRMATION_REQUIRED")
            use_existing_sql_writer = False
            preflight_profile = str(job.get("preflight_audit_profile") or "").strip()
            post_profile = str(job.get("post_audit_profile") or "").strip()
            if not preflight_profile or not is_allowed_readonly_audit_profile(preflight_profile):
                raise RuntimeError("SQL_MIGRATION_PREFLIGHT_PROFILE_REQUIRED")
            if not post_profile or not is_allowed_readonly_audit_profile(post_profile):
                raise RuntimeError("SQL_MIGRATION_POST_PROFILE_REQUIRED")
            if job.get("preflight_checks") not in (None, []) or job.get("checks") not in (None, []):
                raise RuntimeError("SQL_MIGRATION_INLINE_SQL_FORBIDDEN")
            result["sql_migration_authorization"] = {
                "before_preflight": _revalidate_sql_migration_authorization(
                    job, current_head=current_head, stage="before_preflight",
                ),
            }
            preflight_checks = build_readonly_audit_checks(preflight_profile)
            checks = build_readonly_audit_checks(post_profile)
            preflight_results = []
            for check in preflight_checks:
                check_result = run_check(ROOT, check)
                preflight_results.append(check_result)
                if check_result["status"] != "PASS":
                    result["blockers"].append("check_failed:sql_migration_preflight")
                    break
            result["preflight_checks"] = preflight_results
            result["operation"] = SQL_MIGRATION_DEVELOPMENT_MODE
            result["migration_path"] = migration_path
            result["migration_sha256"] = migration_sha256
            result["canonical_sql_mutation"] = True
            result["files_changed"] = []
            if result["blockers"]:
                result["checks"] = []
                result["tests"] = "FAIL"
                result["quality_gate"] = "FAIL"
                result["percent_complete"] = 0
                result["certification"] = "NOT_CERTIFIED"
                return 0
            helper = ROOT / "tools" / "mirror_sync" / "sql_migration_development.py"
            if not helper.is_file():
                raise RuntimeError("SQL_MIGRATION_HELPER_NOT_FOUND")
            backend = ROOT / "backend"
            migration_cmd = [PYTHON_BIN, str(helper), "--migration-path", migration_path, "--migration-sha256", migration_sha256, "--confirm"]
            result["use_existing_sql_writer"] = use_existing_sql_writer
            migration_env = {**load_backend_runtime_env(), "PYTHONPATH": str(backend)}
            result["sql_migration_authorization"]["before_execute"] = _revalidate_sql_migration_authorization(
                job, current_head=current_head, stage="before_execute",
            )
            execution = run(
                migration_cmd,
                cwd=ROOT,
                timeout=MAX_SECONDS,
                env_extra=migration_env,
            )
            raw_migration_output = execution.stdout or ""
            result["operation_output"] = raw_migration_output[-12000:]
            safe_migration_summary = {"returncode": execution.returncode}
            for raw_line in reversed(raw_migration_output.splitlines()):
                try:
                    payload = json.loads(raw_line)
                except (json.JSONDecodeError, TypeError):
                    continue
                if not isinstance(payload, dict):
                    continue
                status = str(payload.get("status") or "").upper()
                if status in {"PASS", "FAIL"}:
                    safe_migration_summary["status"] = status
                credential_source = str(payload.get("credential_source") or "").strip().lower()
                if credential_source in {"dedicated", "canonical"}:
                    safe_migration_summary["credential_source"] = credential_source
                error = str(payload.get("error") or "")
                if error.startswith("MigrationContractError:"):
                    error_code = error.split(":", 1)[1].split(":", 1)[0]
                    if re.fullmatch(r"[A-Z0-9_]+", error_code):
                        safe_migration_summary["error_code"] = error_code
                if isinstance(payload.get("returncode"), int):
                    safe_migration_summary["returncode"] = payload["returncode"]
                break
            result["operation_summary"] = safe_migration_summary
            if execution.returncode != 0:
                result["blockers"].append(f"sql_migration_failed:rc={execution.returncode}")
            check_results = []
            if not result["blockers"]:
                for check in checks:
                    check_result = run_check(ROOT, check)
                    check_results.append(check_result)
                    if check_result["status"] != "PASS":
                        result["blockers"].append("check_failed:sql_migration_post_audit")
                        break
            result["checks"] = check_results
            if _native_decision_contract_required(job):
                _promote_native_decision_from_semantic_extract(result, check_results)
            result["tests"] = "PASS" if (preflight_results and check_results and all(x["status"] == "PASS" for x in preflight_results + check_results)) else "FAIL"
            result["quality_gate"] = "PASS" if not result["blockers"] else "FAIL"
            if not result["blockers"]:
                result["status"] = "OPERATIONAL_COMPLETE"
                result["percent_complete"] = 100
                result["certification"] = "CERTIFIED_OPERATIONAL"
                result["summary_es"] = "El Worker ejecuto preflight SQL HRLectura, una migracion Development versionada y SHA-bound mediante writer dedicado, y post-audit SQL HRLectura. No acepto SQL inline, shell arbitrario ni toco Produccion."
            else:
                result["percent_complete"] = 0
                result["certification"] = "NOT_CERTIFIED"
            return 0

        if mode == SYNC_HISTORICAL_PARENT_MODE:
            if expected_base and expected_base != current_head:
                raise RuntimeError(
                    f"BASE_SHA_MISMATCH_OPERATIONAL_MODE:"
                    f"expected={expected_base}:actual={current_head}"
                )
            if job.get("actions") not in (None, []):
                raise RuntimeError(
                    "SYNC_HISTORICAL_PARENT_ACTIONS_FORBIDDEN"
                )
            for forbidden_field in (
                "sql",
                "command",
                "shell",
                "script",
                "path",
            ):
                if job.get(forbidden_field) is not None:
                    raise RuntimeError(
                        "SYNC_HISTORICAL_PARENT_FORBIDDEN_FIELD:"
                        + forbidden_field
                    )

            parent_id = job.get("parent_sync_control_id")
            if (
                not isinstance(parent_id, int)
                or isinstance(parent_id, bool)
                or parent_id < 1
            ):
                raise RuntimeError(
                    "SYNC_HISTORICAL_PARENT_CONTROL_ID_INVALID"
                )
            if job.get("confirm_sync_historical_parent") is not True:
                raise RuntimeError(
                    "SYNC_HISTORICAL_PARENT_CONFIRMATION_REQUIRED"
                )

            audit_profile = str(job.get("audit_profile") or "").strip()
            if audit_profile != SYNC_HISTORICAL_PARENT_AUDIT_PROFILE:
                raise RuntimeError(
                    "SYNC_HISTORICAL_PARENT_AUDIT_PROFILE_INVALID"
                )
            if job.get("checks") not in (None, []):
                raise RuntimeError(
                    "SYNC_HISTORICAL_PARENT_INLINE_CHECKS_FORBIDDEN"
                )
            checks = build_comercial_audit_checks(job)
            if not checks:
                raise RuntimeError(
                    "SYNC_HISTORICAL_PARENT_AUDIT_MATERIALIZATION_FAILED"
                )

            script = (
                ROOT
                / "backend"
                / "scripts"
                / "run_sync_historical_parent.py"
            )
            if not script.is_file():
                raise RuntimeError(
                    "SYNC_HISTORICAL_PARENT_SCRIPT_NOT_FOUND"
                )

            backend = ROOT / "backend"
            execution = run(
                [
                    PYTHON_BIN,
                    str(script),
                    "--parent-sync-control-id",
                    str(parent_id),
                ],
                cwd=ROOT,
                timeout=SOFTRESTAURANT_RESYNC_MAX_SECONDS,
                env_extra={
                    **load_backend_runtime_env(),
                    "PYTHONPATH": str(backend),
                },
            )
            result["operation"] = SYNC_HISTORICAL_PARENT_MODE
            result["parent_sync_control_id"] = parent_id
            result["canonical_sql_mutation"] = True
            result["operation_output"] = execution.stdout[-20000:]
            result["files_changed"] = []

            summary = {}
            for raw_line in reversed(
                (execution.stdout or "").splitlines()
            ):
                try:
                    candidate = json.loads(raw_line)
                except Exception:
                    continue
                if (
                    isinstance(candidate, dict)
                    and candidate.get("event")
                    == "sync_historical_parent_summary"
                ):
                    summary = candidate
                    break
            result["operation_summary"] = summary

            if execution.returncode != 0:
                result["blockers"].append(
                    "sync_historical_parent_failed:"
                    f"rc={execution.returncode}"
                )

            check_results = []
            if not result["blockers"]:
                for check in checks:
                    check_result = run_check(ROOT, check)
                    check_results.append(check_result)
                    if check_result["status"] != "PASS":
                        result["blockers"].append(
                            "check_failed:sql_readonly_audit"
                        )
                        break
            result["checks"] = check_results
            if _native_decision_contract_required(job):
                _promote_native_decision_from_semantic_extract(result, check_results)
            result["tests"] = (
                "PASS"
                if check_results
                and all(
                    item["status"] == "PASS"
                    for item in check_results
                )
                else "FAIL"
            )
            result["quality_gate"] = (
                "PASS" if not result["blockers"] else "FAIL"
            )
            if not result["blockers"]:
                result["status"] = "OPERATIONAL_COMPLETE"
                result["percent_complete"] = 100
                result["certification"] = "CERTIFIED_OPERATIONAL"
                result["summary_es"] = (
                    "El Worker Universal V1.2 orquesto el job padre "
                    "historico sobre unidades atomicas persistidas, "
                    "respetando checkpoints, reintentos y detencion segura; "
                    "despues ejecuto auditoria SQL de solo lectura. No "
                    "acepto shell, rutas ni comandos y no toco Produccion."
                )
            else:
                result["percent_complete"] = 0
                result["certification"] = "NOT_CERTIFIED"
            return 0

        if mode == SYNC_HISTORICAL_ATOMIC_MODE:
            if expected_base and expected_base != current_head:
                raise RuntimeError(
                    f"BASE_SHA_MISMATCH_OPERATIONAL_MODE:"
                    f"expected={expected_base}:actual={current_head}"
                )
            if job.get("actions") not in (None, []):
                raise RuntimeError(
                    "SYNC_HISTORICAL_ATOMIC_ACTIONS_FORBIDDEN"
                )
            for forbidden_field in (
                "sql",
                "command",
                "shell",
                "script",
                "path",
            ):
                if job.get(forbidden_field) is not None:
                    raise RuntimeError(
                        "SYNC_HISTORICAL_ATOMIC_FORBIDDEN_FIELD:"
                        + forbidden_field
                    )

            sync_control_id = job.get("sync_control_id")
            if (
                not isinstance(sync_control_id, int)
                or isinstance(sync_control_id, bool)
                or sync_control_id < 1
            ):
                raise RuntimeError(
                    "SYNC_HISTORICAL_ATOMIC_CONTROL_ID_INVALID"
                )
            if job.get("confirm_sync_historical_atomic") is not True:
                raise RuntimeError(
                    "SYNC_HISTORICAL_ATOMIC_CONFIRMATION_REQUIRED"
                )

            audit_profile = str(job.get("audit_profile") or "").strip()
            if audit_profile != SYNC_HISTORICAL_ATOMIC_AUDIT_PROFILE:
                raise RuntimeError(
                    "SYNC_HISTORICAL_ATOMIC_AUDIT_PROFILE_INVALID"
                )
            if job.get("checks") not in (None, []):
                raise RuntimeError(
                    "SYNC_HISTORICAL_ATOMIC_INLINE_CHECKS_FORBIDDEN"
                )
            checks = build_comercial_audit_checks(job)
            if not checks:
                raise RuntimeError(
                    "SYNC_HISTORICAL_ATOMIC_AUDIT_MATERIALIZATION_FAILED"
                )

            script = (
                ROOT
                / "backend"
                / "scripts"
                / "run_sync_historical_atomic.py"
            )
            if not script.is_file():
                raise RuntimeError(
                    "SYNC_HISTORICAL_ATOMIC_SCRIPT_NOT_FOUND"
                )

            backend = ROOT / "backend"
            execution = run(
                [
                    PYTHON_BIN,
                    str(script),
                    "--sync-control-id",
                    str(sync_control_id),
                ],
                cwd=ROOT,
                timeout=SOFTRESTAURANT_RESYNC_MAX_SECONDS,
                env_extra={
                    **load_backend_runtime_env(),
                    "PYTHONPATH": str(backend),
                },
            )
            result["operation"] = SYNC_HISTORICAL_ATOMIC_MODE
            result["sync_control_id"] = sync_control_id
            result["canonical_sql_mutation"] = True
            result["operation_output"] = execution.stdout[-20000:]
            result["files_changed"] = []

            summary = {}
            for raw_line in reversed(
                (execution.stdout or "").splitlines()
            ):
                try:
                    candidate = json.loads(raw_line)
                except Exception:
                    continue
                if (
                    isinstance(candidate, dict)
                    and candidate.get("event")
                    == "sync_historical_atomic_summary"
                ):
                    summary = candidate
                    break
            result["operation_summary"] = summary

            if execution.returncode != 0:
                result["blockers"].append(
                    "sync_historical_atomic_failed:"
                    f"rc={execution.returncode}"
                )

            check_results = []
            if not result["blockers"]:
                for check in checks:
                    check_result = run_check(ROOT, check)
                    check_results.append(check_result)
                    if check_result["status"] != "PASS":
                        result["blockers"].append(
                            "check_failed:sql_readonly_audit"
                        )
                        break
            result["checks"] = check_results
            if _native_decision_contract_required(job):
                _promote_native_decision_from_semantic_extract(result, check_results)
            result["tests"] = (
                "PASS"
                if check_results
                and all(
                    item["status"] == "PASS"
                    for item in check_results
                )
                else "FAIL"
            )
            result["quality_gate"] = (
                "PASS" if not result["blockers"] else "FAIL"
            )
            if not result["blockers"]:
                result["status"] = "OPERATIONAL_COMPLETE"
                result["percent_complete"] = 100
                result["certification"] = "CERTIFIED_OPERATIONAL"
                result["summary_es"] = (
                    "El Worker Universal V1.2 ejecuto una unica unidad "
                    "historica atomica persistida, usando un entrypoint "
                    "cerrado y un adapter backend registrado; despues "
                    "ejecuto auditoria SQL de solo lectura. No acepto "
                    "shell, SQL inline operativo, rutas ni comandos y no "
                    "toco Produccion."
                )
            else:
                result["percent_complete"] = 0
                result["certification"] = "NOT_CERTIFIED"
            return 0

        if mode == MPRO_FULL_HISTORY_MODE:
            if expected_base and expected_base != current_head:
                raise RuntimeError(f"BASE_SHA_MISMATCH_OPERATIONAL_MODE:expected={expected_base}:actual={current_head}")
            if job.get("actions") not in (None, []):
                raise RuntimeError("MPRO_RESYNC_ACTIONS_FORBIDDEN")
            units = job.get("units", [])
            if not isinstance(units, list) or len(units) != 1 or not all(isinstance(u, str) and UNIT_CODE_RE.fullmatch(u.strip()) for u in units):
                raise RuntimeError("MPRO_RESYNC_EXACTLY_ONE_UNIT_REQUIRED")
            dry_run = job.get("dry_run", True)
            if not isinstance(dry_run, bool):
                raise RuntimeError("MPRO_RESYNC_DRY_RUN_INVALID")
            if dry_run is False and job.get("confirm_full_history_resync") is not True:
                raise RuntimeError("MPRO_RESYNC_CONFIRMATION_REQUIRED")
            checks = job.get("checks") or []
            if not checks or any(not isinstance(c, dict) or c.get("type") != "sql_readonly_audit" for c in checks):
                raise RuntimeError("MPRO_RESYNC_SQL_AUDIT_REQUIRED")
            script = ROOT / "backend" / "scripts" / "resync_mpro_full_history.py"
            if not script.is_file():
                raise RuntimeError("MPRO_RESYNC_SCRIPT_NOT_FOUND")
            cmd = [PYTHON_BIN, str(script), "--unit", units[0].strip().upper()]
            if dry_run is False:
                cmd.append("--execute")
            backend = ROOT / "backend"
            execution = run(cmd, cwd=ROOT, timeout=SOFTRESTAURANT_RESYNC_MAX_SECONDS, env_extra={**load_backend_runtime_env(), "PYTHONPATH": str(backend)})
            result["operation"] = MPRO_FULL_HISTORY_MODE
            result["dry_run"] = dry_run
            result["units"] = [units[0].strip().upper()]
            result["canonical_sql_mutation"] = not dry_run
            result["operation_output"] = execution.stdout[-20000:]
            result["files_changed"] = []
            if execution.returncode != 0:
                result["blockers"].append(f"mpro_resync_failed:rc={execution.returncode}")
            check_results = []
            if not result["blockers"]:
                for check in checks:
                    check_result = run_check(ROOT, check)
                    check_results.append(check_result)
                    if check_result["status"] != "PASS":
                        result["blockers"].append("check_failed:sql_readonly_audit")
                        break
            result["checks"] = check_results
            if _native_decision_contract_required(job):
                _promote_native_decision_from_semantic_extract(result, check_results)
            result["tests"] = "PASS" if check_results and all(x["status"] == "PASS" for x in check_results) else "FAIL"
            result["quality_gate"] = "PASS" if not result["blockers"] else "FAIL"
            if not result["blockers"]:
                result["status"] = "OPERATIONAL_COMPLETE"
                result["percent_complete"] = 100
                result["certification"] = "CERTIFIED_OPERATIONAL"
                result["summary_es"] = "El Worker ejecuto la capability cerrada de resync historico MPRO para una sola unidad y certifico el resultado con SQL READ_ONLY. No acepto shell, rutas ni comandos externos y no toco Produccion."
            else:
                result["percent_complete"] = 0
                result["certification"] = "NOT_CERTIFIED"
            return 0

        if mode == SOFTRESTAURANT_FULL_HISTORY_MODE:
            if expected_base and expected_base != current_head:
                raise RuntimeError(f"BASE_SHA_MISMATCH_OPERATIONAL_MODE:expected={expected_base}:actual={current_head}")
            if job.get("actions") not in (None, []):
                raise RuntimeError("SOFTRESTAURANT_RESYNC_ACTIONS_FORBIDDEN")
            units = job.get("units", [])
            if not isinstance(units, list) or len(units) > 32 or not all(isinstance(u, str) and UNIT_CODE_RE.fullmatch(u.strip()) for u in units):
                raise RuntimeError("SOFTRESTAURANT_RESYNC_UNITS_INVALID")
            dry_run = job.get("dry_run", True)
            if not isinstance(dry_run, bool):
                raise RuntimeError("SOFTRESTAURANT_RESYNC_DRY_RUN_INVALID")
            if dry_run is False and job.get("confirm_full_history_resync") is not True:
                raise RuntimeError("SOFTRESTAURANT_RESYNC_CONFIRMATION_REQUIRED")
            checks = job.get("checks") or []
            if not checks or any(not isinstance(c, dict) or c.get("type") != "sql_readonly_audit" for c in checks):
                raise RuntimeError("SOFTRESTAURANT_RESYNC_SQL_AUDIT_REQUIRED")
            script = ROOT / "backend" / "scripts" / "resync_softrestaurant_full_history.py"
            if not script.is_file():
                raise RuntimeError("SOFTRESTAURANT_RESYNC_SCRIPT_NOT_FOUND")
            cmd = [PYTHON_BIN, str(script)]
            if dry_run is False:
                cmd.append("--execute")
            for unit in units:
                cmd.extend(["--unit", unit.strip().upper()])
            backend = ROOT / "backend"
            execution = run(cmd, cwd=ROOT, timeout=SOFTRESTAURANT_RESYNC_MAX_SECONDS, env_extra={**load_backend_runtime_env(), "PYTHONPATH": str(backend)})
            result["operation"] = SOFTRESTAURANT_FULL_HISTORY_MODE
            result["dry_run"] = dry_run
            result["units"] = [u.strip().upper() for u in units]
            result["canonical_sql_mutation"] = not dry_run
            result["operation_output"] = execution.stdout[-20000:]
            result["operation_summary"] = summarize_softrestaurant_output(execution.stdout)
            result["files_changed"] = []
            if execution.returncode != 0:
                result["blockers"].append(f"softrestaurant_resync_failed:rc={execution.returncode}")
            check_results = []
            if not result["blockers"]:
                for check in checks:
                    check_result = run_check(ROOT, check)
                    check_results.append(check_result)
                    if check_result["status"] != "PASS":
                        result["blockers"].append("check_failed:sql_readonly_audit")
                        break
            result["checks"] = check_results
            if _native_decision_contract_required(job):
                _promote_native_decision_from_semantic_extract(result, check_results)
            result["tests"] = "PASS" if check_results and all(x["status"] == "PASS" for x in check_results) else "FAIL"
            result["quality_gate"] = "PASS" if not result["blockers"] else "FAIL"
            if not result["blockers"]:
                result["status"] = "OPERATIONAL_COMPLETE"
                result["percent_complete"] = 100
                result["certification"] = "CERTIFIED_OPERATIONAL"
                result["summary_es"] = "El Worker universal ejecuto la capacidad cerrada de resync historico SoftRestaurant y despues certifico el resultado mediante auditoria SQL de solo lectura. No ejecuto shell arbitrario ni acepto rutas o comandos externos."
            else:
                result["percent_complete"] = 0
                result["certification"] = "NOT_CERTIFIED"
            return 0

        execution_base_sha = base_sha
        accumulated_integration: list[dict[str, Any]] = []
        for replay_attempt in range(1, MAX_CONCURRENCY_REPLAY_ATTEMPTS + 1):
            if replay_attempt > 1:
                if agent_guard_claim_created:
                    release_ok, release_detail = release_agent_guard_claim(job_id)
                    if not release_ok:
                        result["blockers"].append("agent_guard_release_failed_before_replay:" + release_detail)
                        break
                    agent_guard_claim_created = False
                if worktree is not None:
                    git("worktree", "remove", "--force", str(worktree), check=False)
                    worktree = None
                if branch:
                    git("branch", "-D", branch, check=False)
                    branch = ""
                result["concurrency_replays"] += 1

            result["execution_base_sha"] = execution_base_sha
            # P2A / AAP-06C2 P5: Revalidate materialized Gate or signed-package hop authorization fail-closed BEFORE executing actions
            job_auth_ref = str(job.get("authorization_ref") or "").strip()
            pkg_binding = job.get("signed_package_binding") if isinstance(job.get("signed_package_binding"), dict) else None
            if job_auth_ref or pkg_binding is not None:
                try:
                    if pkg_binding is not None:
                        auth_exec_check = _revalidate_signed_package_hop_for_dispatcher(
                            job,
                            job_id=job_id,
                            mode=mode,
                            requested_paths=requested_paths,
                            target_sha=execution_base_sha,
                        )
                    else:
                        try:
                            from tools.mirror_sync.worker_lifecycle_recovery import revalidate_gate_authorization_for_mutation
                        except ModuleNotFoundError:
                            from worker_lifecycle_recovery import revalidate_gate_authorization_for_mutation
                        job_domain = str((job.get("scheduling") or {}).get("bounded_context") or "").strip().upper()
                        job_ops = [str(a.get("type") or "").strip() for a in (job.get("actions") or []) if isinstance(a, dict)]
                        auth_exec_check = revalidate_gate_authorization_for_mutation(
                            job_auth_ref,
                            domain=job_domain,
                            requested_paths=requested_paths,
                            requested_operations=job_ops,
                            expected_base_head_sha=execution_base_sha,
                            state_root=STATE,
                            repo_root=ROOT,
                        )
                except Exception as exc:
                    auth_exec_check = {"authorized": False, "reason": f"AUTHORIZATION_REVALIDATION_ERROR:{type(exc).__name__}"}
                if auth_exec_check.get("authorized") is not True:
                    result["status"] = "AUTHORIZATION_REVOKED_OR_INVALID"
                    result["blockers"].append(f"pre_execute_authorization_denied:{auth_exec_check.get('reason')}")
                    result["quality_gate"] = "FAIL"
                    result["tests"] = "NOT_RUN"
                    break
            worktree, branch = prepare_worktree(job_id, execution_base_sha, requested_paths)
            agent_guard_claim_created = True
            result["job_branch"] = branch
            allowed_files: set[str] = set()
            mutation_evidence: list[dict[str, Any]] = []

            for action in job.get("actions") or []:
                applied = apply_action(worktree, action)

                if isinstance(applied, dict):
                    relative = str(applied.get("path") or "")
                    if not relative:
                        raise RuntimeError("MUTATION_EVIDENCE_PATH_MISSING")
                    mutation_evidence.append(applied)
                else:
                    relative = str(applied)

                allowed_files.add(relative)

            if mutation_evidence:
                result["mutation_evidence"] = mutation_evidence
            scope_blockers = validate_scope(worktree, execution_base_sha, allowed_files)
            if scope_blockers:
                result["status"] = "GIT_SCOPE_VIOLATION"
                result["blockers"].extend(scope_blockers)
                break
            result["files_changed"] = changed_files(worktree, execution_base_sha)

            # Create the protected candidate while the Agent Guard claim is fresh.
            # Long checks (notably frontend_build) run against this local candidate,
            # but nothing is pushed until every validation passes.
            head = create_commit(worktree, job_id, sorted(allowed_files))
            result["candidate_sha"] = head
            result["commit_created"] = head

            check_results: list[dict[str, Any]] = []
            checks = augment_mandatory_checks(job.get("checks") or [{"type": "git_diff_check"}], sorted(allowed_files))
            result["mandatory_checks_added"] = [c["type"] for c in checks if c.get("auto_added")]
            for check in checks:
                check = fill_consumer_test_paths(check, check_results, checks)
                check_result = run_check(
                    worktree,
                    {k: v for k, v in check.items() if k != "auto_added"},
                    base_sha=execution_base_sha,
                )
                check_results.append(check_result)
                if check_result["status"] != "PASS":
                    result["status"] = "GIT_TESTS_FAILED"
                    result["blockers"].append(f"check_failed:{check_result['type']}")
                    break
            result["checks"] = check_results
            if _native_decision_contract_required(job):
                _promote_native_decision_from_semantic_extract(result, check_results)
            if (
                result.get("required_deliverables")
                and result.get("deliverable_specs")
            ):
                try:
                    result["deliverables"] = (
                        materialize_deliverables(
                            result.get("required_deliverables"),
                            result.get("deliverable_specs"),
                            check_results,
                        )
                    )
                except ValueError as exc:
                    result["blockers"].append(
                        "deliverable_materialization_failed:"
                        + str(exc)
                    )
            result["tests"] = "PASS" if check_results and all(x["status"] == "PASS" for x in check_results) else ("PASS" if not check_results and not result["blockers"] else "FAIL")
            result["build"] = next((x["status"] for x in check_results if x.get("type") == "frontend_build"), "NOT_REQUESTED")
            result["regression_gate"] = build_regression_gate(check_results, [c.get("type") for c in checks if isinstance(c, dict)])
            result["functional_certification"] = result["regression_gate"]["functional_certification"]
            result["quality_gate"] = "PASS" if not result["blockers"] else "FAIL"
            if result["blockers"]:
                break
            # P2A / AAP-06C2 P5: Revalidate materialized Gate or signed-package hop authorization fail-closed right BEFORE integrating/pushing
            if job_auth_ref or pkg_binding is not None:
                try:
                    if pkg_binding is not None:
                        auth_int_check = _revalidate_signed_package_hop_for_dispatcher(
                            job,
                            job_id=job_id,
                            mode=mode,
                            requested_paths=sorted(allowed_files),
                            target_sha=execution_base_sha,
                        )
                    else:
                        try:
                            from tools.mirror_sync.worker_lifecycle_recovery import revalidate_gate_authorization_for_mutation
                        except ModuleNotFoundError:
                            from worker_lifecycle_recovery import revalidate_gate_authorization_for_mutation
                        job_domain = str((job.get("scheduling") or {}).get("bounded_context") or "").strip().upper()
                        job_ops = [str(a.get("type") or "").strip() for a in (job.get("actions") or []) if isinstance(a, dict)]
                        auth_int_check = revalidate_gate_authorization_for_mutation(
                            job_auth_ref,
                            domain=job_domain,
                            requested_paths=sorted(allowed_files),
                            requested_operations=job_ops,
                            expected_base_head_sha=execution_base_sha,
                            state_root=STATE,
                            repo_root=ROOT,
                        )
                except Exception as exc:
                    auth_int_check = {"authorized": False, "reason": f"AUTHORIZATION_REVALIDATION_ERROR:{type(exc).__name__}"}
                if auth_int_check.get("authorized") is not True:
                    result["status"] = "AUTHORIZATION_REVOKED_OR_INVALID"
                    result["blockers"].append(f"pre_integrate_authorization_denied:{auth_int_check.get('reason')}")
                    result["quality_gate"] = "FAIL"
                    break
            ok, detail, final_head, integration_evidence = integrate(worktree, branch, head, execution_base_sha, allowed_files, job_id, result["remote_at_start"])
            accumulated_integration.extend(integration_evidence)
            result["concurrency"]["integration"] = accumulated_integration
            result["integration_attempts"] = len(accumulated_integration)
            result["concurrent_head_changes"] = sorted({p for step in accumulated_integration for p in (step.get("concurrent_head_changes") or [])})
            if integration_evidence:
                last_git = integration_evidence[-1]
                for field in ("remote_before_push","remote_after_push","local_after","ahead_after","behind_after","push_attempted","push_result"):
                    if field in last_git: result[field]=last_git[field]
            if ok:
                result["status"] = "INTEGRATED"; result["git_sync_status"] = "CERTIFIED_GIT_SYNC"; result["development_sha"] = final_head; result["percent_complete"] = 95; result["certification"] = "PENDING_AUDIT_EVIDENCE"; result["summary_es"] = "ChatGPT envio cambios exactos; el Worker uso worktree aislado, writer lock y compare-and-swap remoto, publico solo fast-forward y certifico topology 0/0 sin merge, rebase ni force. Produccion no fue tocada."; break
            terminal = detail.split(":",1)[0]
            if terminal in {"REMOTE_MOVED_RETRY_REQUIRED", "GIT_PUSH_FAILED"}:
                git("fetch", REMOTE, DEV_BRANCH)
                remote_now = git("rev-parse", f"{REMOTE}/{DEV_BRANCH}").stdout.strip()
                if remote_now != execution_base_sha:
                    if not git_is_ancestor(execution_base_sha, remote_now):
                        result["status"] = "GIT_DIVERGENCE_BLOCKED"
                        result["blockers"].append(
                            f"REMOTE_ADVANCE_NOT_DESCENDANT:base={execution_base_sha}:remote={remote_now}"
                        )
                        break
                    concurrent_paths = git_changed_paths(execution_base_sha, remote_now)
                    replay_policy = evaluate_scope_advance(
                        execution_base_sha,
                        remote_now,
                        requested_paths,
                        concurrent_paths,
                    )
                    accumulated_integration.append({
                        "decision": replay_policy.get("decision"),
                        "remote_after_failed_push": remote_now,
                        "concurrent_head_changes": concurrent_paths,
                        "replay_attempt": replay_attempt,
                    })
                    result["concurrency"]["integration"] = accumulated_integration
                    result["concurrent_head_changes"] = sorted({
                        p
                        for step in accumulated_integration
                        for p in (step.get("concurrent_head_changes") or [])
                    })
                    if replay_policy.get("decision") == "SAFE_REPLAY":
                        execution_base_sha = remote_now
                        result["remote_at_start"] = remote_now
                        continue
                    conflicts = ",".join(replay_policy.get("scope_conflicts") or [])
                    result["status"] = "CONCURRENT_SCOPE_CONFLICT"
                    result["blockers"].append(
                        f"CONCURRENT_SCOPE_CONFLICT:base={execution_base_sha}:remote={remote_now}:paths={conflicts}"
                    )
                    break
            if terminal in {"REMOTE_MOVED_RETRY_REQUIRED","GIT_DIVERGENCE_BLOCKED","GIT_SCOPE_VIOLATION","GIT_PUSH_FAILED","GIT_LOCK_BUSY"}:
                result["status"] = terminal
            result["blockers"].append(detail)
            break
        else:
            result["blockers"].append("CONCURRENT_REPLAY_EXHAUSTED")

        if result["status"] != "INTEGRATED":
            result["percent_complete"] = 80 if result.get("files_changed") else 0
            result["certification"] = "NOT_CERTIFIED"
            result["quality_gate"] = "FAIL"
            result["summary_es"] = "La orden de ChatGPT no se integro porque una validacion o candado fallo. El worker se detuvo sin ampliar el alcance y sin tocar Produccion."
    except Exception as exc:
        result["blockers"].append(f"dispatcher_exception:{type(exc).__name__}:{exc}")
        result["percent_complete"] = 0
        result["certification"] = "NOT_CERTIFIED"
        result["quality_gate"] = "FAIL"
        result["summary_es"] = "El worker se detuvo por un error verificable antes de certificar el trabajo. No invento una solucion adicional y Produccion no fue tocada."
    finally:
        if slot_token is not None:
            _ACTIVE_SLOT.reset(slot_token)
            try:
                _finish_owned_slot(claim)
                result["slot_release"] = "PASS"
            except SlotRuntimeError as exc:
                if str(exc) == "SLOT_NOT_FOUND":
                    result["slot_release"] = "ALREADY_RELEASED"
                else:
                    result["slot_release"] = "FAIL"
                    result["blockers"].append(f"slot_release_failed:{type(exc).__name__}:{exc}")
                    result["quality_gate"] = "FAIL"
                    result["certification"] = "NOT_CERTIFIED"
            except Exception as exc:
                result["slot_release"] = "FAIL"
                result["blockers"].append(f"slot_release_failed:{type(exc).__name__}:{exc}")
                result["quality_gate"] = "FAIL"
                result["certification"] = "NOT_CERTIFIED"
        else:
            result["slot_release"] = "NOT_REQUIRED"
        if agent_guard_claim_created:
            release_ok, release_detail = release_agent_guard_claim(job_id)
            result["agent_guard_release"] = "PASS" if release_ok else "FAIL"
            if not release_ok:
                result["blockers"].append("agent_guard_release_failed:" + release_detail)
                result["quality_gate"] = "FAIL"
                result["certification"] = "NOT_CERTIFIED"
        else:
            result["agent_guard_release"] = "NOT_REQUIRED"
        if git_writer_lock is not None:
            try:
                release_writer_lock(ROOT, git_writer_lock); result["git_writer_lock_release"] = "PASS"
            except GitGuardError as exc:
                result["git_writer_lock_release"] = "FAIL"; result["blockers"].append("git_writer_lock_release_failed:" + exc.code); result["quality_gate"] = "FAIL"; result["certification"] = "NOT_CERTIFIED"
        else:
            result["git_writer_lock_release"] = "NOT_REQUIRED"
        if worktree is not None:
            git("worktree", "remove", "--force", str(worktree), check=False)
        if branch:
            git("branch", "-D", branch, check=False)
        result["completed_at_utc"] = now()
        write_json(RESULTS / path.name, result)
        target = DONE / path.name if result["status"] in {"INTEGRATED", "READ_ONLY_COMPLETE", "OPERATIONAL_COMPLETE"} else REJECTED / path.name
        os.replace(processing, target)
        (RUNTIME / "last_terminal_utc").write_text(result["completed_at_utc"] + "\n", encoding="utf-8")
        current_job = RUNTIME / "current_job_id"
        try:
            if current_job.read_text(encoding="utf-8").strip() == job_id:
                current_job.unlink()
        except OSError:
            pass
    print(json.dumps({"job_id": job_id, "status": result["status"], "blockers": result["blockers"]}, ensure_ascii=False))
    return 0


def _load_preferred_job() -> dict[str, Any] | None:
    try:
        payload = json.loads(PREFERRED_JOB_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        return None
    job_id = str(payload.get("job_id") or "").strip()
    try:
        expires_at = float(payload.get("expires_at_epoch") or 0)
    except (TypeError, ValueError):
        expires_at = 0
    if not JOB_ID_RE.fullmatch(job_id) or expires_at <= datetime.now(timezone.utc).timestamp():
        try:
            PREFERRED_JOB_PATH.unlink()
        except OSError:
            pass
        return None
    return payload


def _select_pending_job(jobs: list[Path]) -> tuple[Path | None, bool]:
    preferred = _load_preferred_job()
    if preferred is not None:
        preferred_id = str(preferred["job_id"])
        for path in jobs:
            if path.stem == preferred_id:
                print(f"UNIVERSAL_DISPATCHER=PREFERRED_JOB_SELECTED JOB_ID={preferred_id}")
                return path, True
        try:
            PREFERRED_JOB_PATH.unlink()
        except OSError:
            pass
        print(f"UNIVERSAL_DISPATCHER=PREFERRED_JOB_STALE_IGNORED JOB_ID={preferred_id}")
    if not jobs:
        return None, False
    return jobs[0], False


def claim_one() -> Path | None:
    with LOCK_FILE.open("a+") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("UNIVERSAL_DISPATCHER=BUSY")
            return None

        jobs = sorted(PENDING.glob("*.json"))
        selected, is_preferred = _select_pending_job(jobs)

        if selected is None:
            print("UNIVERSAL_DISPATCHER=NO_PENDING_JOBS")
            return None

        processing = PROCESSING / selected.name
        os.replace(selected, processing)

        if is_preferred:
            try:
                PREFERRED_JOB_PATH.unlink()
            except OSError:
                pass

        print(f"UNIVERSAL_DISPATCHER=CLAIMED JOB_ID={selected.stem}")
        return processing


def dispatch() -> int:
    ensure_dirs()
    claimed = claim_one()
    if claimed is None:
        return 0
    return process_one(claimed, already_claimed=True)


def main() -> int:
    return dispatch()


if __name__ == "__main__":
    raise SystemExit(main())
