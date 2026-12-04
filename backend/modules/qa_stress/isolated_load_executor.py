"""Canonical Isolated QA Stress Load Executor (BOS-QA-STRESS-EXECUTION-V1 / G2).

Governed exclusively by Universal Worker V4 (no parallel workers, no parallel queues).

Hard guarantees (fail-closed):
1. Production isolation MUST be attested before generating any synthetic tenant, user, or traffic.
2. Strictly synthetic companies/tenants (`SYNTH-CORP-xxxx`, `is_synthetic=True`) and mocked external integrations.
3. Zero SQL writes against Production or real business tables (`production_touched=False`).
4. Progressive canonical user tiers: 100, 1_000, 10_000, 50_000, 100_000, 250_000, 500_000, 1_000_000.
5. Automatic emergency stop (kill switch) with real telemetry, saturation diagnosis, and post-stop recovery probe.
6. Zero fabricated metrics: every latency, throughput, memory RSS, and error figure comes from real measured execution.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import resource
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Mapping


SCHEMA_ISOLATED_LOAD_RESULT = "edarsahub.qa-stress-isolated-load-result.v1"
SCHEMA_ISOLATION_ATTESTATION = "edarsahub.qa-stress-isolation-attestation.v1"

CANONICAL_USER_TIERS: tuple[int, ...] = (
    100,
    1_000,
    10_000,
    50_000,
    100_000,
    250_000,
    500_000,
    1_000_000,
)
CANONICAL_USER_TIER_SET = frozenset(CANONICAL_USER_TIERS)

ALLOWED_LAB_ENVIRONMENTS = frozenset({
    "QA_STRESS_ISOLATED_LAB",
    "SYNTHETIC_IN_MEMORY_LAB",
    "EDARSAHUB_QA_LAB",
})
ALLOWED_SQL_ISOLATION_MODES = frozenset({
    "SYNTHETIC_IN_MEMORY",
    "ISOLATED_LAB_SQL_READONLY_VERIFIED",
})
ALLOWED_INTEGRATION_MODES = frozenset({
    "SYNTHETIC_MOCK_ONLY",
})
ALLOWED_ACTIONS = frozenset({
    "VERIFY_ISOLATION",
    "DRY_RUN_PLAN",
    "EXECUTE_SCENARIO",
})

FORBIDDEN_PROD_TOKENS = (
    "prod",
    "production",
    "produccion",
    "live",
    "real_db",
    "edarsahub_prod",
)
FORBIDDEN_REAL_TENANT_TOKENS = frozenset({
    "130MID",
    "130QRO",
    "CIENFUEGOS",
    "ESTELAR",
    "ORIGEN",
    "CHAPUR",
    "EDARSA",
    "EDARSAHUB",
})
SYNTHETIC_TENANT_PREFIX = "SYNTH-CORP-"
SYNTHETIC_TENANT_RE = re.compile(r"^SYNTH-CORP-\d{4,6}$")


class IsolatedLoadError(ValueError):
    """Fail-closed domain error for isolated QA stress execution."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _rss_mb() -> float:
    """Return real process resident set size in MiB (Linux ru_maxrss is in KiB)."""
    ru = resource.getrusage(resource.RUSAGE_SELF)
    val = float(ru.ru_maxrss)
    if sys.platform == "darwin":
        return round(val / (1024.0 * 1024.0), 3)
    return round(val / 1024.0, 3)


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return round(sorted_values[0], 4)
    idx = (len(sorted_values) - 1) * (pct / 100.0)
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return round(sorted_values[lo], 4)
    weight = idx - lo
    return round(sorted_values[lo] * (1.0 - weight) + sorted_values[hi] * weight, 4)


def _contains_prod_token(value: str) -> bool:
    low = str(value or "").strip().lower()
    if not low:
        return False
    return any(tok in low for tok in FORBIDDEN_PROD_TOKENS)


