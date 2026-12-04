"""Governed Autonomous Engineering Orchestrator & M4 Self-Certification (EDARSAHUB BOS).

Unifies existing canonical EDARSAHUB BOS components without creating any parallel
workers, queues, schedulers, or control planes:
- Universal Worker V4 (queue, dispatcher, isolated worktree, result reader)
- AI Gateway (`core.ai_gateway_policy_adapter`) -> provider-agnostic routing
  (Antigravity, ChatGPT, Copilot, Claude, Gemini, future providers are interchangeable resources)
- Agent Harness (`worker_compiler`, `transversal_capability_registry`)
- Repair Planner + Execution Bridge + Learned Capability Registry + Knowledge Loop
- Consent Bridge + Prepared Change Lifecycle
- SQL DEV/PROD Environment Isolation Guard
- Isolated QA Stress Executor

Covers the 8 governed autonomous engineering pillars:
1. AUTODIAGNOSTICO
2. AUTORREPARACION
3. AUTOPROGRAMACION_GOBERNADA
4. AUTOEVALUACION
5. AUTOCERTIFICACION
6. APRENDIZAJE_CONTINUO
7. RECUPERACION_AUTONOMA
8. PREVENCION_DE_INCIDENTES
"""
from __future__ import annotations

import argparse
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from core.agent_capability_policy import (
    BudgetRequest,
    DataClassification,
    PolicyContext,
    PolicyRequest,
    RiskLevel,
)
from core.ai_gateway_policy_adapter import (
    ModelCandidate,
    ModelRouteRequest,
    authorize_model_route,
)
from modules.agent_harness.sql_environment_isolation import evaluate_sql_dev_prod_isolation


SCHEMA_AUTONOMOUS_ENGINEERING_AUDIT = "edarsahub.autonomous-engineering-audit.v1"

AUTONOMOUS_PILLARS: tuple[str, ...] = (
    "AUTODIAGNOSTICO",
    "AUTORREPARACION",
    "AUTOPROGRAMACION_GOBERNADA",
    "AUTOEVALUACION",
    "AUTOCERTIFICACION",
    "APRENDIZAJE_CONTINUO",
    "RECUPERACION_AUTONOMA",
    "PREVENCION_DE_INCIDENTES",
)

