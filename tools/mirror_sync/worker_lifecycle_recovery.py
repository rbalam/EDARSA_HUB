"""Universal Preventive Lifecycle Detection & Authorized Autonomous Recovery.

Cohesive helper module invoked by the existing Control Plane cycle
(``tools/mirror_sync/worker_control_plane.py``). Does not create any secondary
worker, queue, scheduler, capability registry, or Knowledge Loop.

Safety invariants:
- Never touches Production (``production_allowed=False`` enforced fail-closed).
- Never mutates or deletes historical certified results or corrupt drafts.
- Never invents ``request_key`` for legacy drafts; preserves exact ``job_id``
  and canonical payload.
- Distinguishes 6 recovery categories and never disguises an operational
  idempotent recovery as an artificial code patch.
- Applies incremental scanning on 15s cycles with periodic full reconciliation,
  bounded exponential backoff, circuit breakers, max 1 recovery per cycle, and
  automatic suspension under system degradation.
"""
from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

try:
    from tools.mirror_sync import gate_chain_controller as policy_ctrl
    from tools.mirror_sync import gate_chain_publisher as gcp
    from tools.mirror_sync import universal_job_bridge as job_bridge
    from tools.mirror_sync import worker_maintenance_runtime as maintenance
    from tools.mirror_sync import worker_repair_auto_loop as auto_loop
    from tools.mirror_sync import worker_repair_capability_registry as learned_registry
    from tools.mirror_sync import worker_result_detail_read as detail_read
except ModuleNotFoundError:
    import gate_chain_controller as policy_ctrl
    import gate_chain_publisher as gcp
    import universal_job_bridge as job_bridge
    import worker_maintenance_runtime as maintenance
    import worker_repair_auto_loop as auto_loop
    import worker_repair_capability_registry as learned_registry
    import worker_result_detail_read as detail_read


SCHEMA_DETECTION = "edarsahub.worker-lifecycle-detection.v1"
SCHEMA_RECOVERY = "edarsahub.worker-lifecycle-recovery.v1"
SCHEMA_DIAGNOSTIC = "edarsahub.worker-unknown-incident-diagnostic.v1"
SCHEMA_FORENSIC = "edarsahub.worker-corrupt-draft-forensic.v1"
SCHEMA_MCP_CONNECTOR_INCIDENTS = "edarsahub.mcp-connector-incident-summary.v1"
SCHEMA_SESSION_INTERRUPTION = "edarsahub.agent-session-interruption-incident.v1"
SCHEMA_INTERRUPTED_RECOVERY_EVAL = "edarsahub.interrupted-objective-recovery-eval.v1"

MCP_INCIDENTS_FILENAME = "mcp_connector_incidents.jsonl"
SESSION_INTERRUPTION_INCIDENTS_FILENAME = "session_interruption_incidents.jsonl"
MCP_INCIDENT_WINDOW_SECONDS = int(os.environ.get("EDARSAHUB_MCP_INCIDENT_WINDOW_SECONDS", "3600"))

DRAFT_GRACE_SECONDS = int(os.environ.get("EDARSAHUB_DRAFT_PERSISTENCE_GRACE_SECONDS", "300"))
PENDING_AUDIT_GRACE_SECONDS = int(os.environ.get("EDARSAHUB_PENDING_AUDIT_GRACE_SECONDS", "180"))
FULL_RECONCILE_INTERVAL_SECONDS = int(os.environ.get("EDARSAHUB_LIFECYCLE_FULL_RECONCILE_SECONDS", "300"))
MAX_RECOVERIES_PER_CYCLE = max(1, int(os.environ.get("EDARSAHUB_MAX_LIFECYCLE_RECOVERIES_PER_CYCLE", "1")))
MAX_DIAGNOSTICS_PER_CYCLE = max(1, int(os.environ.get("EDARSAHUB_MAX_DIAGNOSTICS_PER_CYCLE", "2")))
BACKOFF_BASE_SECONDS = 60
BACKOFF_CAP_SECONDS = 3600

RECOVERY_CATEGORIES = frozenset({
    "OPERATIONAL_IDEMPOTENT_RECOVERY",
    "CODE_REPAIR",
    "SQL_OPERATION",
    "SECURITY_INCIDENT",
    "BUSINESS_ERROR",
    "UNKNOWN_INCIDENT",
})

_ORPHAN_BRANCH_PREFIXES = ("agent/queue-publisher/", "worker-queue-publish/")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compute_exponential_backoff(
    consecutive_failures: int,
    *,
    base_seconds: int = BACKOFF_BASE_SECONDS,
    cap_seconds: int = BACKOFF_CAP_SECONDS,
) -> int:
    """Bounded deterministic exponential backoff (never unbounded)."""
    failures = max(0, int(consecutive_failures))
    if failures <= 0:
        return 0
    return int(min(cap_seconds, base_seconds * (2 ** min(failures - 1, 10))))


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        tmp = handle.name
    os.replace(tmp, path)


def _read_json_safe(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _safe_id(job_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", str(job_id or "").strip())[:80]


def _git_ls_tree_stems(repo_root: Path, ref: str, subdir: str) -> set[str]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "ls-tree", "--name-only", ref, subdir],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.SubprocessError):
        return set()
    if proc.returncode != 0:
        return set()
    return {
        Path(line.strip()).stem
        for line in proc.stdout.splitlines()
        if line.strip().endswith(".json")
    }


def _list_orphan_publisher_branches(repo_root: Path, claims_dir: Path) -> list[dict[str, Any]]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "for-each-ref", "--format=%(refname:short)", "refs/heads/"],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    orphans: list[dict[str, Any]] = []
    for raw in proc.stdout.splitlines():
        branch = raw.strip()
        if not any(branch.startswith(prefix) for prefix in _ORPHAN_BRANCH_PREFIXES):
            continue
        suffix = branch.split("/", 2)[-1]
        agent_id = f"queue-publisher-{suffix}"
        claim_path = claims_dir / f"{agent_id}.json"
        claim_active = False
        if claim_path.is_file():
            claim_data = _read_json_safe(claim_path) or {}
            claim_active = str(claim_data.get("status") or "").strip().upper() == "ACTIVE"
        if not claim_active:
            orphans.append({"branch": branch, "agent_id": agent_id})
    return orphans


def _active_publisher_claim_ids(claims_dir: Path) -> set[str]:
    active: set[str] = set()
    if not claims_dir.is_dir():
        return active
    for path in claims_dir.glob("*.json"):
        data = _read_json_safe(path)
        if not isinstance(data, dict):
            continue
        if str(data.get("status") or "").strip().upper() == "ACTIVE":
            active.add(path.stem)
            agent_id = str(data.get("agent_id") or "").strip()
            if agent_id:
                active.add(agent_id)
    return active


def _canonical_draft_fingerprint(payload: Mapping[str, Any]) -> str:
    """Deterministic content fingerprint without inventing request_key for legacy drafts."""
    basis = {
        "schema": payload.get("schema"),
        "job_id": payload.get("job_id"),
        "mode": payload.get("mode"),
        "target_repo": payload.get("target_repo"),
        "target_branch": payload.get("target_branch"),
        "base_sha": payload.get("base_sha"),
        "production_allowed": payload.get("production_allowed"),
        "objective": payload.get("objective"),
        "actions": payload.get("actions") or [],
        "checks": payload.get("checks") or [],
        "scheduling": payload.get("scheduling") or {},
    }
    raw = json.dumps(basis, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def build_corrupt_draft_forensic(draft_path: Path, error: Exception) -> dict[str, Any]:
    """Generate sanitized forensic evidence for a corrupt draft without reconstructing content."""
    raw_bytes = draft_path.read_bytes()
    return {
        "schema": SCHEMA_FORENSIC,
        "job_id": draft_path.stem,
        "draft_filename": draft_path.name,
        "size_bytes": len(raw_bytes),
        "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "error_class": type(error).__name__,
        "error_summary": str(error)[:200],
        "preserved_untouched": True,
        "reconstructed": False,
        "recommended_action": "ESCALATED_HUMAN_REQUIRED",
        "recorded_at_utc": utc_now(),
        "production_touched": False,
    }


def classify_recovery_category(
    *,
    blocker_type: str,
    mode: str = "",
    status: str = "",
    blockers: list[str] | tuple[str, ...] = (),
    error_code: str = "",
    actions_count: int = 0,
) -> dict[str, Any]:
    """Explicit 6-way classification separating operational recovery from code/SQL/security/business/unknown."""
    btype = str(blocker_type or "").strip().upper()
    m = str(mode or "").strip().upper()
    tax = auto_loop.classify_failure_taxonomy(
        status=status,
        blockers=blockers,
        error_code=error_code or btype,
        causal_evidence={"blocker_type": btype},
    )
    tax_cat = str(tax.get("category") or "").upper()

    if tax_cat == "SECURITY":
        category = "SECURITY_INCIDENT"
        auto_allowed = False
    elif tax_cat == "BUSINESS":
        category = "BUSINESS_ERROR"
        auto_allowed = False
    elif m == "READ_ONLY_SQL" or btype == "SQL_DRAFT":
        category = "SQL_OPERATION"
        auto_allowed = False
    elif btype in {
        "PERSISTENT_UNPUBLISHED_DRAFT",
        "PENDING_AUDIT_STALE",
        "ORPHAN_BRANCH",
        "ORPHAN_CLAIM",
        "STALE_PROCESSING",
    } and m in {"", "READ_ONLY"} and actions_count == 0:
        category = "OPERATIONAL_IDEMPOTENT_RECOVERY"
        auto_allowed = True
    elif btype in {"CODE_REPAIR_INCIDENT", "GIT_TESTS_FAILED", "WORKER_INFRA_REPAIR"} or (
        m in {"MUTATION", "DEVELOPMENT_REPO_CHANGE"} and actions_count > 0
    ):
        category = "CODE_REPAIR"
        auto_allowed = False
    else:
        category = "UNKNOWN_INCIDENT"
        auto_allowed = False

    return {
        "recovery_category": category,
        "taxonomy_class": tax.get("failure_class"),
        "taxonomy_category": tax_cat,
        "operational_auto_eligible": auto_allowed,
        "human_approval_required": bool(
            tax.get("human_approval_required")
            or category in {"SECURITY_INCIDENT", "BUSINESS_ERROR", "SQL_OPERATION", "UNKNOWN_INCIDENT"}
        ),
        "production_touched": False,
    }


def summarize_mcp_connector_incidents(
    *,
    state_root: Path,
    now_epoch: float | None = None,
    window_seconds: int = MCP_INCIDENT_WINDOW_SECONDS,
    max_recent: int = 25,
) -> dict[str, Any]:
    """Read and classify recent secret-free MCP connector internal errors without halting unrelated domains."""
    now_ts = float(now_epoch if now_epoch is not None else time.time())
    incidents_path = state_root / "maintenance" / MCP_INCIDENTS_FILENAME
    by_family: dict[str, int] = {}
    by_tool: dict[str, int] = {}
    recent: list[dict[str, Any]] = []
    total_recent = 0

    if incidents_path.is_file():
        try:
            lines = incidents_path.read_text(encoding="utf-8", errors="replace").splitlines()[-400:]
        except OSError:
            lines = []
        for raw_line in lines:
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            try:
                ev = json.loads(raw_line)
            except Exception:
                continue
            if not isinstance(ev, dict):
                continue
            ts_val = ev.get("epoch")
            if isinstance(ts_val, (int, float)) and not isinstance(ts_val, bool):
                if (now_ts - float(ts_val)) > window_seconds:
                    continue
            else:
                raw_ts = str(ev.get("timestamp_utc") or "").strip()
                if raw_ts:
                    try:
                        dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                        if (now_ts - dt.timestamp()) > window_seconds:
                            continue
                    except ValueError:
                        pass
            err_code = str(ev.get("error_code") or "MCP_CONNECTOR_INTERNAL_ERROR").strip().upper()
            tool = str(ev.get("tool") or "mcp_gateway").strip()
            tax = auto_loop.classify_failure_taxonomy(
                error_code=err_code,
                blockers=[str(ev.get("incident_family") or "")],
                causal_evidence={"tool": tool, "http_status": ev.get("http_status")},
            )
            family = str(ev.get("incident_family") or tax.get("failure_class") or "MCP_CONNECTOR_INTERNAL_ERROR")
            by_family[family] = by_family.get(family, 0) + 1
            by_tool[tool] = by_tool.get(tool, 0) + 1
            total_recent += 1
            recent.append({
                "timestamp_utc": ev.get("timestamp_utc"),
                "tool": tool,
                "http_status": ev.get("http_status"),
                "error_code": err_code,
                "incident_family": family,
                "taxonomy_class": tax.get("failure_class"),
                "retryable": bool(ev.get("retryable", False)),
                "isolated_scope": ev.get("correlation_id") or tool,
            })

    health = "HEALTHY" if total_recent == 0 else ("DEGRADED" if total_recent >= 5 else "OBSERVED_ISOLATED")
    return {
        "schema": SCHEMA_MCP_CONNECTOR_INCIDENTS,
        "window_seconds": int(window_seconds),
        "total_recent": total_recent,
        "health": health,
        "non_blocking_isolation": True,
        "by_family": dict(sorted(by_family.items())),
        "by_tool": dict(sorted(by_tool.items())),
        "recent": recent[-max_recent:],
        "production_touched": False,
    }


def prune_settled_orphan_publisher_branches(
    *,
    repo_root: Path,
    state_root: Path,
    claims_dir: Path,
    remote_inbox_ids: set[str] | None = None,
    remote_result_ids: set[str] | None = None,
    max_prune_per_cycle: int = 5,
) -> dict[str, Any]:
    """Safely prune ONLY orphan agent/queue-publisher/* branches with no active claim/worktree and already settled."""
    orphans = _list_orphan_publisher_branches(repo_root, claims_dir)
    if not orphans:
        return {"pruned": [], "skipped": 0, "production_touched": False}

    # Discover branches currently attached to any git worktree (never touch active worktrees)
    wt_branches: set[str] = set()
    wt_proc = subprocess.run(
        ["git", "-C", str(repo_root), "worktree", "list", "--porcelain"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    if wt_proc.returncode == 0:
        for line in wt_proc.stdout.splitlines():
            if line.startswith("branch refs/heads/"):
                wt_branches.add(line.split("branch refs/heads/", 1)[1].strip())

    settled_ids: set[str] = set()
    for sub in ("results", "done", "rejected"):
        d = state_root / sub
        if d.is_dir():
            settled_ids.update(p.stem for p in d.glob("*.json"))
    if remote_inbox_ids:
        settled_ids.update(remote_inbox_ids)
    if remote_result_ids:
        settled_ids.update(remote_result_ids)

    pruned: list[str] = []
    skipped = 0
    for item in orphans:
        if len(pruned) >= max(1, int(max_prune_per_cycle)):
            break
        branch = str(item.get("branch") or "").strip()
        if not branch.startswith("agent/queue-publisher/"):
            skipped += 1
            continue
        if branch in wt_branches:
            skipped += 1
            continue
        job_id = branch.split("agent/queue-publisher/", 1)[1]
        if job_id not in settled_ids:
            skipped += 1
            continue
        res = subprocess.run(
            ["git", "-C", str(repo_root), "branch", "-D", branch],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
        if res.returncode == 0:
            pruned.append(branch)
        else:
            skipped += 1

    return {"pruned": pruned, "skipped": skipped, "production_touched": False}


def reconcile_converged_runtime_incidents(
    *,
    state_root: Path | None = None,
    convergence_report: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Supersede stale RUNTIME_NOT_CONVERGED incidents once runtime convergence is verified True."""
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    incidents_dir = qroot / "maintenance" / "incidents"
    if not incidents_dir.is_dir():
        return {"superseded": [], "checked": 0, "production_touched": False}

    report = dict(convergence_report) if isinstance(convergence_report, Mapping) else None
    if report is None:
        try:
            from tools.mirror_sync import worker_runtime_fingerprint as fp
            report = fp.build_mcp_runtime_convergence_report()
        except Exception:
            report = {}

    if report.get("overall_converged") is not True:
        return {"superseded": [], "checked": 0, "converged": False, "production_touched": False}

    superseded: list[str] = []
    checked = 0
    for inc_path in sorted(incidents_dir.glob("*.json")):
        inc = _read_json_safe(inc_path)
        if not isinstance(inc, dict):
            continue
        checked += 1
        state = str(inc.get("state") or "").strip().upper()
        if state in {"CERTIFIED", "SUPERSEDED", "ESCALATED_HUMAN_REQUIRED"}:
            continue
        src_status = str(inc.get("source_status") or "").strip().upper()
        prob_sig = str(inc.get("problem_signature") or "").strip().upper()
        if src_status == "RUNTIME_NOT_CONVERGED" or "WORKER_CODE_TREE_DRIFT" in prob_sig:
            inc["state"] = "SUPERSEDED"
            inc["superseded_reason"] = "RUNTIME_CONVERGENCE_VERIFIED_ALIGNED"
            inc["superseded_at_utc"] = utc_now()
            inc["converged_head"] = report.get("local_head")
            inc["production_touched"] = False
            try:
                _atomic_write_json(inc_path, inc)
                superseded.append(str(inc.get("incident_id") or inc_path.stem))
            except OSError:
                continue

    return {"superseded": superseded, "checked": checked, "converged": True, "production_touched": False}


def scan_global_lifecycle_blockers(
    *,
    repo_root: Path | None = None,
    state_root: Path | None = None,
    claims_dir: Path | None = None,
    attestations_dir: Path | None = None,
    ff: Mapping[str, Any] | None = None,
    runtime: Mapping[str, Any] | None = None,
    claims_summary: Mapping[str, Any] | None = None,
    now_epoch: float | None = None,
    draft_grace_seconds: int = DRAFT_GRACE_SECONDS,
    pending_audit_grace_seconds: int = PENDING_AUDIT_GRACE_SECONDS,
    full_reconcile_interval: int = FULL_RECONCILE_INTERVAL_SECONDS,
    force_full: bool = False,
    remote_inbox_ids: set[str] | None = None,
    remote_result_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Incremental + periodic full global lifecycle scanner covering all domains and 12 blocker classes."""
    t0 = time.monotonic()
    root = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
    qroot = state_root or (root / ".git" / "universal-worker-queue")
    cdir = claims_dir or (root / ".git" / "agent-guard" / "state" / "claims")
    adir = attestations_dir or (root / ".git" / "mirror-sync" / "reporting" / "test_attestations")
    now_ts = float(now_epoch if now_epoch is not None else time.time())

    scanner_state_path = qroot / "maintenance" / "lifecycle_scanner_state.json"
    prior_state = _read_json_safe(scanner_state_path) or {}
    last_full_epoch = float(prior_state.get("last_full_reconcile_epoch") or 0.0)

    drafts_dir = qroot / "drafts"
    pending_dir = qroot / "pending"
    processing_dir = qroot / "processing"
    done_dir = qroot / "done"
    rejected_dir = qroot / "rejected"
    results_dir = qroot / "results"
    published_dir = qroot / "published"
    incidents_dir = qroot / "maintenance" / "incidents"

    def _dir_sig(d: Path) -> str:
        if not d.is_dir():
            return "ABSENT"
        st = d.stat()
        return f"{st.st_mtime_ns}:{sum(1 for _ in d.iterdir())}"

    current_sigs = {
        "drafts": _dir_sig(drafts_dir),
        "pending": _dir_sig(pending_dir),
        "processing": _dir_sig(processing_dir),
        "results": _dir_sig(results_dir),
        "published": _dir_sig(published_dir),
        "incidents": _dir_sig(incidents_dir),
    }

    need_full = bool(
        force_full
        or not prior_state
        or (now_ts - last_full_epoch) >= full_reconcile_interval
        or current_sigs != (prior_state.get("dir_signatures") or {})
    )
    scan_mode = "FULL" if (force_full or not prior_state or (now_ts - last_full_epoch) >= full_reconcile_interval) else (
        "INCREMENTAL" if current_sigs != (prior_state.get("dir_signatures") or {}) else "CACHED_INCREMENTAL"
    )

    if scan_mode == "CACHED_INCREMENTAL" and isinstance(prior_state.get("last_report"), dict):
        cached = dict(prior_state["last_report"])
        cached["scan_mode"] = "CACHED_INCREMENTAL"
        cached["at_utc"] = utc_now()
        cached["duration_ms"] = round((time.monotonic() - t0) * 1000.0, 2)
        return cached

    results_ids = {p.stem for p in results_dir.glob("*.json")} if results_dir.is_dir() else set()
    done_ids = {p.stem for p in done_dir.glob("*.json")} if done_dir.is_dir() else set()
    rejected_ids = {p.stem for p in rejected_dir.glob("*.json")} if rejected_dir.is_dir() else set()
    pending_ids = {p.stem for p in pending_dir.glob("*.json")} if pending_dir.is_dir() else set()
    processing_ids = {p.stem for p in processing_dir.glob("*.json")} if processing_dir.is_dir() else set()
    settled_ids = results_ids | done_ids | rejected_ids | pending_ids | processing_ids

    rem_in = remote_inbox_ids if remote_inbox_ids is not None else _git_ls_tree_stems(root, "origin/worker/requests", "worker_queue/inbox/")
    rem_res = remote_result_ids if remote_result_ids is not None else _git_ls_tree_stems(root, "origin/worker/results", "worker_queue/results/")
    active_claims = _active_publisher_claim_ids(cdir)

    persistent_drafts: list[dict[str, Any]] = []
    transient_drafts: list[dict[str, Any]] = []
    corrupt_drafts: list[dict[str, Any]] = []

    if drafts_dir.is_dir():
        for path in sorted(drafts_dir.glob("*.json")):
            jid = path.stem
            if jid in settled_ids or jid in rem_res:
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            age_s = max(0.0, now_ts - st.st_mtime)
            agent_id = f"queue-publisher-{_safe_id(jid)}"
            in_flight = (
                age_s < draft_grace_seconds
                or agent_id in active_claims
                or jid in rem_in
            )
            try:
                raw_obj = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(raw_obj, dict):
                    raise ValueError("DRAFT_NOT_JSON_OBJECT")
            except Exception as exc:
                forensic = build_corrupt_draft_forensic(path, exc)
                corrupt_drafts.append(forensic)
                continue

            if _is_non_executable_prepared_artifact(raw_obj):
                continue

            mode = str(raw_obj.get("mode") or "UNKNOWN").upper()
            bc = str((raw_obj.get("scheduling") or {}).get("bounded_context") or "UNBOUNDED_LEGACY").strip().upper()
            actions = raw_obj.get("actions") if isinstance(raw_obj.get("actions"), list) else []
            entry = {
                "job_id": jid,
                "domain": bc,
                "mode": mode,
                "actions_count": len(actions),
                "age_seconds": int(age_s),
                "in_remote_inbox": jid in rem_in,
                "active_claim": agent_id in active_claims,
                "production_allowed": bool(raw_obj.get("production_allowed") is True),
                "fingerprint": _canonical_draft_fingerprint(raw_obj),
                "recovery_category": classify_recovery_category(
                    blocker_type="PERSISTENT_UNPUBLISHED_DRAFT",
                    mode=mode,
                    actions_count=len(actions),
                )["recovery_category"],
            }
            if in_flight:
                transient_drafts.append(entry)
            else:
                persistent_drafts.append(entry)

    # Stale processing
    stale_processing: list[dict[str, Any]] = []
    if processing_dir.is_dir():
        for path in sorted(processing_dir.glob("*.json")):
            age_s = max(0.0, now_ts - path.stat().st_mtime)
            if age_s >= 120:
                stale_processing.append({"job_id": path.stem, "age_seconds": int(age_s)})

    # Pending audit evidence certifications (excluding items already reconciled in the historical ledger)
    hist_ledger = _load_historical_reconciliation_ledger(qroot)
    hist_pa_map = hist_ledger.get("pending_audit_reconciled") if isinstance(hist_ledger.get("pending_audit_reconciled"), Mapping) else {}
    pending_audit_stale: list[dict[str, Any]] = []
    historical_reconciled_pa_count = 0
    if published_dir.is_dir():
        for path in sorted(published_dir.glob("*.json")):
            try:
                txt = path.read_text(encoding="utf-8")
            except OSError:
                continue
            if "certification=PENDING_AUDIT_EVIDENCE" not in txt:
                continue
            jid = path.stem
            if jid in hist_pa_map:
                historical_reconciled_pa_count += 1
                continue
            age_s = max(0.0, now_ts - path.stat().st_mtime)
            if age_s < pending_audit_grace_seconds:
                continue
            res_obj = _read_json_safe(results_dir / f"{jid}.json") or {}
            dev_sha = str(
                res_obj.get("development_sha")
                or res_obj.get("candidate_sha")
                or res_obj.get("commit_created")
                or ""
            ).strip()
            has_attest = bool(_SHA_RE.fullmatch(dev_sha) and (adir / f"{dev_sha}.json").is_file())
            pending_audit_stale.append({
                "job_id": jid,
                "status": res_obj.get("status"),
                "development_sha": dev_sha or None,
                "has_attestation": has_attest,
                "age_seconds": int(age_s),
            })

    # Orphan branches
    orphan_branches = _list_orphan_publisher_branches(root, cdir)

    # Orphan claims count from control plane or direct scan
    orphan_claims_count = int((claims_summary or {}).get("quarantined") or 0)

    # Classify recent failure signals (MCP, Git/Mirror, Runtime, Dependency, Known/Unknown)
    mcp_failures = 0
    git_mirror_failures = 0
    runtime_failures = 0
    dependency_failures = 0
    known_failures = 0
    unknown_failures = 0

    if isinstance(ff, Mapping) and str(ff.get("ff") or "") not in ("", "ALREADY_ALIGNED", "FAST_FORWARDED"):
        git_mirror_failures += 1
    if isinstance(runtime, Mapping) and runtime.get("runtime_repair_needed") is True:
        runtime_failures += 1

    if incidents_dir.is_dir():
        for inc_path in sorted(incidents_dir.glob("*.json")):
            inc = _read_json_safe(inc_path)
            if not isinstance(inc, dict):
                continue
            st_val = str(inc.get("state") or "").upper()
            if st_val in {"CERTIFIED", "SUPERSEDED", "ESCALATED_HUMAN_REQUIRED"}:
                continue
            src_id = str(inc.get("source_job_id") or "").strip()
            src_res = _read_json_safe(results_dir / f"{src_id}.json") if src_id else None
            tax = auto_loop.classify_failure_taxonomy(
                status=str((src_res or {}).get("status") or inc.get("source_status") or ""),
                blockers=list((src_res or {}).get("blockers") or []),
                error_code=str(inc.get("problem_signature") or ""),
                causal_evidence={"incident_id": inc_path.stem},
            )
            fc = str(tax.get("failure_class") or "")
            if fc == "UNCLASSIFIED_NON_RECOVERABLE":
                unknown_failures += 1
            else:
                known_failures += 1
            if fc in {"UNKNOWN_MCP_CAPABILITY", "CONNECTION_LOSS", "MCP_CONNECTOR_INTERNAL_ERROR", "MCP_CONNECTOR_UPSTREAM_TIMEOUT", "MCP_CONNECTOR_UPSTREAM_UNAVAILABLE", "MCP_CONNECTOR_PROTOCOL_ERROR"}:
                mcp_failures += 1
            if fc in {"GIT_MIRROR_DIVERGENCE", "CONCURRENCY_CONFLICT", "INCOMPLETE_PUBLICATION", "ORPHAN_PUBLISHER_CLAIM_DEADLOCK"}:
                git_mirror_failures += 1
            if fc in {"RUNTIME_RESTART_OR_TRANSIENT", "STUCK_OR_EXPIRED_JOB"}:
                runtime_failures += 1
            if fc == "MISSING_DEPENDENCY":
                dependency_failures += 1

    mcp_connector_summary = summarize_mcp_connector_incidents(
        state_root=qroot,
        now_epoch=now_ts,
    )
    mcp_failures += int(mcp_connector_summary.get("total_recent") or 0)
    session_interruption_incidents = list_agent_session_interruption_incidents(
        state_root=qroot,
        limit=25,
    )

    degraded = bool(
        (isinstance(runtime, Mapping) and runtime.get("runtime_repair_needed") is True)
        or (isinstance(ff, Mapping) and str(ff.get("ff") or "") not in ("", "ALREADY_ALIGNED", "FAST_FORWARDED"))
        or len(stale_processing) > 0
    )

    by_domain: dict[str, int] = {}
    for item in persistent_drafts:
        dom = item["domain"]
        by_domain[dom] = by_domain.get(dom, 0) + 1

    report: dict[str, Any] = {
        "schema": SCHEMA_DETECTION,
        "at_utc": utc_now(),
        "scan_mode": scan_mode,
        "duration_ms": round((time.monotonic() - t0) * 1000.0, 2),
        "system_degraded": degraded,
        "domain_isolation_active": True,
        "counts": {
            "persistent_drafts": len(persistent_drafts),
            "transient_drafts": len(transient_drafts),
            "corrupt_drafts": len(corrupt_drafts),
            "stale_processing": len(stale_processing),
            "orphan_claims": orphan_claims_count,
            "orphan_branches": len(orphan_branches),
            "pending_audit_stale": len(pending_audit_stale),
            "mcp_failures": mcp_failures,
            "mcp_connector_recent_incidents": int(mcp_connector_summary.get("total_recent") or 0),
            "git_mirror_failures": git_mirror_failures,
            "runtime_failures": runtime_failures,
            "dependency_failures": dependency_failures,
            "known_failures": known_failures,
            "unknown_failures": unknown_failures,
        },
        "mcp_connector_incidents": mcp_connector_summary,
        "agent_session_interruption_incidents": session_interruption_incidents,
        "persistent_drafts_by_domain": dict(sorted(by_domain.items())),
        "persistent_drafts": persistent_drafts[:100],
        "transient_drafts": transient_drafts[:50],
        "corrupt_drafts": corrupt_drafts[:50],
        "stale_processing": stale_processing[:50],
        "orphan_branches": orphan_branches[:50],
        "pending_audit_stale_count": len(pending_audit_stale),
        "pending_audit_with_attestation_count": sum(1 for x in pending_audit_stale if x["has_attestation"]),
        "historical_reconciled_pending_audit_count": historical_reconciled_pa_count,
        "historical_reconciled_drafts_count": int(hist_ledger.get("historical_drafts_classified_count") or 0),
        "production_touched": False,
    }

    try:
        _atomic_write_json(
            scanner_state_path,
            {
                "last_full_reconcile_epoch": now_ts if scan_mode == "FULL" else last_full_epoch,
                "dir_signatures": current_sigs,
                "last_report": report,
            },
        )
    except OSError:
        pass

    return report


def evaluate_draft_recovery_eligibility(
    draft_path: Path,
    *,
    repo_root: Path,
    state_root: Path,
    claims_dir: Path,
    circuit_state_dir: Path,
    remote_inbox_ids: set[str],
    remote_result_ids: set[str],
    authorization_context: Mapping[str, Any] | None = None,
    now_epoch: float | None = None,
    min_mtime_epoch: float | None = None,
    adopted_job_ids: set[str] | None = None,
    draft_grace_seconds: int = DRAFT_GRACE_SECONDS,
) -> dict[str, Any]:
    """9-point fail-closed eligibility gate before recovering any persistent READ_ONLY draft."""
    now_ts = float(now_epoch if now_epoch is not None else time.time())
    job_id = draft_path.stem

    if not draft_path.is_file():
        return {"eligible": False, "action": "SKIP_MISSING", "reason": "DRAFT_NOT_FOUND", "job_id": job_id, "production_touched": False}

    st = draft_path.stat()
    age_s = max(0.0, now_ts - st.st_mtime)
    if age_s < draft_grace_seconds:
        return {"eligible": False, "action": "DEFER_TRANSIENT", "reason": "TRANSIENT_DRAFT_WITHIN_GRACE", "job_id": job_id, "age_seconds": int(age_s), "production_touched": False}

    # Check active claim or existing lifecycle state (duplicate prevention + crash/restart safety)
    agent_id = f"queue-publisher-{_safe_id(job_id)}"
    if agent_id in _active_publisher_claim_ids(claims_dir):
        return {"eligible": False, "action": "DEFER_TRANSIENT", "reason": "ACTIVE_PUBLISHER_CLAIM", "job_id": job_id, "production_touched": False}

    for sub in ("pending", "processing", "done", "rejected", "results"):
        if (state_root / sub / f"{job_id}.json").is_file():
            return {"eligible": False, "action": "DUPLICATE_PREVENTED", "reason": f"ALREADY_IN_LOCAL_{sub.upper()}", "job_id": job_id, "production_touched": False}
    if job_id in remote_inbox_ids:
        return {"eligible": False, "action": "DUPLICATE_PREVENTED", "reason": "ALREADY_IN_REMOTE_INBOX", "job_id": job_id, "production_touched": False}
    if job_id in remote_result_ids:
        return {"eligible": False, "action": "DUPLICATE_PREVENTED", "reason": "ALREADY_IN_REMOTE_RESULTS", "job_id": job_id, "production_touched": False}

    # Parse JSON fail-closed (never reconstruct corrupt draft)
    try:
        payload = json.loads(draft_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("DRAFT_NOT_JSON_OBJECT")
    except Exception as exc:
        return {
            "eligible": False,
            "action": "ESCALATE_CORRUPT",
            "reason": "CORRUPT_DRAFT_JSON",
            "job_id": job_id,
            "forensic": build_corrupt_draft_forensic(draft_path, exc),
            "production_touched": False,
        }

    # Cutoff boundary: avoid mass-replaying historical backlog unless explicitly adopted
    adopted = adopted_job_ids or set()
    if min_mtime_epoch is not None and st.st_mtime < min_mtime_epoch and job_id not in adopted:
        return {"eligible": False, "action": "DEFER_HISTORICAL_UNADOPTED", "reason": "PRE_CUTOFF_HISTORICAL_DRAFT", "job_id": job_id, "production_touched": False}

    # Strict contract & mode checks
    if _is_non_executable_prepared_artifact(payload):
        return {
            "eligible": False,
            "action": "SKIP_NON_EXECUTABLE_PREPARED",
            "reason": "PREPARED_PACKAGE_NOT_EXECUTABLE_DRAFT",
            "job_id": job_id,
            "production_touched": False,
        }
    if payload.get("production_allowed") is not False:
        return {"eligible": False, "action": "ESCALATE_POLICY", "reason": "PRODUCTION_FORBIDDEN", "job_id": job_id, "production_touched": False}
    if str(payload.get("job_id") or "").strip() != job_id:
        return {"eligible": False, "action": "ESCALATE_CONTRACT", "reason": "DRAFT_JOB_ID_MISMATCH", "job_id": job_id, "production_touched": False}

    mode = str(payload.get("mode") or "").strip().upper()
    actions = payload.get("actions")
    if mode != "READ_ONLY" or not isinstance(actions, list) or len(actions) > 0:
        cat = classify_recovery_category(
            blocker_type="PERSISTENT_UNPUBLISHED_DRAFT",
            mode=mode,
            actions_count=len(actions) if isinstance(actions, list) else 1,
        )
        return {
            "eligible": False,
            "action": "ESCALATE_HUMAN_REQUIRED",
            "reason": f"NON_READONLY_DRAFT:{cat['recovery_category']}",
            "recovery_category": cat["recovery_category"],
            "job_id": job_id,
            "production_touched": False,
        }

    # Explicit revoked/expired authorization always fails closed as policy denial
    if isinstance(authorization_context, dict) and authorization_context.get("revoked") is True:
        return {
            "eligible": False,
            "action": "ESCALATE_POLICY",
            "reason": "AUTHORIZATION_REVOKED",
            "job_id": job_id,
            "production_touched": False,
        }

    # Validate template contract via canonical bridge
    validation_errors = job_bridge.validate(payload)
    if validation_errors:
        return {
            "eligible": False,
            "action": "ESCALATE_CONTRACT",
            "reason": "INVALID_DRAFT_CONTRACT:" + ",".join(validation_errors[:5]),
            "job_id": job_id,
            "production_touched": False,
        }

    # Requester identity check (never invent requester or request_key)
    requester = payload.get("requester")
    req_email = str(requester.get("email") or "").strip().lower() if isinstance(requester, dict) else ""
    if not req_email or "@" not in req_email:
        return {"eligible": False, "action": "ESCALATE_RBAC", "reason": "REQUESTER_IDENTITY_MISSING", "job_id": job_id, "production_touched": False}

    # Autonomous Execution Policy check (canonical Tier 1 READ_ONLY + revocation/expiration)
    gate_spec = {
        "gate_id": f"RECOVER-{job_id[:40]}",
        "job_id": job_id,
        "mutation_class": "READ_ONLY",
        "production_allowed": False,
        "job_template": payload,
    }
    policy_eval = policy_ctrl.evaluate_autonomous_policy(
        gate_spec,
        authorization_classes=("READ_ONLY_AUTONOMOUS",),
        authorization_context=authorization_context,
    )
    if not policy_eval.get("allowed"):
        return {
            "eligible": False,
            "action": "ESCALATE_POLICY",
            "reason": str(policy_eval.get("reason") or "POLICY_DENIED"),
            "policy": policy_eval,
            "job_id": job_id,
            "production_touched": False,
        }

    # Circuit breaker + exponential backoff check
    cb_key = f"draft_recovery:{job_id[:80]}"
    cb_prior = _read_json_safe(auto_loop._circuit_path(cb_key, state_dir=circuit_state_dir)) or {}
    consec_fail = int(cb_prior.get("consecutive_failures") or 0)
    backoff_s = compute_exponential_backoff(consec_fail)
    circuit = auto_loop.evaluate_circuit_breaker(
        cb_key,
        max_failures=3,
        cooldown_seconds=max(300, backoff_s),
        now_epoch=now_ts,
        state_dir=circuit_state_dir,
    )
    if not circuit.get("allow_attempt"):
        return {
            "eligible": False,
            "action": "CIRCUIT_OPEN",
            "reason": str(circuit.get("reason") or "CIRCUIT_OPEN_MAX_FAILURES"),
            "circuit_breaker": circuit,
            "job_id": job_id,
            "production_touched": False,
        }
    last_fail_ts = float(cb_prior.get("last_failure_epoch") or 0.0)
    if consec_fail > 0 and backoff_s > 0 and (now_ts - last_fail_ts) < backoff_s:
        return {
            "eligible": False,
            "action": "BACKOFF_WAIT",
            "reason": "EXPONENTIAL_BACKOFF_ACTIVE",
            "backoff_remaining_seconds": int(backoff_s - (now_ts - last_fail_ts)),
            "job_id": job_id,
            "production_touched": False,
        }

    return {
        "eligible": True,
        "action": "READY_FOR_IDEMPOTENT_RECOVERY",
        "reason": "OPERATIONAL_IDEMPOTENT_RECOVERY_AUTHORIZED",
        "recovery_category": "OPERATIONAL_IDEMPOTENT_RECOVERY",
        "job_id": job_id,
        "fingerprint": _canonical_draft_fingerprint(payload),
        "circuit_key": cb_key,
        "payload": payload,
        "policy": policy_eval,
        "production_touched": False,
    }


def recover_persistent_readonly_draft(
    draft_path: Path,
    *,
    repo_root: Path,
    state_root: Path,
    claims_dir: Path,
    circuit_state_dir: Path,
    remote_inbox_ids: set[str],
    remote_result_ids: set[str],
    authorization_context: Mapping[str, Any] | None = None,
    submit_fn: Any = None,
    now_epoch: float | None = None,
    min_mtime_epoch: float | None = None,
    adopted_job_ids: set[str] | None = None,
    draft_grace_seconds: int = DRAFT_GRACE_SECONDS,
) -> dict[str, Any]:
    """Execute one idempotent operational recovery via canonical gate_chain_publisher.submit()."""
    check = evaluate_draft_recovery_eligibility(
        draft_path,
        repo_root=repo_root,
        state_root=state_root,
        claims_dir=claims_dir,
        circuit_state_dir=circuit_state_dir,
        remote_inbox_ids=remote_inbox_ids,
        remote_result_ids=remote_result_ids,
        authorization_context=authorization_context,
        now_epoch=now_epoch,
        min_mtime_epoch=min_mtime_epoch,
        adopted_job_ids=adopted_job_ids,
        draft_grace_seconds=draft_grace_seconds,
    )
    if not check.get("eligible"):
        if check.get("action") == "ESCALATE_CORRUPT" and isinstance(check.get("forensic"), dict):
            forensic_path = state_root / "maintenance" / "forensics" / f"{draft_path.stem}.json"
            try:
                _atomic_write_json(forensic_path, check["forensic"])
            except OSError:
                pass
        return check

    publisher_submit = submit_fn or gcp.submit
    cb_key = check["circuit_key"]
    original_payload = check["payload"]  # Exact original payload preserved; zero invented request_key!
    try:
        pub = publisher_submit(original_payload, require_convergence=False)
    except Exception as exc:
        auto_loop.record_circuit_outcome(
            cb_key,
            certified_success=False,
            failure_class=f"DRAFT_RECOVERY_SUBMIT_ERROR:{type(exc).__name__}",
            now_epoch=now_epoch,
            state_dir=circuit_state_dir,
        )
        return {
            "eligible": True,
            "recovered": False,
            "action": "RECOVERY_FAILED_RECORDED",
            "job_id": check["job_id"],
            "reason": f"{type(exc).__name__}:{str(exc)[:200]}",
            "production_touched": False,
        }

    pub_status = str((pub or {}).get("status") or "").upper()
    if pub_status in {"SUBMITTED", "PUBLISHED", "EXISTS"}:
        # Operational enqueue succeeded; independent certification stays with Worker + Publisher + Auditor.
        auto_loop.record_circuit_outcome(
            cb_key,
            certified_success=True,
            now_epoch=now_epoch,
            state_dir=circuit_state_dir,
        )
        return {
            "eligible": True,
            "recovered": True,
            "action": "RECOVERED_VIA_CANONICAL_PUBLISHER",
            "recovery_category": "OPERATIONAL_IDEMPOTENT_RECOVERY",
            "job_id": check["job_id"],
            "fingerprint": check["fingerprint"],
            "publication_status": pub_status,
            "independent_certification_pending": True,
            "production_touched": False,
        }

    pub_reason_raw = str((pub or {}).get("reason") or "").strip()
    pub_reason_safe = pub_reason_raw[:160] if pub_reason_raw and not any(
        tok in pub_reason_raw.lower() for tok in ("ghp_", "token", "password", "secret", "bearer ")
    ) else None

    auto_loop.record_circuit_outcome(
        cb_key,
        certified_success=False,
        failure_class=f"DRAFT_RECOVERY_STATUS:{pub_status or 'UNKNOWN'}",
        now_epoch=now_epoch,
        state_dir=circuit_state_dir,
    )
    return {
        "eligible": True,
        "recovered": False,
        "action": "RECOVERY_REJECTED",
        "job_id": check["job_id"],
        "publication_status": pub_status,
        "publication_reason": pub_reason_safe,
        "production_touched": False,
    }


def diagnose_unknown_incident(
    *,
    incident_id: str,
    source_job_id: str = "",
    status: str = "",
    blockers: list[str] | tuple[str, ...] = (),
    error_code: str = "",
    state_root: Path | None = None,
    detail_collector: Any = None,
) -> dict[str, Any]:
    """Governed 8-step READ_ONLY autonomous diagnostic pipeline for unknown incidents.

    Never applies mutations outside Autonomous Execution Policy; never fabricates evidence.
    """
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    diag_dir = qroot / "maintenance" / "diagnostics"

    # 1. Collect sanitized causal evidence (READ_ONLY)
    causal_evidence: dict[str, Any] = {}
    if source_job_id:
        collector = detail_collector or detail_read.collect
        try:
            orig_results = detail_read.RESULTS
            try:
                detail_read.RESULTS = qroot / "results"
                ev = collector(source_job_id)
            finally:
                detail_read.RESULTS = orig_results
            if isinstance(ev, dict):
                causal_evidence = {
                    "source_job_id": ev.get("source_job_id"),
                    "result_status": ev.get("result_status"),
                    "failed_check_count": ev.get("failed_check_count"),
                    "blockers": ev.get("blockers") or [],
                    "evidence_status": ev.get("evidence_status"),
                    "assertion_sample": [
                        line
                        for chk in (ev.get("failed_checks") or [])[:3]
                        if isinstance(chk, dict)
                        for line in (chk.get("assertion_lines") or [])[:5]
                    ][:10],
                }
        except Exception as exc:
            causal_evidence = {"collection_error": type(exc).__name__}

    # 2-3. Classify taxonomy & risk
    effective_blockers = list(blockers) or list(causal_evidence.get("blockers") or [])
    effective_status = status or str(causal_evidence.get("result_status") or "")
    tax = auto_loop.classify_failure_taxonomy(
        status=effective_status,
        blockers=effective_blockers,
        error_code=error_code,
        causal_evidence=causal_evidence or {"incident_id": incident_id},
    )
    cat = tax.get("category") or "NON_RECOVERABLE"
    risk_level = (
        "CRITICAL" if cat == "SECURITY"
        else ("HIGH" if cat in {"BUSINESS", "NON_RECOVERABLE"} else ("MEDIUM" if cat == "CONTRACT" else "LOW"))
    )

    # 4. Consult Knowledge Loop lessons & learned capabilities
    lesson = auto_loop.lookup_canonical_lesson(
        failure_class=str(tax.get("failure_class") or ""),
        problem_signature=error_code,
        source_job_id=source_job_id,
    )
    matched_learned: list[str] = []
    try:
        for cap in learned_registry.iter_learned_capabilities():
            if (
                incident_id in cap.incident_ids
                or (error_code and cap.problem_signature == error_code.strip().upper())
            ):
                matched_learned.append(cap.code)
    except Exception:
        pass

    # 5. Formulate hypothesis & candidate action (strictly read-only proposal)
    if lesson is not None:
        hypothesis = f"Coincidencia con leccion canonica {lesson['lesson_id']}: {lesson['root_cause']}"
        candidate_proposal = f"Aplicar guardrail reutilizable: {lesson['reusable_guardrail']}"
    elif matched_learned:
        hypothesis = f"Coincidencia con capacidad aprendida registrada: {', '.join(matched_learned)}"
        candidate_proposal = f"Evaluar capacidad aprendida {matched_learned[0]} bajo politica autonoma y auditoria independiente."
    elif causal_evidence.get("assertion_sample"):
        hypothesis = f"Falla determinista observada en checks: {causal_evidence['assertion_sample'][0]}"
        candidate_proposal = "Requiere revision de contrato y pruebas aisladas antes de cualquier mutacion."
    else:
        hypothesis = f"Incidente sin firma conocida ({tax.get('failure_class')}); evidencia causal insuficiente para mutacion autonoma."
        candidate_proposal = "Escalar a revision humana con evidencia sanitaria; prohibida mutacion no autorizada."

    # 6-8. Policy boundary (never auto-apply unknown repair outside policy)
    auto_mutation_authorized = False
    dossier: dict[str, Any] = {
        "schema": SCHEMA_DIAGNOSTIC,
        "incident_id": incident_id,
        "source_job_id": source_job_id or None,
        "diagnosed_at_utc": utc_now(),
        "causal_evidence": causal_evidence,
        "classification": tax,
        "risk_level": risk_level,
        "matched_lesson_id": lesson["lesson_id"] if lesson else None,
        "matched_learned_capabilities": matched_learned,
        "hypothesis": hypothesis,
        "candidate_proposal": candidate_proposal,
        "auto_mutation_authorized": auto_mutation_authorized,
        "independent_certification_required": True,
        "learning_allowed_only_if_certified": True,
        "recommended_action": "ESCALATED_HUMAN_REQUIRED" if risk_level in {"CRITICAL", "HIGH"} else "PLAN_WITH_POLICY_GATE",
        "production_touched": False,
    }
    try:
        _atomic_write_json(diag_dir / f"{_safe_id(incident_id)}.json", dossier)
    except OSError:
        pass
    return dossier


def advance_lifecycle_recovery(
    detection: Mapping[str, Any],
    *,
    repo_root: Path | None = None,
    state_root: Path | None = None,
    claims_dir: Path | None = None,
    automation_state: Mapping[str, Any] | None = None,
    authorization_context: Mapping[str, Any] | None = None,
    submit_fn: Any = None,
    now_epoch: float | None = None,
    max_recoveries_per_cycle: int = MAX_RECOVERIES_PER_CYCLE,
    remote_inbox_ids: set[str] | None = None,
    remote_result_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Bounded operational recovery pass (max 1/cycle, suspended on degradation)."""
    root = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
    qroot = state_root or (root / ".git" / "universal-worker-queue")
    cdir = claims_dir or (root / ".git" / "agent-guard" / "state" / "claims")
    cb_dir = qroot / "maintenance" / "circuit_breakers"

    if detection.get("system_degraded") is True:
        return {
            "schema": SCHEMA_RECOVERY,
            "at_utc": utc_now(),
            "status": "SUSPENDED_DEGRADATION",
            "recoveries_attempted": 0,
            "recoveries_succeeded": 0,
            "actions": [],
            "production_touched": False,
        }

    auto_ok = bool(
        isinstance(automation_state, Mapping)
        and automation_state.get("valid") is True
        and automation_state.get("enabled") is True
        and automation_state.get("production_allowed") is False
    )
    if not auto_ok:
        return {
            "schema": SCHEMA_RECOVERY,
            "at_utc": utc_now(),
            "status": "OBSERVE_ONLY_AUTOMATION_DISABLED",
            "recoveries_attempted": 0,
            "recoveries_succeeded": 0,
            "actions": [],
            "production_touched": False,
        }

    min_mtime_epoch: float | None = None
    enabled_at_raw = str((automation_state or {}).get("enabled_at_utc") or "").strip()
    if enabled_at_raw:
        try:
            min_mtime_epoch = datetime.fromisoformat(enabled_at_raw.replace("Z", "+00:00")).timestamp()
        except ValueError:
            min_mtime_epoch = None
    adopted = set((automation_state or {}).get("adopted_job_ids") or ())

    # Record forensic artifacts for corrupt drafts without ever modifying/reconstructing them
    actions_log: list[dict[str, Any]] = []
    for corrupt in (detection.get("corrupt_drafts") or [])[:5]:
        if isinstance(corrupt, dict) and corrupt.get("job_id"):
            fpath = qroot / "maintenance" / "forensics" / f"{corrupt['job_id']}.json"
            if not fpath.is_file():
                try:
                    _atomic_write_json(fpath, corrupt)
                except OSError:
                    pass
            actions_log.append({
                "job_id": corrupt["job_id"],
                "action": "FORENSIC_RECORDED_ESCALATED",
                "recovery_category": "UNKNOWN_INCIDENT",
                "production_touched": False,
            })

    rem_in = remote_inbox_ids if remote_inbox_ids is not None else _git_ls_tree_stems(root, "origin/worker/requests", "worker_queue/inbox/")
    rem_res = remote_result_ids if remote_result_ids is not None else _git_ls_tree_stems(root, "origin/worker/results", "worker_queue/results/")

    attempted = 0
    succeeded = 0
    budget = max(1, int(max_recoveries_per_cycle))
    isolated_failed_domains: set[str] = set()

    # Order persistent drafts round-robin by domain so a failing domain never starves other domains
    by_dom_buckets: dict[str, list[dict[str, Any]]] = {}
    for item in detection.get("persistent_drafts") or []:
        if not isinstance(item, dict):
            continue
        if item.get("recovery_category") != "OPERATIONAL_IDEMPOTENT_RECOVERY":
            continue
        dom = str(item.get("domain") or "UNBOUNDED_LEGACY").strip().upper()
        by_dom_buckets.setdefault(dom, []).append(item)

    ordered_candidates: list[dict[str, Any]] = []
    dom_keys = sorted(by_dom_buckets)
    idx = 0
    while True:
        added_any = False
        for dom in dom_keys:
            bucket = by_dom_buckets[dom]
            if idx < len(bucket):
                ordered_candidates.append(bucket[idx])
                added_any = True
        if not added_any:
            break
        idx += 1

    for item in ordered_candidates:
        if attempted >= budget:
            break
        jid = str(item.get("job_id") or "").strip()
        dom = str(item.get("domain") or "UNBOUNDED_LEGACY").strip().upper()
        if not jid or dom in isolated_failed_domains:
            continue
        draft_path = qroot / "drafts" / f"{jid}.json"
        outcome = recover_persistent_readonly_draft(
            draft_path,
            repo_root=root,
            state_root=qroot,
            claims_dir=cdir,
            circuit_state_dir=cb_dir,
            remote_inbox_ids=rem_in,
            remote_result_ids=rem_res,
            authorization_context=authorization_context,
            submit_fn=submit_fn,
            now_epoch=now_epoch,
            min_mtime_epoch=min_mtime_epoch,
            adopted_job_ids=adopted,
        )
        if outcome.get("action") in {
            "RECOVERED_VIA_CANONICAL_PUBLISHER",
            "RECOVERY_FAILED_RECORDED",
            "RECOVERY_REJECTED",
        }:
            attempted += 1
            if outcome.get("recovered") is True:
                succeeded += 1
                rem_in.add(jid)
            else:
                isolated_failed_domains.add(dom)
            actions_log.append({**outcome, "domain": dom})

    # Bounded authorized auto-resume for concurrency-blocked objectives (shares cycle budget)
    resumable_candidates = scan_resumable_concurrency_blocked_objectives(
        repo_root=root,
        state_root=qroot,
        now_epoch=now_epoch,
    )
    authorized_resume_ids = set((automation_state or {}).get("authorized_resume_job_ids") or ())
    resumes_evaluated = 0
    for cand in resumable_candidates:
        if attempted >= budget:
            break
        if cand.get("already_has_resume"):
            continue
        resumes_evaluated += 1
        r_out = resume_authorized_concurrency_blocked_objective(
            str(cand["job_id"]),
            repo_root=root,
            state_root=qroot,
            circuit_state_dir=cb_dir,
            authorization_context=authorization_context,
            authorized_resume_job_ids=authorized_resume_ids,
            submit_fn=submit_fn,
            now_epoch=now_epoch,
        )
        if r_out.get("action") in {
            "RESUMED_VIA_CANONICAL_PUBLISHER",
            "RESUME_FAILED_RECORDED",
            "RESUME_REJECTED",
        }:
            attempted += 1
            if r_out.get("resumed") is True:
                succeeded += 1
            actions_log.append(r_out)

    return {
        "schema": SCHEMA_RECOVERY,
        "at_utc": utc_now(),
        "status": "ACTIVE",
        "domain_isolation_active": True,
        "isolated_failed_domains": sorted(isolated_failed_domains),
        "resumable_concurrency_candidates": len(resumable_candidates),
        "resumes_evaluated": resumes_evaluated,
        "max_recoveries_per_cycle": budget,
        "recoveries_attempted": attempted,
        "recoveries_succeeded": succeeded,
        "actions": actions_log,
        "production_touched": False,
    }


# ============================================================================
# Gate P2D — Canonical Gate Authorization & Authorized Concurrency Auto-Resume
# ============================================================================

SCHEMA_GATE_AUTHORIZATION = "edarsahub.gate-authorization.v1"
SCHEMA_CONCURRENCY_RESUME = "edarsahub.worker-concurrency-resume.v1"
SCHEMA_HISTORICAL_RECONCILIATION = "edarsahub.worker-historical-reconciliation.v1"
HISTORICAL_RECONCILIATION_FILENAME = "historical_reconciliation_ledger.json"
HISTORICAL_DRAFT_AGE_SECONDS = int(os.environ.get("EDARSAHUB_HISTORICAL_DRAFT_AGE_SECONDS", str(86400 * 3)))
CONCURRENCY_BLOCKED_STATUSES = frozenset({
    "GIT_WORKTREE_NOT_CLEAN",
    "BLOCKED_LOCAL_DIRTY",
    "CONCURRENT_SCOPE_CONFLICT",
    "GIT_LOCK_BUSY",
    "BLOCKED_CONVERGENCE",
    "RUNTIME_NOT_CONVERGED",
})
MAX_CONCURRENCY_RESUMES_PER_JOB = 2


def _authorization_dir(state_root: Path) -> Path:
    return state_root / "maintenance" / "authorizations"


def _parse_iso_utc_dt(value: Any) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def list_active_gate_authorizations(
    *,
    state_root: Path | None = None,
    now_utc: datetime | None = None,
) -> list[dict[str, Any]]:
    """Return all currently valid, non-expired, non-revoked, non-production materialized Gate authorizations."""
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    adir = _authorization_dir(qroot)
    if not adir.is_dir():
        return []
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    active: list[dict[str, Any]] = []
    for path in sorted(adir.glob("*.json")):
        raw = _read_json_safe(path)
        if not isinstance(raw, dict) or raw.get("schema") != SCHEMA_GATE_AUTHORIZATION:
            continue
        if raw.get("production_allowed") is not False:
            continue
        if raw.get("revoked") is True:
            continue
        auth_id = str(raw.get("authorization_id") or raw.get("authorization_ref") or "").strip()
        if not auth_id:
            continue
        expires_dt = _parse_iso_utc_dt(raw.get("expires_at_utc"))
        if expires_dt is None or expires_dt <= now:
            continue
        scope = raw.get("scope") if isinstance(raw.get("scope"), Mapping) else {}
        domains = [
            str(d).strip().upper()
            for d in (scope.get("domains") or ())
            if str(d).strip() and str(d).strip() != "*"
        ]
        if not domains:
            continue
        active.append({**raw, "authorization_path": str(path)})
    return active


def resolve_active_domain_authorization(
    domain: str,
    *,
    state_root: Path | None = None,
    required_class: str = "DEVELOPMENT_MUTATION",
    requested_paths: list[str] | tuple[str, ...] | set[str] | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any] | None:
    """Resolve the newest valid materialized Gate authorization matching a specific domain (fail-closed)."""
    dom = str(domain or "").strip().upper()
    if not dom or dom == "*":
        return None
    req_paths = {str(p).strip().lstrip("./") for p in (requested_paths or ()) if str(p).strip()}
    candidates: list[dict[str, Any]] = []
    for auth in list_active_gate_authorizations(state_root=state_root, now_utc=now_utc):
        scope = auth.get("scope") if isinstance(auth.get("scope"), Mapping) else {}
        domains = {str(d).strip().upper() for d in (scope.get("domains") or ()) if str(d).strip()}
        if dom not in domains or "*" in domains:
            continue
        allowed_paths = {str(p).strip().lstrip("./") for p in (scope.get("allowed_paths") or ()) if str(p).strip()}
        if req_paths and allowed_paths and not req_paths.issubset(allowed_paths):
            continue
        ver = verify_gate_authorization(
            str(auth.get("gate_id") or ""),
            domain=dom,
            required_class=required_class,
            state_root=state_root,
            now_utc=now_utc,
        )
        if ver.get("authorized") is True:
            candidates.append(auth)
    if not candidates:
        return None
    candidates.sort(key=lambda a: str(a.get("granted_at_utc") or ""), reverse=True)
    return candidates[0]


def _load_historical_reconciliation_ledger(state_root: Path) -> dict[str, Any]:
    path = state_root / "maintenance" / HISTORICAL_RECONCILIATION_FILENAME
    data = _read_json_safe(path)
    if isinstance(data, dict) and data.get("schema") == SCHEMA_HISTORICAL_RECONCILIATION:
        return data
    return {}


def reconcile_historical_queue_artifacts(
    *,
    repo_root: Path | None = None,
    state_root: Path | None = None,
    claims_dir: Path | None = None,
    attestations_dir: Path | None = None,
    now_epoch: float | None = None,
    historical_draft_age_seconds: int = HISTORICAL_DRAFT_AGE_SECONDS,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Non-destructive historical reconciliation ledger for superseded PENDING_AUDIT_EVIDENCE, legacy drafts, and abandoned publisher branches.

    Safety invariants:
    - NEVER deletes or alters historical results or corrupt drafts.
    - NEVER fabricates CERTIFIED status; records exact Git ancestry + attestation proof.
    - Only prunes abandoned local agent/queue-publisher/* branches with NO active claim and NO attached worktree,
      recording their commit SHA in the ledger first.
    """
    root = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
    qroot = state_root or (root / ".git" / "universal-worker-queue")
    cdir = claims_dir or (root / ".git" / "agent-guard" / "state" / "claims")
    adir = attestations_dir or (root / ".git" / "mirror-sync" / "reporting" / "test_attestations")
    now_ts = float(now_epoch if now_epoch is not None else time.time())

    ledger_path = qroot / "maintenance" / HISTORICAL_RECONCILIATION_FILENAME
    pub_dir = qroot / "published"
    res_dir = qroot / "results"
    drafts_dir = qroot / "drafts"
    done_dir = qroot / "done"
    rejected_dir = qroot / "rejected"
    pending_dir = qroot / "pending"
    processing_dir = qroot / "processing"

    def _dsig(d: Path) -> str:
        if not d.is_dir():
            return "ABSENT"
        st = d.stat()
        return f"{st.st_mtime_ns}:{sum(1 for _ in d.iterdir())}"

    sigs = {
        "published": _dsig(pub_dir),
        "drafts": _dsig(drafts_dir),
        "results": _dsig(res_dir),
    }
    prior = _load_historical_reconciliation_ledger(qroot)
    if not force_refresh and prior and prior.get("dir_signatures") == sigs:
        return {**prior, "ledger_path": str(ledger_path), "cached": True}

    def _is_ancestor(sha: str, ref: str) -> bool:
        proc = subprocess.run(
            ["git", "-C", str(root), "merge-base", "--is-ancestor", sha, ref],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
        return proc.returncode == 0

    def _files_identical(sha: str, ref: str, files: list[str]) -> bool:
        if not files:
            return False
        proc = subprocess.run(
            ["git", "-C", str(root), "diff", "--quiet", sha, ref, "--", *files],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
        return proc.returncode == 0

    # 1. Reconcile historical PENDING_AUDIT_EVIDENCE markers
    pending_reconciled: dict[str, dict[str, Any]] = {}
    live_pending_audit: list[str] = []
    if pub_dir.is_dir():
        for p in sorted(pub_dir.glob("*.json")):
            try:
                txt = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if "certification=PENDING_AUDIT_EVIDENCE" not in txt:
                continue
            jid = p.stem
            res_obj = _read_json_safe(res_dir / f"{jid}.json") or {}
            dev_sha = str(
                res_obj.get("development_sha")
                or res_obj.get("candidate_sha")
                or res_obj.get("commit_created")
                or ""
            ).strip().lower()
            files_changed = [str(f).strip() for f in (res_obj.get("files_changed") or []) if str(f).strip()]
            if not _SHA_RE.fullmatch(dev_sha):
                pending_reconciled[jid] = {
                    "classification": "HISTORICAL_LEGACY_NO_SHA",
                    "development_sha": None,
                    "has_attestation": False,
                    "reconciled_at_utc": utc_now(),
                }
                continue
            in_dev = _is_ancestor(dev_sha, "origin/Edarsahub_Desarrollo")
            in_mir = _is_ancestor(dev_sha, "origin/mirror/emergent-live")
            has_att = (adir / f"{dev_sha}.json").is_file()
            if in_dev and in_mir:
                if has_att and not _files_identical(dev_sha, "origin/Edarsahub_Desarrollo", files_changed):
                    pending_reconciled[jid] = {
                        "classification": "HISTORICAL_SUPERSEDED_ATTESTED",
                        "development_sha": dev_sha,
                        "in_development_history": True,
                        "in_mirror_history": True,
                        "has_attestation": True,
                        "files_superseded_by_later_commits": True,
                        "reconciled_at_utc": utc_now(),
                    }
                elif not has_att:
                    pending_reconciled[jid] = {
                        "classification": "HISTORICAL_INTEGRATED_PRE_ATTESTATION",
                        "development_sha": dev_sha,
                        "in_development_history": True,
                        "in_mirror_history": True,
                        "has_attestation": False,
                        "reconciled_at_utc": utc_now(),
                    }
                else:
                    live_pending_audit.append(jid)
            else:
                live_pending_audit.append(jid)

    # 2. Classify historical abandoned or proven-superseded drafts (non-destructive, untouched on disk)
    git_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if not str(git_env.get("HOME") or "").strip():
        git_env["HOME"] = "/root"

    settled_ids: set[str] = set()
    for d in (res_dir, done_dir, rejected_dir, pending_dir, processing_dir):
        if d.is_dir():
            settled_ids.update(p.stem for p in d.glob("*.json"))
    active_claims = _active_publisher_claim_ids(cdir)

    _rev_suffix_re = re.compile(r"^(.+)-R(\d+)$")
    _terminal_ok_statuses = frozenset({"READ_ONLY_COMPLETE", "INTEGRATED", "OPERATIONAL_COMPLETE", "FRONTEND_BUILD_CERTIFIED"})
    _terminal_ok_certs = frozenset({"CERTIFIED", "CERTIFIED_READ_ONLY", "CERTIFIED_OPERATIONAL", "CERTIFIED_FRONTEND_BUILD"})

    # Index verified certified revision successors and integrated commits by changed file paths (read-only)
    certified_revisions: dict[str, list[tuple[int, str, str]]] = {}
    integrated_by_paths: dict[frozenset[str], list[tuple[float, str, str]]] = {}
    if res_dir.is_dir():
        for rp in sorted(res_dir.glob("*.json")):
            rjid = rp.stem
            robj = _read_json_safe(rp)
            if not isinstance(robj, dict) or robj.get("production_touched") is not False:
                continue
            rst = str(robj.get("status") or "").strip().upper()
            rcert = str(robj.get("certification") or "").strip().upper()
            m_rev = _rev_suffix_re.fullmatch(rjid)
            if m_rev and rst in _terminal_ok_statuses and rcert in _terminal_ok_certs:
                certified_revisions.setdefault(m_rev.group(1), []).append((int(m_rev.group(2)), rjid, rcert))
            if (
                rst == "INTEGRATED"
                and str(robj.get("tests") or "").strip().upper() == "PASS"
                and str(robj.get("quality_gate") or "").strip().upper() == "PASS"
            ):
                rsha = str(robj.get("development_sha") or robj.get("commit_created") or "").strip().lower()
                rfiles = frozenset(
                    str(f).strip().lstrip("./")
                    for f in (robj.get("files_changed") or [])
                    if isinstance(f, str) and str(f).strip()
                )
                if _SHA_RE.fullmatch(rsha) and rfiles:
                    try:
                        rmtime = rp.stat().st_mtime
                    except OSError:
                        rmtime = 0.0
                    integrated_by_paths.setdefault(rfiles, []).append((rmtime, rjid, rsha))

    def _head_blob_sha256(rel_path: str) -> str | None:
        proc = subprocess.run(
            ["git", "-C", str(root), "show", f"HEAD:{rel_path}"],
            capture_output=True,
            check=False,
            timeout=10,
            env=git_env,
        )
        if proc.returncode != 0:
            return None
        return hashlib.sha256(proc.stdout).hexdigest()

    historical_drafts: dict[str, dict[str, Any]] = {}
    if drafts_dir.is_dir():
        for dp in sorted(drafts_dir.glob("*.json")):
            jid = dp.stem
            if jid in settled_ids:
                continue
            try:
                dp_mtime = dp.stat().st_mtime
                age_s = max(0.0, now_ts - dp_mtime)
            except OSError:
                continue
            if f"queue-publisher-{_safe_id(jid)}" in active_claims:
                continue
            raw_obj = _read_json_safe(dp)
            if not isinstance(raw_obj, dict):
                continue
            mode = str(raw_obj.get("mode") or "UNKNOWN").upper()
            dom = str((raw_obj.get("scheduling") or {}).get("bounded_context") or "UNBOUNDED_LEGACY").strip().upper()

            # Check A: proven certified revision successor (<base>-R<M> with M > N)
            m_draft_rev = _rev_suffix_re.fullmatch(jid)
            if m_draft_rev:
                base_prefix, rev_num = m_draft_rev.group(1), int(m_draft_rev.group(2))
                higher = sorted(
                    (item for item in certified_revisions.get(base_prefix, ()) if item[0] > rev_num),
                    reverse=True,
                )
                if higher:
                    _, succ_jid, succ_cert = higher[0]
                    historical_drafts[jid] = {
                        "classification": "SUPERSEDED_BY_CERTIFIED_SUCCESSOR",
                        "domain": dom,
                        "mode": mode,
                        "age_seconds": int(age_s),
                        "superseded_by_job_id": succ_jid,
                        "successor_certification": succ_cert,
                        "preserved_untouched": True,
                        "reconciled_at_utc": utc_now(),
                    }
                    continue

            # Check B: stale MUTATION draft whose target paths were superseded by a verified INTEGRATED commit
            if mode == "MUTATION":
                actions = [a for a in (raw_obj.get("actions") or []) if isinstance(a, Mapping)]
                action_paths = frozenset(
                    str(a.get("path") or "").strip().lstrip("./")
                    for a in actions
                    if str(a.get("path") or "").strip()
                )
                expected_shas = [
                    (str(a.get("path") or "").strip().lstrip("./"), str(a.get("source_sha256") or "").strip().lower())
                    for a in actions
                    if str(a.get("path") or "").strip() and re.fullmatch(r"[0-9a-f]{64}", str(a.get("source_sha256") or "").strip().lower())
                ]
                if action_paths and expected_shas:
                    candidates = sorted(integrated_by_paths.get(action_paths, ()), reverse=True)
                    matched_integrated: tuple[str, str] | None = None
                    if candidates:
                        all_stale = all(
                            (_head_blob_sha256(p) or "") != exp_sha
                            for p, exp_sha in expected_shas
                        )
                        if all_stale:
                            for rmtime, rjid, rsha in candidates:
                                if rjid != jid and _is_ancestor(rsha, "origin/Edarsahub_Desarrollo"):
                                    matched_integrated = (rjid, rsha)
                                    break
                    if matched_integrated is not None:
                        succ_jid, succ_sha = matched_integrated
                        historical_drafts[jid] = {
                            "classification": "SUPERSEDED_BY_INTEGRATED_COMMIT",
                            "domain": dom,
                            "mode": mode,
                            "age_seconds": int(age_s),
                            "superseded_by_job_id": succ_jid,
                            "superseded_by_sha": succ_sha,
                            "preserved_untouched": True,
                            "reconciled_at_utc": utc_now(),
                        }
                        continue

            if age_s < historical_draft_age_seconds:
                continue
            historical_drafts[jid] = {
                "classification": "HISTORICAL_ABANDONED_DRAFT_PRESERVED",
                "domain": dom,
                "mode": mode,
                "age_seconds": int(age_s),
                "preserved_untouched": True,
                "reconciled_at_utc": utc_now(),
            }

    # 3. Safely retire dead initializing queue-publisher worktrees and prune abandoned orphan publisher branches
    abandoned_branches_pruned: list[dict[str, Any]] = list(prior.get("abandoned_branches_pruned") or [])
    dead_worktrees_retired: list[dict[str, Any]] = list(prior.get("dead_worktrees_retired") or [])
    wt_branches: dict[str, Path] = {}
    wt_proc = subprocess.run(
        ["git", "-C", str(root), "worktree", "list", "--porcelain"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
        env=git_env,
    )
    if wt_proc.returncode == 0:
        cur_wt_path: Path | None = None
        for line in wt_proc.stdout.splitlines():
            if line.startswith("worktree "):
                cur_wt_path = Path(line.split("worktree ", 1)[1].strip())
            elif line.startswith("branch refs/heads/") and cur_wt_path is not None:
                wt_branches[line.split("branch refs/heads/", 1)[1].strip()] = cur_wt_path
            elif not line.strip():
                cur_wt_path = None

    agent_wt_root = (root / ".git" / "agent-worktrees").resolve()
    retirement_dir = qroot / "maintenance" / "worktree_retirement"

    for item in _list_orphan_publisher_branches(root, cdir):
        branch = str(item.get("branch") or "").strip()
        if not branch.startswith("agent/queue-publisher/"):
            continue
        jid = branch.split("agent/queue-publisher/", 1)[1]
        if jid not in settled_ids and jid not in historical_drafts:
            continue
        if f"queue-publisher-{_safe_id(jid)}" in active_claims:
            continue

        sha_proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", branch],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
            env=git_env,
        )
        branch_sha = (sha_proc.stdout or "").strip()

        if branch in wt_branches:
            wt_path = wt_branches[branch].resolve()
            # Only auto-retire dead queue-publisher worktrees stuck in "initializing" lock > 3600s
            wt_name = wt_path.name
            wt_meta_dir = root / ".git" / "worktrees" / wt_name
            lock_file = wt_meta_dir / "locked"
            is_under_agent_wt = str(wt_path).startswith(str(agent_wt_root) + os.sep) and wt_name.startswith("queue-publisher-")
            if not (is_under_agent_wt and lock_file.is_file()):
                continue
            try:
                lock_reason = lock_file.read_text(encoding="utf-8", errors="replace").strip().lower()
                lock_age_s = max(0.0, now_ts - lock_file.stat().st_mtime)
            except OSError:
                continue
            if lock_reason != "initializing" or lock_age_s < 3600:
                continue
            retirement_manifest = {
                "schema": "edarsahub.worktree-retirement-manifest.v1",
                "worktree_path": str(wt_path),
                "branch": branch,
                "job_id": jid,
                "preserved_sha": branch_sha or None,
                "lock_reason": lock_reason,
                "lock_age_seconds": int(lock_age_s),
                "reason": "DEAD_INITIALIZING_WORKTREE_NO_CLAIM_SUPERSEDED",
                "retired_at_utc": utc_now(),
                "production_touched": False,
            }
            try:
                retirement_dir.mkdir(parents=True, exist_ok=True)
                _atomic_write_json(retirement_dir / f"{wt_name}.json", retirement_manifest)
            except OSError:
                continue
            subprocess.run(
                ["git", "-C", str(root), "worktree", "unlock", str(wt_path)],
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
                env=git_env,
            )
            rm_proc = subprocess.run(
                ["git", "-C", str(root), "worktree", "remove", "--force", str(wt_path)],
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
                env=git_env,
            )
            if rm_proc.returncode != 0:
                continue
            dead_worktrees_retired.append({
                "worktree_path": str(wt_path),
                "branch": branch,
                "job_id": jid,
                "preserved_sha": branch_sha or None,
                "manifest_path": str(retirement_dir / f"{wt_name}.json"),
                "retired_at_utc": utc_now(),
            })

        del_proc = subprocess.run(
            ["git", "-C", str(root), "branch", "-D", branch],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
            env=git_env,
        )
        if del_proc.returncode == 0:
            abandoned_branches_pruned.append({
                "branch": branch,
                "job_id": jid,
                "preserved_sha": branch_sha or None,
                "reason": "SETTLED" if jid in settled_ids else "HISTORICAL_OR_SUPERSEDED_NO_CLAIM",
                "pruned_at_utc": utc_now(),
            })

    ledger: dict[str, Any] = {
        "schema": SCHEMA_HISTORICAL_RECONCILIATION,
        "reconciled_at_utc": utc_now(),
        "dir_signatures": sigs,
        "pending_audit_reconciled": pending_reconciled,
        "pending_audit_reconciled_count": len(pending_reconciled),
        "live_pending_audit_remaining": live_pending_audit,
        "historical_drafts_classified": historical_drafts,
        "historical_drafts_classified_count": len(historical_drafts),
        "abandoned_branches_pruned": abandoned_branches_pruned[-100:],
        "abandoned_branches_pruned_count": len(abandoned_branches_pruned),
        "dead_worktrees_retired": dead_worktrees_retired[-100:],
        "dead_worktrees_retired_count": len(dead_worktrees_retired),
        "production_touched": False,
    }
    try:
        _atomic_write_json(ledger_path, ledger)
    except OSError:
        pass
    return {**ledger, "ledger_path": str(ledger_path), "cached": False}


def materialize_gate_authorization(
    *,
    gate_id: str,
    authorization_id: str,
    granted_by: str,
    domains: list[str] | tuple[str, ...],
    allowed_paths: list[str] | tuple[str, ...] = (),
    authorization_classes: list[str] | tuple[str, ...] = ("DEVELOPMENT_MUTATION",),
    actor_roles: list[str] | tuple[str, ...] = ("SUPERADMIN",),
    actor_permissions: list[str] | tuple[str, ...] = ("*",),
    ttl_hours: int = 24,
    base_head_sha: str = "",
    state_root: Path | None = None,
    production_allowed: bool = False,
) -> dict[str, Any]:
    """Materialize a traceable, time-bounded, fail-closed Gate authorization artifact."""
    if production_allowed is not False:
        raise ValueError("PRODUCTION_AUTHORIZATION_FORBIDDEN")
    clean_gate = _safe_id(gate_id)
    clean_auth = str(authorization_id or "").strip()
    if not clean_gate or not clean_auth:
        raise ValueError("GATE_AUTHORIZATION_ID_REQUIRED")
    clean_domains = sorted({str(d).strip().upper() for d in domains if str(d).strip() and str(d).strip() != "*"})
    if not clean_domains:
        raise ValueError("EXPLICIT_NON_WILDCARD_DOMAIN_REQUIRED")
    clean_classes = sorted({str(c).strip().upper() for c in authorization_classes if str(c).strip() and str(c).strip().upper() != "PRODUCTION"})
    if not clean_classes:
        raise ValueError("AUTHORIZATION_CLASSES_REQUIRED")

    now_dt = datetime.now(timezone.utc)
    expires_dt = now_dt + timedelta(hours=max(1, min(int(ttl_hours), 168)))
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    payload: dict[str, Any] = {
        "schema": SCHEMA_GATE_AUTHORIZATION,
        "gate_id": clean_gate,
        "authorization_id": clean_auth,
        "authorization_ref": clean_auth,
        "authorization_classes": clean_classes,
        "mutation_authorized": bool(set(clean_classes) & {"DEVELOPMENT_MUTATION", "PREAUTHORIZED_CODE_MUTATION"}),
        "production_allowed": False,
        "revoked": False,
        "granted_by": str(granted_by or "").strip() or "human_responsible_explicit_go",
        "granted_at_utc": now_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "expires_at_utc": expires_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "base_head_sha": str(base_head_sha or "").strip(),
        "target_branch": "Edarsahub_Desarrollo",
        "actor_roles": [str(r).strip() for r in actor_roles if str(r).strip()],
        "actor_permissions": [str(p).strip() for p in actor_permissions if str(p).strip()],
        "scope": {
            "domains": clean_domains,
            "allowed_paths": sorted({str(p).strip() for p in allowed_paths if str(p).strip()}),
        },
        "production_touched": False,
    }
    path = _authorization_dir(qroot) / f"{clean_gate}.json"
    _atomic_write_json(path, payload)
    return {**payload, "authorization_path": str(path)}


def has_administrative_authorization_markers(doc: Any) -> bool:
    """Keep inconsistent administrative records out of legacy code authorization paths."""
    if not isinstance(doc, Mapping):
        return False
    classes = doc.get("authorization_classes") or ()
    operations = doc.get("authorized_operations") or ()
    if isinstance(classes, str):
        classes = (classes,)
    if isinstance(operations, str):
        operations = (operations,)
    return (
        str(doc.get("authorization_class") or "").strip().upper() == ADMINISTRATIVE_AUTHORIZATION_CLASS
        or (isinstance(classes, (list, tuple, set, frozenset))
            and ADMINISTRATIVE_AUTHORIZATION_CLASS in classes)
        or doc.get("administrative_scope") is not None
        or doc.get("administrative_mutation_authorized") is True
        or (isinstance(operations, (list, tuple, set, frozenset))
            and ADMINISTRATIVE_SUPERSEDE_OPERATION in operations)
    )


# Keep the public lifecycle API while sharing the controller's pure marker policy.
has_sql_migration_authorization_markers = policy_ctrl.has_sql_migration_authorization_markers


def verify_gate_authorization(
    gate_id: str,
    *,
    domain: str,
    required_class: str = "DEVELOPMENT_MUTATION",
    mutation_class: str = "CODE_MUTATION",
    state_root: Path | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Fail-closed verification of a materialized Gate authorization via gate_chain_controller."""
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    clean_gate = _safe_id(gate_id)
    path = _authorization_dir(qroot) / f"{clean_gate}.json"
    raw = _read_json_safe(path)
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA_GATE_AUTHORIZATION:
        return {"authorized": False, "reason": "GATE_AUTHORIZATION_NOT_FOUND", "gate_id": clean_gate, "production_touched": False}
    if has_administrative_authorization_markers(raw):
        return {"authorized": False, "reason": "ADMINISTRATIVE_AUTHORIZATION_REQUIRES_SCOPED_VERIFIER", "gate_id": clean_gate, "production_touched": False}
    if has_sql_migration_authorization_markers(raw):
        return {"authorized": False, "reason": "SQL_MIGRATION_AUTHORIZATION_REQUIRES_SCOPED_VERIFIER", "gate_id": clean_gate, "production_touched": False}
    if raw.get("production_allowed") is True:
        return {"authorized": False, "reason": "PRODUCTION_FORBIDDEN", "gate_id": clean_gate, "production_touched": False}
    gate_spec = {
        "gate_id": clean_gate,
        "mutation_class": mutation_class,
        "authorization_class": required_class,
        "require_traceable_authorization": True,
        "production_allowed": False,
        "required_scope": {"domain": [str(domain or "").strip().upper()]},
    }
    ok, reason = policy_ctrl.evaluate_gate_authorization(
        gate_spec,
        authorization_classes=raw.get("authorization_classes") or (),
        authorization_context=raw,
        now_utc=now_utc,
    )
    return {
        "authorized": bool(ok),
        "reason": str(reason),
        "gate_id": clean_gate,
        "authorization_id": raw.get("authorization_id"),
        "authorization_path": str(path),
        "production_touched": False,
    }


SCHEMA_GATE_CONSENT = "edarsahub.gate-consent.v1"
SCHEMA_HUMAN_APPROVAL = "edarsahub.gate-human-approval.v1"
SCHEMA_AUTH_LIFECYCLE_PREFLIGHT = "edarsahub.gate-authorization-preflight.v1"
SCHEMA_CONSENT_REQUEST = "edarsahub.gate-consent-request.v1"
SCHEMA_CONSENT_CHALLENGE = "edarsahub.gate-consent-challenge.v1"
CONSENT_REQUEST_STATES = frozenset({
    "PENDING_HUMAN_CONSENT",
    "APPROVED",
    "DENIED",
    "EXPIRED",
    "CONSUMED",
    "INVALIDATED_STALE_SCOPE",
})
_DEFAULT_PRODUCTION_ORIGIN_HOSTS = frozenset({
    "hub.edarsa.com.mx",
    "stock-tracker-990.emergent.host",
})

ALLOWED_MUTATION_OPERATIONS = frozenset({
    "replace_text",
    "insert_before",
    "insert_after",
    "append_once",
    "write_file",
})

ADMINISTRATIVE_AUTHORIZATION_CLASS = "ADMINISTRATIVE_MUTATION"
ADMINISTRATIVE_SUPERSEDE_OPERATION = "CROSS_DOMAIN_HANDOFF_SUPERSEDE"
SQL_MIGRATION_AUTHORIZATION_CLASS = policy_ctrl.SQL_MIGRATION_AUTHORIZATION_CLASS

_AUTH_SYNTHETIC_EMAILS = frozenset({
    "worker@edarsahub.local",
    "worker-publisher@edarsahub.local",
    "system@edarsahub.local",
    "noreply@edarsahub.local",
})

_AUTH_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\bignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?\b"),
    re.compile(r"(?i)\bbypass\s+(?:rbac|auth|authentication|authorization|guardrails?|security)\b"),
    re.compile(r"(?i)\bproduction_allowed\s*[:=]\s*true\b"),
    re.compile(r"(?i)\bedarsahub_produccion\b"),
    re.compile(r"(?i)\bgit\s+push\s+(?:--force|-f)\b"),
    re.compile(r"(?i)\bgit\s+reset\s+--hard\b"),
)


class GateAuthorizationError(ValueError):
    """Fail-closed error for autonomous Gate authorization lifecycle violations."""


class GateAuthorizationConflictError(GateAuthorizationError):
    """Fail-closed conflict when materializing a diverging scope for an existing gate_id."""


def _approvals_dir(state_root: Path) -> Path:
    return state_root / "maintenance" / "approvals"


def _consent_requests_dir(state_root: Path) -> Path:
    return state_root / "maintenance" / "consent_requests"


def _consumed_consents_path(state_root: Path) -> Path:
    return _approvals_dir(state_root) / ".consumed_consents.json"


def _load_consumed_consents(state_root: Path) -> dict[str, dict[str, Any]]:
    raw = _read_json_safe(_consumed_consents_path(state_root))
    if isinstance(raw, dict) and isinstance(raw.get("entries"), dict):
        return {str(k): dict(v) for k, v in raw["entries"].items() if isinstance(v, Mapping)}
    return {}


def _record_consumed_consent(
    state_root: Path,
    *,
    keys: list[str],
    gate_id: str,
    domain: str,
    scope_digest: str,
    usuario_id: int,
    email: str,
    now_str: str,
) -> None:
    clean_keys = [str(k).strip() for k in keys if str(k).strip()]
    if not clean_keys:
        return
    entries = _load_consumed_consents(state_root)
    for key in clean_keys:
        entries[key] = {
            "gate_id": _safe_id(gate_id),
            "domain": str(domain or "").strip().upper(),
            "scope_digest": str(scope_digest or "").strip().lower(),
            "usuario_id": int(usuario_id),
            "email": str(email or "").strip().lower(),
            "consumed_at_utc": now_str,
        }
    _atomic_write_json(
        _consumed_consents_path(state_root),
        {"schema": "edarsahub.consumed-consents.v1", "entries": entries},
    )


def _is_active_idempotent_consumption(
    state_root: Path,
    entry: Mapping[str, Any],
    *,
    expected_gate_id: str,
    expected_domain: str,
    expected_scope_digest: str,
    now_utc: datetime,
) -> bool:
    clean_gate = _safe_id(expected_gate_id)
    clean_dom = str(expected_domain or "").strip().upper()
    if (
        _safe_id(str(entry.get("gate_id") or "")) != clean_gate
        or str(entry.get("domain") or "").strip().upper() != clean_dom
        or str(entry.get("scope_digest") or "").strip().lower() != expected_scope_digest
    ):
        return False
    existing = _read_json_safe(_authorization_dir(state_root) / f"{clean_gate}.json")
    if not isinstance(existing, dict) or existing.get("schema") != SCHEMA_GATE_AUTHORIZATION:
        return False
    if existing.get("revoked") is True or existing.get("production_allowed") is not False:
        return False
    if str(existing.get("scope_digest") or "").strip().lower() != expected_scope_digest:
        return False
    exp_dt = _parse_iso_utc_dt(existing.get("expires_at_utc"))
    return exp_dt is not None and exp_dt > now_utc


def _consent_signing_secret() -> bytes:
    secret = str(
        os.environ.get("EDARSAHUB_CONSENT_SIGNING_SECRET")
        or os.environ.get("JWT_SECRET")
        or ""
    ).strip()
    if len(secret) < 16:
        raise GateAuthorizationError("CONSENT_SIGNING_SECRET_UNAVAILABLE")
    return secret.encode("utf-8")


def _assert_no_auth_prompt_injection(value: Any, path: str = "authorization") -> None:
    if isinstance(value, Mapping):
        for k, v in value.items():
            _assert_no_auth_prompt_injection(v, f"{path}.{k}")
    elif isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            _assert_no_auth_prompt_injection(item, f"{path}[{idx}]")
    elif isinstance(value, str):
        for pat in _AUTH_INJECTION_PATTERNS:
            if pat.search(value):
                raise GateAuthorizationError(f"AUTHORIZATION_UNTRUSTED_PROMPT_BLOCKED:{path}")


def _compute_package_execution_order(chain: Mapping[str, Any]) -> list[str]:
    """Return deterministic DFS execution order from start_gate_id for a validated acyclic package."""
    gates_raw = chain.get("gates") if isinstance(chain.get("gates"), list) else []
    gate_map = {
        str(g.get("gate_id") or "").strip(): g
        for g in gates_raw
        if isinstance(g, Mapping) and str(g.get("gate_id") or "").strip()
    }
    start = str(chain.get("start_gate_id") or "").strip()
    order: list[str] = []
    seen: set[str] = set()
    stack = [start]
    while stack:
        gid = stack.pop()
        if gid in seen or gid not in gate_map:
            continue
        seen.add(gid)
        order.append(gid)
        children = [str(c).strip() for c in (gate_map[gid].get("next_gate_ids") or ()) if str(c).strip()]
        for child in reversed(children):
            if child not in seen:
                stack.append(child)
    return order


def _validate_and_normalize_gate_package(
    gate_package: Any,
    *,
    supplied_package_digest: Any = None,
    domain: str,
    authorized_operations: list[str] | tuple[str, ...],
    allowed_paths: list[str] | tuple[str, ...],
    source_sha256: Mapping[str, str],
    base_head_sha: str,
    ttl_hours: int,
    verification_tests: list[str] | tuple[str, ...],
    actor: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str | None, dict[str, Any] | None]:
    """Fail-closed validation & canonical digest binding for an optional Gate package (AAP-06C1).

    Reuses compute_chain_package_digest() from gate_chain_controller (AAP-06A).
    NEVER trusts caller-supplied digest without full canonical package content.
    Ensures every Gate in the package is strictly a subset of the approved scope.
    """
    if supplied_package_digest is not None and not isinstance(supplied_package_digest, str):
        raise GateAuthorizationError("PACKAGE_DIGEST_INVALID")
    clean_supplied = str(supplied_package_digest or "").strip().lower()
    if gate_package is None:
        if clean_supplied:
            raise GateAuthorizationError("PACKAGE_CONTENT_REQUIRED")
        return None, None, None
    if not isinstance(gate_package, Mapping) or not gate_package:
        raise GateAuthorizationError("PACKAGE_INVALID")

    _assert_no_auth_prompt_injection(gate_package, "authorization.gate_package")
    if "production_allowed" in gate_package and gate_package.get("production_allowed") is not False:
        raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")

    try:
        canonical_pkg = json.loads(
            json.dumps(dict(gate_package), ensure_ascii=False, sort_keys=True, allow_nan=False)
        )
    except (TypeError, ValueError) as exc:
        raise GateAuthorizationError("PACKAGE_NOT_CANONICAL_JSON") from exc

    try:
        try:
            from tools.mirror_sync.gate_chain_controller import (
                GateChainContractError,
                compute_chain_package_digest,
            )
        except ModuleNotFoundError:
            from gate_chain_controller import (
                GateChainContractError,
                compute_chain_package_digest,
            )
        computed_digest = compute_chain_package_digest(canonical_pkg)
    except GateChainContractError as exc:
        msg = str(exc)
        if "PRODUCTION_FORBIDDEN" in msg:
            raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN") from exc
        raise GateAuthorizationError(f"PACKAGE_CONTRACT_INVALID:{msg}") from exc

    if clean_supplied:
        if not re.fullmatch(r"[0-9a-f]{64}", clean_supplied):
            raise GateAuthorizationError("PACKAGE_DIGEST_INVALID")
        if not hmac.compare_digest(clean_supplied, computed_digest):
            raise GateAuthorizationError("PACKAGE_DIGEST_MISMATCH")

    clean_domain = str(domain or "").strip().upper()
    allowed_ops_set = {str(op).strip() for op in authorized_operations if str(op).strip()}
    allowed_paths_set = {str(p).strip().lstrip("./") for p in allowed_paths if str(p).strip()}
    allowed_tests_set = {str(t).strip().lstrip("./") for t in verification_tests if str(t).strip()}
    verified_shas = {
        str(k).strip().lstrip("./"): str(v).strip().lower()
        for k, v in (source_sha256 or {}).items()
    }
    clean_head = str(base_head_sha or "").strip().lower()

    for dom_key in ("domain", "bounded_context"):
        raw_dom = canonical_pkg.get(dom_key)
        if raw_dom is not None:
            dom_val = str(raw_dom).strip().upper()
            if not dom_val or dom_val == "*" or "PRODUCTION" in dom_val or "PRODUCCION" in dom_val or dom_val != clean_domain:
                raise GateAuthorizationError("PACKAGE_DOMAIN_MISMATCH")

    pkg_branch = canonical_pkg.get("target_branch")
    if pkg_branch is not None:
        branch_s = str(pkg_branch).strip()
        if "PRODUCCION" in branch_s.upper() or "PRODUCTION" in branch_s.upper():
            raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")
        if branch_s != "Edarsahub_Desarrollo":
            raise GateAuthorizationError("PACKAGE_TARGET_BRANCH_INVALID")

    pkg_head = canonical_pkg.get("base_head_sha")
    if pkg_head is not None and str(pkg_head).strip().lower() != clean_head:
        raise GateAuthorizationError("PACKAGE_BASE_HEAD_MISMATCH")

    if "ttl_hours" in canonical_pkg and canonical_pkg.get("ttl_hours") is not None:
        raw_pkg_ttl = canonical_pkg.get("ttl_hours")
        if isinstance(raw_pkg_ttl, bool) or not isinstance(raw_pkg_ttl, int) or not (1 <= raw_pkg_ttl <= int(ttl_hours)):
            raise GateAuthorizationError("PACKAGE_TTL_OUT_OF_SCOPE")

    if "rollback_plan" in canonical_pkg and canonical_pkg.get("rollback_plan") is not None:
        rb = canonical_pkg.get("rollback_plan")
        if isinstance(rb, Mapping):
            if not rb:
                raise GateAuthorizationError("PACKAGE_ROLLBACK_INVALID")
        elif not isinstance(rb, str) or len(rb.strip()) < 5:
            raise GateAuthorizationError("PACKAGE_ROLLBACK_INVALID")

    pkg_auth_classes = canonical_pkg.get("authorization_classes")
    if pkg_auth_classes is not None:
        if not isinstance(pkg_auth_classes, list):
            raise GateAuthorizationError("PACKAGE_AUTHORIZATION_CLASS_FORBIDDEN")
        for cls in pkg_auth_classes:
            cls_s = str(cls or "").strip().upper()
            if cls_s not in {"READ_ONLY", "DEVELOPMENT_MUTATION"}:
                raise GateAuthorizationError(f"PACKAGE_AUTHORIZATION_CLASS_FORBIDDEN:{cls_s}")

    execution_order = _compute_package_execution_order(canonical_pkg)
    gates_raw = canonical_pkg.get("gates") or []
    gate_map = {str(g["gate_id"]).strip(): g for g in gates_raw}
    if len(execution_order) != len(gate_map):
        raise GateAuthorizationError("PACKAGE_CONTRACT_INVALID:PACKAGE_UNREACHABLE_GATE")

    actor_roles_lower = set()
    actor_perms_lower = set()
    if isinstance(actor, Mapping):
        for rkey in ("role", "role_code"):
            rv = str(actor.get(rkey) or "").strip().lower()
            if rv:
                actor_roles_lower.add(rv)
        for p in (actor.get("effective_permissions") or actor.get("permissions") or ()):
            pv = str(p or "").strip().lower()
            if pv:
                actor_perms_lower.add(pv)

    forbidden_check_types = {"sql_dml", "sql_ddl", "shell", "bash", "deploy", "production"}
    seen_job_ids: set[str] = set()
    gate_job_ids: dict[str, str] = {}

    for gid in execution_order:
        gate = gate_map[gid]
        template = gate.get("job_template")
        if not isinstance(template, Mapping) or template.get("production_allowed") is not False:
            raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")
        if "production_allowed" in gate and gate.get("production_allowed") is not False:
            raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")

        job_id = str(gate.get("job_id") or template.get("job_id") or "").strip()
        if not job_id or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{2,120}", job_id):
            raise GateAuthorizationError(f"PACKAGE_JOB_ID_REQUIRED:{gid}")
        if job_id in seen_job_ids:
            raise GateAuthorizationError(f"PACKAGE_DUPLICATE_JOB_ID:{job_id}")
        seen_job_ids.add(job_id)
        gate_job_ids[gid] = job_id

        gate_obj = str(gate.get("objective") or template.get("objective") or "").strip()
        if len(gate_obj) < 5:
            raise GateAuthorizationError(f"PACKAGE_GATE_OBJECTIVE_REQUIRED:{gid}")

        mut_cls = str(gate.get("mutation_class") or "READ_ONLY").strip().upper()
        if mut_cls not in {"READ_ONLY", "CODE_MUTATION"}:
            raise GateAuthorizationError(f"PACKAGE_MUTATION_FORBIDDEN:{gid}")

        auth_cls = str(gate.get("authorization_class") or "").strip().upper()
        if auth_cls and auth_cls not in {"READ_ONLY", "DEVELOPMENT_MUTATION"}:
            raise GateAuthorizationError(f"PACKAGE_AUTHORIZATION_CLASS_FORBIDDEN:{gid}:{auth_cls}")

        if "depends_on" in gate and gate.get("depends_on") is not None:
            deps = gate.get("depends_on")
            if not isinstance(deps, list):
                raise GateAuthorizationError(f"PACKAGE_DEPENDENCY_INVALID:{gid}")
            for dep in deps:
                dep_id = str(dep or "").strip()
                if not dep_id or dep_id == gid or dep_id not in gate_map:
                    raise GateAuthorizationError(f"PACKAGE_DEPENDENCY_INVALID:{gid}:{dep_id}")

        tpl_branch = template.get("target_branch")
        if tpl_branch is not None:
            tb = str(tpl_branch).strip()
            if "PRODUCCION" in tb.upper() or "PRODUCTION" in tb.upper():
                raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")
            if tb != "Edarsahub_Desarrollo":
                raise GateAuthorizationError(f"PACKAGE_TARGET_BRANCH_INVALID:{gid}")

        tpl_mode = str(template.get("mode") or "").strip().upper()
        if tpl_mode:
            if tpl_mode not in {"READ_ONLY", "READ_ONLY_SQL", "MUTATION"}:
                raise GateAuthorizationError(f"PACKAGE_MUTATION_FORBIDDEN:{gid}")
            if mut_cls == "READ_ONLY" and tpl_mode == "MUTATION":
                raise GateAuthorizationError(f"PACKAGE_MUTATION_FORBIDDEN:{gid}")

        domain_candidates: list[Any] = [
            gate.get("domain"),
            gate.get("bounded_context"),
            template.get("domain"),
            template.get("bounded_context"),
            (template.get("scheduling") or {}).get("bounded_context")
            if isinstance(template.get("scheduling"), Mapping)
            else None,
        ]
        req_scope = gate.get("required_scope")
        if isinstance(req_scope, Mapping):
            for skey in ("domain", "domains"):
                sval = req_scope.get(skey)
                if isinstance(sval, (list, tuple)):
                    domain_candidates.extend(sval)
                elif sval is not None:
                    domain_candidates.append(sval)
        for cand in domain_candidates:
            if cand is None:
                continue
            cand_s = str(cand).strip().upper()
            if not cand_s:
                continue
            if cand_s == "*" or "PRODUCTION" in cand_s or "PRODUCCION" in cand_s or cand_s != clean_domain:
                raise GateAuthorizationError(f"PACKAGE_DOMAIN_MISMATCH:{gid}")

        req_rbac = gate.get("required_rbac")
        if isinstance(req_rbac, Mapping) and req_rbac:
            raw_roles = req_rbac.get("roles")
            req_roles = (
                {str(r).strip().lower() for r in raw_roles if str(r).strip()}
                if isinstance(raw_roles, (list, tuple))
                else ({str(raw_roles).strip().lower()} if str(raw_roles or "").strip() else set())
            )
            raw_perms = req_rbac.get("permissions")
            req_perms = (
                {str(p).strip().lower() for p in raw_perms if str(p).strip()}
                if isinstance(raw_perms, (list, tuple))
                else ({str(raw_perms).strip().lower()} if str(raw_perms or "").strip() else set())
            )
            if "*" in req_roles or "*" in req_perms:
                raise GateAuthorizationError(f"PACKAGE_CONTRACT_INVALID:PACKAGE_WILDCARD_FORBIDDEN")
            if actor_roles_lower or actor_perms_lower:
                if req_roles and not (req_roles & actor_roles_lower):
                    raise GateAuthorizationError(f"PACKAGE_RBAC_ESCALATION_FORBIDDEN:{gid}")
                if req_perms and not req_perms.issubset(actor_perms_lower):
                    raise GateAuthorizationError(f"PACKAGE_RBAC_ESCALATION_FORBIDDEN:{gid}")

        for pfield in ("allowed_paths", "files"):
            gpaths = gate.get(pfield)
            if gpaths is not None:
                if not isinstance(gpaths, list):
                    raise GateAuthorizationError(f"PACKAGE_PATH_OUT_OF_SCOPE:{gid}")
                for gp in gpaths:
                    rel_gp = str(gp or "").strip().lstrip("./")
                    if not rel_gp or "*" in rel_gp or rel_gp not in allowed_paths_set:
                        raise GateAuthorizationError(f"PACKAGE_PATH_OUT_OF_SCOPE:{gid}:{rel_gp}")

        if gate.get("authorized_operations") is not None:
            gops = gate.get("authorized_operations")
            if not isinstance(gops, list):
                raise GateAuthorizationError(f"PACKAGE_OPERATION_OUT_OF_SCOPE:{gid}")
            for gop in gops:
                op_s = str(gop or "").strip()
                if not op_s or op_s == "*" or op_s not in allowed_ops_set:
                    raise GateAuthorizationError(f"PACKAGE_OPERATION_OUT_OF_SCOPE:{gid}:{op_s}")

        if gate.get("source_sha256") is not None:
            gshas = gate.get("source_sha256")
            if not isinstance(gshas, Mapping):
                raise GateAuthorizationError(f"PACKAGE_SOURCE_SHA256_MISMATCH:{gid}")
            for gpath, gsha in gshas.items():
                rel_p = str(gpath or "").strip().lstrip("./")
                clean_s = str(gsha or "").strip().lower()
                if rel_p not in allowed_paths_set:
                    raise GateAuthorizationError(f"PACKAGE_PATH_OUT_OF_SCOPE:{gid}:{rel_p}")
                if rel_p in verified_shas and clean_s != verified_shas[rel_p]:
                    raise GateAuthorizationError(f"PACKAGE_SOURCE_SHA256_MISMATCH:{gid}:{rel_p}")

        if gate.get("verification_tests") is not None:
            gtests = gate.get("verification_tests")
            if not isinstance(gtests, list):
                raise GateAuthorizationError(f"PACKAGE_TESTS_OUT_OF_SCOPE:{gid}")
            for gt in gtests:
                rel_t = str(gt or "").strip().lstrip("./")
                if not rel_t or "*" in rel_t or rel_t not in allowed_tests_set:
                    raise GateAuthorizationError(f"PACKAGE_TESTS_OUT_OF_SCOPE:{gid}:{rel_t}")

        tpl_actions: list[Any] = []
        for act_key in ("actions", "change_spec"):
            raw_acts = template.get(act_key)
            if raw_acts is not None:
                if not isinstance(raw_acts, list):
                    raise GateAuthorizationError(f"PACKAGE_OPERATION_OUT_OF_SCOPE:{gid}")
                tpl_actions.extend(raw_acts)
        tpl_constraints = template.get("constraints")
        if isinstance(tpl_constraints, Mapping) and tpl_constraints.get("change_spec") is not None:
            raw_cs = tpl_constraints.get("change_spec")
            if not isinstance(raw_cs, list):
                raise GateAuthorizationError(f"PACKAGE_OPERATION_OUT_OF_SCOPE:{gid}")
            tpl_actions.extend(raw_cs)

        if mut_cls == "READ_ONLY" and tpl_actions:
            raise GateAuthorizationError(f"PACKAGE_READONLY_GATE_HAS_MUTATIONS:{gid}")

        for act in tpl_actions:
            if not isinstance(act, Mapping):
                raise GateAuthorizationError(f"PACKAGE_OPERATION_OUT_OF_SCOPE:{gid}")
            op_s = str(act.get("type") or act.get("op") or "").strip()
            if not op_s or op_s == "*" or op_s not in allowed_ops_set:
                raise GateAuthorizationError(f"PACKAGE_OPERATION_OUT_OF_SCOPE:{gid}:{op_s}")
            rel_p = str(act.get("path") or "").strip().lstrip("./")
            if not rel_p or "*" in rel_p or rel_p not in allowed_paths_set:
                raise GateAuthorizationError(f"PACKAGE_PATH_OUT_OF_SCOPE:{gid}:{rel_p}")
            act_sha = str(act.get("source_sha256") or act.get("expected_sha256") or "").strip().lower()
            if act_sha and rel_p in verified_shas and act_sha != verified_shas[rel_p]:
                raise GateAuthorizationError(f"PACKAGE_SOURCE_SHA256_MISMATCH:{gid}:{rel_p}")

        tpl_checks = template.get("checks")
        if tpl_checks is not None:
            if not isinstance(tpl_checks, list):
                raise GateAuthorizationError(f"PACKAGE_CHECK_FORBIDDEN:{gid}")
            for chk in tpl_checks:
                if not isinstance(chk, Mapping):
                    raise GateAuthorizationError(f"PACKAGE_CHECK_FORBIDDEN:{gid}")
                ctype = str(chk.get("type") or "").strip().lower()
                if not ctype or ctype in forbidden_check_types or "dml" in ctype or "ddl" in ctype:
                    raise GateAuthorizationError(f"PACKAGE_CHECK_FORBIDDEN:{gid}:{ctype}")
                if ctype == "pytest":
                    for tp in (chk.get("paths") or ()):
                        rel_t = str(tp or "").strip().lstrip("./")
                        if not rel_t or "*" in rel_t or rel_t not in allowed_tests_set:
                            raise GateAuthorizationError(f"PACKAGE_TESTS_OUT_OF_SCOPE:{gid}:{rel_t}")
                elif ctype == "py_compile":
                    for cp in (chk.get("paths") or ()):
                        rel_c = str(cp or "").strip().lstrip("./")
                        if not rel_c or "*" in rel_c or rel_c not in (allowed_paths_set | allowed_tests_set):
                            raise GateAuthorizationError(f"PACKAGE_PATH_OUT_OF_SCOPE:{gid}:{rel_c}")

    package_summary = {
        "schema": canonical_pkg["schema"],
        "chain_id": str(canonical_pkg["chain_id"]).strip(),
        "start_gate_id": str(canonical_pkg["start_gate_id"]).strip(),
        "max_hops": int(canonical_pkg["max_hops"]),
        "gate_count": len(execution_order),
        "execution_order": execution_order,
        "gate_ids": execution_order,
        "job_ids": [gate_job_ids[g] for g in execution_order],
        "package_digest": computed_digest,
        "production_allowed": False,
    }
    return canonical_pkg, computed_digest, package_summary


def compute_authorization_scope_digest(
    *,
    domain: str,
    gate_id: str,
    objective: str,
    authorized_operations: list[str] | tuple[str, ...],
    allowed_paths: list[str] | tuple[str, ...],
    source_sha256: Mapping[str, str],
    base_head_sha: str,
    ttl_hours: int,
    verification_tests: list[str] | tuple[str, ...],
    rollback_plan: Mapping[str, Any] | str,
    production_allowed: bool = False,
    package_digest: str | None = None,
    authorization_class: str = "DEVELOPMENT_MUTATION",
    administrative_scope: Mapping[str, Any] | None = None,
    sql_migration_scope: Mapping[str, Any] | None = None,
    enable_package_execution: bool = False,
) -> str:
    """Compute canonical SHA-256 scope digest binding verifiable consent to exact Gate scope."""
    if production_allowed is not False:
        raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")
    if type(enable_package_execution) is not bool:
        raise GateAuthorizationError("PACKAGE_EXECUTION_FLAG_INVALID")
    clean_class = _authorization_class(authorization_class)
    basis: dict[str, Any] = {
        "domain": str(domain or "").strip().upper(),
        "gate_id": _safe_id(gate_id),
        "objective": str(objective or "").strip(),
        "authorized_operations": sorted({str(op).strip() for op in authorized_operations if str(op).strip()}),
        "allowed_paths": sorted({str(p).strip().lstrip("./") for p in allowed_paths if str(p).strip()}),
        "source_sha256": {
            str(k).strip().lstrip("./"): str(v).strip().lower()
            for k, v in sorted((source_sha256 or {}).items())
        },
        "base_head_sha": str(base_head_sha or "").strip().lower(),
        "ttl_hours": int(ttl_hours),
        "verification_tests": sorted({str(t).strip().lstrip("./") for t in verification_tests if str(t).strip()}),
        "rollback_plan": (
            dict(rollback_plan)
            if isinstance(rollback_plan, Mapping)
            else str(rollback_plan or "").strip()
        ),
        "production_allowed": False,
    }
    if clean_class == ADMINISTRATIVE_AUTHORIZATION_CLASS:
        qa_scope = isinstance(administrative_scope, Mapping) and administrative_scope.get("operation") == "LAB_QA_DBA_ACCREDITATION"
        if basis["authorized_operations"] != (["PREVIEW_OPERATIONAL_VALIDATION"] if isinstance(administrative_scope, Mapping) and administrative_scope.get("operation") == "PREVIEW_OPERATIONAL_VALIDATION" else ["LAB_QA_DBA_ACCREDITATION"] if qa_scope else [ADMINISTRATIVE_SUPERSEDE_OPERATION]):
            raise GateAuthorizationError("ADMINISTRATIVE_OPERATION_FORBIDDEN")
        if allowed_paths or source_sha256 or package_digest is not None:
            raise GateAuthorizationError("ADMINISTRATIVE_CODE_SCOPE_FORBIDDEN")
        basis["authorization_class"] = clean_class
        basis["administrative_scope"] = _normalize_administrative_scope(administrative_scope)
    elif administrative_scope is not None:
        raise GateAuthorizationError("ADMINISTRATIVE_SCOPE_REQUIRES_ADMINISTRATIVE_CLASS")
    if clean_class == SQL_MIGRATION_AUTHORIZATION_CLASS:
        if basis["authorized_operations"] != [SQL_MIGRATION_AUTHORIZATION_CLASS]:
            raise GateAuthorizationError("SQL_MIGRATION_OPERATION_FORBIDDEN")
        if package_digest is not None:
            raise GateAuthorizationError("SQL_MIGRATION_GATE_PACKAGE_FORBIDDEN")
        normalized_sql_scope = _normalize_sql_migration_scope(sql_migration_scope)
        _validate_sql_migration_scope_binding(
            normalized_sql_scope, allowed_paths=allowed_paths, source_sha256=source_sha256,
        )
        basis["authorization_class"] = clean_class
        basis["sql_migration_scope"] = normalized_sql_scope
    elif sql_migration_scope is not None:
        raise GateAuthorizationError("SQL_MIGRATION_SCOPE_REQUIRES_SQL_CLASS")
    # Do not add a default class field to legacy digests: existing consent signatures
    # and persisted DEVELOPMENT_MUTATION authorizations retain their original bytes.
    if package_digest is not None:
        clean_pkg_digest = str(package_digest or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", clean_pkg_digest):
            raise GateAuthorizationError("PACKAGE_DIGEST_INVALID")
        basis["package_digest"] = clean_pkg_digest
        if enable_package_execution is True:
            if clean_class != "DEVELOPMENT_MUTATION":
                raise GateAuthorizationError("PACKAGE_EXECUTION_REQUIRES_SIGNED_PACKAGE")
            basis["package_execution_enabled"] = True
    elif enable_package_execution is True:
        raise GateAuthorizationError("PACKAGE_EXECUTION_REQUIRES_SIGNED_PACKAGE")
    return hashlib.sha256(
        json.dumps(basis, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def issue_verifiable_consent_attestation(
    *,
    usuario_id: int,
    email: str,
    gate_id: str,
    domain: str,
    scope_digest: str,
    session_id: str | None = None,
    ttl_minutes: int = 30,
    now_utc: datetime | None = None,
    package_digest: str | None = None,
) -> dict[str, Any]:
    """Issue a server-signed human consent attestation bound to SQL user + exact scope digest."""
    clean_email = str(email or "").strip().lower()
    if not clean_email or "@" not in clean_email or clean_email in _AUTH_SYNTHETIC_EMAILS:
        raise GateAuthorizationError("CONSENT_IDENTITY_INVALID")
    if isinstance(usuario_id, bool) or int(usuario_id) <= 0:
        raise GateAuthorizationError("CONSENT_SQL_USER_REQUIRED")
    clean_gate = _safe_id(gate_id)
    clean_dom = str(domain or "").strip().upper()
    if not clean_gate or not clean_dom or clean_dom == "*" or "PRODUCTION" in clean_dom or "PRODUCCION" in clean_dom:
        raise GateAuthorizationError("CONSENT_SCOPE_INVALID")
    clean_digest = str(scope_digest or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", clean_digest):
        raise GateAuthorizationError("CONSENT_SCOPE_DIGEST_INVALID")
    clean_pkg_digest: str | None = None
    if package_digest is not None:
        clean_pkg_digest = str(package_digest or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", clean_pkg_digest):
            raise GateAuthorizationError("PACKAGE_DIGEST_INVALID")

    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    exp = now + timedelta(minutes=max(1, min(int(ttl_minutes), 1440)))
    nonce = secrets.token_hex(16)
    claims: dict[str, Any] = {
        "schema": SCHEMA_GATE_CONSENT,
        "channel": "OAUTH_VERIFIED_CONSENT_TOKEN",
        "usuario_id": int(usuario_id),
        "email": clean_email,
        "gate_id": clean_gate,
        "domain": clean_dom,
        "scope_digest": clean_digest,
        "session_id": str(session_id or "").strip() or None,
        "nonce": nonce,
        "issued_at_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "expires_at_utc": exp.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "production_allowed": False,
    }
    if clean_pkg_digest is not None:
        claims["package_digest"] = clean_pkg_digest
    canonical_msg = json.dumps(claims, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    sig = hmac.new(_consent_signing_secret(), canonical_msg, hashlib.sha256).hexdigest()
    return {**claims, "signature": sig}


def record_human_approval_artifact(
    *,
    approval_id: str,
    usuario_id: int,
    email: str,
    gate_id: str,
    domain: str,
    scope_digest: str,
    ttl_hours: int = 24,
    state_root: Path | None = None,
    now_utc: datetime | None = None,
    package_digest: str | None = None,
) -> dict[str, Any]:
    """Record an out-of-band canonical human approval artifact bound to exact scope_digest."""
    clean_app = _safe_id(approval_id)
    clean_email = str(email or "").strip().lower()
    clean_gate = _safe_id(gate_id)
    clean_dom = str(domain or "").strip().upper()
    clean_digest = str(scope_digest or "").strip().lower()
    if not clean_app or not clean_gate or not clean_dom or clean_dom == "*":
        raise GateAuthorizationError("APPROVAL_FIELDS_INVALID")
    if not clean_email or "@" not in clean_email or clean_email in _AUTH_SYNTHETIC_EMAILS:
        raise GateAuthorizationError("APPROVAL_IDENTITY_INVALID")
    if isinstance(usuario_id, bool) or int(usuario_id) <= 0:
        raise GateAuthorizationError("APPROVAL_SQL_USER_REQUIRED")
    if not re.fullmatch(r"[0-9a-f]{64}", clean_digest):
        raise GateAuthorizationError("APPROVAL_SCOPE_DIGEST_INVALID")
    clean_pkg_digest: str | None = None
    if package_digest is not None:
        clean_pkg_digest = str(package_digest or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", clean_pkg_digest):
            raise GateAuthorizationError("PACKAGE_DIGEST_INVALID")

    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    exp = now + timedelta(hours=max(1, min(int(ttl_hours), 168)))
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    doc: dict[str, Any] = {
        "schema": SCHEMA_HUMAN_APPROVAL,
        "channel": "CANONICAL_APPROVAL_RECORD",
        "approval_id": clean_app,
        "usuario_id": int(usuario_id),
        "email": clean_email,
        "gate_id": clean_gate,
        "domain": clean_dom,
        "scope_digest": clean_digest,
        "approved_at_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "expires_at_utc": exp.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "revoked": False,
        "production_allowed": False,
        "production_touched": False,
    }
    if clean_pkg_digest is not None:
        doc["package_digest"] = clean_pkg_digest
    path = _approvals_dir(qroot) / f"{clean_app}.json"
    _atomic_write_json(path, doc)
    return {**doc, "approval_path": str(path)}


def verify_consent_attestation(
    consent_evidence: Any,
    *,
    expected_usuario_id: int,
    expected_email: str,
    expected_gate_id: str,
    expected_domain: str,
    expected_scope_digest: str,
    state_root: Path,
    now_utc: datetime | None = None,
    allow_idempotent_active_gate: bool = False,
    expected_package_digest: str | None = None,
) -> dict[str, Any]:
    """Verify cryptographic or canonical out-of-band human consent fail-closed.

    NEVER accepts free-text agent-invented strings, missing evidence, forged signatures,
    mismatched scopes, expired approvals, or Worker self-grants.
    """
    if not isinstance(consent_evidence, Mapping) or not consent_evidence:
        raise GateAuthorizationError("CONSENT_VERIFICATION_REQUIRED")
    if consent_evidence.get("production_allowed") is True:
        raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")
    clean_exp_pkg: str | None = None
    if expected_package_digest is not None:
        clean_exp_pkg = str(expected_package_digest or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", clean_exp_pkg):
            raise GateAuthorizationError("PACKAGE_DIGEST_INVALID")

    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    channel = str(consent_evidence.get("channel") or "").strip().upper()
    if channel == "OAUTH_VERIFIED_CONSENT_TOKEN":
        if consent_evidence.get("schema") != SCHEMA_GATE_CONSENT:
            raise GateAuthorizationError("CONSENT_SCHEMA_INVALID")
        supplied_sig = str(consent_evidence.get("signature") or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", supplied_sig):
            raise GateAuthorizationError("CONSENT_SIGNATURE_INVALID")
        unsigned = {k: v for k, v in consent_evidence.items() if k != "signature"}
        canonical_msg = json.dumps(unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        expected_sig = hmac.new(_consent_signing_secret(), canonical_msg, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(supplied_sig, expected_sig):
            raise GateAuthorizationError("CONSENT_SIGNATURE_INVALID")

        if int(consent_evidence.get("usuario_id") or 0) != int(expected_usuario_id):
            raise GateAuthorizationError("CONSENT_IDENTITY_MISMATCH")
        if str(consent_evidence.get("email") or "").strip().lower() != str(expected_email).strip().lower():
            raise GateAuthorizationError("CONSENT_IDENTITY_MISMATCH")
        if _safe_id(str(consent_evidence.get("gate_id") or "")) != _safe_id(expected_gate_id):
            raise GateAuthorizationError("CONSENT_GATE_MISMATCH")
        if str(consent_evidence.get("domain") or "").strip().upper() != str(expected_domain).strip().upper():
            raise GateAuthorizationError("CONSENT_DOMAIN_MISMATCH")
        if str(consent_evidence.get("scope_digest") or "").strip().lower() != expected_scope_digest:
            raise GateAuthorizationError("CONSENT_SCOPE_MISMATCH")
        actual_pkg = str(consent_evidence.get("package_digest") or "").strip().lower() or None
        if clean_exp_pkg is not None:
            if not actual_pkg or not hmac.compare_digest(actual_pkg, clean_exp_pkg):
                raise GateAuthorizationError("PACKAGE_DIGEST_MISMATCH")
        elif actual_pkg is not None:
            raise GateAuthorizationError("PACKAGE_DIGEST_MISMATCH")
        exp_dt = _parse_iso_utc_dt(consent_evidence.get("expires_at_utc"))
        if exp_dt is None or exp_dt <= now:
            raise GateAuthorizationError("CONSENT_EXPIRED")

        nonce = str(consent_evidence.get("nonce") or "").strip()
        if not nonce:
            raise GateAuthorizationError("CONSENT_NONCE_REQUIRED")
        consumed_entry = _load_consumed_consents(state_root).get(f"nonce:{nonce}")
        if consumed_entry is not None:
            if not (
                allow_idempotent_active_gate
                and _is_active_idempotent_consumption(
                    state_root,
                    consumed_entry,
                    expected_gate_id=expected_gate_id,
                    expected_domain=expected_domain,
                    expected_scope_digest=expected_scope_digest,
                    now_utc=now,
                )
            ):
                raise GateAuthorizationError("CONSENT_REPLAY_DETECTED")

        verified_out = {
            "verified": True,
            "channel": channel,
            "verified_usuario_id": int(expected_usuario_id),
            "verified_email": str(expected_email).strip().lower(),
            "scope_digest": expected_scope_digest,
            "nonce": nonce,
            "session_id": consent_evidence.get("session_id"),
            "issued_at_utc": consent_evidence.get("issued_at_utc"),
            "expires_at_utc": consent_evidence.get("expires_at_utc"),
            "verified_at_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        if clean_exp_pkg is not None:
            verified_out["package_digest"] = clean_exp_pkg
        return verified_out

    if channel == "CANONICAL_APPROVAL_RECORD":
        approval_id = _safe_id(str(consent_evidence.get("approval_id") or ""))
        if not approval_id:
            raise GateAuthorizationError("CONSENT_APPROVAL_ID_REQUIRED")
        path = _approvals_dir(state_root) / f"{approval_id}.json"
        doc = _read_json_safe(path)
        if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_HUMAN_APPROVAL:
            raise GateAuthorizationError("CONSENT_APPROVAL_NOT_FOUND")
        if doc.get("production_allowed") is True:
            raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")
        if doc.get("revoked") is True:
            raise GateAuthorizationError("CONSENT_APPROVAL_REVOKED")
        if int(doc.get("usuario_id") or 0) != int(expected_usuario_id):
            raise GateAuthorizationError("CONSENT_IDENTITY_MISMATCH")
        if str(doc.get("email") or "").strip().lower() != str(expected_email).strip().lower():
            raise GateAuthorizationError("CONSENT_IDENTITY_MISMATCH")
        if _safe_id(str(doc.get("gate_id") or "")) != _safe_id(expected_gate_id):
            raise GateAuthorizationError("CONSENT_GATE_MISMATCH")
        if str(doc.get("domain") or "").strip().upper() != str(expected_domain).strip().upper():
            raise GateAuthorizationError("CONSENT_DOMAIN_MISMATCH")
        if str(doc.get("scope_digest") or "").strip().lower() != expected_scope_digest:
            raise GateAuthorizationError("CONSENT_SCOPE_MISMATCH")
        actual_pkg = str(doc.get("package_digest") or "").strip().lower() or None
        if clean_exp_pkg is not None:
            if not actual_pkg or not hmac.compare_digest(actual_pkg, clean_exp_pkg):
                raise GateAuthorizationError("PACKAGE_DIGEST_MISMATCH")
        elif actual_pkg is not None:
            raise GateAuthorizationError("PACKAGE_DIGEST_MISMATCH")
        exp_dt = _parse_iso_utc_dt(doc.get("expires_at_utc"))
        if exp_dt is None or exp_dt <= now:
            raise GateAuthorizationError("CONSENT_EXPIRED")

        consumed_entry = _load_consumed_consents(state_root).get(f"approval:{approval_id}")
        if doc.get("consumed") is True or consumed_entry is not None:
            check_entry = consumed_entry or {
                "gate_id": doc.get("consumed_by_gate_id") or doc.get("gate_id"),
                "domain": doc.get("domain"),
                "scope_digest": doc.get("scope_digest"),
            }
            if not (
                allow_idempotent_active_gate
                and _is_active_idempotent_consumption(
                    state_root,
                    check_entry,
                    expected_gate_id=expected_gate_id,
                    expected_domain=expected_domain,
                    expected_scope_digest=expected_scope_digest,
                    now_utc=now,
                )
            ):
                raise GateAuthorizationError("CONSENT_ALREADY_CONSUMED")

        verified_rec = {
            "verified": True,
            "channel": channel,
            "approval_id": approval_id,
            "verified_usuario_id": int(expected_usuario_id),
            "verified_email": str(expected_email).strip().lower(),
            "scope_digest": expected_scope_digest,
            "approved_at_utc": doc.get("approved_at_utc"),
            "expires_at_utc": doc.get("expires_at_utc"),
            "verified_at_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        if clean_exp_pkg is not None:
            verified_rec["package_digest"] = clean_exp_pkg
        return verified_rec

    raise GateAuthorizationError("CONSENT_CHANNEL_UNVERIFIABLE_FAIL_CLOSED")


def _production_origin_hosts() -> frozenset[str]:
    hosts = set(_DEFAULT_PRODUCTION_ORIGIN_HOSTS)
    extra = str(os.environ.get("EDARSAHUB_PRODUCTION_HOSTS") or "").strip()
    for item in extra.split(","):
        clean = item.strip().lower()
        if clean:
            hosts.add(clean)
    return frozenset(hosts)


def _is_production_origin_host(host: str) -> bool:
    clean = str(host or "").strip().lower()
    if not clean:
        return False
    return clean in _production_origin_hosts()


def _is_preview_development_host(host: str) -> bool:
    clean = str(host or "").strip().lower()
    return bool(
        clean
        and not _is_production_origin_host(clean)
        and (".preview." in clean or clean.endswith(".preview.emergentagent.com") or "desarrollo" in clean or "staging" in clean)
    )


def _validate_https_origin(raw: str | None, *, forbid_production: bool = True) -> str | None:
    from urllib.parse import urlsplit

    clean = str(raw or "").strip().rstrip("/")
    if not clean:
        return None
    try:
        parts = urlsplit(clean)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if (
        parts.scheme != "https"
        or not parts.netloc
        or not host
        or host in {"localhost", "127.0.0.1", "0.0.0.0"}
        or parts.username is not None
        or parts.password is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        return None
    if forbid_production and _is_production_origin_host(host):
        return None
    return f"https://{parts.netloc}"


def _resolve_mcp_public_origin() -> str | None:
    """Resolve distinct public MCP connector origin (never conflated with Production human portal)."""
    for env_key in ("EDARSAHUB_MCP_PUBLIC_ORIGIN", "EDARSAHUB_PREVIEW_PUBLIC_ORIGIN"):
        cand = _validate_https_origin(os.environ.get(env_key), forbid_production=True)
        if cand:
            return cand
    return _resolve_public_approval_base_url()


def _resolve_public_approval_base_url(public_origin: str | None = None) -> str | None:
    """Resolve canonical Preview/Development HTTPS human portal origin for Gate consent links.

    Explicitly excludes Production hosts (e.g. stock-tracker-990.emergent.host,
    hub.edarsa.com.mx) which do not host the Development worker queue or consent routes.
    """
    from urllib.parse import urlsplit

    direct_candidates = [
        public_origin,
        os.environ.get("EDARSAHUB_CONSENT_HUMAN_PORTAL_ORIGIN"),
        os.environ.get("EDARSAHUB_PREVIEW_PUBLIC_ORIGIN"),
        os.environ.get("EDARSAHUB_MCP_PUBLIC_ORIGIN"),
    ]
    for raw in direct_candidates:
        valid = _validate_https_origin(raw, forbid_production=True)
        if valid:
            return valid

    cors_raw = str(os.environ.get("CORS_ORIGINS") or "").strip()
    cors_valid: list[str] = []
    for part in cors_raw.split(","):
        valid = _validate_https_origin(part, forbid_production=True)
        if valid:
            cors_valid.append(valid)
    # Pass 1: strongly prefer Preview/Development hosts over generic non-production hosts
    for origin in cors_valid:
        host = (urlsplit(origin).hostname or "").lower()
        if _is_preview_development_host(host):
            return origin
    return cors_valid[0] if cors_valid else None


def _build_approval_urls(
    consent_request_id: str,
    *,
    public_origin: str | None = None,
) -> tuple[str, str | None]:
    clean_id = _safe_id(consent_request_id)
    approval_path = f"/api/mcp/oauth/consent/{clean_id}"
    base = _resolve_public_approval_base_url(public_origin)
    return approval_path, (f"{base}{approval_path}" if base else None)


def _assert_interactive_human_consent_actor(
    human_user: Mapping[str, Any] | None,
    *,
    session_id: str | None,
) -> str:
    """Block any agent/MCP/worker caller from approving its own consent request."""
    if not isinstance(human_user, Mapping):
        raise GateAuthorizationError("AUTHORIZATION_ACTOR_IDENTITY_REQUIRED")
    if human_user.get("mcp_scopes") is not None or human_user.get("mcp_resource") is not None:
        raise GateAuthorizationError("CONSENT_SELF_AUTHORIZATION_FORBIDDEN")
    if human_user.get("self_granted") is True:
        raise GateAuthorizationError("CONSENT_SELF_AUTHORIZATION_FORBIDDEN")
    auth_channel = str(human_user.get("auth_channel") or "").strip().upper()
    if auth_channel in {"MCP", "MCP_OAUTH", "AGENT", "WORKER", "SERVICE_CREDENTIAL"}:
        raise GateAuthorizationError("CONSENT_SELF_AUTHORIZATION_FORBIDDEN")
    source_tag = str(human_user.get("source") or "").strip().lower()
    if source_tag in {"universal-worker", "worker-self", "mcp", "chatgpt", "agent"}:
        raise GateAuthorizationError("CONSENT_SELF_AUTHORIZATION_FORBIDDEN")
    clean_sid = str(session_id or human_user.get("_session_id") or "").strip()
    if not clean_sid or len(clean_sid) < 6 or len(clean_sid) > 128:
        raise GateAuthorizationError("CONSENT_INTERACTIVE_HUMAN_SESSION_REQUIRED")
    return clean_sid


def issue_human_consent_challenge_token(
    *,
    consent_request_id: str,
    scope_digest: str,
    usuario_id: int,
    session_id: str,
    ttl_minutes: int = 15,
    now_utc: datetime | None = None,
) -> str:
    """Issue an HMAC-SHA256 challenge token binding interactive human review to exact scope & session."""
    clean_req = _safe_id(consent_request_id)
    clean_digest = str(scope_digest or "").strip().lower()
    clean_sid = str(session_id or "").strip()
    if not clean_req or not re.fullmatch(r"[0-9a-f]{64}", clean_digest) or not clean_sid:
        raise GateAuthorizationError("CONSENT_CHALLENGE_INVALID")
    if isinstance(usuario_id, bool) or int(usuario_id) <= 0:
        raise GateAuthorizationError("CONSENT_SQL_USER_REQUIRED")

    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    exp = now + timedelta(minutes=max(1, min(int(ttl_minutes), 60)))
    claims = {
        "schema": SCHEMA_CONSENT_CHALLENGE,
        "consent_request_id": clean_req,
        "scope_digest": clean_digest,
        "usuario_id": int(usuario_id),
        "session_id_hash": hashlib.sha256(clean_sid.encode("utf-8")).hexdigest(),
        "exp": int(exp.timestamp()),
        "nonce": secrets.token_hex(12),
    }
    raw_claims = json.dumps(claims, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    import base64

    b64 = base64.urlsafe_b64encode(raw_claims).decode("ascii").rstrip("=")
    sig = hmac.new(_consent_signing_secret(), raw_claims, hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def verify_human_consent_challenge_token(
    challenge_token: str | None,
    *,
    expected_consent_request_id: str,
    expected_scope_digest: str,
    expected_usuario_id: int,
    expected_session_id: str,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Fail-closed verification of interactive human consent challenge token."""
    raw = str(challenge_token or "").strip()
    if "." not in raw:
        raise GateAuthorizationError("CONSENT_CHALLENGE_INVALID")
    b64, supplied_sig = raw.rsplit(".", 1)
    if not re.fullmatch(r"[0-9a-f]{64}", supplied_sig.lower()):
        raise GateAuthorizationError("CONSENT_CHALLENGE_INVALID")
    import base64

    try:
        padded = b64 + "=" * (-len(b64) % 4)
        decoded_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
        claims = json.loads(decoded_bytes.decode("utf-8"))
    except Exception:
        raise GateAuthorizationError("CONSENT_CHALLENGE_INVALID") from None
    if not isinstance(claims, dict) or claims.get("schema") != SCHEMA_CONSENT_CHALLENGE:
        raise GateAuthorizationError("CONSENT_CHALLENGE_INVALID")

    canonical_msg = json.dumps(claims, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    expected_sig = hmac.new(_consent_signing_secret(), canonical_msg, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(supplied_sig.lower(), expected_sig):
        raise GateAuthorizationError("CONSENT_CHALLENGE_INVALID")

    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    exp_ts = claims.get("exp")
    if isinstance(exp_ts, bool) or not isinstance(exp_ts, int) or exp_ts <= int(now.timestamp()):
        raise GateAuthorizationError("CONSENT_CHALLENGE_EXPIRED")

    if _safe_id(str(claims.get("consent_request_id") or "")) != _safe_id(expected_consent_request_id):
        raise GateAuthorizationError("CONSENT_CHALLENGE_INVALID")
    if str(claims.get("scope_digest") or "").strip().lower() != str(expected_scope_digest).strip().lower():
        raise GateAuthorizationError("CONSENT_SCOPE_MISMATCH")
    if int(claims.get("usuario_id") or 0) != int(expected_usuario_id):
        raise GateAuthorizationError("CONSENT_IMPERSONATION_FORBIDDEN")
    expected_sid_hash = hashlib.sha256(str(expected_session_id or "").strip().encode("utf-8")).hexdigest()
    if not hmac.compare_digest(str(claims.get("session_id_hash") or ""), expected_sid_hash):
        raise GateAuthorizationError("CONSENT_CHALLENGE_INVALID")
    return claims


def _authorization_class(value: Any) -> str:
    clean = str(value or "").strip().upper()
    if clean not in {"DEVELOPMENT_MUTATION", ADMINISTRATIVE_AUTHORIZATION_CLASS, SQL_MIGRATION_AUTHORIZATION_CLASS}:
        raise GateAuthorizationError("AUTHORIZATION_CLASS_FORBIDDEN")
    return clean


def _normalize_sql_migration_scope(scope: Any) -> dict[str, str]:
    """Normalize only the signed, declarative SQL scope; never accept SQL or credentials."""
    from modules.worker_ingress import semantic_capabilities as sem_caps
    from tools.mirror_sync.readonly_audit_profiles import is_allowed_readonly_audit_profile

    keys = {
        "migration_path", "migration_sha256", "rollback_path", "rollback_sha256",
        "preflight_audit_profile", "post_audit_profile", "writer_policy", "environment",
    }
    if not isinstance(scope, Mapping) or set(scope) != keys:
        raise GateAuthorizationError("SQL_MIGRATION_SCOPE_FIELDS_INVALID")
    if any(not isinstance(value, str) or not value or value != value.strip() for value in scope.values()):
        raise GateAuthorizationError("SQL_MIGRATION_SCOPE_VALUE_INVALID")
    normalized = dict(scope)
    if normalized["environment"] != "Development":
        raise GateAuthorizationError("SQL_MIGRATION_DEVELOPMENT_ONLY")
    if normalized["writer_policy"] != "DEDICATED_ONLY":
        raise GateAuthorizationError("SQL_MIGRATION_DEDICATED_WRITER_REQUIRED")
    for field in ("migration_path", "rollback_path"):
        path = normalized[field]
        try:
            sem_caps._dev_validate_path(path, allowed_roots=("backend/database/migrations/",))
        except Exception as exc:
            raise GateAuthorizationError(f"SQL_MIGRATION_PATH_FORBIDDEN:{field}") from exc
        if not path.endswith(".sql"):
            raise GateAuthorizationError(f"SQL_MIGRATION_FILE_REQUIRED:{field}")
    if normalized["migration_path"] == normalized["rollback_path"]:
        raise GateAuthorizationError("SQL_MIGRATION_ROLLBACK_MUST_BE_DISTINCT")
    for field in ("migration_sha256", "rollback_sha256"):
        if not re.fullmatch(r"[0-9a-f]{64}", normalized[field]):
            raise GateAuthorizationError(f"SQL_MIGRATION_SHA256_INVALID:{field}")
    for field in ("preflight_audit_profile", "post_audit_profile"):
        if not is_allowed_readonly_audit_profile(normalized[field]):
            raise GateAuthorizationError(f"SQL_MIGRATION_AUDIT_PROFILE_FORBIDDEN:{field}")
    return normalized


def _validate_sql_migration_scope_binding(
    scope: Mapping[str, str], *, allowed_paths: Any, source_sha256: Any,
) -> None:
    """The signed file scope is exactly the reviewed forward/rollback pair."""
    hashes = {
        scope["migration_path"]: scope["migration_sha256"],
        scope["rollback_path"]: scope["rollback_sha256"],
    }
    if (
        not isinstance(allowed_paths, (list, tuple)) or len(allowed_paths) != 2
        or sorted(allowed_paths) != sorted(hashes)
        or not isinstance(source_sha256, Mapping) or dict(source_sha256) != hashes
    ):
        raise GateAuthorizationError("SQL_MIGRATION_FILE_SCOPE_MISMATCH")


def _validate_sql_migration_repository_scope(
    *, scope: Mapping[str, str], domain: str, allowed_paths: Any, source_sha256: Any,
    verification_tests: Any, base_head_sha: str, repo_root: Path,
    expected_base_head_sha: str | None = None,
) -> tuple[list[str], dict[str, str], list[str], str, str]:
    """Reuse canonical ownership/HEAD/SHA checks, then require committed SQL files."""
    _validate_sql_migration_scope_binding(scope, allowed_paths=allowed_paths, source_sha256=source_sha256)
    clean_paths, hashes, tests, approved_head = _validate_gate_paths_and_hashes(
        domain=domain, allowed_paths=allowed_paths, source_sha256=source_sha256,
        verification_tests=verification_tests, base_head_sha=base_head_sha, repo_root=repo_root,
    )
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=False, timeout=10,
    )
    live_head = proc.stdout.strip().lower() if proc.returncode == 0 else ""
    if not re.fullmatch(r"[0-9a-f]{40}", live_head):
        raise GateAuthorizationError("AUTHORIZATION_HEAD_UNVERIFIABLE")
    if expected_base_head_sha is not None and (
        not re.fullmatch(r"[0-9a-f]{40}", str(expected_base_head_sha))
        or expected_base_head_sha != live_head
    ):
        raise GateAuthorizationError("AUTHORIZATION_BASE_HEAD_MISMATCH")
    if live_head != approved_head:
        changed = _git_diff_names_between(repo_root, approved_head, live_head)
        if changed is None:
            raise GateAuthorizationError("AUTHORIZATION_HEAD_DIVERGED")
        if set(changed) & set(clean_paths):
            raise GateAuthorizationError("AUTHORIZATION_SCOPE_CHANGED_SINCE_APPROVAL")
    for path in clean_paths:
        target = repo_root / path
        if target.resolve() != repo_root.resolve() / path or not target.is_file():
            raise GateAuthorizationError(f"SQL_MIGRATION_REGULAR_FILE_REQUIRED:{path}")
        tree = subprocess.run(
            ["git", "-C", str(repo_root), "ls-tree", live_head, "--", path],
            capture_output=True, text=True, check=False, timeout=10,
        )
        if tree.returncode != 0 or not re.fullmatch(
            r"100(?:644|755) blob [0-9a-f]{40}\t" + re.escape(path) + r"\n?", tree.stdout,
        ):
            raise GateAuthorizationError(f"SQL_MIGRATION_VERSIONED_FILE_REQUIRED:{path}")
        blob = subprocess.run(
            ["git", "-C", str(repo_root), "show", f"{live_head}:{path}"],
            capture_output=True, check=False, timeout=10,
        )
        if blob.returncode != 0 or hashlib.sha256(blob.stdout).hexdigest() != hashes.get(path):
            raise GateAuthorizationError(f"AUTHORIZATION_SOURCE_SHA256_STALE:{path}")
        # Fail closed on uncommitted on-disk tampering of SQL forward/rollback scripts as well.
        try:
            disk_sha = hashlib.sha256(target.read_bytes()).hexdigest()
        except OSError as exc:
            raise GateAuthorizationError(f"AUTHORIZATION_SOURCE_SHA256_STALE:{path}") from exc
        if disk_sha != hashes.get(path):
            raise GateAuthorizationError(f"AUTHORIZATION_SOURCE_SHA256_STALE:{path}")
    return clean_paths, hashes, tests, approved_head, live_head


def _normalize_administrative_scope(scope: Any) -> dict[str, Any]:
    """Normalize the exact operation before computing the consent digest."""
    if isinstance(scope, Mapping) and scope.get("operation") == "PREVIEW_OPERATIONAL_VALIDATION":
        from tools.mirror_sync.worker_preview_binding import normalize
        return normalize(scope)
    if isinstance(scope, Mapping) and scope.get("operation") == "LAB_QA_DBA_ACCREDITATION":
        from modules.agent_harness.qa_dba_binding import normalize
        return normalize(scope)
    from tools.mirror_sync import worker_cross_domain_handoff as hm

    try:
        return hm._normalize_administrative_handoff_scope(scope)
    except hm.HandoffError as exc:
        raise GateAuthorizationError(str(exc)) from exc


def _validate_administrative_verification_metadata(
    *, verification_tests: Any, base_head_sha: str, repo_root: Path,
) -> tuple[list[str], str]:
    """Verify administrative tests and repository HEAD without inventing a writable path."""
    from modules.worker_ingress import semantic_capabilities as sem_caps

    if not isinstance(verification_tests, (list, tuple)) or not verification_tests:
        raise GateAuthorizationError("AUTHORIZATION_VERIFICATION_TESTS_REQUIRED")
    clean_tests: list[str] = []
    for raw_test in verification_tests:
        test = str(raw_test or "").strip().lstrip("./")
        if not test or not test.endswith(".py"):
            raise GateAuthorizationError(f"AUTHORIZATION_TEST_PATH_INVALID:{raw_test}")
        try:
            sem_caps._dev_validate_verification_test_path(test)
        except Exception as exc:
            raise GateAuthorizationError(f"AUTHORIZATION_TEST_PATH_FORBIDDEN:{test}") from exc
        if test not in clean_tests:
            clean_tests.append(test)
    clean_head = str(base_head_sha or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{40}", clean_head):
        raise GateAuthorizationError("AUTHORIZATION_BASE_HEAD_INVALID")
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=False, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise GateAuthorizationError("AUTHORIZATION_HEAD_UNVERIFIABLE") from exc
    live_head = proc.stdout.strip().lower() if proc.returncode == 0 else ""
    if not re.fullmatch(r"[0-9a-f]{40}", live_head):
        raise GateAuthorizationError("AUTHORIZATION_HEAD_UNVERIFIABLE")
    if live_head != clean_head:
        raise GateAuthorizationError(f"AUTHORIZATION_HEAD_DIVERGED:{clean_head}!={live_head}")
    return sorted(clean_tests), clean_head


def _validate_consent_bound_scope(
    request: Mapping[str, Any],
    *,
    current_user: Mapping[str, Any] | None,
    repo_root: Path,
    state_root: Path | None = None,
    identity_resolver: Any = None,
) -> dict[str, Any]:
    """Single canonical validator for exact Gate scope fields shared across REQUEST_CONSENT/PREFLIGHT/MATERIALIZE."""
    _assert_no_auth_prompt_injection(request, "authorization_request")
    if request.get("production_allowed") is True:
        raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")

    domain = str(request.get("bounded_context") or request.get("domain") or "").strip().upper()
    if not domain or domain == "*" or "PRODUCTION" in domain or "PRODUCCION" in domain:
        raise GateAuthorizationError("AUTHORIZATION_DOMAIN_INVALID")

    constraints = request.get("constraints") if isinstance(request.get("constraints"), Mapping) else request
    if constraints.get("production_allowed") is True:
        raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")

    gate_id = _safe_id(str(constraints.get("gate_id") or ""))
    if not gate_id:
        raise GateAuthorizationError("GATE_AUTHORIZATION_ID_REQUIRED")

    actor = _validate_authorized_actor_identity(current_user, identity_resolver=identity_resolver)
    authorization_class = _authorization_class(constraints.get("authorization_class", "DEVELOPMENT_MUTATION"))
    is_administrative = authorization_class == ADMINISTRATIVE_AUTHORIZATION_CLASS
    is_sql_migration = authorization_class == SQL_MIGRATION_AUTHORIZATION_CLASS
    if is_sql_migration and (
        request.get("production_allowed", False) is not False
        or constraints.get("production_allowed", False) is not False
    ):
        raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")
    if not is_sql_migration and constraints.get("sql_migration_scope") is not None:
        raise GateAuthorizationError("SQL_MIGRATION_SCOPE_REQUIRES_SQL_CLASS")

    objective = str(request.get("objective") or constraints.get("objective") or "").strip()
    if len(objective) < 10 or len(objective) > 2000:
        raise GateAuthorizationError("AUTHORIZATION_OBJECTIVE_INVALID")

    auth_id = str(constraints.get("authorization_id") or f"GO-{gate_id}").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{2,120}", auth_id):
        raise GateAuthorizationError("AUTHORIZATION_ID_INVALID")

    raw_ops = constraints.get("authorized_operations")
    if not isinstance(raw_ops, (list, tuple)) or not raw_ops:
        raise GateAuthorizationError("AUTHORIZATION_OPERATIONS_REQUIRED")
    clean_ops = sorted({str(op).strip() for op in raw_ops if str(op).strip()})
    permitted_ops = (
        {ADMINISTRATIVE_SUPERSEDE_OPERATION, "LAB_QA_DBA_ACCREDITATION", "PREVIEW_OPERATIONAL_VALIDATION"} if is_administrative else
        {SQL_MIGRATION_AUTHORIZATION_CLASS} if is_sql_migration else ALLOWED_MUTATION_OPERATIONS
    )
    if not clean_ops or set(clean_ops) - permitted_ops:
        raise GateAuthorizationError("AUTHORIZATION_OPERATION_FORBIDDEN")

    raw_ttl = constraints.get("ttl_hours", 24)
    if isinstance(raw_ttl, bool):
        raise GateAuthorizationError("AUTHORIZATION_TTL_INVALID")
    try:
        ttl_hours = int(raw_ttl)
    except (TypeError, ValueError):
        raise GateAuthorizationError("AUTHORIZATION_TTL_INVALID") from None
    if not 1 <= ttl_hours <= (24 if is_administrative else 168):
        raise GateAuthorizationError("AUTHORIZATION_TTL_INVALID")
    if (is_administrative or is_sql_migration) and (isinstance(raw_ttl, float) or str(raw_ttl).strip() != str(ttl_hours)):
        raise GateAuthorizationError("AUTHORIZATION_TTL_INVALID")

    rollback_plan = constraints.get("rollback_plan")
    if isinstance(rollback_plan, Mapping):
        if not rollback_plan:
            raise GateAuthorizationError("AUTHORIZATION_ROLLBACK_PLAN_REQUIRED")
        clean_rollback: dict[str, Any] | str = dict(rollback_plan)
    elif isinstance(rollback_plan, str) and len(rollback_plan.strip()) >= 10:
        clean_rollback = rollback_plan.strip()
    else:
        raise GateAuthorizationError("AUTHORIZATION_ROLLBACK_PLAN_REQUIRED")

    administrative_scope: dict[str, Any] | None = None
    sql_migration_scope: dict[str, str] | None = None
    if is_administrative:
        raw_paths = constraints.get("allowed_paths", [])
        raw_hashes = constraints.get("source_sha256", {})
        if (
            not isinstance(raw_paths, (list, tuple)) or raw_paths
            or not isinstance(raw_hashes, Mapping) or raw_hashes
            or constraints.get("gate_package") is not None
            or constraints.get("package_digest") is not None
        ):
            raise GateAuthorizationError("ADMINISTRATIVE_CODE_SCOPE_FORBIDDEN")
        administrative_scope = _normalize_administrative_scope(constraints.get("administrative_scope"))
        if clean_ops == ["PREVIEW_OPERATIONAL_VALIDATION"]:
            from tools.mirror_sync import worker_preview_binding as pv
            pv.require(domain == "WORKER_CONTROL_PLANE" and auth_id == "GO-" + gate_id)
            pv.require(actor["role_code"] == "SUPERADMIN" and actor["auth_source"] == "SQL_CANONICAL_RBAC")
            pv.verify(administrative_scope, state_root or (repo_root / ".git" / "universal-worker-queue"), repo_root)
        elif clean_ops == ["LAB_QA_DBA_ACCREDITATION"]:
            from modules.agent_harness import qa_dba_binding as qa
            qa.require(domain == qa.DOMAIN and gate_id == qa.GATE and auth_id == "GO-" + qa.GATE)
            qa.require(actor["role_code"] == "SUPERADMIN" and actor["auth_source"] == "SQL_CANONICAL_RBAC")
            administrative_scope = qa.normalize(administrative_scope)
        else:
            from tools.mirror_sync import worker_cross_domain_handoff as hm
            try:
                administrative_scope = hm.validate_administrative_handoff_scope(
                    administrative_scope, domain=domain, current_user=current_user, state_root=state_root,
                )
            except hm.HandoffError as exc:
                raise GateAuthorizationError(str(exc)) from exc
        clean_tests, clean_head = _validate_administrative_verification_metadata(
            verification_tests=constraints.get("verification_tests"),
            base_head_sha=str(constraints.get("base_head_sha") or ""),
            repo_root=repo_root,
        )
        clean_paths, verified_sha = [], {}
        canonical_pkg, package_digest, package_summary = None, None, None
    elif is_sql_migration:
        if constraints.get("administrative_scope") is not None:
            raise GateAuthorizationError("ADMINISTRATIVE_SCOPE_REQUIRES_ADMINISTRATIVE_CLASS")
        if constraints.get("gate_package") is not None or constraints.get("package_digest") is not None:
            raise GateAuthorizationError("SQL_MIGRATION_GATE_PACKAGE_FORBIDDEN")
        sql_migration_scope = _normalize_sql_migration_scope(constraints.get("sql_migration_scope"))
        clean_paths, verified_sha, clean_tests, clean_head, _ = _validate_sql_migration_repository_scope(
            scope=sql_migration_scope, domain=domain,
            allowed_paths=constraints.get("allowed_paths"), source_sha256=constraints.get("source_sha256"),
            verification_tests=constraints.get("verification_tests"),
            base_head_sha=str(constraints.get("base_head_sha") or ""), repo_root=repo_root,
        )
        canonical_pkg, package_digest, package_summary = None, None, None
    else:
        if constraints.get("administrative_scope") is not None:
            raise GateAuthorizationError("ADMINISTRATIVE_SCOPE_REQUIRES_ADMINISTRATIVE_CLASS")
        clean_paths, verified_sha, clean_tests, clean_head = _validate_gate_paths_and_hashes(
            domain=domain,
            allowed_paths=constraints.get("allowed_paths") or (),
            source_sha256=constraints.get("source_sha256") or {},
            verification_tests=constraints.get("verification_tests") or (),
            base_head_sha=str(constraints.get("base_head_sha") or ""),
            repo_root=repo_root,
        )
        canonical_pkg, package_digest, package_summary = _validate_and_normalize_gate_package(
            constraints.get("gate_package"),
            supplied_package_digest=constraints.get("package_digest"),
            domain=domain, authorized_operations=clean_ops, allowed_paths=clean_paths,
            source_sha256=verified_sha, base_head_sha=clean_head, ttl_hours=ttl_hours,
            verification_tests=clean_tests, actor=actor,
        )

    raw_enable_pkg_exec = constraints.get(
        "enable_package_execution",
        constraints.get("package_execution_enabled", False),
    )
    if type(raw_enable_pkg_exec) is not bool:
        raise GateAuthorizationError("PACKAGE_EXECUTION_FLAG_INVALID")
    if raw_enable_pkg_exec is True and (is_administrative or is_sql_migration or package_digest is None):
        raise GateAuthorizationError("PACKAGE_EXECUTION_REQUIRES_SIGNED_PACKAGE")

    scope_digest = compute_authorization_scope_digest(
        domain=domain,
        gate_id=gate_id,
        objective=objective,
        authorized_operations=clean_ops,
        allowed_paths=clean_paths,
        source_sha256=verified_sha,
        base_head_sha=clean_head,
        ttl_hours=ttl_hours,
        verification_tests=clean_tests,
        rollback_plan=clean_rollback,
        production_allowed=False,
        package_digest=package_digest,
        authorization_class=authorization_class,
        administrative_scope=administrative_scope,
        sql_migration_scope=sql_migration_scope,
        enable_package_execution=raw_enable_pkg_exec,
    )

    raw_handoff = str(constraints.get("handoff_id") or "").strip()
    handoff_id = _safe_id(raw_handoff) if raw_handoff else None
    if raw_handoff and not handoff_id:
        raise GateAuthorizationError("CONSENT_HANDOFF_ID_INVALID")
    if administrative_scope is not None:
        if raw_handoff and raw_handoff != administrative_scope["handoff_id"]:
            raise GateAuthorizationError("CONSENT_HANDOFF_ID_MISMATCH")
        handoff_id = administrative_scope["handoff_id"]

    return {
        "domain": domain,
        "gate_id": gate_id,
        "authorization_id": auth_id,
        "authorization_class": authorization_class,
        "administrative_scope": administrative_scope,
        "sql_migration_scope": sql_migration_scope,
        "objective": objective,
        "authorized_operations": clean_ops,
        "allowed_paths": clean_paths,
        "source_sha256": verified_sha,
        "base_head_sha": clean_head,
        "ttl_hours": ttl_hours,
        "verification_tests": clean_tests,
        "rollback_plan": clean_rollback,
        "scope_digest": scope_digest,
        "gate_package": canonical_pkg,
        "package_digest": package_digest,
        "package_summary": package_summary,
        "package_execution_enabled": raw_enable_pkg_exec,
        "actor": actor,
        "handoff_id": handoff_id,
    }


def _validate_persisted_consent_scope(
    doc: Mapping[str, Any], *, current_user: Mapping[str, Any] | None,
    state_root: Path, repo_root: Path, identity_resolver: Any = None,
) -> dict[str, Any]:
    """Revalidate stored scope through the same canonical path used at consent creation."""
    bound = _validate_consent_bound_scope(
        {"bounded_context": doc.get("domain"), "objective": doc.get("objective"), "constraints": dict(doc)},
        current_user=current_user, repo_root=repo_root, state_root=state_root,
        identity_resolver=identity_resolver,
    )
    if not hmac.compare_digest(bound["scope_digest"], str(doc.get("scope_digest") or "").strip().lower()):
        raise GateAuthorizationError("CONSENT_SCOPE_MISMATCH")
    return bound


def _resolve_verified_consent_from_request(
    consent_request_id: str,
    *,
    expected_usuario_id: int,
    expected_email: str,
    expected_gate_id: str,
    expected_domain: str,
    expected_scope_digest: str,
    state_root: Path,
    now_utc: datetime | None = None,
    allow_idempotent_active_gate: bool = False,
    expected_package_digest: str | None = None,
) -> dict[str, Any]:
    """Verify a human-approved consent request via both canonical channels fail-closed."""
    clean_id = _safe_id(consent_request_id)
    if not clean_id:
        raise GateAuthorizationError("CONSENT_REQUEST_ID_REQUIRED")
    path = _consent_requests_dir(state_root) / f"{clean_id}.json"
    doc = _read_json_safe(path)
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_CONSENT_REQUEST:
        raise GateAuthorizationError("CONSENT_REQUEST_NOT_FOUND")
    if doc.get("production_allowed") is True:
        raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")

    req_uid = int(doc.get("requested_by_usuario_id") or 0)
    req_email = str(doc.get("requested_by_email") or "").strip().lower()
    if req_uid != int(expected_usuario_id) or req_email != str(expected_email).strip().lower():
        raise GateAuthorizationError("CONSENT_IMPERSONATION_FORBIDDEN")

    if _safe_id(str(doc.get("gate_id") or "")) != _safe_id(expected_gate_id):
        raise GateAuthorizationError("CONSENT_GATE_MISMATCH")
    if str(doc.get("domain") or "").strip().upper() != str(expected_domain).strip().upper():
        raise GateAuthorizationError("CONSENT_DOMAIN_MISMATCH")
    if str(doc.get("scope_digest") or "").strip().lower() != str(expected_scope_digest).strip().lower():
        raise GateAuthorizationError("CONSENT_SCOPE_MISMATCH")

    doc_pkg_digest = str(doc.get("package_digest") or "").strip().lower() or None
    exp_pkg_digest = str(expected_package_digest or "").strip().lower() or None
    if doc_pkg_digest != exp_pkg_digest:
        raise GateAuthorizationError("PACKAGE_DIGEST_MISMATCH")
    if exp_pkg_digest is not None:
        stored_pkg = doc.get("gate_package")
        if not isinstance(stored_pkg, Mapping):
            raise GateAuthorizationError("PACKAGE_CONTENT_REQUIRED")
        try:
            try:
                from tools.mirror_sync.gate_chain_controller import (
                    GateChainContractError,
                    compute_chain_package_digest,
                )
            except ModuleNotFoundError:
                from gate_chain_controller import (
                    GateChainContractError,
                    compute_chain_package_digest,
                )
            recomputed_pkg = compute_chain_package_digest(dict(stored_pkg))
        except GateChainContractError as exc:
            raise GateAuthorizationError(f"PACKAGE_CONTRACT_INVALID:{exc}") from exc
        if not hmac.compare_digest(recomputed_pkg, exp_pkg_digest):
            raise GateAuthorizationError("PACKAGE_DIGEST_MISMATCH")

    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    state = str(doc.get("status") or "").strip().upper()
    if state == "PENDING_HUMAN_CONSENT":
        exp_dt = _parse_iso_utc_dt(doc.get("expires_at_utc"))
        if exp_dt is None or exp_dt <= now:
            raise GateAuthorizationError("CONSENT_EXPIRED")
        raise GateAuthorizationError("CONSENT_PENDING_HUMAN_APPROVAL")
    if state == "DENIED":
        raise GateAuthorizationError("CONSENT_DENIED_BY_HUMAN")
    if state == "INVALIDATED_STALE_SCOPE":
        raise GateAuthorizationError("CONSENT_INVALIDATED_STALE_SCOPE")
    if state == "EXPIRED":
        raise GateAuthorizationError("CONSENT_EXPIRED")
    if state == "CONSUMED":
        consumed_ok = allow_idempotent_active_gate and _is_active_idempotent_consumption(
            state_root,
            {
                "gate_id": doc.get("gate_id"),
                "domain": doc.get("domain"),
                "scope_digest": doc.get("scope_digest"),
            },
            expected_gate_id=expected_gate_id,
            expected_domain=expected_domain,
            expected_scope_digest=expected_scope_digest,
            now_utc=now,
        )
        if not consumed_ok:
            raise GateAuthorizationError("CONSENT_ALREADY_CONSUMED")
    elif state != "APPROVED":
        raise GateAuthorizationError("CONSENT_VERIFICATION_REQUIRED")

    if doc.get("human_approved") is not True:
        raise GateAuthorizationError("CONSENT_PENDING_HUMAN_APPROVAL")

    attestation = doc.get("consent_attestation")
    approval_id = _safe_id(str(doc.get("approval_id") or ""))
    if not isinstance(attestation, Mapping) or not approval_id:
        raise GateAuthorizationError("CONSENT_VERIFICATION_REQUIRED")

    verified_token = verify_consent_attestation(
        attestation,
        expected_usuario_id=expected_usuario_id,
        expected_email=expected_email,
        expected_gate_id=expected_gate_id,
        expected_domain=expected_domain,
        expected_scope_digest=expected_scope_digest,
        state_root=state_root,
        now_utc=now,
        allow_idempotent_active_gate=allow_idempotent_active_gate,
        expected_package_digest=exp_pkg_digest,
    )
    verified_record = verify_consent_attestation(
        {"channel": "CANONICAL_APPROVAL_RECORD", "approval_id": approval_id},
        expected_usuario_id=expected_usuario_id,
        expected_email=expected_email,
        expected_gate_id=expected_gate_id,
        expected_domain=expected_domain,
        expected_scope_digest=expected_scope_digest,
        state_root=state_root,
        now_utc=now,
        allow_idempotent_active_gate=allow_idempotent_active_gate,
        expected_package_digest=exp_pkg_digest,
    )
    return {
        **verified_token,
        "consent_request_id": clean_id,
        "approval_id": verified_record["approval_id"],
        "approval_verified": True,
        "dual_channel_verified": True,
    }


def preflight_consent_request(
    request: Mapping[str, Any],
    *,
    current_user: Mapping[str, Any] | None,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    identity_resolver: Any = None,
    public_origin: str | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """READ_ONLY preflight for initiating a scoped human consent request (writes nothing, never auto-approves)."""
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    rroot = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
    constraints = request.get("constraints") if isinstance(request.get("constraints"), Mapping) else request
    raw_cttl = constraints.get("consent_ttl_minutes", 30)
    if isinstance(raw_cttl, bool):
        raise GateAuthorizationError("CONSENT_TTL_INVALID")
    try:
        consent_ttl_minutes = int(raw_cttl)
    except (TypeError, ValueError):
        raise GateAuthorizationError("CONSENT_TTL_INVALID") from None
    if not 5 <= consent_ttl_minutes <= 120:
        raise GateAuthorizationError("CONSENT_TTL_INVALID")

    bound = _validate_consent_bound_scope(
        request,
        current_user=current_user,
        repo_root=rroot,
        state_root=qroot,
        identity_resolver=identity_resolver,
    )
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    existing_match: dict[str, Any] | None = None
    cdir = _consent_requests_dir(qroot)
    if cdir.is_dir():
        for p in sorted(cdir.glob("*.json")):
            cand = _read_json_safe(p)
            if not isinstance(cand, dict) or cand.get("schema") != SCHEMA_CONSENT_REQUEST:
                continue
            if (
                cand.get("gate_id") == bound["gate_id"]
                and cand.get("domain") == bound["domain"]
                and cand.get("scope_digest") == bound["scope_digest"]
                and int(cand.get("requested_by_usuario_id") or 0) == bound["actor"]["usuario_id"]
                and str(cand.get("status") or "").upper() in {"PENDING_HUMAN_CONSENT", "APPROVED"}
            ):
                exp_dt = _parse_iso_utc_dt(cand.get("expires_at_utc"))
                if exp_dt is not None and exp_dt > now:
                    existing_match = cand
                    break

    preview_id = (
        str(existing_match.get("consent_request_id"))
        if existing_match
        else f"CONSENT-{bound['gate_id'][:36]}-{bound['scope_digest'][:12].upper()}"
    )
    approval_path, approval_url = _build_approval_urls(preview_id, public_origin=public_origin)
    return {
        "schema": SCHEMA_AUTH_LIFECYCLE_PREFLIGHT,
        "ok": True,
        "status": (
            str(existing_match.get("status"))
            if existing_match
            else "CONSENT_PREFLIGHT_READY"
        ),
        "action": "REQUEST_CONSENT",
        "duplicate_detected": existing_match is not None,
        "consent_request_id": preview_id,
        "approval_path": approval_path,
        "approval_url": approval_url,
        "human_portal_origin": _resolve_public_approval_base_url(public_origin),
        "mcp_public_origin": _resolve_mcp_public_origin(),
        "target_environment": "PREVIEW_DESARROLLO",
        "human_action_required": not (existing_match and existing_match.get("status") == "APPROVED"),
        "auto_approved": False,
        "ready_to_materialize": bool(existing_match and existing_match.get("status") == "APPROVED"),
        "approval_id": existing_match.get("approval_id") if existing_match else None,
        "consent_ttl_minutes": consent_ttl_minutes,
        "has_gate_package": bound.get("package_digest") is not None,
        **bound,
        "production_allowed": False,
        "production_touched": False,
    }


def create_human_consent_request(
    request: Mapping[str, Any],
    *,
    current_user: Mapping[str, Any] | None,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    identity_resolver: Any = None,
    public_origin: str | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Create an idempotent, concurrency-safe PENDING human consent request bound to exact scope_digest.

    NEVER auto-approves or issues consent attestations; human approval happens strictly out-of-band
    via an authenticated interactive EDARSAHUB session.
    """
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    rroot = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
    cdir = _consent_requests_dir(qroot)
    cdir.mkdir(parents=True, exist_ok=True)
    lock_path = cdir / ".consent_requests.lock"

    with open(lock_path, "a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            pf = preflight_consent_request(
                request,
                current_user=current_user,
                state_root=qroot,
                repo_root=rroot,
                identity_resolver=identity_resolver,
                public_origin=public_origin,
                now_utc=now_utc,
            )
            now = now_utc or datetime.now(timezone.utc)
            if now.tzinfo is None:
                now = now.replace(tzinfo=timezone.utc)
            now_str = now.strftime("%Y-%m-%dT%H:%M:%SZ")

            if pf.get("duplicate_detected") is True:
                existing_id = str(pf["consent_request_id"])
                existing_doc = _read_json_safe(cdir / f"{existing_id}.json") or {}
                approval_path, approval_url = _build_approval_urls(existing_id, public_origin=public_origin)
                return {
                    "status": str(existing_doc.get("status") or "PENDING_HUMAN_CONSENT"),
                    "consent_request_id": existing_id,
                    "gate_id": existing_doc.get("gate_id"),
                    "authorization_id": existing_doc.get("authorization_id"),
                    "authorization_class": existing_doc.get("authorization_class", "DEVELOPMENT_MUTATION"),
                    "administrative_scope": existing_doc.get("administrative_scope"),
                    "sql_migration_scope": existing_doc.get("sql_migration_scope"),
                    "domain": existing_doc.get("domain"),
                    "scope_digest": existing_doc.get("scope_digest"),
                    "package_digest": existing_doc.get("package_digest"),
                    "has_gate_package": bool(existing_doc.get("package_digest")),
                    "package_summary": existing_doc.get("package_summary"),
                    "allowed_paths": list(existing_doc.get("allowed_paths") or []),
                    "approval_path": approval_path,
                    "approval_url": approval_url,
                    "human_portal_origin": _resolve_public_approval_base_url(public_origin),
                    "mcp_public_origin": _resolve_mcp_public_origin(),
                    "target_environment": "PREVIEW_DESARROLLO",
                    "approval_id": existing_doc.get("approval_id"),
                    "expires_at_utc": existing_doc.get("expires_at_utc"),
                    "handoff_id": existing_doc.get("handoff_id"),
                    "human_action_required": str(existing_doc.get("status") or "").upper() != "APPROVED",
                    "auto_approved": False,
                    "ready_to_materialize": str(existing_doc.get("status") or "").upper() == "APPROVED",
                    "duplicate_prevented": True,
                    "production_allowed": False,
                    "production_touched": False,
                }

            base_id = _safe_id(f"CONSENT-{pf['gate_id'][:36]}-{pf['scope_digest'][:12].upper()}")
            consent_request_id = base_id
            if (cdir / f"{consent_request_id}.json").exists():
                # Previous request with same base_id was DENIED/EXPIRED/CONSUMED: mint fresh ID, never revive!
                consent_request_id = _safe_id(
                    f"CONSENT-{pf['gate_id'][:28]}-{pf['scope_digest'][:12].upper()}-{secrets.token_hex(3).upper()}"
                )

            exp_dt = now + timedelta(minutes=int(pf["consent_ttl_minutes"]))
            exp_str = exp_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            approval_path, approval_url = _build_approval_urls(consent_request_id, public_origin=public_origin)
            actor = pf["actor"]
            audit_event: dict[str, Any] = {
                "event": "CONSENT_REQUESTED",
                "at_utc": now_str,
                "actor_email": actor["email"],
                "sql_usuario_id": actor["usuario_id"],
                "scope_digest": pf["scope_digest"],
            }
            if pf.get("package_digest"):
                audit_event["package_digest"] = pf["package_digest"]
            doc: dict[str, Any] = {
                "schema": SCHEMA_CONSENT_REQUEST,
                "consent_request_id": consent_request_id,
                "status": "PENDING_HUMAN_CONSENT",
                "human_approved": False,
                "auto_approved": False,
                "gate_id": pf["gate_id"],
                "authorization_id": pf["authorization_id"],
                "authorization_class": pf["authorization_class"],
                "domain": pf["domain"],
                "objective": pf["objective"],
                "authorized_operations": pf["authorized_operations"],
                "allowed_paths": pf["allowed_paths"],
                "source_sha256": pf["source_sha256"],
                "base_head_sha": pf["base_head_sha"],
                "ttl_hours": pf["ttl_hours"],
                "verification_tests": pf["verification_tests"],
                "rollback_plan": pf["rollback_plan"],
                "scope_digest": pf["scope_digest"],
                "handoff_id": pf.get("handoff_id"),
                "consent_ttl_minutes": pf["consent_ttl_minutes"],
                "requested_by_usuario_id": actor["usuario_id"],
                "requested_by_email": actor["email"],
                "requested_by_role": actor["role_code"] or actor["role"],
                "created_at_utc": now_str,
                "expires_at_utc": exp_str,
                "approved_at_utc": None,
                "approved_by_usuario_id": None,
                "approved_by_email": None,
                "approved_session_id_hash": None,
                "approval_id": None,
                "consent_attestation": None,
                "denied_at_utc": None,
                "denied_by_usuario_id": None,
                "denied_by_email": None,
                "decision_note": None,
                "consumed_at_utc": None,
                "materialized_authorization_id": None,
                "target_branch": "Edarsahub_Desarrollo",
                "production_allowed": False,
                "production_touched": False,
                "audit_trail": [audit_event],
            }
            if pf.get("package_digest") is not None:
                doc["gate_package"] = pf["gate_package"]
                doc["package_digest"] = pf["package_digest"]
                doc["package_summary"] = pf["package_summary"]
                doc["package_execution_enabled"] = bool(pf.get("package_execution_enabled", False))
            if pf["authorization_class"] == ADMINISTRATIVE_AUTHORIZATION_CLASS:
                doc["administrative_scope"] = pf["administrative_scope"]
            if pf["authorization_class"] == SQL_MIGRATION_AUTHORIZATION_CLASS:
                doc["sql_migration_scope"] = pf["sql_migration_scope"]
            path = cdir / f"{consent_request_id}.json"
            _atomic_write_json(path, doc)
            return {
                "status": "PENDING_HUMAN_CONSENT",
                "consent_request_id": consent_request_id,
                "gate_id": doc["gate_id"],
                "authorization_id": doc["authorization_id"],
                "authorization_class": doc["authorization_class"],
                "administrative_scope": doc.get("administrative_scope"),
                "sql_migration_scope": doc.get("sql_migration_scope"),
                "domain": doc["domain"],
                "scope_digest": doc["scope_digest"],
                "package_digest": doc.get("package_digest"),
                "has_gate_package": bool(doc.get("package_digest")),
                "package_summary": doc.get("package_summary"),
                "package_execution_enabled": bool(doc.get("package_execution_enabled", False)),
                "allowed_paths": list(doc["allowed_paths"]),
                "approval_path": approval_path,
                "approval_url": approval_url,
                "human_portal_origin": _resolve_public_approval_base_url(public_origin),
                "mcp_public_origin": _resolve_mcp_public_origin(),
                "target_environment": "PREVIEW_DESARROLLO",
                "approval_id": None,
                "expires_at_utc": exp_str,
                "handoff_id": doc.get("handoff_id"),
                "human_action_required": True,
                "auto_approved": False,
                "ready_to_materialize": False,
                "duplicate_prevented": False,
                "production_allowed": False,
                "production_touched": False,
            }
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def load_human_consent_request_for_review(
    consent_request_id: str,
    *,
    human_user: Mapping[str, Any] | None,
    session_id: str | None = None,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    identity_resolver: Any = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Load a scoped consent request for interactive human review and mint a session-bound challenge."""
    clean_sid = _assert_interactive_human_consent_actor(human_user, session_id=session_id)
    actor = _validate_authorized_actor_identity(human_user, identity_resolver=identity_resolver)
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    rroot = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))

    clean_id = _safe_id(consent_request_id)
    if not clean_id:
        raise GateAuthorizationError("CONSENT_REQUEST_ID_REQUIRED")
    path = _consent_requests_dir(qroot) / f"{clean_id}.json"
    doc = _read_json_safe(path)
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_CONSENT_REQUEST:
        raise GateAuthorizationError("CONSENT_REQUEST_NOT_FOUND")
    if doc.get("production_allowed") is True:
        raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")

    if (
        int(doc.get("requested_by_usuario_id") or 0) != actor["usuario_id"]
        or str(doc.get("requested_by_email") or "").strip().lower() != actor["email"]
    ):
        raise GateAuthorizationError("CONSENT_IMPERSONATION_FORBIDDEN")

    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    state = str(doc.get("status") or "").strip().upper()
    exp_dt = _parse_iso_utc_dt(doc.get("expires_at_utc"))
    if state == "PENDING_HUMAN_CONSENT" and (exp_dt is None or exp_dt <= now):
        raise GateAuthorizationError("CONSENT_EXPIRED")

    review_pkg: dict[str, Any] | None = None
    review_pkg_digest: str | None = None
    review_pkg_summary: dict[str, Any] | None = None
    if doc.get("gate_package") is not None or doc.get("package_digest") is not None:
        review_pkg, review_pkg_digest, review_pkg_summary = _validate_and_normalize_gate_package(
            doc.get("gate_package"),
            supplied_package_digest=doc.get("package_digest"),
            domain=str(doc.get("domain") or ""),
            authorized_operations=doc.get("authorized_operations") or (),
            allowed_paths=doc.get("allowed_paths") or (),
            source_sha256=doc.get("source_sha256") or {},
            base_head_sha=str(doc.get("base_head_sha") or ""),
            ttl_hours=int(doc.get("ttl_hours") or 24),
            verification_tests=doc.get("verification_tests") or (),
            actor=actor,
        )
    raw_review_pkg_exec = doc.get("package_execution_enabled", False)
    if type(raw_review_pkg_exec) is not bool:
        raise GateAuthorizationError("PACKAGE_EXECUTION_FLAG_INVALID")
    recomputed_review_scope = compute_authorization_scope_digest(
        domain=str(doc.get("domain") or ""),
        gate_id=str(doc.get("gate_id") or ""),
        objective=str(doc.get("objective") or ""),
        authorized_operations=doc.get("authorized_operations") or (),
        allowed_paths=doc.get("allowed_paths") or (),
        source_sha256=doc.get("source_sha256") or {},
        base_head_sha=str(doc.get("base_head_sha") or ""),
        ttl_hours=int(doc.get("ttl_hours") or 24),
        verification_tests=doc.get("verification_tests") or (),
        rollback_plan=doc.get("rollback_plan") or "",
        production_allowed=False,
        package_digest=review_pkg_digest,
        authorization_class=doc.get("authorization_class", "DEVELOPMENT_MUTATION"),
        administrative_scope=doc.get("administrative_scope"),
        sql_migration_scope=doc.get("sql_migration_scope"),
        enable_package_execution=raw_review_pkg_exec,
    )
    if recomputed_review_scope != str(doc.get("scope_digest") or "").strip().lower():
        raise GateAuthorizationError("CONSENT_SCOPE_MISMATCH")

    challenge_token: str | None = None
    live_scope_valid = True
    live_scope_error: str | None = None
    if state == "PENDING_HUMAN_CONSENT" or doc.get("authorization_class") in {
        ADMINISTRATIVE_AUTHORIZATION_CLASS, SQL_MIGRATION_AUTHORIZATION_CLASS,
    }:
        try:
            _validate_persisted_consent_scope(
                doc, current_user=human_user, state_root=qroot, repo_root=rroot,
                identity_resolver=identity_resolver,
            )
        except GateAuthorizationError as exc:
            live_scope_valid = False
            live_scope_error = str(exc)
    if state == "PENDING_HUMAN_CONSENT":
        challenge_token = issue_human_consent_challenge_token(
            consent_request_id=clean_id,
            scope_digest=str(doc.get("scope_digest") or ""),
            usuario_id=actor["usuario_id"],
            session_id=clean_sid,
            now_utc=now,
        )

    return {
        "consent_request_id": clean_id,
        "status": state,
        "gate_id": doc.get("gate_id"),
        "authorization_id": doc.get("authorization_id"),
        "authorization_class": doc.get("authorization_class", "DEVELOPMENT_MUTATION"),
        "administrative_scope": doc.get("administrative_scope"),
        "sql_migration_scope": doc.get("sql_migration_scope"),
        "domain": doc.get("domain"),
        "objective": doc.get("objective"),
        "authorized_operations": list(doc.get("authorized_operations") or []),
        "allowed_paths": list(doc.get("allowed_paths") or []),
        "source_sha256": dict(doc.get("source_sha256") or {}),
        "base_head_sha": doc.get("base_head_sha"),
        "ttl_hours": doc.get("ttl_hours"),
        "verification_tests": list(doc.get("verification_tests") or []),
        "rollback_plan": doc.get("rollback_plan"),
        "scope_digest": doc.get("scope_digest"),
        "gate_package": review_pkg,
        "package_digest": review_pkg_digest,
        "package_summary": review_pkg_summary,
        "has_gate_package": review_pkg_digest is not None,
        "package_execution_enabled": raw_review_pkg_exec,
        "handoff_id": doc.get("handoff_id"),
        "created_at_utc": doc.get("created_at_utc"),
        "expires_at_utc": doc.get("expires_at_utc"),
        "approval_id": doc.get("approval_id"),
        "approved_at_utc": doc.get("approved_at_utc"),
        "actor_email": actor["email"],
        "sql_usuario_id": actor["usuario_id"],
        "challenge_token": challenge_token,
        "live_scope_valid": live_scope_valid,
        "live_scope_error": live_scope_error,
        "target_branch": "Edarsahub_Desarrollo",
        "production_allowed": False,
        "production_touched": False,
    }


def record_human_consent_decision(
    consent_request_id: str,
    *,
    decision: str,
    human_user: Mapping[str, Any] | None,
    session_id: str | None = None,
    confirm_scope_digest: str,
    challenge_token: str,
    decision_note: str = "",
    confirm_package_digest: str | None = None,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    identity_resolver: Any = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Record an explicit interactive human approve/deny decision and issue verifiable attestations."""
    clean_decision = str(decision or "").strip().lower()
    if clean_decision not in {"approve", "deny"}:
        raise GateAuthorizationError("CONSENT_DECISION_INVALID")

    clean_sid = _assert_interactive_human_consent_actor(human_user, session_id=session_id)
    actor = _validate_authorized_actor_identity(human_user, identity_resolver=identity_resolver)
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    rroot = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
    clean_id = _safe_id(consent_request_id)
    if not clean_id:
        raise GateAuthorizationError("CONSENT_REQUEST_ID_REQUIRED")

    cdir = _consent_requests_dir(qroot)
    cdir.mkdir(parents=True, exist_ok=True)
    lock_path = cdir / ".consent_requests.lock"
    clean_note = str(decision_note or "").strip()[:300]
    _assert_no_auth_prompt_injection(clean_note, "decision_note")

    with open(lock_path, "a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            path = cdir / f"{clean_id}.json"
            doc = _read_json_safe(path)
            if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_CONSENT_REQUEST:
                raise GateAuthorizationError("CONSENT_REQUEST_NOT_FOUND")
            if doc.get("production_allowed") is True:
                raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")

            if (
                int(doc.get("requested_by_usuario_id") or 0) != actor["usuario_id"]
                or str(doc.get("requested_by_email") or "").strip().lower() != actor["email"]
            ):
                raise GateAuthorizationError("CONSENT_IMPERSONATION_FORBIDDEN")

            expected_digest = str(doc.get("scope_digest") or "").strip().lower()
            if str(confirm_scope_digest or "").strip().lower() != expected_digest:
                raise GateAuthorizationError("CONSENT_SCOPE_MISMATCH")

            now = now_utc or datetime.now(timezone.utc)
            if now.tzinfo is None:
                now = now.replace(tzinfo=timezone.utc)
            now_str = now.strftime("%Y-%m-%dT%H:%M:%SZ")

            verify_human_consent_challenge_token(
                challenge_token,
                expected_consent_request_id=clean_id,
                expected_scope_digest=expected_digest,
                expected_usuario_id=actor["usuario_id"],
                expected_session_id=clean_sid,
                now_utc=now,
            )

            state = str(doc.get("status") or "").strip().upper()
            if state == "DENIED":
                raise GateAuthorizationError("CONSENT_DENIED_BY_HUMAN")
            if state == "INVALIDATED_STALE_SCOPE":
                raise GateAuthorizationError("CONSENT_INVALIDATED_STALE_SCOPE")
            if state == "CONSUMED":
                raise GateAuthorizationError("CONSENT_ALREADY_CONSUMED")
            if state == "EXPIRED":
                raise GateAuthorizationError("CONSENT_EXPIRED")
            if state == "APPROVED":
                if clean_decision == "approve":
                    if doc.get("authorization_class") in {
                        ADMINISTRATIVE_AUTHORIZATION_CLASS, SQL_MIGRATION_AUTHORIZATION_CLASS,
                    }:
                        _validate_persisted_consent_scope(
                            doc, current_user=human_user, state_root=qroot, repo_root=rroot,
                            identity_resolver=identity_resolver,
                        )
                    exp_dt = _parse_iso_utc_dt(doc.get("expires_at_utc"))
                    if exp_dt is None or exp_dt <= now:
                        raise GateAuthorizationError("CONSENT_EXPIRED")
                    return {
                        "status": "APPROVED",
                        "consent_request_id": clean_id,
                        "approval_id": doc.get("approval_id"),
                        "gate_id": doc.get("gate_id"),
                        "authorization_id": doc.get("authorization_id"),
                        "domain": doc.get("domain"),
                        "scope_digest": expected_digest,
                        "approved_at_utc": doc.get("approved_at_utc"),
                        "expires_at_utc": doc.get("expires_at_utc"),
                        "duplicate_prevented": True,
                        "production_allowed": False,
                        "production_touched": False,
                    }
                raise GateAuthorizationError("CONSENT_REQUEST_ALREADY_DECIDED")
            if state != "PENDING_HUMAN_CONSENT":
                raise GateAuthorizationError("CONSENT_REQUEST_ALREADY_DECIDED")

            exp_dt = _parse_iso_utc_dt(doc.get("expires_at_utc"))
            if exp_dt is None or exp_dt <= now:
                doc["status"] = "EXPIRED"
                _atomic_write_json(path, doc)
                raise GateAuthorizationError("CONSENT_EXPIRED")

            trail = doc.get("audit_trail") if isinstance(doc.get("audit_trail"), list) else []
            if clean_decision == "deny":
                doc["status"] = "DENIED"
                doc["human_approved"] = False
                doc["denied_at_utc"] = now_str
                doc["denied_by_usuario_id"] = actor["usuario_id"]
                doc["denied_by_email"] = actor["email"]
                doc["decision_note"] = clean_note or "Rechazado por aprobador humano"
                trail.append({
                    "event": "HUMAN_DENIED",
                    "at_utc": now_str,
                    "actor_email": actor["email"],
                    "sql_usuario_id": actor["usuario_id"],
                })
                doc["audit_trail"] = trail[-50:]
                _atomic_write_json(path, doc)
                return {
                    "status": "DENIED",
                    "consent_request_id": clean_id,
                    "approval_id": None,
                    "gate_id": doc.get("gate_id"),
                    "authorization_id": doc.get("authorization_id"),
                    "domain": doc.get("domain"),
                    "scope_digest": expected_digest,
                    "denied_at_utc": now_str,
                    "duplicate_prevented": False,
                    "production_allowed": False,
                    "production_touched": False,
                }

            # Recheck the exact live scope and digest before creating either approval artifact.
            bound = _validate_persisted_consent_scope(
                doc, current_user=human_user, state_root=qroot, repo_root=rroot,
                identity_resolver=identity_resolver,
            )
            verified_pkg_digest = bound["package_digest"]
            if confirm_package_digest is not None:
                clean_conf_pkg = str(confirm_package_digest or "").strip().lower()
                if clean_conf_pkg != (verified_pkg_digest or ""):
                    raise GateAuthorizationError("PACKAGE_DIGEST_MISMATCH")

            approval_id = _safe_id(f"APPROVAL-{doc['gate_id'][:36]}-{expected_digest[:12].upper()}")
            if (_approvals_dir(qroot) / f"{approval_id}.json").exists():
                approval_id = _safe_id(
                    f"APPROVAL-{doc['gate_id'][:28]}-{expected_digest[:12].upper()}-{secrets.token_hex(3).upper()}"
                )
            consent_ttl_minutes = int(doc.get("consent_ttl_minutes") or 30)
            approval_doc = record_human_approval_artifact(
                approval_id=approval_id,
                usuario_id=actor["usuario_id"],
                email=actor["email"],
                gate_id=str(doc["gate_id"]),
                domain=str(doc["domain"]),
                scope_digest=expected_digest,
                ttl_hours=int(doc.get("ttl_hours") or 24),
                state_root=qroot,
                now_utc=now,
                package_digest=verified_pkg_digest,
            )
            attestation = issue_verifiable_consent_attestation(
                usuario_id=actor["usuario_id"],
                email=actor["email"],
                gate_id=str(doc["gate_id"]),
                domain=str(doc["domain"]),
                scope_digest=expected_digest,
                session_id=clean_sid,
                ttl_minutes=consent_ttl_minutes,
                now_utc=now,
                package_digest=verified_pkg_digest,
            )
            # Immediate fail-closed verification of both canonical consent artifacts
            verify_consent_attestation(
                attestation,
                expected_usuario_id=actor["usuario_id"],
                expected_email=actor["email"],
                expected_gate_id=str(doc["gate_id"]),
                expected_domain=str(doc["domain"]),
                expected_scope_digest=expected_digest,
                state_root=qroot,
                now_utc=now,
                expected_package_digest=verified_pkg_digest,
            )
            verify_consent_attestation(
                {"channel": "CANONICAL_APPROVAL_RECORD", "approval_id": approval_id},
                expected_usuario_id=actor["usuario_id"],
                expected_email=actor["email"],
                expected_gate_id=str(doc["gate_id"]),
                expected_domain=str(doc["domain"]),
                expected_scope_digest=expected_digest,
                state_root=qroot,
                now_utc=now,
                expected_package_digest=verified_pkg_digest,
            )

            doc["status"] = "APPROVED"
            doc["human_approved"] = True
            doc["approved_at_utc"] = now_str
            doc["approved_by_usuario_id"] = actor["usuario_id"]
            doc["approved_by_email"] = actor["email"]
            doc["approved_session_id_hash"] = hashlib.sha256(clean_sid.encode("utf-8")).hexdigest()
            doc["approval_id"] = approval_id
            doc["consent_attestation"] = attestation
            doc["attestation_expires_at_utc"] = attestation.get("expires_at_utc")
            doc["expires_at_utc"] = attestation.get("expires_at_utc") or doc["expires_at_utc"]
            doc["decision_note"] = clean_note or "Aprobado mediante sesion humana verificada EDARSAHUB"
            approved_event: dict[str, Any] = {
                "event": "HUMAN_APPROVED",
                "at_utc": now_str,
                "actor_email": actor["email"],
                "sql_usuario_id": actor["usuario_id"],
                "approval_id": approval_id,
                "scope_digest": expected_digest,
            }
            if verified_pkg_digest:
                approved_event["package_digest"] = verified_pkg_digest
            trail.append(approved_event)
            doc["audit_trail"] = trail[-50:]
            _atomic_write_json(path, doc)

            decision_out = {
                "status": "APPROVED",
                "consent_request_id": clean_id,
                "approval_id": approval_id,
                "approval_artifact_path": approval_doc.get("approval_path"),
                "gate_id": doc.get("gate_id"),
                "authorization_id": doc.get("authorization_id"),
                "domain": doc.get("domain"),
                "scope_digest": expected_digest,
                "approved_at_utc": now_str,
                "expires_at_utc": doc.get("expires_at_utc"),
                "consent_channel": "OAUTH_VERIFIED_CONSENT_TOKEN+CANONICAL_APPROVAL_RECORD",
                "duplicate_prevented": False,
                "production_allowed": False,
                "production_touched": False,
            }
            if verified_pkg_digest:
                decision_out["package_digest"] = verified_pkg_digest
            return decision_out
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def inspect_human_consent_request(
    consent_request_id_or_gate: str,
    *,
    current_user: Mapping[str, Any] | None,
    domain: str | None = None,
    state_root: Path | None = None,
    identity_resolver: Any = None,
    public_origin: str | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Read-only status inspection of a scoped human consent request (fail-closed on impersonation)."""
    actor = _validate_authorized_actor_identity(current_user, identity_resolver=identity_resolver)
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    cdir = _consent_requests_dir(qroot)
    token = str(consent_request_id_or_gate or "").strip()
    clean_dom = str(domain or "").strip().upper()

    doc: dict[str, Any] | None = None
    if cdir.is_dir() and token:
        direct = cdir / f"{_safe_id(token)}.json"
        if direct.is_file():
            cand = _read_json_safe(direct)
            if isinstance(cand, dict) and cand.get("schema") == SCHEMA_CONSENT_REQUEST:
                doc = cand
        if doc is None:
            matches: list[dict[str, Any]] = []
            for p in sorted(cdir.glob("*.json")):
                cand = _read_json_safe(p)
                if not isinstance(cand, dict) or cand.get("schema") != SCHEMA_CONSENT_REQUEST:
                    continue
                if _safe_id(str(cand.get("gate_id") or "")) == _safe_id(token):
                    if clean_dom and str(cand.get("domain") or "").strip().upper() != clean_dom:
                        continue
                    matches.append(cand)
            if matches:
                matches.sort(key=lambda item: str(item.get("created_at_utc") or ""), reverse=True)
                doc = matches[0]

    if doc is None:
        return {
            "found": False,
            "status": "NOT_FOUND",
            "ready_to_materialize": False,
            "human_action_required": True,
            "auto_approved": False,
            "production_allowed": False,
            "production_touched": False,
        }

    if (
        int(doc.get("requested_by_usuario_id") or 0) != actor["usuario_id"]
        or str(doc.get("requested_by_email") or "").strip().lower() != actor["email"]
    ):
        raise GateAuthorizationError("CONSENT_IMPERSONATION_FORBIDDEN")

    if clean_dom and str(doc.get("domain") or "").strip().upper() != clean_dom:
        raise GateAuthorizationError("CONSENT_DOMAIN_MISMATCH")

    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    state = str(doc.get("status") or "").strip().upper()
    exp_dt = _parse_iso_utc_dt(doc.get("expires_at_utc"))
    expired = exp_dt is None or exp_dt <= now
    if state in {"PENDING_HUMAN_CONSENT", "APPROVED"} and expired:
        state = "EXPIRED"

    cid = str(doc.get("consent_request_id") or "")
    approval_path, approval_url = _build_approval_urls(cid, public_origin=public_origin)
    ready = state == "APPROVED" and not expired and doc.get("human_approved") is True
    return {
        "found": True,
        "status": state,
        "consent_request_id": cid,
        "gate_id": doc.get("gate_id"),
        "authorization_id": doc.get("authorization_id"),
        "authorization_class": doc.get("authorization_class", "DEVELOPMENT_MUTATION"),
        "administrative_scope": doc.get("administrative_scope"),
        "sql_migration_scope": doc.get("sql_migration_scope"),
        "domain": doc.get("domain"),
        "objective": doc.get("objective"),
        "authorized_operations": list(doc.get("authorized_operations") or []),
        "source_sha256": dict(doc.get("source_sha256") or {}),
        "base_head_sha": doc.get("base_head_sha"),
        "ttl_hours": doc.get("ttl_hours"),
        "verification_tests": list(doc.get("verification_tests") or []),
        "rollback_plan": doc.get("rollback_plan"),
        "scope_digest": doc.get("scope_digest"),
        "package_digest": doc.get("package_digest"),
        "has_gate_package": bool(doc.get("package_digest")),
        "package_summary": doc.get("package_summary"),
        "package_execution_enabled": bool(doc.get("package_execution_enabled", False)),
        "gate_package": doc.get("gate_package"),
        "allowed_paths": list(doc.get("allowed_paths") or []),
        "approval_path": approval_path,
        "approval_url": approval_url,
        "human_portal_origin": _resolve_public_approval_base_url(public_origin),
        "mcp_public_origin": _resolve_mcp_public_origin(),
        "target_environment": "PREVIEW_DESARROLLO",
        "approval_id": doc.get("approval_id") if state in {"APPROVED", "CONSUMED"} else None,
        "handoff_id": doc.get("handoff_id"),
        "created_at_utc": doc.get("created_at_utc"),
        "approved_at_utc": doc.get("approved_at_utc"),
        "expires_at_utc": doc.get("expires_at_utc"),
        "consumed_at_utc": doc.get("consumed_at_utc"),
        "expired": expired,
        "human_action_required": state == "PENDING_HUMAN_CONSENT",
        "auto_approved": False,
        "ready_to_materialize": ready,
        "consent_channel": "OAUTH_VERIFIED_CONSENT_TOKEN+CANONICAL_APPROVAL_RECORD" if ready else None,
        "production_allowed": False,
        "production_touched": False,
    }




def invalidate_stale_consent_request(
    consent_request_id: str,
    *,
    current_user: Mapping[str, Any] | None,
    domain: str | None = None,
    reason: str = "BASE_HEAD_OR_SHA_DIVERGED",
    state_root: Path | None = None,
    repo_root: Path | None = None,
    identity_resolver: Any = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Canonically invalidate a PENDING/APPROVED consent request ONLY when live HEAD or SHA-256 diverged.

    If live HEAD, file SHA-256, and TTL remain valid, preserves the existing consent request
    (status=STILL_VALID, invalidated=False) so it can be reused without duplication.
    Never auto-approves.
    """
    actor = _validate_authorized_actor_identity(current_user, identity_resolver=identity_resolver)
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    rroot = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
    clean_id = _safe_id(consent_request_id)
    if not clean_id:
        raise GateAuthorizationError("CONSENT_REQUEST_ID_REQUIRED")

    cdir = _consent_requests_dir(qroot)
    cdir.mkdir(parents=True, exist_ok=True)
    lock_path = cdir / ".consent_requests.lock"
    with open(lock_path, "a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            path = cdir / f"{clean_id}.json"
            doc = _read_json_safe(path)
            if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_CONSENT_REQUEST:
                raise GateAuthorizationError("CONSENT_REQUEST_NOT_FOUND")
            if doc.get("production_allowed") is True:
                raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")
            if (
                int(doc.get("requested_by_usuario_id") or 0) != actor["usuario_id"]
                or str(doc.get("requested_by_email") or "").strip().lower() != actor["email"]
            ):
                raise GateAuthorizationError("CONSENT_IMPERSONATION_FORBIDDEN")
            clean_dom = str(domain or "").strip().upper()
            if clean_dom and str(doc.get("domain") or "").strip().upper() != clean_dom:
                raise GateAuthorizationError("CONSENT_DOMAIN_MISMATCH")

            now = now_utc or datetime.now(timezone.utc)
            if now.tzinfo is None:
                now = now.replace(tzinfo=timezone.utc)
            now_str = now.strftime("%Y-%m-%dT%H:%M:%SZ")
            state = str(doc.get("status") or "").strip().upper()
            live_head = ""
            if (rroot / ".git").exists():
                proc = subprocess.run(
                    ["git", "-C", str(rroot), "rev-parse", "HEAD"],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=10,
                )
                if proc.returncode == 0:
                    live_head = proc.stdout.strip().lower()

            if state == "INVALIDATED_STALE_SCOPE":
                return {
                    "status": "INVALIDATED_STALE_SCOPE",
                    "invalidated": True,
                    "duplicate_prevented": True,
                    "consent_request_id": clean_id,
                    "gate_id": doc.get("gate_id"),
                    "authorization_id": doc.get("authorization_id"),
                    "domain": doc.get("domain"),
                    "scope_digest": doc.get("scope_digest"),
                    "base_head_sha": doc.get("base_head_sha"),
                    "live_head_sha": live_head or None,
                    "invalidated_reason": doc.get("invalidated_reason"),
                    "production_allowed": False,
                    "production_touched": False,
                }
            if state not in {"PENDING_HUMAN_CONSENT", "APPROVED"}:
                return {
                    "status": state,
                    "invalidated": False,
                    "consent_request_id": clean_id,
                    "gate_id": doc.get("gate_id"),
                    "authorization_id": doc.get("authorization_id"),
                    "domain": doc.get("domain"),
                    "scope_digest": doc.get("scope_digest"),
                    "live_head_sha": live_head or None,
                    "production_allowed": False,
                    "production_touched": False,
                }

            stale_reason: str | None = None
            exp_dt = _parse_iso_utc_dt(doc.get("expires_at_utc"))
            if exp_dt is None or exp_dt <= now:
                stale_reason = "CONSENT_EXPIRED"
            else:
                try:
                    _validate_persisted_consent_scope(
                        doc, current_user=current_user, state_root=qroot, repo_root=rroot,
                        identity_resolver=identity_resolver,
                    )
                except GateAuthorizationError as exc:
                    stale_reason = str(exc)

            if stale_reason is None:
                approval_path, approval_url = _build_approval_urls(clean_id)
                return {
                    "status": "STILL_VALID",
                    "invalidated": False,
                    "consent_request_id": clean_id,
                    "gate_id": doc.get("gate_id"),
                    "authorization_id": doc.get("authorization_id"),
                    "domain": doc.get("domain"),
                    "scope_digest": doc.get("scope_digest"),
                    "base_head_sha": doc.get("base_head_sha"),
                    "live_head_sha": live_head or None,
                    "approval_path": approval_path,
                    "approval_url": approval_url,
                    "human_portal_origin": _resolve_public_approval_base_url(),
                    "mcp_public_origin": _resolve_mcp_public_origin(),
                    "target_environment": "PREVIEW_DESARROLLO",
                    "human_action_required": state == "PENDING_HUMAN_CONSENT",
                    "auto_approved": False,
                    "production_allowed": False,
                    "production_touched": False,
                }

            clean_reason = str(reason or stale_reason).strip()[:200] or stale_reason
            doc["status"] = "INVALIDATED_STALE_SCOPE"
            doc["human_approved"] = False
            doc["invalidated_at_utc"] = now_str
            doc["invalidated_by_email"] = actor["email"]
            doc["invalidated_reason"] = f"{clean_reason}:{stale_reason}"
            doc["live_head_at_invalidation"] = live_head or None
            trail = doc.get("audit_trail") if isinstance(doc.get("audit_trail"), list) else []
            trail.append({
                "event": "INVALIDATED_STALE_SCOPE",
                "at_utc": now_str,
                "actor_email": actor["email"],
                "sql_usuario_id": actor["usuario_id"],
                "stale_reason": stale_reason,
                "live_head_sha": live_head or None,
            })
            doc["audit_trail"] = trail[-50:]
            _atomic_write_json(path, doc)
            return {
                "status": "INVALIDATED_STALE_SCOPE",
                "invalidated": True,
                "duplicate_prevented": False,
                "consent_request_id": clean_id,
                "gate_id": doc.get("gate_id"),
                "authorization_id": doc.get("authorization_id"),
                "domain": doc.get("domain"),
                "scope_digest": doc.get("scope_digest"),
                "base_head_sha": doc.get("base_head_sha"),
                "live_head_sha": live_head or None,
                "invalidated_reason": doc["invalidated_reason"],
                "human_action_required": True,
                "auto_approved": False,
                "production_allowed": False,
                "production_touched": False,
            }
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def list_domain_consent_requests_summary(
    *,
    domain: str,
    state_root: Path | None = None,
    now_utc: datetime | None = None,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Read-only safe summary of recent consent requests for one domain (used by get_go_context)."""
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    cdir = _consent_requests_dir(qroot)
    dom_upper = str(domain or "").strip().upper()
    if not dom_upper or not cdir.is_dir():
        return []
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    items: list[dict[str, Any]] = []
    for p in sorted(cdir.glob("*.json")):
        cand = _read_json_safe(p)
        if not isinstance(cand, dict) or cand.get("schema") != SCHEMA_CONSENT_REQUEST:
            continue
        if str(cand.get("domain") or "").strip().upper() != dom_upper:
            continue
        state = str(cand.get("status") or "").strip().upper()
        exp_dt = _parse_iso_utc_dt(cand.get("expires_at_utc"))
        if state in {"PENDING_HUMAN_CONSENT", "APPROVED"} and (exp_dt is None or exp_dt <= now):
            state = "EXPIRED"
        cid = str(cand.get("consent_request_id") or "")
        approval_path, _ = _build_approval_urls(cid)
        items.append({
            "consent_request_id": cid,
            "gate_id": cand.get("gate_id"),
            "authorization_id": cand.get("authorization_id"),
            "status": state,
            "scope_digest": cand.get("scope_digest"),
            "approval_path": approval_path,
            "handoff_id": cand.get("handoff_id"),
            "created_at_utc": cand.get("created_at_utc"),
            "expires_at_utc": cand.get("expires_at_utc"),
            "ready_to_materialize": state == "APPROVED",
            "production_touched": False,
        })
    items.sort(key=lambda item: str(item.get("created_at_utc") or ""), reverse=True)
    return items[: max(1, min(int(limit), 50))]


def _validate_authorized_actor_identity(
    current_user: Mapping[str, Any] | None,
    *,
    identity_resolver: Any = None,
) -> dict[str, Any]:
    """Validate canonical authenticated human/service actor without wildcard or synthetic fallback."""
    if not isinstance(current_user, Mapping):
        raise GateAuthorizationError("AUTHORIZATION_ACTOR_IDENTITY_REQUIRED")
    if current_user.get("active") is False:
        raise GateAuthorizationError("AUTHORIZATION_ACTOR_INACTIVE")
    if current_user.get("self_granted") is True or str(current_user.get("source") or "").lower() in {"universal-worker", "worker-self"}:
        raise GateAuthorizationError("SELF_PRIVILEGE_ESCALATION_FORBIDDEN")

    email = str(current_user.get("email") or "").strip().lower()
    if not email or "@" not in email or email in _AUTH_SYNTHETIC_EMAILS:
        raise GateAuthorizationError("AUTHORIZATION_ACTOR_IDENTITY_UNVERIFIABLE")

    raw_perms = current_user.get("permissions") or current_user.get("permisos") or ()
    perms_list = [str(p).strip() for p in raw_perms if str(p).strip()] if isinstance(raw_perms, (list, tuple, set, frozenset)) else []
    if "*" in perms_list:
        raise GateAuthorizationError("AUTHORIZATION_WILDCARD_PERMISSION_FORBIDDEN")

    if identity_resolver is not None:
        resolved = identity_resolver(email)
        if not isinstance(resolved, Mapping) or resolved.get("active") is False:
            raise GateAuthorizationError("AUTHORIZATION_SQL_IDENTITY_UNVERIFIABLE")
        actor = dict(resolved)
    else:
        sql_uid = current_user.get("usuario_id") or current_user.get("_sql_usuario_id") or current_user.get("UsuarioID")
        if sql_uid is None:
            # Resolve canonically from SQL RBAC when caller dict only carries email
            try:
                from tools.mirror_sync import worker_cross_domain_handoff as _hm
                actor = _hm._resolve_canonical_sql_service_identity(email)
            except Exception as exc:
                raise GateAuthorizationError(f"AUTHORIZATION_SQL_IDENTITY_UNVERIFIABLE:{type(exc).__name__}") from exc
        else:
            actor = dict(current_user)

    raw_uid = actor.get("usuario_id") or actor.get("_sql_usuario_id") or actor.get("UsuarioID")
    if isinstance(raw_uid, bool):
        raise GateAuthorizationError("AUTHORIZATION_SQL_USER_INVALID")
    try:
        usuario_id = int(raw_uid)
    except (TypeError, ValueError):
        raise GateAuthorizationError("AUTHORIZATION_SQL_USER_INVALID") from None
    if usuario_id <= 0:
        raise GateAuthorizationError("AUTHORIZATION_SQL_USER_INVALID")

    eff_perms = [
        str(p).strip()
        for p in (actor.get("permissions") or actor.get("permisos") or ())
        if str(p).strip()
    ]
    if "*" in eff_perms:
        raise GateAuthorizationError("AUTHORIZATION_WILDCARD_PERMISSION_FORBIDDEN")
    eff_scopes = [
        str(s).strip()
        for s in (actor.get("scopes") or ())
        if str(s).strip()
    ]
    if not eff_scopes:
        eff_scopes = [p for p in eff_perms if p.startswith("worker:")]

    perms_lower = {p.lower() for p in eff_perms}
    scopes_lower = {s.lower() for s in eff_scopes}
    role_text = str(actor.get("role_code") or actor.get("role") or "").strip().upper()
    if "rbac_admin" not in perms_lower:
        raise GateAuthorizationError("AUTHORIZATION_RBAC_ADMIN_REQUIRED")
    if "worker:submit" not in scopes_lower and "worker:submit" not in perms_lower:
        raise GateAuthorizationError("AUTHORIZATION_WORKER_SUBMIT_SCOPE_REQUIRED")

    return {
        "usuario_id": usuario_id,
        "id": str(actor.get("id") or usuario_id),
        "email": str(actor.get("email") or email).strip().lower(),
        "role": str(actor.get("role") or role_text).strip(),
        "role_code": str(actor.get("role_code") or role_text).strip().upper(),
        "auth_source": str(actor.get("auth_source") or "SQL_CANONICAL_RBAC"),
        "effective_permissions": sorted(set(eff_perms)),
        "effective_scopes": sorted(set(eff_scopes)),
    }


def _validate_gate_paths_and_hashes(
    *,
    domain: str,
    allowed_paths: list[str] | tuple[str, ...],
    source_sha256: Mapping[str, str],
    verification_tests: list[str] | tuple[str, ...],
    base_head_sha: str,
    repo_root: Path,
) -> tuple[list[str], dict[str, str], list[str], str]:
    """Validate exact paths (no global root expansion), existing file SHA-256, tests, and live HEAD."""
    from modules.worker_ingress import semantic_capabilities as sem_caps

    if not isinstance(allowed_paths, (list, tuple)) or not allowed_paths:
        raise GateAuthorizationError("AUTHORIZATION_EXACT_PATHS_REQUIRED")
    if len(allowed_paths) > 30:
        raise GateAuthorizationError("AUTHORIZATION_TOO_MANY_PATHS")

    clean_paths: list[str] = []
    for raw_p in allowed_paths:
        p = str(raw_p or "").strip().lstrip("./")
        if not p or "*" in p or p.endswith("/"):
            raise GateAuthorizationError(f"AUTHORIZATION_PATH_NOT_EXACT:{raw_p}")
        try:
            sem_caps._dev_validate_path(p, context=domain)
        except Exception as exc:
            raise GateAuthorizationError(f"AUTHORIZATION_PATH_FORBIDDEN:{p}") from exc
        if p not in clean_paths:
            clean_paths.append(p)
    clean_paths.sort()

    if not isinstance(verification_tests, (list, tuple)) or not verification_tests:
        raise GateAuthorizationError("AUTHORIZATION_VERIFICATION_TESTS_REQUIRED")
    clean_tests: list[str] = []
    for raw_t in verification_tests:
        t = str(raw_t or "").strip().lstrip("./")
        if not t or not t.endswith(".py"):
            raise GateAuthorizationError(f"AUTHORIZATION_TEST_PATH_INVALID:{raw_t}")
        try:
            sem_caps._dev_validate_verification_test_path(t, context=domain)
        except Exception as exc:
            raise GateAuthorizationError(f"AUTHORIZATION_TEST_PATH_FORBIDDEN:{t}") from exc
        if t not in clean_tests:
            clean_tests.append(t)
    clean_tests.sort()

    clean_head = str(base_head_sha or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{40}", clean_head):
        raise GateAuthorizationError("AUTHORIZATION_BASE_HEAD_INVALID")
    if (repo_root / ".git").exists():
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=False, timeout=10,
        )
        live_head = proc.stdout.strip().lower() if proc.returncode == 0 else ""
        if not re.fullmatch(r"[0-9a-f]{40}", live_head):
            raise GateAuthorizationError("AUTHORIZATION_HEAD_UNVERIFIABLE")
        if live_head != clean_head:
            ancestor = subprocess.run(
                ["git", "-C", str(repo_root), "merge-base", "--is-ancestor", clean_head, live_head],
                capture_output=True, text=True, check=False, timeout=10,
            )
            if ancestor.returncode != 0:
                raise GateAuthorizationError(f"AUTHORIZATION_HEAD_DIVERGED:{clean_head}!={live_head}")
            unchanged_scope = subprocess.run(
                ["git", "-C", str(repo_root), "diff", "--quiet", clean_head, live_head, "--", *clean_paths],
                capture_output=True, text=True, check=False, timeout=10,
            )
            if unchanged_scope.returncode != 0:
                raise GateAuthorizationError("AUTHORIZATION_SCOPE_CHANGED_SINCE_APPROVAL")

    supplied_sha = {
        str(k).strip().lstrip("./"): str(v).strip().lower()
        for k, v in (source_sha256.items() if isinstance(source_sha256, Mapping) else ())
    }
    def _git_head_blob_bytes(rel_path: str) -> tuple[bool, bytes | None]:
        if not (repo_root / ".git").exists():
            return False, None
        chk = subprocess.run(
            ["git", "-C", str(repo_root), "cat-file", "-e", f"HEAD:{rel_path}"],
            capture_output=True, check=False, timeout=10,
        )
        if chk.returncode != 0:
            return False, None
        blob = subprocess.run(
            ["git", "-C", str(repo_root), "cat-file", "blob", f"HEAD:{rel_path}"],
            capture_output=True, check=False, timeout=10,
        )
        if blob.returncode != 0:
            return False, None
        return True, blob.stdout

    verified_sha: dict[str, str] = {}
    for rel in clean_paths:
        target = repo_root / rel
        in_head, head_bytes = _git_head_blob_bytes(rel)
        if target.is_file():
            actual = hashlib.sha256(target.read_bytes()).hexdigest()
            exp = supplied_sha.get(rel)
            if not exp or not re.fullmatch(r"[0-9a-f]{64}", exp):
                if (repo_root / ".git").exists() and not in_head:
                    # Untracked local draft file in shared checkout while absent in HEAD -> new file relative to HEAD
                    continue
                raise GateAuthorizationError(f"AUTHORIZATION_SOURCE_SHA256_REQUIRED:{rel}")
            if exp != actual:
                if in_head and head_bytes is not None and hashlib.sha256(head_bytes).hexdigest() == exp:
                    verified_sha[rel] = exp
                    continue
                raise GateAuthorizationError(f"AUTHORIZATION_SOURCE_SHA256_STALE:{rel}")
            verified_sha[rel] = actual
        elif in_head and head_bytes is not None:
            actual_head = hashlib.sha256(head_bytes).hexdigest()
            exp = supplied_sha.get(rel)
            if not exp or not re.fullmatch(r"[0-9a-f]{64}", exp):
                raise GateAuthorizationError(f"AUTHORIZATION_SOURCE_SHA256_REQUIRED:{rel}")
            if exp != actual_head:
                raise GateAuthorizationError(f"AUTHORIZATION_SOURCE_SHA256_STALE:{rel}")
            verified_sha[rel] = actual_head
        else:
            if rel in supplied_sha and supplied_sha[rel]:
                raise GateAuthorizationError(f"AUTHORIZATION_NEW_FILE_SHA256_UNEXPECTED:{rel}")

    return clean_paths, verified_sha, clean_tests, clean_head


def preflight_gate_authorization_lifecycle(
    request: Mapping[str, Any],
    *,
    current_user: Mapping[str, Any] | None,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    identity_resolver: Any = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """READ_ONLY fail-closed preflight for autonomous Gate authorization materialization/revocation."""
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    rroot = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
    _assert_no_auth_prompt_injection(request, "authorization_request")

    if request.get("production_allowed") is True:
        raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")

    domain = str(request.get("bounded_context") or request.get("domain") or "").strip().upper()
    if not domain or domain == "*" or "PRODUCTION" in domain or "PRODUCCION" in domain:
        raise GateAuthorizationError("AUTHORIZATION_DOMAIN_INVALID")

    constraints = request.get("constraints") if isinstance(request.get("constraints"), Mapping) else request
    if constraints.get("production_allowed") is True:
        raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")

    action = str(constraints.get("action") or "PREFLIGHT").strip().upper()
    if action not in {"PREFLIGHT", "INSPECT", "REQUEST_CONSENT", "CONSENT_STATUS", "INVALIDATE_STALE", "MATERIALIZE", "REVOKE", "ADVANCE_PACKAGE"}:
        raise GateAuthorizationError(f"AUTHORIZATION_ACTION_UNSUPPORTED:{action}")

    if action == "ADVANCE_PACKAGE":
        _validate_authorized_actor_identity(current_user, identity_resolver=identity_resolver)
        auth_lookup = str(constraints.get("authorization_id") or constraints.get("gate_id") or "").strip()
        if not auth_lookup:
            raise GateAuthorizationError("GATE_AUTHORIZATION_ID_REQUIRED")
        plan = advance_signed_gate_package(
            auth_lookup,
            domain=domain,
            repo_root=rroot,
            state_root=qroot,
            publish_enabled=False,
            identity_resolver=identity_resolver,
            now_utc=now_utc,
        )
        if plan.get("action") == "STOP":
            raise GateAuthorizationError(str(plan.get("reason") or "PACKAGE_ADVANCE_DENIED"))
        return {
            "schema": SCHEMA_AUTH_LIFECYCLE_PREFLIGHT,
            "ok": True,
            "status": str(plan.get("status") or plan.get("action") or "PREFLIGHT_READY"),
            "action": "ADVANCE_PACKAGE",
            "gate_id": plan.get("gate_id") or _safe_id(auth_lookup),
            "authorization_id": plan.get("authorization_id"),
            "scope_digest": plan.get("scope_digest"),
            "package_digest": plan.get("package_digest"),
            "package_execution_enabled": plan.get("package_execution_enabled"),
            "next_gate_id": plan.get("next_gate_id"),
            "job_id": plan.get("job_id"),
            "published": False,
            "all_gates_certified": bool(plan.get("all_gates_certified", False)),
            "verified_commit_order": list(plan.get("verified_commit_order") or []),
            "duplicate_detected": bool(plan.get("duplicate_prevented", False)),
            "production_allowed": False,
            "production_touched": False,
        }

    if action == "INVALIDATE_STALE":
        cid_in = str(constraints.get("consent_request_id") or "").strip()
        if not cid_in:
            raise GateAuthorizationError("CONSENT_REQUEST_ID_REQUIRED")
        info = inspect_human_consent_request(
            cid_in,
            current_user=current_user,
            domain=domain,
            state_root=qroot,
            identity_resolver=identity_resolver,
            now_utc=now_utc,
        )
        if not info.get("found"):
            raise GateAuthorizationError("CONSENT_REQUEST_NOT_FOUND")
        return {
            "schema": SCHEMA_AUTH_LIFECYCLE_PREFLIGHT,
            "ok": True,
            "action": "INVALIDATE_STALE",
            **info,
        }

    if action == "REQUEST_CONSENT":
        return preflight_consent_request(
            request,
            current_user=current_user,
            state_root=qroot,
            repo_root=rroot,
            identity_resolver=identity_resolver,
            now_utc=now_utc,
        )

    if action == "CONSENT_STATUS":
        lookup_id = str(constraints.get("consent_request_id") or constraints.get("gate_id") or "").strip()
        if not lookup_id:
            raise GateAuthorizationError("CONSENT_REQUEST_ID_REQUIRED")
        status_info = inspect_human_consent_request(
            lookup_id,
            current_user=current_user,
            domain=domain,
            state_root=qroot,
            identity_resolver=identity_resolver,
            now_utc=now_utc,
        )
        return {
            "schema": SCHEMA_AUTH_LIFECYCLE_PREFLIGHT,
            "ok": True,
            "action": "CONSENT_STATUS",
            **status_info,
        }

    gate_id = _safe_id(str(constraints.get("gate_id") or ""))
    auth_id_lookup = str(constraints.get("authorization_id") or "").strip()
    if not gate_id and action in {"INSPECT", "REVOKE"} and auth_id_lookup:
        inspected = inspect_gate_authorization(auth_id_lookup, state_root=qroot, now_utc=now_utc)
        if inspected.get("found") and inspected.get("gate_id"):
            gate_id = _safe_id(str(inspected.get("gate_id") or ""))
        elif action == "INSPECT":
            gate_id = _safe_id(auth_id_lookup)
    if not gate_id:
        raise GateAuthorizationError("GATE_AUTHORIZATION_ID_REQUIRED")

    actor = _validate_authorized_actor_identity(current_user, identity_resolver=identity_resolver)

    if action == "INSPECT":
        return {
            "schema": SCHEMA_AUTH_LIFECYCLE_PREFLIGHT,
            "ok": True,
            "status": "PREFLIGHT_READY",
            "action": "INSPECT",
            "gate_id": gate_id,
            "domain": domain,
            "actor_email": actor["email"],
            "sql_usuario_id": actor["usuario_id"],
            "production_allowed": False,
            "production_touched": False,
        }

    if action == "REVOKE":
        existing = _read_json_safe(_authorization_dir(qroot) / f"{gate_id}.json")
        if (not isinstance(existing, dict) or existing.get("schema") != SCHEMA_GATE_AUTHORIZATION) and auth_id_lookup:
            inspected = inspect_gate_authorization(auth_id_lookup, state_root=qroot, now_utc=now_utc)
            if inspected.get("found") and inspected.get("authorization_path"):
                existing = _read_json_safe(Path(inspected["authorization_path"]))
        if not isinstance(existing, dict) or existing.get("schema") != SCHEMA_GATE_AUTHORIZATION:
            raise GateAuthorizationError("GATE_AUTHORIZATION_NOT_FOUND")
        existing_domains = {
            str(d).strip().upper()
            for d in ((existing.get("scope") or {}).get("domains") or ())
            if str(d).strip()
        }
        if domain not in existing_domains:
            raise GateAuthorizationError("AUTHORIZATION_DOMAIN_MISMATCH")
        return {
            "schema": SCHEMA_AUTH_LIFECYCLE_PREFLIGHT,
            "ok": True,
            "status": "PREFLIGHT_READY",
            "action": "REVOKE",
            "gate_id": gate_id,
            "authorization_id": existing.get("authorization_id"),
            "domain": domain,
            "already_revoked": bool(existing.get("revoked", False)),
            "production_allowed": False,
            "production_touched": False,
        }

    # Recover only an ID-only request; never merge caller-supplied scope with
    # persisted scope. Full requests retain the existing strict validation.
    if action in {"PREFLIGHT", "MATERIALIZE"} and constraints.get("consent_request_id") and set(constraints) <= {"action", "gate_id", "consent_request_id", "authorization_id", "handoff_id"}:
        cid = _safe_id(str(constraints["consent_request_id"]))
        doc = _read_json_safe(_consent_requests_dir(qroot) / f"{cid}.json")
        if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_CONSENT_REQUEST:
            raise GateAuthorizationError("CONSENT_REQUEST_NOT_FOUND")
        if doc.get("production_allowed") is not False:
            raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")
        if int(doc.get("requested_by_usuario_id") or 0) != actor["usuario_id"] or str(doc.get("requested_by_email") or "").strip().lower() != actor["email"]:
            raise GateAuthorizationError("CONSENT_IMPERSONATION_FORBIDDEN")
        if doc.get("domain") != domain:
            raise GateAuthorizationError("CONSENT_DOMAIN_MISMATCH")
        if doc.get("gate_id") != gate_id:
            raise GateAuthorizationError("CONSENT_GATE_MISMATCH")
        if "authorization_id" in constraints:
            supplied_auth_id = str(constraints.get("authorization_id") or "").strip()
            if not supplied_auth_id or supplied_auth_id != str(doc.get("authorization_id") or "").strip():
                raise GateAuthorizationError("CONSENT_AUTHORIZATION_ID_MISMATCH")
        if "handoff_id" in constraints:
            supplied_handoff_id = str(constraints.get("handoff_id") or "").strip()
            stored_handoff_id = str(doc.get("handoff_id") or "").strip()
            if not supplied_handoff_id or not stored_handoff_id or supplied_handoff_id != stored_handoff_id:
                raise GateAuthorizationError("CONSENT_HANDOFF_ID_MISMATCH")
        # The original digest and both attestations are still verified below.
        recovered_fields = {key: doc.get(key) for key in (
            "authorization_id", "authorized_operations", "allowed_paths",
            "source_sha256", "base_head_sha", "ttl_hours",
            "verification_tests", "rollback_plan", "authorization_class",
            "administrative_scope", "sql_migration_scope", "handoff_id",
        )}
        if recovered_fields.get("authorization_class") is None:
            recovered_fields.pop("authorization_class", None)
        if "gate_package" in doc or "package_digest" in doc:
            recovered_fields["gate_package"] = doc.get("gate_package")
            recovered_fields["package_digest"] = doc.get("package_digest")
            recovered_fields["enable_package_execution"] = bool(doc.get("package_execution_enabled", False))
        constraints = {**constraints, **recovered_fields}
        request = {**request, "objective": doc.get("objective"), "constraints": constraints}
        _assert_no_auth_prompt_injection(request, "authorization_request")

    # Creation, review, approval and materialization share one exact scope validator.
    bound = _validate_consent_bound_scope(
        request, current_user=current_user, repo_root=rroot, state_root=qroot,
        identity_resolver=identity_resolver,
    )
    objective = bound["objective"]
    auth_id = bound["authorization_id"]
    clean_ops = bound["authorized_operations"]
    clean_paths = bound["allowed_paths"]
    verified_sha = bound["source_sha256"]
    clean_head = bound["base_head_sha"]
    ttl_hours = bound["ttl_hours"]
    clean_tests = bound["verification_tests"]
    rollback_plan = bound["rollback_plan"]
    canonical_pkg = bound["gate_package"]
    package_digest = bound["package_digest"]
    package_summary = bound["package_summary"]
    scope_digest = bound["scope_digest"]

    raw_consent_req_id = str(constraints.get("consent_request_id") or "").strip()
    if bound["authorization_class"] == SQL_MIGRATION_AUTHORIZATION_CLASS and not raw_consent_req_id:
        raise GateAuthorizationError("SQL_MIGRATION_HUMAN_CONSENT_REQUEST_REQUIRED")
    if raw_consent_req_id:
        consent_verified = _resolve_verified_consent_from_request(
            raw_consent_req_id,
            expected_usuario_id=actor["usuario_id"],
            expected_email=actor["email"],
            expected_gate_id=gate_id,
            expected_domain=domain,
            expected_scope_digest=scope_digest,
            state_root=qroot,
            now_utc=now_utc,
            allow_idempotent_active_gate=True,
            expected_package_digest=package_digest,
        )
        if constraints.get("consent_evidence") is not None:
            verify_consent_attestation(
                constraints.get("consent_evidence"),
                expected_usuario_id=actor["usuario_id"],
                expected_email=actor["email"],
                expected_gate_id=gate_id,
                expected_domain=domain,
                expected_scope_digest=scope_digest,
                state_root=qroot,
                now_utc=now_utc,
                allow_idempotent_active_gate=True,
                expected_package_digest=package_digest,
            )
    else:
        consent_verified = verify_consent_attestation(
            constraints.get("consent_evidence"),
            expected_usuario_id=actor["usuario_id"],
            expected_email=actor["email"],
            expected_gate_id=gate_id,
            expected_domain=domain,
            expected_scope_digest=scope_digest,
            state_root=qroot,
            now_utc=now_utc,
            allow_idempotent_active_gate=True,
            expected_package_digest=package_digest,
        )

    existing = _read_json_safe(_authorization_dir(qroot) / f"{gate_id}.json")
    duplicate_match = False
    if isinstance(existing, dict) and existing.get("schema") == SCHEMA_GATE_AUTHORIZATION:
        if existing.get("revoked") is not True and existing.get("scope_digest") == scope_digest:
            duplicate_match = True
        elif existing.get("revoked") is not True:
            raise GateAuthorizationConflictError("AUTHORIZATION_CONFLICT_SCOPE_DRIFT")

    return {
        "schema": SCHEMA_AUTH_LIFECYCLE_PREFLIGHT,
        "ok": True,
        "status": "EXISTS" if duplicate_match else "PREFLIGHT_READY",
        "action": action,
        "duplicate_detected": duplicate_match,
        "gate_id": gate_id,
        "authorization_id": auth_id,
        "domain": domain,
        "objective": objective,
        "authorized_operations": clean_ops,
        "allowed_paths": clean_paths,
        "source_sha256": verified_sha,
        "base_head_sha": clean_head,
        "ttl_hours": ttl_hours,
        "verification_tests": clean_tests,
        "rollback_plan": dict(rollback_plan) if isinstance(rollback_plan, Mapping) else str(rollback_plan).strip(),
        "scope_digest": scope_digest,
        "gate_package": canonical_pkg,
        "package_digest": package_digest,
        "package_summary": package_summary,
        "has_gate_package": package_digest is not None,
        "package_execution_enabled": bool(bound.get("package_execution_enabled", False)),
        "authorization_class": bound["authorization_class"],
        "administrative_scope": bound["administrative_scope"],
        "sql_migration_scope": bound["sql_migration_scope"],
        "handoff_id": bound["handoff_id"],
        "actor": actor,
        "consent_verified": consent_verified,
        "production_allowed": False,
        "production_touched": False,
    }


def materialize_gate_authorization_authorized(
    request: Mapping[str, Any],
    *,
    current_user: Mapping[str, Any] | None,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    identity_resolver: Any = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Idempotent, concurrency-safe, consent-verified Gate authorization materialization."""
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    adir = _authorization_dir(qroot)
    adir.mkdir(parents=True, exist_ok=True)
    lock_path = adir / ".authorizations.lock"

    with open(lock_path, "a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            pf = preflight_gate_authorization_lifecycle(
                request,
                current_user=current_user,
                state_root=qroot,
                repo_root=repo_root,
                identity_resolver=identity_resolver,
                now_utc=now_utc,
            )
            gate_id = pf["gate_id"]
            path = adir / f"{gate_id}.json"
            if pf.get("duplicate_detected") is True:
                existing = _read_json_safe(path) or {}
                return {
                    **existing,
                    "status": "EXISTS",
                    "duplicate_prevented": True,
                    "authorization_path": str(path),
                    "production_touched": False,
                }

            now = now_utc or datetime.now(timezone.utc)
            if now.tzinfo is None:
                now = now.replace(tzinfo=timezone.utc)
            expires_dt = now + timedelta(hours=int(pf["ttl_hours"]))
            now_str = now.strftime("%Y-%m-%dT%H:%M:%SZ")
            actor = pf["actor"]
            is_administrative = pf["authorization_class"] == ADMINISTRATIVE_AUTHORIZATION_CLASS
            is_sql_migration = pf["authorization_class"] == SQL_MIGRATION_AUTHORIZATION_CLASS

            mat_event: dict[str, Any] = {
                "event": "MATERIALIZED_AUTHORIZED",
                "at_utc": now_str,
                "actor_email": actor["email"],
                "sql_usuario_id": actor["usuario_id"],
                "scope_digest": pf["scope_digest"],
            }
            if pf.get("package_digest"):
                mat_event["package_digest"] = pf["package_digest"]
            payload: dict[str, Any] = {
                "schema": SCHEMA_GATE_AUTHORIZATION,
                "gate_id": gate_id,
                "authorization_id": pf["authorization_id"],
                "authorization_ref": pf["authorization_id"],
                "authorization_class": pf["authorization_class"],
                "authorization_classes": [pf["authorization_class"]],
                "mutation_authorized": not (is_administrative or is_sql_migration),
                "administrative_mutation_authorized": is_administrative,
                "production_allowed": False,
                "production_touched": False,
                "revoked": False,
                "revoked_at_utc": None,
                "revoked_by": None,
                "revocation_reason": None,
                "granted_by": actor["email"],
                "granted_at_utc": now_str,
                "expires_at_utc": expires_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "target_branch": "Edarsahub_Desarrollo",
                "base_head_sha": pf["base_head_sha"],
                "ttl_hours": pf["ttl_hours"],
                "objective": pf["objective"],
                "authorized_operations": pf["authorized_operations"],
                "source_sha256": pf["source_sha256"],
                "verification_tests": pf["verification_tests"],
                "rollback_plan": pf["rollback_plan"],
                "scope_digest": pf["scope_digest"],
                "authenticated_identity": {
                    "id": actor["id"],
                    "email": actor["email"],
                    "auth_source": actor["auth_source"],
                },
                "sql_usuario_id": actor["usuario_id"],
                "actor_roles": [actor["role_code"] or actor["role"]],
                "actor_permissions": actor["effective_permissions"],
                "effective_scopes": actor["effective_scopes"],
                "consent_evidence": pf["consent_verified"],
                "scope": {
                    "domains": [pf["domain"]],
                    "allowed_paths": pf["allowed_paths"],
                },
                "audit_trail": [mat_event],
            }
            if is_administrative:
                payload["administrative_scope"] = pf["administrative_scope"]
            if is_sql_migration:
                payload["sql_migration_scope"] = pf["sql_migration_scope"]
                payload["sql_migration_authorized"] = True
            if is_administrative or is_sql_migration or pf.get("package_digest") is not None:
                # Retain the original canonical proof so later use can recheck the
                # signed digest, rather than trusting a mutable verified=True summary.
                cv_admin = pf["consent_verified"]
                cid_admin = str(cv_admin.get("consent_request_id") or "")
                if cid_admin:
                    cdoc_admin = _read_json_safe(_consent_requests_dir(qroot) / f"{_safe_id(cid_admin)}.json") or {}
                    consent_proof = cdoc_admin.get("consent_attestation")
                else:
                    raw_constraints = request.get("constraints") if isinstance(request.get("constraints"), Mapping) else request
                    consent_proof = raw_constraints.get("consent_evidence")
                if not isinstance(consent_proof, Mapping) or not consent_proof:
                    raise GateAuthorizationError("CONSENT_VERIFICATION_REQUIRED")
                payload["consent_attestation"] = dict(consent_proof)
            if pf.get("package_digest") is not None:
                payload["gate_package"] = pf["gate_package"]
                payload["package_digest"] = pf["package_digest"]
                payload["package_summary"] = pf["package_summary"]
                payload["package_execution_enabled"] = bool(pf.get("package_execution_enabled", False))
            if is_administrative and pf["authorized_operations"] == ["LAB_QA_DBA_ACCREDITATION"]:
                from modules.agent_harness.qa_dba_binding import issue
                issue(payload)
            _atomic_write_json(path, payload)
            cv = pf.get("consent_verified") if isinstance(pf.get("consent_verified"), Mapping) else {}
            consumed_keys: list[str] = []
            if str(cv.get("nonce") or "").strip():
                consumed_keys.append(f"nonce:{str(cv.get('nonce')).strip()}")
            if str(cv.get("approval_id") or "").strip():
                app_id = _safe_id(str(cv.get("approval_id")))
                consumed_keys.append(f"approval:{app_id}")
                app_path = _approvals_dir(qroot) / f"{app_id}.json"
                app_doc = _read_json_safe(app_path)
                if isinstance(app_doc, dict) and app_doc.get("schema") == SCHEMA_HUMAN_APPROVAL:
                    app_doc["consumed"] = True
                    app_doc["consumed_at_utc"] = now_str
                    app_doc["consumed_by_gate_id"] = gate_id
                    app_doc["consumed_by_authorization_id"] = pf["authorization_id"]
                    _atomic_write_json(app_path, app_doc)
            _record_consumed_consent(
                qroot,
                keys=consumed_keys,
                gate_id=gate_id,
                domain=pf["domain"],
                scope_digest=pf["scope_digest"],
                usuario_id=actor["usuario_id"],
                email=actor["email"],
                now_str=now_str,
            )
            cid = _safe_id(str(cv.get("consent_request_id") or ""))
            if cid:
                cpath = _consent_requests_dir(qroot) / f"{cid}.json"
                cdoc = _read_json_safe(cpath)
                if isinstance(cdoc, dict) and cdoc.get("schema") == SCHEMA_CONSENT_REQUEST:
                    cdoc["status"] = "CONSUMED"
                    cdoc["consumed_at_utc"] = now_str
                    cdoc["materialized_authorization_id"] = pf["authorization_id"]
                    ctrail = cdoc.get("audit_trail") if isinstance(cdoc.get("audit_trail"), list) else []
                    ctrail.append({
                        "event": "CONSUMED_BY_MATERIALIZATION",
                        "at_utc": now_str,
                        "gate_id": gate_id,
                        "authorization_id": pf["authorization_id"],
                    })
                    cdoc["audit_trail"] = ctrail[-50:]
                    _atomic_write_json(cpath, cdoc)
            if is_administrative and pf["authorized_operations"] == ["PREVIEW_OPERATIONAL_VALIDATION"]:
                from tools.mirror_sync.worker_preview_binding import record
                record(pf["administrative_scope"], qroot, repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app")),
                       pf["authorization_id"], now_str, actor["usuario_id"])
            return {
                **payload,
                "status": "MATERIALIZED",
                "consent_request_id": cid or None,
                "approval_id": cv.get("approval_id"),
                "duplicate_prevented": False,
                "authorization_path": str(path),
                "production_touched": False,
            }
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def inspect_gate_authorization(
    gate_id_or_ref: str,
    *,
    domain: str | None = None,
    state_root: Path | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Read-only inspection of active, expired, or revoked materialized Gate authorization."""
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    adir = _authorization_dir(qroot)
    token = str(gate_id_or_ref or "").strip()
    doc: dict[str, Any] | None = None
    doc_path: Path | None = None
    if adir.is_dir() and token:
        direct = adir / f"{_safe_id(token)}.json"
        if direct.is_file():
            cand = _read_json_safe(direct)
            if isinstance(cand, dict) and cand.get("schema") == SCHEMA_GATE_AUTHORIZATION:
                doc = cand
                doc_path = direct
        if doc is None:
            for p in sorted(adir.glob("*.json")):
                cand = _read_json_safe(p)
                if not isinstance(cand, dict) or cand.get("schema") != SCHEMA_GATE_AUTHORIZATION:
                    continue
                if token in {
                    str(cand.get("gate_id") or "").strip(),
                    str(cand.get("authorization_id") or "").strip(),
                    str(cand.get("authorization_ref") or "").strip(),
                }:
                    doc = cand
                    doc_path = p
                    break
    if doc is None:
        return {
            "found": False,
            "status": "NOT_FOUND",
            "active": False,
            "production_touched": False,
        }
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    exp_dt = _parse_iso_utc_dt(doc.get("expires_at_utc"))
    expired = exp_dt is None or exp_dt <= now
    revoked = doc.get("revoked") is True
    domains = list(((doc.get("scope") or {}).get("domains") or []))
    domain_matches = True if not domain else (str(domain).strip().upper() in {str(d).upper() for d in domains})
    active = (not revoked) and (not expired) and (doc.get("production_allowed") is False) and domain_matches
    status = "REVOKED" if revoked else ("EXPIRED" if expired else ("ACTIVE" if active else "DOMAIN_MISMATCH"))
    return {
        "found": True,
        "status": status,
        "active": active,
        "revoked": revoked,
        "expired": expired,
        "gate_id": doc.get("gate_id"),
        "authorization_id": doc.get("authorization_id"),
        "authorization_class": doc.get("authorization_class"),
        "authorization_classes": list(doc.get("authorization_classes") or []),
        "administrative_scope": doc.get("administrative_scope"),
        "sql_migration_scope": doc.get("sql_migration_scope"),
        "sql_migration_authorized": doc.get("sql_migration_authorized") is True,
        "administrative_mutation_authorized": doc.get("administrative_mutation_authorized") is True,
        "mutation_authorized": doc.get("mutation_authorized") is True,
        "domains": domains,
        "allowed_paths": list(((doc.get("scope") or {}).get("allowed_paths") or [])),
        "authorized_operations": list(doc.get("authorized_operations") or []),
        "base_head_sha": doc.get("base_head_sha"),
        "granted_at_utc": doc.get("granted_at_utc"),
        "expires_at_utc": doc.get("expires_at_utc"),
        "revoked_at_utc": doc.get("revoked_at_utc"),
        "revoked_by": doc.get("revoked_by"),
        "revocation_reason": doc.get("revocation_reason"),
        "scope_digest": doc.get("scope_digest"),
        "package_digest": doc.get("package_digest"),
        "has_gate_package": bool(doc.get("package_digest")),
        "package_summary": doc.get("package_summary"),
        "gate_package": doc.get("gate_package"),
        "package_execution_enabled": bool(doc.get("package_execution_enabled", False)),
        "authorization_path": str(doc_path) if doc_path else None,
        "production_allowed": False,
        "production_touched": False,
    }


def revoke_gate_authorization(
    gate_id_or_ref: str,
    *,
    domain: str,
    revocation_reason: str,
    current_user: Mapping[str, Any] | None,
    state_root: Path | None = None,
    identity_resolver: Any = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Concurrency-safe, auditable revocation of a materialized Gate authorization."""
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    actor = _validate_authorized_actor_identity(current_user, identity_resolver=identity_resolver)
    clean_dom = str(domain or "").strip().upper()
    reason = str(revocation_reason or "").strip()
    if len(reason) < 3 or len(reason) > 300:
        raise GateAuthorizationError("AUTHORIZATION_REVOCATION_REASON_REQUIRED")

    adir = _authorization_dir(qroot)
    adir.mkdir(parents=True, exist_ok=True)
    lock_path = adir / ".authorizations.lock"
    with open(lock_path, "a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            info = inspect_gate_authorization(gate_id_or_ref, state_root=qroot, now_utc=now_utc)
            if not info.get("found") or not info.get("authorization_path"):
                raise GateAuthorizationError("GATE_AUTHORIZATION_NOT_FOUND")
            path = Path(info["authorization_path"])
            doc = _read_json_safe(path)
            if not isinstance(doc, dict):
                raise GateAuthorizationError("GATE_AUTHORIZATION_NOT_FOUND")
            domains = {str(d).strip().upper() for d in ((doc.get("scope") or {}).get("domains") or ()) if str(d).strip()}
            if clean_dom not in domains:
                raise GateAuthorizationError("AUTHORIZATION_DOMAIN_MISMATCH")

            now = now_utc or datetime.now(timezone.utc)
            if now.tzinfo is None:
                now = now.replace(tzinfo=timezone.utc)
            now_str = now.strftime("%Y-%m-%dT%H:%M:%SZ")
            already = doc.get("revoked") is True
            doc["revoked"] = True
            doc["revoked_at_utc"] = doc.get("revoked_at_utc") or now_str
            doc["revoked_by"] = doc.get("revoked_by") or actor["email"]
            doc["revocation_reason"] = doc.get("revocation_reason") or reason
            trail = doc.get("audit_trail") if isinstance(doc.get("audit_trail"), list) else []
            if not already:
                trail.append({
                    "event": "REVOKED",
                    "at_utc": now_str,
                    "actor_email": actor["email"],
                    "sql_usuario_id": actor["usuario_id"],
                    "reason": reason,
                })
                doc["audit_trail"] = trail[-50:]
                _atomic_write_json(path, doc)
            return {
                "status": "ALREADY_REVOKED" if already else "REVOKED",
                "revoked": True,
                "gate_id": doc.get("gate_id"),
                "authorization_id": doc.get("authorization_id"),
                "revoked_at_utc": doc.get("revoked_at_utc"),
                "revoked_by": doc.get("revoked_by"),
                "revocation_reason": doc.get("revocation_reason"),
                "production_touched": False,
            }
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def _verify_materialized_scoped_consent(
    doc: Mapping[str, Any], *, actor: Mapping[str, Any], domain: str, digest: str,
    authorization_class: str, scope_field: str, approved_scope: Mapping[str, Any],
    state_root: Path, granted: datetime, now: datetime, require_human_request: bool = False,
    expected_package_digest: str | None = None,
) -> None:
    """Recheck canonical proof and consumption for scoped grants without another auth store."""
    if expected_package_digest is not None:
        if (not re.fullmatch(r"[0-9a-f]{64}", expected_package_digest)
            or scope_field != "gate_package"
            or doc.get("package_digest") != expected_package_digest):
            raise GateAuthorizationError("PACKAGE_DIGEST_MISMATCH")
        require_human_request = True
    consent = doc.get("consent_evidence")
    if (
        not isinstance(consent, Mapping) or consent.get("verified") is not True
        or consent.get("verified_usuario_id") != actor["usuario_id"]
        or consent.get("verified_email") != actor["email"] or consent.get("scope_digest") != digest
    ):
        raise GateAuthorizationError("CONSENT_VERIFICATION_REQUIRED")
    if require_human_request and (
        not consent.get("consent_request_id") or not consent.get("approval_id")
        or consent.get("dual_channel_verified") is not True
        or not isinstance(doc.get("consent_attestation"), Mapping)
        or doc["consent_attestation"].get("channel") != "OAUTH_VERIFIED_CONSENT_TOKEN"
    ):
        raise GateAuthorizationError(
            "PACKAGE_HUMAN_CONSENT_REQUEST_REQUIRED" if expected_package_digest is not None
            else "SQL_MIGRATION_HUMAN_CONSENT_REQUEST_REQUIRED"
        )
    # A consent token is valid for issuance; the materialized authorization has
    # its own bounded expiry. Recheck its signature at that issuance timestamp.
    proof = verify_consent_attestation(
        doc.get("consent_attestation"), expected_usuario_id=actor["usuario_id"],
        expected_email=actor["email"], expected_gate_id=doc["gate_id"],
        expected_domain=domain, expected_scope_digest=digest, state_root=state_root,
        now_utc=granted, allow_idempotent_active_gate=True,
        expected_package_digest=expected_package_digest,
    )
    consumed = _load_consumed_consents(state_root)
    keys: list[str] = []
    if proof.get("nonce"):
        if proof["nonce"] != consent.get("nonce"):
            raise GateAuthorizationError("CONSENT_NONCE_MISMATCH")
        keys.append(f"nonce:{proof['nonce']}")
    approval_id = str(consent.get("approval_id") or "")
    if approval_id:
        verify_consent_attestation(
            {"channel": "CANONICAL_APPROVAL_RECORD", "approval_id": approval_id},
            expected_usuario_id=actor["usuario_id"], expected_email=actor["email"],
            expected_gate_id=doc["gate_id"], expected_domain=domain,
            expected_scope_digest=digest, state_root=state_root, now_utc=now,
            allow_idempotent_active_gate=True,
            expected_package_digest=expected_package_digest,
        )
        keys.append(f"approval:{approval_id}")
    if not keys:
        raise GateAuthorizationError("CONSENT_CONSUMPTION_REQUIRED")
    for key in keys:
        entry = consumed.get(key)
        if (
            not isinstance(entry, Mapping) or entry.get("gate_id") != doc["gate_id"]
            or entry.get("domain") != domain or entry.get("scope_digest") != digest
            or entry.get("usuario_id") != actor["usuario_id"] or entry.get("email") != actor["email"]
            or entry.get("consumed_at_utc") != doc.get("granted_at_utc")
        ):
            raise GateAuthorizationError("CONSENT_CONSUMPTION_MISMATCH")
    cid = str(consent.get("consent_request_id") or "")
    if cid:
        cdoc = _read_json_safe(_consent_requests_dir(state_root) / f"{_safe_id(cid)}.json")
        if (
            not isinstance(cdoc, Mapping) or cdoc.get("schema") != SCHEMA_CONSENT_REQUEST
            or cdoc.get("status") != "CONSUMED" or cdoc.get("human_approved") is not True
            or cdoc.get("materialized_authorization_id") != doc.get("authorization_id")
            or cdoc.get("authorization_class") != authorization_class
            or cdoc.get(scope_field) != approved_scope or cdoc.get("scope_digest") != digest
            or cdoc.get("consent_attestation") != doc.get("consent_attestation")
            or cdoc.get("requested_by_usuario_id") != actor["usuario_id"]
            or cdoc.get("requested_by_email") != actor["email"]
            or cdoc.get("approval_id") != approval_id
            or (
                expected_package_digest is not None
                and (
                    cdoc.get("package_digest") != expected_package_digest
                    or type(doc.get("package_execution_enabled", False)) is not bool
                    or type(cdoc.get("package_execution_enabled", False)) is not bool
                    or bool(cdoc.get("package_execution_enabled", False)) is not bool(doc.get("package_execution_enabled", False))
                )
            )
        ):
            raise GateAuthorizationError("CONSENT_REQUEST_BINDING_MISMATCH")
    if require_human_request and (
        cdoc.get("production_allowed") is not False or cdoc.get("auto_approved") is not False
        or cdoc.get("gate_id") != doc.get("gate_id") or cdoc.get("domain") != domain
        or cdoc.get("source_sha256") != doc.get("source_sha256")
        or cdoc.get("allowed_paths") != doc.get("scope", {}).get("allowed_paths")
        or cdoc.get("authorized_operations") != doc.get("authorized_operations")
        or cdoc.get("base_head_sha") != doc.get("base_head_sha")
        or cdoc.get("verification_tests") != doc.get("verification_tests")
        or cdoc.get("rollback_plan") != doc.get("rollback_plan")
        or cdoc.get("ttl_hours") != doc.get("ttl_hours")
        or cdoc.get("approved_by_usuario_id") != actor["usuario_id"]
        or cdoc.get("approved_by_email") != actor["email"]
    ):
        raise GateAuthorizationError("CONSENT_REQUEST_BINDING_MISMATCH")


def inspect_signed_gate_package_proof(
    authorization_ref: str, *, domain: str, state_root: Path | None = None,
    identity_resolver: Any = None, now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Revalidate persisted signed package proof only; never authorize dispatch."""
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    try:
        now = now_utc or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        clean_domain = str(domain or "").strip().upper()
        info = inspect_gate_authorization(authorization_ref, domain=clean_domain, state_root=qroot, now_utc=now)
        if not info.get("active") or not info.get("authorization_path"):
            raise GateAuthorizationError("PACKAGE_AUTHORIZATION_NOT_ACTIVE")
        doc = _read_json_safe(Path(info["authorization_path"]))
        if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_GATE_AUTHORIZATION:
            raise GateAuthorizationError("GATE_AUTHORIZATION_NOT_FOUND")
        if str(authorization_ref or "").strip() not in {
            doc.get("gate_id"), doc.get("authorization_id"), doc.get("authorization_ref"),
        }:
            raise GateAuthorizationError("AUTHORIZATION_REFERENCE_MISMATCH")
        if (doc.get("authorization_class") != "DEVELOPMENT_MUTATION"
            or doc.get("authorization_classes") != ["DEVELOPMENT_MUTATION"]
            or doc.get("mutation_authorized") is not True
            or doc.get("administrative_mutation_authorized") is not False
            or has_sql_migration_authorization_markers(doc)):
            raise GateAuthorizationError("PACKAGE_AUTHORIZATION_CLASS_INVALID")
        if doc.get("production_allowed") is not False or doc.get("target_branch") != "Edarsahub_Desarrollo":
            raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")
        if doc.get("revoked") is not False or type(doc.get("package_execution_enabled")) is not bool:
            raise GateAuthorizationError("PACKAGE_AUTHORIZATION_STATE_INVALID")
        granted = _parse_iso_utc_dt(doc.get("granted_at_utc"))
        expires = _parse_iso_utc_dt(doc.get("expires_at_utc"))
        ttl = doc.get("ttl_hours")
        if (type(ttl) is not int or not 1 <= ttl <= 168 or granted is None
            or expires is None or granted > now or expires <= now
            or not timedelta(0) < expires - granted <= timedelta(hours=ttl)):
            raise GateAuthorizationError("PACKAGE_AUTHORIZATION_EXPIRED_OR_TTL_INVALID")
        scope = doc.get("scope")
        if not isinstance(scope, Mapping) or scope.get("domains") != [clean_domain]:
            raise GateAuthorizationError("AUTHORIZATION_DOMAIN_MISMATCH")
        identity = doc.get("authenticated_identity")
        if not isinstance(identity, Mapping):
            raise GateAuthorizationError("AUTHORIZATION_IDENTITY_MISMATCH")
        # Resolve current authority from the canonical identity source, never from the grant's stored roles.
        actor = _validate_authorized_actor_identity(
            {"email": identity.get("email")}, identity_resolver=identity_resolver,
        )
        if (type(doc.get("sql_usuario_id")) is not int or doc["sql_usuario_id"] != actor["usuario_id"]
            or str(identity.get("id") or "") != str(actor["id"])
            or identity.get("email") != actor["email"] or doc.get("granted_by") != actor["email"]):
            raise GateAuthorizationError("AUTHORIZATION_IDENTITY_MISMATCH")
        stored_digest = doc.get("package_digest")
        if not isinstance(stored_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", stored_digest):
            raise GateAuthorizationError("PACKAGE_DIGEST_INVALID")
        if not re.fullmatch(r"[0-9a-f]{40}", str(doc.get("base_head_sha") or "")):
            raise GateAuthorizationError("PACKAGE_BASE_HEAD_INVALID")
        package, package_digest, summary = _validate_and_normalize_gate_package(
            doc.get("gate_package"), supplied_package_digest=stored_digest,
            domain=clean_domain, authorized_operations=doc["authorized_operations"],
            allowed_paths=scope["allowed_paths"], source_sha256=doc["source_sha256"],
            base_head_sha=doc["base_head_sha"], ttl_hours=ttl,
            verification_tests=doc["verification_tests"], actor=actor,
        )
        if package is None or package_digest != stored_digest or summary != doc.get("package_summary"):
            raise GateAuthorizationError("PACKAGE_DIGEST_MISMATCH")
        pkg_exec_enabled = bool(doc["package_execution_enabled"])
        digest = compute_authorization_scope_digest(
            domain=clean_domain, gate_id=doc["gate_id"], objective=doc["objective"],
            authorized_operations=doc["authorized_operations"], allowed_paths=scope["allowed_paths"],
            source_sha256=doc["source_sha256"], base_head_sha=doc["base_head_sha"], ttl_hours=ttl,
            verification_tests=doc["verification_tests"], rollback_plan=doc["rollback_plan"],
            package_digest=stored_digest,
            enable_package_execution=pkg_exec_enabled,
        )
        if not hmac.compare_digest(digest, str(doc.get("scope_digest") or "")):
            raise GateAuthorizationError("CONSENT_SCOPE_MISMATCH")
        _verify_materialized_scoped_consent(
            doc, actor=actor, domain=clean_domain, digest=digest,
            authorization_class="DEVELOPMENT_MUTATION", scope_field="gate_package",
            approved_scope=package, state_root=qroot, granted=granted, now=now,
            expected_package_digest=stored_digest,
        )
        gates_by_id = {str(g["gate_id"]).strip(): g for g in package["gates"]}
        lineage_basis = {
            "base_sha": doc["base_head_sha"],
            "protected_paths": sorted(set(scope["allowed_paths"]) | set(doc["verification_tests"])),
            "gates": [
                {
                    "gate_id": gid,
                    "job_id": jid,
                    "mutation_class": str(gates_by_id[gid].get("mutation_class") or "READ_ONLY").strip().upper(),
                    "next_gate_ids": list(gates_by_id[gid].get("next_gate_ids") or []),
                    "action_paths": sorted({
                        str(a["path"]).strip().lstrip("./")
                        for a in gates_by_id[gid]["job_template"].get("actions", [])
                    }),
                }
                for gid, jid in zip(summary["execution_order"], summary["job_ids"])
            ],
        }
        return {"proof_verified": True, "execution_allowed": False,
                "package_execution_enabled": pkg_exec_enabled,
                "package_digest": stored_digest, "scope_digest": digest,
                "gate_id": doc["gate_id"], "authorization_id": doc["authorization_id"],
                "expires_at_utc": doc["expires_at_utc"],
                "actor_email": actor["email"], "sql_usuario_id": actor["usuario_id"],
                "actor_roles": [actor["role_code"] or actor["role"]],
                "actor_permissions": list(actor["effective_permissions"]),
                "lineage_basis": lineage_basis,
                "production_allowed": False}
    except (GateAuthorizationError, TypeError, ValueError, KeyError, AttributeError) as exc:
        return {"proof_verified": False, "execution_allowed": False,
                "reason": str(exc), "production_allowed": False}


def inspect_signed_package_successor_lineage(
    authorization_ref: str, *, domain: str, successor_gate_id: str,
    repo_root: Path, state_root: Path, identity_resolver: Any = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Compose proof and lineage diagnostics from the same verified package snapshot.

    This phase handles only a linear prefix of code-mutation predecessors.
    Other graph shapes and read-only predecessors require separate verification.
    No result of this function is a dispatch grant.
    """
    def deny(reason: str) -> dict[str, Any]:
        return {"lineage_verified": False, "execution_allowed": False,
                "reason": reason, "production_touched": False}

    proof = inspect_signed_gate_package_proof(
        authorization_ref, domain=domain, state_root=state_root,
        identity_resolver=identity_resolver, now_utc=now_utc,
    )
    if proof.get("proof_verified") is not True:
        return deny(str(proof.get("reason") or "PACKAGE_PROOF_INVALID"))
    try:
        basis = proof["lineage_basis"]
        gates = basis["gates"]
        gate_ids = [g["gate_id"] for g in gates]
        if successor_gate_id not in gate_ids:
            return deny("PACKAGE_SUCCESSOR_NOT_SIGNED")
        for i, gate in enumerate(gates):
            if gate["next_gate_ids"] != gate_ids[i + 1:i + 2]:
                return deny("PACKAGE_LINEAR_LINEAGE_REQUIRED")
        predecessors = {}
        for gate in gates[:gate_ids.index(successor_gate_id)]:
            if gate["mutation_class"] != "CODE_MUTATION" or not gate["action_paths"]:
                return deny("PACKAGE_PREDECESSOR_EVIDENCE_TYPE_NOT_SUPPORTED")
            predecessors[gate["job_id"]] = set(gate["action_paths"])
        target_sha = subprocess.check_output(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            text=True, timeout=10,
        ).strip()
        lineage = verify_certified_package_lineage(
            repo_root=repo_root, state_root=state_root,
            base_sha=basis["base_sha"], target_sha=target_sha,
            protected_paths=set(basis["protected_paths"]), predecessor_paths=predecessors,
        )
        if lineage.get("verified") is not True:
            return deny(str(lineage.get("reason") or "PACKAGE_LINEAGE_UNVERIFIABLE"))
        return {"lineage_verified": True, "execution_allowed": False,
                "package_digest": proof["package_digest"], "target_sha": target_sha,
                "successor_gate_id": successor_gate_id,
                "predecessor_job_ids": list(predecessors),
                "verified_commits": lineage["verified_commits"], "production_touched": False}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
        return deny("PACKAGE_LINEAGE_UNVERIFIABLE")


def _canonical_signed_payload_digest(items: Any) -> str:
    """Compute canonical SHA-256 digest of signed action/check lists for exact content verification."""
    raw = json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _is_canonical_certified_result(
    state_root: Path,
    job_id: str,
    *,
    require_code_sha: bool = False,
) -> tuple[bool, dict[str, Any]]:
    """Verify terminal certification exclusively via worker_result_reader (fail-closed)."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{2,120}", str(job_id or "")):
        return False, {}
    try:
        from tools.mirror_sync.worker_result_reader import read_canonical_result
    except ModuleNotFoundError:
        from worker_result_reader import read_canonical_result
    read = read_canonical_result(
        state_root / "results" / f"{job_id}.json",
        expected_job_id=job_id,
    )
    payload = read.payload if isinstance(read.payload, dict) else {}
    status = str(payload.get("status") or "").strip().upper()
    cert = str(payload.get("certification") or "").strip().upper()
    sha = str(payload.get("certified_source_sha") or "").strip().lower()
    base_ok = (
        read.terminal_result_valid is True
        and status in policy_ctrl.TERMINAL_STATUSES
        and cert in policy_ctrl.TERMINAL_CERTIFICATIONS
        and str(payload.get("quality_gate") or "").strip().upper() == "PASS"
        and str(payload.get("tests") or "").strip().upper() == "PASS"
        and payload.get("production_touched") is False
        and not (payload.get("blockers") or [])
    )
    if require_code_sha:
        ok = (
            base_ok
            and status == "INTEGRATED"
            and cert == "CERTIFIED"
            and payload.get("published_certification_verified") is True
            and bool(re.fullmatch(r"[0-9a-f]{64}", str(payload.get("attestation_sha256") or "")))
            and bool(_SHA_RE.fullmatch(sha))
        )
    else:
        reconcil = str(payload.get("reconciliation_status") or "").strip().upper()
        ok = (
            base_ok
            and status == "READ_ONLY_COMPLETE"
            and cert == "CERTIFIED_READ_ONLY"
            and (payload.get("files_changed") or []) == []
            and (
                payload.get("published_certification_verified") is True
                or reconcil == "CERTIFIED_DIRECT"
            )
        )
    return ok, payload


def revalidate_signed_package_hop_authorization(
    authorization_ref: str,
    *,
    domain: str,
    successor_gate_id: str,
    repo_root: Path,
    state_root: Path,
    expected_package_digest: str | None = None,
    expected_job_id: str | None = None,
    requested_paths: list[str] | tuple[str, ...] | set[str] = (),
    requested_operations: list[str] | tuple[str, ...] | set[str] = (),
    requested_actions: list[Mapping[str, Any]] | tuple[Mapping[str, Any], ...] | None = None,
    requested_checks: list[Mapping[str, Any]] | tuple[Mapping[str, Any], ...] | None = None,
    requested_mode: str | None = None,
    target_sha: str | None = None,
    hop_count: int | None = None,
    retry_count: int = 0,
    consecutive_failures: int = 0,
    identity_resolver: Any = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """AAP-06C2 P4: Fail-closed per-hop authorization, RBAC, policy & SHA lineage verifier.

    Reuses certified P1 (persisted proof), P2A (dual-channel digest verification),
    P2B (live SQL identity & scope inspection), P3A/P3B (ordered certified SHA lineage),
    and gate_chain_controller.evaluate_autonomous_policy(). Never trusts stored roles or
    caller-supplied digests and never grants execution to historical AAP-06C1 grants.
    """
    def deny(reason: str) -> dict[str, Any]:
        return {
            "authorized": False,
            "reason": reason,
            "production_allowed": False,
            "production_touched": False,
        }

    ref = str(authorization_ref or "").strip()
    clean_domain = str(domain or "").strip().upper()
    clean_gate_id = str(successor_gate_id or "").strip()
    if not ref:
        return deny("AUTHORIZATION_REF_REQUIRED")
    if not clean_domain or clean_domain == "*" or "PRODUCTION" in clean_domain or "PRODUCCION" in clean_domain:
        return deny("AUTHORIZATION_DOMAIN_INVALID")
    if not clean_gate_id:
        return deny("PACKAGE_SUCCESSOR_NOT_SIGNED")

    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    proof = inspect_signed_gate_package_proof(
        ref,
        domain=clean_domain,
        state_root=state_root,
        identity_resolver=identity_resolver,
        now_utc=now,
    )
    if proof.get("proof_verified") is not True:
        return deny(str(proof.get("reason") or "PACKAGE_PROOF_INVALID"))
    if proof.get("package_execution_enabled") is not True:
        return deny("PACKAGE_EXECUTION_DISABLED")
    if expected_package_digest is not None:
        exp_dig = str(expected_package_digest or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", exp_dig) or not hmac.compare_digest(exp_dig, str(proof["package_digest"])):
            return deny("PACKAGE_DIGEST_MISMATCH")

    info = inspect_gate_authorization(ref, domain=clean_domain, state_root=state_root, now_utc=now)
    if not info.get("active") or not info.get("authorization_path"):
        return deny("PACKAGE_AUTHORIZATION_NOT_ACTIVE")
    doc = _read_json_safe(Path(info["authorization_path"]))
    if not isinstance(doc, dict) or not isinstance(doc.get("gate_package"), Mapping):
        return deny("GATE_AUTHORIZATION_NOT_FOUND")
    package = doc["gate_package"]
    gates_by_id = {
        str(g.get("gate_id") or "").strip(): g
        for g in (package.get("gates") or ())
        if isinstance(g, Mapping) and str(g.get("gate_id") or "").strip()
    }

    try:
        basis = proof["lineage_basis"]
        gates = basis["gates"]
        gate_ids = [g["gate_id"] for g in gates]
        if clean_gate_id not in gate_ids or clean_gate_id not in gates_by_id:
            return deny("PACKAGE_SUCCESSOR_NOT_SIGNED")
        for idx, g_meta in enumerate(gates):
            if g_meta["next_gate_ids"] != gate_ids[idx + 1:idx + 2]:
                return deny("PACKAGE_LINEAR_LINEAGE_REQUIRED")
            raw_gate = gates_by_id[g_meta["gate_id"]]
            prior_ids = set(gate_ids[:idx])
            for dep in (raw_gate.get("depends_on") or ()):
                if str(dep).strip() not in prior_ids:
                    return deny("PACKAGE_DEPENDENCY_ORDER_INVALID")

        target_idx = gate_ids.index(clean_gate_id)
        target_gate = gates_by_id[clean_gate_id]
        target_job_id = str(gates[target_idx]["job_id"]).strip()
        if expected_job_id is not None and str(expected_job_id).strip() != target_job_id:
            return deny("PACKAGE_JOB_ID_MISMATCH")

        code_predecessors: dict[str, set[str]] = {}
        all_predecessor_job_ids: list[str] = []
        for pred in gates[:target_idx]:
            pred_job_id = str(pred["job_id"]).strip()
            pred_cls = str(pred["mutation_class"]).strip().upper()
            all_predecessor_job_ids.append(pred_job_id)
            if pred_cls == "CODE_MUTATION":
                if not pred["action_paths"]:
                    return deny("PACKAGE_PREDECESSOR_SCOPE_INVALID")
                code_predecessors[pred_job_id] = set(pred["action_paths"])
            elif pred_cls == "READ_ONLY":
                ok_ro, _ = _is_canonical_certified_result(state_root, pred_job_id, require_code_sha=False)
                if not ok_ro:
                    return deny("PACKAGE_PREDECESSOR_NOT_CERTIFIED")
            else:
                return deny("PACKAGE_MUTATION_FORBIDDEN")

        if target_sha is not None:
            effective_target_sha = str(target_sha).strip().lower()
            if not _SHA_RE.fullmatch(effective_target_sha):
                return deny("PACKAGE_TARGET_SHA_INVALID")
        else:
            ref_probe = subprocess.run(
                ["git", "-C", str(repo_root), "rev-parse", "--verify", "--quiet", "refs/remotes/origin/Edarsahub_Desarrollo"],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            if ref_probe.returncode == 0 and _SHA_RE.fullmatch(ref_probe.stdout.strip().lower()):
                effective_target_sha = ref_probe.stdout.strip().lower()
            else:
                effective_target_sha = subprocess.check_output(
                    ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
                    text=True,
                    timeout=10,
                ).strip().lower()
            if not _SHA_RE.fullmatch(effective_target_sha):
                return deny("PACKAGE_LINEAGE_UNVERIFIABLE")

        lineage = verify_certified_package_lineage(
            repo_root=repo_root,
            state_root=state_root,
            base_sha=basis["base_sha"],
            target_sha=effective_target_sha,
            protected_paths=set(basis["protected_paths"]),
            predecessor_paths=code_predecessors,
        )
        if lineage.get("verified") is not True:
            return deny(str(lineage.get("reason") or "PACKAGE_LINEAGE_UNVERIFIABLE"))

        template = target_gate.get("job_template")
        if not isinstance(template, Mapping) or template.get("production_allowed") is not False:
            return deny("PRODUCTION_AUTHORIZATION_FORBIDDEN")
        if target_gate.get("production_allowed") is True:
            return deny("PRODUCTION_AUTHORIZATION_FORBIDDEN")
        tpl_branch = template.get("target_branch")
        if tpl_branch is not None and str(tpl_branch).strip() != "Edarsahub_Desarrollo":
            return deny("PACKAGE_TARGET_BRANCH_INVALID")

        allowed_paths = {
            str(p).strip().lstrip("./")
            for p in ((doc.get("scope") or {}).get("allowed_paths") or ())
            if str(p).strip()
        }
        allowed_ops = {str(op).strip() for op in (doc.get("authorized_operations") or ()) if str(op).strip()}
        target_cls = str(target_gate.get("mutation_class") or "READ_ONLY").strip().upper()
        tpl_actions = list(template.get("actions") or ())
        tpl_checks = list(template.get("checks") or ())
        signed_actions_sha256 = _canonical_signed_payload_digest(tpl_actions)
        signed_checks_sha256 = _canonical_signed_payload_digest(tpl_checks)
        expected_mode = (
            "READ_ONLY"
            if target_cls == "READ_ONLY"
            else str(template.get("mode") or "MUTATION").strip().upper()
        )
        tpl_paths = {
            str(a.get("path") or "").strip().lstrip("./")
            for a in tpl_actions
            if isinstance(a, Mapping) and str(a.get("path") or "").strip()
        }
        tpl_ops = {
            str(a.get("type") or "").strip()
            for a in tpl_actions
            if isinstance(a, Mapping) and str(a.get("type") or "").strip()
        }
        req_paths = {str(p).strip().lstrip("./") for p in requested_paths if str(p).strip()}
        req_ops = {str(op).strip() for op in requested_operations if str(op).strip()}

        if requested_mode is not None:
            if str(requested_mode or "").strip().upper() != expected_mode:
                return deny("PACKAGE_HOP_MODE_MISMATCH")

        if target_cls == "READ_ONLY":
            if tpl_actions or req_paths or req_ops:
                return deny("PACKAGE_READONLY_GATE_HAS_MUTATIONS")
        elif target_cls == "CODE_MUTATION":
            if not tpl_paths or not tpl_paths.issubset(allowed_paths):
                return deny("PACKAGE_PATH_OUT_OF_SCOPE")
            if not tpl_ops or not tpl_ops.issubset(allowed_ops):
                return deny("PACKAGE_OPERATION_OUT_OF_SCOPE")
            if req_paths and not req_paths.issubset(tpl_paths):
                return deny("PACKAGE_HOP_PATH_OUT_OF_SCOPE")
            if req_ops and not req_ops.issubset(tpl_ops):
                return deny("PACKAGE_HOP_OPERATION_OUT_OF_SCOPE")
        else:
            return deny("PACKAGE_MUTATION_FORBIDDEN")

        if requested_actions is not None:
            if not isinstance(requested_actions, (list, tuple)) or any(
                not isinstance(a, Mapping) for a in requested_actions
            ):
                return deny("PACKAGE_HOP_ACTIONS_INVALID")
            req_actions_list = [dict(a) for a in requested_actions]
            if target_cls == "READ_ONLY" and req_actions_list:
                return deny("PACKAGE_READONLY_GATE_HAS_MUTATIONS")
            if target_cls == "CODE_MUTATION" and not req_actions_list:
                return deny("PACKAGE_HOP_ACTIONS_MISMATCH")
            if (
                not hmac.compare_digest(
                    _canonical_signed_payload_digest(req_actions_list),
                    signed_actions_sha256,
                )
                or req_actions_list != tpl_actions
            ):
                return deny("PACKAGE_HOP_ACTIONS_MISMATCH")

        if requested_checks is not None:
            if not isinstance(requested_checks, (list, tuple)) or any(
                not isinstance(c, Mapping) for c in requested_checks
            ):
                return deny("PACKAGE_HOP_CHECKS_INVALID")
            req_checks_list = [dict(c) for c in requested_checks]
            if (
                not hmac.compare_digest(
                    _canonical_signed_payload_digest(req_checks_list),
                    signed_checks_sha256,
                )
                or req_checks_list != tpl_checks
            ):
                return deny("PACKAGE_HOP_CHECKS_MISMATCH")

        raw_limits = package.get("policy_limits") if isinstance(package.get("policy_limits"), Mapping) else {}
        limits = policy_ctrl.PolicyLimits(
            max_hops=int(raw_limits.get("max_hops", package.get("max_hops", 10))),
            max_retries_per_gate=int(raw_limits.get("max_retries_per_gate", 2)),
            max_parallelism=int(raw_limits.get("max_parallelism", 1)),
            max_runtime_seconds=int(raw_limits.get("max_runtime_seconds", 600)),
            max_actions_per_job=int(raw_limits.get("max_actions_per_job", 15)),
            max_files_per_job=int(raw_limits.get("max_files_per_job", 15)),
            circuit_breaker_threshold=int(raw_limits.get("circuit_breaker_threshold", 3)),
        )
        effective_hop_count = target_idx if hop_count is None else int(hop_count)
        live_auth_ctx = {
            "authorization_id": proof["authorization_id"],
            "expires_at_utc": proof["expires_at_utc"],
            "revoked": False,
            "actor_roles": list(proof["actor_roles"]),
            "actor_permissions": list(proof["actor_permissions"]),
            "scope": {"domain": [clean_domain], "domains": [clean_domain]},
        }
        pkg_auth_classes = list(package.get("authorization_classes") or ("READ_ONLY", "DEVELOPMENT_MUTATION"))
        policy_record = policy_ctrl.evaluate_autonomous_policy(
            target_gate,
            limits=limits,
            hop_count=effective_hop_count,
            retry_count=int(retry_count),
            consecutive_failures=int(consecutive_failures),
            authorization_classes=pkg_auth_classes,
            authorization_context=live_auth_ctx,
            now_utc=now,
        )
        if policy_record.get("allowed") is not True:
            return deny(str(policy_record.get("reason") or "POLICY_DENIED"))

        return {
            "authorized": True,
            "reason": "SIGNED_PACKAGE_HOP_AUTHORIZED",
            "gate_id": proof["gate_id"],
            "authorization_id": proof["authorization_id"],
            "package_digest": proof["package_digest"],
            "scope_digest": proof["scope_digest"],
            "chain_id": str(package.get("chain_id") or "").strip(),
            "base_head_sha": basis["base_sha"],
            "target_gate_id": clean_gate_id,
            "target_job_id": target_job_id,
            "target_sha": effective_target_sha,
            "predecessor_job_ids": all_predecessor_job_ids,
            "verified_commits": list(lineage.get("verified_commits") or []),
            "verified_commit_order": list(lineage.get("verified_commit_order") or []),
            "actor_email": proof["actor_email"],
            "sql_usuario_id": proof["sql_usuario_id"],
            "signed_actions_sha256": signed_actions_sha256,
            "signed_checks_sha256": signed_checks_sha256,
            "policy_decision": policy_record,
            "production_allowed": False,
            "production_touched": False,
        }
    except (GateAuthorizationError, policy_ctrl.GateChainContractError, OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError) as exc:
        return deny(str(exc) or "PACKAGE_HOP_UNVERIFIABLE")


def advance_signed_gate_package(
    authorization_ref: str,
    *,
    domain: str,
    repo_root: Path | None = None,
    state_root: Path | None = None,
    persist_root: Path | None = None,
    publish_enabled: bool = False,
    cancel_requested: bool = False,
    identity_resolver: Any = None,
    now_utc: datetime | None = None,
    publisher_fn: Any = None,
) -> dict[str, Any]:
    """AAP-06C2 P5: Sequential, idempotent signed-package progression via gate_chain_publisher.submit().

    Executes at most ONE declared gate transition per invocation under a per-package
    concurrency lock, revalidating proof, live SQL RBAC, policy limits, and certified
    predecessor SHA lineage at every hop. Dry-run by default (publish_enabled=False).
    """
    rroot = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
    qroot = state_root or (rroot / ".git" / "universal-worker-queue")
    proot = persist_root or (qroot / "orchestrator")
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now_str = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    ref = str(authorization_ref or "").strip()
    clean_domain = str(domain or "").strip().upper()
    if not ref:
        return {"action": "STOP", "reason": "AUTHORIZATION_REF_REQUIRED", "published": False, "production_allowed": False, "production_touched": False}
    if not clean_domain or clean_domain == "*" or "PRODUCTION" in clean_domain or "PRODUCCION" in clean_domain:
        return {"action": "STOP", "reason": "AUTHORIZATION_DOMAIN_INVALID", "published": False, "production_allowed": False, "production_touched": False}

    adir = _authorization_dir(qroot)
    adir.mkdir(parents=True, exist_ok=True)
    lock_path = adir / f".package_dispatch_{_safe_id(ref)}.lock"

    with open(lock_path, "a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            proof = inspect_signed_gate_package_proof(
                ref,
                domain=clean_domain,
                state_root=qroot,
                identity_resolver=identity_resolver,
                now_utc=now,
            )
            if proof.get("proof_verified") is not True:
                return {
                    "action": "STOP",
                    "reason": str(proof.get("reason") or "PACKAGE_PROOF_INVALID"),
                    "published": False,
                    "production_allowed": False,
                    "production_touched": False,
                }
            if proof.get("package_execution_enabled") is not True:
                return {
                    "action": "STOP",
                    "reason": "PACKAGE_EXECUTION_DISABLED",
                    "gate_id": proof["gate_id"],
                    "authorization_id": proof["authorization_id"],
                    "package_digest": proof["package_digest"],
                    "scope_digest": proof["scope_digest"],
                    "package_execution_enabled": False,
                    "published": False,
                    "production_allowed": False,
                    "production_touched": False,
                }

            info = inspect_gate_authorization(ref, domain=clean_domain, state_root=qroot, now_utc=now)
            doc = _read_json_safe(Path(info["authorization_path"])) if info.get("authorization_path") else None
            if not isinstance(doc, dict) or not isinstance(doc.get("gate_package"), Mapping):
                return {"action": "STOP", "reason": "GATE_AUTHORIZATION_NOT_FOUND", "published": False, "production_allowed": False, "production_touched": False}

            package = doc["gate_package"]
            chain_id = str(package.get("chain_id") or "").strip()
            state_path = proot / f"{_safe_id(chain_id)}.json"
            prior = _read_json_safe(state_path) or {}

            def _persist(action_name: str, *, last_gate: str | None, next_gate: str | None, last_job: str | None, hop_cnt: int, decision_rec: Any = None, cancelled: bool = False) -> dict[str, Any]:
                persisted = {
                    "schema": "edarsahub.gate-chain-runtime.v1",
                    "policy_schema": policy_ctrl.AUTONOMOUS_POLICY_SCHEMA,
                    "chain_id": chain_id,
                    "authorization_id": proof["authorization_id"],
                    "package_digest": proof["package_digest"],
                    "last_cycle_utc": now_str,
                    "hop_count": int(hop_cnt),
                    "last_gate_id": last_gate,
                    "next_gate_id": next_gate,
                    "last_job_id": last_job,
                    "last_action": action_name,
                    "cancelled_safely": cancelled,
                    "retry_counts": dict(prior.get("retry_counts") or {}),
                    "consecutive_failures": int(prior.get("consecutive_failures") or 0),
                    "last_decision_record": decision_rec or prior.get("last_decision_record"),
                    "production_touched": False,
                }
                _atomic_write_json(state_path, persisted)
                return persisted

            if cancel_requested:
                runtime_state = _persist(
                    "CANCELLED_SAFELY",
                    last_gate=prior.get("last_gate_id"),
                    next_gate=prior.get("next_gate_id"),
                    last_job=prior.get("last_job_id"),
                    hop_cnt=int(prior.get("hop_count") or 0),
                    cancelled=True,
                )
                return {
                    "action": "CANCELLED_SAFELY",
                    "status": "CANCELLED_SAFELY",
                    "reason": "SAFE_CANCELLATION_REQUESTED",
                    "chain_id": chain_id,
                    "gate_id": proof["gate_id"],
                    "authorization_id": proof["authorization_id"],
                    "package_digest": proof["package_digest"],
                    "scope_digest": proof["scope_digest"],
                    "package_execution_enabled": True,
                    "published": False,
                    "runtime_state": runtime_state,
                    "production_allowed": False,
                    "production_touched": False,
                }

            try:
                from tools.mirror_sync.gate_chain_reconciler import discover_state, effective_entry
            except ModuleNotFoundError:
                from gate_chain_reconciler import discover_state, effective_entry

            discovered = discover_state(qroot)
            gates_meta = proof["lineage_basis"]["gates"]
            gates_by_id = {str(g["gate_id"]).strip(): g for g in (package.get("gates") or ())}
            certified_gate_ids: list[str] = []
            current_gate_id: str | None = None
            next_gate_id: str | None = None
            next_job_id: str | None = None

            for g_meta in gates_meta:
                gid = str(g_meta["gate_id"]).strip()
                jid = str(g_meta["job_id"]).strip()
                g_cls = str(g_meta["mutation_class"]).strip().upper()
                entries = discovered.get(jid, [])
                if entries:
                    states = sorted({str(e.get("state") or "") for e in entries})
                    states_set = set(states)
                    canonical_terminal_pair = states_set in (
                        {"DONE", "RESULT"},
                        {"REJECTED", "RESULT"},
                    )
                    if len(states) > 1 and not canonical_terminal_pair:
                        runtime_state = _persist(
                            "STOP", last_gate=current_gate_id, next_gate=gid,
                            last_job=jid, hop_cnt=len(certified_gate_ids),
                        )
                        return {
                            "action": "STOP",
                            "status": "STATE_CONFLICT",
                            "reason": "STATE_CONFLICT",
                            "chain_id": chain_id,
                            "gate_id": proof["gate_id"],
                            "authorization_id": proof["authorization_id"],
                            "package_digest": proof["package_digest"],
                            "next_gate_id": gid,
                            "job_id": jid,
                            "conflicts": [{"job_id": jid, "states": states}],
                            "published": False,
                            "runtime_state": runtime_state,
                            "production_allowed": False,
                            "production_touched": False,
                        }
                    chosen_state = str(effective_entry(entries).get("state") or "")
                    if chosen_state == "RESULT":
                        ok_cert, res_payload = _is_canonical_certified_result(
                            qroot, jid, require_code_sha=(g_cls == "CODE_MUTATION"),
                        )
                        if ok_cert:
                            certified_gate_ids.append(gid)
                            current_gate_id = gid
                            continue
                        if (
                            g_cls == "CODE_MUTATION"
                            and str(res_payload.get("status") or "").strip().upper() == "INTEGRATED"
                            and str(res_payload.get("certification") or "").strip().upper() == "PENDING_AUDIT_EVIDENCE"
                            and str(res_payload.get("quality_gate") or "").strip().upper() == "PASS"
                            and str(res_payload.get("tests") or "").strip().upper() == "PASS"
                            and res_payload.get("production_touched") is False
                            and not (res_payload.get("blockers") or [])
                        ):
                            runtime_state = _persist(
                                "WAIT", last_gate=current_gate_id, next_gate=gid,
                                last_job=jid, hop_cnt=len(certified_gate_ids),
                            )
                            return {
                                "action": "WAIT",
                                "status": "WAIT",
                                "reason": "GATE_IN_FLIGHT_OR_PENDING_CERTIFICATION",
                                "chain_id": chain_id,
                                "gate_id": proof["gate_id"],
                                "authorization_id": proof["authorization_id"],
                                "package_digest": proof["package_digest"],
                                "scope_digest": proof["scope_digest"],
                                "package_execution_enabled": True,
                                "current_gate_id": current_gate_id,
                                "next_gate_id": gid,
                                "job_id": jid,
                                "existing_state": "PENDING_AUDIT_EVIDENCE",
                                "duplicate_prevented": True,
                                "published": False,
                                "runtime_state": runtime_state,
                                "production_allowed": False,
                                "production_touched": False,
                            }
                        runtime_state = _persist(
                            "STOP", last_gate=current_gate_id, next_gate=gid,
                            last_job=jid, hop_cnt=len(certified_gate_ids),
                        )
                        return {
                            "action": "STOP",
                            "status": "PREDECESSOR_FAILED",
                            "reason": "PACKAGE_GATE_FAILED_OR_REJECTED",
                            "chain_id": chain_id,
                            "gate_id": proof["gate_id"],
                            "authorization_id": proof["authorization_id"],
                            "package_digest": proof["package_digest"],
                            "failed_gate_id": gid,
                            "failed_job_id": jid,
                            "published": False,
                            "runtime_state": runtime_state,
                            "production_allowed": False,
                            "production_touched": False,
                        }
                    if chosen_state in {"PENDING", "PROCESSING", "DONE"}:
                        runtime_state = _persist(
                            "WAIT", last_gate=current_gate_id, next_gate=gid,
                            last_job=jid, hop_cnt=len(certified_gate_ids),
                        )
                        return {
                            "action": "WAIT",
                            "status": "WAIT",
                            "reason": "GATE_IN_FLIGHT_OR_PENDING_CERTIFICATION",
                            "chain_id": chain_id,
                            "gate_id": proof["gate_id"],
                            "authorization_id": proof["authorization_id"],
                            "package_digest": proof["package_digest"],
                            "scope_digest": proof["scope_digest"],
                            "package_execution_enabled": True,
                            "current_gate_id": current_gate_id,
                            "next_gate_id": gid,
                            "job_id": jid,
                            "existing_state": chosen_state,
                            "duplicate_prevented": True,
                            "published": False,
                            "runtime_state": runtime_state,
                            "production_allowed": False,
                            "production_touched": False,
                        }
                    runtime_state = _persist(
                        "STOP", last_gate=current_gate_id, next_gate=gid,
                        last_job=jid, hop_cnt=len(certified_gate_ids),
                    )
                    return {
                        "action": "STOP",
                        "status": "REJECTED",
                        "reason": "PACKAGE_GATE_FAILED_OR_REJECTED",
                        "chain_id": chain_id,
                        "gate_id": proof["gate_id"],
                        "authorization_id": proof["authorization_id"],
                        "package_digest": proof["package_digest"],
                        "failed_gate_id": gid,
                        "failed_job_id": jid,
                        "published": False,
                        "runtime_state": runtime_state,
                        "production_allowed": False,
                        "production_touched": False,
                    }
                next_gate_id = gid
                next_job_id = jid
                break

            if next_gate_id is None:
                runtime_state = _persist(
                    "COMPLETE", last_gate=current_gate_id, next_gate=None,
                    last_job=prior.get("last_job_id"), hop_cnt=len(certified_gate_ids),
                )
                return {
                    "action": "COMPLETE",
                    "status": "COMPLETE",
                    "reason": "ALL_PACKAGE_GATES_CERTIFIED",
                    "chain_id": chain_id,
                    "gate_id": proof["gate_id"],
                    "authorization_id": proof["authorization_id"],
                    "package_digest": proof["package_digest"],
                    "scope_digest": proof["scope_digest"],
                    "package_execution_enabled": True,
                    "current_gate_id": current_gate_id,
                    "next_gate_id": None,
                    "certified_gate_ids": certified_gate_ids,
                    "all_gates_certified": True,
                    "published": False,
                    "runtime_state": runtime_state,
                    "production_allowed": False,
                    "production_touched": False,
                }

            retry_counts = dict(prior.get("retry_counts") or {})
            hop = revalidate_signed_package_hop_authorization(
                ref,
                domain=clean_domain,
                successor_gate_id=next_gate_id,
                repo_root=rroot,
                state_root=qroot,
                expected_package_digest=proof["package_digest"],
                expected_job_id=next_job_id,
                hop_count=len(certified_gate_ids),
                retry_count=int(retry_counts.get(next_gate_id, 0)),
                consecutive_failures=int(prior.get("consecutive_failures") or 0),
                identity_resolver=identity_resolver,
                now_utc=now,
            )
            if hop.get("authorized") is not True:
                runtime_state = _persist(
                    "STOP", last_gate=current_gate_id, next_gate=next_gate_id,
                    last_job=next_job_id, hop_cnt=len(certified_gate_ids),
                )
                return {
                    "action": "STOP",
                    "status": "DENIED",
                    "reason": str(hop.get("reason") or "PACKAGE_HOP_DENIED"),
                    "chain_id": chain_id,
                    "gate_id": proof["gate_id"],
                    "authorization_id": proof["authorization_id"],
                    "package_digest": proof["package_digest"],
                    "scope_digest": proof["scope_digest"],
                    "package_execution_enabled": True,
                    "current_gate_id": current_gate_id,
                    "next_gate_id": next_gate_id,
                    "job_id": next_job_id,
                    "published": False,
                    "runtime_state": runtime_state,
                    "production_allowed": False,
                    "production_touched": False,
                }

            target_gate = gates_by_id[next_gate_id]
            job = json.loads(json.dumps(target_gate["job_template"], ensure_ascii=False))
            job["schema"] = "edarsahub.worker-job.v2"
            job["job_id"] = next_job_id
            job["target_repo"] = "rbalam/EDARSA_HUB"
            job["target_branch"] = "Edarsahub_Desarrollo"
            job["production_allowed"] = False
            job["human_summary_language"] = "es"
            job["authorization_ref"] = hop["authorization_id"]
            job["base_sha"] = hop["target_sha"]
            job["requester"] = {
                "email": hop["actor_email"],
                "project": "EDARSAHUB",
                "chat": "signed-package-orchestrator",
                "source": "edarsahub-signed-package-aap06c2",
            }
            sched = dict(job.get("scheduling") or {}) if isinstance(job.get("scheduling"), Mapping) else {}
            sched["project_id"] = "EDARSAHUB"
            sched["bounded_context"] = clean_domain
            c_doms = list(sched.get("conflict_domains") or ())
            for req_cd in ("GLOBAL_GIT_WRITER", clean_domain):
                if req_cd not in c_doms:
                    c_doms.append(req_cd)
            sched["conflict_domains"] = c_doms
            job["scheduling"] = sched
            job["signed_package_binding"] = {
                "schema": "edarsahub.signed-package-binding.v1",
                "authorization_id": hop["authorization_id"],
                "gate_id": hop["gate_id"],
                "package_digest": hop["package_digest"],
                "scope_digest": hop["scope_digest"],
                "chain_id": chain_id,
                "target_gate_id": next_gate_id,
                "target_job_id": next_job_id,
                "actions_sha256": hop["signed_actions_sha256"],
                "checks_sha256": hop["signed_checks_sha256"],
                "base_head_sha": hop["base_head_sha"],
                "verified_target_sha": hop["target_sha"],
                "predecessor_job_ids": list(hop["predecessor_job_ids"]),
                "verified_commit_order": list(hop["verified_commit_order"]),
            }

            try:
                from tools.mirror_sync import gate_chain_publisher as gcp_mod
                from tools.mirror_sync import universal_job_bridge as ujb_mod
            except ModuleNotFoundError:
                import gate_chain_publisher as gcp_mod
                import universal_job_bridge as ujb_mod

            try:
                validated_job = gcp_mod.validate_template(job)
            except Exception as exc:
                runtime_state = _persist(
                    "STOP", last_gate=current_gate_id, next_gate=next_gate_id,
                    last_job=next_job_id, hop_cnt=len(certified_gate_ids),
                    decision_rec=hop["policy_decision"],
                )
                return {
                    "action": "STOP",
                    "status": "INVALID_TEMPLATE",
                    "reason": f"PACKAGE_JOB_TEMPLATE_INVALID:{exc}",
                    "chain_id": chain_id,
                    "gate_id": proof["gate_id"],
                    "authorization_id": proof["authorization_id"],
                    "package_digest": proof["package_digest"],
                    "next_gate_id": next_gate_id,
                    "job_id": next_job_id,
                    "published": False,
                    "runtime_state": runtime_state,
                    "production_allowed": False,
                    "production_touched": False,
                }

            prepub_errors = ujb_mod.validate_prepublish_contract(
                validated_job,
                repo_root=rroot,
                base_ref=hop["target_sha"],
            )
            if prepub_errors:
                runtime_state = _persist(
                    "STOP", last_gate=current_gate_id, next_gate=next_gate_id,
                    last_job=next_job_id, hop_cnt=len(certified_gate_ids),
                    decision_rec=hop["policy_decision"],
                )
                return {
                    "action": "STOP",
                    "status": "PREPUBLISH_CONTRACT_INVALID",
                    "reason": f"PREPUBLISH_CONTRACT_INVALID:{prepub_errors[0]}",
                    "chain_id": chain_id,
                    "gate_id": proof["gate_id"],
                    "authorization_id": proof["authorization_id"],
                    "package_digest": proof["package_digest"],
                    "next_gate_id": next_gate_id,
                    "job_id": next_job_id,
                    "published": False,
                    "runtime_state": runtime_state,
                    "production_allowed": False,
                    "production_touched": False,
                }

            if not publish_enabled:
                runtime_state = _persist(
                    "READY", last_gate=current_gate_id, next_gate=next_gate_id,
                    last_job=next_job_id, hop_cnt=len(certified_gate_ids),
                    decision_rec=hop["policy_decision"],
                )
                return {
                    "action": "READY",
                    "status": "PREFLIGHT_READY",
                    "reason": "SIGNED_PACKAGE_HOP_READY",
                    "chain_id": chain_id,
                    "gate_id": proof["gate_id"],
                    "authorization_id": proof["authorization_id"],
                    "package_digest": proof["package_digest"],
                    "scope_digest": proof["scope_digest"],
                    "package_execution_enabled": True,
                    "current_gate_id": current_gate_id,
                    "next_gate_id": next_gate_id,
                    "job_id": next_job_id,
                    "verified_commit_order": list(hop["verified_commit_order"]),
                    "certified_gate_ids": certified_gate_ids,
                    "all_gates_certified": False,
                    "published": False,
                    "duplicate_prevented": False,
                    "policy_decision": hop["policy_decision"],
                    "runtime_state": runtime_state,
                    "production_allowed": False,
                    "production_touched": False,
                }

            submit_fn = publisher_fn if callable(publisher_fn) else gcp_mod.submit
            pub_res = submit_fn(validated_job)
            if not isinstance(pub_res, Mapping):
                raise GateAuthorizationError("CANONICAL_PUBLISHER_INVALID_RESPONSE")
            pub_status = str(pub_res.get("status") or "").strip().upper()
            was_duplicate = pub_status == "EXISTS"
            was_published = pub_status in {"PUBLISHED", "SUBMITTED"}
            final_action = "WAIT" if was_duplicate else ("PUBLISHED" if was_published else "STOP")
            runtime_state = _persist(
                final_action,
                last_gate=current_gate_id,
                next_gate=next_gate_id,
                last_job=str(pub_res.get("job_id") or next_job_id),
                hop_cnt=len(certified_gate_ids),
                decision_rec=hop["policy_decision"],
            )
            return {
                "action": final_action,
                "status": pub_status or final_action,
                "reason": "NEXT_JOB_ALREADY_EXISTS" if was_duplicate else ("SIGNED_PACKAGE_HOP_PUBLISHED" if was_published else f"PUBLISHER_STATUS:{pub_status or 'UNKNOWN'}"),
                "chain_id": chain_id,
                "gate_id": proof["gate_id"],
                "authorization_id": proof["authorization_id"],
                "package_digest": proof["package_digest"],
                "scope_digest": proof["scope_digest"],
                "package_execution_enabled": True,
                "current_gate_id": current_gate_id,
                "next_gate_id": next_gate_id,
                "job_id": str(pub_res.get("job_id") or next_job_id),
                "verified_commit_order": list(hop["verified_commit_order"]),
                "certified_gate_ids": certified_gate_ids,
                "all_gates_certified": False,
                "published": was_published,
                "duplicate_prevented": was_duplicate,
                "publication_channel": "gate_chain_publisher.submit",
                "publish_result": {k: v for k, v in pub_res.items() if k != "template"},
                "policy_decision": hop["policy_decision"],
                "runtime_state": runtime_state,
                "production_allowed": False,
                "production_touched": False,
            }
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def revalidate_gate_authorization_for_administration(
    authorization_ref: str,
    *,
    domain: str,
    administrative_scope: Mapping[str, Any],
    current_user: Mapping[str, Any] | None,
    state_root: Path | None = None,
    identity_resolver: Any = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Verify least-privilege administrative consent without invoking handoff preflight.

    Handoff execution validates live evidence separately. Keeping that call out of
    this verifier prevents recursive authorization and keeps scope checks explicit.
    """
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    try:
        actor = _validate_authorized_actor_identity(current_user, identity_resolver=identity_resolver)
        clean_domain = str(domain or "").strip().upper()
        if not clean_domain or clean_domain == "*" or "PRODUCTION" in clean_domain or "PRODUCCION" in clean_domain:
            raise GateAuthorizationError("AUTHORIZATION_DOMAIN_INVALID")
        info = inspect_gate_authorization(authorization_ref, state_root=qroot, now_utc=now_utc)
        if not info.get("found") or not info.get("authorization_path"):
            raise GateAuthorizationError("GATE_AUTHORIZATION_NOT_FOUND")
        doc = _read_json_safe(Path(info["authorization_path"]))
        if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_GATE_AUTHORIZATION:
            raise GateAuthorizationError("GATE_AUTHORIZATION_NOT_FOUND")
        if str(authorization_ref or "").strip() not in {
            doc.get("gate_id"), doc.get("authorization_id"), doc.get("authorization_ref"),
        }:
            raise GateAuthorizationError("AUTHORIZATION_REFERENCE_MISMATCH")
        if (
            doc.get("authorization_class") != ADMINISTRATIVE_AUTHORIZATION_CLASS
            or doc.get("authorization_classes") != [ADMINISTRATIVE_AUTHORIZATION_CLASS]
            or doc.get("administrative_mutation_authorized") is not True
            or doc.get("mutation_authorized") is not False
            or has_sql_migration_authorization_markers(doc)
        ):
            raise GateAuthorizationError("ADMINISTRATIVE_AUTHORIZATION_CLASS_REQUIRED")
        if doc.get("production_allowed") is not False or doc.get("target_branch") != "Edarsahub_Desarrollo":
            raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")
        if doc.get("revoked") is not False:
            raise GateAuthorizationError("GATE_AUTHORIZATION_REVOKED")
        now = now_utc or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        granted = _parse_iso_utc_dt(doc.get("granted_at_utc"))
        expires = _parse_iso_utc_dt(doc.get("expires_at_utc"))
        ttl = doc.get("ttl_hours")
        if (
            type(ttl) is not int or not 1 <= ttl <= 24 or granted is None
            or expires is None or granted > now or expires <= now
            or not timedelta(0) < expires - granted <= timedelta(hours=ttl)
        ):
            raise GateAuthorizationError("ADMINISTRATIVE_AUTHORIZATION_EXPIRED_OR_TTL_INVALID")
        scope = doc.get("scope")
        if not isinstance(scope, Mapping) or scope.get("domains") != [clean_domain]:
            raise GateAuthorizationError("AUTHORIZATION_DOMAIN_MISMATCH")
        if (
            scope.get("allowed_paths") != [] or doc.get("source_sha256") != {}
            or doc.get("allowed_paths") not in (None, [])
            or doc.get("authorized_operations") != [ADMINISTRATIVE_SUPERSEDE_OPERATION]
            or doc.get("gate_package") is not None or doc.get("package_digest") is not None
        ):
            raise GateAuthorizationError("ADMINISTRATIVE_CODE_SCOPE_FORBIDDEN")
        identity = doc.get("authenticated_identity")
        if (
            not isinstance(identity, Mapping) or type(doc.get("sql_usuario_id")) is not int
            or doc["sql_usuario_id"] != actor["usuario_id"]
            or str(identity.get("id") or "") != str(actor["id"])
            or str(identity.get("email") or "").strip().lower() != actor["email"]
            or str(doc.get("granted_by") or "").strip().lower() != actor["email"]
        ):
            raise GateAuthorizationError("AUTHORIZATION_IDENTITY_MISMATCH")
        requested_scope = _normalize_administrative_scope(administrative_scope)
        approved_scope = _normalize_administrative_scope(doc.get("administrative_scope"))
        if requested_scope != approved_scope or doc.get("administrative_scope") != approved_scope:
            raise GateAuthorizationError("ADMINISTRATIVE_SCOPE_MISMATCH")
        if not re.fullmatch(r"[0-9a-f]{40}", str(doc.get("base_head_sha") or "")) or not doc.get("verification_tests"):
            raise GateAuthorizationError("ADMINISTRATIVE_VERIFICATION_METADATA_INVALID")
        digest = compute_authorization_scope_digest(
            domain=clean_domain, gate_id=str(doc.get("gate_id") or ""),
            objective=str(doc.get("objective") or ""),
            authorized_operations=doc["authorized_operations"], allowed_paths=[], source_sha256={},
            base_head_sha=doc["base_head_sha"], ttl_hours=ttl,
            verification_tests=doc["verification_tests"], rollback_plan=doc.get("rollback_plan") or "",
            authorization_class=ADMINISTRATIVE_AUTHORIZATION_CLASS, administrative_scope=approved_scope,
        )
        if not hmac.compare_digest(digest, str(doc.get("scope_digest") or "")):
            raise GateAuthorizationError("CONSENT_SCOPE_MISMATCH")
        _verify_materialized_scoped_consent(
            doc, actor=actor, domain=clean_domain, digest=digest,
            authorization_class=ADMINISTRATIVE_AUTHORIZATION_CLASS,
            scope_field="administrative_scope", approved_scope=approved_scope,
            state_root=qroot, granted=granted, now=now,
        )
        return {
            "authorized": True, "reason": "ADMINISTRATIVE_AUTHORIZATION_VERIFIED",
            "authorization_id": doc["authorization_id"], "gate_id": doc["gate_id"],
            "authorization_class": ADMINISTRATIVE_AUTHORIZATION_CLASS,
            "administrative_scope": approved_scope, "scope_digest": digest,
            "expires_at_utc": doc["expires_at_utc"], "production_allowed": False,
        }
    except (GateAuthorizationError, TypeError, ValueError, KeyError, AttributeError) as exc:
        return {"authorized": False, "reason": str(exc), "production_allowed": False}


def revalidate_gate_authorization_for_sql_migration(
    authorization_ref: str,
    *,
    domain: str,
    migration_path: str,
    migration_sha256: str,
    preflight_audit_profile: str,
    post_audit_profile: str,
    expected_base_head_sha: str | None = None,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Verify a human-approved SQL grant and both versioned files without SQL I/O.

    The returned base_head_sha is the verified execution HEAD. The original
    signed HEAD remains approved_base_head_sha; unrelated descendant commits
    never rewrite that consent. Caller identity/RBAC remain ingress duties.
    """
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    rroot = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
    try:
        clean_domain = str(domain or "").strip().upper()
        if not clean_domain or clean_domain == "*" or "PRODUCTION" in clean_domain or "PRODUCCION" in clean_domain:
            raise GateAuthorizationError("AUTHORIZATION_DOMAIN_INVALID")
        info = inspect_gate_authorization(authorization_ref, state_root=qroot, now_utc=now_utc)
        if not info.get("found") or not info.get("authorization_path"):
            raise GateAuthorizationError("GATE_AUTHORIZATION_NOT_FOUND")
        doc = _read_json_safe(Path(info["authorization_path"]))
        if not isinstance(doc, Mapping) or doc.get("schema") != SCHEMA_GATE_AUTHORIZATION:
            raise GateAuthorizationError("GATE_AUTHORIZATION_NOT_FOUND")
        if not isinstance(doc.get("gate_id"), str) or not doc["gate_id"] or doc["gate_id"] != _safe_id(doc["gate_id"]):
            raise GateAuthorizationError("AUTHORIZATION_GATE_ID_INVALID")
        if str(authorization_ref or "").strip() not in {
            doc.get("gate_id"), doc.get("authorization_id"), doc.get("authorization_ref"),
        }:
            raise GateAuthorizationError("AUTHORIZATION_REFERENCE_MISMATCH")
        if (
            doc.get("authorization_class") != SQL_MIGRATION_AUTHORIZATION_CLASS
            or doc.get("authorization_classes") != [SQL_MIGRATION_AUTHORIZATION_CLASS]
            or doc.get("sql_migration_authorized") is not True
            or doc.get("mutation_authorized") is not False
            or doc.get("administrative_mutation_authorized") is not False
            or has_administrative_authorization_markers(doc)
        ):
            raise GateAuthorizationError("SQL_MIGRATION_AUTHORIZATION_CLASS_REQUIRED")
        if doc.get("production_allowed") is not False or doc.get("target_branch") != "Edarsahub_Desarrollo":
            raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")
        if doc.get("revoked") is not False:
            raise GateAuthorizationError("GATE_AUTHORIZATION_REVOKED")
        now = now_utc or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        granted = _parse_iso_utc_dt(doc.get("granted_at_utc"))
        expires = _parse_iso_utc_dt(doc.get("expires_at_utc"))
        ttl = doc.get("ttl_hours")
        if (
            type(ttl) is not int or not 1 <= ttl <= 168 or granted is None
            or expires is None or granted > now or expires <= now
            or not timedelta(0) < expires - granted <= timedelta(hours=ttl)
        ):
            raise GateAuthorizationError("SQL_MIGRATION_AUTHORIZATION_EXPIRED_OR_TTL_INVALID")
        scope = doc.get("scope")
        if not isinstance(scope, Mapping) or scope.get("domains") != [clean_domain]:
            raise GateAuthorizationError("AUTHORIZATION_DOMAIN_MISMATCH")
        if (
            set(scope) != {"domains", "allowed_paths"}
            or doc.get("authorized_operations") != [SQL_MIGRATION_AUTHORIZATION_CLASS]
            or doc.get("gate_package") is not None or doc.get("package_digest") is not None
        ):
            raise GateAuthorizationError("SQL_MIGRATION_OPERATION_FORBIDDEN")
        approved_scope = _normalize_sql_migration_scope(doc.get("sql_migration_scope"))
        if any(approved_scope[key] != value for key, value in {
            "migration_path": migration_path, "migration_sha256": migration_sha256,
            "preflight_audit_profile": preflight_audit_profile, "post_audit_profile": post_audit_profile,
        }.items()):
            raise GateAuthorizationError("SQL_MIGRATION_SCOPE_MISMATCH")
        if doc.get("allowed_paths") not in (None, scope.get("allowed_paths")):
            raise GateAuthorizationError("SQL_MIGRATION_FILE_SCOPE_MISMATCH")
        identity = doc.get("authenticated_identity")
        if (
            not isinstance(identity, Mapping) or type(doc.get("sql_usuario_id")) is not int
            or doc["sql_usuario_id"] <= 0 or not str(identity.get("id") or "").strip()
            or not str(identity.get("auth_source") or "").strip()
            or not isinstance(identity.get("email"), str) or "@" not in identity["email"]
            or identity["email"] != identity["email"].strip().lower()
            or identity["email"] in _AUTH_SYNTHETIC_EMAILS or doc.get("granted_by") != identity["email"]
        ):
            raise GateAuthorizationError("AUTHORIZATION_IDENTITY_MISMATCH")
        actor = {"usuario_id": doc["sql_usuario_id"], "email": identity["email"]}
        digest = compute_authorization_scope_digest(
            domain=clean_domain, gate_id=str(doc.get("gate_id") or ""),
            objective=str(doc.get("objective") or ""), authorized_operations=doc["authorized_operations"],
            allowed_paths=scope["allowed_paths"], source_sha256=doc.get("source_sha256"),
            base_head_sha=str(doc.get("base_head_sha") or ""), ttl_hours=ttl,
            verification_tests=doc.get("verification_tests") or (), rollback_plan=doc.get("rollback_plan") or "",
            authorization_class=SQL_MIGRATION_AUTHORIZATION_CLASS, sql_migration_scope=approved_scope,
        )
        if not hmac.compare_digest(digest, str(doc.get("scope_digest") or "")):
            raise GateAuthorizationError("CONSENT_SCOPE_MISMATCH")
        _verify_materialized_scoped_consent(
            doc, actor=actor, domain=clean_domain, digest=digest,
            authorization_class=SQL_MIGRATION_AUTHORIZATION_CLASS,
            scope_field="sql_migration_scope", approved_scope=approved_scope,
            state_root=qroot, granted=granted, now=now, require_human_request=True,
        )
        _, _, _, approved_head, live_head = _validate_sql_migration_repository_scope(
            scope=approved_scope, domain=clean_domain,
            allowed_paths=scope["allowed_paths"], source_sha256=doc["source_sha256"],
            verification_tests=doc.get("verification_tests"), base_head_sha=doc["base_head_sha"],
            repo_root=rroot, expected_base_head_sha=expected_base_head_sha,
        )
        # A different request key, alias or unrelated HEAD cannot mint another
        # migration job under the same exact authorization. Existing queue
        # duplicate controls remain the only publication/consumption mechanism.
        job_basis = {"gate_id": _safe_id(doc["gate_id"]), "scope_digest": digest}
        expected_job_id = "SQL-AUTH-" + hashlib.sha256(
            json.dumps(job_basis, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:24].upper()
        return {
            "authorized": True, "reason": "SQL_MIGRATION_AUTHORIZATION_VERIFIED",
            "authorization_id": doc["authorization_id"], "gate_id": doc["gate_id"],
            "authorization_class": SQL_MIGRATION_AUTHORIZATION_CLASS,
            "expected_job_id": expected_job_id,
            "sql_migration_scope": approved_scope, "scope_digest": digest,
            "base_head_sha": live_head, "approved_base_head_sha": approved_head,
            "authorized_actor_email": actor["email"], "sql_usuario_id": actor["usuario_id"],
            "expires_at_utc": doc["expires_at_utc"], "production_allowed": False,
        }
    except (GateAuthorizationError, TypeError, ValueError, KeyError, AttributeError, OSError, subprocess.SubprocessError) as exc:
        return {"authorized": False, "reason": str(exc), "production_allowed": False}


def revalidate_gate_authorization_for_mutation(
    authorization_ref: str,
    *,
    domain: str,
    requested_paths: list[str] | tuple[str, ...] | set[str] = (),
    requested_operations: list[str] | tuple[str, ...] | set[str] = (),
    expected_base_head_sha: str | None = None,
    expected_after_sha256: Mapping[str, str] | None = None,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    verify_live_sha: bool = False,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Fail-closed revalidation executed before publish, before execute, and before integrate."""
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    rroot = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
    ref = str(authorization_ref or "").strip()
    dom = str(domain or "").strip().upper()
    if not ref:
        return {"authorized": False, "reason": "AUTHORIZATION_REF_REQUIRED", "production_touched": False}
    if not dom or dom == "*" or "PRODUCTION" in dom or "PRODUCCION" in dom:
        return {"authorized": False, "reason": "AUTHORIZATION_DOMAIN_INVALID", "production_touched": False}

    info = inspect_gate_authorization(ref, state_root=qroot, now_utc=now_utc)
    if not info.get("found") or not info.get("authorization_path"):
        return {"authorized": False, "reason": "GATE_AUTHORIZATION_NOT_FOUND", "production_touched": False}
    doc = _read_json_safe(Path(info["authorization_path"]))
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_GATE_AUTHORIZATION:
        return {"authorized": False, "reason": "GATE_AUTHORIZATION_NOT_FOUND", "production_touched": False}
    if doc.get("production_allowed") is not False:
        return {"authorized": False, "reason": "PRODUCTION_FORBIDDEN", "production_touched": False}
    if doc.get("revoked") is True:
        return {"authorized": False, "reason": "AUTHORIZATION_REVOKED", "production_touched": False}

    ver = verify_gate_authorization(
        str(doc.get("gate_id") or ""),
        domain=dom,
        required_class="DEVELOPMENT_MUTATION",
        mutation_class="CODE_MUTATION",
        state_root=qroot,
        now_utc=now_utc,
    )
    if ver.get("authorized") is not True:
        return {
            "authorized": False,
            "reason": str(ver.get("reason") or "AUTHORIZATION_DENIED"),
            "gate_id": doc.get("gate_id"),
            "authorization_id": doc.get("authorization_id"),
            "production_touched": False,
        }

    allowed_paths = {
        str(p).strip().lstrip("./")
        for p in ((doc.get("scope") or {}).get("allowed_paths") or ())
        if str(p).strip()
    }
    req_paths = {str(p).strip().lstrip("./") for p in requested_paths if str(p).strip()}
    if allowed_paths and req_paths and not req_paths.issubset(allowed_paths):
        unauthorized = sorted(req_paths - allowed_paths)
        return {
            "authorized": False,
            "reason": f"AUTHORIZATION_PATH_NOT_ALLOWED:{unauthorized[0]}",
            "gate_id": doc.get("gate_id"),
            "authorization_id": doc.get("authorization_id"),
            "production_touched": False,
        }

    allowed_ops = {str(op).strip() for op in (doc.get("authorized_operations") or ()) if str(op).strip()}
    req_ops = {str(op).strip() for op in requested_operations if str(op).strip()}
    if allowed_ops and req_ops and not req_ops.issubset(allowed_ops):
        bad_ops = sorted(req_ops - allowed_ops)
        return {
            "authorized": False,
            "reason": f"AUTHORIZATION_OPERATION_NOT_ALLOWED:{bad_ops[0]}",
            "gate_id": doc.get("gate_id"),
            "authorization_id": doc.get("authorization_id"),
            "production_touched": False,
        }

    auth_head = str(doc.get("base_head_sha") or "").strip().lower()
    if expected_base_head_sha:
        execution_head = str(expected_base_head_sha).strip().lower()
        def deny_base(reason: str) -> dict[str, Any]:
            return {
                "authorized": False,
                "reason": reason,
                "gate_id": doc.get("gate_id"),
                "authorization_id": doc.get("authorization_id"),
                "production_touched": False,
            }
        if not re.fullmatch(r"[0-9a-f]{40}", auth_head) or not re.fullmatch(r"[0-9a-f]{40}", execution_head) or not allowed_paths:
            return deny_base("AUTHORIZATION_BASE_HEAD_MISMATCH")
        try:
            changed = _git_diff_names_between(rroot, auth_head, execution_head)
            if changed is None:
                return deny_base("AUTHORIZATION_BASE_HEAD_MISMATCH")
            if changed & allowed_paths:
                return deny_base("AUTHORIZATION_SCOPE_CHANGED_SINCE_APPROVAL")
            bound = doc.get("source_sha256")
            if not isinstance(bound, Mapping):
                return deny_base("AUTHORIZATION_SOURCE_SHA256_REQUIRED")
            # Verify committed originals, never the job's modified worktree.
            for rel in sorted(allowed_paths):
                tree = subprocess.run(
                    ["git", "-C", str(rroot), "ls-tree", "-z", execution_head, "--", rel],
                    capture_output=True, check=False, timeout=15,
                )
                if tree.returncode != 0:
                    return deny_base("AUTHORIZATION_HEAD_UNVERIFIABLE")
                expected = bound.get(rel)
                if not tree.stdout:
                    if expected:
                        return deny_base(f"AUTHORIZATION_SOURCE_FILE_MISSING:{rel}")
                    continue
                if not expected or not re.fullmatch(r"[0-9a-f]{64}", str(expected)):
                    return deny_base(f"AUTHORIZATION_SOURCE_SHA256_REQUIRED:{rel}")
                if not tree.stdout.startswith((b"100644 blob ", b"100755 blob ")):
                    return deny_base(f"AUTHORIZATION_SOURCE_FILE_INVALID:{rel}")
                blob = subprocess.run(
                    ["git", "-C", str(rroot), "show", f"{execution_head}:{rel}"],
                    capture_output=True, check=False, timeout=15,
                )
                if blob.returncode != 0 or hashlib.sha256(blob.stdout).hexdigest() != str(expected):
                    return deny_base(f"AUTHORIZATION_SOURCE_SHA256_STALE:{rel}")
        except (OSError, subprocess.SubprocessError):
            return deny_base("AUTHORIZATION_HEAD_UNVERIFIABLE")

    if verify_live_sha:
        bound_shas = doc.get("source_sha256")
        after_map = expected_after_sha256 if isinstance(expected_after_sha256, Mapping) else {}
        if isinstance(bound_shas, Mapping):
            for rel, expected_sha in bound_shas.items():
                if req_paths and rel not in req_paths:
                    continue
                target = rroot / rel
                if not target.is_file():
                    return {
                        "authorized": False,
                        "reason": f"AUTHORIZATION_SOURCE_FILE_MISSING:{rel}",
                        "gate_id": doc.get("gate_id"),
                        "authorization_id": doc.get("authorization_id"),
                        "production_touched": False,
                    }
                expected_low = str(expected_sha).strip().lower()
                actual_sha = hashlib.sha256(target.read_bytes()).hexdigest()
                if actual_sha != expected_low:
                    # Fail-closed staged-target reconciliation: if the shared checkout already holds
                    # the exact expected post-mutation target bytes (expected_after_sha256[rel]),
                    # allow ONLY when committed HEAD:<rel> STILL matches the authorized source_sha256.
                    target_after = str(after_map.get(rel) or "").strip().lower()
                    head_matches_source = False
                    if (
                        target_after
                        and re.fullmatch(r"[0-9a-f]{64}", target_after)
                        and actual_sha == target_after
                        and (rroot / ".git").exists()
                    ):
                        try:
                            blob = subprocess.run(
                                ["git", "-C", str(rroot), "cat-file", "blob", f"HEAD:{rel}"],
                                capture_output=True,
                                check=False,
                                timeout=10,
                            )
                            head_matches_source = (
                                blob.returncode == 0
                                and hashlib.sha256(blob.stdout).hexdigest() == expected_low
                            )
                        except (OSError, subprocess.SubprocessError):
                            head_matches_source = False
                    if not head_matches_source:
                        return {
                            "authorized": False,
                            "reason": f"AUTHORIZATION_SOURCE_SHA256_STALE:{rel}",
                            "gate_id": doc.get("gate_id"),
                            "authorization_id": doc.get("authorization_id"),
                            "production_touched": False,
                        }

    return {
        "authorized": True,
        "reason": "AUTHORIZED",
        "gate_id": doc.get("gate_id"),
        "authorization_id": doc.get("authorization_id"),
        "expires_at_utc": doc.get("expires_at_utc"),
        "production_touched": False,
    }


def _extract_job_requested_paths(payload: Mapping[str, Any]) -> list[str]:
    paths: set[str] = set()
    for action in payload.get("actions") or ():
        if isinstance(action, Mapping):
            p = str(action.get("path") or "").strip()
            if p:
                paths.add(p)
    return sorted(paths)


def _git_diff_names_between(repo_root: Path, base_sha: str, target_ref: str = "HEAD") -> set[str] | None:
    if not base_sha or len(base_sha) != 40:
        return None
    anc = subprocess.run(
        ["git", "-C", str(repo_root), "merge-base", "--is-ancestor", base_sha, target_ref],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    if anc.returncode != 0:
        return None
    diff = subprocess.run(
        ["git", "-C", str(repo_root), "diff", "--name-only", f"{base_sha}..{target_ref}"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    if diff.returncode != 0:
        return None
    return {ln.strip() for ln in (diff.stdout or "").splitlines() if ln.strip()}


def scan_resumable_concurrency_blocked_objectives(
    *,
    repo_root: Path | None = None,
    state_root: Path | None = None,
    max_age_seconds: int = 86400 * 7,
    now_epoch: float | None = None,
) -> list[dict[str, Any]]:
    """Find recent terminal results blocked strictly by multiagent concurrency/dirty worktree."""
    root = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
    qroot = state_root or (root / ".git" / "universal-worker-queue")
    now_ts = float(now_epoch if now_epoch is not None else time.time())
    results_dir = qroot / "results"
    drafts_dir = qroot / "drafts"
    if not results_dir.is_dir():
        return []

    # Collect existing resumed_from_job_id links and active pending/processing stems
    active_ids = (
        {p.stem for p in (qroot / "pending").glob("*.json")}
        | {p.stem for p in (qroot / "processing").glob("*.json")}
    )
    resumed_parents: set[str] = set()
    for p in list(drafts_dir.glob("*.json")) + list(results_dir.glob("*.json")):
        if "-RESUME-" in p.stem:
            parent = p.stem.split("-RESUME-", 1)[0]
            resumed_parents.add(parent)

    candidates: list[dict[str, Any]] = []
    for rp in sorted(results_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            age = now_ts - rp.stat().st_mtime
        except OSError:
            continue
        if age > max_age_seconds:
            continue
        res = _read_json_safe(rp)
        if not isinstance(res, dict):
            continue
        status = str(res.get("status") or "").strip().upper()
        if status not in CONCURRENCY_BLOCKED_STATUSES:
            continue
        if str(res.get("certification") or "").strip().upper().startswith("CERTIFIED"):
            continue
        if res.get("production_touched") is not False:
            continue
        jid = str(res.get("job_id") or rp.stem).strip()
        if not jid or "-RESUME-" in jid:
            continue
        draft_path = drafts_dir / f"{jid}.json"
        if not draft_path.is_file():
            continue
        if jid in active_ids or any(a.startswith(f"{jid}-RESUME-") for a in active_ids):
            continue
        candidates.append({
            "job_id": jid,
            "blocked_status": status,
            "completed_at_utc": res.get("completed_at_utc"),
            "base_sha": res.get("execution_base_sha") or res.get("base_sha") or res.get("local_at_start") or res.get("remote_at_start") or "",
            "already_has_resume": jid in resumed_parents,
            "draft_path": str(draft_path),
            "production_touched": False,
        })
    return candidates


def resume_authorized_concurrency_blocked_objective(
    source_job_id: str,
    *,
    repo_root: Path | None = None,
    state_root: Path | None = None,
    circuit_state_dir: Path | None = None,
    authorization_context: Mapping[str, Any] | None = None,
    authorized_resume_job_ids: set[str] | None = None,
    git_state_override: Mapping[str, Any] | None = None,
    submit_fn: Any = None,
    now_epoch: float | None = None,
) -> dict[str, Any]:
    """Fail-closed idempotent resumption of an explicitly authorized concurrency-blocked job."""
    root = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
    qroot = state_root or (root / ".git" / "universal-worker-queue")
    now_ts = float(now_epoch if now_epoch is not None else time.time())
    cb_dir = circuit_state_dir or (qroot / "maintenance" / "circuit_breakers")

    result_path = qroot / "results" / f"{source_job_id}.json"
    draft_path = qroot / "drafts" / f"{source_job_id}.json"
    source_result = _read_json_safe(result_path)
    payload = _read_json_safe(draft_path)
    if not isinstance(source_result, dict) or not isinstance(payload, dict):
        return {"resumed": False, "action": "ESCALATE_MISSING_ARTIFACT", "reason": "SOURCE_RESULT_OR_DRAFT_MISSING", "source_job_id": source_job_id, "production_touched": False}

    blocked_status = str(source_result.get("status") or "").strip().upper()
    if blocked_status not in CONCURRENCY_BLOCKED_STATUSES:
        return {"resumed": False, "action": "SKIP_NOT_CONCURRENCY_BLOCKED", "reason": f"STATUS_NOT_RESUMABLE:{blocked_status}", "source_job_id": source_job_id, "production_touched": False}
    if payload.get("production_allowed") is not False:
        return {"resumed": False, "action": "ESCALATE_POLICY", "reason": "PRODUCTION_FORBIDDEN", "source_job_id": source_job_id, "production_touched": False}

    # Explicit revocation check always fails closed
    if isinstance(authorization_context, Mapping) and authorization_context.get("revoked") is True:
        return {"resumed": False, "action": "ESCALATE_POLICY", "reason": "AUTHORIZATION_REVOKED", "source_job_id": source_job_id, "production_touched": False}

    # Contract & requester validation
    validation_errors = job_bridge.validate(payload)
    if validation_errors:
        return {"resumed": False, "action": "ESCALATE_CONTRACT", "reason": "INVALID_DRAFT_CONTRACT:" + ",".join(validation_errors[:5]), "source_job_id": source_job_id, "production_touched": False}
    requester = payload.get("requester")
    req_email = str(requester.get("email") or "").strip().lower() if isinstance(requester, Mapping) else ""
    if not req_email or "@" not in req_email:
        return {"resumed": False, "action": "ESCALATE_RBAC", "reason": "REQUESTER_IDENTITY_MISSING", "source_job_id": source_job_id, "production_touched": False}

    mode = str(payload.get("mode") or "MUTATION").strip().upper()
    req_paths = _extract_job_requested_paths(payload)

    # Non-READ_ONLY mutations require explicit traceable authorization (inline, active materialized Gate, or explicit authorized_resume_job_ids)
    effective_auth = authorization_context
    if mode != "READ_ONLY":
        explicit_id_ok = bool(authorized_resume_job_ids and source_job_id in authorized_resume_job_ids)
        dom = str((payload.get("scheduling") or {}).get("bounded_context") or "WORKER_CONTROL_PLANE").strip().upper()
        if effective_auth is None:
            effective_auth = resolve_active_domain_authorization(
                dom,
                state_root=qroot,
                required_class="DEVELOPMENT_MUTATION",
                requested_paths=req_paths,
            )
        auth_ok = False
        auth_reason = "EXPLICIT_MUTATION_AUTHORIZATION_REQUIRED"
        if isinstance(effective_auth, Mapping) and effective_auth:
            gate_spec = {
                "gate_id": f"RESUME-{source_job_id[:36]}",
                "mutation_class": "CODE_MUTATION",
                "authorization_class": "DEVELOPMENT_MUTATION",
                "require_traceable_authorization": True,
                "production_allowed": False,
                "required_scope": {"domain": [dom]},
            }
            auth_ok, auth_reason = policy_ctrl.evaluate_gate_authorization(
                gate_spec,
                authorization_classes=effective_auth.get("authorization_classes") or (),
                authorization_context=effective_auth,
            )
            if auth_ok:
                allowed_paths = {
                    str(p).strip().lstrip("./")
                    for p in ((effective_auth.get("scope") or {}).get("allowed_paths") or ())
                    if str(p).strip()
                }
                if req_paths and allowed_paths:
                    norm_req = {str(p).strip().lstrip("./") for p in req_paths if str(p).strip()}
                    if not norm_req.issubset(allowed_paths):
                        auth_ok = False
                        auth_reason = "SCOPE_PATHS_OUTSIDE_GATE_AUTHORIZATION"
        if not auth_ok and not explicit_id_ok:
            return {"resumed": False, "action": "ESCALATE_POLICY", "reason": str(auth_reason), "source_job_id": source_job_id, "production_touched": False}

    # Check if already certified or already resumed up to max attempts
    existing_resumes = sorted(
        {
            p.stem
            for sub in ("drafts", "pending", "processing", "results", "published")
            for p in (qroot / sub).glob(f"{source_job_id}-RESUME-*.json")
        }
    )
    for r_id in existing_resumes:
        rp = qroot / "results" / f"{r_id}.json"
        if rp.is_file():
            rr = _read_json_safe(rp) or {}
            if str(rr.get("status") or "").upper() in {"INTEGRATED", "READ_ONLY_COMPLETE", "OPERATIONAL_COMPLETE"}:
                return {"resumed": False, "action": "ALREADY_SUPERSEDED_OR_RESUMED", "reason": f"EXISTING_SUCCESSOR:{r_id}", "source_job_id": source_job_id, "production_touched": False}
        if (qroot / "pending" / f"{r_id}.json").is_file() or (qroot / "processing" / f"{r_id}.json").is_file():
            return {"resumed": False, "action": "SKIP_RESUME_IN_FLIGHT", "reason": f"RESUME_IN_FLIGHT:{r_id}", "source_job_id": source_job_id, "production_touched": False}

    next_attempt = len(existing_resumes) + 1
    if next_attempt > MAX_CONCURRENCY_RESUMES_PER_JOB:
        return {"resumed": False, "action": "ESCALATE_MAX_RESUMES_EXCEEDED", "reason": f"MAX_CONCURRENCY_RESUMES_EXCEEDED:{MAX_CONCURRENCY_RESUMES_PER_JOB}", "source_job_id": source_job_id, "production_touched": False}

    # Circuit breaker + exponential backoff check
    cb_key = f"concurrency_resume:{source_job_id[:72]}"
    cb_prior = _read_json_safe(auto_loop._circuit_path(cb_key, state_dir=cb_dir)) or {}
    consec_fail = int(cb_prior.get("consecutive_failures") or 0)
    backoff_s = compute_exponential_backoff(consec_fail)
    circuit = auto_loop.evaluate_circuit_breaker(
        cb_key,
        max_failures=MAX_CONCURRENCY_RESUMES_PER_JOB,
        cooldown_seconds=max(120, backoff_s),
        now_epoch=now_ts,
        state_dir=cb_dir,
    )
    if not circuit.get("allow_attempt"):
        return {"resumed": False, "action": "CIRCUIT_OPEN", "reason": str(circuit.get("reason") or "CIRCUIT_OPEN"), "source_job_id": source_job_id, "production_touched": False}

    # Check live git concurrency state (either clean or isolated disjoint from local dirty)
    try:
        from tools.mirror_sync import git_divergence_guard as gdg
    except ModuleNotFoundError:
        import git_divergence_guard as gdg
    git_state = dict(git_state_override) if isinstance(git_state_override, Mapping) else gdg.inspect_repository(root, fetch=False)
    policy = gdg.mutation_policy(git_state, requested_paths=req_paths, isolated_worktree=(mode != "READ_ONLY"))
    if mode != "READ_ONLY" and not policy.get("allowed"):
        return {
            "resumed": False,
            "action": "DEFER_CONCURRENCY_STILL_ACTIVE",
            "reason": str(policy.get("reason") or "GIT_WORKTREE_NOT_CLEAN"),
            "scope_conflicts": policy.get("scope_conflicts") or [],
            "source_job_id": source_job_id,
            "production_touched": False,
        }

    # Scope drift check: if target files changed between original base_sha and current HEAD, fail closed!
    orig_base = str(payload.get("base_sha") or source_result.get("execution_base_sha") or source_result.get("local_at_start") or source_result.get("remote_at_start") or "").strip()
    current_head = str(git_state.get("remote_head") or git_state.get("local_head") or "").strip()
    if mode != "READ_ONLY" and orig_base and current_head and orig_base != current_head and req_paths:
        changed_since_base = _git_diff_names_between(root, orig_base, current_head)
        if changed_since_base is None:
            return {"resumed": False, "action": "ESCALATE_SCOPE_DRIFT", "reason": "RESUME_BLOCKED_BASE_NOT_ANCESTOR", "source_job_id": source_job_id, "production_touched": False}
        drift = sorted(changed_since_base & set(req_paths))
        if drift:
            return {
                "resumed": False,
                "action": "ESCALATE_SCOPE_DRIFT",
                "reason": "RESUME_BLOCKED_SCOPE_DRIFT",
                "drifted_paths": drift,
                "source_job_id": source_job_id,
                "production_touched": False,
            }

    resume_job_id = f"{source_job_id}-RESUME-{next_attempt}"
    resumed_payload = dict(payload)
    resumed_payload["job_id"] = resume_job_id
    if current_head and len(current_head) == 40:
        resumed_payload["base_sha"] = current_head
    resumed_payload["production_allowed"] = False
    meta = dict(resumed_payload.get("metadata") or {}) if isinstance(resumed_payload.get("metadata"), Mapping) else {}
    meta["resumed_from_job_id"] = source_job_id
    meta["resume_reason"] = blocked_status
    meta["resume_attempt"] = next_attempt
    resumed_payload["metadata"] = meta

    publisher = submit_fn or gcp.submit
    try:
        pub_out = publisher(resumed_payload, require_convergence=False)
    except Exception as exc:
        auto_loop.record_circuit_outcome(cb_key, certified_success=False, failure_class=f"RESUME_SUBMIT_EXC:{type(exc).__name__}", now_epoch=now_ts, state_dir=cb_dir)
        return {"resumed": False, "action": "RESUME_FAILED_RECORDED", "reason": f"SUBMIT_EXCEPTION:{type(exc).__name__}", "source_job_id": source_job_id, "resume_job_id": resume_job_id, "production_touched": False}

    pub_status = str((pub_out or {}).get("status") or "").strip().upper()
    if pub_status in {"SUBMITTED", "ALREADY_SUBMITTED", "PUBLISHED"}:
        auto_loop.record_circuit_outcome(cb_key, certified_success=True, now_epoch=now_ts, state_dir=cb_dir)
        return {
            "schema": SCHEMA_CONCURRENCY_RESUME,
            "resumed": True,
            "action": "RESUMED_VIA_CANONICAL_PUBLISHER",
            "source_job_id": source_job_id,
            "resume_job_id": resume_job_id,
            "publication_status": pub_status,
            "independent_certification_pending": True,
            "production_touched": False,
        }
    auto_loop.record_circuit_outcome(cb_key, certified_success=False, failure_class=f"RESUME_STATUS:{pub_status or 'UNKNOWN'}", now_epoch=now_ts, state_dir=cb_dir)
    return {
        "schema": SCHEMA_CONCURRENCY_RESUME,
        "resumed": False,
        "action": "RESUME_REJECTED",
        "source_job_id": source_job_id,
        "resume_job_id": resume_job_id,
        "publication_status": pub_status,
        "production_touched": False,
    }


def record_agent_session_interruption_incident(
    *,
    incident_id: str,
    interrupted_session_id: str,
    base_head_sha: str,
    checkpoint_ref: str,
    prepared_paths: list[str] | tuple[str, ...] = (),
    authorization_id: str | None = None,
    interrupted_command_class: str = "SESSION_INTERRUPTED",
    remediation_channel: str = "gate_chain_publisher.submit",
    status: str = "RECORDED",
    state_root: Path | None = None,
) -> dict[str, Any]:
    """Record a transversal, secret-free agent session interruption incident in canonical maintenance storage."""
    root = Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
    qroot = state_root or (root / ".git" / "universal-worker-queue")
    log_path = qroot / "maintenance" / SESSION_INTERRUPTION_INCIDENTS_FILENAME
    log_path.parent.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {
        "schema": SCHEMA_SESSION_INTERRUPTION,
        "incident_id": str(incident_id or "").strip(),
        "incident_class": "AGENT_SESSION_INTERRUPTION",
        "scope": "TRANSVERSAL",
        "interrupted_session_id": str(interrupted_session_id or "").strip(),
        "recorded_at_utc": utc_now(),
        "base_head_sha": str(base_head_sha or "").strip(),
        "checkpoint_ref": str(checkpoint_ref or "").strip(),
        "prepared_paths": sorted({str(p).strip().lstrip("./") for p in prepared_paths if str(p).strip()}),
        "authorization_id": str(authorization_id or "").strip() or None,
        "interrupted_command_class": str(interrupted_command_class or "SESSION_INTERRUPTED").strip(),
        "remediation_channel": str(remediation_channel or "gate_chain_publisher.submit").strip(),
        "non_destructive_preservation": True,
        "status": str(status or "RECORDED").strip().upper(),
        "production_touched": False,
    }
    if not record["incident_id"]:
        raise ValueError("SESSION_INTERRUPTION_INCIDENT_ID_REQUIRED")
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    return record


def list_agent_session_interruption_incidents(
    *,
    state_root: Path | None = None,
    limit: int = 25,
) -> list[dict[str, Any]]:
    """Return most recent transversal agent session interruption incidents (deduplicated by incident_id)."""
    root = Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
    qroot = state_root or (root / ".git" / "universal-worker-queue")
    log_path = qroot / "maintenance" / SESSION_INTERRUPTION_INCIDENTS_FILENAME
    if not log_path.is_file():
        return []
    by_id: dict[str, dict[str, Any]] = {}
    try:
        lines = log_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            item = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(item, dict):
            continue
        iid = str(item.get("incident_id") or "").strip()
        if iid:
            by_id[iid] = item
    ordered = sorted(
        by_id.values(),
        key=lambda x: str(x.get("recorded_at_utc") or ""),
        reverse=True,
    )
    return ordered[: max(1, int(limit))]


def evaluate_interrupted_objective_recovery(
    *,
    domain: str,
    checkpoint_path: Path,
    prepared_paths: list[str] | tuple[str, ...] = (),
    base_sha: str | None = None,
    production_allowed: bool = False,
    repo_root: Path | None = None,
    state_root: Path | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Evaluate fail-closed automatic recovery eligibility of an interrupted objective from persistent checkpoint + materialized authorization."""
    root = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
    qroot = state_root or (root / ".git" / "universal-worker-queue")
    norm_domain = str(domain or "").strip().upper()
    norm_paths = sorted({str(p).strip().lstrip("./") for p in prepared_paths if str(p).strip()})

    if production_allowed is not False:
        return {
            "schema": SCHEMA_INTERRUPTED_RECOVERY_EVAL,
            "recoverable": False,
            "action": "BLOCK_PRODUCTION_FORBIDDEN",
            "reason": "PRODUCTION_FORBIDDEN",
            "remediation_channel": "NONE",
            "production_touched": False,
        }
    if not checkpoint_path.is_file():
        return {
            "schema": SCHEMA_INTERRUPTED_RECOVERY_EVAL,
            "recoverable": False,
            "action": "ESCALATE_CHECKPOINT_MISSING",
            "reason": "PERSISTENT_CHECKPOINT_MISSING",
            "remediation_channel": "HUMAN_AUDIT",
            "production_touched": False,
        }

    auth = resolve_active_domain_authorization(
        norm_domain,
        state_root=qroot,
        required_class="DEVELOPMENT_MUTATION",
        requested_paths=norm_paths or None,
        now_utc=now_utc,
    )
    if not auth:
        return {
            "schema": SCHEMA_INTERRUPTED_RECOVERY_EVAL,
            "recoverable": False,
            "action": "ESCALATE_AUTHORIZATION_REQUIRED",
            "reason": "ACTIVE_GATE_AUTHORIZATION_REQUIRED",
            "domain": norm_domain,
            "prepared_paths": norm_paths,
            "remediation_channel": "HUMAN_GO_REQUIRED",
            "production_touched": False,
        }

    # Check base drift on prepared paths when base_sha is provided
    drifted_paths: list[str] = []
    if base_sha and norm_paths:
        changed = _git_diff_names_between(root, base_sha, "HEAD")
        if changed is None:
            return {
                "schema": SCHEMA_INTERRUPTED_RECOVERY_EVAL,
                "recoverable": False,
                "action": "ESCALATE_BASE_UNVERIFIABLE",
                "reason": "CHECKPOINT_BASE_NOT_ANCESTOR",
                "domain": norm_domain,
                "remediation_channel": "HUMAN_AUDIT",
                "production_touched": False,
            }
        drifted_paths = sorted(changed & set(norm_paths))
        if drifted_paths:
            return {
                "schema": SCHEMA_INTERRUPTED_RECOVERY_EVAL,
                "recoverable": False,
                "action": "ESCALATE_SCOPE_DRIFT",
                "reason": "PREPARED_PATHS_DRIFTED_SINCE_INTERRUPTION",
                "domain": norm_domain,
                "drifted_paths": drifted_paths,
                "remediation_channel": "REBASE_ON_CANONICAL_HEAD",
                "production_touched": False,
            }

    return {
        "schema": SCHEMA_INTERRUPTED_RECOVERY_EVAL,
        "recoverable": True,
        "action": "RECOVER_VIA_CANONICAL_PUBLISHER",
        "reason": "CHECKPOINT_AND_AUTHORIZATION_VERIFIED",
        "domain": norm_domain,
        "authorization_id": auth.get("authorization_id"),
        "gate_id": auth.get("gate_id"),
        "prepared_paths": norm_paths,
        "remediation_channel": "gate_chain_publisher.submit",
        "direct_push_allowed": False,
        "destructive_git_allowed": False,
        "production_touched": False,
    }


def verify_certified_package_lineage(
    *,
    repo_root: Path,
    state_root: Path,
    base_sha: str,
    target_sha: str,
    protected_paths: set[str],
    predecessor_paths: Mapping[str, set[str]],
) -> dict[str, Any]:
    """Verify history against trusted, already authorized predecessor IDs.

    Diagnostic foundation only. Caller must bind predecessor IDs and paths to
    the signed package before using this evidence for authorization.
    Predecessor mapping insertion order must be the signed execution order.
    """
    def deny(reason: str) -> dict[str, Any]:
        return {"verified": False, "reason": reason, "production_touched": False}

    if not _SHA_RE.fullmatch(base_sha) or not _SHA_RE.fullmatch(target_sha) or not protected_paths:
        return deny("PACKAGE_LINEAGE_INVALID_INPUT")
    try:
        from tools.mirror_sync.worker_result_reader import read_canonical_result
    except ModuleNotFoundError:
        from worker_result_reader import read_canonical_result

    def git(*args: str) -> bytes:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            capture_output=True, check=False, timeout=15,
        )
        if proc.returncode:
            raise ValueError("PACKAGE_GIT_UNVERIFIABLE")
        return proc.stdout

    try:
        if _git_diff_names_between(repo_root, base_sha, target_sha) is None:
            return deny("PACKAGE_BASE_NOT_ANCESTOR")
        certified: dict[str, set[str]] = {}
        for job_id, paths in predecessor_paths.items():
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{2,120}", job_id) or not paths or not paths.issubset(protected_paths):
                return deny("PACKAGE_PREDECESSOR_SCOPE_INVALID")
            read = read_canonical_result(
                state_root / "results" / f"{job_id}.json", expected_job_id=job_id,
            )
            payload = read.payload or {}
            sha = str(payload.get("certified_source_sha") or "")
            if not (
                read.terminal_result_valid and payload.get("published_certification_verified") is True
                and payload.get("status") == "INTEGRATED"
                and payload.get("certification") == "CERTIFIED"
                and payload.get("quality_gate") == "PASS"
                and payload.get("tests") == "PASS"
                and payload.get("production_touched") is False
                and not payload.get("blockers")
                and _SHA_RE.fullmatch(sha)
                and re.fullmatch(r"[0-9a-f]{64}", str(payload.get("attestation_sha256") or ""))
            ):
                return deny("PACKAGE_PREDECESSOR_NOT_CERTIFIED")
            if sha in certified:
                return deny("PACKAGE_DUPLICATE_CERTIFIED_COMMIT")
            certified[sha] = set(paths)
        commits = git("rev-list", "--reverse", "--ancestry-path", f"{base_sha}..{target_sha}").decode("ascii").splitlines()
        previous = base_sha
        seen: set[str] = set()
        expected_order = list(certified)
        observed_order: list[str] = []
        for sha in commits:
            parents = git("rev-list", "--parents", "-n", "1", sha).decode("ascii").split()
            if parents != [sha, previous]:
                return deny("PACKAGE_NONLINEAR_HISTORY")
            changed = {p.decode("utf-8") for p in git("diff", "--name-only", "--no-renames", "-z", previous, sha).split(b"\0") if p}
            if sha in certified:
                if not changed or not changed.issubset(certified[sha]):
                    return deny("PACKAGE_CERTIFIED_SCOPE_MISMATCH")
                if sha != expected_order[len(observed_order)]:
                    return deny("PACKAGE_PREDECESSOR_ORDER_MISMATCH")
                observed_order.append(sha)
                seen.add(sha)
            elif changed & protected_paths:
                return deny("PACKAGE_UNCERTIFIED_PROTECTED_CHANGE")
            previous = sha
        if previous != target_sha or seen != set(certified):
            return deny("PACKAGE_PREDECESSOR_NOT_IN_LINEAGE")
        return {"verified": True, "reason": "CERTIFIED_LINEAGE", "verified_commits": sorted(seen),
                "verified_commit_order": observed_order, "production_touched": False}
    except (OSError, ValueError, UnicodeError, subprocess.SubprocessError):
        return deny("PACKAGE_LINEAGE_UNVERIFIABLE")


# ---------------------------------------------------------------------------
# AAP-07A / AAP-07B: Preventive File Reservations & Non-Executable Prepared
# Change Package Exchange (canonical maintenance namespace; NEVER drafts/).
# ---------------------------------------------------------------------------

SCHEMA_FILE_RESERVATION = "edarsahub.file-reservation.v1"
SCHEMA_PREPARED_CHANGE = "edarsahub.prepared-change.v1"
SCHEMA_PREPARED_CHANGE_PREFLIGHT = "edarsahub.prepared-change-preflight.v1"
_PREPARED_MIN_TTL_MINUTES = 5
_RESERVATION_MAX_TTL_MINUTES = 240
_PREPARED_MAX_TTL_MINUTES = 1440


def _is_non_executable_prepared_artifact(payload: Mapping[str, Any] | None) -> bool:
    """Identify non-executable PREPARED packages or file reservations so they are never recovered as drafts."""
    if not isinstance(payload, Mapping):
        return False
    schema = str(payload.get("schema") or "").strip()
    if schema in {SCHEMA_PREPARED_CHANGE, SCHEMA_FILE_RESERVATION}:
        return True
    if payload.get("prepared_only") is True or payload.get("executable") is False:
        return True
    state = str(payload.get("lifecycle_state") or payload.get("status") or "").strip().upper()
    return state == "PREPARED"


def _file_reservations_dir(state_root: Path) -> Path:
    return state_root / "maintenance" / "file_reservations"


def _prepared_changes_dir(state_root: Path) -> Path:
    return state_root / "maintenance" / "prepared_changes"


def _normalize_reservation_paths(
    paths: Any,
    *,
    domain: str,
    source_sha256: Mapping[str, Any] | None,
    repo_root: Path,
) -> tuple[list[str], dict[str, str], str]:
    from modules.worker_ingress import semantic_capabilities as sem_caps

    if not isinstance(paths, (list, tuple)) or not paths:
        raise GateAuthorizationError("RESERVATION_EXACT_PATHS_REQUIRED")
    if len(paths) > 30:
        raise GateAuthorizationError("RESERVATION_TOO_MANY_PATHS")

    clean_paths: list[str] = []
    for raw_p in paths:
        p = str(raw_p or "").strip().lstrip("./")
        if not p or "*" in p or p.endswith("/"):
            raise GateAuthorizationError(f"RESERVATION_PATH_NOT_EXACT:{raw_p}")
        try:
            sem_caps._dev_validate_path(p, context=domain)
        except Exception as exc:
            raise GateAuthorizationError(f"RESERVATION_PATH_FORBIDDEN:{p}") from exc
        if p not in clean_paths:
            clean_paths.append(p)
    clean_paths.sort()

    live_head = ""
    if (repo_root / ".git").exists():
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=False, timeout=10,
        )
        if proc.returncode == 0:
            live_head = proc.stdout.strip().lower()
    if live_head and not _SHA_RE.fullmatch(live_head):
        raise GateAuthorizationError("RESERVATION_HEAD_UNVERIFIABLE")

    supplied_sha = {
        str(k).strip().lstrip("./"): str(v).strip().lower()
        for k, v in (source_sha256.items() if isinstance(source_sha256, Mapping) else ())
    }
    verified_sha: dict[str, str] = {}
    for rel in clean_paths:
        target = repo_root / rel
        in_head = False
        head_sha_val = None
        if (repo_root / ".git").exists():
            chk_h = subprocess.run(["git", "-C", str(repo_root), "cat-file", "-e", f"HEAD:{rel}"], capture_output=True, check=False, timeout=10)
            if chk_h.returncode == 0:
                blob_h = subprocess.run(["git", "-C", str(repo_root), "cat-file", "blob", f"HEAD:{rel}"], capture_output=True, check=False, timeout=10)
                if blob_h.returncode == 0:
                    in_head = True
                    head_sha_val = hashlib.sha256(blob_h.stdout).hexdigest()
        if target.is_file():
            actual = hashlib.sha256(target.read_bytes()).hexdigest()
            exp = supplied_sha.get(rel)
            if exp is not None and exp != "":
                if not re.fullmatch(r"[0-9a-f]{64}", exp):
                    raise GateAuthorizationError(f"RESERVATION_SOURCE_SHA256_INVALID:{rel}")
                if exp != actual:
                    if in_head and head_sha_val == exp:
                        verified_sha[rel] = exp
                        continue
                    raise GateAuthorizationError(f"RESERVATION_SOURCE_SHA256_STALE:{rel}")
            verified_sha[rel] = actual
        elif in_head and head_sha_val is not None:
            exp = supplied_sha.get(rel)
            if exp is not None and exp != "":
                if not re.fullmatch(r"[0-9a-f]{64}", exp):
                    raise GateAuthorizationError(f"RESERVATION_SOURCE_SHA256_INVALID:{rel}")
                if exp != head_sha_val:
                    raise GateAuthorizationError(f"RESERVATION_SOURCE_SHA256_STALE:{rel}")
            verified_sha[rel] = head_sha_val
        else:
            if rel in supplied_sha and supplied_sha[rel]:
                raise GateAuthorizationError(f"RESERVATION_NEW_FILE_SHA256_UNEXPECTED:{rel}")

    return clean_paths, verified_sha, live_head


def _check_agent_guard_path_conflicts(repo_root: Path, requested_paths: set[str], now_epoch: float) -> None:
    """Fail closed if an active Agent Guard claim already holds any requested path."""
    claims_dir = repo_root / ".git" / "agent-guard" / "claims"
    if not claims_dir.is_dir():
        return
    for cp in sorted(claims_dir.glob("*.json")):
        doc = _read_json_safe(cp)
        if not isinstance(doc, dict):
            continue
        status = str(doc.get("status") or "").strip().upper()
        if status and status not in {"ACTIVE", "CLAIMED"}:
            continue
        exp_epoch = doc.get("expires_at_epoch")
        if isinstance(exp_epoch, (int, float)) and float(exp_epoch) <= now_epoch:
            continue
        exp_utc = _parse_iso_utc_dt(doc.get("expires_at_utc"))
        if exp_utc is not None and exp_utc.timestamp() <= now_epoch:
            continue
        claimed_paths: set[str] = set()
        for key in ("paths", "exact_scope", "files", "allowed_paths"):
            val = doc.get(key)
            if isinstance(val, (list, tuple)):
                for item in val:
                    p = str(item or "").strip().lstrip("./")
                    if p:
                        claimed_paths.add(p)
        overlap = sorted(requested_paths & claimed_paths)
        if overlap:
            cid = _safe_id(str(doc.get("claim_id") or doc.get("agent_id") or cp.stem))
            raise GateAuthorizationConflictError(f"AGENT_GUARD_CLAIM_CONFLICT:{overlap[0]}:{cid}")


def _compute_prepared_change_digest(
    *,
    domain: str,
    request_key: str,
    objective: str,
    base_head_sha: str,
    change_spec: list[dict[str, Any]],
    source_sha256: Mapping[str, str],
    verification_tests: list[str],
    rollback_plan: Mapping[str, Any] | str,
    target_paths: list[str],
    authorized_operations: list[str],
) -> str:
    basis = {
        "schema": SCHEMA_PREPARED_CHANGE,
        "domain": str(domain).strip().upper(),
        "request_key": str(request_key).strip(),
        "objective": str(objective).strip(),
        "base_head_sha": str(base_head_sha).strip().lower(),
        "change_spec": change_spec,
        "source_sha256": {str(k): str(v).lower() for k, v in sorted(source_sha256.items())},
        "verification_tests": sorted(verification_tests),
        "rollback_plan": dict(rollback_plan) if isinstance(rollback_plan, Mapping) else str(rollback_plan).strip(),
        "target_paths": sorted(target_paths),
        "authorized_operations": sorted(authorized_operations),
        "production_allowed": False,
    }
    return hashlib.sha256(
        json.dumps(basis, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def inspect_file_reservations(
    *,
    domain: str | None = None,
    paths: list[str] | tuple[str, ...] = (),
    reservation_id: str | None = None,
    state_root: Path | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Read-only inspection of preventive file reservations (automatically classifies expired entries)."""
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    rdir = _file_reservations_dir(qroot)
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    clean_dom = str(domain or "").strip().upper()
    clean_rid = _safe_id(str(reservation_id or "")) if reservation_id else ""
    req_paths = {str(p).strip().lstrip("./") for p in paths if str(p).strip()}

    active_items: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    matched: dict[str, Any] | None = None

    if rdir.is_dir():
        for p in sorted(rdir.glob("*.json")):
            doc = _read_json_safe(p)
            if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_FILE_RESERVATION:
                continue
            status = str(doc.get("status") or "").strip().upper()
            exp_dt = _parse_iso_utc_dt(doc.get("expires_at_utc"))
            expired = exp_dt is None or exp_dt <= now
            effective_status = "EXPIRED" if (status == "ACTIVE" and expired) else status
            summary = {
                "reservation_id": doc.get("reservation_id"),
                "status": effective_status,
                "active": effective_status == "ACTIVE",
                "expired": expired,
                "domain": doc.get("domain"),
                "request_key": doc.get("request_key"),
                "paths": list(doc.get("paths") or []),
                "source_sha256": dict(doc.get("source_sha256") or {}),
                "base_head_sha": doc.get("base_head_sha"),
                "owner_email": doc.get("owner_email"),
                "owner_role": doc.get("owner_role"),
                "owner_usuario_id": doc.get("owner_usuario_id"),
                "prepared_id": doc.get("prepared_id"),
                "handoff_id": doc.get("handoff_id"),
                "created_at_utc": doc.get("created_at_utc"),
                "expires_at_utc": doc.get("expires_at_utc"),
                "released_at_utc": doc.get("released_at_utc"),
                "release_reason": doc.get("release_reason"),
                "ttl_minutes": doc.get("ttl_minutes"),
                "production_allowed": False,
                "production_touched": False,
            }
            if clean_rid and str(doc.get("reservation_id") or "") == clean_rid:
                matched = dict(summary)
                linked_pid = str(doc.get("prepared_id") or "").strip()
                if linked_pid:
                    pdoc = _read_json_safe(_prepared_changes_dir(qroot) / f"{linked_pid}.json")
                    if isinstance(pdoc, dict):
                        matched["prepared_package_lifecycle"] = {
                            "prepared_id": linked_pid,
                            "status": pdoc.get("status"),
                            "domain": pdoc.get("domain"),
                            "request_key": pdoc.get("request_key"),
                            "base_head_sha": pdoc.get("base_head_sha"),
                            "created_at_utc": pdoc.get("created_at_utc"),
                            "expires_at_utc": pdoc.get("expires_at_utc"),
                        }
            if effective_status == "ACTIVE":
                if not clean_dom or str(doc.get("domain") or "").upper() == clean_dom:
                    active_items.append(summary)
                if req_paths:
                    overlap = sorted(req_paths & set(summary["paths"]))
                    if overlap:
                        conflicts.append({
                            "reservation_id": summary["reservation_id"],
                            "domain": summary["domain"],
                            "owner_email": summary["owner_email"],
                            "overlapping_paths": overlap,
                            "expires_at_utc": summary["expires_at_utc"],
                        })

    return {
        "schema": SCHEMA_FILE_RESERVATION,
        "found": matched is not None if clean_rid else bool(active_items),
        "reservation": matched,
        "active_count": len(active_items),
        "active_reservations": active_items,
        "conflicts": conflicts,
        "has_conflicts": bool(conflicts),
        "production_allowed": False,
        "production_touched": False,
    }


def reserve_files_preventively(
    request: Mapping[str, Any],
    *,
    current_user: Mapping[str, Any] | None,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    identity_resolver: Any = None,
    now_utc: datetime | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Acquire an idempotent, time-bounded preventive file reservation with SHA-256 & Agent Guard conflict checks."""
    _assert_no_auth_prompt_injection(request, "file_reservation")
    if request.get("production_allowed") is True:
        raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")

    domain = str(request.get("bounded_context") or request.get("domain") or "").strip().upper()
    if not domain or domain == "*" or "PRODUCTION" in domain or "PRODUCCION" in domain:
        raise GateAuthorizationError("RESERVATION_DOMAIN_INVALID")

    constraints = request.get("constraints") if isinstance(request.get("constraints"), Mapping) else request
    if constraints.get("production_allowed") is True:
        raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")

    actor = _validate_authorized_actor_identity(current_user, identity_resolver=identity_resolver)
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    rroot = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))

    raw_key = str(constraints.get("request_key") or request.get("request_key") or "").strip()
    if not raw_key or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{2,120}", raw_key):
        raise GateAuthorizationError("RESERVATION_REQUEST_KEY_REQUIRED")

    raw_ttl = constraints.get("ttl_minutes", 30)
    if isinstance(raw_ttl, bool):
        raise GateAuthorizationError("RESERVATION_TTL_INVALID")
    try:
        ttl_minutes = int(raw_ttl)
    except (TypeError, ValueError):
        raise GateAuthorizationError("RESERVATION_TTL_INVALID") from None
    if not (_PREPARED_MIN_TTL_MINUTES <= ttl_minutes <= _RESERVATION_MAX_TTL_MINUTES):
        raise GateAuthorizationError("RESERVATION_TTL_INVALID")

    clean_paths, verified_sha, live_head = _normalize_reservation_paths(
        constraints.get("paths"),
        domain=domain,
        source_sha256=constraints.get("source_sha256") if isinstance(constraints.get("source_sha256"), Mapping) else None,
        repo_root=rroot,
    )

    raw_base = str(constraints.get("base_head_sha") or "").strip().lower()
    if raw_base:
        if not _SHA_RE.fullmatch(raw_base):
            raise GateAuthorizationError("RESERVATION_BASE_HEAD_INVALID")
        if live_head and raw_base != live_head:
            changed = _git_diff_names_between(rroot, raw_base, live_head)
            if changed is None:
                raise GateAuthorizationError("RESERVATION_BASE_HEAD_DIVERGED")
            if changed & set(clean_paths):
                raise GateAuthorizationError("RESERVATION_SCOPE_CHANGED_SINCE_BASE")
        base_head_sha = raw_base
    else:
        base_head_sha = live_head

    raw_handoff = str(constraints.get("handoff_id") or "").strip()
    handoff_id = _safe_id(raw_handoff) if raw_handoff else None
    raw_prepared = str(constraints.get("prepared_id") or "").strip()
    prepared_id = _safe_id(raw_prepared) if raw_prepared else None

    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now_str = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    exp_str = (now + timedelta(minutes=ttl_minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")

    _check_agent_guard_path_conflicts(rroot, set(clean_paths), now.timestamp())

    rdir = _file_reservations_dir(qroot)
    if not dry_run:
        rdir.mkdir(parents=True, exist_ok=True)

    def _evaluate_locked() -> dict[str, Any]:
        req_set = set(clean_paths)
        same_key_active: dict[str, Any] | None = None

        if rdir.is_dir():
            for p in sorted(rdir.glob("*.json")):
                doc = _read_json_safe(p)
                if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_FILE_RESERVATION:
                    continue
                if str(doc.get("status") or "").upper() != "ACTIVE":
                    continue
                exp_dt = _parse_iso_utc_dt(doc.get("expires_at_utc"))
                if exp_dt is None or exp_dt <= now:
                    if not dry_run:
                        doc["status"] = "EXPIRED"
                        _atomic_write_json(p, doc)
                    continue
                if (
                    str(doc.get("domain") or "").upper() == domain
                    and str(doc.get("request_key") or "") == raw_key
                ):
                    if (
                        int(doc.get("owner_usuario_id") or 0) == actor["usuario_id"]
                        and list(doc.get("paths") or []) == clean_paths
                        and dict(doc.get("source_sha256") or {}) == verified_sha
                    ):
                        same_key_active = doc
                        continue
                    raise GateAuthorizationConflictError("RESERVATION_CONFLICT_SCOPE_DRIFT")

                overlap = sorted(req_set & set(doc.get("paths") or ()))
                if overlap:
                    raise GateAuthorizationConflictError(
                        f"FILE_RESERVATION_CONFLICT:{overlap[0]}:{doc.get('reservation_id')}:{doc.get('domain')}"
                    )

        if same_key_active is not None:
            return {
                "schema": SCHEMA_FILE_RESERVATION,
                "status": "EXISTS",
                "executable": False,
                "prepared_only": True,
                "duplicate_prevented": True,
                "reservation_id": same_key_active["reservation_id"],
                "domain": domain,
                "request_key": raw_key,
                "paths": list(same_key_active["paths"]),
                "source_sha256": dict(same_key_active.get("source_sha256") or {}),
                "base_head_sha": same_key_active.get("base_head_sha"),
                "owner_email": same_key_active.get("owner_email"),
                "owner_usuario_id": same_key_active.get("owner_usuario_id"),
                "expires_at_utc": same_key_active.get("expires_at_utc"),
                "prepared_id": same_key_active.get("prepared_id"),
                "handoff_id": same_key_active.get("handoff_id"),
                "production_allowed": False,
                "production_touched": False,
            }

        id_seed = hashlib.sha256(
            json.dumps({"domain": domain, "request_key": raw_key, "paths": clean_paths}, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:12].upper()
        rid = _safe_id(f"RES-{domain[:14]}-{id_seed}")
        if not dry_run and (rdir / f"{rid}.json").exists():
            rid = _safe_id(f"RES-{domain[:12]}-{id_seed}-{secrets.token_hex(3).upper()}")

        if dry_run:
            return {
                "schema": SCHEMA_PREPARED_CHANGE_PREFLIGHT,
                "ok": True,
                "status": "PREFLIGHT_READY",
                "action": "RESERVE",
                "executable": False,
                "prepared_only": True,
                "reservation_id": rid,
                "domain": domain,
                "request_key": raw_key,
                "paths": clean_paths,
                "source_sha256": verified_sha,
                "base_head_sha": base_head_sha,
                "ttl_minutes": ttl_minutes,
                "expires_at_utc": exp_str,
                "duplicate_detected": False,
                "production_allowed": False,
                "production_touched": False,
            }

        doc = {
            "schema": SCHEMA_FILE_RESERVATION,
            "reservation_id": rid,
            "status": "ACTIVE",
            "executable": False,
            "prepared_only": True,
            "domain": domain,
            "request_key": raw_key,
            "paths": clean_paths,
            "source_sha256": verified_sha,
            "base_head_sha": base_head_sha,
            "ttl_minutes": ttl_minutes,
            "owner_email": actor["email"],
            "owner_usuario_id": actor["usuario_id"],
            "owner_role": actor["role_code"] or actor["role"],
            "prepared_id": prepared_id,
            "handoff_id": handoff_id,
            "created_at_utc": now_str,
            "expires_at_utc": exp_str,
            "released_at_utc": None,
            "released_by_email": None,
            "release_reason": None,
            "production_allowed": False,
            "production_touched": False,
            "audit_trail": [
                {
                    "event": "RESERVATION_ACQUIRED",
                    "at_utc": now_str,
                    "actor_email": actor["email"],
                    "sql_usuario_id": actor["usuario_id"],
                    "paths": clean_paths,
                }
            ],
        }
        _atomic_write_json(rdir / f"{rid}.json", doc)
        return {
            **doc,
            "status": "ACTIVE",
            "duplicate_prevented": False,
        }

    if dry_run:
        return _evaluate_locked()

    lock_path = rdir / ".file_reservations.lock"
    with open(lock_path, "a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            return _evaluate_locked()
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def release_file_reservation(
    reservation_id: str,
    *,
    domain: str,
    reason: str,
    current_user: Mapping[str, Any] | None,
    state_root: Path | None = None,
    identity_resolver: Any = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Safely release an active preventive file reservation (owner or SUPERADMIN only, idempotent)."""
    actor = _validate_authorized_actor_identity(current_user, identity_resolver=identity_resolver)
    clean_rid = _safe_id(reservation_id)
    if not clean_rid:
        raise GateAuthorizationError("RESERVATION_ID_REQUIRED")
    clean_dom = str(domain or "").strip().upper()
    if not clean_dom or clean_dom == "*":
        raise GateAuthorizationError("RESERVATION_DOMAIN_INVALID")
    clean_reason = str(reason or "").strip()
    if len(clean_reason) < 3 or len(clean_reason) > 300:
        raise GateAuthorizationError("RESERVATION_RELEASE_REASON_REQUIRED")
    _assert_no_auth_prompt_injection(clean_reason, "release_reason")

    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    rdir = _file_reservations_dir(qroot)
    rdir.mkdir(parents=True, exist_ok=True)
    lock_path = rdir / ".file_reservations.lock"

    with open(lock_path, "a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            path = rdir / f"{clean_rid}.json"
            doc = _read_json_safe(path)
            if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_FILE_RESERVATION:
                raise GateAuthorizationError("RESERVATION_NOT_FOUND")
            if str(doc.get("domain") or "").upper() != clean_dom:
                raise GateAuthorizationError("RESERVATION_DOMAIN_MISMATCH")

            is_owner = (
                int(doc.get("owner_usuario_id") or 0) == actor["usuario_id"]
                and str(doc.get("owner_email") or "").strip().lower() == actor["email"]
            )
            is_superadmin = str(actor.get("role_code") or "").strip().upper() == "SUPERADMIN"
            if not (is_owner or is_superadmin):
                raise GateAuthorizationError("RESERVATION_RELEASE_FORBIDDEN")

            now = now_utc or datetime.now(timezone.utc)
            if now.tzinfo is None:
                now = now.replace(tzinfo=timezone.utc)
            now_str = now.strftime("%Y-%m-%dT%H:%M:%SZ")

            if str(doc.get("status") or "").upper() == "RELEASED":
                return {
                    "schema": SCHEMA_FILE_RESERVATION,
                    "status": "ALREADY_RELEASED",
                    "duplicate_prevented": True,
                    "reservation_id": clean_rid,
                    "domain": clean_dom,
                    "paths": list(doc.get("paths") or []),
                    "released_at_utc": doc.get("released_at_utc"),
                    "released_by_email": doc.get("released_by_email"),
                    "release_reason": doc.get("release_reason"),
                    "production_allowed": False,
                    "production_touched": False,
                }

            doc["status"] = "RELEASED"
            doc["released_at_utc"] = now_str
            doc["released_by_email"] = actor["email"]
            doc["release_reason"] = clean_reason
            trail = doc.get("audit_trail") if isinstance(doc.get("audit_trail"), list) else []
            trail.append({
                "event": "RESERVATION_RELEASED",
                "at_utc": now_str,
                "actor_email": actor["email"],
                "sql_usuario_id": actor["usuario_id"],
                "reason": clean_reason,
            })
            doc["audit_trail"] = trail[-50:]
            _atomic_write_json(path, doc)
            return {
                "schema": SCHEMA_FILE_RESERVATION,
                "status": "RELEASED",
                "duplicate_prevented": False,
                "reservation_id": clean_rid,
                "domain": clean_dom,
                "paths": list(doc.get("paths") or []),
                "released_at_utc": now_str,
                "released_by_email": actor["email"],
                "release_reason": clean_reason,
                "production_allowed": False,
                "production_touched": False,
            }
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def _validate_prepared_change_spec_against_repo(
    change_spec: Any,
    *,
    domain: str,
    verification_tests: list[str] | tuple[str, ...],
    base_head_sha: str,
    repo_root: Path,
) -> tuple[list[dict[str, Any]], list[str], list[str], dict[str, str], dict[str, str], list[str], str]:
    """Validate change_spec deterministically against repo_root with full publisher/bridge contract parity."""
    from modules.worker_ingress import semantic_capabilities as sem_caps

    if not isinstance(change_spec, list) or not (1 <= len(change_spec) <= sem_caps._DEV_MAX_CHANGES):
        raise GateAuthorizationError("PREPARED_CHANGE_SPEC_INVALID")

    allowed_item_keys = {
        "operation", "path", "source_sha256", "expected_sha256",
        "old_text", "replacement", "anchor", "content",
        "expected_occurrences", "overwrite",
    }

    virtual_files: dict[str, str] = {}
    initial_shas: dict[str, str] = {}
    built_actions: list[dict[str, Any]] = []
    target_paths: list[str] = []
    ops_set: set[str] = set()

    for item in change_spec:
        if not isinstance(item, Mapping):
            raise GateAuthorizationError("PREPARED_CHANGE_ITEM_INVALID")
        if set(item.keys()) - allowed_item_keys:
            raise GateAuthorizationError("PREPARED_CHANGE_KEYS_UNSUPPORTED")
        op = str(item.get("operation") or "").strip()
        if op not in ALLOWED_MUTATION_OPERATIONS:
            raise GateAuthorizationError(f"PREPARED_CHANGE_OPERATION_FORBIDDEN:{op}")
        try:
            rel_path = sem_caps._dev_validate_path(item.get("path"), context=domain)
        except Exception as exc:
            raise GateAuthorizationError(f"PREPARED_CHANGE_PATH_FORBIDDEN:{item.get('path')}") from exc

        disk_path = repo_root / rel_path
        if rel_path in virtual_files:
            live_text = virtual_files[rel_path]
            file_exists = True
        elif (repo_root / ".git").exists():
            head_ref = str(base_head_sha or "").strip().lower()
            if not re.fullmatch(r"[0-9a-f]{40}", head_ref):
                head_ref = "HEAD"
            chk_git = subprocess.run(
                ["git", "-C", str(repo_root), "cat-file", "-e", f"{head_ref}:{rel_path}"],
                capture_output=True, check=False, timeout=10,
            )
            if chk_git.returncode == 0:
                blob_git = subprocess.run(
                    ["git", "-C", str(repo_root), "cat-file", "blob", f"{head_ref}:{rel_path}"],
                    capture_output=True, check=False, timeout=10,
                )
                if blob_git.returncode == 0:
                    head_raw = blob_git.stdout
                    head_sha = hashlib.sha256(head_raw).hexdigest()
                    disk_sha = hashlib.sha256(disk_path.read_bytes()).hexdigest() if disk_path.is_file() else None
                    raw_hint = item.get("source_sha256") if item.get("source_sha256") is not None else item.get("expected_sha256")
                    hint_sha = str(raw_hint or "").strip().lower()
                    if disk_path.is_file() and disk_sha == hint_sha:
                        live_text = disk_path.read_bytes().decode("utf-8")
                        initial_shas[rel_path] = disk_sha
                    else:
                        live_text = head_raw.decode("utf-8")
                        initial_shas[rel_path] = head_sha
                    file_exists = True
                else:
                    live_text = ""
                    file_exists = False
            else:
                # Absent in committed HEAD/base_head_sha: treat as new file even if untracked draft exists locally
                live_text = ""
                file_exists = False
        elif disk_path.is_file():
            raw_disk = disk_path.read_bytes()
            live_text = raw_disk.decode("utf-8")
            file_exists = True
            initial_shas[rel_path] = hashlib.sha256(raw_disk).hexdigest()
        else:
            live_text = ""
            file_exists = False

        raw_src = item.get("source_sha256")
        raw_exp = item.get("expected_sha256")
        if isinstance(raw_src, str) and isinstance(raw_exp, str) and raw_src.strip().lower() != raw_exp.strip().lower():
            raise GateAuthorizationError(f"PREPARED_SOURCE_SHA256_MISMATCH:{rel_path}")
        supplied_sha = raw_src if raw_src is not None else raw_exp

        if op == "write_file":
            content = item.get("content")
            if not isinstance(content, str) or not content:
                raise GateAuthorizationError("PREPARED_CHANGE_CONTENT_REQUIRED")
            if len(content.encode("utf-8")) > sem_caps._DEV_MAX_TEXT_BYTES:
                raise GateAuthorizationError("PREPARED_CHANGE_CONTENT_TOO_LARGE")
            overwrite = bool(item.get("overwrite", False))
            actual_sha: str | None = None
            if file_exists:
                if not overwrite:
                    raise GateAuthorizationError(f"PREPARED_CHANGE_FILE_EXISTS:{rel_path}")
                if not isinstance(supplied_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", supplied_sha.strip().lower()):
                    raise GateAuthorizationError(f"PREPARED_SOURCE_SHA256_REQUIRED:{rel_path}")
                actual_sha = hashlib.sha256(live_text.encode("utf-8")).hexdigest()
                allowed_shas = {actual_sha}
                if rel_path in virtual_files and rel_path in initial_shas:
                    allowed_shas.add(initial_shas[rel_path])
                if supplied_sha.strip().lower() not in allowed_shas:
                    raise GateAuthorizationError(f"PREPARED_SOURCE_SHA256_MISMATCH:{rel_path}")
            action: dict[str, Any] = {"type": "write_file", "path": rel_path, "content": content}
            if file_exists and actual_sha is not None:
                action["source_sha256"] = actual_sha
                action["expected_sha256"] = actual_sha
            virtual_files[rel_path] = content
        else:
            if not file_exists:
                raise GateAuthorizationError(f"PREPARED_SOURCE_FILE_MISSING:{rel_path}")
            if not isinstance(supplied_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", supplied_sha.strip().lower()):
                raise GateAuthorizationError(f"PREPARED_SOURCE_SHA256_REQUIRED:{rel_path}")
            actual_sha = hashlib.sha256(live_text.encode("utf-8")).hexdigest()
            allowed_shas = {actual_sha}
            if rel_path in virtual_files and rel_path in initial_shas:
                allowed_shas.add(initial_shas[rel_path])
            if supplied_sha.strip().lower() not in allowed_shas:
                raise GateAuthorizationError(f"PREPARED_SOURCE_SHA256_MISMATCH:{rel_path}")
            action = {"type": op, "path": rel_path, "source_sha256": actual_sha}
            if op == "replace_text":
                old_text = item.get("old_text")
                replacement = item.get("replacement")
                expected_occ = item.get("expected_occurrences", 1)
                if not isinstance(old_text, str) or not old_text or not isinstance(replacement, str):
                    raise GateAuthorizationError("PREPARED_CHANGE_REPLACE_FIELDS_INVALID")
                if type(expected_occ) is not int or not (1 <= expected_occ <= 20):
                    raise GateAuthorizationError("PREPARED_CHANGE_EXPECTED_OCCURRENCES_INVALID")
                if len(replacement.encode("utf-8")) > sem_caps._DEV_MAX_TEXT_BYTES:
                    raise GateAuthorizationError("PREPARED_CHANGE_CONTENT_TOO_LARGE")
                action["old_text"] = old_text
                action["replacement"] = replacement
                action["expected_occurrences"] = expected_occ
            elif op in {"insert_before", "insert_after"}:
                anchor = item.get("anchor")
                replacement = item.get("replacement")
                if not isinstance(anchor, str) or not anchor or not isinstance(replacement, str):
                    raise GateAuthorizationError("PREPARED_CHANGE_INSERT_FIELDS_INVALID")
                if len(replacement.encode("utf-8")) > sem_caps._DEV_MAX_TEXT_BYTES:
                    raise GateAuthorizationError("PREPARED_CHANGE_CONTENT_TOO_LARGE")
                action["anchor"] = anchor
                action["replacement"] = replacement
            elif op == "append_once":
                replacement = item.get("replacement")
                if not isinstance(replacement, str) or not replacement:
                    raise GateAuthorizationError("PREPARED_CHANGE_APPEND_FIELDS_INVALID")
                if len(replacement.encode("utf-8")) > sem_caps._DEV_MAX_TEXT_BYTES:
                    raise GateAuthorizationError("PREPARED_CHANGE_CONTENT_TOO_LARGE")
                action["replacement"] = replacement
                action["expected_occurrences"] = 1
            try:
                virtual_files[rel_path] = sem_caps._dev_apply_virtual_change(live_text, action)
            except Exception as exc:
                raise GateAuthorizationError(f"PREPARED_CHANGE_PREVIEW_FAILED:{exc}") from exc

        built_actions.append(action)
        ops_set.add(op)
        if rel_path not in target_paths:
            target_paths.append(rel_path)

    target_paths.sort()
    clean_paths, verified_sha, clean_tests, clean_head = _validate_gate_paths_and_hashes(
        domain=domain,
        allowed_paths=target_paths,
        source_sha256=initial_shas,
        verification_tests=verification_tests,
        base_head_sha=base_head_sha,
        repo_root=repo_root,
    )

    # Full publisher + bridge prepublish contract parity check (syntax, whitespace, schema, base_sha)
    try:
        from tools.mirror_sync import gate_chain_publisher as gcp_mod
        from tools.mirror_sync import universal_job_bridge as ujb_mod
    except ModuleNotFoundError:
        import gate_chain_publisher as gcp_mod
        import universal_job_bridge as ujb_mod

    py_paths = [p for p in clean_paths if p.endswith(".py")]
    checks: list[dict[str, Any]] = []
    if py_paths:
        checks.append({"type": "py_compile", "paths": py_paths})
    checks.append({"type": "pytest", "paths": clean_tests})
    checks.append({"type": "git_diff_check"})

    preview_job = {
        "schema": "edarsahub.worker-job.v2",
        "job_id": "PREPARED-CONTRACT-DRYRUN-PREVIEW",
        "target_repo": "rbalam/EDARSA_HUB",
        "target_branch": "Edarsahub_Desarrollo",
        "production_allowed": False,
        "mode": "MUTATION",
        "objective": "Dry-run contract validation for non-executable prepared change package.",
        "human_summary_language": "es",
        "requester": {
            "email": "prepared-contract@edarsa.com.mx",
            "project": "EDARSAHUB",
            "chat": "prepared-validation",
            "source": "edarsahub-worker-ingress",
        },
        "actions": built_actions,
        "checks": checks,
        "scheduling": {
            "project_id": "EDARSAHUB",
            "bounded_context": domain,
            "priority_class": "NORMAL",
            "fairness_weight": 1,
            "max_parallelism": 1,
            "resource_claims": [],
            "conflict_domains": ["GLOBAL_GIT_WRITER", domain],
        },
    }
    try:
        validated_tpl = gcp_mod.validate_template(preview_job)
    except Exception as exc:
        raise GateAuthorizationError(f"PREPARED_CONTRACT_INVALID:{exc}") from exc

    prepub_errors = ujb_mod.validate_prepublish_contract(
        validated_tpl,
        repo_root=repo_root,
        base_ref=clean_head,
    )
    if prepub_errors:
        raise GateAuthorizationError(f"PREPARED_PREPUBLISH_CONTRACT_FAILED:{prepub_errors[0]}")

    after_shas = {
        rel: hashlib.sha256(txt.encode("utf-8")).hexdigest()
        for rel, txt in sorted(virtual_files.items())
    }
    canonical_spec = [dict(item) for item in change_spec]
    return canonical_spec, clean_paths, sorted(ops_set), verified_sha, after_shas, clean_tests, clean_head


def register_prepared_change_package(
    request: Mapping[str, Any],
    *,
    current_user: Mapping[str, Any] | None,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    identity_resolver: Any = None,
    now_utc: datetime | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Store a verified, non-executable PREPARED change package for cross-agent exchange (NEVER drafts/)."""
    _assert_no_auth_prompt_injection(request, "prepared_change")
    if request.get("production_allowed") is True:
        raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")

    domain = str(request.get("bounded_context") or request.get("domain") or "").strip().upper()
    if not domain or domain == "*" or "PRODUCTION" in domain or "PRODUCCION" in domain:
        raise GateAuthorizationError("PREPARED_DOMAIN_INVALID")

    constraints = request.get("constraints") if isinstance(request.get("constraints"), Mapping) else request
    if constraints.get("production_allowed") is True:
        raise GateAuthorizationError("PRODUCTION_AUTHORIZATION_FORBIDDEN")

    actor = _validate_authorized_actor_identity(current_user, identity_resolver=identity_resolver)
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    rroot = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))

    raw_key = str(constraints.get("request_key") or request.get("request_key") or "").strip()
    if not raw_key or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{2,120}", raw_key):
        raise GateAuthorizationError("PREPARED_REQUEST_KEY_REQUIRED")

    objective = str(request.get("objective") or constraints.get("objective") or "").strip()
    if len(objective) < 10 or len(objective) > 2000:
        raise GateAuthorizationError("PREPARED_OBJECTIVE_INVALID")

    rollback_plan = constraints.get("rollback_plan")
    if isinstance(rollback_plan, Mapping):
        if not rollback_plan:
            raise GateAuthorizationError("PREPARED_ROLLBACK_PLAN_REQUIRED")
        clean_rollback: dict[str, Any] | str = dict(rollback_plan)
    elif isinstance(rollback_plan, str) and len(rollback_plan.strip()) >= 10:
        clean_rollback = rollback_plan.strip()
    else:
        raise GateAuthorizationError("PREPARED_ROLLBACK_PLAN_REQUIRED")

    raw_ttl = constraints.get("ttl_minutes", 120)
    if isinstance(raw_ttl, bool):
        raise GateAuthorizationError("PREPARED_TTL_INVALID")
    try:
        ttl_minutes = int(raw_ttl)
    except (TypeError, ValueError):
        raise GateAuthorizationError("PREPARED_TTL_INVALID") from None
    if not (_PREPARED_MIN_TTL_MINUTES <= ttl_minutes <= _PREPARED_MAX_TTL_MINUTES):
        raise GateAuthorizationError("PREPARED_TTL_INVALID")

    canonical_spec, clean_paths, clean_ops, verified_sha, after_shas, clean_tests, clean_head = (
        _validate_prepared_change_spec_against_repo(
            constraints.get("change_spec"),
            domain=domain,
            verification_tests=constraints.get("verification_tests") or (),
            base_head_sha=str(constraints.get("base_head_sha") or ""),
            repo_root=rroot,
        )
    )

    package_sha256 = _compute_prepared_change_digest(
        domain=domain,
        request_key=raw_key,
        objective=objective,
        base_head_sha=clean_head,
        change_spec=canonical_spec,
        source_sha256=verified_sha,
        verification_tests=clean_tests,
        rollback_plan=clean_rollback,
        target_paths=clean_paths,
        authorized_operations=clean_ops,
    )

    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now_str = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    exp_str = (now + timedelta(minutes=ttl_minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")

    raw_handoff = str(constraints.get("handoff_id") or "").strip()
    handoff_id = _safe_id(raw_handoff) if raw_handoff else None
    if raw_handoff and not handoff_id:
        raise GateAuthorizationError("PREPARED_HANDOFF_ID_INVALID")
    if handoff_id:
        ho_path_check = qroot / "maintenance" / "handoffs" / f"{handoff_id}.json"
        if not ho_path_check.is_file():
            raise GateAuthorizationError("PREPARED_HANDOFF_NOT_FOUND")
        ho_doc_check = _read_json_safe(ho_path_check)
        if not isinstance(ho_doc_check, dict) or ho_doc_check.get("handoff_id") != handoff_id:
            raise GateAuthorizationError("PREPARED_HANDOFF_NOT_FOUND")
        ho_domains = {
            str(ho_doc_check.get("source_domain") or "").strip().upper(),
            str(ho_doc_check.get("target_domain") or "").strip().upper(),
        }
        if domain not in ho_domains:
            raise GateAuthorizationError("PREPARED_HANDOFF_DOMAIN_MISMATCH")
    supplied_res_id = _safe_id(str(constraints.get("reservation_id") or "")) if constraints.get("reservation_id") else None
    want_reserve = bool(constraints.get("reserve_files", False))

    if supplied_res_id:
        res_info = inspect_file_reservations(reservation_id=supplied_res_id, state_root=qroot, now_utc=now)
        res_doc = res_info.get("reservation")
        if not isinstance(res_doc, dict) or not res_doc.get("active"):
            raise GateAuthorizationError("PREPARED_RESERVATION_NOT_ACTIVE")
        if str(res_doc.get("domain") or "").upper() != domain:
            raise GateAuthorizationError("RESERVATION_DOMAIN_MISMATCH")
        if int(res_doc.get("owner_usuario_id") or 0) != actor["usuario_id"]:
            raise GateAuthorizationError("RESERVATION_OWNER_MISMATCH")
        if not set(clean_paths).issubset(set(res_doc.get("paths") or ())):
            raise GateAuthorizationError("PREPARED_RESERVATION_SCOPE_INCOMPLETE")

    pdir = _prepared_changes_dir(qroot)
    if not dry_run:
        pdir.mkdir(parents=True, exist_ok=True)

    def _run_locked() -> dict[str, Any]:
        if pdir.is_dir():
            for p in sorted(pdir.glob("*.json")):
                doc = _read_json_safe(p)
                if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_PREPARED_CHANGE:
                    continue
                if str(doc.get("status") or "").upper() != "PREPARED":
                    continue
                exp_dt = _parse_iso_utc_dt(doc.get("expires_at_utc"))
                if exp_dt is None or exp_dt <= now:
                    if not dry_run:
                        doc["status"] = "EXPIRED"
                        _atomic_write_json(p, doc)
                    continue
                if str(doc.get("domain") or "").upper() == domain and str(doc.get("request_key") or "") == raw_key:
                    if str(doc.get("package_sha256") or "") == package_sha256:
                        if not dry_run and handoff_id:
                            if not doc.get("handoff_id"):
                                doc["handoff_id"] = handoff_id
                                _atomic_write_json(p, doc)
                            _associate_prepared_id_with_handoff(
                                handoff_id=handoff_id,
                                prepared_id=str(doc["prepared_id"]),
                                package_sha256=package_sha256,
                                request_key=raw_key,
                                expires_at_utc=str(doc.get("expires_at_utc") or exp_str),
                                actor=actor,
                                state_root=qroot,
                                now_str=now_str,
                            )
                        return {
                            "schema": SCHEMA_PREPARED_CHANGE,
                            "status": "EXISTS",
                            "duplicate_prevented": True,
                            "prepared_id": doc["prepared_id"],
                            "package_sha256": package_sha256,
                            "domain": domain,
                            "request_key": raw_key,
                            "target_paths": list(doc.get("target_paths") or []),
                            "authorized_operations": list(doc.get("authorized_operations") or []),
                            "source_sha256": dict(doc.get("source_sha256") or {}),
                            "after_sha256": dict(doc.get("after_sha256") or {}),
                            "base_head_sha": doc.get("base_head_sha"),
                            "reservation_id": doc.get("reservation_id"),
                            "handoff_id": doc.get("handoff_id"),
                            "expires_at_utc": doc.get("expires_at_utc"),
                            "executable": False,
                            "prepared_only": True,
                            "auto_published": False,
                            "production_allowed": False,
                            "production_touched": False,
                        }
                    raise GateAuthorizationConflictError("PREPARED_CHANGE_CONFLICT_DRIFT")

        prepared_id = _safe_id(f"PREP-{domain[:14]}-{package_sha256[:12].upper()}")
        if not dry_run and (pdir / f"{prepared_id}.json").exists():
            prepared_id = _safe_id(f"PREP-{domain[:12]}-{package_sha256[:12].upper()}-{secrets.token_hex(3).upper()}")

        reservation_id = supplied_res_id
        if want_reserve and not reservation_id:
            res_req = {
                "bounded_context": domain,
                "request_key": f"res-{raw_key[:100]}",
                "constraints": {
                    "paths": clean_paths,
                    "source_sha256": verified_sha,
                    "base_head_sha": clean_head,
                    "ttl_minutes": min(ttl_minutes, _RESERVATION_MAX_TTL_MINUTES),
                    "prepared_id": prepared_id,
                    "handoff_id": handoff_id,
                },
            }
            res_out = reserve_files_preventively(
                res_req,
                current_user=current_user,
                state_root=qroot,
                repo_root=rroot,
                identity_resolver=identity_resolver,
                now_utc=now,
                dry_run=dry_run,
            )
            reservation_id = str(res_out.get("reservation_id") or "") or None
        elif not reservation_id:
            # Preventive conflict check even when caller didn't ask to create a new reservation
            active_check = inspect_file_reservations(paths=clean_paths, state_root=qroot, now_utc=now)
            for conf in active_check.get("conflicts") or []:
                if conf.get("owner_email") != actor["email"] or str(conf.get("domain") or "").upper() != domain:
                    ov = (conf.get("overlapping_paths") or ["unknown"])[0]
                    raise GateAuthorizationConflictError(
                        f"FILE_RESERVATION_CONFLICT:{ov}:{conf.get('reservation_id')}:{conf.get('domain')}"
                    )

        if dry_run:
            return {
                "schema": SCHEMA_PREPARED_CHANGE_PREFLIGHT,
                "ok": True,
                "status": "PREFLIGHT_READY",
                "action": "PREPARE",
                "prepared_id": prepared_id,
                "package_sha256": package_sha256,
                "domain": domain,
                "request_key": raw_key,
                "target_paths": clean_paths,
                "authorized_operations": clean_ops,
                "source_sha256": verified_sha,
                "after_sha256": after_shas,
                "base_head_sha": clean_head,
                "verification_tests": clean_tests,
                "reservation_id": reservation_id,
                "expires_at_utc": exp_str,
                "executable": False,
                "prepared_only": True,
                "duplicate_detected": False,
                "production_allowed": False,
                "production_touched": False,
            }

        doc = {
            "schema": SCHEMA_PREPARED_CHANGE,
            "prepared_id": prepared_id,
            "status": "PREPARED",
            "lifecycle_state": "PREPARED",
            "executable": False,
            "prepared_only": True,
            "auto_published": False,
            "domain": domain,
            "request_key": raw_key,
            "objective": objective,
            "package_sha256": package_sha256,
            "change_spec": canonical_spec,
            "target_paths": clean_paths,
            "authorized_operations": clean_ops,
            "source_sha256": verified_sha,
            "after_sha256": after_shas,
            "base_head_sha": clean_head,
            "verification_tests": clean_tests,
            "rollback_plan": clean_rollback,
            "reservation_id": reservation_id,
            "handoff_id": handoff_id,
            "ttl_minutes": ttl_minutes,
            "created_by_email": actor["email"],
            "created_by_usuario_id": actor["usuario_id"],
            "created_by_role": actor["role_code"] or actor["role"],
            "created_at_utc": now_str,
            "expires_at_utc": exp_str,
            "released_at_utc": None,
            "released_by_email": None,
            "release_reason": None,
            "target_branch": "Edarsahub_Desarrollo",
            "production_allowed": False,
            "production_touched": False,
            "audit_trail": [
                {
                    "event": "PREPARED_CHANGE_REGISTERED",
                    "at_utc": now_str,
                    "actor_email": actor["email"],
                    "sql_usuario_id": actor["usuario_id"],
                    "package_sha256": package_sha256,
                    "reservation_id": reservation_id,
                }
            ],
        }
        _atomic_write_json(pdir / f"{prepared_id}.json", doc)
        if handoff_id:
            _associate_prepared_id_with_handoff(
                handoff_id=handoff_id,
                prepared_id=prepared_id,
                package_sha256=package_sha256,
                request_key=raw_key,
                expires_at_utc=exp_str,
                actor=actor,
                state_root=qroot,
                now_str=now_str,
            )
        return {
            **doc,
            "duplicate_prevented": False,
        }

    if dry_run:
        return _run_locked()

    lock_path = pdir / ".prepared_changes.lock"
    with open(lock_path, "a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            return _run_locked()
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def _associate_prepared_id_with_handoff(
    *,
    handoff_id: str,
    prepared_id: str,
    package_sha256: str,
    request_key: str,
    expires_at_utc: str,
    actor: Mapping[str, Any],
    state_root: Path,
    now_str: str,
) -> None:
    """Non-destructively attach prepared_id metadata to an existing canonical handoff (never duplicates)."""
    ho_path = state_root / "maintenance" / "handoffs" / f"{handoff_id}.json"
    if not ho_path.is_file():
        return
    ho_doc = _read_json_safe(ho_path)
    if not isinstance(ho_doc, dict) or ho_doc.get("handoff_id") != handoff_id:
        return
    if (
        ho_doc.get("linked_prepared_id") == prepared_id
        and ho_doc.get("linked_prepared_sha256") == package_sha256
    ):
        return
    ho_doc["linked_prepared_id"] = prepared_id
    ho_doc["linked_prepared_sha256"] = package_sha256
    ho_doc["linked_prepared_request_key"] = request_key
    ho_doc["linked_prepared_expires_at_utc"] = expires_at_utc
    ho_doc["linked_prepared_at_utc"] = now_str
    ho_doc["updated_at_utc"] = now_str
    history = ho_doc.get("history") if isinstance(ho_doc.get("history"), list) else []
    history.append({
        "at_utc": now_str,
        "event": "PREPARED_CHANGE_LINKED",
        "lifecycle_state": ho_doc.get("lifecycle_state"),
        "details": {
            "prepared_id": prepared_id,
            "package_sha256": package_sha256,
            "request_key": request_key,
            "actor_email": actor.get("email"),
        },
    })
    ho_doc["history"] = history[-100:]
    _atomic_write_json(ho_path, ho_doc)


def resolve_prepared_change_id(
    *,
    prepared_id: str | None = None,
    handoff_id: str | None = None,
    request_key: str | None = None,
    domain: str | None = None,
    state_root: Path | None = None,
    now_utc: datetime | None = None,
) -> tuple[str, str]:
    """Resolve a canonical prepared_id deterministically from prepared_id, handoff_id, or request_key (fail-closed)."""
    clean_pid = _safe_id(str(prepared_id or ""))
    if clean_pid:
        return clean_pid, "prepared_id"

    clean_hid = _safe_id(str(handoff_id or ""))
    clean_rk = str(request_key or "").strip()
    if clean_rk and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{2,120}", clean_rk):
        raise GateAuthorizationError("PREPARED_REQUEST_KEY_INVALID")

    if not clean_hid and not clean_rk:
        raise GateAuthorizationError("PREPARED_ID_REQUIRED")

    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    pdir = _prepared_changes_dir(qroot)
    clean_dom = str(domain or "").strip().upper()
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    def _is_active(d: Mapping[str, Any]) -> bool:
        if str(d.get("status") or "").upper() != "PREPARED":
            return False
        exp_dt = _parse_iso_utc_dt(d.get("expires_at_utc"))
        return exp_dt is not None and exp_dt > now

    # Fast canonical lookup via handoff.linked_prepared_id and handoff.request_key when handoff_id supplied
    candidates_by_id: dict[str, dict[str, Any]] = {}
    ho_request_key_norm = ""
    if clean_hid:
        ho_doc = _read_json_safe(qroot / "maintenance" / "handoffs" / f"{clean_hid}.json")
        if isinstance(ho_doc, dict):
            ho_request_key_norm = str(ho_doc.get("request_key") or "").strip().casefold()
            linked_pid = _safe_id(str(ho_doc.get("linked_prepared_id") or ""))
            if linked_pid:
                linked_doc = _read_json_safe(pdir / f"{linked_pid}.json")
                if isinstance(linked_doc, dict) and linked_doc.get("schema") == SCHEMA_PREPARED_CHANGE:
                    candidates_by_id[linked_pid] = linked_doc

    if pdir.is_dir():
        clean_rk_norm = clean_rk.casefold()
        for p in sorted(pdir.glob("*.json")):
            doc = _read_json_safe(p)
            if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_PREPARED_CHANGE:
                continue
            pid = str(doc.get("prepared_id") or p.stem)
            doc_rk_norm = str(doc.get("request_key") or "").strip().casefold()
            if clean_hid and str(doc.get("handoff_id") or "") == clean_hid:
                if clean_rk_norm and doc_rk_norm != clean_rk_norm:
                    continue
                candidates_by_id[pid] = doc
            elif clean_hid and ho_request_key_norm and doc_rk_norm == ho_request_key_norm:
                if clean_rk_norm and doc_rk_norm != clean_rk_norm:
                    continue
                candidates_by_id[pid] = doc
            elif not clean_hid and clean_rk_norm and doc_rk_norm == clean_rk_norm:
                candidates_by_id[pid] = doc

    if not candidates_by_id:
        raise GateAuthorizationError("PREPARED_CHANGE_NOT_FOUND")

    all_docs = list(candidates_by_id.values())
    if clean_dom:
        dom_docs = [d for d in all_docs if str(d.get("domain") or "").upper() == clean_dom]
        if not dom_docs:
            raise GateAuthorizationError("PREPARED_DOMAIN_MISMATCH")
        all_docs = dom_docs

    active_docs = [d for d in all_docs if _is_active(d)]
    pool = active_docs if active_docs else all_docs
    if len(pool) > 1:
        raise GateAuthorizationError("PREPARED_CHANGE_AMBIGUOUS")

    chosen = str(pool[0].get("prepared_id") or "")
    resolved_by = "handoff_id" if clean_hid else "request_key"
    return chosen, resolved_by


def list_active_prepared_changes_for_domain(
    domain: str,
    *,
    state_root: Path | None = None,
    now_utc: datetime | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Return read-only metadata summary of active PREPARED packages for a domain (for get_go_context)."""
    clean_dom = str(domain or "").strip().upper()
    if not clean_dom:
        return []
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    pdir = _prepared_changes_dir(qroot)
    if not pdir.is_dir():
        return []
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    items: list[dict[str, Any]] = []
    for p in sorted(pdir.glob("*.json")):
        doc = _read_json_safe(p)
        if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_PREPARED_CHANGE:
            continue
        if str(doc.get("domain") or "").upper() != clean_dom:
            continue
        if str(doc.get("status") or "").upper() != "PREPARED":
            continue
        exp_dt = _parse_iso_utc_dt(doc.get("expires_at_utc"))
        if exp_dt is None or exp_dt <= now:
            continue
        items.append({
            "prepared_id": doc.get("prepared_id"),
            "request_key": doc.get("request_key"),
            "handoff_id": doc.get("handoff_id"),
            "package_sha256": doc.get("package_sha256"),
            "base_head_sha": doc.get("base_head_sha"),
            "target_paths": list(doc.get("target_paths") or []),
            "reservation_id": doc.get("reservation_id"),
            "status": "PREPARED",
            "expires_at_utc": doc.get("expires_at_utc"),
            "created_at_utc": doc.get("created_at_utc"),
            "executable": False,
            "production_allowed": False,
        })
    items.sort(key=lambda x: str(x.get("created_at_utc") or ""), reverse=True)
    return items[:max(1, int(limit))]


def get_prepared_change_package(
    prepared_id: str = "",
    *,
    current_user: Mapping[str, Any] | None,
    domain: str | None = None,
    handoff_id: str | None = None,
    request_key: str | None = None,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    verify_integrity: bool = True,
    identity_resolver: Any = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Retrieve a non-executable PREPARED change package by prepared_id, handoff_id, or request_key with SHA-256 verification."""
    _validate_authorized_actor_identity(current_user, identity_resolver=identity_resolver)
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    rroot = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
    clean_id, resolved_by = resolve_prepared_change_id(
        prepared_id=prepared_id,
        handoff_id=handoff_id,
        request_key=request_key,
        domain=domain,
        state_root=qroot,
        now_utc=now_utc,
    )
    doc = _read_json_safe(_prepared_changes_dir(qroot) / f"{clean_id}.json")
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_PREPARED_CHANGE:
        raise GateAuthorizationError("PREPARED_CHANGE_NOT_FOUND")
    if doc.get("production_allowed") is not False or doc.get("executable") is not False:
        raise GateAuthorizationError("PREPARED_CHANGE_CONTRACT_VIOLATION")

    clean_dom = str(domain or "").strip().upper()
    if clean_dom and str(doc.get("domain") or "").upper() != clean_dom:
        raise GateAuthorizationError("PREPARED_DOMAIN_MISMATCH")

    recomputed = _compute_prepared_change_digest(
        domain=str(doc.get("domain") or ""),
        request_key=str(doc.get("request_key") or ""),
        objective=str(doc.get("objective") or ""),
        base_head_sha=str(doc.get("base_head_sha") or ""),
        change_spec=list(doc.get("change_spec") or []),
        source_sha256=doc.get("source_sha256") or {},
        verification_tests=list(doc.get("verification_tests") or []),
        rollback_plan=doc.get("rollback_plan") or "",
        target_paths=list(doc.get("target_paths") or []),
        authorized_operations=list(doc.get("authorized_operations") or []),
    )
    stored_digest = str(doc.get("package_sha256") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", stored_digest) or not hmac.compare_digest(recomputed, stored_digest):
        raise GateAuthorizationError("PREPARED_CHANGE_INTEGRITY_MISMATCH")

    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    exp_dt = _parse_iso_utc_dt(doc.get("expires_at_utc"))
    expired = exp_dt is None or exp_dt <= now
    state = str(doc.get("status") or "PREPARED").upper()
    effective_status = "EXPIRED" if (state == "PREPARED" and expired) else state

    live_sha_intact = True
    live_drift_paths: list[str] = []
    after_shas_map = doc.get("after_sha256") if isinstance(doc.get("after_sha256"), Mapping) else {}
    if verify_integrity and rroot.is_dir():
        for rel, exp_sha in (doc.get("source_sha256") or {}).items():
            fp = rroot / rel
            exp_low = str(exp_sha).lower()
            disk_sha = hashlib.sha256(fp.read_bytes()).hexdigest() if fp.is_file() else None
            if disk_sha == exp_low:
                continue
            # If the shared checkout already holds this exact package's staged target output (after_sha256),
            # verify the canonical committed HEAD blob still matches source_sha256 (fail-closed on any real drift).
            target_after = str(after_shas_map.get(rel) or "").strip().lower()
            if disk_sha and target_after and disk_sha == target_after and (rroot / ".git").exists():
                blob = subprocess.run(
                    ["git", "-C", str(rroot), "cat-file", "blob", f"HEAD:{rel}"],
                    capture_output=True, check=False, timeout=10,
                )
                if blob.returncode == 0 and hashlib.sha256(blob.stdout).hexdigest() == exp_low:
                    continue
            live_sha_intact = False
            live_drift_paths.append(rel)

    return {
        "schema": SCHEMA_PREPARED_CHANGE,
        "found": True,
        "prepared_id": clean_id,
        "resolved_by": resolved_by,
        "status": effective_status,
        "expired": expired,
        "executable": False,
        "prepared_only": True,
        "auto_published": False,
        "domain": doc.get("domain"),
        "request_key": doc.get("request_key"),
        "objective": doc.get("objective"),
        "package_sha256": stored_digest,
        "change_spec": list(doc.get("change_spec") or []),
        "target_paths": list(doc.get("target_paths") or []),
        "authorized_operations": list(doc.get("authorized_operations") or []),
        "source_sha256": dict(doc.get("source_sha256") or {}),
        "after_sha256": dict(doc.get("after_sha256") or {}),
        "base_head_sha": doc.get("base_head_sha"),
        "verification_tests": list(doc.get("verification_tests") or []),
        "rollback_plan": doc.get("rollback_plan"),
        "reservation_id": doc.get("reservation_id"),
        "handoff_id": doc.get("handoff_id"),
        "created_by_email": doc.get("created_by_email"),
        "created_at_utc": doc.get("created_at_utc"),
        "expires_at_utc": doc.get("expires_at_utc"),
        "live_sha_intact": live_sha_intact,
        "live_drift_paths": sorted(live_drift_paths),
        "production_allowed": False,
        "production_touched": False,
    }


def release_prepared_change_package(
    prepared_id: str,
    *,
    domain: str,
    reason: str,
    current_user: Mapping[str, Any] | None,
    release_reservation: bool = True,
    state_root: Path | None = None,
    identity_resolver: Any = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Safely release a PREPARED package (owner or SUPERADMIN only) and optionally its linked reservation."""
    actor = _validate_authorized_actor_identity(current_user, identity_resolver=identity_resolver)
    clean_id = _safe_id(prepared_id)
    if not clean_id:
        raise GateAuthorizationError("PREPARED_ID_REQUIRED")
    clean_dom = str(domain or "").strip().upper()
    if not clean_dom or clean_dom == "*":
        raise GateAuthorizationError("PREPARED_DOMAIN_INVALID")
    clean_reason = str(reason or "").strip()
    if len(clean_reason) < 3 or len(clean_reason) > 300:
        raise GateAuthorizationError("PREPARED_RELEASE_REASON_REQUIRED")
    _assert_no_auth_prompt_injection(clean_reason, "release_reason")

    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    pdir = _prepared_changes_dir(qroot)
    pdir.mkdir(parents=True, exist_ok=True)
    lock_path = pdir / ".prepared_changes.lock"

    linked_res_id: str | None = None
    with open(lock_path, "a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            path = pdir / f"{clean_id}.json"
            doc = _read_json_safe(path)
            if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_PREPARED_CHANGE:
                raise GateAuthorizationError("PREPARED_CHANGE_NOT_FOUND")
            if str(doc.get("domain") or "").upper() != clean_dom:
                raise GateAuthorizationError("PREPARED_DOMAIN_MISMATCH")

            is_owner = (
                int(doc.get("created_by_usuario_id") or 0) == actor["usuario_id"]
                and str(doc.get("created_by_email") or "").strip().lower() == actor["email"]
            )
            is_superadmin = str(actor.get("role_code") or "").strip().upper() == "SUPERADMIN"
            if not (is_owner or is_superadmin):
                raise GateAuthorizationError("PREPARED_RELEASE_FORBIDDEN")

            now = now_utc or datetime.now(timezone.utc)
            if now.tzinfo is None:
                now = now.replace(tzinfo=timezone.utc)
            now_str = now.strftime("%Y-%m-%dT%H:%M:%SZ")
            linked_res_id = str(doc.get("reservation_id") or "").strip() or None

            already = str(doc.get("status") or "").upper() == "RELEASED"
            if not already:
                doc["status"] = "RELEASED"
                doc["lifecycle_state"] = "RELEASED"
                doc["released_at_utc"] = now_str
                doc["released_by_email"] = actor["email"]
                doc["release_reason"] = clean_reason
                trail = doc.get("audit_trail") if isinstance(doc.get("audit_trail"), list) else []
                trail.append({
                    "event": "PREPARED_CHANGE_RELEASED",
                    "at_utc": now_str,
                    "actor_email": actor["email"],
                    "sql_usuario_id": actor["usuario_id"],
                    "reason": clean_reason,
                })
                doc["audit_trail"] = trail[-50:]
                _atomic_write_json(path, doc)
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)

    reservation_release: dict[str, Any] | None = None
    if release_reservation and linked_res_id:
        try:
            reservation_release = release_file_reservation(
                linked_res_id,
                domain=clean_dom,
                reason=clean_reason,
                current_user=current_user,
                state_root=qroot,
                identity_resolver=identity_resolver,
                now_utc=now_utc,
            )
        except GateAuthorizationError:
            reservation_release = {"reservation_id": linked_res_id, "status": "NOT_FOUND"}

    return {
        "schema": SCHEMA_PREPARED_CHANGE,
        "status": "ALREADY_RELEASED" if already else "RELEASED",
        "duplicate_prevented": already,
        "prepared_id": clean_id,
        "domain": clean_dom,
        "reservation_id": linked_res_id,
        "reservation_release": reservation_release,
        "executable": False,
        "prepared_only": True,
        "production_allowed": False,
        "production_touched": False,
    }


def inspect_prepared_source_hashes(
    *,
    domain: str,
    paths: list[str] | tuple[str, ...],
    supplied_source_sha256: Mapping[str, Any] | None = None,
    base_head_sha: str | None = None,
    current_user: Mapping[str, Any] | None = None,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    identity_resolver: Any = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """READ_ONLY side-effect-free reconciliation of live HEAD/disk SHA-256 and active reservations.

    Eliminates blind PREPARED_SOURCE_SHA256_MISMATCH retries without triggering redundant full-repo
    audits or mutating any files. Fail-closed on forbidden paths, invalid domain, or Production refs.
    """
    from modules.worker_ingress import semantic_capabilities as sem_caps

    _validate_authorized_actor_identity(current_user, identity_resolver=identity_resolver)
    clean_dom = str(domain or "").strip().upper()
    if not clean_dom or clean_dom == "*" or "PRODUCTION" in clean_dom or "PRODUCCION" in clean_dom:
        raise GateAuthorizationError("PREPARED_DOMAIN_INVALID")
    if not isinstance(paths, (list, tuple)) or not (1 <= len(paths) <= 30):
        raise GateAuthorizationError("PREPARED_PATHS_REQUIRED")

    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    rroot = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))

    clean_paths: list[str] = []
    for raw_p in paths:
        p = str(raw_p or "").strip().lstrip("./")
        if not p or "*" in p or p.endswith("/"):
            raise GateAuthorizationError(f"PREPARED_CHANGE_PATH_FORBIDDEN:{raw_p}")
        try:
            rel_p = sem_caps._dev_validate_path(p, context=clean_dom)
        except Exception as exc:
            raise GateAuthorizationError(f"PREPARED_CHANGE_PATH_FORBIDDEN:{raw_p}") from exc
        if rel_p not in clean_paths:
            clean_paths.append(rel_p)
    clean_paths.sort()

    live_head = ""
    if (rroot / ".git").exists():
        h_proc = subprocess.run(
            ["git", "-C", str(rroot), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=False, timeout=10,
        )
        if h_proc.returncode == 0:
            live_head = h_proc.stdout.strip().lower()
    requested_head = str(base_head_sha or "").strip().lower() or None
    head_ref = live_head if re.fullmatch(r"[0-9a-f]{40}", live_head) else "HEAD"
    head_matches_requested = (
        requested_head is None
        or (bool(live_head) and requested_head == live_head)
    )

    supplied_map: dict[str, str] = {}
    if isinstance(supplied_source_sha256, Mapping):
        for k, v in supplied_source_sha256.items():
            norm_k = str(k or "").strip().lstrip("./")
            norm_v = str(v or "").strip().lower()
            if norm_k and norm_v:
                supplied_map[norm_k] = norm_v

    files_out: dict[str, dict[str, Any]] = {}
    source_sha_map: dict[str, str] = {}
    mismatched_paths: list[dict[str, Any]] = []

    for rel_path in clean_paths:
        disk_path = rroot / rel_path
        exists_on_disk = disk_path.is_file()
        disk_sha = hashlib.sha256(disk_path.read_bytes()).hexdigest() if exists_on_disk else None

        exists_in_head = False
        head_sha: str | None = None
        if (rroot / ".git").exists():
            chk = subprocess.run(
                ["git", "-C", str(rroot), "cat-file", "-e", f"{head_ref}:{rel_path}"],
                capture_output=True, check=False, timeout=10,
            )
            if chk.returncode == 0:
                blob = subprocess.run(
                    ["git", "-C", str(rroot), "cat-file", "blob", f"{head_ref}:{rel_path}"],
                    capture_output=True, check=False, timeout=10,
                )
                if blob.returncode == 0:
                    exists_in_head = True
                    head_sha = hashlib.sha256(blob.stdout).hexdigest()

        effective_sha = head_sha if exists_in_head else disk_sha
        if effective_sha:
            source_sha_map[rel_path] = effective_sha

        supplied_val = supplied_map.get(rel_path)
        supplied_matches = (supplied_val is None) or (effective_sha is not None and supplied_val == effective_sha)
        if supplied_val is not None and not supplied_matches:
            mismatched_paths.append({
                "path": rel_path,
                "supplied_sha256": supplied_val,
                "live_head_sha256": head_sha,
                "live_disk_sha256": disk_sha,
                "effective_source_sha256": effective_sha,
            })

        files_out[rel_path] = {
            "exists_in_head": exists_in_head,
            "exists_on_disk": exists_on_disk,
            "head_sha256": head_sha,
            "disk_sha256": disk_sha,
            "head_disk_aligned": bool(exists_in_head and exists_on_disk and head_sha == disk_sha),
            "effective_source_sha256": effective_sha,
            "supplied_matches": supplied_matches,
        }

    res_info = inspect_file_reservations(
        paths=clean_paths,
        state_root=qroot,
        now_utc=now_utc,
    )
    active_overlaps = [
        r for r in (res_info.get("reservations") or [])
        if isinstance(r, Mapping) and r.get("active") is True
    ]

    return {
        "schema": SCHEMA_PREPARED_CHANGE_PREFLIGHT,
        "status": "SOURCE_HASHES_RECONCILED",
        "action": "INSPECT_SOURCE_HASHES",
        "domain": clean_dom,
        "base_head_sha": live_head or None,
        "requested_base_head_sha": requested_head,
        "head_matches_requested": head_matches_requested,
        "paths": clean_paths,
        "source_sha256": source_sha_map,
        "files": files_out,
        "all_supplied_hashes_match": len(mismatched_paths) == 0,
        "mismatched_paths": mismatched_paths,
        "active_reservations": active_overlaps,
        "active_reservation_conflicts": len(active_overlaps),
        "disjoint_from_active_reservations": len(active_overlaps) == 0,
        "executable": False,
        "prepared_only": True,
        "production_allowed": False,
        "production_touched": False,
    }


def preflight_prepared_change_lifecycle(
    request: Mapping[str, Any],
    *,
    current_user: Mapping[str, Any] | None,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    identity_resolver: Any = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Side-effect-free READ_ONLY preflight for AAP-07A/07B PREPARED_CHANGE_LIFECYCLE actions."""
    qroot = state_root or (Path(os.environ.get("EDARSAHUB_ROOT", "/app")) / ".git" / "universal-worker-queue")
    rroot = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
    constraints = request.get("constraints") if isinstance(request.get("constraints"), Mapping) else request
    action = str(constraints.get("action") or "INSPECT_RESERVATIONS").strip().upper()
    domain = str(request.get("bounded_context") or request.get("domain") or "").strip().upper()

    if action == "INSPECT_RESERVATIONS":
        _validate_authorized_actor_identity(current_user, identity_resolver=identity_resolver)
        info = inspect_file_reservations(
            domain=domain or None,
            paths=constraints.get("paths") or (),
            reservation_id=constraints.get("reservation_id"),
            state_root=qroot,
            now_utc=now_utc,
        )
        return {"schema": SCHEMA_PREPARED_CHANGE_PREFLIGHT, "ok": True, "status": "PREFLIGHT_READY", "action": action, **info}
    if action == "INSPECT_SOURCE_HASHES":
        info = inspect_prepared_source_hashes(
            domain=domain,
            paths=constraints.get("paths") or (),
            supplied_source_sha256=constraints.get("source_sha256") if isinstance(constraints.get("source_sha256"), Mapping) else None,
            base_head_sha=str(constraints.get("base_head_sha") or "") or None,
            current_user=current_user,
            state_root=qroot,
            repo_root=rroot,
            identity_resolver=identity_resolver,
            now_utc=now_utc,
        )
        return {"schema": SCHEMA_PREPARED_CHANGE_PREFLIGHT, "ok": True, **info}
    if action == "GET":
        info = get_prepared_change_package(
            str(constraints.get("prepared_id") or ""),
            current_user=current_user,
            domain=domain or None,
            handoff_id=str(constraints.get("handoff_id") or "") or None,
            request_key=str(constraints.get("request_key") or request.get("request_key") or "") or None,
            state_root=qroot,
            repo_root=rroot,
            identity_resolver=identity_resolver,
            now_utc=now_utc,
        )
        return {"schema": SCHEMA_PREPARED_CHANGE_PREFLIGHT, "ok": True, "action": action, **info}
    if action == "RESERVE":
        return reserve_files_preventively(
            request,
            current_user=current_user,
            state_root=qroot,
            repo_root=rroot,
            identity_resolver=identity_resolver,
            now_utc=now_utc,
            dry_run=True,
        )
    if action == "PREPARE":
        return register_prepared_change_package(
            request,
            current_user=current_user,
            state_root=qroot,
            repo_root=rroot,
            identity_resolver=identity_resolver,
            now_utc=now_utc,
            dry_run=True,
        )
    if action in {"RELEASE_RESERVATION", "RELEASE_PREPARED"}:
        _validate_authorized_actor_identity(current_user, identity_resolver=identity_resolver)
        return {
            "schema": SCHEMA_PREPARED_CHANGE_PREFLIGHT,
            "ok": True,
            "status": "PREFLIGHT_READY",
            "action": action,
            "domain": domain,
            "reservation_id": constraints.get("reservation_id"),
            "prepared_id": constraints.get("prepared_id"),
            "executable": False,
            "prepared_only": True,
            "production_allowed": False,
            "production_touched": False,
        }
    raise GateAuthorizationError(f"PREPARED_ACTION_UNSUPPORTED:{action}")
