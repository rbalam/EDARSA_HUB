#!/usr/bin/env python3
"""Universal Worker V4.3 — Intelligent Mega-MultiBlock DAG Planner (Megamultibloque B).

Canonical evolution from V4.0 (Job) -> V4.1 (Macrolote) -> V4.2 (Macromultibloque)
-> V4.3 (Megamultibloque) reusing existing scheduling, conflict, and certification
contracts without creating parallel workers, queues, or schedulers.

Invariants:
- Fail-closed on circular dependencies, missing dependency references, duplicate IDs,
  or any truthy production flag.
- Blocked or failed nodes isolate ONLY their transitive dependents; independent fronts
  remain schedulable.
- Already-certified work is reused strictly when verifiable terminal evidence exists.
- Plan state persists atomically (tempfile + fsync + os.replace) for seamless recovery.
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Iterable, Mapping

try:
    from tools.mirror_sync.gate_chain_controller import (
        TERMINAL_CERTIFICATIONS,
        TERMINAL_STATUSES,
        validate_chain,
    )
    from tools.mirror_sync.worker_scheduling import (
        PRIORITY_ORDER,
        SchedulingMeta,
        claims_conflict,
    )
except ModuleNotFoundError:
    from gate_chain_controller import (  # type: ignore
        TERMINAL_CERTIFICATIONS,
        TERMINAL_STATUSES,
        validate_chain,
    )
    from worker_scheduling import (  # type: ignore
        PRIORITY_ORDER,
        SchedulingMeta,
        claims_conflict,
    )

PLAN_V43_SCHEMA = "edarsahub.worker-v43-megamultiblock-plan.v1"
PLAN_STATE_SCHEMA = "edarsahub.worker-v43-plan-state.v1"

VALID_HIERARCHY_LEVELS = ("JOB", "MACROLOTE", "MACROMULTIBLOQUE", "MEGAMULTIBLOQUE")
VALID_NODE_MODES = ("READ_ONLY", "READ_ONLY_SQL", "PREPARE", "MUTATION")
VALID_NODE_STATES = (
    "PENDING",
    "READY",
    "RUNNING",
    "CERTIFIED",
    "SKIP_ALREADY_CERTIFIED",
    "FAILED",
    "BLOCKED_UPSTREAM",
    "WAITING_AUTHORIZATION",
    "CANCELLED",
)


class V43PlannerError(ValueError):
    """Base fail-closed planner contract error."""


class V43CircularDependencyError(V43PlannerError):
    """Raised when a circular dependency is detected in the DAG."""

    def __init__(self, cycle_path: list[str]) -> None:
        self.cycle_path = list(cycle_path)
        super().__init__(f"CIRCULAR_DEPENDENCY_DETECTED:{' -> '.join(cycle_path)}")


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_token(value: Any, field_name: str) -> str:
    token = str(value or "").strip()
    if not token:
        raise V43PlannerError(f"{field_name}_REQUIRED")
    return token


def _clean_tuple(values: Iterable[Any] | None) -> tuple[str, ...]:
    if not values:
        return ()
    return tuple(sorted({str(v).strip() for v in values if str(v).strip()}))


@dataclass(frozen=True)
class ResourceEstimate:
    cpu_cores: float = 0.5
    memory_mb: int = 256
    disk_mb: int = 16
    sql_connections: int = 0
    ai_cost_usd: float = 0.0
    duration_seconds: float = 10.0

    def __post_init__(self) -> None:
        if self.cpu_cores < 0 or self.memory_mb < 0 or self.disk_mb < 0:
            raise V43PlannerError("NEGATIVE_RESOURCE_ESTIMATE")
        if self.sql_connections < 0 or self.ai_cost_usd < 0 or self.duration_seconds <= 0:
            raise V43PlannerError("INVALID_RESOURCE_OR_DURATION_ESTIMATE")

    def to_dict(self) -> dict[str, Any]:
        return {
            "cpu_cores": round(float(self.cpu_cores), 3),
            "memory_mb": int(self.memory_mb),
            "disk_mb": int(self.disk_mb),
            "sql_connections": int(self.sql_connections),
            "ai_cost_usd": round(float(self.ai_cost_usd), 6),
            "duration_seconds": round(float(self.duration_seconds), 3),
        }


@dataclass(frozen=True)
class JobNode:
    """V4.0 atomic unit of work inside V4.1/V4.2/V4.3 hierarchy."""

    job_id: str
    domain: str
    capability: str
    mode: str = "READ_ONLY"
    priority_class: str = "NORMAL"
    depends_on: tuple[str, ...] = ()
    resource_claims: tuple[str, ...] = ()
    conflict_domains: tuple[str, ...] = ()
    macrolote_id: str = "ML-DEFAULT"
    macromultibloque_id: str = "MMB-DEFAULT"
    megamultibloque_id: str = "MEGA-DEFAULT"
    executor: str = "universal-worker"
    fairness_weight: int = 1
    authorization_ref: str | None = None
    handoff_id: str | None = None
    objective: str = ""
    production_allowed: bool = False
    estimate: ResourceEstimate = field(default_factory=ResourceEstimate)

    def __post_init__(self) -> None:
        object.__setattr__(self, "job_id", _clean_token(self.job_id, "JOB_ID"))
        object.__setattr__(self, "domain", _clean_token(self.domain, "DOMAIN").upper())
        object.__setattr__(self, "capability", _clean_token(self.capability, "CAPABILITY").upper())
        mode = _clean_token(self.mode, "MODE").upper()
        if mode not in VALID_NODE_MODES:
            raise V43PlannerError(f"INVALID_JOB_MODE:{mode}")
        object.__setattr__(self, "mode", mode)
        prio = str(self.priority_class or "NORMAL").strip().upper()
        if prio not in PRIORITY_ORDER:
            raise V43PlannerError(f"INVALID_PRIORITY_CLASS:{prio}")
        object.__setattr__(self, "priority_class", prio)
        deps = _clean_tuple(self.depends_on)
        if self.job_id in deps:
            raise V43CircularDependencyError([self.job_id, self.job_id])
        object.__setattr__(self, "depends_on", deps)
        object.__setattr__(self, "resource_claims", _clean_tuple(self.resource_claims))
        object.__setattr__(self, "conflict_domains", _clean_tuple(self.conflict_domains))
        object.__setattr__(self, "macrolote_id", _clean_token(self.macrolote_id, "MACROLOTE_ID"))
        object.__setattr__(self, "macromultibloque_id", _clean_token(self.macromultibloque_id, "MACROMULTIBLOQUE_ID"))
        object.__setattr__(self, "megamultibloque_id", _clean_token(self.megamultibloque_id, "MEGAMULTIBLOQUE_ID"))
        object.__setattr__(self, "executor", _clean_token(self.executor, "EXECUTOR"))
        if self.fairness_weight < 1:
            raise V43PlannerError("FAIRNESS_WEIGHT_INVALID")
        if self.production_allowed is not False:
            raise V43PlannerError("PRODUCTION_ALLOWED_FORBIDDEN")

    def scheduling_meta(self) -> SchedulingMeta:
        return SchedulingMeta(
            project_id=self.macromultibloque_id,
            bounded_context=self.domain,
            resource_claims=self.resource_claims,
            conflict_domains=self.conflict_domains,
            priority_class=self.priority_class,
            fairness_weight=self.fairness_weight,
            max_parallelism=1,
            mode=self.mode,
            legacy_defaults=False,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "domain": self.domain,
            "capability": self.capability,
            "mode": self.mode,
            "priority_class": self.priority_class,
            "depends_on": list(self.depends_on),
            "resource_claims": list(self.resource_claims),
            "conflict_domains": list(self.conflict_domains),
            "macrolote_id": self.macrolote_id,
            "macromultibloque_id": self.macromultibloque_id,
            "megamultibloque_id": self.megamultibloque_id,
            "executor": self.executor,
            "fairness_weight": self.fairness_weight,
            "authorization_ref": self.authorization_ref,
            "handoff_id": self.handoff_id,
            "objective": self.objective,
            "production_allowed": False,
            "estimate": self.estimate.to_dict(),
        }


@dataclass(frozen=True)
class MacroloteNode:
    """V4.1 coordinated grouping of related jobs."""

    macrolote_id: str
    domain: str
    job_ids: tuple[str, ...]
    macromultibloque_id: str
    depends_on_macrolotes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "macrolote_id": self.macrolote_id,
            "domain": self.domain,
            "job_ids": list(self.job_ids),
            "macromultibloque_id": self.macromultibloque_id,
            "depends_on_macrolotes": list(self.depends_on_macrolotes),
        }


@dataclass(frozen=True)
class MacromultibloqueNode:
    """V4.2 simultaneous multi-macrolote coordination unit."""

    macromultibloque_id: str
    domains: tuple[str, ...]
    macrolote_ids: tuple[str, ...]
    megamultibloque_id: str
    depends_on_macromultibloques: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "macromultibloque_id": self.macromultibloque_id,
            "domains": list(self.domains),
            "macrolote_ids": list(self.macrolote_ids),
            "megamultibloque_id": self.megamultibloque_id,
            "depends_on_macromultibloques": list(self.depends_on_macromultibloques),
        }


class MegamultibloquePlan:
    """V4.3 global multi-domain DAG plan over Jobs -> Macrolotes -> Macromultibloques."""

    def __init__(
        self,
        plan_id: str,
        jobs: Iterable[JobNode],
        *,
        objective: str = "",
        base_head_sha: str | None = None,
        schema: str = PLAN_V43_SCHEMA,
    ) -> None:
        if schema != PLAN_V43_SCHEMA:
            raise V43PlannerError(f"INVALID_PLAN_SCHEMA:{schema}")
        self.plan_id = _clean_token(plan_id, "PLAN_ID")
        self.objective = str(objective or "").strip()
        self.base_head_sha = str(base_head_sha or "").strip() or None
        self.schema = schema

        job_list = tuple(jobs)
        if not job_list:
            raise V43PlannerError("PLAN_JOBS_REQUIRED")
        by_id: dict[str, JobNode] = {}
        for job in job_list:
            if not isinstance(job, JobNode):
                raise V43PlannerError("INVALID_JOB_NODE")
            if job.job_id in by_id:
                raise V43PlannerError(f"DUPLICATE_JOB_ID:{job.job_id}")
            by_id[job.job_id] = job
        self.jobs_by_id: dict[str, JobNode] = by_id

        # Validate all dependency edges exist before cycle detection
        for job in job_list:
            missing = [dep for dep in job.depends_on if dep not in by_id]
            if missing:
                raise V43PlannerError(f"UNKNOWN_DEPENDENCY:{job.job_id}:{','.join(missing)}")

        self._adj: dict[str, list[str]] = {jid: [] for jid in by_id}
        self._in_degree: dict[str, int] = {jid: len(job.depends_on) for jid, job in by_id.items()}
        for job in job_list:
            for dep in job.depends_on:
                self._adj[dep].append(job.job_id)
        for jid in self._adj:
            self._adj[jid].sort()

        self.topological_order: tuple[str, ...] = self._validate_dag_and_toposort()
        self.macrolotes: dict[str, MacroloteNode] = self._build_macrolotes()
        self.macromultibloques: dict[str, MacromultibloqueNode] = self._build_macromultibloques()
        self.critical_path_analysis: dict[str, Any] = self._compute_critical_path()
        self.plan_digest: str = self._compute_plan_digest()

    def _find_cycle_path(self) -> list[str]:
        color: dict[str, int] = {jid: 0 for jid in self.jobs_by_id}
        parent: dict[str, str | None] = {jid: None for jid in self.jobs_by_id}

        def dfs(node: str) -> list[str] | None:
            color[node] = 1
            for dep in sorted(self.jobs_by_id[node].depends_on):
                if color[dep] == 1:
                    cycle = [dep, node]
                    cur = parent[node]
                    while cur is not None and cur != dep:
                        cycle.append(cur)
                        cur = parent[cur]
                    cycle.append(dep)
                    cycle.reverse()
                    return cycle
                if color[dep] == 0:
                    parent[dep] = node
                    found = dfs(dep)
                    if found:
                        return found
            color[node] = 2
            return None

        for jid in sorted(self.jobs_by_id):
            if color[jid] == 0:
                found = dfs(jid)
                if found:
                    return found
        return ["UNKNOWN_CYCLE"]

    def _validate_dag_and_toposort(self) -> tuple[str, ...]:
        in_deg = dict(self._in_degree)
        ready = sorted(jid for jid, deg in in_deg.items() if deg == 0)
        ordered: list[str] = []
        while ready:
            current = ready.pop(0)
            ordered.append(current)
            for nxt in self._adj[current]:
                in_deg[nxt] -= 1
                if in_deg[nxt] == 0:
                    ready.append(nxt)
                    ready.sort()
        if len(ordered) != len(self.jobs_by_id):
            raise V43CircularDependencyError(self._find_cycle_path())
        return tuple(ordered)

    def _build_macrolotes(self) -> dict[str, MacroloteNode]:
        grouped: dict[str, list[JobNode]] = defaultdict(list)
        for jid in self.topological_order:
            job = self.jobs_by_id[jid]
            grouped[job.macrolote_id].append(job)

        result: dict[str, MacroloteNode] = {}
        for ml_id, jobs in sorted(grouped.items()):
            deps: set[str] = set()
            for job in jobs:
                for dep_jid in job.depends_on:
                    dep_ml = self.jobs_by_id[dep_jid].macrolote_id
                    if dep_ml != ml_id:
                        deps.add(dep_ml)
            result[ml_id] = MacroloteNode(
                macrolote_id=ml_id,
                domain=jobs[0].domain,
                job_ids=tuple(j.job_id for j in jobs),
                macromultibloque_id=jobs[0].macromultibloque_id,
                depends_on_macrolotes=tuple(sorted(deps)),
            )
        return result

    def _build_macromultibloques(self) -> dict[str, MacromultibloqueNode]:
        grouped_ml: dict[str, list[MacroloteNode]] = defaultdict(list)
        for ml in self.macrolotes.values():
            grouped_ml[ml.macromultibloque_id].append(ml)

        result: dict[str, MacromultibloqueNode] = {}
        for mmb_id, mls in sorted(grouped_ml.items()):
            domains = tuple(sorted({
                self.jobs_by_id[jid].domain
                for ml in mls
                for jid in ml.job_ids
            }))
            deps: set[str] = set()
            mega_id = self.jobs_by_id[mls[0].job_ids[0]].megamultibloque_id
            for ml in mls:
                for dep_ml in ml.depends_on_macrolotes:
                    dep_mmb = self.macrolotes[dep_ml].macromultibloque_id
                    if dep_mmb != mmb_id:
                        deps.add(dep_mmb)
            result[mmb_id] = MacromultibloqueNode(
                macromultibloque_id=mmb_id,
                domains=domains,
                macrolote_ids=tuple(sorted(ml.macrolote_id for ml in mls)),
                megamultibloque_id=mega_id,
                depends_on_macromultibloques=tuple(sorted(deps)),
            )
        return result

    def _compute_critical_path(self) -> dict[str, Any]:
        es: dict[str, float] = {}
        ef: dict[str, float] = {}
        for jid in self.topological_order:
            job = self.jobs_by_id[jid]
            start = max((ef[d] for d in job.depends_on), default=0.0)
            es[jid] = start
            ef[jid] = start + job.estimate.duration_seconds

        total_duration = max(ef.values(), default=0.0)
        ls: dict[str, float] = {}
        lf: dict[str, float] = {}
        for jid in reversed(self.topological_order):
            job = self.jobs_by_id[jid]
            finish = min((ls[nxt] for nxt in self._adj[jid]), default=total_duration)
            lf[jid] = finish
            ls[jid] = finish - job.estimate.duration_seconds

        slack = {jid: round(max(0.0, ls[jid] - es[jid]), 6) for jid in self.topological_order}
        critical_nodes = [jid for jid in self.topological_order if slack[jid] <= 1e-6]

        # Extract a single longest critical chain deterministically
        best_end = max(self.topological_order, key=lambda j: (ef[j], j))
        chain: list[str] = [best_end]
        cur = best_end
        while self.jobs_by_id[cur].depends_on:
            prev_candidates = [
                d for d in self.jobs_by_id[cur].depends_on
                if abs(ef[d] - es[cur]) <= 1e-6
            ]
            if not prev_candidates:
                break
            cur = sorted(prev_candidates)[0]
            chain.append(cur)
        chain.reverse()

        return {
            "total_critical_duration_seconds": round(total_duration, 3),
            "critical_path": chain,
            "critical_nodes": critical_nodes,
            "earliest_start": {k: round(v, 3) for k, v in es.items()},
            "earliest_finish": {k: round(v, 3) for k, v in ef.items()},
            "slack_seconds": slack,
        }

    def _compute_plan_digest(self) -> str:
        payload = {
            "schema": self.schema,
            "plan_id": self.plan_id,
            "base_head_sha": self.base_head_sha,
            "jobs": [self.jobs_by_id[jid].to_dict() for jid in self.topological_order],
        }
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def transitive_dependents(self, job_id: str) -> set[str]:
        if job_id not in self.jobs_by_id:
            raise V43PlannerError(f"UNKNOWN_JOB_ID:{job_id}")
        visited: set[str] = set()
        queue = deque(self._adj[job_id])
        while queue:
            cur = queue.popleft()
            if cur in visited:
                continue
            visited.add(cur)
            for nxt in self._adj[cur]:
                if nxt not in visited:
                    queue.append(nxt)
        return visited

    def dynamic_priority_key(
        self,
        job_id: str,
        *,
        served_by_domain: Mapping[str, int] | None = None,
    ) -> tuple[Any, ...]:
        job = self.jobs_by_id[job_id]
        served = served_by_domain or {}
        slack = float(self.critical_path_analysis["slack_seconds"][job_id])
        on_critical = 0 if slack <= 1e-6 else 1
        unblock_fanout = len(self.transitive_dependents(job_id))
        fairness_ratio = int(served.get(job.domain, 0)) / max(job.fairness_weight, 1)
        return (
            PRIORITY_ORDER[job.priority_class],
            on_critical,
            -unblock_fanout,
            round(fairness_ratio, 6),
            round(slack, 6),
            job.job_id,
        )

    def group_by_domain_and_capability(self) -> dict[str, dict[str, list[str]]]:
        grouped: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        for jid in self.topological_order:
            job = self.jobs_by_id[jid]
            grouped[job.domain][job.capability].append(jid)
        return {
            domain: {cap: list(jids) for cap, jids in sorted(caps.items())}
            for domain, caps in sorted(grouped.items())
        }

    def estimate_resources(self, job_ids: Iterable[str] | None = None) -> dict[str, Any]:
        selected = [self.jobs_by_id[jid] for jid in (job_ids if job_ids is not None else self.topological_order)]
        serial_duration = sum(j.estimate.duration_seconds for j in selected)
        return {
            "job_count": len(selected),
            "peak_cpu_cores": round(sum(j.estimate.cpu_cores for j in selected), 3),
            "total_memory_mb": sum(j.estimate.memory_mb for j in selected),
            "total_disk_mb": sum(j.estimate.disk_mb for j in selected),
            "peak_sql_connections": sum(j.estimate.sql_connections for j in selected),
            "estimated_ai_cost_usd": round(sum(j.estimate.ai_cost_usd for j in selected), 6),
            "serial_duration_seconds": round(serial_duration, 3),
            "critical_path_duration_seconds": self.critical_path_analysis["total_critical_duration_seconds"],
        }

    def independent_fronts(
        self,
        node_states: Mapping[str, str],
        *,
        served_by_domain: Mapping[str, int] | None = None,
        max_wave_size: int | None = None,
    ) -> list[str]:
        """Return conflict-free ready jobs prioritized dynamically without blocking independent fronts."""
        completed_states = {"CERTIFIED", "SKIP_ALREADY_CERTIFIED"}
        candidates: list[str] = []
        for jid in self.topological_order:
            st = str(node_states.get(jid, "PENDING")).upper()
            if st not in {"PENDING", "READY"}:
                continue
            job = self.jobs_by_id[jid]
            if all(str(node_states.get(dep, "PENDING")).upper() in completed_states for dep in job.depends_on):
                candidates.append(jid)

        candidates.sort(key=lambda jid: self.dynamic_priority_key(jid, served_by_domain=served_by_domain))

        wave: list[str] = []
        wave_metas: list[SchedulingMeta] = []
        running_metas = [
            self.jobs_by_id[jid].scheduling_meta()
            for jid, st in node_states.items()
            if str(st).upper() == "RUNNING" and jid in self.jobs_by_id
        ]
        for jid in candidates:
            if max_wave_size is not None and len(wave) >= max_wave_size:
                break
            meta = self.jobs_by_id[jid].scheduling_meta()
            if any(claims_conflict(meta, other) for other in running_metas + wave_metas):
                continue
            wave.append(jid)
            wave_metas.append(meta)
        return wave

    def replan_on_blocker(
        self,
        node_states: Mapping[str, str],
        blocked_job_id: str,
        *,
        blocker_reason: str,
    ) -> dict[str, Any]:
        """Isolate a blocked/failed node to its transitive dependents only; preserve independent fronts."""
        if blocked_job_id not in self.jobs_by_id:
            raise V43PlannerError(f"UNKNOWN_JOB_ID:{blocked_job_id}")
        updated = {jid: str(node_states.get(jid, "PENDING")).upper() for jid in self.topological_order}
        updated[blocked_job_id] = "FAILED"
        impacted = sorted(self.transitive_dependents(blocked_job_id))
        for dep_jid in impacted:
            if updated[dep_jid] not in {"CERTIFIED", "SKIP_ALREADY_CERTIFIED"}:
                updated[dep_jid] = "BLOCKED_UPSTREAM"

        still_ready = self.independent_fronts(updated)
        for jid in still_ready:
            updated[jid] = "READY"

        return {
            "plan_id": self.plan_id,
            "blocked_job_id": blocked_job_id,
            "blocker_reason": str(blocker_reason or "UNSPECIFIED_BLOCKER"),
            "impacted_dependents": impacted,
            "independent_ready_fronts": still_ready,
            "global_halt_prevented": len(still_ready) > 0,
            "node_states": updated,
            "production_touched": False,
        }

    def to_summary(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "plan_id": self.plan_id,
            "plan_digest": self.plan_digest,
            "objective": self.objective,
            "base_head_sha": self.base_head_sha,
            "hierarchy_counts": {
                "megamultibloques": len({j.megamultibloque_id for j in self.jobs_by_id.values()}),
                "macromultibloques": len(self.macromultibloques),
                "macrolotes": len(self.macrolotes),
                "jobs": len(self.jobs_by_id),
            },
            "domains": sorted({j.domain for j in self.jobs_by_id.values()}),
            "topological_order": list(self.topological_order),
            "critical_path": self.critical_path_analysis,
            "domain_capability_groups": self.group_by_domain_and_capability(),
            "resource_estimate": self.estimate_resources(),
            "macromultibloques": {k: v.to_dict() for k, v in self.macromultibloques.items()},
            "macrolotes": {k: v.to_dict() for k, v in self.macrolotes.items()},
            "production_touched": False,
        }


def from_gate_chain_v1(chain: Mapping[str, Any], *, domain: str = "WORKER_CONTROL_PLANE") -> MegamultibloquePlan:
    """Backward-compatibility adapter converting V4.0/V4.1 gate-chain.v1 into a V4.3 DAG plan."""
    validate_chain(dict(chain))
    chain_id = str(chain["chain_id"]).strip()
    gates = list(chain.get("gates") or [])
    preds: dict[str, list[str]] = defaultdict(list)
    for gate in gates:
        gid = str(gate["gate_id"]).strip()
        for nxt in gate.get("next_gate_ids") or []:
            preds[str(nxt).strip()].append(gid)

    nodes: list[JobNode] = []
    for gate in gates:
        gid = str(gate["gate_id"]).strip()
        jid = str(gate.get("job_id") or gid).strip()
        mut = str(gate.get("mutation_class") or "READ_ONLY").strip().upper()
        mode = "READ_ONLY" if mut == "READ_ONLY" else "MUTATION"
        dep_job_ids = []
        gate_by_id = {str(g["gate_id"]).strip(): g for g in gates}
        for p_gid in preds.get(gid, []):
            dep_job_ids.append(str(gate_by_id[p_gid].get("job_id") or p_gid).strip())
        nodes.append(
            JobNode(
                job_id=jid,
                domain=domain,
                capability=str(gate.get("capability") or "GATE_CHAIN_STEP"),
                mode=mode,
                priority_class=str(gate.get("priority_class") or "NORMAL"),
                depends_on=tuple(dep_job_ids),
                macrolote_id=chain_id,
                macromultibloque_id=f"MMB-{chain_id}",
                megamultibloque_id=f"MEGA-{chain_id}",
                objective=str(gate.get("objective") or gid),
            )
        )
    return MegamultibloquePlan(plan_id=f"V43-{chain_id}", jobs=nodes, objective=f"Compat V4.0/V4.1 chain {chain_id}")


def _is_result_verifiably_certified(result_doc: Mapping[str, Any], *, published_marker_exists: bool) -> bool:
    status = str(result_doc.get("status") or "").strip().upper()
    cert = str(result_doc.get("certification") or "").strip().upper()
    qg = str(result_doc.get("quality_gate") or "").strip().upper()
    tests = str(result_doc.get("tests") or "").strip().upper()
    prod_touched = result_doc.get("production_touched")
    blockers = result_doc.get("blockers") or []
    if prod_touched is not False or blockers:
        return False
    if qg != "PASS" or tests != "PASS":
        return False
    if status not in TERMINAL_STATUSES:
        return False
    if cert in TERMINAL_CERTIFICATIONS:
        return True
    # Integrated development commits with published marker and development_sha are verified integrated evidence
    if status == "INTEGRATED" and published_marker_exists and str(result_doc.get("development_sha") or "").strip():
        return True
    return False


def identify_certified_work(
    plan: MegamultibloquePlan,
    *,
    state_root: Path,
    known_certified_commits: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Identify jobs in the plan that already have verifiable certified terminal evidence."""
    results_dir = state_root / "results"
    published_dir = state_root / "published"
    certified_map: dict[str, dict[str, Any]] = {}
    pending_ids: list[str] = []

    for jid in plan.topological_order:
        if known_certified_commits and jid in known_certified_commits and str(known_certified_commits[jid]).strip():
            certified_map[jid] = {
                "source": "VERIFIED_COMMIT_SHA",
                "commit_sha": str(known_certified_commits[jid]).strip(),
                "status": "SKIP_ALREADY_CERTIFIED",
            }
            continue
        rpath = results_dir / f"{jid}.json"
        if rpath.is_file():
            try:
                doc = json.loads(rpath.read_text(encoding="utf-8"))
            except Exception:
                doc = {}
            pub_exists = (published_dir / f"{jid}.json").is_file()
            if isinstance(doc, dict) and _is_result_verifiably_certified(doc, published_marker_exists=pub_exists):
                certified_map[jid] = {
                    "source": "WORKER_RESULT_EVIDENCE",
                    "certification": doc.get("certification"),
                    "status_recorded": doc.get("status"),
                    "commit_sha": doc.get("development_sha") or doc.get("commit_created"),
                    "published_marker": pub_exists,
                    "status": "SKIP_ALREADY_CERTIFIED",
                }
                continue
        pending_ids.append(jid)

    return {
        "plan_id": plan.plan_id,
        "certified_count": len(certified_map),
        "remaining_count": len(pending_ids),
        "certified_jobs": certified_map,
        "remaining_jobs": pending_ids,
        "production_touched": False,
    }


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
            tmp_name = fh.name
        os.replace(tmp_name, path)
    finally:
        if tmp_name and os.path.exists(tmp_name):
            os.unlink(tmp_name)


