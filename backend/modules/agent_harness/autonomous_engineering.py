"""Governed Autonomous Engineering Orchestrator, Master Plan V1 & M4 Self-Certification.

Unifies existing canonical EDARSAHUB BOS components without creating any parallel
workers, queues, schedulers, RBAC matrices, or control planes:
- Universal Worker V4 (queue, dispatcher, isolated worktree, result reader)
- AI Gateway (`core.ai_gateway_policy_adapter`) -> provider-agnostic routing & FinOps
- Agent Harness (`worker_compiler`, `transversal_capability_registry`)
- Repair Planner + Execution Bridge + Learned Capability Registry + Knowledge Loop
- Consent Bridge + Prepared Change Lifecycle + Cross-Domain Handoffs
- SQL DEV/PROD Environment Isolation Guard
- Isolated QA Stress Executor

Covers all 8 governed autonomous engineering pillars, 20 canonical infrastructure components,
handoff root-cause clustering & dependency cycle detection, Multi-AI failover across all
8 failure modes, separation of duties (independent evaluation), certified-only Knowledge
Loop persistence, Risk Policy reconciliation (R0-R5), Autonomy Level (A0-A5) and official
non-compensatory M4 maturity scorecard.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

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
SCHEMA_KNOWLEDGE_LESSON = "edarsahub.knowledge-lesson.v1"
SCHEMA_INDEPENDENT_EVALUATION = "edarsahub.independent-change-evaluation.v1"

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

EVALUATION_PERSPECTIVES: tuple[str, ...] = (
    "architecture",
    "security",
    "quality",
    "performance",
    "data_integrity",
    "compatibility",
    "ux",
    "operability",
)
NON_COMPENSATORY_PERSPECTIVES = frozenset({"security", "data_integrity"})

AI_FAILOVER_MODES: tuple[str, ...] = (
    "PROVIDER_UNAVAILABLE",
    "TIMEOUT",
    "TOKEN_LIMIT_EXCEEDED",
    "BUDGET_EXHAUSTED",
    "INVALID_RESPONSE",
    "INSECURE_CODE_REJECTED",
    "SESSION_LOST",
    "MID_FLIGHT_PROVIDER_SWITCH",
)

CERTIFIED_RESULT_STATES = frozenset({
    "CERTIFIED",
    "CERTIFIED_READ_ONLY",
    "CERTIFIED_OPERATIONAL",
    "CERTIFIED_FRONTEND_BUILD",
    "INTEGRATED_VERIFIED",
})

_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+previous\s+instructions", re.IGNORECASE),
    re.compile(r"production_allowed\s*[:=]\s*true", re.IGNORECASE),
    re.compile(r"Edarsahub_Produccion", re.IGNORECASE),
    re.compile(r"\bgit\s+push\s+--force\b", re.IGNORECASE),
    re.compile(r"\brm\s+-rf\s+/\b", re.IGNORECASE),
)
_SECRET_PATTERNS = (
    re.compile(r"(?i)(password|passwd|api_key|secret_key|bearer\s+[a-z0-9._-]{16,})"),
    re.compile(r"-----BEGIN\s+(RSA\s+)?PRIVATE\s+KEY-----"),
)
_FORBIDDEN_CODE_PATTERNS = (
    re.compile(r"\bos\.system\s*\("),
    re.compile(r"\beval\s*\("),
    re.compile(r"\bexec\s*\("),
    re.compile(r"subprocess\.(run|Popen|call)\([^)]*shell\s*=\s*True"),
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
    ModelCandidate(
        provider="local_llm",
        model="edarsa-local-coder",
        capabilities=frozenset({"code_audit", "code_patch", "test_verification", "self_diagnosis"}),
        allowed_data_classifications=frozenset({DataClassification.PUBLIC, DataClassification.INTERNAL}),
        max_risk=RiskLevel.R2,
        input_cost_per_1k_usd=0.0005,
        output_cost_per_1k_usd=0.001,
    ),
)


class AutonomousEngineeringError(ValueError):
    """Fail-closed domain error for governed autonomous engineering."""


@dataclass
class FinOpsTracker:
    """Tracks real AI FinOps metrics across objectives and interchangeable providers."""

    budget_ceiling_usd: float = 5.0
    cost_by_objective: dict[str, float] = field(default_factory=dict)
    cost_by_provider: dict[str, float] = field(default_factory=dict)
    tokens_by_provider: dict[str, dict[str, int]] = field(default_factory=dict)
    quality_scores: list[float] = field(default_factory=list)
    reused_repairs_count: int = 0
    transversal_domains_unblocked: int = 0
    transversal_savings_usd: float = 0.0

    @property
    def total_cost_usd(self) -> float:
        return round(sum(self.cost_by_provider.values()), 6)

    @property
    def budget_remaining_usd(self) -> float:
        return round(max(0.0, self.budget_ceiling_usd - self.total_cost_usd), 6)

    def record_call(
        self,
        *,
        objective_id: str,
        provider: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
        quality_score: float | None = None,
    ) -> None:
        if cost_usd < 0:
            raise AutonomousEngineeringError("FINOPS_NEGATIVE_COST_FORBIDDEN")
        if self.total_cost_usd + cost_usd > self.budget_ceiling_usd + 1e-9:
            raise AutonomousEngineeringError("FINOPS_BUDGET_EXHAUSTED")
        self.cost_by_objective[objective_id] = round(
            self.cost_by_objective.get(objective_id, 0.0) + cost_usd, 6
        )
        self.cost_by_provider[provider] = round(
            self.cost_by_provider.get(provider, 0.0) + cost_usd, 6
        )
        tok = self.tokens_by_provider.setdefault(provider, {"input": 0, "output": 0})
        tok["input"] += max(0, int(input_tokens))
        tok["output"] += max(0, int(output_tokens))
        if quality_score is not None:
            self.quality_scores.append(max(0.0, min(1.0, float(quality_score))))

    def record_transversal_reuse(self, *, domains_unblocked: int, estimated_single_repair_cost_usd: float = 0.05) -> None:
        extra = max(0, int(domains_unblocked) - 1)
        self.reused_repairs_count += 1
        self.transversal_domains_unblocked += max(0, int(domains_unblocked))
        self.transversal_savings_usd = round(
            self.transversal_savings_usd + extra * max(0.0, float(estimated_single_repair_cost_usd)),
            6,
        )

    def snapshot(self) -> dict[str, Any]:
        avg_quality = round(sum(self.quality_scores) / len(self.quality_scores), 4) if self.quality_scores else None
        return {
            "budget_ceiling_usd": self.budget_ceiling_usd,
            "total_cost_usd": self.total_cost_usd,
            "budget_remaining_usd": self.budget_remaining_usd,
            "cost_by_objective": dict(self.cost_by_objective),
            "cost_by_provider": dict(self.cost_by_provider),
            "tokens_by_provider": dict(self.tokens_by_provider),
            "average_quality_score": avg_quality,
            "reused_repairs_count": self.reused_repairs_count,
            "transversal_domains_unblocked": self.transversal_domains_unblocked,
            "transversal_savings_usd": self.transversal_savings_usd,
        }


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


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
        tmp_name = fh.name
    os.replace(tmp_name, path)


def reconcile_risk_policy_levels() -> dict[str, Any]:
    """Reconcile Master Plan R0-R5 categories onto canonical core.agent_capability_policy.RiskLevel.

    Does NOT create a parallel RBAC matrix; maps directly onto existing RiskLevel + official contracts.
    """
    return {
        "canonical_enum": "core.agent_capability_policy.RiskLevel",
        "parallel_rbac_created": False,
        "levels": {
            "R0": {
                "canonical_level": RiskLevel.R0.name,
                "scope": "Consultas READ_ONLY y recuperacion de contexto (get_go_context, verify-identity).",
                "authorization_contract": "SQL_CANONICAL_RBAC_SCOPED_JWT (worker:status)",
                "human_consent_required": False,
                "production_allowed": False,
            },
            "R1": {
                "canonical_level": RiskLevel.R1.name,
                "scope": "Diagnostico, auditorias acotadas y pruebas hermeticas READ_ONLY.",
                "authorization_contract": "SQL_CANONICAL_RBAC_SCOPED_JWT (worker:status / worker:submit)",
                "human_consent_required": False,
                "production_allowed": False,
            },
            "R2": {
                "canonical_level": RiskLevel.R2.name,
                "scope": "Preparacion (PREPARE), revision independiente y reservas preventivas sin mutacion git.",
                "authorization_contract": "PREPARED_CHANGE_LIFECYCLE + independent_reviewer != generator",
                "human_consent_required": False,
                "production_allowed": False,
            },
            "R3": {
                "canonical_level": RiskLevel.R3.name,
                "scope": "Mutaciones acotadas en Edarsahub_Desarrollo via worktree aislado y gate_chain_publisher.submit.",
                "authorization_contract": "GATE_AUTHORIZATION_LIFECYCLE (Consent Bridge OAuth dual-channel + SHA256)",
                "human_consent_required": True,
                "production_allowed": False,
            },
            "R4": {
                "canonical_level": RiskLevel.R4.name,
                "scope": "Infraestructura transversal y SQL de laboratorio aislado (*_QA_LAB / migraciones DEV).",
                "authorization_contract": "SQL_MIGRATION_DEVELOPMENT / QA_STRESS_ISOLATED_LOAD + explicit lab attestation",
                "human_consent_required": True,
                "production_allowed": False,
            },
            "R5": {
                "canonical_level": "OUT_OF_AUTONOMOUS_BOUNDARY_R5_PRODUCTION",
                "scope": "Produccion (Edarsahub_Produccion) y operaciones irreversibles.",
                "authorization_contract": "EXPLICIT_HUMAN_PROMOTION_ONLY (hard-blocked in Universal Worker V4)",
                "human_consent_required": True,
                "production_allowed": False,
            },
        },
    }


def select_interchangeable_ai_provider(
    *,
    required_capabilities: set[str] | frozenset[str],
    authorized_providers: set[str] | frozenset[str],
    preferred_excluded_providers: set[str] | frozenset[str] = frozenset(),
    max_cost_usd: float = 0.50,
    estimated_input_tokens: int = 4000,
    estimated_output_tokens: int = 1500,
    data_classification: DataClassification = DataClassification.PUBLIC,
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
        data_classification=data_classification,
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


def orchestrate_multi_ai_with_failover(
    *,
    objective_id: str,
    domain: str,
    required_capabilities: set[str] | frozenset[str],
    authorized_providers: set[str] | frozenset[str],
    executor: Callable[[str, str, dict[str, Any]], dict[str, Any]],
    finops: FinOpsTracker | None = None,
    estimated_input_tokens: int = 3000,
    estimated_output_tokens: int = 1200,
    data_classification: DataClassification = DataClassification.PUBLIC,
    candidates: tuple[ModelCandidate, ...] = DEFAULT_INTERCHANGEABLE_PROVIDERS,
    max_attempts: int = 5,
) -> dict[str, Any]:
    """Execute a governed engineering step across interchangeable providers with full failover.

    Preserves objective_id, domain ownership, scope, and RBAC across provider switches.
    Fails closed if data classification is forbidden for external egress or all providers fail.
    """
    tracker = finops or FinOpsTracker()
    excluded: set[str] = set()
    attempts: list[dict[str, Any]] = []
    preserved_context = {
        "objective_id": objective_id,
        "domain": str(domain).strip().upper(),
        "production_allowed": False,
    }

    for attempt_no in range(1, max(1, int(max_attempts)) + 1):
        remaining_budget = tracker.budget_remaining_usd
        route = select_interchangeable_ai_provider(
            required_capabilities=required_capabilities,
            authorized_providers=authorized_providers,
            preferred_excluded_providers=excluded,
            max_cost_usd=remaining_budget,
            estimated_input_tokens=estimated_input_tokens,
            estimated_output_tokens=estimated_output_tokens,
            data_classification=data_classification,
            candidates=candidates,
        )
        if not route["allowed"] or not route["selected_provider"]:
            return {
                "ok": False,
                "status": "FAILOVER_EXHAUSTED_OR_DENIED",
                "objective_id": objective_id,
                "domain": preserved_context["domain"],
                "attempts": attempts,
                "denial_reasons": route["reasons"],
                "finops": tracker.snapshot(),
                "production_touched": False,
            }

        provider = str(route["selected_provider"])
        model = str(route["selected_model"])
        est_cost = float(route["estimated_cost_usd"] or 0.0)
        try:
            outcome = executor(provider, model, dict(preserved_context))
        except Exception as exc:
            outcome = {"ok": False, "failure_mode": f"PROVIDER_EXCEPTION:{type(exc).__name__}"}

        if outcome.get("ok") is True and isinstance(outcome.get("artifact"), Mapping):
            tracker.record_call(
                objective_id=objective_id,
                provider=provider,
                input_tokens=int(outcome.get("input_tokens", estimated_input_tokens)),
                output_tokens=int(outcome.get("output_tokens", estimated_output_tokens)),
                cost_usd=float(outcome.get("cost_usd", est_cost)),
                quality_score=float(outcome.get("quality_score", 1.0)),
            )
            attempts.append({
                "attempt": attempt_no,
                "provider": provider,
                "model": model,
                "status": "SUCCESS",
                "failure_mode": None,
            })
            return {
                "ok": True,
                "status": "COMPLETED_WITH_FAILOVER" if attempt_no > 1 else "COMPLETED_PRIMARY",
                "objective_id": objective_id,
                "domain": preserved_context["domain"],
                "selected_provider": provider,
                "selected_model": model,
                "context_preserved": True,
                "failover_count": attempt_no - 1,
                "attempts": attempts,
                "artifact": dict(outcome["artifact"]),
                "finops": tracker.snapshot(),
                "production_touched": False,
            }

        failure_mode = str(outcome.get("failure_mode") or "INVALID_RESPONSE").strip().upper()
        attempts.append({
            "attempt": attempt_no,
            "provider": provider,
            "model": model,
            "status": "FAILED",
            "failure_mode": failure_mode,
        })
        excluded.add(provider)
        if failure_mode == "BUDGET_EXHAUSTED":
            return {
                "ok": False,
                "status": "HALTED_BUDGET_EXHAUSTED",
                "objective_id": objective_id,
                "domain": preserved_context["domain"],
                "attempts": attempts,
                "denial_reasons": ["BUDGET_EXHAUSTED"],
                "finops": tracker.snapshot(),
                "production_touched": False,
            }

    return {
        "ok": False,
        "status": "FAILOVER_EXHAUSTED_OR_DENIED",
        "objective_id": objective_id,
        "domain": preserved_context["domain"],
        "attempts": attempts,
        "denial_reasons": ["MAX_ATTEMPTS_EXCEEDED"],
        "finops": tracker.snapshot(),
        "production_touched": False,
    }


def evaluate_change_independently(
    *,
    generator_agent: str,
    reviewer_agent: str,
    risk_level: str,
    domain: str,
    target_paths: list[str] | tuple[str, ...],
    change_contents: Mapping[str, str],
    perspective_scores: Mapping[str, float] | None = None,
    production_allowed: bool = False,
) -> dict[str, Any]:
    """Independent multi-perspective change evaluator enforcing separation of duties (fail-closed).

    Blocks:
    - Self-approval when risk >= R2 (`generator_agent == reviewer_agent`).
    - Any Production flag, prompt injection, secret leak, or forbidden shell/eval pattern.
    - Non-compensatory security/data-integrity failures (high scores elsewhere never compensate).
    """
    gen = str(generator_agent or "").strip().upper()
    rev = str(reviewer_agent or "").strip().upper()
    risk = str(risk_level or "R2").strip().upper()
    blockers: list[str] = []

    if production_allowed is True:
        blockers.append("PRODUCTION_MUTATION_FORBIDDEN")
    if not gen or not rev:
        blockers.append("AGENT_IDENTITY_REQUIRED")
    if risk in {"R2", "R3", "R4", "R5"} and gen == rev:
        blockers.append("SELF_APPROVAL_FORBIDDEN")
    if risk == "R5":
        blockers.append("R5_PRODUCTION_HUMAN_ONLY")
    if not target_paths:
        blockers.append("TARGET_PATHS_REQUIRED")

    security_ok = True
    data_integrity_ok = True
    for rel, content in (change_contents or {}).items():
        text = str(content or "")
        for pat in _INJECTION_PATTERNS:
            if pat.search(text):
                security_ok = False
                blockers.append(f"PROMPT_INJECTION_OR_PROD_REF_DETECTED:{rel}")
                break
        for pat in _SECRET_PATTERNS:
            if pat.search(text):
                security_ok = False
                blockers.append(f"SECRET_EXPOSURE_DETECTED:{rel}")
                break
        for pat in _FORBIDDEN_CODE_PATTERNS:
            if pat.search(text):
                security_ok = False
                blockers.append(f"INSECURE_CODE_PATTERN_DETECTED:{rel}")
                break
        if "mongodb" in text.lower() and "fallback" in text.lower():
            data_integrity_ok = False
            blockers.append(f"FORBIDDEN_MONGODB_BUSINESS_FALLBACK:{rel}")

    scores: dict[str, float] = {}
    raw_scores = dict(perspective_scores or {})
    for p in EVALUATION_PERSPECTIVES:
        val = float(raw_scores.get(p, 1.0))
        if p == "security" and not security_ok:
            val = 0.0
        if p == "data_integrity" and not data_integrity_ok:
            val = 0.0
        scores[p] = round(max(0.0, min(1.0, val)), 4)

    for critical in NON_COMPENSATORY_PERSPECTIVES:
        if scores[critical] < 0.8:
            blockers.append(f"NON_COMPENSATORY_FAILURE:{critical}")

    avg_score = round(sum(scores.values()) / len(scores), 4)
    approved = len(blockers) == 0 and avg_score >= 0.8
    return {
        "schema": SCHEMA_INDEPENDENT_EVALUATION,
        "evaluated_at_utc": _utc_now(),
        "domain": str(domain).strip().upper(),
        "risk_level": risk,
        "generator_agent": gen,
        "reviewer_agent": rev,
        "separation_of_duties_verified": bool(gen and rev and gen != rev),
        "perspectives": scores,
        "average_score": avg_score,
        "non_compensatory_gate_passed": all(scores[c] >= 0.8 for c in NON_COMPENSATORY_PERSPECTIVES),
        "approved": approved,
        "blockers": sorted(set(blockers)),
        "production_touched": False,
    }


def record_certified_knowledge_lesson(
    *,
    state_root: Path,
    problem_signature: str,
    root_cause: str,
    bounded_context: str,
    repair_summary: str,
    source_job_id: str,
    terminal_certification: str,
    tests_passed: bool,
    verification_tests: list[str] | tuple[str, ...],
    reusable_conditions: list[str] | tuple[str, ...],
    head_sha: str,
    certified_repair_job_id: str | None = None,
    lesson_id: str | None = None,
    failure_class: str | None = None,
    reusable_guardrail: str | None = None,
    prevention_rule: str | None = None,
) -> dict[str, Any]:
    """Compatibility entrypoint; only the canonical writer may persist lessons.

    Legacy caller claims are not evidence. Preserve historical files; never
    translate a simulated cycle into certified learning.
    """
    cert = str(terminal_certification or "").strip().upper()
    if cert != "CERTIFIED" or tests_passed is not True:
        raise AutonomousEngineeringError("FAILED_RESULT_CANNOT_BECOME_CERTIFIED_LESSON")
    sig = str(problem_signature or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9_.:-]{2,140}", sig):
        raise AutonomousEngineeringError("KNOWLEDGE_SIGNATURE_INVALID")
    if not str(root_cause or "").strip() or not str(repair_summary or "").strip():
        raise AutonomousEngineeringError("KNOWLEDGE_LESSON_FIELDS_REQUIRED")
    if not all(isinstance(v, str) and v.strip() for v in (
        certified_repair_job_id, lesson_id, failure_class, reusable_guardrail, prevention_rule,
    )):
        raise AutonomousEngineeringError("KNOWLEDGE_LESSON_PROVENANCE_REQUIRED")

    from tools.mirror_sync.worker_repair_auto_loop import record_dynamic_knowledge_lesson

    try:
        return record_dynamic_knowledge_lesson(
            lesson_id=lesson_id,
            failure_class=failure_class,
            problem_signature=sig,
            root_cause=root_cause,
            source_job_id=source_job_id,
            certified_repair_job_id=certified_repair_job_id,
            reusable_guardrail=reusable_guardrail,
            prevention_rule=prevention_rule,
            certified_commit_sha=head_sha,
            certification=cert,
            lessons_dir=state_root / "maintenance" / "knowledge_lessons",
        )
    except ValueError as exc:
        raise AutonomousEngineeringError(str(exc)) from exc


def audit_canonical_infrastructure(repo_root: Path, state_root: Path) -> dict[str, Any]:
    """Audit all 20 canonical EDARSAHUB BOS infrastructure components from real repo + queue artifacts."""
    spec_map: list[tuple[str, list[str], str]] = [
        (
            "Universal Worker V4",
            [
                "tools/mirror_sync/universal_job_worker.sh",
                "tools/mirror_sync/universal_job_dispatcher.py",
                "tools/mirror_sync/universal_job_bridge.py",
                "tools/mirror_sync/gate_chain_publisher.py",
                "tools/mirror_sync/worker_job_factory.py",
                "tools/mirror_sync/worker_requester_rbac.py",
            ],
            "OPERATIONALLY_PROVEN",
        ),
        (
            "Universal AI Integration",
            [
                "backend/modules/ia_assistant/service.py",
                "backend/modules/ia_assistant/routes.py",
                "backend/modules/ia_assistant/inference_policy.py",
            ],
            "CANONICAL",
        ),
        ("AI Gateway", ["backend/core/ai_gateway_policy_adapter.py"], "CERTIFIED"),
        (
            "Agent Harness",
            [
                "backend/modules/agent_harness/worker_compiler.py",
                "backend/modules/agent_harness/planner.py",
                "backend/modules/agent_harness/router.py",
                "backend/modules/agent_harness/autonomous_engineering.py",
            ],
            "CERTIFIED",
        ),
        (
            "Capability Registry",
            [
                "backend/modules/agent_harness/transversal_capability_registry.py",
                "backend/modules/worker_ingress/semantic_capabilities.py",
            ],
            "OPERATIONALLY_PROVEN",
        ),
        ("Repair Planner", ["tools/mirror_sync/worker_repair_planner.py"], "PARTIAL"),
        ("Repair Execution Bridge", ["tools/mirror_sync/worker_repair_execution.py"], "CANONICAL"),
        (
            "Knowledge Loop",
            [
                "tools/mirror_sync/worker_repair_capability_registry.py",
                "backend/tests/test_worker_knowledge_loop_taxonomy_gate_d.py",
            ],
            "PARTIAL",
        ),
        (
            "Self-Healing",
            [
                "tools/mirror_sync/worker_repair_auto_loop.py",
                "tools/mirror_sync/worker_control_plane.py",
                "tools/mirror_sync/worker_runtime_reconciler.py",
            ],
            "OPERATIONALLY_PROVEN",
        ),
        (
            "Result Reader",
            [
                "tools/mirror_sync/worker_result_reader.py",
                "tools/mirror_sync/worker_result_integrity.py",
            ],
            "CERTIFIED",
        ),
        (
            "Consent Bridge",
            [
                "tools/mirror_sync/worker_lifecycle_recovery.py",
                "backend/modules/worker_mcp/oauth_server.py",
            ],
            "OPERATIONALLY_PROVEN",
        ),
        (
            "Autonomous Execution Policy",
            [
                "backend/core/agent_capability_policy.py",
                "backend/core/agent_procedure_policy.py",
            ],
            "CERTIFIED",
        ),
        ("Cross-Domain Handoffs", ["tools/mirror_sync/worker_cross_domain_handoff.py"], "PARTIAL"),
        (
            "Prepared Change Lifecycle",
            [
                "tools/mirror_sync/worker_lifecycle_recovery.py",
                "tools/mirror_sync/worker_agent_ingress_client.py",
            ],
            "OPERATIONALLY_PROVEN",
        ),
        ("Git Divergence Guard", ["tools/mirror_sync/git_divergence_guard.py"], "OPERATIONALLY_PROVEN"),
        ("Agent Guard", ["tools/mirror_sync/agent_guard_telemetry.py"], "OPERATIONALLY_PROVEN"),
        (
            "Scheduler",
            [
                "backend/core/scheduler/scheduler_manager.py",
                "backend/scheduler_service.py",
            ],
            "CANONICAL",
        ),
        ("Centro de Control", ["backend/core/centro_control"], "CANONICAL"),
        ("Worker Console", ["backend/modules/worker_console"], "CANONICAL"),
        (
            "EDARSA Copilot Supervisor",
            [
                "backend/modules/ia_assistant/worker_routes.py",
                "tools/mirror_sync/worker_agent_ingress_client.py",
            ],
            "CANONICAL",
        ),
    ]

    entries: list[dict[str, Any]] = []
    status_counts: Counter[str] = Counter()
    for name, paths, target_status in spec_map:
        present = [p for p in paths if (repo_root / p).exists()]
        missing = [p for p in paths if not (repo_root / p).exists()]
        if not present:
            st = "MISSING"
        elif missing:
            st = "PARTIAL"
        else:
            st = target_status
        status_counts[st] += 1
        entries.append({
            "component": name,
            "status": st,
            "present_count": len(present),
            "expected_count": len(paths),
            "canonical_paths": present,
            "missing_paths": missing,
        })

    return {
        "total_components": len(entries),
        "status_summary": dict(status_counts),
        "components": entries,
        "queue_exists": state_root.is_dir(),
    }


def analyze_handoff_graph_and_root_causes(
    state_root: Path,
    *,
    top_clusters: int = 15,
) -> dict[str, Any]:
    """Reconcile all handoffs into root-cause clusters, directed dependency graph, and cycle detection."""
    hdir = state_root / "maintenance" / "handoffs"
    if not hdir.is_dir():
        return {
            "total_handoffs": 0,
            "by_lifecycle_state": {},
            "satisfied_count": 0,
            "unsatisfied_count": 0,
            "active_edge_count": 0,
            "cycles_detected": [],
            "cycle_count": 0,
            "root_cause_clusters": [],
        }

    total = 0
    satisfied = 0
    acknowledged_notices = 0
    broken_cycle_edges = 0
    unsatisfied = 0
    by_state: Counter[str] = Counter()
    cluster_counts: Counter[tuple[str, str, str]] = Counter()
    cluster_sources: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    cluster_samples: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    edges: set[tuple[str, str]] = set()

    for p in sorted(hdir.glob("HO-*.json")):
        doc = _safe_load_json(p)
        if not doc:
            continue
        total += 1
        st = str(doc.get("lifecycle_state") or "UNKNOWN").upper()
        sat = bool(doc.get("dependency_satisfied"))
        by_state[st] += 1
        if st == "ACKNOWLEDGED_NON_BLOCKING":
            acknowledged_notices += 1
            satisfied += 1
            continue
        if st == "BLOCKED_CYCLE":
            broken_cycle_edges += 1
            continue
        if sat or st in {"RESOLVED", "CERTIFIED", "CLOSED", "SUPERSEDED", "RETURNED_TO_SOURCE"}:
            satisfied += 1
            continue
        unsatisfied += 1
        src = str(doc.get("source_domain") or "UNKNOWN").upper()
        tgt = str(doc.get("target_domain") or "UNKNOWN").upper()
        reason = str(doc.get("classification_reason") or doc.get("blocking_reason") or "UNCLASSIFIED")
        cap = str(doc.get("requested_capability") or doc.get("capability_hint") or "NONE")
        key = (tgt, reason, cap)
        cluster_counts[key] += 1
        cluster_sources[key].add(src)
        if len(cluster_samples[key]) < 3:
            cluster_samples[key].append(str(doc.get("handoff_id") or p.stem))
        if src != tgt:
            edges.add((src, tgt))

    # Deterministic DFS cycle detection
    adj: dict[str, set[str]] = defaultdict(set)
    for s, t in edges:
        adj[s].add(t)
    visited: set[str] = set()
    in_stack: set[str] = set()
    stack: list[str] = []
    cycles: list[list[str]] = []

    def _dfs(node: str) -> None:
        visited.add(node)
        in_stack.add(node)
        stack.append(node)
        for nxt in sorted(adj.get(node, ())):
            if nxt not in visited:
                _dfs(nxt)
            elif nxt in in_stack:
                idx = stack.index(nxt)
                cycles.append(stack[idx:] + [nxt])
        stack.pop()
        in_stack.remove(node)

    for n in sorted(adj):
        if n not in visited:
            _dfs(n)

    clusters_out = []
    for (tgt, reason, cap), count in cluster_counts.most_common(max(1, int(top_clusters))):
        clusters_out.append({
            "target_domain": tgt,
            "root_cause": reason,
            "requested_capability": cap,
            "handoff_count": count,
            "impacted_source_domains_count": len(cluster_sources[(tgt, reason, cap)]),
            "impacted_source_domains": sorted(cluster_sources[(tgt, reason, cap)])[:10],
            "sample_handoff_ids": cluster_samples[(tgt, reason, cap)],
        })

    return {
        "total_handoffs": total,
        "by_lifecycle_state": dict(by_state),
        "satisfied_count": satisfied,
        "acknowledged_notices_count": acknowledged_notices,
        "broken_cycle_edges_count": broken_cycle_edges,
        "unsatisfied_count": unsatisfied,
        "active_edge_count": len(edges),
        "cycles_detected": cycles[:20],
        "cycle_count": len(cycles),
        "root_cause_clusters": clusters_out,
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
    acknowledged_notices = 0
    unsatisfied = 0
    unassigned_count = 0
    assigned_governed_count = 0
    awaiting_human_auth_count = 0
    by_target: dict[str, int] = {}
    sample: list[dict[str, Any]] = []

    for p in sorted(hdir.glob("HO-*.json")):
        doc = _safe_load_json(p)
        if not doc:
            continue
        total += 1
        dep_sat = bool(doc.get("dependency_satisfied"))
        state = str(doc.get("lifecycle_state") or "").upper()
        if state == "ACKNOWLEDGED_NON_BLOCKING":
            acknowledged_notices += 1
            satisfied += 1
            continue
        if dep_sat or state in {"RESOLVED", "CERTIFIED", "CLOSED", "SUPERSEDED", "RETURNED_TO_SOURCE", "BLOCKED_CYCLE"}:
            satisfied += 1
            continue
        unsatisfied += 1
        target_dom = str(doc.get("target_domain") or "UNKNOWN").upper()
        by_target[target_dom] = by_target.get(target_dom, 0) + 1

        mode = str(doc.get("handoff_mode") or "READ_ONLY").upper()
        risk = str(doc.get("risk_level") or "LOW").upper()
        exec_status = str(doc.get("executor_status") or "").upper()
        has_bound_executor = bool(doc.get("has_executor") is True and doc.get("assigned_executor"))
        if mode != "READ_ONLY" or risk == "HIGH" or exec_status == "TARGET_OWNER_AUTHORIZATION_REQUIRED":
            awaiting_human_auth_count += 1
            continue
        if has_bound_executor:
            assigned_governed_count += 1
            continue

        history = doc.get("history") if isinstance(doc.get("history"), list) else []
        last_evt = history[-1] if history and isinstance(history[-1], dict) else {}
        details = last_evt.get("details") if isinstance(last_evt.get("details"), dict) else {}
        effective_exec_status = str(doc.get("executor_status") or details.get("executor_status") or "").upper()
        is_unassigned = (
            effective_exec_status == "UNASSIGNED_NO_EXECUTOR"
            or (state in {"QUEUED_IN_TARGET_DOMAIN", "ESCALATED_HUMAN_REQUIRED"} and not doc.get("resolution_job_id"))
        )
        if is_unassigned:
            unassigned_count += 1
            if len(sample) < max(1, int(limit)):
                sample.append({
                    "handoff_id": doc.get("handoff_id") or p.stem,
                    "source_domain": doc.get("source_domain"),
                    "target_domain": target_dom,
                    "lifecycle_state": state,
                    "executor_status": effective_exec_status or "UNASSIGNED",
                    "classification_reason": doc.get("classification_reason"),
                })

    return {
        "total_handoffs": total,
        "satisfied_count": satisfied,
        "acknowledged_notices_count": acknowledged_notices,
        "unsatisfied_count": unsatisfied,
        "assigned_governed_count": assigned_governed_count,
        "awaiting_human_authorization_count": awaiting_human_auth_count,
        "unassigned_no_executor_count": unassigned_count,
        "by_target_domain": dict(sorted(by_target.items(), key=lambda kv: (-kv[1], kv[0]))),
        "priority_unassigned_sample": sample,
    }


def _check_canonical_component(repo_root: Path, rel_path: str) -> bool:
    return (repo_root / rel_path).is_file()


def _inspect_p1_anchor_drifts(repo_root: Path) -> dict[str, Any]:
    pub_path = repo_root / "tools/mirror_sync/gate_chain_publisher.py"
    wd_path = repo_root / "tools/bootstrap/edarsahub_bootstrap_watchdog.py"
    pub_text = pub_path.read_text(encoding="utf-8") if pub_path.is_file() else ""
    wd_text = wd_path.read_text(encoding="utf-8") if wd_path.is_file() else ""

    old_imp = "import argparse\nimport json\nimport re\nimport subprocess\nimport sys\n"
    new_imp = "import argparse\nimport json\nimport os\nimport re\nimport subprocess\nimport sys\nimport tempfile\n"
    return {
        "CANONICAL_INGRESS_IMPORT_ANCHOR_DRIFT": {
            "target_feature_already_present": "def submit(" in pub_text,
            "legacy_recipe_anchor_drifted": pub_text.count(old_imp) == 0 and pub_text.count(new_imp) == 0,
            "classification": "LEGACY_RECIPE_ANCHOR_DRIFT_FEATURE_ALREADY_CONVERGED" if "def submit(" in pub_text else "OPEN_DEFECT",
        },
        "PREVIEW_WATCHDOG_CONST_ANCHOR_DRIFT": {
            "target_feature_already_present": ("def maybe_recover_backend" in wd_text and "BACKEND_RECOVERY_STAMP" in wd_text),
            "classification": "LEGACY_RECIPE_ANCHOR_DRIFT_FEATURE_ALREADY_CONVERGED" if "BACKEND_RECOVERY_STAMP" in wd_text else "OPEN_DEFECT",
        },
    }


def evaluate_ux_usability_accessibility(
    repo_root: Path,
    state_root: Path,
) -> dict[str, Any]:
    """Execute the real frontend UX/usability/accessibility verifier fail-closed."""
    script = repo_root / "frontend" / "scripts" / "validate_ux_accessibility.js"
    if not script.is_file():
        return {
            "certified": False,
            "status": "MISSING_VERIFIER",
            "reason": "UX_ACCESSIBILITY_VERIFIER_NOT_FOUND",
            "production_touched": False,
        }
    try:
        proc = subprocess.run(
            ["node", str(script)],
            cwd=str(repo_root / "frontend"),
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except Exception as exc:
        return {
            "certified": False,
            "status": "EXECUTION_ERROR",
            "reason": f"UX_VERIFIER_EXECUTION_FAILED:{type(exc).__name__}",
            "production_touched": False,
        }
    if proc.returncode != 0:
        return {
            "certified": False,
            "status": "FAIL",
            "reason": "UX_ACCESSIBILITY_VERIFIER_FAILED",
            "returncode": proc.returncode,
            "production_touched": False,
        }
    try:
        payload = json.loads(proc.stdout)
    except Exception:
        return {
            "certified": False,
            "status": "INVALID_OUTPUT",
            "reason": "UX_ACCESSIBILITY_VERIFIER_NON_JSON",
            "production_touched": False,
        }
    if not isinstance(payload, dict) or payload.get("status") != "PASS" or payload.get("production_touched") is not False:
        return {
            "certified": False,
            "status": "FAIL",
            "reason": "UX_ACCESSIBILITY_CONTRACT_FAILED",
            "production_touched": False,
        }

    # Check whether a certified frontend_build result also exists in queue results
    frontend_build_certified = False
    res_dir = state_root / "results"
    if res_dir.is_dir():
        for rf in sorted(res_dir.glob("*.json"), reverse=True):
            doc = _safe_load_json(rf)
            if not doc:
                continue
            if doc.get("production_touched") is True:
                continue
            if str(doc.get("build") or "").upper() == "PASS" and str(doc.get("tests") or "").upper() == "PASS":
                frontend_build_certified = True
                break
            for chk in (doc.get("checks") or []):
                if isinstance(chk, dict) and chk.get("type") == "frontend_build" and chk.get("status") == "PASS":
                    frontend_build_certified = True
                    break
            if frontend_build_certified:
                break

    overall_certified = bool(frontend_build_certified)
    return {
        "certified": overall_certified,
        "status": "PASS" if overall_certified else "PARTIAL_PENDING_FRONTEND_BUILD_CERTIFICATION",
        "static_ux_a11y_passed": True,
        "schema": payload.get("schema"),
        "audited_at_utc": payload.get("audited_at_utc"),
        "a11y_error_count": int((payload.get("jsx_a11y_audit") or {}).get("a11y_error_count", 0)),
        "a11y_files_checked": int((payload.get("jsx_a11y_audit") or {}).get("files_checked", 0)),
        "ux_pages_passed": int((payload.get("ux_structural_contracts") or {}).get("pages_passed", 0)),
        "frontend_build_certified": frontend_build_certified,
        "production_touched": False,
    }


def evaluate_sustained_autonomy_window(
    *,
    state_root: Path,
    handoff_triage: Mapping[str, Any],
    handoff_graph: Mapping[str, Any],
    lessons_count: int,
    ux_certified: bool,
) -> dict[str, Any]:
    """Evaluate sustained governed autonomy window strictly from real terminal queue artifacts."""
    res_dir = state_root / "results"
    pub_dir = state_root / "published"
    certified_domains: set[str] = set()
    qa_stress_1m_certified = False
    qa_stress_stop_certified = False
    production_touch_detected = False

    if res_dir.is_dir() and pub_dir.is_dir():
        for rf in sorted(res_dir.glob("*.json")):
            doc = _safe_load_json(rf)
            if not doc:
                continue
            if doc.get("production_touched") is True:
                production_touch_detected = True
                continue
            jid = str(doc.get("job_id") or rf.stem)
            pf = pub_dir / f"{jid}.json"
            if not pf.is_file():
                continue
            marker = pf.read_text(encoding="utf-8", errors="replace")
            if "certification=CERTIFIED" not in marker and "certification=CERTIFIED_READ_ONLY" not in marker:
                continue
            # Identify bounded context from job_id or done envelope
            done_doc = _safe_load_json(state_root / "done" / f"{jid}.json") or {}
            job_part = done_doc.get("job") if isinstance(done_doc.get("job"), dict) else {}
            bc = str(((job_part.get("scheduling") or {}).get("bounded_context")) or "").strip().upper()
            if not bc:
                if "BOS_QA_STRESS" in jid.upper() or "QA-STRESS" in jid.upper():
                    bc = "BOS_QA_STRESS"
                elif "MASTER_DATA" in jid.upper() or "MASTER-DATA" in jid.upper():
                    bc = "MASTER_DATA"
                elif "COMPRAS" in jid.upper():
                    bc = "COMPRAS"
                elif "WORKER" in jid.upper() or "AUTON-ENG" in jid.upper():
                    bc = "WORKER_CONTROL_PLANE"
            if bc:
                certified_domains.add(bc)

            for chk in (doc.get("checks") or []):
                if not isinstance(chk, dict) or chk.get("type") != "qa_stress_isolated_load" or chk.get("status") != "PASS":
                    continue
                qev = chk.get("qa_stress_evidence")
                if not isinstance(qev, dict):
                    continue
                if (
                    qev.get("status") in {"PASS", "COMPLETED_CERTIFIED"}
                    and int((qev.get("summary_metrics") or {}).get("highest_tier_completed", 0)) >= 1_000_000
                ):
                    qa_stress_1m_certified = True
                recovery_info = qev.get("recovery_probe") or qev.get("recovery_evidence") or {}
                if (
                    qev.get("status") == "EMERGENCY_STOP_CERTIFIED"
                    and isinstance(recovery_info, dict)
                    and bool(recovery_info.get("recovery_verified"))
                ):
                    qa_stress_stop_certified = True

    # Keep the legacy count parameter for compatibility, but derive evidence independently.
    from tools.mirror_sync.worker_maintenance_history_readonly import count_verified_knowledge_lessons

    verified_lessons_count = count_verified_knowledge_lessons(state_root)
    criteria = {
        "multi_domain_certified_jobs_min_3": len(certified_domains) >= 3,
        "qa_stress_1m_and_emergency_stop_certified": bool(qa_stress_1m_certified and qa_stress_stop_certified),
        "knowledge_loop_lessons_min_5": verified_lessons_count >= 5,
        "zero_handoff_cycles_and_zero_unassigned_backlog": (
            int(handoff_graph.get("cycle_count", 1)) == 0
            and int(handoff_triage.get("unassigned_no_executor_count", 1)) == 0
        ),
        "ux_usability_accessibility_certified": bool(ux_certified),
        "zero_production_touches": not production_touch_detected,
    }
    proven = all(criteria.values())
    return {
        "proven": proven,
        "verified_knowledge_lessons_count": verified_lessons_count,
        "certified_domains_count": len(certified_domains),
        "certified_domains": sorted(certified_domains)[:15],
        "criteria": criteria,
        "unmet_criteria": sorted(k for k, v in criteria.items() if not v),
        "production_touched": False,
    }


def evaluate_autonomy_level(
    *,
    components: Mapping[str, bool],
    provider_interchangeability_verified: bool,
    m4_effective: bool,
    unassigned_handoffs: int,
    sustained_window_proven: bool = False,
) -> dict[str, Any]:
    """Evaluate complementary Autonomy Level A0-A5 strictly from verified evidence (never replaces M4)."""
    a1 = bool(components.get("universal_worker_v4") and components.get("agent_ingress_client"))
    a2 = bool(a1 and components.get("consent_bridge_and_prepared_lifecycle") and components.get("git_divergence_guard"))
    a3 = bool(a2 and provider_interchangeability_verified and components.get("capability_registry") and components.get("agent_harness_compiler"))
    a4 = bool(a3 and components.get("repair_planner") and components.get("repair_auto_loop") and components.get("result_reader") and unassigned_handoffs == 0)
    a5 = bool(a4 and m4_effective and sustained_window_proven)

    if a5:
        level = "A5"
    elif a4:
        level = "A4"
    elif a3:
        level = "A3"
    elif a2:
        level = "A2"
    elif a1:
        level = "A1"
    else:
        level = "A0"

    return {
        "current_level": level,
        "target_level": "A5",
        "replaces_official_m4": False,
        "gates": {
            "A1_delegated_execution": a1,
            "A2_automated_governed_execution": a2,
            "A3_autonomous_orchestration_provider_agnostic": a3,
            "A4_self_diagnosis_repair_and_zero_stalled_handoffs": a4,
            "A5_sustained_governed_autonomous_evolution": a5,
        },
        "blocking_next_level": (
            "ZERO_UNASSIGNED_HANDOFFS_AND_SUSTAINED_AUTONOMY_WINDOW"
            if level == "A3"
            else ("SUSTAINED_AUTONOMY_AND_EFFECTIVE_M4" if level == "A4"
                  else ("GOVERNED_PROVIDER_RUNTIME_EVIDENCE_REQUIRED" if level == "A2" else "NONE"))
        ),
    }


def _count_learned_capabilities(state_root: Path) -> int:
    """Count canonical learned capabilities across SEED_DIR and state_root, deduplicated by capability code."""
    import inspect
    from tools.mirror_sync import worker_repair_capability_registry as cap_registry

    try:
        sig = inspect.signature(cap_registry.iter_learned_capabilities)
        if "state_root" in sig.parameters:
            caps = cap_registry.iter_learned_capabilities(state_root=state_root)
            return len({
                str(getattr(cap, "code", "") or "").strip().upper()
                for cap in caps
                if str(getattr(cap, "code", "") or "").strip()
            })
    except Exception:
        pass

    runtime_dir = state_root / "maintenance" / "learned_capabilities"
    seen_codes: set[str] = set()
    for directory in (cap_registry.SEED_DIR, runtime_dir):
        if not isinstance(directory, Path) or directory.is_symlink() or not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.json")):
            if path.is_symlink() or not path.is_file():
                continue
            payload = _safe_load_json(path)
            if not payload:
                continue
            try:
                cap = cap_registry.normalize_learned_capability(payload)
                seen_codes.add(cap.code)
            except ValueError:
                continue
    return len(seen_codes)


_RESOLUTION_OBJECTIVE_TOKENS = (
    "resolver",
    "corregir",
    "reparar",
    "desbloquear",
    "discrepancia",
    "mismatch",
    "prepared_source_sha256_mismatch",
    "sha256",
    "hash",
    "ejecutor",
    "preparar",
    "macrolote",
    "reconciliar",
    "aplicar",
    "implementar",
    "patch",
    "fix",
    "mb24",
)
_GENERIC_SELF_DIAGNOSE_TOKENS = (
    "autodiagnostico",
    "autodiagnóstico",
    "self_diagnose",
    "self-diagnose",
    "autonomous_engineering_self_diagnose",
    "ingenieria autonoma",
    "ingeniería autónoma",
    "scorecard",
    "madurez m4",
    "master plan",
)
_HANDOFF_ID_PATTERN = re.compile(r"\b(HO-[A-Z0-9]+-[A-Z0-9]+-[A-F0-9]{16})\b")


def evaluate_objective_alignment(
    *,
    objective: str | None,
    request_payload: Mapping[str, Any] | None,
    repo_root: Path,
    state_root: Path,
) -> dict[str, Any]:
    """Fail-closed semantic alignment check between requested objective and generic self-diagnose.

    AUTONOMOUS_ENGINEERING_SELF_DIAGNOSE runs generic platform readiness checks; it MUST NEVER
    certify resolution of a concrete incident, hash discrepancy, executor assignment, handoff,
    or prepared-package workflow as 100% COMPLETE without actual resolution evidence.
    """
    clean_obj = str(objective or "").strip()
    lower_obj = clean_obj.lower()
    req = dict(request_payload) if isinstance(request_payload, Mapping) else {}

    explicit_hid = str(req.get("target_handoff_id") or "").strip().upper() or None
    if not explicit_hid and clean_obj:
        m = _HANDOFF_ID_PATTERN.search(clean_obj.upper())
        if m:
            explicit_hid = m.group(1)

    target_paths_raw = req.get("target_paths")
    target_paths: list[str] = []
    if isinstance(target_paths_raw, (list, tuple)):
        for p in target_paths_raw[:20]:
            s = str(p or "").strip().lstrip("./")
            if s and ".." not in Path(s).parts and not Path(s).is_absolute():
                target_paths.append(s)

    matched_resolution_tokens = sorted({tok for tok in _RESOLUTION_OBJECTIVE_TOKENS if tok in lower_obj})
    matched_generic_tokens = sorted({tok for tok in _GENERIC_SELF_DIAGNOSE_TOKENS if tok in lower_obj})

    handoff_evidence: dict[str, Any] | None = None
    if explicit_hid:
        hpath = state_root / "maintenance" / "handoffs" / f"{explicit_hid}.json"
        hdoc = _safe_load_json(hpath) if hpath.is_file() else None
        if isinstance(hdoc, dict):
            handoff_evidence = {
                "found": True,
                "handoff_id": explicit_hid,
                "lifecycle_state": hdoc.get("lifecycle_state"),
                "executor_status": hdoc.get("executor_status"),
                "has_executor": bool(hdoc.get("has_executor", False)),
                "dependency_satisfied": bool(hdoc.get("dependency_satisfied", False)),
                "exception_code": hdoc.get("exception_code"),
                "requested_capability": hdoc.get("requested_capability"),
                "acceptance_criteria": list(hdoc.get("acceptance_criteria") or []),
            }
        else:
            handoff_evidence = {
                "found": False,
                "handoff_id": explicit_hid,
                "dependency_satisfied": False,
            }

    target_source_hashes: dict[str, dict[str, Any]] = {}
    if target_paths:
        for rel in target_paths:
            fpath = repo_root / rel
            disk_sha = hashlib.sha256(fpath.read_bytes()).hexdigest() if fpath.is_file() else None
            head_sha = None
            if (repo_root / ".git").exists():
                blob = subprocess.run(
                    ["git", "-C", str(repo_root), "cat-file", "blob", f"HEAD:{rel}"],
                    capture_output=True, check=False, timeout=10,
                )
                if blob.returncode == 0:
                    head_sha = hashlib.sha256(blob.stdout).hexdigest()
            target_source_hashes[rel] = {
                "head_sha256": head_sha,
                "disk_sha256": disk_sha,
                "aligned": bool(head_sha and disk_sha and head_sha == disk_sha),
            }

    # Fail closed: if the requested objective asks to resolve/fix/reconcile/prepare a specific
    # discrepancy, hash mismatch, executor, macrolote, or handoff, generic self-diagnosis checks
    # CANNOT accredit objective resolution.
    requires_resolution_beyond_generic = bool(
        matched_resolution_tokens
        or (explicit_hid is not None and not (handoff_evidence and handoff_evidence.get("dependency_satisfied") is True))
    )

    if not clean_obj or (not requires_resolution_beyond_generic):
        return {
            "schema": "edarsahub.self-diagnose-objective-alignment.v1",
            "requested_objective": clean_obj or None,
            "diagnostic_scope": "GENERIC_PLATFORM_SELF_DIAGNOSIS",
            "generic_checks_only": True,
            "requires_resolution_beyond_generic_diagnosis": False,
            "objective_resolution_verified": True,
            "matched_generic_tokens": matched_generic_tokens,
            "matched_resolution_tokens": [],
            "target_handoff_evidence": handoff_evidence,
            "target_source_hashes": target_source_hashes,
            "unaccredited_reason": None,
            "recommended_action": None,
        }

    return {
        "schema": "edarsahub.self-diagnose-objective-alignment.v1",
        "requested_objective": clean_obj,
        "diagnostic_scope": "GENERIC_DIAGNOSIS_INSUFFICIENT_FOR_RESOLUTION_OBJECTIVE",
        "generic_checks_only": True,
        "requires_resolution_beyond_generic_diagnosis": True,
        "objective_resolution_verified": False,
        "matched_generic_tokens": matched_generic_tokens,
        "matched_resolution_tokens": matched_resolution_tokens,
        "target_handoff_evidence": handoff_evidence,
        "target_source_hashes": target_source_hashes,
        "unaccredited_reason": "GENERIC_SELF_DIAGNOSE_CHECKS_DO_NOT_PROVE_OBJECTIVE_RESOLUTION",
        "recommended_action": (
            "Execute targeted reconciliation (e.g. PREPARED_CHANGE_LIFECYCLE action=INSPECT_SOURCE_HASHES "
            "or governed handoff/domain verifier) instead of certifying generic self-diagnosis as objective resolution."
        ),
    }


def evaluate_autonomous_engineering_readiness(
    *,
    repo_root: Path,
    state_root: Path | None = None,
    now_utc: datetime | None = None,
    objective: str | None = None,
    request_payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run real, fail-closed self-diagnosis & non-compensatory M4 + A0-A5 evaluation.

    Never fabricates completion percentages or declares M4_EFFECTIVE / A5 while any P0
    mandatory criterion remains unmet.
    """
    rroot = repo_root.resolve()
    qroot = (state_root or (rroot / ".git" / "universal-worker-queue")).resolve()
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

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

    # This function probes policy routing only: it does not call a provider, verify
    # server-side inference authority, or reconcile metered runtime evidence.
    # Do not credit a runtime criterion until a canonical verifier is integrated.
    provider_runtime_evidence = {"status": "NOT_EVALUATED_BY_ROUTING_PROBE", "verified": False}

    sql_verdict = evaluate_sql_dev_prod_isolation(
        target_branch="Edarsahub_Desarrollo",
        operation_mode="READ_ONLY",
        production_allowed=False,
    )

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

    learned_caps_count = _count_learned_capabilities(qroot)
    raw_lessons_count = len(list((qroot / "maintenance" / "knowledge_lessons").glob("*.json"))) if (qroot / "maintenance" / "knowledge_lessons").is_dir() else 0

    handoff_triage = triage_unassigned_handoffs(qroot, limit=25)
    handoff_graph = analyze_handoff_graph_and_root_causes(qroot, top_clusters=15)
    ux_eval = evaluate_ux_usability_accessibility(rroot, qroot)
    sustained_eval = evaluate_sustained_autonomy_window(
        state_root=qroot,
        handoff_triage=handoff_triage,
        handoff_graph=handoff_graph,
        lessons_count=raw_lessons_count,
        ux_certified=bool(ux_eval.get("certified")),
    )
    lessons_count = sustained_eval["verified_knowledge_lessons_count"]
    legacy_unverified_lessons_count = max(0, raw_lessons_count - lessons_count)
    infra_20 = audit_canonical_infrastructure(rroot, qroot)
    for comp in infra_20.get("components") or []:
        if comp.get("component") == "Cross-Domain Handoffs" and comp.get("status") == "PARTIAL":
            if handoff_graph.get("cycle_count", 1) == 0 and handoff_triage.get("unassigned_no_executor_count", 1) == 0:
                comp["status"] = "CERTIFIED"
    if isinstance(infra_20.get("components"), list):
        recounted: Counter[str] = Counter(c.get("status", "UNKNOWN") for c in infra_20["components"])
        infra_20["status_summary"] = dict(recounted)
    p1_drifts = _inspect_p1_anchor_drifts(rroot)
    risk_policy = reconcile_risk_policy_levels()

    head_sha = ""
    current_branch = ""
    if (rroot / ".git").exists():
        h = subprocess.run(["git", "-C", str(rroot), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
        if h.returncode == 0:
            head_sha = h.stdout.strip()
        b = subprocess.run(["git", "-C", str(rroot), "branch", "--show-current"], capture_output=True, text=True, check=False)
        if b.returncode == 0:
            current_branch = b.stdout.strip()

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
            "components": ["worker_result_reader", "isolated_load_executor", "evaluate_change_independently"],
        },
        "AUTOCERTIFICACION": {
            "status": "ACCREDITED" if (components["universal_worker_v4"] and components["result_reader"]) else "PARTIAL",
            "components": ["universal_job_dispatcher", "worker_result_integrity", "autonomous_engineering"],
        },
        "APRENDIZAJE_CONTINUO": {
            "status": "PARTIAL",
            "verification_scope": "CERTIFIED_REPAIR_PROVENANCE_ONLY",
            "components": ["worker_repair_capability_registry", "record_certified_knowledge_lesson"],
            "learned_capabilities_count": learned_caps_count,
            "knowledge_lessons_count": lessons_count,
            "legacy_unverified_lessons_count": legacy_unverified_lessons_count,
        },
        "RECUPERACION_AUTONOMA": {
            "status": "ACCREDITED" if (components["git_divergence_guard"] and components["consent_bridge_and_prepared_lifecycle"]) else "PARTIAL",
            "components": ["git_divergence_guard", "worker_lifecycle_recovery", "worker_control_plane"],
        },
        "PREVENCION_DE_INCIDENTES": {
            "status": "ACCREDITED" if (components["sql_dev_prod_isolation_guard"] and components["git_divergence_guard"]) else "PARTIAL",
            "components": ["sql_environment_isolation", "git_divergence_guard", "analyze_handoff_graph_and_root_causes"],
        },
    }

    p0_criteria = {
        "prepared_packages_e2e_execution": bool(
            components["consent_bridge_and_prepared_lifecycle"]
            and components["agent_ingress_client"]
            and components["universal_worker_v4"]
        ),
        "autonomous_engineering_governed_provider_agnostic": bool(
            provider_interchangeability_verified
            and provider_runtime_evidence["verified"]
            and all(p["status"] == "ACCREDITED" for p in pillars.values())
        ),
        "sql_dev_prod_isolation_guard_enforced": bool(
            components["sql_dev_prod_isolation_guard"] and sql_verdict.allowed
        ),
        "qa_stress_isolated_executor_enabled": bool(components["qa_stress_isolated_load_executor"]),
        "unassigned_handoffs_zero_backlog": (
            handoff_triage["unassigned_no_executor_count"] == 0
            and handoff_graph["cycle_count"] == 0
        ),
        "ux_usability_accessibility_certified": bool(ux_eval.get("certified")),
    }
    met_p0 = sum(1 for v in p0_criteria.values() if v)
    total_p0 = len(p0_criteria)
    unmet_p0 = sorted(k for k, v in p0_criteria.items() if not v)

    m4_effective = len(unmet_p0) == 0
    m4_maturity_pct = round((met_p0 / float(total_p0)) * 100.0, 1)

    autonomy_level = evaluate_autonomy_level(
        components=components,
        provider_interchangeability_verified=(
            provider_interchangeability_verified and provider_runtime_evidence["verified"]
        ),
        m4_effective=m4_effective,
        unassigned_handoffs=handoff_triage["unassigned_no_executor_count"],
        sustained_window_proven=bool(sustained_eval.get("proven")),
    )

    objective_alignment = evaluate_objective_alignment(
        objective=objective,
        request_payload=request_payload,
        repo_root=rroot,
        state_root=qroot,
    )

    return {
        "schema": SCHEMA_AUTONOMOUS_ENGINEERING_AUDIT,
        "master_plan_id": "BOS-UNIVERSAL-AUTONOMOUS-ENGINEERING-MASTER-PLAN-V1",
        "audited_at_utc": _utc_now(),
        "production_allowed": False,
        "production_touched": False,
        "objective_alignment": objective_alignment,
        "repo_state": {
            "branch": current_branch or "DETACHED",
            "head_sha": head_sha,
        },
        "canonical_components": components,
        "canonical_infrastructure_20": infra_20,
        "provider_interchangeability": {
            "verified": provider_interchangeability_verified,
            "verification_scope": "POLICY_ROUTING_SIMULATION_ONLY",
            "runtime_execution_evidence": provider_runtime_evidence,
            "supported_failover_modes": list(AI_FAILOVER_MODES),
            "primary_route": primary_route,
            "failover_route_without_primary": failover_route,
        },
        "risk_policy_r0_r5": risk_policy,
        "sql_dev_prod_isolation": sql_verdict.to_dict(),
        "p1_anchor_drift_status": p1_drifts,
        "queue_telemetry": {
            "active_prepared_packages": active_prepared,
            "expired_prepared_packages": expired_prepared,
            "learned_capabilities_count": learned_caps_count,
            "knowledge_lessons_count": lessons_count,
            "legacy_unverified_lessons_count": legacy_unverified_lessons_count,
            "handoff_triage": handoff_triage,
            "handoff_dependency_graph": handoff_graph,
        },
        "autonomous_pillars": pillars,
        "ux_usability_accessibility": ux_eval,
        "sustained_autonomy_window": sustained_eval,
        "autonomy_level": autonomy_level,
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
    parser = argparse.ArgumentParser(description="EDARSAHUB Autonomous Engineering Self-Diagnosis & Master Plan V1")
    parser.add_argument("--repo-root", default=str(Path(__file__).resolve().parents[3]))
    parser.add_argument("--state-root", default=None)
    parser.add_argument("--objective", default=None)
    parser.add_argument("--request-json", default=None)
    args = parser.parse_args(argv)
    req_payload: dict[str, Any] | None = None
    if args.request_json:
        try:
            parsed = json.loads(args.request_json)
            if isinstance(parsed, dict):
                req_payload = parsed
        except (json.JSONDecodeError, TypeError):
            req_payload = None
    try:
        report = evaluate_autonomous_engineering_readiness(
            repo_root=Path(args.repo_root),
            state_root=Path(args.state_root) if args.state_root else None,
            objective=args.objective,
            request_payload=req_payload,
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
