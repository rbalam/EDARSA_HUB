#!/usr/bin/env python3
"""Universal GitHub queue bridge for the EDARSAHUB ChatGPT-controlled worker.

The queue lives in the dedicated ``worker/requests`` branch. This program only
receives and validates deterministic jobs produced by ChatGPT and materializes
them locally for the dispatcher. It never asks another AI to reinterpret a job
and it never executes shell text supplied by a request.
"""

from __future__ import annotations

# WORKER_DELIVERABLE_IMPORT_COMPAT_V1
try:
    from tools.mirror_sync.worker_deliverable_contract import normalize_deliverable_specs, normalize_required_deliverables
    from tools.mirror_sync.worker_mutation_materializer import V2_ACTIONS, is_v2_mutation_action, preview_mutation
except ModuleNotFoundError:
    from worker_deliverable_contract import normalize_deliverable_specs, normalize_required_deliverables
    from worker_mutation_materializer import V2_ACTIONS, is_v2_mutation_action, preview_mutation

import ast
import difflib
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from tools.mirror_sync.readonly_audit_profiles import build_readonly_audit_checks, is_allowed_readonly_audit_profile
except ModuleNotFoundError:
    from readonly_audit_profiles import build_readonly_audit_checks, is_allowed_readonly_audit_profile

ROOT = Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
STATE = ROOT / ".git" / "universal-worker-queue"
PENDING = STATE / "pending"
PROCESSING = STATE / "processing"
REJECTED = STATE / "rejected"
REJECTED_HISTORY = STATE / "rejected_history"
DONE = STATE / "done"
RESULTS = STATE / "results"
CORRECTABLE_REJECTION_REASONS = {"SUMMARY_LANGUAGE_MUST_BE_ES"}
CORRECTABLE_REJECTION_FIELDS = {"human_summary_language"}
REMOTE = os.environ.get("EDARSAHUB_QUEUE_REMOTE", "origin")
CANONICAL_REMOTE = os.environ.get(
    "EDARSAHUB_QUEUE_CANONICAL_REMOTE",
    "https://github.com/rbalam/EDARSA_HUB.git",
)
QUEUE_BRANCH = os.environ.get("EDARSAHUB_QUEUE_BRANCH", "worker/requests")
QUEUE_REF = os.environ.get(
    "EDARSAHUB_QUEUE_REF",
    "refs/remotes/edarsahub-worker-queue/worker/requests",
)
SCHEMA = "edarsahub.worker-job.v2"
JOB_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,120}$")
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
MAX_ACTIONS = int(os.environ.get("EDARSAHUB_JOB_MAX_ACTIONS", "100"))
MAX_TEXT_BYTES = int(os.environ.get("EDARSAHUB_JOB_MAX_TEXT_BYTES", "2000000"))
REQUIRE_REQUESTER = os.environ.get("EDARSAHUB_WORKER_REQUIRE_REQUESTER", "0") == "1"


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(ROOT), *args],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=check,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )


def resolve_queue_remote() -> str:
    """Return a usable queue remote without requiring a local ``origin`` alias."""
    configured = str(REMOTE or "").strip()
    if configured and ("://" in configured or configured.startswith("git@")):
        return configured
    if configured:
        probe = git("remote", "get-url", configured, check=False)
        if probe.returncode == 0 and probe.stdout.strip():
            return configured
    canonical = str(CANONICAL_REMOTE or "").strip()
    if not canonical:
        raise RuntimeError("QUEUE_REMOTE_NOT_AVAILABLE")
    return canonical


def ensure_dirs() -> None:
    for path in (PENDING, PROCESSING, REJECTED, REJECTED_HISTORY, DONE, RESULTS):
        path.mkdir(parents=True, exist_ok=True)


def safe_repo_path(value: Any) -> bool:
    if not isinstance(value, str) or not value or "\x00" in value:
        return False
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        return False
    if path.parts and path.parts[0] == ".git":
        return False
    return True