def plan_state_path(plan_id: str, *, state_root: Path) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "-" for ch in _clean_token(plan_id, "PLAN_ID"))
    return state_root / "orchestrator" / "v43_plans" / f"{safe}.json"


def save_plan_state(
    plan: MegamultibloquePlan,
    node_states: Mapping[str, str],
    *,
    state_root: Path,
    evidence_by_job: Mapping[str, Any] | None = None,
    retry_counts: Mapping[str, int] | None = None,
    checkpoint_reason: str = "CHECKPOINT",
) -> Path:
    """Persist V4.3 plan state atomically so interruptions resume cleanly without repeating certified work."""
    normalized_states = {jid: str(node_states.get(jid, "PENDING")).upper() for jid in plan.topological_order}
    for jid, st in normalized_states.items():
        if st not in VALID_NODE_STATES:
            raise V43PlannerError(f"INVALID_NODE_STATE:{jid}:{st}")
    payload = {
        "schema": PLAN_STATE_SCHEMA,
        "plan_id": plan.plan_id,
        "plan_digest": plan.plan_digest,
        "updated_at_utc": utc_now(),
        "checkpoint_reason": str(checkpoint_reason or "CHECKPOINT"),
        "node_states": normalized_states,
        "evidence_by_job": dict(evidence_by_job or {}),
        "retry_counts": {str(k): int(v) for k, v in (retry_counts or {}).items()},
        "certified_jobs": [
            jid for jid, st in normalized_states.items() if st in {"CERTIFIED", "SKIP_ALREADY_CERTIFIED"}
        ],
        "production_touched": False,
    }
    path = plan_state_path(plan.plan_id, state_root=state_root)
    _atomic_write_json(path, payload)
    return path


