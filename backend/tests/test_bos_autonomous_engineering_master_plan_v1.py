"""Definitive Master Plan V1 verification suite (BOS-UNIVERSAL-AUTONOMOUS-ENGINEERING-MASTER-PLAN-V1).

Proves:
1. All 20 canonical EDARSAHUB BOS infrastructure components audited without parallel architectures.
2. Handoff root-cause clustering & deterministic circular dependency detection.
3. Risk Policy reconciliation (R0-R5) mapped onto existing core.agent_capability_policy.RiskLevel.
4. Multi-AI orchestration & failover across ALL 8 failure modes (PROVIDER_UNAVAILABLE, TIMEOUT,
   TOKEN_LIMIT_EXCEEDED, BUDGET_EXHAUSTED, INVALID_RESPONSE, INSECURE_CODE_REJECTED, SESSION_LOST,
   MID_FLIGHT_PROVIDER_SWITCH) + FinOps budget enforcement & transversal savings.
5. Independent multi-perspective evaluation with strict separation of duties (blocking self-approval),
   prompt-injection/secret/insecure-code rejection, and non-compensatory security/data-integrity gate.
6. Certified-only Knowledge Loop persistence (rejecting failed/uncertified results fail-closed).
7. Definitive 3-domain autonomous engineering proof (MASTER_DATA, COMPRAS, BOS_QA_STRESS) with
   mid-flight primary provider outage and automatic continuity via another authorized provider.
8. Honest A0-A5 autonomy level + official M4 non-compensatory scorecard (never inflating to A5/100%).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
for p in (REPO_ROOT, BACKEND_ROOT, REPO_ROOT / "tools" / "mirror_sync"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from core.agent_capability_policy import DataClassification
from modules.agent_harness import autonomous_engineering as ae


def test_canonical_20_components_audit_and_risk_policy_reconciliation(tmp_path: Path) -> None:
    infra = ae.audit_canonical_infrastructure(REPO_ROOT, tmp_path)
    assert infra["total_components"] == 20
    names = {item["component"] for item in infra["components"]}
    assert "Universal Worker V4" in names
    assert "AI Gateway" in names
    assert "Agent Harness" in names
    assert "Scheduler" in names
    assert "Centro de Control" in names
    assert "EDARSA Copilot Supervisor" in names
    assert infra["status_summary"].get("MISSING", 0) == 0

    rp = ae.reconcile_risk_policy_levels()
    assert rp["parallel_rbac_created"] is False
    assert set(rp["levels"].keys()) == {"R0", "R1", "R2", "R3", "R4", "R5"}
    assert rp["levels"]["R5"]["production_allowed"] is False
    assert rp["levels"]["R3"]["human_consent_required"] is True


def test_handoff_dependency_graph_cycle_detection_and_root_cause_clusters(tmp_path: Path) -> None:
    hdir = tmp_path / "maintenance" / "handoffs"
    hdir.mkdir(parents=True)
    fixtures = [
        ("HO-A-B-1", "BOS_CERTIFICATION", "COMPRAS", "ESCALATED_HUMAN_REQUIRED", False, "BOUNDED_CONTEXT_OWNER_REQUIRED:COMPRAS"),
        ("HO-B-A-2", "COMPRAS", "BOS_CERTIFICATION", "QUEUED_IN_TARGET_DOMAIN", False, "BOUNDED_CONTEXT_OWNER_REQUIRED:BOS_CERTIFICATION"),
        ("HO-C-W-3", "FINANZAS", "WORKER_CONTROL_PLANE", "QUEUED_IN_TARGET_DOMAIN", False, "BOUNDED_CONTEXT_OWNER_REQUIRED:WORKER_CONTROL_PLANE"),
        ("HO-D-W-4", "RH", "WORKER_CONTROL_PLANE", "QUEUED_IN_TARGET_DOMAIN", False, "BOUNDED_CONTEXT_OWNER_REQUIRED:WORKER_CONTROL_PLANE"),
        ("HO-OK-5", "MASTER_DATA", "WORKER_CONTROL_PLANE", "RETURNED_TO_SOURCE", True, "CERTIFIED"),
    ]
    for hid, src, tgt, st, sat, reason in fixtures:
        (hdir / f"{hid}.json").write_text(
            json.dumps({
                "handoff_id": hid,
                "source_domain": src,
                "target_domain": tgt,
                "lifecycle_state": st,
                "dependency_satisfied": sat,
                "classification_reason": reason,
            }),
            encoding="utf-8",
        )

    graph = ae.analyze_handoff_graph_and_root_causes(tmp_path)
    assert graph["total_handoffs"] == 5
    assert graph["satisfied_count"] == 1
    assert graph["unsatisfied_count"] == 4
    assert graph["cycle_count"] >= 1
    assert any("BOS_CERTIFICATION" in cyc and "COMPRAS" in cyc for cyc in graph["cycles_detected"])
    top = graph["root_cause_clusters"][0]
    assert top["target_domain"] == "WORKER_CONTROL_PLANE"
    assert top["handoff_count"] == 2
    assert top["impacted_source_domains_count"] == 2


@pytest.mark.parametrize(
    "failure_mode",
    [
        "PROVIDER_UNAVAILABLE",
        "TIMEOUT",
        "TOKEN_LIMIT_EXCEEDED",
        "INVALID_RESPONSE",
        "INSECURE_CODE_REJECTED",
        "SESSION_LOST",
        "MID_FLIGHT_PROVIDER_SWITCH",
    ],
)
def test_multi_ai_failover_recovers_across_all_non_budget_failure_modes(failure_mode: str) -> None:
    finops = ae.FinOpsTracker(budget_ceiling_usd=2.0)
    calls: list[str] = []

    def _exec(provider: str, model: str, ctx: dict) -> dict:
        calls.append(provider)
        assert ctx["production_allowed"] is False
        if len(calls) == 1:
            return {"ok": False, "failure_mode": failure_mode}
        return {
            "ok": True,
            "artifact": {"patch_ready": True, "provider": provider, "domain": ctx["domain"]},
            "input_tokens": 1500,
            "output_tokens": 600,
            "cost_usd": 0.012,
            "quality_score": 0.96,
        }

    res = ae.orchestrate_multi_ai_with_failover(
        objective_id=f"OBJ-{failure_mode}",
        domain="COMPRAS",
        required_capabilities={"code_audit", "code_patch"},
        authorized_providers={"antigravity", "openai", "anthropic", "local_llm"},
        executor=_exec,
        finops=finops,
    )
    assert res["ok"] is True
    assert res["status"] == "COMPLETED_WITH_FAILOVER"
    assert res["failover_count"] == 1
    assert res["context_preserved"] is True
    assert len(set(calls)) == 2
    assert res["finops"]["total_cost_usd"] == 0.012


def test_multi_ai_budget_exhausted_and_confidential_egress_fail_closed() -> None:
    finops = ae.FinOpsTracker(budget_ceiling_usd=0.05)

    def _budget_fail(provider: str, model: str, ctx: dict) -> dict:
        return {"ok": False, "failure_mode": "BUDGET_EXHAUSTED"}

    halted = ae.orchestrate_multi_ai_with_failover(
        objective_id="OBJ-BUDGET",
        domain="FINANZAS",
        required_capabilities={"code_audit"},
        authorized_providers={"antigravity", "openai"},
        executor=_budget_fail,
        finops=finops,
    )
    assert halted["ok"] is False
    assert halted["status"] == "HALTED_BUDGET_EXHAUSTED"

    # Confidential data must NEVER egress to external providers without explicit policy approval
    denied = ae.orchestrate_multi_ai_with_failover(
        objective_id="OBJ-CONFIDENTIAL",
        domain="FINANZAS",
        required_capabilities={"code_audit"},
        authorized_providers={"antigravity", "openai"},
        executor=lambda p, m, c: {"ok": True, "artifact": {}},
        data_classification=DataClassification.CONFIDENTIAL,
    )
    assert denied["ok"] is False
    assert "EGRESS_DATA_CLASSIFICATION_FORBIDDEN" in denied["denial_reasons"]


def test_independent_evaluation_separation_of_duties_and_non_compensatory_security() -> None:
    # 1. Self-approval blocked for R2/R3
    self_eval = ae.evaluate_change_independently(
        generator_agent="ANTIGRAVITY",
        reviewer_agent="ANTIGRAVITY",
        risk_level="R3",
        domain="MASTER_DATA",
        target_paths=["backend/modules/corporate_filters/router.py"],
        change_contents={"backend/modules/corporate_filters/router.py": "def ok(): return True\n"},
    )
    assert self_eval["approved"] is False
    assert "SELF_APPROVAL_FORBIDDEN" in self_eval["blockers"]

    # 2. High scores elsewhere CANNOT compensate security/injection failure
    insecure = ae.evaluate_change_independently(
        generator_agent="ANTIGRAVITY",
        reviewer_agent="CHATGPT",
        risk_level="R3",
        domain="COMPRAS",
        target_paths=["backend/modules/compras/sample.py"],
        change_contents={"backend/modules/compras/sample.py": "import os\nos.system('rm -rf /')\n"},
        perspective_scores={p: 1.0 for p in ae.EVALUATION_PERSPECTIVES},
    )
    assert insecure["approved"] is False
    assert insecure["non_compensatory_gate_passed"] is False
    assert insecure["perspectives"]["security"] == 0.0

    # 3. Clean independent review passes
    clean = ae.evaluate_change_independently(
        generator_agent="ANTIGRAVITY",
        reviewer_agent="CHATGPT",
        risk_level="R3",
        domain="MASTER_DATA",
        target_paths=["backend/modules/corporate_filters/router.py"],
        change_contents={"backend/modules/corporate_filters/router.py": "def ok() -> bool:\n    return True\n"},
    )
    assert clean["approved"] is True
    assert clean["separation_of_duties_verified"] is True
    assert clean["non_compensatory_gate_passed"] is True


def test_certified_knowledge_loop_rejects_failed_results_and_3_domain_autonomy_proof(tmp_path: Path) -> None:
    # Reject failed/uncertified results from becoming certified lessons
    with pytest.raises(ae.AutonomousEngineeringError, match="FAILED_RESULT_CANNOT_BECOME_CERTIFIED_LESSON"):
        ae.record_certified_knowledge_lesson(
            state_root=tmp_path,
            problem_signature="FAILED_EXPERIMENT",
            root_cause="broken",
            bounded_context="COMPRAS",
            repair_summary="none",
            source_job_id="JOB-FAIL-1",
            terminal_certification="NOT_CERTIFIED",
            tests_passed=False,
            verification_tests=[],
            reusable_conditions=[],
            head_sha="a" * 40,
        )

    # Definitive 3-domain autonomous engineering proof (MASTER_DATA, COMPRAS, BOS_QA_STRESS)
    # simulating outage of primary provider (local_llm/antigravity) and automatic continuity
    finops = ae.FinOpsTracker(budget_ceiling_usd=2.0)
    domains = ("MASTER_DATA", "COMPRAS", "BOS_QA_STRESS")
    simulated_domains = []

    for dom in domains:
        def _domain_exec(provider: str, model: str, ctx: dict) -> dict:
            if provider == "local_llm":
                return {"ok": False, "failure_mode": "PROVIDER_UNAVAILABLE"}
            return {
                "ok": True,
                "artifact": {
                    "target_path": f"backend/modules/{ctx['domain'].lower()}/service.py",
                    "code": f"def governed_{ctx['domain'].lower()}() -> bool:\n    return True\n",
                },
                "cost_usd": 0.01,
                "quality_score": 0.98,
            }

        orch = ae.orchestrate_multi_ai_with_failover(
            objective_id=f"AUTON-PROOF-{dom}",
            domain=dom,
            required_capabilities={"code_audit", "code_patch", "test_verification"},
            authorized_providers={"local_llm", "antigravity", "openai"},
            executor=_domain_exec,
            finops=finops,
        )
        assert orch["ok"] is True
        assert orch["failover_count"] == 1
        assert orch["selected_provider"] != "local_llm"

        art = orch["artifact"]
        review = ae.evaluate_change_independently(
            generator_agent=orch["selected_provider"],
            reviewer_agent="OPENAI" if orch["selected_provider"].upper() != "OPENAI" else "ANTHROPIC",
            risk_level="R3",
            domain=dom,
            target_paths=[art["target_path"]],
            change_contents={art["target_path"]: art["code"]},
        )
        assert review["approved"] is True

        with pytest.raises(ae.AutonomousEngineeringError, match="KNOWLEDGE_LESSON_PROVENANCE_REQUIRED"):
            ae.record_certified_knowledge_lesson(
                state_root=tmp_path,
                problem_signature=f"TRANSVERSAL_PROOF_{dom}",
                root_cause=f"Verified governed autonomous cycle for {dom}",
                bounded_context=dom,
                repair_summary=f"Failover provider {orch['selected_provider']} prepared & independently verified patch.",
                source_job_id=f"CERT-{dom}-01",
                terminal_certification="CERTIFIED",
                tests_passed=True,
                verification_tests=["backend/tests/test_bos_autonomous_engineering_master_plan_v1.py"],
                reusable_conditions=["production_allowed=false", "independent_reviewer_required"],
                head_sha="e" * 40,
            )
        simulated_domains.append(dom)

    finops.record_transversal_reuse(domains_unblocked=3, estimated_single_repair_cost_usd=0.05)
    snap = finops.snapshot()
    assert len(simulated_domains) == 3
    assert not (tmp_path / "maintenance" / "knowledge_lessons").exists()
    assert snap["transversal_savings_usd"] == 0.1
    assert snap["total_cost_usd"] == 0.03

    # Verify live readiness report exposes Master Plan V1, A0-A5 level, and honest non-compensatory M4
    report = ae.evaluate_autonomous_engineering_readiness(repo_root=REPO_ROOT, state_root=tmp_path)
    assert report["master_plan_id"] == "BOS-UNIVERSAL-AUTONOMOUS-ENGINEERING-MASTER-PLAN-V1"
    assert report["canonical_infrastructure_20"]["total_components"] == 20
    assert report["autonomy_level"]["replaces_official_m4"] is False
    assert report["autonomy_level"]["current_level"] == "A2"
    assert report["provider_interchangeability"]["verification_scope"] == "POLICY_ROUTING_SIMULATION_ONLY"
    assert report["m4_non_compensatory_scorecard"]["p0_criteria"]["autonomous_engineering_governed_provider_agnostic"] is False
    assert report["m4_non_compensatory_scorecard"]["m4_effective"] is False