def validate_action(action: Any, index: int, *, repo_root: Path | None = None) -> list[str]:
    errors: list[str] = []
    prefix = f"ACTION_{index}"
    if not isinstance(action, dict):
        return [f"{prefix}_NOT_OBJECT"]
    kind = action.get("type")
    if kind not in ALLOWED_ACTIONS:
        errors.append(f"{prefix}_INVALID_TYPE")
        return errors
    if not safe_repo_path(action.get("path")):
        errors.append(f"{prefix}_INVALID_PATH")

    is_v2 = is_v2_mutation_action(action)

    if is_v2:
        source_sha = action.get("source_sha256")
        if not isinstance(source_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", source_sha):
            errors.append(f"{prefix}_SOURCE_SHA256_REQUIRED_OR_INVALID")

        replacement = action.get("replacement")
        if not isinstance(replacement, str):
            errors.append(f"{prefix}_REPLACEMENT_REQUIRED")

        expected_occurrences = action.get("expected_occurrences", 1)
        if (
            not isinstance(expected_occurrences, int)
            or expected_occurrences < 1
            or expected_occurrences > 1000
        ):
            errors.append(f"{prefix}_INVALID_EXPECTED_OCCURRENCES")

        if kind in {"insert_before", "insert_after"}:
            anchor = action.get("anchor")
            if not isinstance(anchor, str) or not anchor:
                errors.append(f"{prefix}_ANCHOR_REQUIRED")

        if kind == "replace_text":
            old_text = action.get("old_text")
            if not isinstance(old_text, str) or not old_text:
                errors.append(f"{prefix}_OLD_TEXT_REQUIRED")

        return errors
    relative = str(action.get("path") or "")
    repo_path = Path(relative)
    effective_root = Path(repo_root).resolve() if repo_root is not None else ROOT
    if (
        kind == "write_file"
        and repo_path.parts[:2] == ("backend", "core")
        and not (effective_root / repo_path).exists()
    ):
        errors.append(f"{prefix}_CORE_GROWTH_FORBIDDEN")
    if kind == "replace_text":
        old = action.get("old")
        new = action.get("new")
        if not isinstance(old, str) or not old:
            errors.append(f"{prefix}_OLD_REQUIRED")
        if not isinstance(new, str):
            errors.append(f"{prefix}_NEW_REQUIRED")
        count = action.get("expected_count", 1)
        if not isinstance(count, int) or count < 1 or count > 1000:
            errors.append(f"{prefix}_INVALID_EXPECTED_COUNT")
    elif kind == "write_file":
        content = action.get("content")
        if not isinstance(content, str):
            errors.append(f"{prefix}_CONTENT_REQUIRED")
        elif len(content.encode("utf-8")) > MAX_TEXT_BYTES:
            errors.append(f"{prefix}_CONTENT_TOO_LARGE")
    elif kind == "delete_file":
        expected = action.get("expected_sha256")
        if expected is None:
            errors.append(f"{prefix}_EXPECTED_SHA256_REQUIRED")
        elif not re.fullmatch(r"[0-9a-f]{64}", str(expected)):
            errors.append(f"{prefix}_INVALID_SHA256")
    expected = action.get("expected_sha256")
    if kind != "delete_file" and expected is not None and not re.fullmatch(r"[0-9a-f]{64}", str(expected)):
        errors.append(f"{prefix}_INVALID_SHA256")
    return errors


def validate_check(check: Any, index: int) -> list[str]:
    prefix = f"CHECK_{index}"
    if not isinstance(check, dict):
        return [f"{prefix}_NOT_OBJECT"]
    kind = check.get("type")
    if kind not in ALLOWED_CHECKS:
        return [f"{prefix}_INVALID_TYPE"]
    if kind in {"py_compile", "pytest"}:
        paths = check.get("paths")
        if not isinstance(paths, list) or not paths or not all(safe_repo_path(p) for p in paths):
            return [f"{prefix}_INVALID_PATHS"]
        if kind == "pytest" and check.get("isolation") is not None:
            iso = str(check.get("isolation") or "").strip().upper()
            if iso != "HERMETIC_READONLY":
                return [f"{prefix}_INVALID_PYTEST_ISOLATION"]
    if kind in {"static_lint", "impact_analysis", "consumer_regression_tests"}:
        paths = check.get("paths")
        if paths is not None and (not isinstance(paths, list) or not all(safe_repo_path(p) for p in paths)):
            return [f"{prefix}_INVALID_PATHS"]
        if set(check) - {"type", "paths"}:
            return [f"{prefix}_UNSUPPORTED_FIELDS"]
    if kind == "frontend_build":
        directory = check.get("directory", "frontend")
        if not safe_repo_path(directory):
            return [f"{prefix}_INVALID_DIRECTORY"]
    if kind == "sql_readonly_audit":
        source = str(check.get("source") or "EDARSAHUB").strip().upper()
        if source not in {"EDARSAHUB", "POS", "SERVER"}:
            return [f"{prefix}_INVALID_READONLY_SOURCE"]
        server_id = check.get("server_id")
        include_inactive = check.get("include_inactive", False)
        if not isinstance(include_inactive, bool):
            return [f"{prefix}_INCLUDE_INACTIVE_MUST_BE_BOOL"]
        if source == "SERVER":
            if not isinstance(server_id, str) or not re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", server_id):
                return [f"{prefix}_SERVER_ID_REQUIRED_OR_INVALID"]
            if check.get("units") is not None or check.get("system_types") is not None:
                return [f"{prefix}_SERVER_POS_SELECTORS_FORBIDDEN"]
        elif server_id is not None or include_inactive:
            return [f"{prefix}_SERVER_SELECTORS_FORBIDDEN_FOR_SOURCE"]
        queries = check.get("queries")
        if not isinstance(queries, list) or not queries:
            return [f"{prefix}_QUERIES_REQUIRED"]
        has_lab_markers = bool(
            check.get("lab_metadata_policy") is not None
            or check.get("lab_attestation") is not None
            or any(
                isinstance(q, dict)
                and (q.get("lab_profile_code") is not None or q.get("lab_attestation_binding_sha256") is not None)
                for q in queries
            )
        )
        for item in queries:
            if not isinstance(item, dict):
                return [f"{prefix}_QUERY_NOT_OBJECT"]
            if not str(item.get("name") or "").strip():
                return [f"{prefix}_QUERY_NAME_REQUIRED"]
            sql = item.get("sql")
            if not isinstance(sql, str) or not sql.strip():
                return [f"{prefix}_QUERY_SQL_REQUIRED"]
        if has_lab_markers:
            if source != "SERVER" or include_inactive is not True:
                return [f"{prefix}_LAB_METADATA_REQUIRES_INACTIVE_SERVER"]
            backend_dir = str(ROOT / "backend")
            if backend_dir not in sys.path:
                sys.path.insert(0, backend_dir)
            from modules.agent_harness.sql_lab_metadata_policy import (
                LabMetadataPolicyError,
                SEALED_LAB_METADATA_POLICY_CODE,
                verify_sealed_lab_execution_contract,
            )

            if str(check.get("lab_metadata_policy") or "").strip() != SEALED_LAB_METADATA_POLICY_CODE:
                return [f"{prefix}_LAB_METADATA_POLICY_INVALID"]
            if check.get("lab_attestation") is None:
                return [f"{prefix}_SQL_LAB_DBA_ACCREDITATION_PENDING"]
            try:
                verify_sealed_lab_execution_contract(
                    queries=queries,
                    server_id=str(server_id or ""),
                    include_inactive=bool(include_inactive),
                    profile_code=str(check.get("profile_code") or "").strip().upper() or None,
                    lab_attestation=check.get("lab_attestation"),
                )
            except (LabMetadataPolicyError, ValueError) as exc:
                return [f"{prefix}_{exc}"]
    if kind == "worker_result_semantic_extract":
        request = check.get("request")
        if not isinstance(request, dict):
            return [f"{prefix}_REQUEST_REQUIRED"]
        source_result = request.get("source_result")
        if not isinstance(source_result, dict):
            return [f"{prefix}_SOURCE_RESULT_REQUIRED"]
        if not safe_repo_path(source_result.get("path")):
            return [f"{prefix}_INVALID_SOURCE_RESULT_PATH"]
        branch = str(source_result.get("branch") or "worker/results").strip()
        if branch != "worker/results":
            return [f"{prefix}_INVALID_SOURCE_RESULT_BRANCH"]
        for field in ("commit", "blob_sha"):
            value = source_result.get(field)
            if value is not None and not re.fullmatch(r"[0-9a-fA-F]{40}", str(value)):
                return [f"{prefix}_INVALID_SOURCE_RESULT_{field.upper()}"]
        fields = request.get("required_semantic_fields", [])
        if fields is not None and (not isinstance(fields, list) or not all(isinstance(item, str) and item.strip() for item in fields)):
            return [f"{prefix}_REQUIRED_SEMANTIC_FIELDS_INVALID"]
    if kind == "worker_maintenance_history_readonly":
        if set(check) not in ({"type"}, {"type", "request"}):
            return [f"{prefix}_UNSUPPORTED_FIELDS"]
        if "request" in check:
            request = check.get("request")
            if not isinstance(request, dict):
                return [f"{prefix}_REQUEST_REQUIRED"]
            if set(request) != {"source_job_id"}:
                return [f"{prefix}_REQUEST_FIELDS_INVALID"]
            source_job_id = str(
                request.get("source_job_id") or ""
            ).strip()
            if not JOB_ID.fullmatch(source_job_id):
                return [f"{prefix}_SOURCE_JOB_ID_INVALID"]
    if kind == "worker_result_detail_read":
        if set(check) != {"type", "request"}:
            return [f"{prefix}_UNSUPPORTED_FIELDS"]
        request = check.get("request")
        if not isinstance(request, dict):
            return [f"{prefix}_REQUEST_REQUIRED"]
        if set(request) != {"job_id"}:
            return [f"{prefix}_REQUEST_FIELDS_INVALID"]
        job_id = str(request.get("job_id") or "").strip()
        if not JOB_ID.fullmatch(job_id):
            return [f"{prefix}_JOB_ID_INVALID"]
    if kind == "repository_contract_audit":
        request = check.get("request")
        if not isinstance(request, dict):
            return [f"{prefix}_REQUEST_REQUIRED"]
        paths = request.get("paths")
        if not isinstance(paths, list) or not paths or not all(safe_repo_path(p) for p in paths):
            return [f"{prefix}_INVALID_PATHS"]
        terms = request.get("search_terms")
        if not isinstance(terms, list) or not terms or not all(isinstance(t, str) and t.strip() for t in terms):
            return [f"{prefix}_SEARCH_TERMS_REQUIRED"]
        for field in ("include_patterns", "exclude_patterns"):
            value = request.get(field, [])
            if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
                return [f"{prefix}_{field.upper()}_INVALID"]
        max_results = request.get("max_results", 500)
        if not isinstance(max_results, int) or max_results < 1 or max_results > 5000:
            return [f"{prefix}_MAX_RESULTS_INVALID"]
    if kind == "qa_stress_isolated_load":
        if set(check) != {"type", "request"}:
            return [f"{prefix}_UNSUPPORTED_FIELDS"]
        request = check.get("request")
        if not isinstance(request, dict):
            return [f"{prefix}_REQUEST_REQUIRED"]
        if request.get("production_allowed") is True:
            return [f"{prefix}_PRODUCTION_FORBIDDEN"]
        allowed_req_keys = {
            "action",
            "target_env",
            "git_branch",
            "sql_target_mode",
            "sql_database_name",
            "external_integrations_mode",
            "synthetic_tenant_prefix",
            "synthetic_company_count",
            "units_per_company",
            "scenarios",
            "budgets",
            "handoff_id",
            "saturation_test_injection",
        }
        if set(request) - allowed_req_keys:
            return [f"{prefix}_REQUEST_FIELDS_INVALID"]
        action = str(request.get("action") or "").strip().upper()
        if action not in {"VERIFY_ISOLATION", "DRY_RUN_PLAN", "EXECUTE_SCENARIO"}:
            return [f"{prefix}_ACTION_INVALID"]
    if kind == "autonomous_engineering_audit":
        if set(check) - {"type", "request"}:
            return [f"{prefix}_UNSUPPORTED_FIELDS"]
        request = check.get("request")
        if request is not None:
            if not isinstance(request, dict):
                return [f"{prefix}_REQUEST_INVALID"]
            if request.get("production_allowed") is True:
                return [f"{prefix}_PRODUCTION_FORBIDDEN"]
            if set(request) - {"include_handoff_triage", "target_handoff_id", "target_paths"}:
                return [f"{prefix}_REQUEST_FIELDS_INVALID"]
            if "target_handoff_id" in request:
                hid = request.get("target_handoff_id")
                if not isinstance(hid, str) or not re.fullmatch(r"HO-[A-Z0-9]+-[A-Z0-9]+-[A-F0-9]{16}", hid.strip().upper()):
                    return [f"{prefix}_REQUEST_FIELDS_INVALID"]
            if "target_paths" in request:
                tpaths = request.get("target_paths")
                if not isinstance(tpaths, list) or not (1 <= len(tpaths) <= 20) or not all(safe_repo_path(p) for p in tpaths):
                    return [f"{prefix}_REQUEST_FIELDS_INVALID"]
    return []



def _expected_native_decision_requires_semantic_extract(job):
    expected = job.get("expected_native_decision")
    return isinstance(expected, dict) and bool(expected)


def _has_worker_result_semantic_extract(checks):
    return any(
        isinstance(check, dict)
        and check.get("type") == "worker_result_semantic_extract"
        for check in (checks or [])
    )

def validate(job: Any, *, repo_root: Path | None = None) -> list[str]:
    errors: list[str] = []
    if not isinstance(job, dict):
        return ["JOB_NOT_OBJECT"]
    if job.get("schema") != SCHEMA:
        errors.append("INVALID_SCHEMA")
    job_id = str(job.get("job_id") or "")
    if not JOB_ID.fullmatch(job_id):
        errors.append("INVALID_JOB_ID")
    if job.get("target_repo") != "rbalam/EDARSA_HUB":
        errors.append("INVALID_TARGET_REPO")
    if job.get("target_branch") != "Edarsahub_Desarrollo":
        errors.append("INVALID_TARGET_BRANCH")
    if job.get("production_allowed") is not False:
        errors.append("PRODUCTION_MUST_BE_FALSE")
    if not str(job.get("objective") or "").strip():
        errors.append("OBJECTIVE_REQUIRED")
    if job.get("human_summary_language") != "es":
        errors.append("SUMMARY_LANGUAGE_MUST_BE_ES")

    if "required_deliverables" in job:
        try:
            normalize_required_deliverables(
                job.get("required_deliverables")
            )
        except ValueError as exc:
            errors.append(str(exc))

    if "deliverable_specs" in job:
        try:
            normalize_deliverable_specs(
                job.get("deliverable_specs"),
                job.get("required_deliverables"),
            )
        except ValueError as exc:
            errors.append(str(exc))
    # OBJECTIVE_CERTIFICATION_R2
    criteria = job.get("acceptance_criteria")
    if criteria is not None:
        if (
            not isinstance(criteria, list)
            or not criteria
            or len(criteria) > 32
        ):
            errors.append("ACCEPTANCE_CRITERIA_INVALID")
        else:
            seen_ids = set()
            available_checks = job.get("checks") or []

            for index, criterion in enumerate(criteria, 1):
                if not isinstance(criterion, dict):
                    errors.append(f"ACCEPTANCE_{index}_NOT_OBJECT")
                    continue

                if set(criterion) != {
                    "id", "check_index", "evidence_key", "expected_value"
                }:
                    errors.append(f"ACCEPTANCE_{index}_FIELDS_INVALID")
                    continue

                identifier = criterion["id"]
                position = criterion["check_index"]
                key = criterion["evidence_key"]
                expected = criterion["expected_value"]

                if (
                    not isinstance(identifier, str)
                    or not re.fullmatch(
                        r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}",
                        identifier
                    )
                    or identifier in seen_ids
                ):
                    errors.append(f"ACCEPTANCE_{index}_ID_INVALID")
                else:
                    seen_ids.add(identifier)

                if (
                    type(position) is not int
                    or position < 0
                    or position >= len(available_checks)
                ):
                    errors.append(
                        f"ACCEPTANCE_{index}_CHECK_INDEX_INVALID"
                    )

                if (
                    not isinstance(key, str)
                    or not re.fullmatch(
                        r"[A-Za-z_][A-Za-z0-9_]{0,63}",
                        key
                    )
                    or key in {"status", "summary", "mode"}
                ):
                    errors.append(
                        f"ACCEPTANCE_{index}_EVIDENCE_KEY_INVALID"
                    )

                if (
                    expected is None
                    or isinstance(expected, (dict, list))
                ):
                    errors.append(
                        f"ACCEPTANCE_{index}_EXPECTED_VALUE_INVALID"
                    )

    requester = job.get("requester")
    if requester is None:
        if REQUIRE_REQUESTER:
            errors.append("REQUESTER_REQUIRED")
    elif not isinstance(requester, dict):
        errors.append("REQUESTER_MUST_BE_OBJECT")
    else:
        email = str(requester.get("email") or "").strip()
        source = str(requester.get("source") or "").strip()
        if not email or "@" not in email:
            errors.append("REQUESTER_EMAIL_INVALID")
        if not source:
            errors.append("REQUESTER_SOURCE_REQUIRED")
        for field in ("project", "chat"):
            value = requester.get(field)
            if value is not None and not isinstance(value, str):
                errors.append(f"REQUESTER_{field.upper()}_MUST_BE_STRING")
    mode = str(job.get("mode") or "MUTATION")
    actions = job.get("actions")
    if mode == "READ_ONLY_SQL":
        if actions not in (None, []):
            errors.append("READ_ONLY_SQL_ACTIONS_FORBIDDEN")
        audit_profile = str(job.get("audit_profile") or "").strip()
        if audit_profile and not is_allowed_readonly_audit_profile(audit_profile):
            errors.append("READ_ONLY_SQL_AUDIT_PROFILE_INVALID")
        if audit_profile and job.get("checks") not in (None, []):
            errors.append("READ_ONLY_SQL_AUDIT_PROFILE_WITH_INLINE_CHECKS_FORBIDDEN")
    elif mode == READ_ONLY_MODE:
        if actions != []:
            errors.append("READ_ONLY_ACTIONS_MUST_BE_EMPTY_LIST")
    elif mode == COMERCIAL_RANGE_RESYNC_MODE:
        if actions not in (None, []):
            errors.append("COMERCIAL_RANGE_RESYNC_ACTIONS_FORBIDDEN")
        units = job.get("units", [])
        if not isinstance(units, list) or not units or len(units) > 32 or not all(isinstance(u, str) and UNIT_CODE_RE.fullmatch(u.strip()) for u in units):
            errors.append("COMERCIAL_RANGE_RESYNC_UNITS_INVALID")
        if not isinstance(job.get("fecha_inicio"), str) or not DATE_RE.fullmatch(job.get("fecha_inicio", "")):
            errors.append("COMERCIAL_RANGE_RESYNC_FECHA_INICIO_INVALID")
        if not isinstance(job.get("fecha_fin"), str) or not DATE_RE.fullmatch(job.get("fecha_fin", "")):
            errors.append("COMERCIAL_RANGE_RESYNC_FECHA_FIN_INVALID")
        dry_run = job.get("dry_run", True)
        if not isinstance(dry_run, bool):
            errors.append("COMERCIAL_RANGE_RESYNC_DRY_RUN_INVALID")
        if dry_run is False and job.get("confirm_comercial_range_resync") is not True:
            errors.append("COMERCIAL_RANGE_RESYNC_CONFIRMATION_REQUIRED")
    elif mode == COMERCIAL_OPEN_DAY_SYNC_MODE:
        if actions not in (None, []):
            errors.append("COMERCIAL_OPEN_DAY_SYNC_ACTIONS_FORBIDDEN")
        for forbidden_field in ("sql", "command", "shell", "script", "path"):
            if job.get(forbidden_field) is not None:
                errors.append(
                    f"COMERCIAL_OPEN_DAY_SYNC_FORBIDDEN_FIELD:{forbidden_field}"
                )
        if (
            not isinstance(job.get("fecha_operacion"), str)
            or not DATE_RE.fullmatch(job.get("fecha_operacion", ""))
        ):
            errors.append("COMERCIAL_OPEN_DAY_SYNC_FECHA_INVALID")
        if job.get("confirm_comercial_open_day_sync") is not True:
            errors.append("COMERCIAL_OPEN_DAY_SYNC_CONFIRMATION_REQUIRED")
    elif mode == ISCAM_DETAIL_BACKFILL_MODE:
        if actions not in (None, []):
            errors.append("ISCAM_DETAIL_BACKFILL_ACTIONS_FORBIDDEN")
        units = job.get("units", [])
        if not isinstance(units, list) or not units or len(units) > 32 or not all(isinstance(u, str) and UNIT_CODE_RE.fullmatch(u.strip()) for u in units):
            errors.append("ISCAM_DETAIL_BACKFILL_UNITS_INVALID")
        if not isinstance(job.get("fecha_inicio"), str) or not DATE_RE.fullmatch(job.get("fecha_inicio", "")):
            errors.append("ISCAM_DETAIL_BACKFILL_FECHA_INICIO_INVALID")
        if not isinstance(job.get("fecha_fin"), str) or not DATE_RE.fullmatch(job.get("fecha_fin", "")):
            errors.append("ISCAM_DETAIL_BACKFILL_FECHA_FIN_INVALID")
        dry_run = job.get("dry_run", True)
        if not isinstance(dry_run, bool):
            errors.append("ISCAM_DETAIL_BACKFILL_DRY_RUN_INVALID")
        if dry_run is False and job.get("confirm_detail_backfill") is not True:
            errors.append("ISCAM_DETAIL_BACKFILL_CONFIRMATION_REQUIRED")
    elif mode == ISCAM_PAYMENTS_ONLY_RESYNC_MODE:
        if actions not in (None, []):
            errors.append("ISCAM_PAYMENTS_ONLY_ACTIONS_FORBIDDEN")
        units = job.get("units", [])
        if not isinstance(units, list) or len(units) != 1 or not all(isinstance(u, str) and UNIT_CODE_RE.fullmatch(u.strip()) for u in units):
            errors.append("ISCAM_PAYMENTS_ONLY_EXACTLY_ONE_UNIT_REQUIRED")
        if not isinstance(job.get("fecha_inicio"), str) or not DATE_RE.fullmatch(job.get("fecha_inicio", "")):
            errors.append("ISCAM_PAYMENTS_ONLY_FECHA_INICIO_INVALID")
        if not isinstance(job.get("fecha_fin"), str) or not DATE_RE.fullmatch(job.get("fecha_fin", "")):
            errors.append("ISCAM_PAYMENTS_ONLY_FECHA_FIN_INVALID")
        dry_run = job.get("dry_run", True)
        if not isinstance(dry_run, bool):
            errors.append("ISCAM_PAYMENTS_ONLY_DRY_RUN_INVALID")
        if dry_run is False and job.get("confirm_payments_only_resync") is not True:
            errors.append("ISCAM_PAYMENTS_ONLY_CONFIRMATION_REQUIRED")
    elif mode == SERVER_REGISTRY_METADATA_UPDATE_MODE:
        if actions not in (None, []):
            errors.append("SERVER_REGISTRY_METADATA_UPDATE_ACTIONS_FORBIDDEN")
        for forbidden_field in ("sql", "command", "shell", "script", "path", "password", "secret", "username"):
            if job.get(forbidden_field) is not None:
                errors.append(f"SERVER_REGISTRY_METADATA_UPDATE_FORBIDDEN_FIELD:{forbidden_field}")
        server_id = str(job.get("server_id") or "").strip()
        if not re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", server_id):
            errors.append("SERVER_REGISTRY_METADATA_UPDATE_SERVER_ID_INVALID")
        database_name = str(job.get("database_name") or "").strip()
        disable_operations = job.get("disable_operations") is True
        if database_name and not re.fullmatch(r"[A-Za-z0-9_]{1,128}", database_name):
            errors.append("SERVER_REGISTRY_METADATA_UPDATE_DATABASE_NAME_INVALID")
        if not database_name and not disable_operations:
            errors.append("SERVER_REGISTRY_METADATA_UPDATE_CHANGE_REQUIRED")
        if job.get("confirm_server_registry_metadata_update") is not True:
            errors.append("SERVER_REGISTRY_METADATA_UPDATE_CONFIRMATION_REQUIRED")
        preflight_profile = str(job.get("preflight_audit_profile") or "").strip()
        post_profile = str(job.get("post_audit_profile") or "").strip()
        if not preflight_profile or not is_allowed_readonly_audit_profile(preflight_profile):
            errors.append("SERVER_REGISTRY_METADATA_UPDATE_PREFLIGHT_PROFILE_REQUIRED")
        if not post_profile or not is_allowed_readonly_audit_profile(post_profile):
            errors.append("SERVER_REGISTRY_METADATA_UPDATE_POST_PROFILE_REQUIRED")
        if job.get("preflight_checks") not in (None, []) or job.get("checks") not in (None, []):
            errors.append("SERVER_REGISTRY_METADATA_UPDATE_INLINE_SQL_FORBIDDEN")
    elif mode == API_LOCAL_HEALTH_TEST_MODE:
        if actions not in (None, []):
            errors.append("API_LOCAL_HEALTH_TEST_ACTIONS_FORBIDDEN")
        for forbidden_field in ("sql", "command", "shell", "script", "path", "url", "api_key", "password", "secret", "username"):
            if job.get(forbidden_field) is not None:
                errors.append(f"API_LOCAL_HEALTH_TEST_FORBIDDEN_FIELD:{forbidden_field}")
        connection_ids = job.get("connection_ids")
        uuid_re = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
        if (
            not isinstance(connection_ids, list)
            or not connection_ids
            or len(connection_ids) > 8
            or not all(isinstance(value, str) and uuid_re.fullmatch(value.strip()) for value in connection_ids)
            or len({value.strip().lower() for value in connection_ids}) != len(connection_ids)
        ):
            errors.append("API_LOCAL_HEALTH_TEST_CONNECTION_IDS_INVALID")
        if job.get("confirm_api_local_health_test") is not True:
            errors.append("API_LOCAL_HEALTH_TEST_CONFIRMATION_REQUIRED")
        preflight_profile = str(job.get("preflight_audit_profile") or "").strip()
        post_profile = str(job.get("post_audit_profile") or "").strip()
        if not preflight_profile or not is_allowed_readonly_audit_profile(preflight_profile):
            errors.append("API_LOCAL_HEALTH_TEST_PREFLIGHT_PROFILE_REQUIRED")
        if not post_profile or not is_allowed_readonly_audit_profile(post_profile):
            errors.append("API_LOCAL_HEALTH_TEST_POST_PROFILE_REQUIRED")
        if job.get("preflight_checks") not in (None, []) or job.get("checks") not in (None, []):
            errors.append("API_LOCAL_HEALTH_TEST_INLINE_SQL_FORBIDDEN")
    elif mode == WORKER_SQL_BACKFILL_DEVELOPMENT_MODE:
        if actions not in (None, []):
            errors.append("WORKER_SQL_BACKFILL_ACTIONS_FORBIDDEN")
        for forbidden_field in ("sql", "command", "shell", "script", "path"):
            if job.get(forbidden_field) is not None:
                errors.append(f"WORKER_SQL_BACKFILL_FORBIDDEN_FIELD:{forbidden_field}")
        if job.get("confirm_sql_backfill") is not True:
            errors.append("WORKER_SQL_BACKFILL_CONFIRMATION_REQUIRED")
        batch_size = job.get("batch_size", 200)
        if not isinstance(batch_size, int) or isinstance(batch_size, bool) or batch_size < 1 or batch_size > 1000:
            errors.append("WORKER_SQL_BACKFILL_BATCH_SIZE_INVALID")
        preflight_profile = str(job.get("preflight_audit_profile") or "").strip()
        post_profile = str(job.get("post_audit_profile") or "").strip()
        if not preflight_profile or not is_allowed_readonly_audit_profile(preflight_profile):
            errors.append("WORKER_SQL_BACKFILL_PREFLIGHT_PROFILE_REQUIRED")
        if not post_profile or not is_allowed_readonly_audit_profile(post_profile):
            errors.append("WORKER_SQL_BACKFILL_POST_PROFILE_REQUIRED")
        if job.get("preflight_checks") not in (None, []) or job.get("checks") not in (None, []):
            errors.append("WORKER_SQL_BACKFILL_INLINE_SQL_FORBIDDEN")
    elif mode == SQL_MIGRATION_DEVELOPMENT_MODE:
        if actions not in (None, []):
            errors.append("SQL_MIGRATION_ACTIONS_FORBIDDEN")
        for forbidden_field in ("sql", "command", "shell", "script", "path"):
            if job.get(forbidden_field) is not None:
                errors.append(f"SQL_MIGRATION_FORBIDDEN_FIELD:{forbidden_field}")
        migration_path = str(job.get("migration_path") or "")
        migration_parts = Path(migration_path).parts
        if (
            not safe_repo_path(migration_path)
            or len(migration_parts) < 4
            or migration_parts[:3] != ("backend", "database", "migrations")
            or not migration_path.lower().endswith(".sql")
        ):
            errors.append("SQL_MIGRATION_PATH_INVALID")
        migration_sha256 = str(job.get("migration_sha256") or "").lower()
        if not re.fullmatch(r"[0-9a-f]{64}", migration_sha256):
            errors.append("SQL_MIGRATION_SHA256_INVALID")
        if job.get("confirm_sql_migration") is not True:
            errors.append("SQL_MIGRATION_CONFIRMATION_REQUIRED")
        preflight_profile = str(job.get("preflight_audit_profile") or "").strip()
        post_profile = str(job.get("post_audit_profile") or "").strip()
        if not preflight_profile or not is_allowed_readonly_audit_profile(preflight_profile):
            errors.append("SQL_MIGRATION_PREFLIGHT_PROFILE_REQUIRED")
        if not post_profile or not is_allowed_readonly_audit_profile(post_profile):
            errors.append("SQL_MIGRATION_POST_PROFILE_REQUIRED")
        if job.get("preflight_checks") not in (None, []) or job.get("checks") not in (None, []):
            errors.append("SQL_MIGRATION_INLINE_SQL_FORBIDDEN")
    elif mode == FRONTEND_BUILD_CERTIFICATION_MODE:
        if actions not in (None, []):
            errors.append("FRONTEND_BUILD_CERTIFICATION_ACTIONS_FORBIDDEN")
    elif mode == SYNC_HISTORICAL_PARENT_MODE:
        if actions not in (None, []):
            errors.append("SYNC_HISTORICAL_PARENT_ACTIONS_FORBIDDEN")
        for forbidden_field in ("sql", "command", "shell", "script", "path"):
            if job.get(forbidden_field) is not None:
                errors.append(
                    f"SYNC_HISTORICAL_PARENT_FORBIDDEN_FIELD:{forbidden_field}"
                )
        parent_id = job.get("parent_sync_control_id")
        if not isinstance(parent_id, int) or isinstance(parent_id, bool) or parent_id < 1:
            errors.append("SYNC_HISTORICAL_PARENT_CONTROL_ID_INVALID")
        if job.get("confirm_sync_historical_parent") is not True:
            errors.append("SYNC_HISTORICAL_PARENT_CONFIRMATION_REQUIRED")
    elif mode == SYNC_HISTORICAL_ATOMIC_MODE:
        if actions not in (None, []):
            errors.append("SYNC_HISTORICAL_ATOMIC_ACTIONS_FORBIDDEN")
        for forbidden_field in ("sql", "command", "shell", "script", "path"):
            if job.get(forbidden_field) is not None:
                errors.append(
                    f"SYNC_HISTORICAL_ATOMIC_FORBIDDEN_FIELD:{forbidden_field}"
                )
        sync_control_id = job.get("sync_control_id")
        if not isinstance(sync_control_id, int) or isinstance(sync_control_id, bool) or sync_control_id < 1:
            errors.append("SYNC_HISTORICAL_ATOMIC_CONTROL_ID_INVALID")
        if job.get("confirm_sync_historical_atomic") is not True:
            errors.append("SYNC_HISTORICAL_ATOMIC_CONFIRMATION_REQUIRED")
    elif mode == MPRO_FULL_HISTORY_MODE:
        if actions not in (None, []):
            errors.append("MPRO_RESYNC_ACTIONS_FORBIDDEN")
        units = job.get("units", [])
        if not isinstance(units, list) or len(units) != 1 or not all(isinstance(u, str) and UNIT_CODE_RE.fullmatch(u.strip()) for u in units):
            errors.append("MPRO_RESYNC_EXACTLY_ONE_UNIT_REQUIRED")
        dry_run = job.get("dry_run", True)
        if not isinstance(dry_run, bool):
            errors.append("MPRO_RESYNC_DRY_RUN_INVALID")
        if dry_run is False and job.get("confirm_full_history_resync") is not True:
            errors.append("MPRO_RESYNC_CONFIRMATION_REQUIRED")
    elif mode == SOFTRESTAURANT_FULL_HISTORY_MODE:
        if actions not in (None, []):
            errors.append("SOFTRESTAURANT_RESYNC_ACTIONS_FORBIDDEN")
        units = job.get("units", [])
        if not isinstance(units, list) or len(units) > 32 or not all(isinstance(u, str) and UNIT_CODE_RE.fullmatch(u.strip()) for u in units):
            errors.append("SOFTRESTAURANT_RESYNC_UNITS_INVALID")
        dry_run = job.get("dry_run", True)
        if not isinstance(dry_run, bool):
            errors.append("SOFTRESTAURANT_RESYNC_DRY_RUN_INVALID")
        if dry_run is False and job.get("confirm_full_history_resync") is not True:
            errors.append("SOFTRESTAURANT_RESYNC_CONFIRMATION_REQUIRED")
    else:
        if not isinstance(actions, list) or not actions:
            errors.append("ACTIONS_REQUIRED")
        elif len(actions) > MAX_ACTIONS:
            errors.append("TOO_MANY_ACTIONS")
        else:
            for index, action in enumerate(actions, 1):
                errors.extend(validate_action(action, index, repo_root=repo_root))
    checks = job.get("checks", [{"type": "git_diff_check"}])
    if mode == "READ_ONLY_SQL":
        audit_profile = str(job.get("audit_profile") or "").strip()
        if audit_profile:
            checks = []
        elif not isinstance(checks, list) or not checks:
            errors.append("READ_ONLY_SQL_CHECK_REQUIRED")
        elif any(not isinstance(c, dict) or c.get("type") != "sql_readonly_audit" for c in checks):
            errors.append("READ_ONLY_SQL_ONLY_AUDIT_CHECKS_ALLOWED")
    elif mode == READ_ONLY_MODE:
        if not isinstance(checks, list) or not checks:
            errors.append("READ_ONLY_CHECK_REQUIRED")
        elif any(not isinstance(c, dict) or c.get("type") not in READ_ONLY_CHECKS for c in checks):
            errors.append("READ_ONLY_ONLY_NON_MUTATING_CHECKS_ALLOWED")
        if _expected_native_decision_requires_semantic_extract(job) and not _has_worker_result_semantic_extract(checks):
            errors.append("EXPECTED_NATIVE_DECISION_REQUIRES_WORKER_RESULT_SEMANTIC_EXTRACT")
    elif mode == COMERCIAL_RANGE_RESYNC_MODE:
        audit_profile = str(job.get("audit_profile") or "").strip()
        if audit_profile:
            if audit_profile != COMERCIAL_RANGE_AUDIT_PROFILE:
                errors.append("COMERCIAL_RANGE_RESYNC_AUDIT_PROFILE_INVALID")
            if job.get("checks") not in (None, []):
                errors.append("COMERCIAL_RANGE_RESYNC_AUDIT_PROFILE_WITH_INLINE_CHECKS_FORBIDDEN")
            checks = []
        elif not isinstance(checks, list) or not checks:
            errors.append("COMERCIAL_RANGE_RESYNC_AUDIT_REQUIRED")
        elif any(not isinstance(c, dict) or c.get("type") != "sql_readonly_audit" for c in checks):
            errors.append("COMERCIAL_RANGE_RESYNC_ONLY_SQL_AUDIT_ALLOWED")
    elif mode == COMERCIAL_OPEN_DAY_SYNC_MODE:
        audit_profile = str(job.get("audit_profile") or "").strip()
        if audit_profile:
            if audit_profile != COMERCIAL_OPEN_DAY_AUDIT_PROFILE:
                errors.append("COMERCIAL_OPEN_DAY_SYNC_AUDIT_PROFILE_INVALID")
            if job.get("checks") not in (None, []):
                errors.append("COMERCIAL_OPEN_DAY_SYNC_AUDIT_PROFILE_WITH_INLINE_CHECKS_FORBIDDEN")
            checks = []
        elif not isinstance(checks, list) or not checks:
            errors.append("COMERCIAL_OPEN_DAY_SYNC_AUDIT_REQUIRED")
        elif any(
            not isinstance(c, dict)
            or c.get("type") != "sql_readonly_audit"
            for c in checks
        ):
            errors.append("COMERCIAL_OPEN_DAY_SYNC_ONLY_SQL_AUDIT_ALLOWED")
    elif mode == ISCAM_DETAIL_BACKFILL_MODE:
        if not isinstance(checks, list) or not checks:
            errors.append("ISCAM_DETAIL_BACKFILL_AUDIT_REQUIRED")
        elif any(not isinstance(c, dict) or c.get("type") != "sql_readonly_audit" for c in checks):
            errors.append("ISCAM_DETAIL_BACKFILL_ONLY_SQL_AUDIT_ALLOWED")
    elif mode == ISCAM_PAYMENTS_ONLY_RESYNC_MODE:
        if not isinstance(checks, list) or not checks:
            errors.append("ISCAM_PAYMENTS_ONLY_AUDIT_REQUIRED")
        elif any(not isinstance(c, dict) or c.get("type") != "sql_readonly_audit" for c in checks):
            errors.append("ISCAM_PAYMENTS_ONLY_ONLY_SQL_AUDIT_ALLOWED")
    elif mode == SERVER_REGISTRY_METADATA_UPDATE_MODE:
        # Pre/post SQL audits are materialized exclusively from named profiles
        # in the mode-specific validation above; inline checks are forbidden.
        checks = []
    elif mode == WORKER_SQL_BACKFILL_DEVELOPMENT_MODE:
        checks = []
    elif mode == SQL_MIGRATION_DEVELOPMENT_MODE:
        # Pre/post SQL audits are materialized exclusively from named profiles
        # in the mode-specific validation above; inline checks are forbidden.
        checks = []
    elif mode == FRONTEND_BUILD_CERTIFICATION_MODE:
        if not isinstance(checks, list) or not checks:
            errors.append("FRONTEND_BUILD_CERTIFICATION_CHECK_REQUIRED")
        elif not any(isinstance(c, dict) and c.get("type") == "frontend_build" for c in checks):
            errors.append("FRONTEND_BUILD_CERTIFICATION_FRONTEND_BUILD_REQUIRED")
        elif any(not isinstance(c, dict) or c.get("type") not in {"frontend_build", "git_diff_check", "repository_contract_audit"} for c in checks):
            errors.append("FRONTEND_BUILD_CERTIFICATION_ONLY_ALLOWED_CHECKS")
    elif mode == SYNC_HISTORICAL_PARENT_MODE:
        audit_profile = str(job.get("audit_profile") or "").strip()
        if audit_profile != SYNC_HISTORICAL_PARENT_AUDIT_PROFILE:
            errors.append("SYNC_HISTORICAL_PARENT_AUDIT_PROFILE_INVALID")
        if job.get("checks") not in (None, []):
            errors.append("SYNC_HISTORICAL_PARENT_INLINE_CHECKS_FORBIDDEN")
        checks = []
    elif mode == SYNC_HISTORICAL_ATOMIC_MODE:
        audit_profile = str(job.get("audit_profile") or "").strip()
        if audit_profile != SYNC_HISTORICAL_ATOMIC_AUDIT_PROFILE:
            errors.append("SYNC_HISTORICAL_ATOMIC_AUDIT_PROFILE_INVALID")
        if job.get("checks") not in (None, []):
            errors.append("SYNC_HISTORICAL_ATOMIC_INLINE_CHECKS_FORBIDDEN")
        checks = []
    elif mode == MPRO_FULL_HISTORY_MODE:
        if not isinstance(checks, list) or not checks:
            errors.append("MPRO_RESYNC_AUDIT_REQUIRED")
        elif any(not isinstance(c, dict) or c.get("type") != "sql_readonly_audit" for c in checks):
            errors.append("MPRO_RESYNC_ONLY_SQL_AUDIT_ALLOWED")
    elif mode == SOFTRESTAURANT_FULL_HISTORY_MODE:
        if not isinstance(checks, list) or not checks:
            errors.append("SOFTRESTAURANT_RESYNC_AUDIT_REQUIRED")
        elif any(not isinstance(c, dict) or c.get("type") != "sql_readonly_audit" for c in checks):
            errors.append("SOFTRESTAURANT_RESYNC_ONLY_SQL_AUDIT_ALLOWED")
    if not isinstance(checks, list):
        errors.append("CHECKS_MUST_BE_LIST")
    else:
        for index, check in enumerate(checks, 1):
            errors.extend(validate_check(check, index))
    return errors