def load_plan_state(plan: MegamultibloquePlan, *, state_root: Path) -> dict[str, Any]:
    """Resume persisted plan state fail-closed, verifying plan_digest integrity."""
    path = plan_state_path(plan.plan_id, state_root=state_root)
    if not path.is_file():
        return {
            "resumed": False,
            "plan_id": plan.plan_id,
            "plan_digest": plan.plan_digest,
            "node_states": {jid: "PENDING" for jid in plan.topological_order},
            "evidence_by_job": {},
            "retry_counts": {},
            "production_touched": False,
        }
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise V43PlannerError(f"CORRUPT_PLAN_STATE:{type(exc).__name__}") from exc
    if doc.get("schema") != PLAN_STATE_SCHEMA or doc.get("plan_id") != plan.plan_id:
        raise V43PlannerError("INVALID_PLAN_STATE_HEADER")
    if doc.get("plan_digest") != plan.plan_digest:
        raise V43PlannerError("PLAN_STATE_DIGEST_MISMATCH")
    return {
        "resumed": True,
        "plan_id": plan.plan_id,
        "plan_digest": plan.plan_digest,
        "updated_at_utc": doc.get("updated_at_utc"),
        "checkpoint_reason": doc.get("checkpoint_reason"),
        "node_states": dict(doc.get("node_states") or {}),
        "evidence_by_job": dict(doc.get("evidence_by_job") or {}),
        "retry_counts": dict(doc.get("retry_counts") or {}),
        "production_touched": False,
    }
