"""Comprehensive certification test suite for Universal Worker V4.3 — Mega-MultiBlock Orchestration.

Covers Megamultibloques B, C, D, E, F, G, H and the Adaptive BOS real pilot (MMB01-MMB05):
- Positive, negative, contractual, integration, concurrency, stress, recovery, RBAC/security,
  and backward-compatibility (V4.0/V4.1) verification.
- Zero MongoDB, zero Production writes, zero fabricated consents, zero duplicate executions.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from tools.mirror_sync.worker_v43_planner import (
    JobNode,
    MegamultibloquePlan,
    ResourceEstimate,
    V43CircularDependencyError,
    V43PlannerError,
    from_gate_chain_v1,
    identify_certified_work,
    load_plan_state,
    save_plan_state,
)
from tools.mirror_sync.worker_v43_coordination import (
    build_canonical_domain_communication_plan,
    detect_global_duplicates,
    diagnose_and_plan_stalled_handoffs,
    propagate_dependencies_and_attribute_blockers,
    resolve_executor_for_handoff,
    verify_handoff_evidence_bundle,
)
from tools.mirror_sync.worker_v43_concurrency import (
    ConcurrencyTelemetrySnapshot,
    compute_adaptive_concurrency,
    legacy_slot_runtime_compatibility_snapshot,
    select_adaptive_wave,
)
from tools.mirror_sync.worker_v43_recovery import (
    build_selective_rollback_plan,
    plan_selective_recovery,
    reclaim_expired_reservations,
    record_recovery_to_knowledge_loop,
    recover_orchestration_after_disruption,
    recover_pending_publications,
)
from tools.mirror_sync.worker_v43_authorization import (
    check_privilege_escalation,
    compute_consolidated_package_digest,
    evaluate_consolidated_package_authorization,
    identify_required_human_decisions,
    is_generic_go_token,
)
from tools.mirror_sync.worker_v43_observability import (
    collect_v43_observability_metrics,
    run_v41_v42_v43_benchmark,
)


def _superadmin_actor() -> dict:
    return {
        "usuario_id": 8,
        "email": "ricardo@edarsa.com.mx",
        "role": "SUPERADMIN",
        "es_super_admin": True,
        "active": True,
        "scopes": ["worker:status", "worker:submit"],
        "permissions": ["RBAC_ADMIN", "WORKER_SUBMIT"],
    }


def _sample_megaplan() -> MegamultibloquePlan:
    jobs = [
        JobNode("J-A1", "COMMERCIAL_STRATEGY", "REPOSITORY_CONTRACT_AUDIT_BOUNDED", "READ_ONLY", "P1", (), ("a/1.py",), (), "ML-A", "MMB-01", "MEGA-1", estimate=ResourceEstimate(0.5, 256, 16, 0, 0.01, 20.0)),
        JobNode("J-A2", "COMMERCIAL_STRATEGY", "REPOSITORY_CONTRACT_AUDIT_BOUNDED", "READ_ONLY", "HIGH", ("J-A1",), ("a/2.py",), (), "ML-A", "MMB-01", "MEGA-1", estimate=ResourceEstimate(0.5, 256, 16, 0, 0.01, 30.0)),
        JobNode("J-B1", "UX", "REPOSITORY_CONTRACT_AUDIT_BOUNDED", "READ_ONLY", "NORMAL", (), ("b/1.js",), (), "ML-B", "MMB-02", "MEGA-1", estimate=ResourceEstimate(0.5, 256, 16, 0, 0.01, 15.0)),
        JobNode("J-B2", "UX", "PREPARED_CHANGE_LIFECYCLE", "PREPARE", "NORMAL", ("J-B1",), ("b/2.js",), (), "ML-B", "MMB-02", "MEGA-1", estimate=ResourceEstimate(0.5, 256, 16, 0, 0.01, 10.0)),
        JobNode("J-C1", "SEC_RBAC", "SQL_READONLY_PROFILE_AUDIT", "READ_ONLY_SQL", "P0", (), ("c/1.py",), (), "ML-C", "MMB-03", "MEGA-1", estimate=ResourceEstimate(0.5, 256, 16, 1, 0.01, 12.0)),
        JobNode("J-CERT", "BOS_CERTIFICATION", "REPOSITORY_CONTRACT_AUDIT_BOUNDED", "READ_ONLY", "HIGH", ("J-A2", "J-C1"), ("d/cert.py",), (), "ML-CERT", "MMB-01E", "MEGA-1", estimate=ResourceEstimate(0.5, 256, 16, 0, 0.02, 15.0)),
    ]
    return MegamultibloquePlan("MEGA-TEST-1", jobs, objective="Multi-domain test plan", base_head_sha="a" * 40)


# ============================================================================
# MEGAMULTIBLOQUE B — INTELLIGENT PLANNER V4.3
# ============================================================================

def test_v43_planner_hierarchy_critical_path_and_grouping():
    plan = _sample_megaplan()
    summary = plan.to_summary()
    assert summary["hierarchy_counts"] == {
        "megamultibloques": 1,
        "macromultibloques": 4,
        "macrolotes": 4,
        "jobs": 6,
    }
    # Critical path: J-A1 (20) -> J-A2 (30) -> J-CERT (15) = 65s
    assert summary["critical_path"]["critical_path"] == ["J-A1", "J-A2", "J-CERT"]
    assert summary["critical_path"]["total_critical_duration_seconds"] == 65.0
    assert summary["critical_path"]["slack_seconds"]["J-A1"] == 0.0
    assert summary["critical_path"]["slack_seconds"]["J-B1"] > 0.0
    groups = plan.group_by_domain_and_capability()
    assert "COMMERCIAL_STRATEGY" in groups and "UX" in groups and "SEC_RBAC" in groups
    assert summary["production_touched"] is False


def test_v43_planner_rejects_circular_dependencies_and_production():
    # Direct 2-node cycle
    with pytest.raises(V43CircularDependencyError):
        MegamultibloquePlan(
            "CYCLE-2",
            [
                JobNode("A", "UX", "READ_ONLY_CANARY", depends_on=("B",)),
                JobNode("B", "UX", "READ_ONLY_CANARY", depends_on=("A",)),
            ],
        )
    # 3-node cycle
    with pytest.raises(V43CircularDependencyError) as exc_info:
        MegamultibloquePlan(
            "CYCLE-3",
            [
                JobNode("A", "UX", "READ_ONLY_CANARY", depends_on=("C",)),
                JobNode("B", "UX", "READ_ONLY_CANARY", depends_on=("A",)),
                JobNode("C", "UX", "READ_ONLY_CANARY", depends_on=("B",)),
            ],
        )
    assert len(exc_info.value.cycle_path) >= 3
    # Self-loop
    with pytest.raises(V43CircularDependencyError):
        JobNode("SELF", "UX", "READ_ONLY_CANARY", depends_on=("SELF",))
    # Production forbidden
    with pytest.raises(V43PlannerError, match="PRODUCTION_ALLOWED_FORBIDDEN"):
        JobNode("PROD", "UX", "READ_ONLY_CANARY", **{"production_allowed": True})


def test_v43_planner_blocker_isolation_does_not_halt_independent_fronts():
    plan = _sample_megaplan()
    initial = {jid: "PENDING" for jid in plan.topological_order}
    replanned = plan.replan_on_blocker(initial, "J-A1", blocker_reason="UPSTREAM_AUDIT_BLOCKED")
    assert replanned["global_halt_prevented"] is True
    assert set(replanned["impacted_dependents"]) == {"J-A2", "J-CERT"}
    assert replanned["node_states"]["J-A2"] == "BLOCKED_UPSTREAM"
    assert replanned["node_states"]["J-CERT"] == "BLOCKED_UPSTREAM"
    # Independent fronts J-B1 and J-C1 MUST remain READY!
    assert "J-B1" in replanned["independent_ready_fronts"]
    assert "J-C1" in replanned["independent_ready_fronts"]


def test_v43_planner_checkpoint_persistence_resume_and_tamper_detection(tmp_path):
    plan = _sample_megaplan()
    qroot = tmp_path / "queue"
    states = {jid: "PENDING" for jid in plan.topological_order}
    states["J-A1"] = "CERTIFIED"
    states["J-B1"] = "RUNNING"
    saved = save_plan_state(plan, states, state_root=qroot, checkpoint_reason="MID_RUN")
    assert saved.is_file()
    resumed = load_plan_state(plan, state_root=qroot)
    assert resumed["resumed"] is True
    assert resumed["node_states"]["J-A1"] == "CERTIFIED"
    assert resumed["node_states"]["J-B1"] == "RUNNING"

    # Tamper with digest -> fail-closed
    doc = json.loads(saved.read_text(encoding="utf-8"))
    doc["plan_digest"] = "0" * 64
    saved.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(V43PlannerError, match="PLAN_STATE_DIGEST_MISMATCH"):
        load_plan_state(plan, state_root=qroot)


def test_v43_backward_compatibility_with_v40_v41_gate_chain_v1():
    chain = {
        "schema": "edarsahub.gate-chain.v1",
        "chain_id": "LEGACY-V41-CHAIN",
        "max_hops": 10,
        "start_gate_id": "G1",
        "gates": [
            {"gate_id": "G1", "job_id": "JOB-G1", "mutation_class": "READ_ONLY", "next_gate_ids": ["G2"]},
            {"gate_id": "G2", "job_id": "JOB-G2", "mutation_class": "CODE_MUTATION", "next_gate_ids": []},
        ],
    }
    plan = from_gate_chain_v1(chain, domain="WORKER_CONTROL_PLANE")
    assert list(plan.topological_order) == ["JOB-G1", "JOB-G2"]
    assert plan.jobs_by_id["JOB-G2"].depends_on == ("JOB-G1",)


# ============================================================================
# MEGAMULTIBLOQUE C — CROSS-DOMAIN COORDINATION
# ============================================================================

def _seed_handoff_file(qroot: Path, doc: dict) -> None:
    hdir = qroot / "maintenance" / "handoffs"
    hdir.mkdir(parents=True, exist_ok=True)
    payload = {"schema": "edarsahub.cross-domain-handoff.v1", **doc}
    (hdir / f"{payload['handoff_id']}.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")


def test_v43_coordination_resolves_stalled_handoffs_and_deduplicates(tmp_path):
    qroot = tmp_path / "queue"
    _seed_handoff_file(qroot, {
        "handoff_id": "HO-ARCH-SEC-STALLED-1",
        "request_key": "MMB03-DATA-GOVERNANCE-SEC-RBAC-R1",
        "source_domain": "ARCHITECTURE",
        "target_domain": "SEC_RBAC",
        "owner_domain": "SEC_RBAC",
        "handoff_mode": "READ_ONLY",
        "lifecycle_state": "ESCALATED_HUMAN_REQUIRED",
        "executor_status": "UNASSIGNED_NO_EXECUTOR",
        "exception_code": "HANDOFF_NO_EXECUTOR_STALLED",
        "requested_capability": None,
        "dependency_satisfied": False,
        "source_objective": "Coordinar revision independiente de gobernanza de datos colectivos y criterios RBAC.",
        "acceptance_criteria": ["reuse_existing_capabilities", "no_duplicate_work", "production_touched_false"],
        "compatible_capabilities": [
            {"code": "REPOSITORY_CONTRACT_AUDIT_BOUNDED", "auto_dispatch_safe": True, "modes": ["READ_ONLY"]},
            {"code": "SQL_READONLY_PROFILE_AUDIT", "auto_dispatch_safe": True, "modes": ["READ_ONLY_SQL"]},
        ],
    })
    _seed_handoff_file(qroot, {
        "handoff_id": "HO-ARCH-SEC-CERT-0",
        "request_key": "MB41-SEC-CERTIFIED-PRIOR",
        "source_domain": "ARCHITECTURE",
        "target_domain": "SEC_RBAC",
        "owner_domain": "SEC_RBAC",
        "handoff_mode": "READ_ONLY",
        "lifecycle_state": "RETURNED_TO_SOURCE",
        "executor_status": "RESOLVED",
        "requested_capability": "REPOSITORY_CONTRACT_AUDIT_BOUNDED",
        "dependency_satisfied": True,
        "resolution_job_id": "SEM-REQUEST-CERT-PRIOR",
        "evidence_link": {"certification": "CERTIFIED_READ_ONLY"},
        "source_objective": "Prior certified SEC_RBAC audit.",
    })

    diag = diagnose_and_plan_stalled_handoffs(state_root=qroot)
    assert diag["stalled_or_unassigned_count"] == 1
    assert diag["resolvable_with_compatible_executor_count"] == 1
    item = diag["plans"][0]
    assert item["executed_or_certified"] is False  # Registered handoff is NEVER executed/certified
    assert item["grants_target_permissions"] is False
    assert item["executor_resolution"]["recommended_capability"] == "REPOSITORY_CONTRACT_AUDIT_BOUNDED"
    assert len(item["reusable_certified_domain_evidence"]) == 1

    # Global deduplication detects duplicate candidate
    dedup = detect_global_duplicates(
        state_root=qroot,
        candidate_requests=[
            {"request_key": "MMB03-DATA-GOVERNANCE-SEC-RBAC-R1", "source_domain": "ARCHITECTURE", "target_domain": "SEC_RBAC", "objective": "dup"},
            {"request_key": "NEW-UNIQUE-KEY", "source_domain": "ARCHITECTURE", "target_domain": "UX", "objective": "brand new"},
        ],
    )
    assert dedup["duplicates_prevented_count"] == 1
    assert dedup["candidate_verdicts"][0]["is_duplicate"] is True
    assert dedup["candidate_verdicts"][1]["is_duplicate"] is False

    # Dependency propagation attributes exact blocker owner
    prop = propagate_dependencies_and_attribute_blockers(
        {"FRONT-BLOCKED": ["HO-ARCH-SEC-STALLED-1"], "FRONT-READY": ["HO-ARCH-SEC-CERT-0"]},
        state_root=qroot,
    )
    assert prop["auto_continuable_workfronts"] == ["FRONT-READY"]
    assert prop["workfronts"]["FRONT-BLOCKED"]["blocker_owners"] == ["SEC_RBAC"]


def test_v43_coordination_semantic_verification_fails_closed():
    handoff = {
        "handoff_id": "HO-TEST-SEM",
        "acceptance_criteria": ["reuse_existing_capabilities", "production_touched_false"],
    }
    # No evidence -> fail closed
    assert verify_handoff_evidence_bundle(handoff, None)["satisfied"] is False
    # READ_ONLY_CANARY cannot satisfy domain criteria
    canary = {"job_id": "J1", "status": "READ_ONLY_COMPLETE", "tests": "PASS", "quality_gate": "PASS", "capability": "READ_ONLY_CANARY", "production_touched": False}
    assert verify_handoff_evidence_bundle(handoff, canary, published_marker_exists=True)["satisfied"] is False
    # Missing published marker -> fail closed
    good = {"job_id": "J2", "status": "READ_ONLY_COMPLETE", "tests": "PASS", "quality_gate": "PASS", "capability": "REPOSITORY_CONTRACT_AUDIT_BOUNDED", "production_touched": False, "checks": [{"repository_evidence": {"evidence": [{"path": "a.py"}]}}]}
    assert verify_handoff_evidence_bundle(handoff, good, published_marker_exists=False)["satisfied"] is False
    # Full verifiable evidence -> satisfied
    ok = verify_handoff_evidence_bundle(handoff, good, published_marker_exists=True)
    assert ok["satisfied"] is True


def test_v43_coordination_domain_communication_distinguishes_unreachable():
    plan = build_canonical_domain_communication_plan(
        registered_domains=["UX", "SEC_RBAC", "BILLING"],
        target_domains=["UX", "SEC_RBAC", "UNKNOWN_EXTERNAL_CHAT"],
        message_key="V43-ADOPTION-NOTICE",
        summary="Adopt V4.3 contract",
    )
    assert len(plan["reachable_notices"]) == 2
    assert plan["unreachable_or_unregistered_domains"] == ["UNKNOWN_EXTERNAL_CHAT"]


# ============================================================================
# MEGAMULTIBLOQUE D — ADAPTIVE CONCURRENCY & STRESS
# ============================================================================

def test_v43_adaptive_concurrency_scales_dynamically_and_applies_backpressure():
    healthy = ConcurrencyTelemetrySnapshot(
        cpu_cores=16, cpu_load_1m=2.0, memory_total_mb=32768, memory_available_mb=24000,
        disk_used_percent=60.0, disk_available_mb=4096, sql_active_sessions=1, sql_pool_capacity=20,
    )
    dec_healthy = compute_adaptive_concurrency(healthy)
    assert dec_healthy["backpressure_level"] == "NONE"
    assert dec_healthy["effective_readonly_concurrency"] >= 4
    assert dec_healthy["effective_mutation_concurrency"] >= 2

    # 86% storage triggers preventive throttle
    preventive = ConcurrencyTelemetrySnapshot(
        cpu_cores=16, cpu_load_1m=2.0, memory_total_mb=32768, memory_available_mb=24000,
        disk_used_percent=86.0, disk_available_mb=1400, sql_active_sessions=1, sql_pool_capacity=20,
    )
    dec_prev = compute_adaptive_concurrency(preventive)
    assert dec_prev["backpressure_level"] == "HIGH"
    assert dec_prev["effective_readonly_concurrency"] <= 2
    assert dec_prev["effective_mutation_concurrency"] <= 1

    # 90.5% storage triggers CRITICAL_STOP (0 concurrency)
    blocked = ConcurrencyTelemetrySnapshot(
        cpu_cores=16, cpu_load_1m=2.0, memory_total_mb=32768, memory_available_mb=24000,
        disk_used_percent=90.5, disk_available_mb=900,
    )
    dec_blk = compute_adaptive_concurrency(blocked)
    assert dec_blk["backpressure_level"] == "CRITICAL_STOP"
    assert dec_blk["effective_readonly_concurrency"] == 0
    assert dec_blk["effective_mutation_concurrency"] == 0

    # Git writer lock held -> 0 mutations while readonly stays safe
    locked = ConcurrencyTelemetrySnapshot(
        cpu_cores=8, cpu_load_1m=1.0, memory_total_mb=16384, memory_available_mb=12000,
        disk_used_percent=55.0, disk_available_mb=4096, git_writer_lock_held=True,
    )
    dec_lock = compute_adaptive_concurrency(locked)
    assert dec_lock["effective_mutation_concurrency"] == 0
    assert dec_lock["effective_readonly_concurrency"] >= 1


def test_v43_concurrency_stress_60_jobs_zero_file_conflicts_and_gate4b1_compat():
    # 60 jobs across 6 domains, with intentional overlapping resource claims on pairs
    jobs = []
    domains = ["UX", "SEC_RBAC", "BILLING", "COMERCIAL", "INVENTARIOS", "ARCHITECTURE"]
    for i in range(60):
        dom = domains[i % len(domains)]
        # Every pair (0,1), (2,3) shares a resource claim to test strict conflict exclusion
        shared_file = f"backend/modules/{dom.lower()}/file_{i // 2}.py"
        jobs.append(
            JobNode(
                f"STRESS-{i:03d}", dom, "REPOSITORY_CONTRACT_AUDIT_BOUNDED",
                "MUTATION" if i % 3 == 0 else "READ_ONLY",
                "NORMAL", (), (shared_file,), (), f"ML-{dom}", f"MMB-{dom}", "MEGA-STRESS",
            )
        )
    plan = MegamultibloquePlan("STRESS-60", jobs)
    snap = ConcurrencyTelemetrySnapshot(
        cpu_cores=16, cpu_load_1m=1.5, memory_total_mb=32768, memory_available_mb=24000,
        disk_used_percent=50.0, disk_available_mb=8192,
        active_file_reservations=("backend/modules/ux/file_0.py",),
    )
    states = {jid: "PENDING" for jid in plan.topological_order}
    sel = select_adaptive_wave(plan, states, snap)
    wave = sel["selected_wave"]
    assert len(wave) >= 4
    # Verify ZERO overlapping resource claims inside selected wave
    seen_claims: set[str] = set()
    for jid in wave:
        claims = set(plan.jobs_by_id[jid].resource_claims)
        assert not (seen_claims & claims), f"Conflict detected in wave for {jid}"
        seen_claims.update(claims)
    # Verify reserved mutation file was deferred
    assert "STRESS-000" not in wave
    # Verify Gate4B1 legacy slot compatibility
    compat = legacy_slot_runtime_compatibility_snapshot()
    assert compat["production_touched"] is False


# ============================================================================
# MEGAMULTIBLOQUE E — AUTONOMY & SELECTIVE RECOVERY
# ============================================================================

def test_v43_recovery_disruptions_selective_retry_reservations_publications_rollback_kl(tmp_path):
    qroot = tmp_path / "queue"
    plan = _sample_megaplan()

    # Seed certified result for J-A1 (with published marker) and pending publication for J-B1
    (qroot / "results").mkdir(parents=True)
    (qroot / "published").mkdir(parents=True)
    (qroot / "results" / "J-A1.json").write_text(json.dumps({
        "job_id": "J-A1", "status": "READ_ONLY_COMPLETE", "certification": "CERTIFIED_READ_ONLY",
        "tests": "PASS", "quality_gate": "PASS", "production_touched": False, "blockers": [],
    }), encoding="utf-8")
    (qroot / "published" / "J-A1.json").write_text("published=2026-12-19T00:00:00Z\n", encoding="utf-8")
    (qroot / "results" / "J-B1.json").write_text(json.dumps({
        "job_id": "J-B1", "status": "INTEGRATED", "certification": "PENDING_AUDIT_EVIDENCE",
        "development_sha": "b" * 40, "tests": "PASS", "quality_gate": "PASS", "production_touched": False,
    }), encoding="utf-8")

    # Seed one expired reservation and one active reservation
    rdir = qroot / "maintenance" / "file_reservations"
    rdir.mkdir(parents=True)
    past = (datetime.now(timezone.utc) - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    future = (datetime.now(timezone.utc) + timedelta(minutes=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (rdir / "RES-EXPIRED.json").write_text(json.dumps({"reservation_id": "RES-EXPIRED", "status": "ACTIVE", "domain": "UX", "paths": ["x.py"], "expires_at_utc": past}), encoding="utf-8")
    (rdir / "RES-ACTIVE.json").write_text(json.dumps({"reservation_id": "RES-ACTIVE", "status": "ACTIVE", "domain": "UX", "paths": ["y.py"], "expires_at_utc": future}), encoding="utf-8")

    # Save checkpoint with J-C1 interrupted in RUNNING
    states = {jid: "PENDING" for jid in plan.topological_order}
    states["J-A1"] = "CERTIFIED"
    states["J-C1"] = "RUNNING"
    save_plan_state(plan, states, state_root=qroot)

    # Test recovery across all 3 disruption scenarios
    for disruption in ("AGY_DISCONNECT", "CONTAINER_RESTART", "WORKER_RESTART"):
        rec = recover_orchestration_after_disruption(plan, disruption_type=disruption, state_root=qroot)
        assert rec["zero_state_loss"] is True
        assert rec["restarted_entire_megamultibloque"] is False
        assert "J-A1" in rec["skipped_already_certified"]
        assert rec["pending_publications_detected"] == 1
        assert rec["production_touched"] is False

    # Verify expired reservation reclaimed and active preserved
    res_check = reclaim_expired_reservations(state_root=qroot, dry_run=True)
    assert res_check["preserved_active_count"] == 1
    assert json.loads((rdir / "RES-EXPIRED.json").read_text())["status"] == "EXPIRED_RECLAIMED"

    # Selective retry preserves certified siblings
    sel = plan_selective_recovery(plan, {"J-A1": "CERTIFIED", "J-A2": "FAILED", "J-B1": "CERTIFIED", "J-B2": "PENDING", "J-C1": "PENDING", "J-CERT": "PENDING"}, "J-A2")
    assert sel["action"] == "SELECTIVE_IDEMPOTENT_RETRY"
    assert sel["restarted_entire_megamultibloque"] is False
    assert set(sel["preserved_certified_jobs"]) == {"J-A1", "J-B1"}
    assert sel["idempotency_key"].startswith("RETRY-J-A2-A1-")

    # Selective rollback rejects overlap with certified commits
    with pytest.raises(ValueError, match="SELECTIVE_ROLLBACK_OVERLAPS_PRESERVED_CERTIFIED"):
        build_selective_rollback_plan(
            plan_id="MEGA-1", target_package_id="PKG-2",
            commits_to_revert=["c1"], certified_commits_to_preserve=["c1"], verification_tests=["t.py"],
        )
    rb = build_selective_rollback_plan(
        plan_id="MEGA-1", target_package_id="PKG-2",
        commits_to_revert=["c2", "c3"], certified_commits_to_preserve=["c1"], verification_tests=["t.py"],
    )
    assert len(rb["rollback_plan_sha256"]) == 64
    assert rb["steps"][0]["commit_sha"] == "c3"  # reverse chronological order

    # Knowledge Loop integration
    kl = record_recovery_to_knowledge_loop(
        state_root=qroot,
        incident_code="V43_TRANSIENT_WORKER_RESTART",
        domain="WORKER_CONTROL_PLANE",
        root_cause="Worker container restarted mid-wave",
        verified_solution="Atomic checkpoint resume skipping certified siblings",
        evidence_refs=["J-A1"],
        prevention_rule="Always persist atomic V4.3 plan checkpoints",
    )
    assert kl["recorded"] is True
    assert Path(kl["path"]).is_file()


# ============================================================================
# MEGAMULTIBLOQUE F — RBAC & CONSOLIDATED AUTHORIZATIONS
# ============================================================================

def test_v43_authorization_stage_separation_generic_go_and_consolidated_scope():
    actor = _superadmin_actor()
    base_sha = "a" * 40
    jobs = [
        {"job_id": "J1", "domain": "WORKER_CONTROL_PLANE", "paths": ["tools/mirror_sync/worker_v43_planner.py"], "operations": ["write_file"]},
        {"job_id": "J2", "domain": "WORKER_CONTROL_PLANE", "paths": ["tools/mirror_sync/worker_v43_coordination.py"], "operations": ["write_file"]},
    ]
    allowed_paths = ["tools/mirror_sync/worker_v43_planner.py", "tools/mirror_sync/worker_v43_coordination.py"]

    # READ and PREPARE succeed under valid RBAC without mutation consent
    assert evaluate_consolidated_package_authorization(None, stage="READ", actor=actor, target_domain="WORKER_CONTROL_PLANE", target_branch="Edarsahub_Desarrollo", base_head_sha=base_sha, jobs=jobs)["authorized"] is True
    assert evaluate_consolidated_package_authorization(None, stage="PREPARE", actor=actor, target_domain="WORKER_CONTROL_PLANE", target_branch="Edarsahub_Desarrollo", base_head_sha=base_sha, jobs=jobs)["authorized"] is True

    # PROMOTE is ALWAYS hard-blocked
    promo = evaluate_consolidated_package_authorization(None, stage="PROMOTE", actor=actor, target_domain="WORKER_CONTROL_PLANE", target_branch="Edarsahub_Desarrollo", base_head_sha=base_sha, jobs=jobs)
    assert promo["authorized"] is False
    assert "PRODUCTION" in promo["reason"]

    # Generic GO MUST fail closed for EXECUTE/INTEGRATE
    assert is_generic_go_token("GO — KEEP EVOLVING.") is True
    gen_auth = {"authorization_id": "GO", "consent_evidence": "GO — KEEP EVOLVING.", "human_approved": True, "production_allowed": False}
    gen_res = evaluate_consolidated_package_authorization(gen_auth, stage="EXECUTE", actor=actor, target_domain="WORKER_CONTROL_PLANE", target_branch="Edarsahub_Desarrollo", base_head_sha=base_sha, jobs=jobs)
    assert gen_res["authorized"] is False
    assert gen_res["reason"] == "GENERIC_GO_NOT_VALID_MUTATION_AUTHORIZATION"

    # Valid consolidated scoped package authorization
    future = (datetime.now(timezone.utc) + timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ")
    pkg_digest = compute_consolidated_package_digest(
        domain="WORKER_CONTROL_PLANE", target_branch="Edarsahub_Desarrollo", base_head_sha=base_sha,
        allowed_paths=allowed_paths, authorized_operations=["write_file"], job_ids=["J1", "J2"],
    )
    valid_auth = {
        "authorization_id": "GO-WK-V43-PKG-001",
        "consent_evidence": "APPROVAL-WK-V43-PKG-001-VERIFIED",
        "human_approved": True,
        "revoked": False,
        "domain": "WORKER_CONTROL_PLANE",
        "target_branch": "Edarsahub_Desarrollo",
        "base_head_sha": base_sha,
        "allowed_paths": allowed_paths,
        "authorized_operations": ["write_file"],
        "authorized_job_ids": ["J1", "J2"],
        "package_digest": pkg_digest,
        "expires_at_utc": future,
        "production_allowed": False,
    }
    ok_exec = evaluate_consolidated_package_authorization(valid_auth, stage="EXECUTE", actor=actor, target_domain="WORKER_CONTROL_PLANE", target_branch="Edarsahub_Desarrollo", base_head_sha=base_sha, jobs=jobs)
    assert ok_exec["authorized"] is True
    assert ok_exec["consolidated_jobs_covered"] == ["J1", "J2"]

    # Revocation immediately blocks
    revoked_res = evaluate_consolidated_package_authorization(valid_auth, stage="EXECUTE", actor=actor, target_domain="WORKER_CONTROL_PLANE", target_branch="Edarsahub_Desarrollo", base_head_sha=base_sha, jobs=jobs, revoked_authorization_ids=["GO-WK-V43-PKG-001"])
    assert revoked_res["authorized"] is False
    assert revoked_res["reason"] == "AUTHORIZATION_REVOKED"

    # Path outside original scope fails closed
    extra_jobs = jobs + [{"job_id": "J3", "domain": "WORKER_CONTROL_PLANE", "paths": ["backend/server.py"], "operations": ["write_file"]}]
    out_res = evaluate_consolidated_package_authorization(valid_auth, stage="EXECUTE", actor=actor, target_domain="WORKER_CONTROL_PLANE", target_branch="Edarsahub_Desarrollo", base_head_sha=base_sha, jobs=extra_jobs)
    assert out_res["authorized"] is False
    assert "OUTSIDE_ORIGINAL_SCOPE" in out_res["reason"]

    # Synthetic identity & privilege escalation blocked
    synth = {"usuario_id": 1, "email": "worker@edarsahub.local", "role": "SUPERADMIN", "es_super_admin": True}
    ok_priv, reason_priv = check_privilege_escalation(actor=synth, stage="EXECUTE", target_domain="UX")
    assert ok_priv is False
    assert reason_priv == "SYNTHETIC_OR_INVALID_ACTOR_IDENTITY"

    # Human decision classifier
    hd = identify_required_human_decisions([
        {"package_id": "P-READ", "domain": "UX", "stage": "READ"},
        {"package_id": "P-MUT", "domain": "WORKER_CONTROL_PLANE", "stage": "EXECUTE", "has_verified_authorization": False},
        {"package_id": "P-PROD", "domain": "UX", "stage": "PROMOTE"},
    ])
    assert hd["autonomous_ready_count"] == 1
    assert hd["human_decisions_required_count"] == 2


# ============================================================================
# MEGAMULTIBLOQUE G & SECTION 12 — OBSERVABILITY, REAL BENCHMARK & ADAPTIVE BOS PILOT
# ============================================================================

def test_v43_real_comparative_benchmark_and_observability(tmp_path):
    bench = run_v41_v42_v43_benchmark()
    assert bench["production_touched"] is False
    r41 = bench["results"]["V4.1"]
    r42 = bench["results"]["V4.2"]
    r43 = bench["results"]["V4.3"]
    # V4.3 MUST demonstrate real measured speedup over V4.1 and V4.2, duplicate avoidance, and lower human interventions
    assert r43["wall_clock_seconds"] < r41["wall_clock_seconds"]
    assert r43["wall_clock_seconds"] <= r42["wall_clock_seconds"]
    assert r43["duplicates_avoided"] == 2
    assert r43["human_interventions_required"] < r41["human_interventions_required"]
    assert r43["execution_cost_usd"] < r41["execution_cost_usd"]

    obs = collect_v43_observability_metrics(repo_root=REPO_ROOT, state_root=tmp_path / "empty_q")
    assert obs["production_touched"] is False
    for key in (
        "certified_jobs_per_hour",
        "macrolotes_completed_per_hour",
        "macromultibloques_completed",
        "megamultibloques_completed",
        "execution_time_mean_seconds",
        "execution_time_p95_seconds",
        "dependency_wait_mean_seconds",
        "authorization_wait_mean_seconds",
        "resource_utilization",
        "duplicate_jobs_avoided",
        "human_interventions_required",
        "auto_recoveries_succeeded",
        "execution_cost_usd",
        "first_attempt_certification_rate_percent",
        "performance_by_domain",
        "performance_by_executor",
    ):
        assert key in obs["metrics"]


def test_v43_adaptive_bos_real_pilot_mmb01_to_mmb04_no_mmb05(tmp_path):
    """Pilot test modeling real Adaptive BOS fronts (MMB01-A..E, MMB02, MMB03, MMB04; MMB05 absent)."""
    pilot_jobs = [
        # MMB01-A..D already integrated/certified commits (reused without re-execution!)
        JobNode("EDARSAHUB-MB41-M8-2A-GRANULAR-CONSENT-R1-20261219", "COMMERCIAL_STRATEGY", "DEVELOPMENT_MUTATION_BOUNDED", "READ_ONLY", "HIGH", (), ("backend/modules/comercial_benchmark/collective_consent.py",), (), "ML-MMB01-A", "MMB01-A", "MEGA-ADAPTIVE-BOS"),
        JobNode("EDARSAHUB-MB41-M8-2B-SAFE-AGGREGATION-R1-20261219", "COMMERCIAL_STRATEGY", "DEVELOPMENT_MUTATION_BOUNDED", "READ_ONLY", "HIGH", (), ("backend/modules/comercial_benchmark/safe_aggregation.py",), (), "ML-MMB01-A", "MMB01-A", "MEGA-ADAPTIVE-BOS"),
        JobNode("EDARSAHUB-MB41-M8-2C-COMMERCIAL-NEUTRALITY-R1-20261219", "COMMERCIAL_STRATEGY", "DEVELOPMENT_MUTATION_BOUNDED", "READ_ONLY", "HIGH", (), ("backend/modules/comercial_benchmark/commercial_neutrality.py",), (), "ML-MMB01-A", "MMB01-A", "MEGA-ADAPTIVE-BOS"),
        JobNode("EDARSAHUB-MB41-M8-3-COLLECTIVE-BENCHMARK-R1-20261219", "COMMERCIAL_STRATEGY", "DEVELOPMENT_MUTATION_BOUNDED", "READ_ONLY", "HIGH", ("EDARSAHUB-MB41-M8-2A-GRANULAR-CONSENT-R1-20261219", "EDARSAHUB-MB41-M8-2B-SAFE-AGGREGATION-R1-20261219"), ("backend/modules/comercial_benchmark/collective_benchmark_adapter.py",), (), "ML-MMB01-A", "MMB01-A", "MEGA-ADAPTIVE-BOS"),
        JobNode("EDARSAHUB-MB41-M8-4-JARVIS-PROACTIVE-R1-20261219", "IA_ASSISTANT", "DEVELOPMENT_MUTATION_BOUNDED", "READ_ONLY", "HIGH", ("EDARSAHUB-MB41-M8-3-COLLECTIVE-BENCHMARK-R1-20261219",), ("backend/modules/ia_assistant/proactive_collective_advisor.py",), (), "ML-MMB01-B", "MMB01-B", "MEGA-ADAPTIVE-BOS"),
        JobNode("EDARSAHUB-MB41-M8-5-PREDICTIVE-PRESCRIPTIVE-R1-20261219", "COMMERCIAL_STRATEGY", "DEVELOPMENT_MUTATION_BOUNDED", "READ_ONLY", "HIGH", ("EDARSAHUB-MB41-M8-3-COLLECTIVE-BENCHMARK-R1-20261219",), ("backend/modules/comercial_benchmark/predictive_prescriptive.py",), (), "ML-MMB01-B", "MMB01-B", "MEGA-ADAPTIVE-BOS"),
        JobNode("EDARSAHUB-MB41-M8-6-SMART-SOURCING-R1-20261219", "COMMERCIAL_STRATEGY", "DEVELOPMENT_MUTATION_BOUNDED", "READ_ONLY", "HIGH", ("EDARSAHUB-MB41-M8-2C-COMMERCIAL-NEUTRALITY-R1-20261219",), ("backend/modules/comercial_benchmark/smart_sourcing.py",), (), "ML-MMB01-B", "MMB01-B", "MEGA-ADAPTIVE-BOS"),
        JobNode("EDARSAHUB-MB41-M8-7-GOVERNED-JARVIS-R1-20261219", "ARCHITECTURE", "DEVELOPMENT_MUTATION_BOUNDED", "READ_ONLY", "HIGH", ("EDARSAHUB-MB41-M8-4-JARVIS-PROACTIVE-R1-20261219",), ("backend/modules/ia_assistant/governed_jarvis_policy.py",), (), "ML-MMB01-B", "MMB01-B", "MEGA-ADAPTIVE-BOS"),
        JobNode("EDARSAHUB-MB41-M8-8-VALUE-TRACKER-CERTIFICATION-R1-20261219", "COMMERCIAL_STRATEGY", "DEVELOPMENT_MUTATION_BOUNDED", "READ_ONLY", "HIGH", ("EDARSAHUB-MB41-M8-5-PREDICTIVE-PRESCRIPTIVE-R1-20261219",), ("backend/modules/comercial_benchmark/value_tracker.py",), (), "ML-MMB01-C", "MMB01-C", "MEGA-ADAPTIVE-BOS"),
        JobNode("EDARSAHUB-MB41-M8-9-ETHICAL-MONETIZATION-R1-20261219", "COMMERCIAL_STRATEGY", "DEVELOPMENT_MUTATION_BOUNDED", "READ_ONLY", "HIGH", ("EDARSAHUB-MB41-M8-8-VALUE-TRACKER-CERTIFICATION-R1-20261219",), ("backend/modules/comercial_benchmark/ethical_monetization.py",), (), "ML-MMB01-C", "MMB01-C", "MEGA-ADAPTIVE-BOS"),
        JobNode("EDARSAHUB-MB41-M8-10-MANUFACTURER-INTEL-DATA-CREDITS-R1-20261219", "COMMERCIAL_STRATEGY", "DEVELOPMENT_MUTATION_BOUNDED", "READ_ONLY", "HIGH", ("EDARSAHUB-MB41-M8-2B-SAFE-AGGREGATION-R1-20261219", "EDARSAHUB-MB41-M8-2C-COMMERCIAL-NEUTRALITY-R1-20261219"), ("backend/modules/comercial_benchmark/manufacturer_data_credits.py",), (), "ML-MMB01-D", "MMB01-D", "MEGA-ADAPTIVE-BOS"),
        # Independent coordination fronts MMB02, MMB03, MMB04 (referencing existing handoffs, NOT duplicating)
        JobNode("PILOT-MMB02-UX-COORD", "UX", "REPOSITORY_CONTRACT_AUDIT_BOUNDED", "READ_ONLY", "NORMAL", ("EDARSAHUB-MB41-M8-8-VALUE-TRACKER-CERTIFICATION-R1-20261219",), ("frontend/src/pages/TableroEjecutivo.js",), (), "ML-MMB02", "MMB02", "MEGA-ADAPTIVE-BOS", handoff_id="HO-ARCHITECTURE-UX-4890F5CCAAD3A526"),
        JobNode("PILOT-MMB03-SECRBAC-GOV", "SEC_RBAC", "REPOSITORY_CONTRACT_AUDIT_BOUNDED", "READ_ONLY", "P1", ("EDARSAHUB-MB41-M8-10-MANUFACTURER-INTEL-DATA-CREDITS-R1-20261219",), ("backend/modules/comercial_benchmark/collective_consent.py",), (), "ML-MMB03", "MMB03", "MEGA-ADAPTIVE-BOS", handoff_id="HO-ARCHITECTURE-SECRBAC-27E9A59C95045D15"),
        JobNode("PILOT-MMB04-FINOPS-ECON", "BILLING", "REPOSITORY_CONTRACT_AUDIT_BOUNDED", "READ_ONLY", "HIGH", ("EDARSAHUB-MB41-M8-9-ETHICAL-MONETIZATION-R1-20261219",), ("backend/modules/agent_harness/ai_inference_authority.py",), (), "ML-MMB04", "MMB04", "MEGA-ADAPTIVE-BOS", handoff_id="HO-ARCHITECTURE-BILLING-1EFF06DCF46691C2"),
        # MMB01-E transversal certification depends on all fronts
        JobNode("PILOT-MMB01E-TRANSVERSAL-CERT", "BOS_CERTIFICATION", "REPOSITORY_CONTRACT_AUDIT_BOUNDED", "READ_ONLY", "P1", ("PILOT-MMB02-UX-COORD", "PILOT-MMB03-SECRBAC-GOV", "PILOT-MMB04-FINOPS-ECON"), ("docs/ARCHITECTURE/MB41_ADAPTIVE_BOS_HYBRID_MODEL_V1.md",), (), "ML-MMB01-E", "MMB01-E", "MEGA-ADAPTIVE-BOS", handoff_id="HO-ARCHITECTURE-BOSCERTIFICATI-EB8AD8EA80C073BB"),
    ]
    plan = MegamultibloquePlan("PILOT-ADAPTIVE-BOS-V43", pilot_jobs, objective="Adaptive BOS Mega-MultiBlock Pilot")
    assert "MMB05" not in plan.macromultibloques

    certified_commits = {
        "EDARSAHUB-MB41-M8-2A-GRANULAR-CONSENT-R1-20261219": "399f586716fe8011843fd58a00c3e6c969877518",
        "EDARSAHUB-MB41-M8-2B-SAFE-AGGREGATION-R1-20261219": "c2501857496a2e494e66819514b464ac99d46901",
        "EDARSAHUB-MB41-M8-2C-COMMERCIAL-NEUTRALITY-R1-20261219": "d06c72c88c3b1e06522231842a8806ca24e7e4b5",
        "EDARSAHUB-MB41-M8-3-COLLECTIVE-BENCHMARK-R1-20261219": "0b93354f4489bdcb1e54223c5f7478e7ea5d81c9",
        "EDARSAHUB-MB41-M8-4-JARVIS-PROACTIVE-R1-20261219": "6a65fc9bedd23b7e242a41dd56f01774a2f07e31",
        "EDARSAHUB-MB41-M8-5-PREDICTIVE-PRESCRIPTIVE-R1-20261219": "6ea0112dca",
        "EDARSAHUB-MB41-M8-6-SMART-SOURCING-R1-20261219": "5bb6613a74",
        "EDARSAHUB-MB41-M8-7-GOVERNED-JARVIS-R1-20261219": "bacc2e1886",
        "EDARSAHUB-MB41-M8-8-VALUE-TRACKER-CERTIFICATION-R1-20261219": "70f52dd44b",
        "EDARSAHUB-MB41-M8-9-ETHICAL-MONETIZATION-R1-20261219": "dd4204ff9a",
        "EDARSAHUB-MB41-M8-10-MANUFACTURER-INTEL-DATA-CREDITS-R1-20261219": "831b62540f",
    }
    scan = identify_certified_work(plan, state_root=tmp_path / "q", known_certified_commits=certified_commits)
    assert scan["certified_count"] == 11
    assert scan["remaining_count"] == 4

    states = {jid: ("SKIP_ALREADY_CERTIFIED" if jid in scan["certified_jobs"] else "PENDING") for jid in plan.topological_order}
    ready_wave = plan.independent_fronts(states)
    # MMB02, MMB03, MMB04 are immediately parallelizable in one wave without repeating M8.2A-M8.10!
    assert set(ready_wave) == {"PILOT-MMB02-UX-COORD", "PILOT-MMB03-SECRBAC-GOV", "PILOT-MMB04-FINOPS-ECON"}
    assert "PILOT-MMB01E-TRANSVERSAL-CERT" not in ready_wave  # waits for MMB02/03/04