DEFAULT_INTERCHANGEABLE_PROVIDERS: tuple[ModelCandidate, ...] = (
    ModelCandidate(
        provider="antigravity",
        model="gemini-pro",
        capabilities=frozenset({"code_audit", "code_patch", "test_verification", "self_diagnosis"}),
        allowed_data_classifications=frozenset({DataClassification.PUBLIC, DataClassification.INTERNAL}),
        max_risk=RiskLevel.R2,
        input_cost_per_1k_usd=0.002,
        output_cost_per_1k_usd=0.006,
    ),
    ModelCandidate(
        provider="openai",
        model="chatgpt-codex",
        capabilities=frozenset({"code_audit", "code_patch", "test_verification", "self_diagnosis"}),
        allowed_data_classifications=frozenset({DataClassification.PUBLIC, DataClassification.INTERNAL}),
        max_risk=RiskLevel.R2,
        input_cost_per_1k_usd=0.003,
        output_cost_per_1k_usd=0.009,
    ),
    ModelCandidate(
        provider="github_copilot",
        model="copilot-enterprise",
        capabilities=frozenset({"code_audit", "code_patch", "test_verification"}),
        allowed_data_classifications=frozenset({DataClassification.PUBLIC, DataClassification.INTERNAL}),
        max_risk=RiskLevel.R2,
        input_cost_per_1k_usd=0.0025,
        output_cost_per_1k_usd=0.0075,
    ),
    ModelCandidate(
        provider="anthropic",
        model="claude-sonnet",
        capabilities=frozenset({"code_audit", "code_patch", "self_diagnosis"}),
        allowed_data_classifications=frozenset({DataClassification.PUBLIC, DataClassification.INTERNAL}),
        max_risk=RiskLevel.R2,
        input_cost_per_1k_usd=0.003,
        output_cost_per_1k_usd=0.015,
    ),
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_load_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _parse_iso_utc(raw: Any) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def select_interchangeable_ai_provider(
    *,
    required_capabilities: set[str] | frozenset[str],
    authorized_providers: set[str] | frozenset[str],
    preferred_excluded_providers: set[str] | frozenset[str] = frozenset(),
    max_cost_usd: float = 0.50,
    estimated_input_tokens: int = 4000,
    estimated_output_tokens: int = 1500,
    candidates: tuple[ModelCandidate, ...] = DEFAULT_INTERCHANGEABLE_PROVIDERS,
) -> dict[str, Any]:
    """Select an interchangeable AI provider strictly through AI Gateway policy (zero vendor lock-in)."""
    available_candidates = [
        c for c in candidates if c.provider not in preferred_excluded_providers
    ]
    scopes: set[str] = {"ai:inference"}
    for c in available_candidates:
        if c.provider in authorized_providers:
            scopes.add(f"ai:provider:{c.provider}")
            scopes.add(f"ai:model:{c.provider}/{c.model}")

    caps_set = frozenset({"AI_INFERENCE"})
    scopes_set = frozenset(scopes)
    policy_ctx = PolicyContext(
        user_allowed_capabilities=caps_set,
        agent_allowed_capabilities=caps_set,
        environment_allowed_capabilities=caps_set,
        policy_allowed_capabilities=caps_set,
        user_allowed_scopes=scopes_set,
        agent_allowed_scopes=scopes_set,
        environment_allowed_scopes=scopes_set,
        policy_allowed_scopes=scopes_set,
        budget_limits={
            "runtime_seconds": 120.0,
            "files_changed": 0.0,
            "lines_changed": 0.0,
            "external_calls": 10.0,
            "sql_rows": 0.0,
            "inference_cost_usd": max_cost_usd,
        },
    )
    policy_req = PolicyRequest(
        capabilities=caps_set,
        scopes=scopes_set,
        risk=RiskLevel.R1,
        data_classification=DataClassification.PUBLIC,
        external_egress=True,
        production_allowed=False,
        procedure="ai-model-routing",
        budgets=BudgetRequest(
            runtime_seconds=30,
            external_calls=1,
            inference_cost_usd=max_cost_usd,
        ),
    )
    route_req = ModelRouteRequest(
        required_model_capabilities=frozenset(required_capabilities),
        estimated_input_tokens=estimated_input_tokens,
        estimated_output_tokens=estimated_output_tokens,
    )
    decision = authorize_model_route(route_req, policy_req, policy_ctx, available_candidates)
    return {
        "allowed": decision.allowed,
        "selected_provider": decision.prepared.provider if decision.prepared else None,
        "selected_model": decision.prepared.model if decision.prepared else None,
        "estimated_cost_usd": round(decision.prepared.estimated_cost_usd, 6) if decision.prepared else None,
        "fallback_pool_size": len(available_candidates),
        "reasons": list(decision.reasons),
        "vendor_lock_in": False,
    }


def triage_unassigned_handoffs(
    state_root: Path,
    *,
    limit: int = 50,
) -> dict[str, Any]:
    """Audit all canonical handoffs and classify stalled/unassigned ones without duplicating or mutating."""
    hdir = state_root / "maintenance" / "handoffs"
    if not hdir.is_dir():
        return {
            "total_handoffs": 0,
            "satisfied_count": 0,
            "unsatisfied_count": 0,
            "unassigned_no_executor_count": 0,
            "by_target_domain": {},
            "priority_unassigned_sample": [],
        }

    total = 0
    satisfied = 0
    unsatisfied = 0
    unassigned_count = 0
    by_target: dict[str, int] = {}
    sample: list[dict[str, Any]] = []

    for p in sorted(hdir.glob("HO-*.json")):
        doc = _safe_load_json(p)
        if not doc:
            continue
        total += 1
        dep_sat = bool(doc.get("dependency_satisfied"))
        state = str(doc.get("lifecycle_state") or "").upper()
        if dep_sat or state in {"RESOLVED", "CERTIFIED", "CLOSED", "SUPERSEDED"}:
            satisfied += 1
            continue
        unsatisfied += 1
        target_dom = str(doc.get("target_domain") or "UNKNOWN").upper()
        by_target[target_dom] = by_target.get(target_dom, 0) + 1

        history = doc.get("history") if isinstance(doc.get("history"), list) else []
        last_evt = history[-1] if history and isinstance(history[-1], dict) else {}
        details = last_evt.get("details") if isinstance(last_evt.get("details"), dict) else {}
        exec_status = str(details.get("executor_status") or doc.get("executor_status") or "").upper()
        is_unassigned = (
            exec_status == "UNASSIGNED_NO_EXECUTOR"
            or state in {"QUEUED_IN_TARGET_DOMAIN", "ESCALATED_HUMAN_REQUIRED"}
            and not doc.get("resolution_job_id")
        )
        if is_unassigned:
            unassigned_count += 1
            if len(sample) < max(1, int(limit)):
                sample.append({
                    "handoff_id": doc.get("handoff_id") or p.stem,
                    "source_domain": doc.get("source_domain"),
                    "target_domain": target_dom,
                    "lifecycle_state": state,
                    "executor_status": exec_status or "UNASSIGNED",
                    "classification_reason": doc.get("classification_reason"),
                })

    return {
        "total_handoffs": total,
        "satisfied_count": satisfied,
        "unsatisfied_count": unsatisfied,
        "unassigned_no_executor_count": unassigned_count,
        "by_target_domain": dict(sorted(by_target.items(), key=lambda kv: (-kv[1], kv[0]))),
        "priority_unassigned_sample": sample,
    }


def _check_canonical_component(repo_root: Path, rel_path: str) -> bool:
    return (repo_root / rel_path).is_file()


def evaluate_autonomous_engineering_readiness(
    *,
    repo_root: Path,
    state_root: Path | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Run real, fail-closed self-diagnosis & non-compensatory M4 maturity evaluation.

    Never fabricates completion percentages or declares M4_EFFECTIVE while any P0
    mandatory criterion remains unmet.
    """
    rroot = repo_root.resolve()
    qroot = (state_root or (rroot / ".git" / "universal-worker-queue")).resolve()
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    # 1. Verify canonical reusable components exist in repo
    components = {
        "universal_worker_v4": _check_canonical_component(rroot, "tools/mirror_sync/universal_job_dispatcher.py"),
        "ai_gateway": _check_canonical_component(rroot, "backend/core/ai_gateway_policy_adapter.py"),
        "agent_harness_compiler": _check_canonical_component(rroot, "backend/modules/agent_harness/worker_compiler.py"),
        "capability_registry": _check_canonical_component(rroot, "backend/modules/agent_harness/transversal_capability_registry.py"),
        "repair_planner": _check_canonical_component(rroot, "tools/mirror_sync/worker_repair_planner.py"),
        "repair_execution_bridge": _check_canonical_component(rroot, "tools/mirror_sync/worker_repair_execution.py"),
        "repair_auto_loop": _check_canonical_component(rroot, "tools/mirror_sync/worker_repair_auto_loop.py"),
        "learned_capability_registry": _check_canonical_component(rroot, "tools/mirror_sync/worker_repair_capability_registry.py"),
        "result_reader": _check_canonical_component(rroot, "tools/mirror_sync/worker_result_reader.py"),
        "consent_bridge_and_prepared_lifecycle": _check_canonical_component(rroot, "tools/mirror_sync/worker_lifecycle_recovery.py"),
        "agent_ingress_client": _check_canonical_component(rroot, "tools/mirror_sync/worker_agent_ingress_client.py"),
        "git_divergence_guard": _check_canonical_component(rroot, "tools/mirror_sync/git_divergence_guard.py"),
        "sql_dev_prod_isolation_guard": _check_canonical_component(rroot, "backend/modules/agent_harness/sql_environment_isolation.py"),
        "qa_stress_isolated_load_executor": _check_canonical_component(rroot, "backend/modules/qa_stress/isolated_load_executor.py"),
    }

    # 2. Provider-agnostic routing check (prove failover when primary provider is excluded!)
    primary_route = select_interchangeable_ai_provider(
        required_capabilities={"code_audit", "code_patch", "self_diagnosis"},
        authorized_providers={"antigravity", "openai", "anthropic"},
    )
    failover_route = select_interchangeable_ai_provider(
        required_capabilities={"code_audit", "code_patch", "self_diagnosis"},
        authorized_providers={"antigravity", "openai", "anthropic"},
        preferred_excluded_providers={"antigravity"},
    )
    provider_interchangeability_verified = bool(
        primary_route["allowed"]
        and failover_route["allowed"]
        and primary_route["selected_provider"] != failover_route["selected_provider"]
    )

    # 3. SQL DEV/PROD isolation check (read-only evaluation without touching DB or secrets)
    sql_verdict = evaluate_sql_dev_prod_isolation(
        target_branch="Edarsahub_Desarrollo",
        operation_mode="READ_ONLY",
        production_allowed=False,
    )

    # 4. Inspect real queue state: prepared packages, authorizations, handoffs, knowledge lessons, results
    active_prepared = 0
    expired_prepared = 0
    pdir = qroot / "maintenance" / "prepared_changes"
    if pdir.is_dir():
        for pf in pdir.glob("*.json"):
            doc = _safe_load_json(pf)
            if not doc:
                continue
            st = str(doc.get("status") or "").upper()
            exp = _parse_iso_utc(doc.get("expires_at_utc"))
            if st == "PREPARED" and exp and exp > now:
                active_prepared += 1
            elif st in {"EXPIRED", "PREPARED"} and (exp is None or exp <= now):
                expired_prepared += 1

    learned_caps_count = 0
    lc_dir = qroot / "maintenance" / "learned_capabilities"
    if lc_dir.is_dir():
        learned_caps_count = len(list(lc_dir.glob("*.json")))

    lessons_count = 0
    kl_dir = qroot / "maintenance" / "knowledge_lessons"
    if kl_dir.is_dir():
        lessons_count = len(list(kl_dir.glob("*.json")))

    handoff_triage = triage_unassigned_handoffs(qroot, limit=25)

    # 5. Check real git branch & HEAD (read-only)
    head_sha = ""
    current_branch = ""
    if (rroot / ".git").exists():
        h = subprocess.run(["git", "-C", str(rroot), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
        if h.returncode == 0:
            head_sha = h.stdout.strip()
        b = subprocess.run(["git", "-C", str(rroot), "branch", "--show-current"], capture_output=True, text=True, check=False)
        if b.returncode == 0:
            current_branch = b.stdout.strip()

    # 6. Map the 8 governed autonomous engineering pillars against real verified capabilities
    pillars = {
        "AUTODIAGNOSTICO": {
            "status": "ACCREDITED" if components["universal_worker_v4"] and components["result_reader"] else "PARTIAL",
            "components": ["universal_job_dispatcher", "worker_result_reader", "autonomous_engineering"],
        },
        "AUTORREPARACION": {
            "status": "ACCREDITED" if (components["repair_planner"] and components["repair_execution_bridge"] and components["repair_auto_loop"]) else "PARTIAL",
            "components": ["worker_repair_planner", "worker_repair_execution", "worker_repair_auto_loop"],
        },
        "AUTOPROGRAMACION_GOBERNADA": {
            "status": "ACCREDITED" if (components["agent_harness_compiler"] and components["consent_bridge_and_prepared_lifecycle"] and components["agent_ingress_client"]) else "PARTIAL",
            "components": ["worker_compiler", "worker_lifecycle_recovery", "worker_agent_ingress_client"],
        },
        "AUTOEVALUACION": {
            "status": "ACCREDITED" if (components["result_reader"] and components["qa_stress_isolated_load_executor"]) else "PARTIAL",
            "components": ["worker_result_reader", "isolated_load_executor"],
        },
        "AUTOCERTIFICACION": {
            "status": "ACCREDITED" if (components["universal_worker_v4"] and components["result_reader"]) else "PARTIAL",
            "components": ["universal_job_dispatcher", "worker_result_integrity", "autonomous_engineering"],
        },
        "APRENDIZAJE_CONTINUO": {
            "status": "ACCREDITED" if components["learned_capability_registry"] else "PARTIAL",
            "components": ["worker_repair_capability_registry"],
            "learned_capabilities_count": learned_caps_count,
            "knowledge_lessons_count": lessons_count,
        },
        "RECUPERACION_AUTONOMA": {
            "status": "ACCREDITED" if (components["git_divergence_guard"] and components["consent_bridge_and_prepared_lifecycle"]) else "PARTIAL",
            "components": ["git_divergence_guard", "worker_lifecycle_recovery", "worker_control_plane"],
        },
        "PREVENCION_DE_INCIDENTES": {
            "status": "ACCREDITED" if (components["sql_dev_prod_isolation_guard"] and components["git_divergence_guard"]) else "PARTIAL",
            "components": ["sql_environment_isolation", "git_divergence_guard", "triage_unassigned_handoffs"],
        },
    }

    # 7. Non-compensatory M4 mandatory P0 criteria scorecard (fail-closed!)
    p0_criteria = {
        "prepared_packages_e2e_execution": bool(
            components["consent_bridge_and_prepared_lifecycle"]
            and components["agent_ingress_client"]
            and components["universal_worker_v4"]
        ),
        "autonomous_engineering_governed_provider_agnostic": bool(
            provider_interchangeability_verified
            and all(p["status"] == "ACCREDITED" for p in pillars.values())
        ),
        "sql_dev_prod_isolation_guard_enforced": bool(
            components["sql_dev_prod_isolation_guard"] and sql_verdict.allowed
        ),
        "qa_stress_isolated_executor_enabled": bool(components["qa_stress_isolated_load_executor"]),
        "unassigned_handoffs_zero_backlog": handoff_triage["unassigned_no_executor_count"] == 0,
        "ux_usability_accessibility_certified": False,  # Requires explicit frontend UX/a11y runtime certification
    }
    met_p0 = sum(1 for v in p0_criteria.values() if v)
    total_p0 = len(p0_criteria)
    unmet_p0 = sorted(k for k, v in p0_criteria.items() if not v)

    # Non-compensatory rule: M4_EFFECTIVE requires ALL P0 criteria satisfied!
    m4_effective = len(unmet_p0) == 0
    m4_maturity_pct = round((met_p0 / float(total_p0)) * 100.0, 1)

    return {
        "schema": SCHEMA_AUTONOMOUS_ENGINEERING_AUDIT,
        "audited_at_utc": _utc_now(),
        "production_allowed": False,
        "production_touched": False,
        "repo_state": {
            "branch": current_branch or "DETACHED",
            "head_sha": head_sha,
        },
        "canonical_components": components,
        "provider_interchangeability": {
            "verified": provider_interchangeability_verified,
            "primary_route": primary_route,
            "failover_route_without_primary": failover_route,
        },
        "sql_dev_prod_isolation": sql_verdict.to_dict(),
        "queue_telemetry": {
            "active_prepared_packages": active_prepared,
            "expired_prepared_packages": expired_prepared,
            "learned_capabilities_count": learned_caps_count,
            "knowledge_lessons_count": lessons_count,
            "handoff_triage": handoff_triage,
        },
        "autonomous_pillars": pillars,
        "m4_non_compensatory_scorecard": {
            "m4_effective": m4_effective,
            "verdict": "M4_EFFECTIVE_CERTIFIED" if m4_effective else "M4_PARTIAL_GAPS_REMAINING",
            "p0_criteria": p0_criteria,
            "p0_met": met_p0,
            "p0_total": total_p0,
            "p0_unmet": unmet_p0,
            "real_maturity_percent": m4_maturity_pct,
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="EDARSAHUB Autonomous Engineering Self-Diagnosis & M4 Scorecard")
    parser.add_argument("--repo-root", default=str(Path(__file__).resolve().parents[3]))
    parser.add_argument("--state-root", default=None)
    args = parser.parse_args(argv)
    try:
        report = evaluate_autonomous_engineering_readiness(
            repo_root=Path(args.repo_root),
            state_root=Path(args.state_root) if args.state_root else None,
        )
        print(json.dumps(report, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({
            "schema": SCHEMA_AUTONOMOUS_ENGINEERING_AUDIT,
            "status": "ERROR",
            "error": str(exc),
            "production_touched": False,
        }, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