def _git_read_blob(repo_root: Path, ref: str, relative: str) -> bytes | None:
    exists = subprocess.run(
        ["git", "-C", str(repo_root), "cat-file", "-e", f"{ref}:{relative}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if exists.returncode != 0:
        return None
    blob = subprocess.run(
        ["git", "-C", str(repo_root), "cat-file", "-p", f"{ref}:{relative}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if blob.returncode != 0:
        raise RuntimeError(f"GIT_BLOB_READ_FAILED:{relative}")
    return blob.stdout


def _check_added_whitespace(relative: str, before_raw: bytes | None, after_raw: bytes) -> list[str]:
    errors: list[str] = []
    before_text = before_raw.decode("utf-8", errors="replace") if before_raw is not None else ""
    after_text = after_raw.decode("utf-8", errors="replace")
    if before_raw is not None and before_text == after_text:
        return errors

    before_lines = before_text.splitlines(keepends=True)
    after_lines = after_text.splitlines(keepends=True)
    diff = list(
        difflib.unified_diff(
            before_lines,
            after_lines,
            fromfile=f"a/{relative}",
            tofile=f"b/{relative}",
            n=0,
        )
    )
    new_line_no = 0
    for line in diff:
        if line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            if m:
                new_line_no = int(m.group(1))
            continue
        if line.startswith("+++") or line.startswith("---") or line.startswith("-"):
            continue
        if line.startswith("+"):
            body = line[1:].rstrip("\r\n")
            if body.endswith(" ") or body.endswith("\t"):
                errors.append(f"PREFLIGHT_WHITESPACE_ERROR:{relative}:L{new_line_no}:TRAILING_WHITESPACE")
            elif re.match(r"^ +\t", body):
                errors.append(f"PREFLIGHT_WHITESPACE_ERROR:{relative}:L{new_line_no}:SPACE_BEFORE_TAB")
            elif body.startswith("<<<<<<< ") or body.startswith(">>>>>>> ") or body == "=======":
                errors.append(f"PREFLIGHT_WHITESPACE_ERROR:{relative}:L{new_line_no}:CONFLICT_MARKER")
            new_line_no += 1

    if after_text.endswith("\n\n") and not before_text.endswith("\n\n"):
        errors.append(f"PREFLIGHT_WHITESPACE_ERROR:{relative}:EOF:NEW_BLANK_LINE_AT_EOF")

    return errors


def _check_file_syntax(relative: str, after_raw: bytes) -> list[str]:
    suffix = Path(relative).suffix.lower()
    if suffix == ".py":
        try:
            ast.parse(after_raw.decode("utf-8"), filename=relative)
        except (SyntaxError, UnicodeDecodeError) as exc:
            lineno = getattr(exc, "lineno", 0) or 0
            return [f"PREFLIGHT_PYTHON_SYNTAX_ERROR:{relative}:L{lineno}"]
    elif suffix == ".sh":
        chk = subprocess.run(
            ["bash", "-n"],
            input=after_raw,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if chk.returncode != 0:
            return [f"PREFLIGHT_BASH_SYNTAX_ERROR:{relative}"]
    return []


def validate_prepublish_contract(
    job: Any,
    *,
    repo_root: Path | None = None,
    base_ref: str | None = None,
) -> list[str]:
    """Canonical pre-publication validator with full Dispatcher contract parity.

    Runs stateless schema/action validation plus read-only base_sha/HEAD verification
    (expected_sha256, source_sha256, CORE_GROWTH, large shrink, exact replacement counts,
    whitespace parity, and Python/Bash syntax) before any request is enqueued.
    """
    root = Path(repo_root).resolve() if repo_root is not None else ROOT
    errors = validate(job, repo_root=root)
    if errors or not isinstance(job, dict):
        return errors

    actions = job.get("actions")
    if not isinstance(actions, list) or not actions:
        return errors

    ref = str(base_ref or job.get("base_sha") or "HEAD").strip()

    commit_check = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if commit_check.returncode != 0:
        return [f"BASE_SHA_NOT_FOUND:{ref}"]

    original_blobs: dict[str, bytes | None] = {}
    virtual_blobs: dict[str, bytes | None] = {}

    def _current_blob(relative: str) -> bytes | None:
        if relative not in virtual_blobs:
            blob = _git_read_blob(root, ref, relative)
            original_blobs[relative] = blob
            virtual_blobs[relative] = blob
        return virtual_blobs[relative]

    for index, action in enumerate(actions, 1):
        prefix = f"ACTION_{index}"
        kind = str(action.get("type") or "")
        relative = str(action.get("path") or "")
        repo_path = Path(relative)

        try:
            current = _current_blob(relative)
        except Exception:
            errors.append(f"{prefix}_BASE_BLOB_READ_FAILED:{relative}")
            continue

        if (
            kind == "write_file"
            and repo_path.parts[:2] == ("backend", "core")
            and current is None
        ):
            errors.append(f"{prefix}_CORE_GROWTH_FORBIDDEN:{relative}")
            continue

        if is_v2_mutation_action(action):
            if current is None:
                errors.append(f"{prefix}_MUTATION_TARGET_MISSING:{relative}")
                continue
            try:
                new_raw, _ = preview_mutation(current, action)
                virtual_blobs[relative] = new_raw
            except Exception as exc:
                errors.append(f"{prefix}_{exc}:{relative}")
            continue

        expected_sha = action.get("expected_sha256")
        if expected_sha is not None:
            if current is None:
                errors.append(f"{prefix}_EXPECTED_FILE_MISSING:{relative}")
                continue
            actual_sha = hashlib.sha256(current).hexdigest()
            if actual_sha != expected_sha:
                errors.append(f"{prefix}_EXPECTED_SHA256_MISMATCH:{relative}")
                continue

        if kind == "replace_text":
            if current is None:
                errors.append(f"{prefix}_REPLACE_TARGET_MISSING:{relative}")
                continue
            old = action["old"]
            new = action["new"]
            expected_count = int(action.get("expected_count", 1))
            text = current.decode("utf-8")
            actual_count = text.count(old)
            if actual_count != expected_count:
                errors.append(
                    f"{prefix}_REPLACE_COUNT_MISMATCH:{relative}:expected={expected_count}:actual={actual_count}"
                )
                continue
            virtual_blobs[relative] = text.replace(old, new).encode("utf-8")
        elif kind == "write_file":
            content = action["content"]
            new_raw = content.encode("utf-8")
            if current is not None:
                if "expected_sha256" not in action:
                    errors.append(f"{prefix}_WRITE_EXISTING_REQUIRES_EXPECTED_SHA256:{relative}")
                    continue
                current_size = len(current)
                new_size = len(new_raw)
                if current_size >= 4096 and new_size < int(current_size * 0.75):
                    errors.append(
                        f"{prefix}_WRITE_FILE_LARGE_SHRINK_BLOCKED:{relative}:current={current_size}:new={new_size}"
                    )
                    continue
            virtual_blobs[relative] = new_raw
        elif kind == "delete_file":
            if current is None:
                errors.append(f"{prefix}_DELETE_TARGET_MISSING:{relative}")
                continue
            virtual_blobs[relative] = None

    if errors:
        return errors

    for relative, after_raw in virtual_blobs.items():
        if after_raw is None:
            continue
        before_raw = original_blobs.get(relative)
        if before_raw == after_raw:
            continue
        errors.extend(_check_added_whitespace(relative, before_raw, after_raw))
        errors.extend(_check_file_syntax(relative, after_raw))

    return errors


def queue_files() -> list[str]:
    remote = resolve_queue_remote()
    git("fetch", "--quiet", remote, f"+{QUEUE_BRANCH}:{QUEUE_REF}")
    listing = git(
        "ls-tree", "-r", "--name-only", QUEUE_REF, "worker_queue/inbox"
    )
    return [
        line.strip()
        for line in listing.stdout.splitlines()
        if line.strip().startswith("worker_queue/inbox/") and line.strip().endswith(".json")
    ]


def read_remote(path: str) -> str:
    return git("show", f"{QUEUE_REF}:{path}").stdout


def _read_json_file(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


_SLOT_ALREADY_CLAIMED_BLOCKER = (
    "dispatcher_exception:SlotRuntimeError:SLOT_ALREADY_CLAIMED"
)
_NEEDS_FAST_FORWARD_REFRESH_BLOCKER = (
    "dispatcher_exception:RuntimeError:NEEDS_FAST_FORWARD_REFRESH"
)
_GIT_WORKTREE_NOT_CLEAN_BLOCKER = (
    "dispatcher_exception:RuntimeError:GIT_WORKTREE_NOT_CLEAN"
)
_PREEXECUTION_INFRASTRUCTURE_RETRY_CONTRACT = {
    "BLOCKED": {_SLOT_ALREADY_CLAIMED_BLOCKER},
    "GIT_DIVERGENCE_BLOCKED": {_NEEDS_FAST_FORWARD_REFRESH_BLOCKER},
    "GIT_WORKTREE_NOT_CLEAN": {_GIT_WORKTREE_NOT_CLEAN_BLOCKER},
}


_PREEXECUTION_WORKTREE_RETRY_MAX_AGE_SECONDS = int(
    os.environ.get(
        "EDARSAHUB_PREEXECUTION_WORKTREE_RETRY_MAX_AGE_SECONDS",
        "14400",
    )
)


def _worktree_clean_retry_ready(
    name: str,
    result: dict[str, Any],
) -> bool:
    if RESULTS != STATE / "results":
        return True
    try:
        from tools.mirror_sync.git_divergence_guard import _status_counts
    except ModuleNotFoundError:
        from git_divergence_guard import _status_counts
    try:
        counts = _status_counts(ROOT)
    except Exception:
        return False
    if counts.get("worktree_dirty") is not False:
        return False

    now_ts = datetime.now(timezone.utc).timestamp()
    preferred_path = STATE / "runtime" / "preferred_job.json"
    preferred = _read_json_file(preferred_path)
    preferred_id = str(preferred.get("job_id") or "").strip()
    try:
        expires_at = float(preferred.get("expires_at_epoch") or 0)
    except (TypeError, ValueError):
        expires_at = 0.0
    if preferred_id == Path(name).stem and expires_at > now_ts:
        return True

    completed_raw = str(result.get("completed_at_utc") or "").strip()
    if completed_raw:
        try:
            completed_dt = datetime.fromisoformat(
                completed_raw.replace("Z", "+00:00")
            )
            age_seconds = max(0.0, now_ts - completed_dt.timestamp())
            if age_seconds <= _PREEXECUTION_WORKTREE_RETRY_MAX_AGE_SECONDS:
                return True
        except ValueError:
            pass
    return False


def _preexecution_retry_history_matches(name: str) -> list[Path]:
    stem = Path(name).stem
    return sorted(
        REJECTED_HISTORY.glob(
            f"{stem}.*.preexecution-retry.json"
        )
    )


def preexecution_infrastructure_retry_decision(
    name: str,
) -> dict[str, Any]:
    result_path = RESULTS / name
    if not result_path.is_file():
        return {
            "present": False,
            "allowed": False,
        }

    result = _read_json_file(result_path)
    blockers = result.get("blockers")
    status = str(result.get("status") or "").strip()
    allowed_blockers = _PREEXECUTION_INFRASTRUCTURE_RETRY_CONTRACT.get(
        status,
        set(),
    )
    history = _preexecution_retry_history_matches(name)

    retryable_shape = (
        result.get("certification") == "NOT_CERTIFIED"
        and result.get("percent_complete") == 0
        and result.get("production_touched") is False
        and isinstance(blockers, list)
        and len(blockers) == 1
        and blockers[0] in allowed_blockers
    )
    worktree_ready = (
        _worktree_clean_retry_ready(name, result)
        if status == "GIT_WORKTREE_NOT_CLEAN"
        else True
    )
    allowed = retryable_shape and not history and worktree_ready

    return {
        "present": True,
        "allowed": allowed,
        "result_path": str(result_path),
        "status": status,
        "blockers": blockers,
        "retry_history": [str(path) for path in history],
        "reason": (
            "PREEXECUTION_INFRASTRUCTURE_RETRY_ALLOWED"
            if allowed
            else (
                "PREEXECUTION_INFRASTRUCTURE_RETRY_LIMIT_REACHED"
                if retryable_shape and history
                else "RESULT_TERMINAL"
            )
        ),
    }


def archive_preexecution_retry_evidence(
    name: str,
    decision: dict[str, Any],
) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    archive = (
        REJECTED_HISTORY
        / f"{Path(name).stem}.{stamp}.preexecution-retry.json"
    )
    payload = {
        "schema": "edarsahub.worker-preexecution-retry-evidence.v1",
        "job_id": Path(name).stem,
        "retry_count": 1,
        "previous_result": _read_json_file(RESULTS / name),
        "previous_rejection": (
            _read_json_file(REJECTED / name)
            if (REJECTED / name).is_file()
            else None
        ),
        "previous_rejection_raw": (
            (REJECTED / f"{name}.raw").read_text(
                encoding="utf-8",
                errors="replace",
            )
            if (REJECTED / f"{name}.raw").is_file()
            else None
        ),
        "decision": {
            "status": decision.get("status"),
            "blockers": decision.get("blockers"),
            "reason": decision.get("reason"),
        },
        "archived_at_utc": datetime.now(timezone.utc).isoformat(),
        "production_touched": False,
    }
    archive.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return archive


def already_claimed(name: str) -> bool:
    # worker_queue/inbox is immutable audit history. PENDING, PROCESSING and
    # DONE remain terminal/active claims. RESULTS is terminal except for a
    # single bounded retry of an explicitly allowlisted pre-execution
    # infrastructure blocker.
    if any(
        (folder / name).exists()
        for folder in (PENDING, PROCESSING, DONE)
    ):
        return True

    result_retry = preexecution_infrastructure_retry_decision(name)
    if result_retry["present"]:
        return not result_retry["allowed"]

    return False


def rejected_correction_retry_decision(name: str, raw: str, job: dict[str, Any]) -> dict[str, Any]:
    rejection_path = REJECTED / name
    if not rejection_path.exists():
        return {"present": False, "allowed": True}
    raw_path = REJECTED / f"{name}.raw"
    if not raw_path.is_file():
        return {"present": True, "allowed": False, "reason": "REJECTED_RETRY_RAW_EVIDENCE_MISSING"}
    previous_raw = raw_path.read_text(encoding="utf-8")
    if previous_raw == raw:
        return {"present": True, "allowed": False, "reason": "REJECTED_REQUEST_UNCHANGED"}
    rejection = _read_json_file(rejection_path)
    reasons = {str(value) for value in (rejection.get("reasons") or [])}
    if not reasons or not reasons.issubset(CORRECTABLE_REJECTION_REASONS):
        return {"present": True, "allowed": False, "reason": "REJECTED_REASON_NOT_CORRECTABLE", "previous_reasons": sorted(reasons)}
    if list(REJECTED_HISTORY.glob(f"{Path(name).stem}.*.json")):
        return {"present": True, "allowed": False, "reason": "REJECTED_CORRECTION_RETRY_LIMIT_REACHED"}
    try:
        previous_job = json.loads(previous_raw)
    except json.JSONDecodeError:
        return {"present": True, "allowed": False, "reason": "REJECTED_RETRY_PREVIOUS_JSON_INVALID"}
    if not isinstance(previous_job, dict):
        return {"present": True, "allowed": False, "reason": "REJECTED_RETRY_PREVIOUS_JOB_INVALID"}
    keys = set(previous_job) | set(job)
    changed_fields = sorted(key for key in keys if previous_job.get(key) != job.get(key))
    if not changed_fields:
        return {"present": True, "allowed": False, "reason": "REJECTED_REQUEST_UNCHANGED"}
    if set(changed_fields) - CORRECTABLE_REJECTION_FIELDS:
        return {"present": True, "allowed": False, "reason": "REJECTED_RETRY_SCOPE_CHANGED", "changed_fields": changed_fields}
    if job.get("human_summary_language") != "es":
        return {"present": True, "allowed": False, "reason": "REJECTED_RETRY_CORRECTION_INVALID", "changed_fields": changed_fields}
    return {
        "present": True,
        "allowed": True,
        "reason": "REJECTED_CONTRACT_CORRECTION_ALLOWED",
        "previous_reasons": sorted(reasons),
        "corrected_fields": changed_fields,
    }


def archive_rejection_for_retry(name: str) -> dict[str, str]:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    rejection_path = REJECTED / name
    raw_path = REJECTED / f"{name}.raw"
    archived_rejection = REJECTED_HISTORY / f"{Path(name).stem}.{stamp}.json"
    archived_raw = REJECTED_HISTORY / f"{Path(name).stem}.{stamp}.json.raw"
    os.replace(rejection_path, archived_rejection)
    os.replace(raw_path, archived_raw)
    return {
        "rejection": str(archived_rejection),
        "raw": str(archived_raw),
    }


def write_rejection(source: str, reason: list[str], raw: str = "") -> None:
    name = Path(source).name
    payload = {
        "schema": "edarsahub.worker-rejection.v2",
        "job_id": Path(source).stem,
        "source": source,
        "status": "REJECTED",
        "reasons": reason,
        "summary_es": "El worker recibio la orden de ChatGPT, pero la rechazo porque el contrato determinista no es valido. Consulta 'reasons' para conocer el motivo exacto.",
        "received_at_utc": datetime.now(timezone.utc).isoformat(),
        "production_touched": False,
    }
    (REJECTED / name).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if raw:
        (REJECTED / f"{name}.raw").write_text(raw, encoding="utf-8")


def receive() -> int:
    ensure_dirs()
    accepted = rejected = skipped = 0
    for path in queue_files():
        name = Path(path).name
        result_retry = preexecution_infrastructure_retry_decision(name)
        if already_claimed(name):
            skipped += 1
            continue
        raw = read_remote(path)
        try:
            job = json.loads(raw)
        except json.JSONDecodeError:
            if (REJECTED / name).exists():
                skipped += 1
                continue
            write_rejection(path, ["INVALID_JSON"], raw)
            rejected += 1
            continue

        if result_retry.get("allowed"):
            # Preserve prior RESULTS/REJECTED evidence in place. This retry is
            # not a contract-correction retry and must not archive/delete it.
            retry_decision = {
                "present": False,
                "allowed": True,
            }
        else:
            retry_decision = rejected_correction_retry_decision(name, raw, job)

        if retry_decision.get("present") and not retry_decision.get("allowed"):
            skipped += 1
            continue
        errors = validate(job)
        if errors:
            if retry_decision.get("present"):
                skipped += 1
                continue
            write_rejection(path, errors, raw)
            rejected += 1
            continue

        requester_authorization = {
            "allowed": True,
            "reason": "LEGACY_REQUESTER_NOT_ENFORCED",
        }
        if job.get("requester") is not None:
            try:
                try:
                    from tools.mirror_sync.worker_requester_rbac import (
                        authorize_requester,
                    )
                except ModuleNotFoundError:
                    from worker_requester_rbac import authorize_requester
                requester_authorization = authorize_requester(job.get("requester"))
            except Exception:
                requester_authorization = {
                    "allowed": False,
                    "reason": "REQUESTER_RBAC_RUNTIME_ERROR",
                }
            if not requester_authorization.get("allowed"):
                write_rejection(
                    path,
                    [f"REQUESTER_RBAC_DENIED:{requester_authorization.get('reason', 'UNKNOWN')}"],
                    raw,
                )
                rejected += 1
                continue

        retry_archive = None
        if retry_decision.get("present"):
            retry_archive = archive_rejection_for_retry(name)
        envelope = {
            "received_at_utc": datetime.now(timezone.utc).isoformat(),
            "queue_branch": QUEUE_BRANCH,
            "queue_path": path,
            "requester_authorization": requester_authorization,
            "job": job,
        }
        if result_retry.get("allowed"):
            retry_archive = archive_preexecution_retry_evidence(
                name,
                result_retry,
            )
            envelope["_worker_preexecution_retry"] = {
                "same_job_id": True,
                "retry_count": 1,
                "previous_result_path": result_retry.get("result_path"),
                "previous_status": result_retry.get("status"),
                "previous_blockers": result_retry.get("blockers"),
                "archived_evidence": str(retry_archive),
                "evidence_preserved": True,
            }
        if retry_decision.get("present"):
            envelope["_worker_rejected_correction_retry"] = {
                "retry_count": 1,
                "previous_reasons": retry_decision.get("previous_reasons", []),
                "corrected_fields": retry_decision.get("corrected_fields", []),
                "archived_evidence": retry_archive,
            }
        (PENDING / name).write_text(json.dumps(envelope, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        accepted += 1
    print(f"UNIVERSAL_QUEUE_ACCEPTED={accepted}")
    print(f"UNIVERSAL_QUEUE_REJECTED={rejected}")
    print(f"UNIVERSAL_QUEUE_SKIPPED={skipped}")
    return 0


def status() -> int:
    ensure_dirs()
    print(f"UNIVERSAL_QUEUE_PENDING={len(list(PENDING.glob('*.json')))}")
    print(f"UNIVERSAL_QUEUE_PROCESSING={len(list(PROCESSING.glob('*.json')))}")
    print(f"UNIVERSAL_QUEUE_REJECTED={len(list(REJECTED.glob('*.json')))}")
    print(f"UNIVERSAL_QUEUE_DONE={len(list(DONE.glob('*.json')))}")
    print(f"UNIVERSAL_QUEUE_RESULTS={len(list(RESULTS.glob('*.json')))}")
    return 0


def main() -> int:
    command = sys.argv[1] if len(sys.argv) > 1 else "receive"
    if command == "receive":
        return receive()
    if command == "status":
        return status()
    print("usage: universal_job_bridge.py [receive|status]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
