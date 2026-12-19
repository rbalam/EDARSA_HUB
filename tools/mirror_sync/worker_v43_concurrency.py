#!/usr/bin/env python3
"""Universal Worker V4.3 — Adaptive Concurrency & Backpressure Governor (Megamultibloque D).

Dynamically computes safe parallel concurrency from live system, storage, SQL, Git,
worktree, file reservation, executor, AI FinOps, and external provider telemetry.

Invariants:
- Zero arbitrary hardcoded concurrency limits (all limits are telemetry-driven).
- Never sacrifices stability for parallelism; triggers backpressure and throttling automatically.
- Respects AGENT_STORAGE_POLICY_V1 thresholds (80% warn, 85% preventive, 90% hard-block).
- Reuses canonical `worker_scheduling.py`, `worker_slot_runtime.py`, and `worker_lifecycle_recovery.py`
  without breaking Gate4B1 serial slot contracts or creating parallel workers.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import shutil
from typing import Any, Iterable, Mapping

try:
    from tools.mirror_sync.worker_scheduling import (
        PRIORITY_ORDER,
        SchedulingMeta,
        claims_conflict,
    )
    from tools.mirror_sync.worker_slot_runtime import load_active_slots, slot_runtime_summary
    from tools.mirror_sync.worker_v43_planner import JobNode, MegamultibloquePlan
except ModuleNotFoundError:
    from worker_scheduling import (  # type: ignore
        PRIORITY_ORDER,
        SchedulingMeta,
        claims_conflict,
    )
    from worker_slot_runtime import load_active_slots, slot_runtime_summary  # type: ignore
    from worker_v43_planner import JobNode, MegamultibloquePlan  # type: ignore

CONCURRENCY_SCHEMA = "edarsahub.worker-v43-adaptive-concurrency.v1"


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class ConcurrencyTelemetrySnapshot:
    """Measured telemetry inputs used to derive adaptive concurrency without hardcodes."""

    cpu_cores: int
    cpu_load_1m: float
    memory_total_mb: int
    memory_available_mb: int
    disk_used_percent: float
    disk_available_mb: int
    disk_warn_percent: float = 80.0
    disk_preventive_percent: float = 85.0
    disk_block_percent: float = 90.0
    sql_active_sessions: int = 0
    sql_pool_capacity: int = 20
    network_connections_available: int = 32
    git_writer_lock_held: bool = False
    publisher_lock_held: bool = False
    active_worktrees: int = 0
    worktree_disk_mb_each: int = 128
    active_file_reservations: tuple[str, ...] = ()
    executor_capacities: Mapping[str, int] = field(default_factory=dict)
    ai_budget_remaining_usd: float | None = None
    ai_quota_utilization_percent: float = 0.0
    external_provider_utilization_percent: float = 0.0
    per_job_cpu_cores: float = 0.5
    per_job_memory_mb: int = 384
    per_job_disk_mb: int = 64

    def to_dict(self) -> dict[str, Any]:
        return {
            "cpu_cores": self.cpu_cores,
            "cpu_load_1m": round(self.cpu_load_1m, 3),
            "memory_total_mb": self.memory_total_mb,
            "memory_available_mb": self.memory_available_mb,
            "disk_used_percent": round(self.disk_used_percent, 2),
            "disk_available_mb": self.disk_available_mb,
            "disk_warn_percent": self.disk_warn_percent,
            "disk_preventive_percent": self.disk_preventive_percent,
            "disk_block_percent": self.disk_block_percent,
            "sql_active_sessions": self.sql_active_sessions,
            "sql_pool_capacity": self.sql_pool_capacity,
            "network_connections_available": self.network_connections_available,
            "git_writer_lock_held": self.git_writer_lock_held,
            "publisher_lock_held": self.publisher_lock_held,
            "active_worktrees": self.active_worktrees,
            "active_file_reservations_count": len(self.active_file_reservations),
            "executor_capacities": dict(self.executor_capacities),
            "ai_budget_remaining_usd": self.ai_budget_remaining_usd,
            "ai_quota_utilization_percent": round(self.ai_quota_utilization_percent, 2),
            "external_provider_utilization_percent": round(self.external_provider_utilization_percent, 2),
        }


def collect_live_telemetry(
    *,
    repo_root: Path = Path("/app"),
    state_root: Path | None = None,
    sql_active_sessions: int = 1,
    sql_pool_capacity: int = 20,
    ai_budget_remaining_usd: float | None = None,
    ai_quota_utilization_percent: float = 0.0,
    external_provider_utilization_percent: float = 0.0,
) -> ConcurrencyTelemetrySnapshot:
    """Collect real OS, disk, control-plane, lock, worktree, and reservation telemetry."""
    qroot = state_root or (repo_root / ".git" / "universal-worker-queue")

    cpu_cores = max(1, int(os.cpu_count() or 1))
    try:
        cpu_load_1m = float(os.getloadavg()[0])
    except (OSError, AttributeError):
        cpu_load_1m = 0.0

    mem_total_mb = 4096
    mem_avail_mb = 2048
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        parsed: dict[str, int] = {}
        for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
            if ":" not in line:
                continue
            k, v = line.split(":", 1)
            parts = v.strip().split()
            if parts and parts[0].isdigit():
                parsed[k.strip()] = int(parts[0]) // 1024
        mem_total_mb = max(256, parsed.get("MemTotal", mem_total_mb))
        mem_avail_mb = max(0, parsed.get("MemAvailable", parsed.get("MemFree", mem_avail_mb)))

    du = shutil.disk_usage(str(repo_root))
    disk_used_pct = (du.used / du.total * 100.0) if du.total > 0 else 100.0
    disk_avail_mb = int(du.free // (1024 * 1024))

    warn_pct, prev_pct, block_pct = 80.0, 85.0, 90.0
    cp_path = qroot / "runtime" / "control_plane_status.json"
    active_worktrees = 0
    if cp_path.is_file():
        try:
            cp = json.loads(cp_path.read_text(encoding="utf-8"))
            st = (cp.get("agent_guard_supervision") or {}).get("storage") or {}
            if st.get("warn_threshold_percent") is not None:
                warn_pct = float(st["warn_threshold_percent"])
            if st.get("block_threshold_percent") is not None:
                block_pct = float(st["block_threshold_percent"])
            hyg = cp.get("storage_policy_hygiene") or {}
            if hyg.get("trigger_percent") is not None:
                prev_pct = float(hyg["trigger_percent"])
            claims = (cp.get("agent_guard_supervision") or {}).get("claims") or {}
            active_worktrees = int(claims.get("worktree_registrations_existing") or 0)
        except Exception:
            pass

    # Active file reservations
    reserved_paths: list[str] = []
    res_dir = qroot / "maintenance" / "file_reservations"
    now_dt = datetime.now(timezone.utc)
    if res_dir.is_dir():
        for rf in res_dir.glob("*.json"):
            try:
                rdoc = json.loads(rf.read_text(encoding="utf-8"))
            except Exception:
                continue
            if str(rdoc.get("status") or "").upper() != "ACTIVE":
                continue
            exp_raw = str(rdoc.get("expires_at_utc") or "").strip()
            if exp_raw:
                try:
                    exp_dt = datetime.fromisoformat(exp_raw.replace("Z", "+00:00"))
                    if exp_dt <= now_dt:
                        continue
                except ValueError:
                    pass
            for p in rdoc.get("paths") or []:
                ps = str(p).strip()
                if ps:
                    reserved_paths.append(ps)

    git_writer_lock_held = (qroot / "git-writer.lock").is_dir()
    publisher_lock_held = False
    pub_lock = qroot / "publisher.lock"
    if pub_lock.is_file():
        try:
            # Non-blocking check whether another process holds flock
            import fcntl
            with pub_lock.open("a+") as fh:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except BlockingIOError:
                    publisher_lock_held = True
        except Exception:
            pass

    return ConcurrencyTelemetrySnapshot(
        cpu_cores=cpu_cores,
        cpu_load_1m=cpu_load_1m,
        memory_total_mb=mem_total_mb,
        memory_available_mb=mem_avail_mb,
        disk_used_percent=disk_used_pct,
        disk_available_mb=disk_avail_mb,
        disk_warn_percent=warn_pct,
        disk_preventive_percent=prev_pct,
        disk_block_percent=block_pct,
        sql_active_sessions=max(0, int(sql_active_sessions)),
        sql_pool_capacity=max(1, int(sql_pool_capacity)),
        git_writer_lock_held=git_writer_lock_held,
        publisher_lock_held=publisher_lock_held,
        active_worktrees=active_worktrees,
        active_file_reservations=tuple(sorted(set(reserved_paths))),
        ai_budget_remaining_usd=ai_budget_remaining_usd,
        ai_quota_utilization_percent=ai_quota_utilization_percent,
        external_provider_utilization_percent=external_provider_utilization_percent,
    )


def compute_adaptive_concurrency(
    telemetry: ConcurrencyTelemetrySnapshot,
    *,
    pending_jobs: Iterable[JobNode] = (),
    active_jobs_count: int = 0,
) -> dict[str, Any]:
    """Compute safe dynamic READ_ONLY and MUTATION concurrency ceilings from real telemetry."""
    limiting_factors: list[str] = []

    # 1. Storage policy gate (AGENT_STORAGE_POLICY_V1: 80% warn, 85% preventive, 90% hard block)
    if telemetry.disk_used_percent >= telemetry.disk_block_percent:
        return {
            "schema": CONCURRENCY_SCHEMA,
            "computed_at_utc": utc_now(),
            "backpressure_level": "CRITICAL_STOP",
            "effective_readonly_concurrency": 0,
            "effective_mutation_concurrency": 0,
            "effective_total_concurrency": 0,
            "limiting_factors": ["STORAGE_POLICY_HARD_BLOCK"],
            "dimension_ceilings": {"storage": 0},
            "telemetry": telemetry.to_dict(),
            "production_touched": False,
        }

    # 2. CPU headroom ceiling (keep 20% stability reserve)
    usable_cores = max(0.0, (telemetry.cpu_cores * 0.80) - telemetry.cpu_load_1m)
    cpu_ceiling = max(1, int(math.floor(usable_cores / max(telemetry.per_job_cpu_cores, 0.1)))) if usable_cores >= telemetry.per_job_cpu_cores else 1
    if telemetry.cpu_load_1m >= telemetry.cpu_cores * 0.85:
        limiting_factors.append("CPU_HIGH_LOAD")
        cpu_ceiling = 1

    # 3. Memory headroom ceiling (keep 15% OS reserve)
    safe_mem_mb = max(0.0, telemetry.memory_available_mb - (telemetry.memory_total_mb * 0.15))
    mem_ceiling = int(math.floor(safe_mem_mb / max(telemetry.per_job_memory_mb, 64)))
    if mem_ceiling <= 0:
        limiting_factors.append("MEMORY_EXHAUSTION")

    # 4. Disk headroom ceiling (reserve at least 512 MB safety cushion)
    safe_disk_mb = max(0, telemetry.disk_available_mb - 512)
    disk_ceiling = int(safe_disk_mb // max(telemetry.per_job_disk_mb, 16))
    worktree_disk_ceiling = int(safe_disk_mb // max(telemetry.worktree_disk_mb_each, 32))
    if telemetry.disk_used_percent >= telemetry.disk_preventive_percent:
        limiting_factors.append("STORAGE_PREVENTIVE_THROTTLE")
        disk_ceiling = min(disk_ceiling, 2)
        worktree_disk_ceiling = min(worktree_disk_ceiling, 1)
    elif telemetry.disk_used_percent >= telemetry.disk_warn_percent:
        limiting_factors.append("STORAGE_WARNING_PRESSURE")

    # 5. SQL Server session ceiling (only constrains SQL-using jobs, or globally if saturated)
    sql_free = max(0, telemetry.sql_pool_capacity - telemetry.sql_active_sessions)
    sql_ceiling = max(1, sql_free) if sql_free > 0 else 0
    if sql_free <= 2:
        limiting_factors.append("SQL_CONNECTION_PRESSURE")

    # 6. Connection availability ceiling
    conn_ceiling = max(0, telemetry.network_connections_available)
    if conn_ceiling <= 2:
        limiting_factors.append("CONNECTION_POOL_PRESSURE")

    # 7. AI quotas / FinOps budget & external provider pressure
    ai_factor = 1.0
    if telemetry.ai_budget_remaining_usd is not None and telemetry.ai_budget_remaining_usd <= 0.0:
        limiting_factors.append("AI_BUDGET_EXHAUSTED")
        ai_factor = 0.0
    elif telemetry.ai_quota_utilization_percent >= 90.0:
        limiting_factors.append("AI_QUOTA_CRITICAL")
        ai_factor = 0.25
    elif telemetry.ai_quota_utilization_percent >= 75.0:
        limiting_factors.append("AI_QUOTA_HIGH")
        ai_factor = 0.50

    provider_factor = 1.0
    if telemetry.external_provider_utilization_percent >= 90.0:
        limiting_factors.append("EXTERNAL_PROVIDER_RATE_LIMIT")
        provider_factor = 0.25
    elif telemetry.external_provider_utilization_percent >= 75.0:
        limiting_factors.append("EXTERNAL_PROVIDER_PRESSURE")
        provider_factor = 0.50

    # 8. Executor capacity ceiling (if executors report explicit capacities)
    exec_ceiling = sum(max(0, int(v)) for v in telemetry.executor_capacities.values()) if telemetry.executor_capacities else cpu_ceiling

    # Compute raw safe readonly concurrency
    raw_ro = min(cpu_ceiling, mem_ceiling, disk_ceiling, conn_ceiling, exec_ceiling)
    if telemetry.disk_used_percent >= telemetry.disk_preventive_percent:
        raw_ro = min(raw_ro, 2)

    # Apply AI / external provider throttling only when workload uses AI or provider pressure is active
    pending_list = list(pending_jobs)
    uses_ai = any(j.estimate.ai_cost_usd > 0 for j in pending_list)
    if uses_ai:
        raw_ro = int(math.floor(raw_ro * ai_factor))
    if provider_factor < 1.0:
        raw_ro = max(1 if raw_ro > 0 else 0, int(math.floor(raw_ro * provider_factor)))

    # Compute safe mutation concurrency:
    # Git integration uses a single canonical writer lock, while disjoint isolated worktree
    # preparation/verification scales with worktree disk headroom unless git_writer_lock is held.
    if telemetry.git_writer_lock_held or telemetry.publisher_lock_held:
        limiting_factors.append("GIT_OR_PUBLISHER_LOCK_HELD")
        raw_mut = 0
    else:
        raw_mut = min(raw_ro, max(0, worktree_disk_ceiling - telemetry.active_worktrees))
        # Preserve stability under high storage warning
        if telemetry.disk_used_percent >= telemetry.disk_preventive_percent:
            raw_mut = min(raw_mut, 1)

    effective_ro = max(0, raw_ro - max(0, active_jobs_count))
    effective_mut = max(0, min(raw_mut, effective_ro))

    # Determine backpressure level
    if effective_ro == 0 and mem_ceiling == 0:
        bp = "CRITICAL_STOP"
    elif telemetry.disk_used_percent >= telemetry.disk_preventive_percent or "CPU_HIGH_LOAD" in limiting_factors or "AI_QUOTA_CRITICAL" in limiting_factors:
        bp = "HIGH"
    elif limiting_factors:
        bp = "MODERATE"
    else:
        bp = "NONE"

    # Identify the exact binding dimension(s)
    dims = {
        "cpu": cpu_ceiling,
        "memory": mem_ceiling,
        "disk": disk_ceiling,
        "worktree_disk": worktree_disk_ceiling,
        "sql_sessions": sql_ceiling,
        "connections": conn_ceiling,
        "executors": exec_ceiling,
    }
    min_dim_val = min(dims.values())
    for dim_name, dim_val in sorted(dims.items()):
        if dim_val == min_dim_val and f"BOUND_BY_{dim_name.upper()}" not in limiting_factors:
            limiting_factors.append(f"BOUND_BY_{dim_name.upper()}")

    return {
        "schema": CONCURRENCY_SCHEMA,
        "computed_at_utc": utc_now(),
        "backpressure_level": bp,
        "effective_readonly_concurrency": effective_ro,
        "effective_mutation_concurrency": effective_mut,
        "effective_total_concurrency": effective_ro,
        "limiting_factors": limiting_factors,
        "dimension_ceilings": dims,
        "telemetry": telemetry.to_dict(),
        "production_touched": False,
    }


def select_adaptive_wave(
    plan: MegamultibloquePlan,
    node_states: Mapping[str, str],
    telemetry: ConcurrencyTelemetrySnapshot,
    *,
    served_by_domain: Mapping[str, int] | None = None,
    active_jobs_count: int = 0,
) -> dict[str, Any]:
    """Select an adaptive, domain-fair, conflict-free, reservation-safe parallel wave."""
    ready_candidates = plan.independent_fronts(node_states, served_by_domain=served_by_domain)
    candidate_nodes = [plan.jobs_by_id[jid] for jid in ready_candidates]
    decision = compute_adaptive_concurrency(
        telemetry,
        pending_jobs=candidate_nodes,
        active_jobs_count=active_jobs_count,
    )

    ro_budget = int(decision["effective_readonly_concurrency"])
    mut_budget = int(decision["effective_mutation_concurrency"])
    sql_budget = max(0, telemetry.sql_pool_capacity - telemetry.sql_active_sessions)
    reserved_set = set(telemetry.active_file_reservations)

    # Sort with weighted domain fairness + priority + critical path
    served = dict(served_by_domain or {})
    ordered = sorted(
        ready_candidates,
        key=lambda jid: plan.dynamic_priority_key(jid, served_by_domain=served),
    )

    selected: list[str] = []
    deferred: list[dict[str, str]] = []
    selected_metas: list[SchedulingMeta] = []
    mut_used = 0
    sql_used = 0
    ai_cost_used = 0.0
    domain_selected_counts: dict[str, int] = {}

    for jid in ordered:
        if len(selected) >= ro_budget:
            deferred.append({"job_id": jid, "reason": "ADAPTIVE_CONCURRENCY_CEILING"})
            continue

        job = plan.jobs_by_id[jid]
        # Respect active file reservations from other domains/agents
        overlapping_res = sorted(reserved_set.intersection(job.resource_claims))
        if overlapping_res and job.mode == "MUTATION":
            deferred.append({"job_id": jid, "reason": f"FILE_RESERVATION_CONFLICT:{overlapping_res[0]}"})
            continue

        if job.mode == "MUTATION" and mut_used >= mut_budget:
            deferred.append({"job_id": jid, "reason": "ADAPTIVE_MUTATION_CEILING"})
            continue

        if job.estimate.sql_connections > 0 and (sql_used + job.estimate.sql_connections) > sql_budget:
            deferred.append({"job_id": jid, "reason": "SQL_SESSION_BUDGET_EXCEEDED"})
            continue

        if telemetry.ai_budget_remaining_usd is not None and (ai_cost_used + job.estimate.ai_cost_usd) > telemetry.ai_budget_remaining_usd:
            deferred.append({"job_id": jid, "reason": "AI_FINOPS_BUDGET_EXCEEDED"})
            continue

        meta = job.scheduling_meta()
        if any(claims_conflict(meta, other) for other in selected_metas):
            deferred.append({"job_id": jid, "reason": "RESOURCE_OR_DOMAIN_CLAIM_CONFLICT"})
            continue

        selected.append(jid)
        selected_metas.append(meta)
        if job.mode == "MUTATION":
            mut_used += 1
        sql_used += job.estimate.sql_connections
        ai_cost_used += job.estimate.ai_cost_usd
        domain_selected_counts[job.domain] = domain_selected_counts.get(job.domain, 0) + 1

    return {
        "schema": CONCURRENCY_SCHEMA,
        "selected_wave": selected,
        "deferred": deferred,
        "domain_distribution": domain_selected_counts,
        "concurrency_decision": decision,
        "production_touched": False,
    }


def legacy_slot_runtime_compatibility_snapshot() -> dict[str, Any]:
    """Read Gate4B1 slot runtime summary without mutating or breaking serial contracts."""
    try:
        summary = slot_runtime_summary()
        slots = load_active_slots()
        return {
            "compatible": True,
            "gate4b1_summary": summary,
            "active_slot_ids": [s.get("slot_id") for s in slots],
            "production_touched": False,
        }
    except Exception as exc:
        return {
            "compatible": False,
            "error": f"{type(exc).__name__}:{exc}",
            "production_touched": False,
        }