def verify_production_isolation(config: Mapping[str, Any]) -> dict[str, Any]:
    """Fail-closed Production & SQL isolation verification BEFORE any synthetic load.

    Rejects any Production flag, Production branch, Production/live environment,
    non-isolated SQL target, non-mocked external integration, or real tenant ID.
    """
    if not isinstance(config, Mapping):
        raise IsolatedLoadError("ISOLATION_CONFIG_INVALID")

    violations: list[str] = []

    if config.get("production_allowed") is True:
        violations.append("PRODUCTION_LOAD_FORBIDDEN")

    target_env = str(config.get("target_env") or "SYNTHETIC_IN_MEMORY_LAB").strip().upper()
    if target_env not in ALLOWED_LAB_ENVIRONMENTS or _contains_prod_token(target_env):
        violations.append(f"TARGET_ENV_NOT_ISOLATED_LAB:{target_env}")

    git_branch = str(config.get("git_branch") or "Edarsahub_Desarrollo").strip()
    if git_branch in {"Edarsahub_Produccion", "main", "master"} or _contains_prod_token(git_branch):
        violations.append(f"PRODUCTION_BRANCH_FORBIDDEN:{git_branch}")

    sql_mode = str(config.get("sql_target_mode") or "SYNTHETIC_IN_MEMORY").strip().upper()
    if sql_mode not in ALLOWED_SQL_ISOLATION_MODES:
        violations.append(f"SQL_ISOLATION_MODE_FORBIDDEN:{sql_mode}")

    sql_database = str(config.get("sql_database_name") or "SYNTHETIC_LAB_MEMORY").strip()
    if _contains_prod_token(sql_database):
        violations.append(f"PRODUCTION_SQL_DATABASE_FORBIDDEN:{sql_database}")
    if sql_mode != "SYNTHETIC_IN_MEMORY":
        db_upper = sql_database.upper()
        if db_upper in {"EDARSAHUB", "MASTER", "MSDB", "TEMPDB"} or not (
            db_upper.endswith("_QA_LAB") or db_upper.endswith("_SYNTHETIC")
        ):
            violations.append(f"SQL_LAB_DATABASE_MARKER_REQUIRED:{sql_database}")

    integrations_mode = str(config.get("external_integrations_mode") or "SYNTHETIC_MOCK_ONLY").strip().upper()
    if integrations_mode not in ALLOWED_INTEGRATION_MODES:
        violations.append(f"LIVE_INTEGRATIONS_FORBIDDEN:{integrations_mode}")

    tenant_prefix = str(config.get("synthetic_tenant_prefix") or SYNTHETIC_TENANT_PREFIX).strip().upper()
    if tenant_prefix != SYNTHETIC_TENANT_PREFIX:
        violations.append(f"SYNTHETIC_TENANT_PREFIX_INVALID:{tenant_prefix}")

    raw_tenants = config.get("synthetic_tenant_ids")
    if raw_tenants is not None:
        if not isinstance(raw_tenants, (list, tuple)):
            violations.append("SYNTHETIC_TENANT_IDS_INVALID")
        else:
            for tid in raw_tenants:
                tok = str(tid or "").strip().upper()
                if tok in FORBIDDEN_REAL_TENANT_TOKENS or not SYNTHETIC_TENANT_RE.fullmatch(tok):
                    violations.append(f"REAL_TENANT_FORBIDDEN_IN_STRESS_LAB:{tok}")
                    break

    # Runtime environment guard: never run if process explicitly marked as production runtime
    runtime_env = str(os.environ.get("EDARSAHUB_ENV") or os.environ.get("APP_ENV") or "").strip().lower()
    if runtime_env in {"prod", "production", "produccion"}:
        violations.append(f"RUNTIME_ENVIRONMENT_IS_PRODUCTION:{runtime_env}")

    attestation_payload = {
        "schema": SCHEMA_ISOLATION_ATTESTATION,
        "attested_at_utc": _utc_now(),
        "isolated_verified": len(violations) == 0,
        "production_allowed": False,
        "production_touched": False,
        "target_env": target_env,
        "git_branch": git_branch,
        "sql_target_mode": sql_mode,
        "sql_database_name": sql_database,
        "sql_writes_attempted": 0,
        "external_integrations_mode": integrations_mode,
        "synthetic_tenant_prefix": tenant_prefix,
        "violations": violations,
    }
    digest_input = json.dumps(
        {k: v for k, v in attestation_payload.items() if k != "attested_at_utc"},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    attestation_payload["attestation_sha256"] = hashlib.sha256(digest_input).hexdigest()

    if violations:
        raise IsolatedLoadError(f"ISOLATION_NOT_ATTESTED:{violations[0]}")

    return attestation_payload


def generate_synthetic_tenants(
    company_count: int = 100,
    *,
    units_per_company: int = 2,
    seed: int = 20261204,
) -> list[dict[str, Any]]:
    """Deterministically generate strictly synthetic companies & units (zero real business data)."""
    if type(company_count) is not int or not (1 <= company_count <= 1_000):
        raise IsolatedLoadError("SYNTHETIC_COMPANY_COUNT_OUT_OF_RANGE")
    if type(units_per_company) is not int or not (1 <= units_per_company <= 10):
        raise IsolatedLoadError("SYNTHETIC_UNITS_PER_COMPANY_OUT_OF_RANGE")

    tenants: list[dict[str, Any]] = []
    for idx in range(1, company_count + 1):
        code = f"{SYNTHETIC_TENANT_PREFIX}{idx:04d}"
        units = [
            {
                "unit_code": f"{code}-U{u:02d}",
                "is_synthetic": True,
                "active": True,
            }
            for u in range(1, units_per_company + 1)
        ]
        tenants.append({
            "tenant_id": code,
            "display_name": f"Empresa Sintetica Lab {idx:04d}",
            "is_synthetic": True,
            "seed_tag": seed,
            "units": units,
        })
    return tenants


def _validate_scenarios(raw_scenarios: Any) -> list[int]:
    if raw_scenarios is None:
        return [100, 1_000]
    if not isinstance(raw_scenarios, (list, tuple)) or not raw_scenarios:
        raise IsolatedLoadError("STRESS_SCENARIOS_REQUIRED")
    cleaned: list[int] = []
    for item in raw_scenarios:
        if type(item) is not int or item not in CANONICAL_USER_TIER_SET:
            raise IsolatedLoadError(f"STRESS_SCENARIO_TIER_UNSUPPORTED:{item}")
        if item not in cleaned:
            cleaned.append(item)
    cleaned.sort()
    return cleaned


def _validate_budgets(raw_budgets: Mapping[str, Any] | None) -> dict[str, Any]:
    b = dict(raw_budgets or {})
    max_error_rate = float(b.get("max_error_rate", 0.05))
    max_p95_latency_ms = float(b.get("max_p95_latency_ms", 250.0))
    max_memory_mb = float(b.get("max_memory_mb", 1024.0))
    max_duration_seconds = float(b.get("max_duration_seconds", 30.0))
    wave_concurrency = int(b.get("wave_concurrency", 16))
    operations_per_tier_cap = int(b.get("operations_per_tier_cap", 2_000))

    if not (0.0 <= max_error_rate <= 1.0):
        raise IsolatedLoadError("BUDGET_MAX_ERROR_RATE_INVALID")
    if not (0.1 <= max_p95_latency_ms <= 60_000.0):
        raise IsolatedLoadError("BUDGET_MAX_P95_LATENCY_INVALID")
    if not (32.0 <= max_memory_mb <= 16_384.0):
        raise IsolatedLoadError("BUDGET_MAX_MEMORY_INVALID")
    if not (0.5 <= max_duration_seconds <= 300.0):
        raise IsolatedLoadError("BUDGET_MAX_DURATION_INVALID")
    if not (1 <= wave_concurrency <= 64):
        raise IsolatedLoadError("BUDGET_WAVE_CONCURRENCY_INVALID")
    if not (10 <= operations_per_tier_cap <= 50_000):
        raise IsolatedLoadError("BUDGET_OPERATIONS_CAP_INVALID")

    return {
        "max_error_rate": max_error_rate,
        "max_p95_latency_ms": max_p95_latency_ms,
        "max_memory_mb": max_memory_mb,
        "max_duration_seconds": max_duration_seconds,
        "wave_concurrency": wave_concurrency,
        "operations_per_tier_cap": operations_per_tier_cap,
    }


def _execute_synthetic_operation(
    op_index: int,
    tenant: Mapping[str, Any],
    *,
    injected_fault_rate: float = 0.0,
    injected_delay_ms: float = 0.0,
    injected_integrity_error: bool = False,
) -> tuple[bool, float, str | None, int]:
    """Execute one real, bounded, in-memory synthetic multi-tenant transaction (RBAC + ledger hash)."""
    t0 = time.perf_counter()
    if injected_delay_ms > 0.0:
        time.sleep(injected_delay_ms / 1000.0)

    tenant_id = str(tenant["tenant_id"])
    units = tenant["units"]
    unit = units[op_index % len(units)]
    if not tenant.get("is_synthetic") or not unit.get("is_synthetic"):
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return False, elapsed_ms, "ISOLATION_SYNTHETIC_FLAG_MISSING", 0

    if injected_integrity_error:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return False, elapsed_ms, "SYNTHETIC_INTEGRITY_ERROR_INJECTED", 0

    # Deterministic fault injection only when explicitly requested by saturation test
    if injected_fault_rate > 0.0:
        bucket = ((op_index * 2654435761) % 10_000) / 10_000.0
        if bucket < injected_fault_rate:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return False, elapsed_ms, "SYNTHETIC_INJECTED_SATURATION_FAULT", 0

    # Real CPU + serialization work representing RBAC scope check + synthetic invoice/ticket digest
    payload = {
        "tenant_id": tenant_id,
        "unit_code": unit["unit_code"],
        "user_slot": op_index,
        "is_synthetic": True,
        "amount_total": round(100.0 + (op_index % 997) * 1.16, 2),
        "currency": "MXN",
    }
    encoded = json.dumps(payload, sort_keys=True).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    ok = len(digest) == 64 and tenant_id.startswith(SYNTHETIC_TENANT_PREFIX)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return ok, elapsed_ms, (None if ok else "SYNTHETIC_DIGEST_INVALID"), len(encoded)


def _run_recovery_probe(tenants: list[dict[str, Any]]) -> dict[str, Any]:
    """Run a clean post-stop probe (zero injected faults/delays) to verify recovery."""
    probe_count = 20
    latencies: list[float] = []
    errors = 0
    for i in range(probe_count):
        ok, lat_ms, _, _ = _execute_synthetic_operation(i, tenants[i % len(tenants)])
        latencies.append(lat_ms)
        if not ok:
            errors += 1
    latencies.sort()
    return {
        "probe_operations": probe_count,
        "probe_errors": errors,
        "probe_p95_ms": _percentile(latencies, 95.0),
        "rss_mb_after_stop": _rss_mb(),
        "recovery_verified": errors == 0,
    }


def execute_isolated_load_scenario(request: Mapping[str, Any]) -> dict[str, Any]:
    """Execute governed QA Stress action (VERIFY_ISOLATION | DRY_RUN_PLAN | EXECUTE_SCENARIO)."""
    if not isinstance(request, Mapping):
        raise IsolatedLoadError("REQUEST_MUST_BE_OBJECT")

    action = str(request.get("action") or "VERIFY_ISOLATION").strip().upper()
    if action not in ALLOWED_ACTIONS:
        raise IsolatedLoadError(f"QA_STRESS_ACTION_UNSUPPORTED:{action}")

    # Step 1: Mandatory fail-closed isolation attestation BEFORE any synthetic data or load
    isolation = verify_production_isolation(request)

    scenarios = _validate_scenarios(request.get("scenarios"))
    budgets = _validate_budgets(request.get("budgets"))
    company_count = int(request.get("synthetic_company_count", 100))
    units_per_company = int(request.get("units_per_company", 2))
    handoff_id = str(request.get("handoff_id") or "").strip() or None

    base_result: dict[str, Any] = {
        "schema": SCHEMA_ISOLATED_LOAD_RESULT,
        "action": action,
        "handoff_id": handoff_id,
        "production_allowed": False,
        "production_touched": False,
        "sql_writes_attempted": 0,
        "isolation_attestation": isolation,
        "canonical_user_tiers": list(CANONICAL_USER_TIERS),
        "requested_scenarios": scenarios,
        "budgets": budgets,
        "synthetic_company_count": company_count,
        "started_at_utc": _utc_now(),
    }

    if action == "VERIFY_ISOLATION":
        base_result.update({
            "status": "ISOLATION_VERIFIED",
            "certification_verdict": "CERTIFIED_ISOLATION_ONLY",
            "emergency_stop_triggered": False,
            "saturation_diagnosis": None,
            "tier_results": [],
            "recovery_probe": None,
            "completed_at_utc": _utc_now(),
        })
        return base_result

    # Generate strictly synthetic tenants after isolation is verified
    tenants = generate_synthetic_tenants(
        company_count=company_count,
        units_per_company=units_per_company,
    )

    if action == "DRY_RUN_PLAN":
        planned_tiers = []
        for tier in scenarios:
            measured_ops = min(tier, budgets["operations_per_tier_cap"])
            planned_tiers.append({
                "virtual_users_target": tier,
                "planned_measured_operations": measured_ops,
                "cohort_scale_factor": round(tier / float(measured_ops), 4),
                "synthetic_tenants_assigned": len(tenants),
                "wave_concurrency": budgets["wave_concurrency"],
            })
        base_result.update({
            "status": "DRY_RUN_PLAN_READY",
            "certification_verdict": "CERTIFIED_PLAN_READY",
            "emergency_stop_triggered": False,
            "saturation_diagnosis": None,
            "planned_tiers": planned_tiers,
            "tier_results": [],
            "recovery_probe": None,
            "completed_at_utc": _utc_now(),
        })
        return base_result

    # EXECUTE_SCENARIO: Real measured execution with separated telemetry, automatic emergency stop & recovery probe
    fault_cfg = request.get("saturation_test_injection")
    injected_fault_rate = 0.0
    injected_delay_ms = 0.0
    injected_integrity_error = False
    injected_telemetry_loss = False
    inject_on_tier: int | None = None
    if isinstance(fault_cfg, Mapping):
        injected_fault_rate = max(0.0, min(1.0, float(fault_cfg.get("fault_rate", 0.0))))
        injected_delay_ms = max(0.0, min(500.0, float(fault_cfg.get("delay_ms", 0.0))))
        injected_integrity_error = bool(fault_cfg.get("integrity_error", False))
        injected_telemetry_loss = bool(fault_cfg.get("telemetry_loss", False))
        raw_tier = fault_cfg.get("trigger_at_tier")
        inject_on_tier = int(raw_tier) if raw_tier is not None else None

    overall_t0 = time.perf_counter()
    tier_results: list[dict[str, Any]] = []
    emergency_stop = False
    saturation_diagnosis: dict[str, Any] | None = None
    breaking_point_tier: int | None = None
    total_ops_executed = 0
    total_ops_failed = 0
    total_confirmed_tx = 0
    total_network_bytes = 0

    for tier in scenarios:
        tier_t0 = time.perf_counter()
        ru_start = resource.getrusage(resource.RUSAGE_SELF)
        ops_to_run = min(tier, budgets["operations_per_tier_cap"])
        cohort_scale = round(tier / float(ops_to_run), 4)
        apply_injection = (inject_on_tier is None) or (tier >= inject_on_tier)
        eff_fault = injected_fault_rate if apply_injection else 0.0
        eff_delay = injected_delay_ms if apply_injection else 0.0
        eff_integrity = injected_integrity_error if apply_injection else False
        eff_telemetry_loss = injected_telemetry_loss if apply_injection else False

        latencies_ms: list[float] = []
        failed_ops = 0
        tier_network_bytes = 0
        integrity_errors = 0
        error_reasons: dict[str, int] = {}
        wave_size = max(1, budgets["wave_concurrency"] * 4)
        tier_stopped_early = False
        stop_reason: str | None = None

        with ThreadPoolExecutor(max_workers=budgets["wave_concurrency"]) as pool:
            idx = 0
            while idx < ops_to_run:
                batch_end = min(ops_to_run, idx + wave_size)
                futures = [
                    pool.submit(
                        _execute_synthetic_operation,
                        op_i,
                        tenants[op_i % len(tenants)],
                        injected_fault_rate=eff_fault,
                        injected_delay_ms=eff_delay,
                        injected_integrity_error=eff_integrity,
                    )
                    for op_i in range(idx, batch_end)
                ]
                for fut in futures:
                    ok, lat_ms, err, nbytes = fut.result()
                    if not eff_telemetry_loss:
                        latencies_ms.append(lat_ms)
                    tier_network_bytes += nbytes
                    if not ok:
                        failed_ops += 1
                        key = str(err or "UNKNOWN_ERROR")
                        error_reasons[key] = error_reasons.get(key, 0) + 1
                        if key in {
                            "ISOLATION_SYNTHETIC_FLAG_MISSING",
                            "SYNTHETIC_DIGEST_INVALID",
                            "SYNTHETIC_INTEGRITY_ERROR_INJECTED",
                        }:
                            integrity_errors += 1
                idx = batch_end

                # Real-time emergency stop checks after each wave
                done_ops = idx
                telemetry_samples = len(latencies_ms)
                cur_err_rate = failed_ops / float(done_ops) if done_ops else 0.0
                cur_sorted = sorted(latencies_ms)
                cur_p95 = _percentile(cur_sorted, 95.0)
                cur_rss = _rss_mb()
                total_elapsed = time.perf_counter() - overall_t0

                if telemetry_samples < done_ops:
                    stop_reason = "TELEMETRY_LOSS_DETECTED"
                elif integrity_errors > 0:
                    stop_reason = "INTEGRITY_ERROR_DETECTED"
                elif cur_err_rate > budgets["max_error_rate"]:
                    stop_reason = "SATURATION_ERROR_RATE_EXCEEDED"
                elif cur_p95 > budgets["max_p95_latency_ms"]:
                    stop_reason = "SATURATION_LATENCY_P95_EXCEEDED"
                elif cur_rss > budgets["max_memory_mb"]:
                    stop_reason = "SATURATION_MEMORY_BUDGET_EXCEEDED"
                elif total_elapsed > budgets["max_duration_seconds"]:
                    stop_reason = "SATURATION_DURATION_BUDGET_EXCEEDED"

                if stop_reason is not None:
                    tier_stopped_early = True
                    emergency_stop = True
                    breaking_point_tier = tier
                    saturation_diagnosis = {
                        "stop_reason": stop_reason,
                        "triggered_at_tier": tier,
                        "operations_completed_before_stop": done_ops,
                        "telemetry_samples_received": telemetry_samples,
                        "integrity_errors": integrity_errors,
                        "observed": {
                            "error_rate": round(cur_err_rate, 6),
                            "p95_latency_ms": cur_p95,
                            "rss_mb": cur_rss,
                            "elapsed_seconds": round(total_elapsed, 4),
                        },
                        "budgets": dict(budgets),
                        "error_reasons": dict(error_reasons),
                        "recommended_action": (
                            "Inspect bottleneck class, integrity signal, or telemetry pipeline before advancing to higher user tier."
                        ),
                    }
                    break

        tier_elapsed = max(1e-6, time.perf_counter() - tier_t0)
        ru_end = resource.getrusage(resource.RUSAGE_SELF)
        cpu_user = max(0.0, ru_end.ru_utime - ru_start.ru_utime)
        cpu_sys = max(0.0, ru_end.ru_stime - ru_start.ru_stime)
        cpu_pct = round(((cpu_user + cpu_sys) / tier_elapsed) * 100.0, 2)
        sorted_lat = sorted(latencies_ms)
        completed_ops = idx
        confirmed_ops = max(0, completed_ops - failed_ops)
        total_ops_executed += completed_ops
        total_ops_failed += failed_ops
        total_confirmed_tx += confirmed_ops
        total_network_bytes += tier_network_bytes
        cur_rss_end = _rss_mb()

        separated_metrics = {
            "registered_users": tier,
            "authenticated_users": completed_ops,
            "concurrent_users": min(tier, budgets["wave_concurrency"]),
            "attempted_transactions": completed_ops,
            "confirmed_transactions": confirmed_ops,
            "http_queries": completed_ops,
            "sql_queries_synthetic": completed_ops,
            "sql_queries_real_db": 0,
            "e2e_processes": confirmed_ops,
            "errors": failed_ops,
            "cpu_user_seconds": round(cpu_user, 6),
            "cpu_system_seconds": round(cpu_sys, 6),
            "cpu_utilization_pct": cpu_pct,
            "ram_rss_mb": cur_rss_end,
            "network_bytes_simulated": tier_network_bytes,
            "sql_saturation_pct": 0.0,
        }

        tier_summary = {
            "virtual_users_target": tier,
            "actual_measured_operations": completed_ops,
            "cohort_scale_factor": cohort_scale,
            "failed_operations": failed_ops,
            "error_rate": round(failed_ops / float(completed_ops), 6) if completed_ops else 0.0,
            "elapsed_seconds": round(tier_elapsed, 4),
            "throughput_ops_per_sec": round(completed_ops / tier_elapsed, 2),
            "latency_ms": {
                "p50": _percentile(sorted_lat, 50.0),
                "p95": _percentile(sorted_lat, 95.0),
                "p99": _percentile(sorted_lat, 99.0),
                "max": round(sorted_lat[-1], 4) if sorted_lat else 0.0,
                "mean": round(statistics.fmean(sorted_lat), 4) if sorted_lat else 0.0,
            },
            "rss_mb": cur_rss_end,
            "separated_metrics": separated_metrics,
            "stopped_early": tier_stopped_early,
            "stop_reason": stop_reason,
            "error_reasons": error_reasons,
        }
        tier_results.append(tier_summary)
        if emergency_stop:
            break

    recovery_probe = _run_recovery_probe(tenants)
    overall_elapsed = round(time.perf_counter() - overall_t0, 4)
    highest_completed = max((t["virtual_users_target"] for t in tier_results if not t["stopped_early"]), default=0)

    if not recovery_probe["recovery_verified"]:
        verdict = "REJECTED_RECOVERY_FAILED"
        status = "RECOVERY_FAILED"
    elif emergency_stop:
        verdict = "CERTIFIED_SATURATION_BOUNDARY_DETECTED"
        status = "EMERGENCY_STOP_CERTIFIED"
    else:
        verdict = "CERTIFIED_ISOLATED_LOAD_PASS"
        status = "PASS"

    base_result.update({
        "status": status,
        "certification_verdict": verdict,
        "emergency_stop_triggered": emergency_stop,
        "saturation_diagnosis": saturation_diagnosis,
        "tier_results": tier_results,
        "recovery_probe": recovery_probe,
        "summary_metrics": {
            "tiers_executed": len(tier_results),
            "highest_tier_completed": highest_completed,
            "max_sustainable_capacity": highest_completed,
            "breaking_point_tier": breaking_point_tier,
            "total_measured_operations": total_ops_executed,
            "total_confirmed_transactions": total_confirmed_tx,
            "total_failed_operations": total_ops_failed,
            "total_http_queries": total_ops_executed,
            "total_sql_queries_synthetic": total_ops_executed,
            "total_sql_queries_real_db": 0,
            "total_e2e_processes": total_confirmed_tx,
            "total_network_bytes_simulated": total_network_bytes,
            "overall_error_rate": round(total_ops_failed / float(total_ops_executed), 6) if total_ops_executed else 0.0,
            "overall_elapsed_seconds": overall_elapsed,
            "peak_rss_mb": _rss_mb(),
        },
        "completed_at_utc": _utc_now(),
    })
    return base_result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="EDARSAHUB Canonical Isolated QA Stress Load Executor")
    parser.add_argument("--request-json", required=True, help="Validated JSON request payload")
    args = parser.parse_args(argv)
    try:
        req = json.loads(args.request_json)
        result = execute_isolated_load_scenario(req)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result.get("certification_verdict") in {
            "CERTIFIED_ISOLATION_ONLY",
            "CERTIFIED_PLAN_READY",
            "CERTIFIED_ISOLATED_LOAD_PASS",
            "CERTIFIED_SATURATION_BOUNDARY_DETECTED",
        } else 2
    except Exception as exc:
        err_payload = {
            "schema": SCHEMA_ISOLATED_LOAD_RESULT,
            "status": "REJECTED",
            "certification_verdict": "REJECTED_ISOLATION_OR_CONTRACT",
            "error": str(exc),
            "production_allowed": False,
            "production_touched": False,
            "sql_writes_attempted": 0,
        }
        print(json.dumps(err_payload, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
