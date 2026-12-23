"""
Contrato del Universal Worker Console + Repositorio SQL Canónico (SOLO LECTURA).

GATE-M2 (Cierre M-08):
- Fuente de verdad histórica y operativa: SQL Server EDARSAHUB (tablas certificadas GATE-M1
  dbo.Sys_Worker_Jobs, dbo.Sys_Worker_Incidents, dbo.Sys_Worker_RecoveryEvents,
  dbo.Sys_Worker_Capabilities) vía conexión read-only fail-closed (HRLectura).
- Intérprete canónico: delega a tools.mirror_sync.worker_result_status y
  tools.mirror_sync.worker_result_integrity (sin lógica heurística paralela).
- No escribe archivos, no ejecuta DDL/DML, no consulta MongoDB, no toca Producción.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.sql_first.db import fetch_all_dict_readonly, fetch_one_dict_readonly
from tools.mirror_sync.worker_result_integrity import validate_terminal_result_payload
from tools.mirror_sync.worker_result_reader import read_canonical_result
from tools.mirror_sync.worker_result_status import build_differentiated_evidence

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[3]
REQUESTS_DIR = REPO_ROOT / "worker" / "requests"
QUEUE_ROOT = REPO_ROOT / ".git" / "universal-worker-queue"

LIFECYCLE_STATES: List[str] = [
    "pending",
    "processing",
    "results",
    "done",
    "published",
    "rejected",
]

SCHEMA_ID = "edarsahub.worker-job.v2"
VALID_MODES = {"READ_ONLY", "MUTATION", "FRONTEND_BUILD_CERTIFICATION", "OPERATIONAL"}

CANONICAL_LIFECYCLE_STAGES = frozenset(
    {
        "DRAFT",
        "SUBMITTED",
        "INTEGRATED",
        "CERTIFIED",
        "ACTIVE_IN_PREVIEW",
        "BLOCKED",
        "FAILED",
        "REJECTED",
        "INVALID",
    }
)

_CERTIFIED_VALUES = frozenset(
    {
        "CERTIFIED",
        "CERTIFIED_READ_ONLY",
        "CERTIFIED_OPERATIONAL",
        "CERTIFIED_FRONTEND_BUILD",
    }
)

_FAIL_STATUSES = frozenset({"FAILED", "BLOCKED", "REJECTED", "INVALID", "ERROR"})


class WorkerConsoleSqlError(RuntimeError):
    """Error fail-closed al consultar las tablas canónicas dbo.Sys_Worker_* en SQL Server."""


def state_dir(state: str) -> Optional[Path]:
    """Devuelve el Path de una carpeta de estado válida de la cola local, o None."""
    if state == "requests":
        return REQUESTS_DIR
    if state == "runtime":
        return QUEUE_ROOT / "runtime"
    if state in LIFECYCLE_STATES:
        return QUEUE_ROOT / state
    return None


def _safe_json(path: Path) -> Optional[Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None


def _parse_marker(text: str) -> Optional[Dict[str, Any]]:
    """Los archivos de published/ son marcadores 'clave=valor' por línea."""
    out: Dict[str, Any] = {}
    for line in text.splitlines():
        line = line.strip()
        if "=" in line and not line.startswith("{"):
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip()
    return out or None


def read_json_file(path: Path) -> Optional[Any]:
    doc = _safe_json(path)
    if doc is not None:
        return doc
    try:
        return _parse_marker(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None


def extract_job(doc: Any) -> Dict[str, Any]:
    """Un archivo puede ser el job directo o un envoltorio {'job': {...}}."""
    if isinstance(doc, dict) and isinstance(doc.get("job"), dict):
        return doc["job"]
    if isinstance(doc, dict):
        return doc
    return {}


def validate_job(doc: Any) -> Dict[str, Any]:
    """Valida el contrato edarsahub.worker-job.v2 en memoria SIN escribir nada."""
    errors: List[str] = []
    warnings: List[str] = []
    job = extract_job(doc)

    if job.get("schema") != SCHEMA_ID:
        errors.append(f"schema debe ser '{SCHEMA_ID}'")
    if not job.get("job_id"):
        errors.append("job_id es obligatorio")
    mode = job.get("mode")
    if mode not in VALID_MODES:
        errors.append(f"mode debe ser uno de {sorted(VALID_MODES)}")
    if not job.get("objective"):
        warnings.append("objective vacío")

    actions = job.get("actions", None)
    if mode == "READ_ONLY" and actions not in ([], None):
        errors.append("READ_ONLY debe tener actions=[] (sin mutaciones)")
    if job.get("production_allowed", False) is True:
        errors.append("production_allowed=true no está permitido (No tocar Producción)")

    tgt = job.get("target_branch")
    if tgt and str(tgt).lower() in {"main", "master", "produccion", "production", "prod", "edarsahub_produccion"}:
        errors.append(f"target_branch '{tgt}' apunta a Producción (prohibido)")

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "job_id": job.get("job_id"),
        "mode": mode,
        "schema": job.get("schema"),
    }


def _parse_blockers(raw: Any) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(item) for item in raw if item is not None and str(item).strip()]
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(item) for item in parsed if item is not None and str(item).strip()]
        except Exception:
            pass
        return [text]
    return [str(raw)]


def interpret_result(doc: Any) -> Dict[str, Any]:
    """Interpreta un resultado delegando al contrato canónico worker_result_status.

    Elimina heurísticas paralelas y separa explícitamente SUBMITTED / INTEGRATED /
    CERTIFIED / ACTIVE_IN_PREVIEW sin inventar validación operativa en Preview.
    """
    root = doc if isinstance(doc, dict) else {}
    job_id = str(root.get("job_id") or extract_job(root).get("job_id") or "").strip() or None

    certification = root.get("certification")
    cert_upper = str(certification or "").strip().upper()
    quality_gate = root.get("quality_gate")
    qg_upper = str(quality_gate or "").strip().upper()
    status_upper = str(root.get("status") or "").strip().upper()
    blockers = _parse_blockers(root.get("blockers"))
    blocker_count = len(blockers)
    production_touched = root.get("production_touched")

    files_changed = root.get("files_changed")
    if isinstance(files_changed, list):
        files_count: Optional[int] = len(files_changed)
    elif isinstance(files_changed, int) and not isinstance(files_changed, bool):
        files_count = files_changed
    else:
        files_count = None

    commit_sha = (
        root.get("certified_source_sha")
        or root.get("development_sha")
        or root.get("candidate_sha")
        or root.get("commit_sha")
    )

    terminal_valid = False
    if root and job_id:
        try:
            validate_terminal_result_payload(root, expected_job_id=job_id)
            terminal_valid = True
        except ValueError:
            terminal_valid = False
    elif cert_upper in _CERTIFIED_VALUES and qg_upper == "PASS" and blocker_count == 0 and production_touched is not True:
        # Compatibilidad con resultados parciales o tests unitarios mínimos
        terminal_valid = True

    diff_ev = build_differentiated_evidence(
        root,
        job_id=job_id or "UNKNOWN",
        terminal_valid=terminal_valid,
        commit_sha=str(commit_sha) if commit_sha else None,
        preview_evidence=root.get("operational_validation") if isinstance(root.get("operational_validation"), dict) else None,
    )

    if (
        production_touched is True
        or blocker_count > 0
        or qg_upper in _FAIL_STATUSES
        or status_upper in _FAIL_STATUSES
        or cert_upper in {"NOT_CERTIFIED", "REJECTED", "INVALID"}
    ):
        verdict = "FAIL"
    elif cert_upper in _CERTIFIED_VALUES and (qg_upper in {"PASS", ""} or qg_upper == "PASS"):
        verdict = "PASS"
    elif cert_upper == "PENDING_AUDIT_EVIDENCE":
        verdict = "PENDING"
    else:
        verdict = "UNKNOWN"

    return {
        "verdict": verdict,
        "certification": certification,
        "quality_gate": quality_gate,
        "status": root.get("status"),
        "tests": root.get("tests"),
        "reconciliation_status": root.get("reconciliation_status"),
        "percent_complete": root.get("percent_complete"),
        "lifecycle_stage": diff_ev["lifecycle_stage"],
        "code_certified": diff_ev["code_certified"],
        "operational_validated": diff_ev["operational_validated"],
        "operational_validation_status": diff_ev["operational_validation_status"],
        "evidence_breakdown": diff_ev["evidence_breakdown"],
        "blockers": blockers,
        "blockers_explained": [explain_blocker_plain_es(b) for b in blockers],
        "blocker_count": blocker_count,
        "production_touched": production_touched,
        "files_changed": files_changed if isinstance(files_changed, list) else None,
        "files_changed_count": files_count,
        "development_commit_sha": commit_sha,
        "published_result_commit_sha": root.get("published_result_commit"),
        "result_sha256": root.get("published_result_sha256") or root.get("result_sha256"),
        "attestation_sha256": root.get("attestation_sha256"),
        "summary_es": root.get("summary_es"),
        "next_allowed_step": root.get("next_allowed_step"),
        "job_id": job_id,
    }


# =============================================================================
# REPOSITORIO SQL CANÓNICO SOLO LECTURA (dbo.Sys_Worker_* vía HRLectura)
# =============================================================================

def _json_safe_value(val: Any) -> Any:
    if isinstance(val, datetime):
        if val.tzinfo is None:
            return val.replace(tzinfo=timezone.utc).isoformat()
        return val.astimezone(timezone.utc).isoformat()
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace")
    return val


def _serialize_job_row(row: Dict[str, Any]) -> Dict[str, Any]:
    clean = {k: _json_safe_value(v) for k, v in row.items()}
    blockers = _parse_blockers(clean.get("BlockersJson"))
    stage = str(clean.get("LifecycleStage") or "SUBMITTED").upper()
    cert = str(clean.get("CertificationStatus") or "NOT_CERTIFIED").upper()
    op_status = str(clean.get("OperationalValidationStatus") or "PENDING_PREVIEW_VALIDATION").upper()
    preview_activated = bool(clean.get("PreviewActivated"))
    code_certified = cert in _CERTIFIED_VALUES
    operational_validated = preview_activated and op_status in {"ACTIVE_IN_PREVIEW", "VALIDATED_IN_PREVIEW"}

    return {
        "job_id": clean.get("JobID"),
        "schema_version": clean.get("SchemaVersion"),
        "source_job_id": clean.get("SourceJobID"),
        "project_id": clean.get("ProjectID"),
        "bounded_context": clean.get("BoundedContext"),
        "capability_code": clean.get("CapabilityCode"),
        "mode": clean.get("Mode"),
        "objective": clean.get("Objective"),
        "priority_class": clean.get("PriorityClass"),
        "requester_usuario_id": clean.get("RequesterUsuarioID"),
        "requester_email": clean.get("RequesterEmail"),
        "requester_source": clean.get("RequesterSource"),
        "owner_agent_or_dev": clean.get("OwnerAgentOrDev"),
        "chain_id": clean.get("ChainID"),
        "gate_id": clean.get("GateID"),
        "depends_on_job_id": clean.get("DependsOnJobID"),
        "lifecycle_stage": stage,
        "execution_status": clean.get("ExecutionStatus"),
        "quality_gate": clean.get("QualityGate"),
        "tests_status": clean.get("TestsStatus"),
        "integration_status": clean.get("IntegrationStatus"),
        "git_sync_status": clean.get("GitSyncStatus"),
        "certification_status": cert,
        "code_certified": code_certified,
        "operational_validation_status": op_status,
        "preview_activated": preview_activated,
        "operational_validated": operational_validated,
        "operational_tests": clean.get("OperationalTests"),
        "functional_result": clean.get("FunctionalResult"),
        "terminal_result_valid": bool(clean.get("TerminalResultValid")),
        "percent_complete": int(clean.get("PercentComplete") or 0),
        "development_commit_sha": clean.get("DevelopmentCommitSHA"),
        "published_result_commit_sha": clean.get("PublishedResultCommitSHA"),
        "result_sha256": clean.get("ResultSHA256"),
        "attestation_sha256": clean.get("AttestationSHA256"),
        "production_touched": bool(clean.get("ProductionTouched")),
        "recovery_attempts": int(clean.get("RecoveryAttempts") or 0),
        "blockers": blockers,
        "blockers_explained": [explain_blocker_plain_es(b) for b in blockers],
        "blocker_count": len(blockers),
        "next_recommended_action": clean.get("NextRecommendedAction"),
        "reconciliation_status": clean.get("ReconciliationStatus"),
        "provenance_source": clean.get("ProvenanceSource"),
        "submitted_at_utc": clean.get("SubmittedAtUtc"),
        "started_at_utc": clean.get("StartedAtUtc"),
        "completed_at_utc": clean.get("CompletedAtUtc"),
        "published_at_utc": clean.get("PublishedAtUtc"),
        "updated_at_utc": clean.get("UpdatedAtUtc"),
        "evidence_breakdown": {
            "quality_gate": clean.get("QualityGate") or "UNKNOWN",
            "tests": clean.get("TestsStatus") or "UNKNOWN",
            "git_sync": clean.get("GitSyncStatus") or "UNVERIFIED",
            "code_certification": cert,
            "preview_activation": "ACTIVE_IN_PREVIEW" if operational_validated else op_status,
            "operational_tests": clean.get("OperationalTests") or "NOT_RUN",
            "functional_result": clean.get("FunctionalResult") or "UNVERIFIED",
        },
    }


def _serialize_incident_row(row: Dict[str, Any]) -> Dict[str, Any]:
    clean = {k: _json_safe_value(v) for k, v in row.items()}
    return {
        "incident_id": clean.get("IncidentID"),
        "incident_category": clean.get("IncidentCategory"),
        "error_class": clean.get("ErrorClass"),
        "severity": clean.get("Severity"),
        "incident_state": clean.get("IncidentState"),
        "source_job_id": clean.get("SourceJobID"),
        "repair_job_id": clean.get("RepairJobID"),
        "project_id": clean.get("ProjectID"),
        "bounded_context": clean.get("BoundedContext"),
        "problem_signature": clean.get("ProblemSignature"),
        "blocker_signature": clean.get("BlockerSignature"),
        "capability_code": clean.get("CapabilityCode"),
        "root_cause": clean.get("RootCause"),
        "impact_summary": clean.get("ImpactSummary"),
        "owner_email": clean.get("OwnerEmail"),
        "evidence_ref": clean.get("EvidenceRef"),
        "recommended_action": clean.get("RecommendedAction"),
        "recovery_attempts": int(clean.get("RecoveryAttempts") or 0),
        "cooldown_until_utc": clean.get("CooldownUntilUtc"),
        "alert_notified_at_utc": clean.get("AlertNotifiedAtUtc"),
        "production_touched": bool(clean.get("ProductionTouched")),
        "created_at_utc": clean.get("CreatedAtUtc"),
        "updated_at_utc": clean.get("UpdatedAtUtc"),
    }


def _serialize_recovery_row(row: Dict[str, Any]) -> Dict[str, Any]:
    clean = {k: _json_safe_value(v) for k, v in row.items()}
    detail_raw = clean.get("DetailJson")
    detail_parsed: Any = detail_raw
    if isinstance(detail_raw, str) and detail_raw.strip():
        try:
            detail_parsed = json.loads(detail_raw)
        except Exception:
            detail_parsed = detail_raw
    return {
        "recovery_event_id": clean.get("RecoveryEventID"),
        "incident_id": clean.get("IncidentID"),
        "job_id": clean.get("JobID"),
        "action_taken": clean.get("ActionTaken"),
        "outcome": clean.get("Outcome"),
        "policy_tier": clean.get("PolicyTier"),
        "detail": detail_parsed,
        "production_touched": bool(clean.get("ProductionTouched")),
        "occurred_at_utc": clean.get("OccurredAtUtc"),
    }


def _serialize_capability_row(row: Dict[str, Any]) -> Dict[str, Any]:
    clean = {k: _json_safe_value(v) for k, v in row.items()}
    return {
        "capability_code": clean.get("CapabilityCode"),
        "capability_kind": clean.get("CapabilityKind"),
        "problem_signature": clean.get("ProblemSignature"),
        "allowed_modes": clean.get("AllowedModes"),
        "bounded_context_rule": clean.get("BoundedContextRule"),
        "reusable": bool(clean.get("Reusable")),
        "source_job_id": clean.get("SourceJobID"),
        "certified_repair_job_id": clean.get("CertifiedRepairJobID"),
        "certified_commit_sha": clean.get("CertifiedCommitSHA"),
        "certification_status": clean.get("CertificationStatus"),
        "operational_validation_status": clean.get("OperationalValidationStatus"),
        "root_cause": clean.get("RootCause"),
        "prevention_rule": clean.get("PreventionRule"),
        "production_touched": bool(clean.get("ProductionTouched")),
        "updated_at_utc": clean.get("UpdatedAtUtc"),
    }


def _parse_iso_utc_filter(value: Optional[str], field_name: str) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        normalized = text.replace("Z", "+00:00")
        if len(normalized) == 10 and normalized[4] == "-" and normalized[7] == "-":
            dt = datetime.fromisoformat(f"{normalized}T00:00:00+00:00")
        else:
            dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt.strftime("%Y-%m-%dT%H:%M:%S")
    except ValueError as exc:
        raise ValueError(f"Fecha inválida en {field_name}: '{text}' (use ISO-8601 YYYY-MM-DD)") from exc


def _run_readonly_all(sql: str, params: Optional[Sequence[Any]] = None) -> List[Dict[str, Any]]:
    try:
        rows = fetch_all_dict_readonly(sql, list(params) if params else [])
        return list(rows or [])
    except Exception as exc:
        logger.error("[WORKER_CONSOLE_SQL] Error en consulta read-only: %s", exc)
        raise WorkerConsoleSqlError(f"SQL_READONLY_QUERY_FAILED:{type(exc).__name__}") from exc


def _run_readonly_one(sql: str, params: Optional[Sequence[Any]] = None) -> Optional[Dict[str, Any]]:
    try:
        return fetch_one_dict_readonly(sql, list(params) if params else [])
    except Exception as exc:
        logger.error("[WORKER_CONSOLE_SQL] Error en consulta puntual read-only: %s", exc)
        raise WorkerConsoleSqlError(f"SQL_READONLY_QUERY_FAILED:{type(exc).__name__}") from exc


def query_dashboard_summary(
    *,
    allowed_bounded_contexts: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Resumen ejecutivo y operativo desde las 4 tablas canónicas dbo.Sys_Worker_*."""
    where_sql = ""
    params: List[Any] = []
    if allowed_bounded_contexts:
        placeholders = ", ".join(["%s"] * len(allowed_bounded_contexts))
        where_sql = f" WHERE BoundedContext IN ({placeholders})"
        params = [str(c).strip() for c in allowed_bounded_contexts]

    totals_row = _run_readonly_one(
        f"""
        SELECT
            COUNT(*) AS total_jobs,
            SUM(CASE WHEN LifecycleStage = N'ACTIVE_IN_PREVIEW' THEN 1 ELSE 0 END) AS active_in_preview_count,
            SUM(CASE WHEN LifecycleStage = N'CERTIFIED' THEN 1 ELSE 0 END) AS certified_count,
            SUM(CASE WHEN LifecycleStage = N'INTEGRATED' THEN 1 ELSE 0 END) AS integrated_count,
            SUM(CASE WHEN LifecycleStage = N'SUBMITTED' THEN 1 ELSE 0 END) AS submitted_count,
            SUM(CASE WHEN LifecycleStage IN (N'BLOCKED', N'FAILED', N'REJECTED', N'INVALID') THEN 1 ELSE 0 END) AS error_or_blocked_count,
            SUM(CASE WHEN ProductionTouched = 1 THEN 1 ELSE 0 END) AS production_touched_count,
            SUM(CASE WHEN PreviewActivated = 1 AND OperationalValidationStatus IN (N'ACTIVE_IN_PREVIEW', N'VALIDATED_IN_PREVIEW') THEN 1 ELSE 0 END) AS preview_validated_count,
            MAX(UpdatedAtUtc) AS last_updated_utc
        FROM dbo.Sys_Worker_Jobs
        {where_sql}
        """,
        params,
    ) or {}

    by_stage_rows = _run_readonly_all(
        f"""
        SELECT LifecycleStage AS lifecycle_stage, COUNT(*) AS total
        FROM dbo.Sys_Worker_Jobs
        {where_sql}
        GROUP BY LifecycleStage
        ORDER BY COUNT(*) DESC
        """,
        params,
    )

    by_cert_rows = _run_readonly_all(
        f"""
        SELECT CertificationStatus AS certification_status, COUNT(*) AS total
        FROM dbo.Sys_Worker_Jobs
        {where_sql}
        GROUP BY CertificationStatus
        ORDER BY COUNT(*) DESC
        """,
        params,
    )

    by_domain_rows = _run_readonly_all(
        f"""
        SELECT TOP 20 BoundedContext AS bounded_context, COUNT(*) AS total
        FROM dbo.Sys_Worker_Jobs
        {where_sql}
        GROUP BY BoundedContext
        ORDER BY COUNT(*) DESC
        """,
        params,
    )

    inc_where = ""
    inc_params: List[Any] = []
    if allowed_bounded_contexts:
        placeholders = ", ".join(["%s"] * len(allowed_bounded_contexts))
        inc_where = f" WHERE BoundedContext IN ({placeholders})"
        inc_params = [str(c).strip() for c in allowed_bounded_contexts]

    inc_totals = _run_readonly_one(
        f"""
        SELECT
            COUNT(*) AS total_incidents,
            SUM(CASE WHEN UPPER(ISNULL(IncidentState, N'')) NOT IN (N'RESOLVED', N'CLOSED', N'CERTIFIED') THEN 1 ELSE 0 END) AS open_incidents,
            SUM(CASE WHEN UPPER(ISNULL(Severity, N'')) IN (N'CRITICAL', N'HIGH', N'P0', N'P1') THEN 1 ELSE 0 END) AS high_severity_incidents,
            MAX(UpdatedAtUtc) AS last_incident_utc
        FROM dbo.Sys_Worker_Incidents
        {inc_where}
        """,
        inc_params,
    ) or {}

    cap_totals = _run_readonly_one(
        """
        SELECT
            COUNT(*) AS total_capabilities,
            SUM(CASE WHEN CapabilityKind = N'LEARNED_REPAIR' THEN 1 ELSE 0 END) AS learned_repair_count,
            SUM(CASE WHEN CapabilityKind = N'KNOWLEDGE_LESSON' THEN 1 ELSE 0 END) AS knowledge_lesson_count,
            SUM(CASE WHEN Reusable = 1 THEN 1 ELSE 0 END) AS reusable_count
        FROM dbo.Sys_Worker_Capabilities
        """
    ) or {}

    rec_totals = _run_readonly_one(
        """
        SELECT COUNT(*) AS total_recovery_events
        FROM dbo.Sys_Worker_RecoveryEvents
        """
    ) or {}

    return {
        "source": "SQL_CANONICAL_EDARSAHUB_READONLY",
        "tables": [
            "dbo.Sys_Worker_Jobs",
            "dbo.Sys_Worker_Incidents",
            "dbo.Sys_Worker_RecoveryEvents",
            "dbo.Sys_Worker_Capabilities",
        ],
        "jobs": {
            "total": int(totals_row.get("total_jobs") or 0),
            "active_in_preview": int(totals_row.get("active_in_preview_count") or 0),
            "certified": int(totals_row.get("certified_count") or 0),
            "integrated": int(totals_row.get("integrated_count") or 0),
            "submitted": int(totals_row.get("submitted_count") or 0),
            "error_or_blocked": int(totals_row.get("error_or_blocked_count") or 0),
            "preview_validated": int(totals_row.get("preview_validated_count") or 0),
            "production_touched": int(totals_row.get("production_touched_count") or 0),
            "last_updated_utc": _json_safe_value(totals_row.get("last_updated_utc")),
            "by_lifecycle_stage": {
                str(r.get("lifecycle_stage") or "UNKNOWN"): int(r.get("total") or 0)
                for r in by_stage_rows
            },
            "by_certification_status": {
                str(r.get("certification_status") or "UNKNOWN"): int(r.get("total") or 0)
                for r in by_cert_rows
            },
            "by_bounded_context": [
                {
                    "bounded_context": str(r.get("bounded_context") or "UNSPECIFIED"),
                    "total": int(r.get("total") or 0),
                }
                for r in by_domain_rows
            ],
        },
        "incidents": {
            "total": int(inc_totals.get("total_incidents") or 0),
            "open": int(inc_totals.get("open_incidents") or 0),
            "high_severity": int(inc_totals.get("high_severity_incidents") or 0),
            "last_updated_utc": _json_safe_value(inc_totals.get("last_incident_utc")),
        },
        "capabilities": {
            "total": int(cap_totals.get("total_capabilities") or 0),
            "learned_repair": int(cap_totals.get("learned_repair_count") or 0),
            "knowledge_lesson": int(cap_totals.get("knowledge_lesson_count") or 0),
            "reusable": int(cap_totals.get("reusable_count") or 0),
        },
        "recovery_events": {
            "total": int(rec_totals.get("total_recovery_events") or 0),
        },
    }


def query_jobs(
    *,
    q: Optional[str] = None,
    job_id: Optional[str] = None,
    source_job_id: Optional[str] = None,
    project_id: Optional[str] = None,
    bounded_context: Optional[str] = None,
    lifecycle_stage: Optional[str] = None,
    certification_status: Optional[str] = None,
    operational_validation_status: Optional[str] = None,
    reconciliation_status: Optional[str] = None,
    has_blockers: Optional[bool] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    allowed_bounded_contexts: Optional[Sequence[str]] = None,
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    """Consulta paginada y filtrable sobre dbo.Sys_Worker_Jobs (100% parametrizada)."""
    clauses: List[str] = []
    params: List[Any] = []

    if allowed_bounded_contexts:
        placeholders = ", ".join(["%s"] * len(allowed_bounded_contexts))
        clauses.append(f"BoundedContext IN ({placeholders})")
        params.extend(str(c).strip() for c in allowed_bounded_contexts)

    if job_id and job_id.strip():
        clauses.append("JobID LIKE %s")
        params.append(f"%{job_id.strip()}%")

    if q and q.strip():
        term = f"%{q.strip()}%"
        clauses.append("(JobID LIKE %s OR ISNULL(SourceJobID, N'') LIKE %s OR ISNULL(Objective, N'') LIKE %s OR ISNULL(CapabilityCode, N'') LIKE %s)")
        params.extend([term, term, term, term])

    if source_job_id and source_job_id.strip():
        clauses.append("ISNULL(SourceJobID, N'') LIKE %s")
        params.append(f"%{source_job_id.strip()}%")

    if project_id and project_id.strip():
        clauses.append("UPPER(ISNULL(ProjectID, N'')) = UPPER(%s)")
        params.append(project_id.strip())

    if bounded_context and bounded_context.strip():
        clauses.append("UPPER(ISNULL(BoundedContext, N'')) = UPPER(%s)")
        params.append(bounded_context.strip())

    if lifecycle_stage and lifecycle_stage.strip():
        clauses.append("UPPER(ISNULL(LifecycleStage, N'')) = UPPER(%s)")
        params.append(lifecycle_stage.strip())

    if certification_status and certification_status.strip():
        clauses.append("UPPER(ISNULL(CertificationStatus, N'')) = UPPER(%s)")
        params.append(certification_status.strip())

    if operational_validation_status and operational_validation_status.strip():
        clauses.append("UPPER(ISNULL(OperationalValidationStatus, N'')) = UPPER(%s)")
        params.append(operational_validation_status.strip())

    if reconciliation_status and reconciliation_status.strip():
        clauses.append("UPPER(ISNULL(ReconciliationStatus, N'')) = UPPER(%s)")
        params.append(reconciliation_status.strip())

    if has_blockers is True:
        clauses.append("BlockersJson IS NOT NULL AND LTRIM(RTRIM(BlockersJson)) NOT IN (N'', N'[]')")
    elif has_blockers is False:
        clauses.append("(BlockersJson IS NULL OR LTRIM(RTRIM(BlockersJson)) IN (N'', N'[]'))")

    parsed_from = _parse_iso_utc_filter(date_from, "date_from")
    parsed_to = _parse_iso_utc_filter(date_to, "date_to")
    if parsed_from:
        clauses.append("COALESCE(PublishedAtUtc, CompletedAtUtc, SubmittedAtUtc, UpdatedAtUtc) >= TRY_CONVERT(DATETIME2(3), %s)")
        params.append(parsed_from)
    if parsed_to:
        clauses.append("COALESCE(PublishedAtUtc, CompletedAtUtc, SubmittedAtUtc, UpdatedAtUtc) <= TRY_CONVERT(DATETIME2(3), %s)")
        params.append(parsed_to)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    count_row = _run_readonly_one(
        f"SELECT COUNT(*) AS total FROM dbo.Sys_Worker_Jobs {where_sql}",
        params,
    ) or {}
    total = int(count_row.get("total") or 0)

    safe_limit = max(1, min(int(limit), 200))
    safe_offset = max(0, int(offset))

    rows = _run_readonly_all(
        f"""
        SELECT
            JobID, SchemaVersion, SourceJobID, ProjectID, BoundedContext,
            CapabilityCode, Mode, Objective, PriorityClass,
            RequesterUsuarioID, RequesterEmail, RequesterSource,
            OwnerAgentOrDev, ChainID, GateID, DependsOnJobID,
            LifecycleStage, ExecutionStatus, QualityGate, TestsStatus,
            IntegrationStatus, GitSyncStatus, CertificationStatus,
            OperationalValidationStatus, PreviewActivated, OperationalTests,
            FunctionalResult, TerminalResultValid, PercentComplete,
            DevelopmentCommitSHA, PublishedResultCommitSHA, ResultSHA256,
            AttestationSHA256, ProductionTouched, RecoveryAttempts,
            BlockersJson, NextRecommendedAction, ReconciliationStatus,
            ProvenanceSource, SubmittedAtUtc, StartedAtUtc, CompletedAtUtc,
            PublishedAtUtc, UpdatedAtUtc
        FROM dbo.Sys_Worker_Jobs
        {where_sql}
        ORDER BY COALESCE(PublishedAtUtc, CompletedAtUtc, SubmittedAtUtc, UpdatedAtUtc) DESC, JobID DESC
        OFFSET %s ROWS FETCH NEXT %s ROWS ONLY
        """,
        [*params, safe_offset, safe_limit],
    )

    return {
        "source": "SQL_CANONICAL_EDARSAHUB_READONLY",
        "total": total,
        "limit": safe_limit,
        "offset": safe_offset,
        "items": [_serialize_job_row(r) for r in rows],
    }


def query_job_detail(
    job_id: str,
    *,
    allowed_bounded_contexts: Optional[Sequence[str]] = None,
) -> Optional[Dict[str, Any]]:
    """Detalle completo de un job combinando SQL canónico + incidentes + recovery + resultado."""
    clean_id = str(job_id or "").strip()
    if not clean_id:
        return None

    row = _run_readonly_one(
        """
        SELECT
            JobID, SchemaVersion, SourceJobID, ProjectID, BoundedContext,
            CapabilityCode, Mode, Objective, PriorityClass,
            RequesterUsuarioID, RequesterEmail, RequesterSource,
            OwnerAgentOrDev, ChainID, GateID, DependsOnJobID,
            LifecycleStage, ExecutionStatus, QualityGate, TestsStatus,
            IntegrationStatus, GitSyncStatus, CertificationStatus,
            OperationalValidationStatus, PreviewActivated, OperationalTests,
            FunctionalResult, TerminalResultValid, PercentComplete,
            DevelopmentCommitSHA, PublishedResultCommitSHA, ResultSHA256,
            AttestationSHA256, ProductionTouched, RecoveryAttempts,
            BlockersJson, NextRecommendedAction, ReconciliationStatus,
            ProvenanceSource, SubmittedAtUtc, StartedAtUtc, CompletedAtUtc,
            PublishedAtUtc, UpdatedAtUtc
        FROM dbo.Sys_Worker_Jobs
        WHERE JobID = %s
        """,
        [clean_id],
    )

    sql_job = _serialize_job_row(row) if row else None
    if sql_job and allowed_bounded_contexts:
        allowed_upper = {str(c).strip().upper() for c in allowed_bounded_contexts}
        if str(sql_job.get("bounded_context") or "").upper() not in allowed_upper:
            raise PermissionError("CROSS_DOMAIN_JOB_FORBIDDEN")

    incidents_rows = _run_readonly_all(
        """
        SELECT
            IncidentID, IncidentCategory, ErrorClass, Severity, IncidentState,
            SourceJobID, RepairJobID, ProjectID, BoundedContext,
            ProblemSignature, BlockerSignature, CapabilityCode, RootCause,
            ImpactSummary, OwnerEmail, EvidenceRef, RecommendedAction,
            RecoveryAttempts, CooldownUntilUtc, AlertNotifiedAtUtc,
            ProductionTouched, CreatedAtUtc, UpdatedAtUtc
        FROM dbo.Sys_Worker_Incidents
        WHERE SourceJobID = %s OR RepairJobID = %s
        ORDER BY UpdatedAtUtc DESC
        """,
        [clean_id, clean_id],
    )

    recovery_rows = _run_readonly_all(
        """
        SELECT
            RecoveryEventID, IncidentID, JobID, ActionTaken, Outcome,
            PolicyTier, DetailJson, ProductionTouched, OccurredAtUtc
        FROM dbo.Sys_Worker_RecoveryEvents
        WHERE JobID = %s
        ORDER BY OccurredAtUtc DESC
        """,
        [clean_id],
    )

    canonical_result: Optional[Dict[str, Any]] = None
    try:
        result_path = QUEUE_ROOT / "results" / f"{clean_id}.json"
        if result_path.is_file():
            read_res = read_canonical_result(result_path, expected_job_id=clean_id)
            if getattr(read_res, "terminal_result_valid", False) and isinstance(getattr(read_res, "payload", None), dict):
                payload_copy = dict(read_res.payload)
                preview_path = QUEUE_ROOT / "preview_validations" / f"{clean_id}.json"
                if preview_path.is_file() and "operational_validation" not in payload_copy:
                    preview_doc = _safe_json(preview_path)
                    if isinstance(preview_doc, dict):
                        payload_copy["operational_validation"] = preview_doc
                canonical_result = interpret_result(payload_copy)
    except Exception as exc:
        logger.debug("[WORKER_CONSOLE] read_canonical_result no disponible para %s: %s", clean_id, exc)

    if sql_job is None and canonical_result is None and not incidents_rows:
        return None

    return {
        "source": "SQL_CANONICAL_EDARSAHUB_READONLY",
        "job_id": clean_id,
        "sql_job": sql_job,
        "canonical_result": canonical_result,
        "incidents": [_serialize_incident_row(r) for r in incidents_rows],
        "recovery_events": [_serialize_recovery_row(r) for r in recovery_rows],
    }



def build_worker_incident_provenance_readonly_queries(
    *,
    source_job_id: str,
    repair_job_id: str,
    capability_code: str,
    problem_signature: str,
) -> List[Dict[str, str]]:
    """Build sealed, aggregate-only canonical SQL reads; never accept raw SQL.

    Every external value is validated against a non-quotable alphabet before
    insertion as a Unicode SQL literal. All equality tests are exact.
    No incident identifiers, email addresses or recovery events are selected.
    """
    import re

    token = re.compile(r"^[A-Z0-9][A-Z0-9._-]{2,120}$")
    def _clean_token(value: str) -> str:
        candidate = str(value or "").strip().upper()
        if not token.fullmatch(candidate):
            raise ValueError("WORKER_PROVENANCE_SELECTOR_INVALID")
        return candidate

    src = _clean_token(source_job_id)
    repair = _clean_token(repair_job_id)
    capability = _clean_token(capability_code)
    signature_in = str(problem_signature or "").strip()
    if not re.fullmatch(r"(?i:SIG:)[0-9a-fA-F]{20,64}", signature_in):
        raise ValueError("WORKER_PROVENANCE_SIGNATURE_INVALID")
    # A SIG: token is a canonical problem signature, not an incident fingerprint.
    signature = "SIG:" + signature_in[4:].lower()

    incident_sql = (
        "SELECT COUNT_BIG(*) AS candidate_count, "
        f"COALESCE(SUM(CASE WHEN SourceJobID=N'{src}' THEN 1 ELSE 0 END),0) AS source_exact_count, "
        f"COALESCE(SUM(CASE WHEN RepairJobID=N'{repair}' THEN 1 ELSE 0 END),0) AS repair_exact_count, "
        f"COALESCE(SUM(CASE WHEN SourceJobID=N'{src}' AND RepairJobID=N'{repair}' "
        f"AND ProblemSignature=N'{signature}' AND CapabilityCode=N'{capability}' "
        "THEN 1 ELSE 0 END),0) AS complete_link_count "
        "FROM dbo.Sys_Worker_Incidents "
        "WHERE ProjectID IN (N'EDARSAHUB',N'EDARSAHUB-BOS') AND ("
        f"SourceJobID=N'{src}' OR RepairJobID=N'{repair}' OR ProblemSignature=N'{signature}')"
    )
    registry_sql = (
        "SELECT COUNT_BIG(*) AS learned_capability_count, "
        f"COALESCE(SUM(CASE WHEN SourceJobID=N'{src}' AND CertifiedRepairJobID=N'{repair}' "
        f"AND ProblemSignature=N'{signature}' "
        "AND UPPER(ISNULL(CertificationStatus,N''))=N'CERTIFIED' "
        "THEN 1 ELSE 0 END),0) AS certified_registry_link_count "
        "FROM dbo.Sys_Worker_Capabilities "
        f"WHERE CapabilityCode=N'{capability}' AND CapabilityKind=N'LEARNED_REPAIR'"
    )
    return [
        {"name": "worker_incident_exact_counts", "sql": incident_sql},
        {"name": "worker_capability_exact_counts", "sql": registry_sql},
    ]


def query_incidents(
    *,
    incident_state: Optional[str] = None,
    severity: Optional[str] = None,
    incident_category: Optional[str] = None,
    source_job_id: Optional[str] = None,
    bounded_context: Optional[str] = None,
    q: Optional[str] = None,
    allowed_bounded_contexts: Optional[Sequence[str]] = None,
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    """Consulta paginada de dbo.Sys_Worker_Incidents + eventos recientes de recuperación."""
    clauses: List[str] = []
    params: List[Any] = []

    if allowed_bounded_contexts:
        placeholders = ", ".join(["%s"] * len(allowed_bounded_contexts))
        clauses.append(f"BoundedContext IN ({placeholders})")
        params.extend(str(c).strip() for c in allowed_bounded_contexts)

    if incident_state and incident_state.strip():
        clauses.append("UPPER(ISNULL(IncidentState, N'')) = UPPER(%s)")
        params.append(incident_state.strip())

    if severity and severity.strip():
        clauses.append("UPPER(ISNULL(Severity, N'')) = UPPER(%s)")
        params.append(severity.strip())

    if incident_category and incident_category.strip():
        clauses.append("UPPER(ISNULL(IncidentCategory, N'')) = UPPER(%s)")
        params.append(incident_category.strip())

    if source_job_id and source_job_id.strip():
        clauses.append("(ISNULL(SourceJobID, N'') LIKE %s OR ISNULL(RepairJobID, N'') LIKE %s)")
        term = f"%{source_job_id.strip()}%"
        params.extend([term, term])

    if bounded_context and bounded_context.strip():
        clauses.append("UPPER(ISNULL(BoundedContext, N'')) = UPPER(%s)")
        params.append(bounded_context.strip())

    if q and q.strip():
        term = f"%{q.strip()}%"
        clauses.append(
            "(IncidentID LIKE %s OR ISNULL(ProblemSignature, N'') LIKE %s OR ISNULL(RootCause, N'') LIKE %s OR ISNULL(SourceJobID, N'') LIKE %s)"
        )
        params.extend([term, term, term, term])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    count_row = _run_readonly_one(
        f"SELECT COUNT(*) AS total FROM dbo.Sys_Worker_Incidents {where_sql}",
        params,
    ) or {}
    total = int(count_row.get("total") or 0)

    safe_limit = max(1, min(int(limit), 200))
    safe_offset = max(0, int(offset))

    rows = _run_readonly_all(
        f"""
        SELECT
            IncidentID, IncidentCategory, ErrorClass, Severity, IncidentState,
            SourceJobID, RepairJobID, ProjectID, BoundedContext,
            ProblemSignature, BlockerSignature, CapabilityCode, RootCause,
            ImpactSummary, OwnerEmail, EvidenceRef, RecommendedAction,
            RecoveryAttempts, CooldownUntilUtc, AlertNotifiedAtUtc,
            ProductionTouched, CreatedAtUtc, UpdatedAtUtc
        FROM dbo.Sys_Worker_Incidents
        {where_sql}
        ORDER BY UpdatedAtUtc DESC, IncidentID DESC
        OFFSET %s ROWS FETCH NEXT %s ROWS ONLY
        """,
        [*params, safe_offset, safe_limit],
    )

    recovery_rows = _run_readonly_all(
        """
        SELECT TOP 50
            RecoveryEventID, IncidentID, JobID, ActionTaken, Outcome,
            PolicyTier, DetailJson, ProductionTouched, OccurredAtUtc
        FROM dbo.Sys_Worker_RecoveryEvents
        ORDER BY OccurredAtUtc DESC
        """
    )

    return {
        "source": "SQL_CANONICAL_EDARSAHUB_READONLY",
        "total": total,
        "limit": safe_limit,
        "offset": safe_offset,
        "items": [_serialize_incident_row(r) for r in rows],
        "recent_recovery_events": [_serialize_recovery_row(r) for r in recovery_rows],
    }


def query_capabilities(
    *,
    capability_kind: Optional[str] = None,
    certification_status: Optional[str] = None,
    reusable: Optional[bool] = None,
    q: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
) -> Dict[str, Any]:
    """Consulta el catálogo unificado dbo.Sys_Worker_Capabilities (Learned Repair + Knowledge Loop)."""
    clauses: List[str] = []
    params: List[Any] = []

    if capability_kind and capability_kind.strip():
        clauses.append("UPPER(ISNULL(CapabilityKind, N'')) = UPPER(%s)")
        params.append(capability_kind.strip())

    if certification_status and certification_status.strip():
        clauses.append("UPPER(ISNULL(CertificationStatus, N'')) = UPPER(%s)")
        params.append(certification_status.strip())

    if reusable is True:
        clauses.append("Reusable = 1")
    elif reusable is False:
        clauses.append("Reusable = 0")

    if q and q.strip():
        term = f"%{q.strip()}%"
        clauses.append(
            "(CapabilityCode LIKE %s OR ISNULL(ProblemSignature, N'') LIKE %s OR ISNULL(RootCause, N'') LIKE %s OR ISNULL(PreventionRule, N'') LIKE %s)"
        )
        params.extend([term, term, term, term])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    count_row = _run_readonly_one(
        f"SELECT COUNT(*) AS total FROM dbo.Sys_Worker_Capabilities {where_sql}",
        params,
    ) or {}
    total = int(count_row.get("total") or 0)

    safe_limit = max(1, min(int(limit), 200))
    safe_offset = max(0, int(offset))

    rows = _run_readonly_all(
        f"""
        SELECT
            CapabilityCode, CapabilityKind, ProblemSignature, AllowedModes,
            BoundedContextRule, Reusable, SourceJobID, CertifiedRepairJobID,
            CertifiedCommitSHA, CertificationStatus, OperationalValidationStatus,
            RootCause, PreventionRule, ProductionTouched, UpdatedAtUtc
        FROM dbo.Sys_Worker_Capabilities
        {where_sql}
        ORDER BY UpdatedAtUtc DESC, CapabilityCode ASC
        OFFSET %s ROWS FETCH NEXT %s ROWS ONLY
        """,
        [*params, safe_offset, safe_limit],
    )

    return {
        "source": "SQL_CANONICAL_EDARSAHUB_READONLY",
        "total": total,
        "limit": safe_limit,
        "offset": safe_offset,
        "items": [_serialize_capability_row(r) for r in rows],
    }


def get_worker_self_healing_snapshot(*, queue_root: Optional[Path] = None) -> Dict[str, Any]:
    """Resumen canónico READ_ONLY de autorrecuperación, desbloqueo, MCP y Knowledge Loop para Centro de Control."""
    qroot = queue_root or QUEUE_ROOT
    cp_status = read_json_file(qroot / "runtime" / "control_plane_status.json")
    cp = cp_status if isinstance(cp_status, dict) else {}

    runtime_info = cp.get("runtime") if isinstance(cp.get("runtime"), dict) else {}
    ff_info = cp.get("ff") if isinstance(cp.get("ff"), dict) else {}
    detection = cp.get("lifecycle_detection") if isinstance(cp.get("lifecycle_detection"), dict) else {}
    recovery = cp.get("lifecycle_recovery") if isinstance(cp.get("lifecycle_recovery"), dict) else {}
    counts = detection.get("counts") if isinstance(detection.get("counts"), dict) else {}

    # MCP connector incident summary (direct read so telemetry is always fresh)
    mcp_summary: Dict[str, Any] = {
        "health": "UNKNOWN",
        "total_recent": 0,
        "by_family": {},
        "by_tool": {},
        "non_blocking_isolation": True,
    }
    try:
        from tools.mirror_sync import worker_lifecycle_recovery as _lr

        mcp_summary = _lr.summarize_mcp_connector_incidents(state_root=qroot)
    except Exception:
        if isinstance(detection.get("mcp_connector_incidents"), dict):
            mcp_summary = dict(detection["mcp_connector_incidents"])

    # Open circuit breakers count (read-only)
    cb_dir = qroot / "maintenance" / "circuit_breakers"
    open_circuits = 0
    total_circuits = 0
    if cb_dir.is_dir():
        for cb_path in cb_dir.glob("*.json"):
            doc = _safe_json(cb_path)
            if not isinstance(doc, dict):
                continue
            total_circuits += 1
            if int(doc.get("consecutive_failures") or 0) >= 3:
                open_circuits += 1

    # Knowledge Loop lessons & extensible capabilities counts (read-only)
    lessons_breakdown = get_knowledge_lessons_breakdown(state_root=qroot)
    lessons_count = lessons_breakdown["total_active_lessons_count"]

    capabilities_summary: Dict[str, Any] = {
        "semantic_capabilities_count": 0,
        "pytest_suites_count": 0,
        "sql_readonly_profiles_count": 0,
        "sql_readonly_profiles": [],
    }
    try:
        from modules.worker_ingress import semantic_capabilities as _sc

        capabilities_summary = {
            "semantic_capabilities_count": len(_sc.registered_capabilities()),
            "pytest_suites_count": len(_sc.pytest_certification_suites()),
            "sql_readonly_profiles_count": len(_sc.sql_readonly_profiles()),
            "sql_readonly_profiles": sorted(_sc.sql_readonly_profiles()),
        }
    except Exception:
        pass

    # Cross-domain handoffs read-only telemetry (Fase 6)
    handoffs_overview = get_cross_domain_handoffs_overview(queue_root=qroot)

    # Independent Agent Guard supervision telemetry (Gate G3, READ_ONLY, zero VS Code dependency)
    agent_guard_summary: Dict[str, Any]
    cp_ag = cp.get("agent_guard_supervision")
    if isinstance(cp_ag, dict) and cp_ag:
        agent_guard_summary = dict(cp_ag)
        agent_guard_summary["production_touched"] = False
    elif qroot == QUEUE_ROOT:
        try:
            from tools.mirror_sync import agent_guard_telemetry as _ag_tel

            agent_guard_summary = _ag_tel.load_agent_guard_telemetry(state_root=qroot)
        except Exception:
            agent_guard_summary = {
                "schema": "edarsahub.agent-guard-telemetry.v1",
                "health": "UNAVAILABLE",
                "supervision_mode": "CONTROL_PLANE_INDEPENDENT",
                "vscode_dependency": False,
                "production_touched": False,
            }
    else:
        agent_guard_summary = {
            "schema": "edarsahub.agent-guard-telemetry.v1",
            "health": "NOT_CONFIGURED",
            "supervision_mode": "CONTROL_PLANE_INDEPENDENT",
            "vscode_dependency": False,
            "alerts": [],
            "alert_summary": {"total_active": 0, "errors": 0, "warnings": 0, "suppressed_duplicates_this_cycle": 0},
            "production_touched": False,
        }

    system_degraded = bool(detection.get("system_degraded") is True or runtime_info.get("runtime_repair_needed") is True)
    mcp_degraded = str(mcp_summary.get("health") or "").upper() == "DEGRADED"
    handoff_human_req = int((handoffs_overview.get("counts") or {}).get("human_intervention_required") or 0)
    if system_degraded:
        overall = "DEGRADED"
    elif mcp_degraded or open_circuits > 0 or int(counts.get("corrupt_drafts") or 0) > 0 or handoff_human_req > 0:
        overall = "ATTENTION_REQUIRED"
    else:
        overall = "HEALTHY"

    return {
        "schema": "edarsahub.worker-self-healing-snapshot.v1",
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "overall_status": overall,
        "domain_isolation_active": True,
        "control_plane_at_utc": cp.get("at_utc"),
        "runtime": {
            "pid_alive": bool(runtime_info.get("pid_alive", False)),
            "generation_expected": runtime_info.get("expected_generation"),
            "generation_actual": runtime_info.get("actual_generation"),
            "runtime_repair_needed": bool(runtime_info.get("runtime_repair_needed", False)),
            "current_job_id": runtime_info.get("current_job_id"),
            "git_ff_status": ff_info.get("ff"),
            "local_head": ff_info.get("local"),
        },
        "lifecycle": {
            "system_degraded": system_degraded,
            "recovery_status": recovery.get("status"),
            "persistent_drafts": int(counts.get("persistent_drafts") or 0),
            "transient_drafts": int(counts.get("transient_drafts") or 0),
            "corrupt_drafts": int(counts.get("corrupt_drafts") or 0),
            "orphan_claims": int(counts.get("orphan_claims") or 0),
            "orphan_branches": int(counts.get("orphan_branches") or 0),
            "pending_audit_stale": int(counts.get("pending_audit_stale") or 0),
            "persistent_drafts_by_domain": detection.get("persistent_drafts_by_domain") or {},
            "isolated_failed_domains": recovery.get("isolated_failed_domains") or [],
        },
        "mcp_connector": {
            "health": mcp_summary.get("health"),
            "total_recent_incidents": int(mcp_summary.get("total_recent") or 0),
            "by_family": mcp_summary.get("by_family") or {},
            "by_tool": mcp_summary.get("by_tool") or {},
            "non_blocking_isolation": True,
        },
        "knowledge_loop": {
            "certified_lessons_count": lessons_count,
            "verified_dynamic_lessons_count": lessons_breakdown["verified_dynamic_lessons_count"],
            "builtin_canonical_lessons_count": lessons_breakdown["builtin_canonical_lessons_count"],
            "legacy_unverified_lessons_count": lessons_breakdown["legacy_unverified_lessons_count"],
            "circuit_breakers_total": total_circuits,
            "circuit_breakers_open": open_circuits,
        },
        "extensible_capabilities": capabilities_summary,
        "agent_guard": agent_guard_summary,
        "cross_domain_handoffs": {
            "counts": handoffs_overview.get("counts") or {},
            "owners_by_domain": handoffs_overview.get("owners_by_domain") or [],
            "exceptions": handoffs_overview.get("exceptions") or [],
            "human_intervention_required": handoffs_overview.get("human_intervention_required") or [],
            "human_escalation_policy": handoffs_overview.get("human_escalation_policy", "ONLY_WHEN_INDISPENSABLE"),
        },
        "autonomous_continuity": _build_autonomous_continuity_view(qroot, cp),
        "pending_authorizations": _build_pending_authorizations_summary(qroot),
        "active_blockers": _build_active_blockers_summary(handoffs_overview, counts, open_circuits),
        "recent_advances": _build_recent_advances_summary(qroot, handoffs_overview),
        "production_touched": False,
    }


def _build_autonomous_continuity_view(qroot: Path, status_doc: Dict[str, Any]) -> Dict[str, Any]:
    """Resumen READ_ONLY de continuidad autónoma JARVIS/Worker independiente de ChatGPT y AGY."""
    try:
        from tools.mirror_sync.worker_autonomous_continuity import load_continuity_state

        cstate = load_continuity_state(qroot)
    except Exception:
        cstate = {}
    live_cycle = status_doc.get("autonomous_continuity") if isinstance(status_doc.get("autonomous_continuity"), dict) else {}
    totals = cstate.get("totals") if isinstance(cstate.get("totals"), dict) else {}
    windows = cstate.get("continuity_windows") if isinstance(cstate.get("continuity_windows"), dict) else {}
    return {
        "schema": "edarsahub.worker-autonomous-continuity-view.v1",
        "active": bool(cstate.get("cycle_count") or live_cycle.get("cycle_number")),
        "healthy": bool(
            live_cycle.get("healthy")
            if "healthy" in live_cycle
            else (cstate.get("last_cycle") or {}).get("healthy", True)
        ),
        "independent_of_chat_agents": True,
        "human_go_messages_required": 0,
        "scheduler_watchdog_job_id": "jarvis_worker_continuity_watchdog",
        "cycle_count": int(cstate.get("cycle_count") or 0),
        "consecutive_healthy_cycles": int(cstate.get("consecutive_healthy_cycles") or 0),
        "last_cycle_at_utc": cstate.get("last_cycle_at_utc") or live_cycle.get("at_utc"),
        "last_trigger_source": cstate.get("last_trigger_source") or live_cycle.get("trigger_source"),
        "totals": {
            "expired_reservations_reclaimed": int(totals.get("expired_reservations_reclaimed") or 0),
            "pending_publications_recovered": int(totals.get("pending_publications_recovered") or 0),
            "prepared_packages_reconciled": int(totals.get("prepared_packages_reconciled") or 0),
            "interrupted_jobs_recovered": int(totals.get("interrupted_jobs_recovered") or 0),
            "gate_package_successors_activated": int(totals.get("gate_package_successors_activated") or 0),
            "handoff_successors_activated": int(totals.get("handoff_successors_activated") or 0),
            "recoverable_errors_self_healed": int(totals.get("recoverable_errors_self_healed") or 0),
            "handoffs_returned_certified": int(totals.get("handoffs_returned_certified") or 0),
        },
        "continuity_windows": windows,
        "production_touched": False,
    }


def _build_pending_authorizations_summary(qroot: Path) -> Dict[str, Any]:
    """Resumen READ_ONLY de autorizaciones humanas vigentes (filtrando expiradas) para Centro de Control."""
    try:
        items = list_pending_human_authorizations(state_root=qroot)
    except Exception:
        items = []
    compact = [
        {
            "consent_request_id": it.get("consent_request_id"),
            "gate_id": it.get("gate_id"),
            "domain": it.get("domain"),
            "status": it.get("status"),
            "expires_at_utc": it.get("expires_at_utc"),
            "approval_url": it.get("approval_url"),
            "summary_es": it.get("summary_es") or it.get("objective") or "Autorización humana pendiente",
        }
        for it in items[:15]
        if isinstance(it, dict)
    ]
    return {
        "count": len(items),
        "items": compact,
        "production_touched": False,
    }


def _build_active_blockers_summary(
    handoffs_overview: Dict[str, Any],
    lifecycle_counts: Dict[str, Any],
    open_circuits: int,
) -> Dict[str, Any]:
    """Bloqueos reales accionables para visibilidad clara en Centro de Control."""
    human_reqs = list(handoffs_overview.get("human_intervention_required") or [])
    items: List[Dict[str, Any]] = []
    for h in human_reqs[:12]:
        if not isinstance(h, dict):
            continue
        items.append({
            "id": h.get("handoff_id"),
            "domain": h.get("target_domain") or h.get("owner_domain"),
            "source_domain": h.get("source_domain"),
            "code": h.get("exception_code") or "HUMAN_INTERVENTION_REQUIRED",
            "summary_es": (h.get("human_intervention_reason") or h.get("exception_reason") or "Requiere revisión humana")[:220],
            "next_action": h.get("next_allowed_action"),
        })
    return {
        "total_actionable": len(human_reqs) + int(lifecycle_counts.get("corrupt_drafts") or 0),
        "handoffs_human_required": len(human_reqs),
        "corrupt_drafts": int(lifecycle_counts.get("corrupt_drafts") or 0),
        "open_circuit_breakers": int(open_circuits or 0),
        "items": items,
        "production_touched": False,
    }


def _build_recent_advances_summary(
    qroot: Path,
    handoffs_overview: Dict[str, Any],
) -> Dict[str, Any]:
    """Avances recientes certificados y recuperaciones autónomas para Centro de Control."""
    resolutions = list(handoffs_overview.get("resolutions") or [])
    recent_handoffs = [
        {
            "handoff_id": r.get("handoff_id"),
            "source_domain": r.get("source_domain"),
            "target_domain": r.get("target_domain"),
            "resolution_job_id": r.get("resolution_job_id"),
            "certification": r.get("certification"),
            "returned_at_utc": r.get("returned_at_utc"),
        }
        for r in resolutions[:10]
        if isinstance(r, dict)
    ]
    try:
        from tools.mirror_sync.worker_autonomous_continuity import load_continuity_state

        cstate = load_continuity_state(qroot)
        totals = cstate.get("totals") or {}
    except Exception:
        totals = {}
    return {
        "returned_certified_count": int((handoffs_overview.get("counts") or {}).get("returned_certified") or 0),
        "successors_activated_total": int(totals.get("gate_package_successors_activated") or 0)
        + int(totals.get("handoff_successors_activated") or 0),
        "recoverable_errors_self_healed_total": int(totals.get("recoverable_errors_self_healed") or 0),
        "recent_certified_handoffs": recent_handoffs,
        "production_touched": False,
    }


def get_cross_domain_handoffs_overview(
    *,
    queue_root: Optional[Path] = None,
    domain: Optional[str] = None,
    state: Optional[str] = None,
    allowed_domains: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Resumen canónico READ_ONLY de solicitudes, dependencias, responsables, resoluciones y excepciones entre dominios."""
    qroot = queue_root or QUEUE_ROOT
    try:
        from tools.mirror_sync import worker_cross_domain_handoff as _handoff_mod

        return _handoff_mod.build_control_center_handoffs_summary(
            state_root=qroot,
            domain=domain,
            state=state,
            allowed_domains=allowed_domains,
        )
    except Exception:
        return {
            "schema": "edarsahub.cross-domain-handoff-overview.v1",
            "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "total_handoffs": 0,
            "counts": {
                "total": 0,
                "active": 0,
                "returned_certified": 0,
                "unsatisfied_dependencies": 0,
                "exceptions": 0,
                "human_intervention_required": 0,
            },
            "handoffs": [],
            "dependencies": [],
            "owners_by_domain": [],
            "resolutions": [],
            "exceptions": [],
            "human_intervention_required": [],
            "human_escalation_policy": "ONLY_WHEN_INDISPENSABLE",
            "production_touched": False,
        }


# =============================================================================
# ML-06: USABILIDAD PARA OPERADORES NO TÉCNICOS (SOLO LECTURA)
# =============================================================================

_PENDING_CONSENT_STATUSES = frozenset({
    "PENDING_HUMAN_CONSENT",
    "PENDING_HUMAN_APPROVAL",
    "PENDING",
})

_BLOCKER_EXPLANATIONS_ES: Sequence[Tuple[Tuple[str, ...], Dict[str, Any]]] = (
    (
        ("RUNTIME_NOT_CONVERGED", "WORKER_CODE_TREE_DRIFT"),
        {
            "title_es": "Servicio en ejecución desactualizado",
            "explanation_es": (
                "El código de Desarrollo ya avanzó, pero el servicio activo todavía no termina de recargarse "
                "con la versión vigente. El sistema intenta alinearlo de forma automática."
            ),
            "action_es": "Esperar el siguiente ciclo de convergencia automática o verificar el estado del runtime.",
            "human_action_required": False,
        },
    ),
    (
        ("ALIGN_HEAD_FIRST", "HEAD_DIVERGED", "NON_FAST_FORWARD"),
        {
            "title_es": "Sincronización de código pendiente",
            "explanation_es": (
                "Existen cambios más recientes en la rama de Desarrollo que deben alinearse primero para evitar "
                "sobrescribir avances previos."
            ),
            "action_es": "Alinear la rama de Desarrollo antes de reintentar este trabajo.",
            "human_action_required": False,
        },
    ),
    (
        (
            "CONSENT_REQUIRED",
            "HUMAN_APPROVAL_REQUIRED",
            "HUMAN_DECISION_REQUIRED",
            "CONSENT_VERIFICATION_REQUIRED",
            "EXPLICIT_MUTATION_AUTHORIZATION_REQUIRED",
            "AUTHORIZATION_REQUIRED",
        ),
        {
            "title_es": "Requiere autorización humana",
            "explanation_es": (
                "Esta operación no puede ejecutarse automáticamente porque requiere revisión y aprobación explícita "
                "de una persona autorizada."
            ),
            "action_es": "Abrir la sección de Autorizaciones Pendientes y revisar el enlace de consentimiento.",
            "human_action_required": True,
        },
    ),
    (
        (
            "FILE_RESERVATION_CONFLICT",
            "GIT_LOCK_BUSY",
            "GIT_WORKTREE_NOT_CLEAN",
            "SCOPE_CONFLICT",
            "ORPHAN_PUBLISHER_CLAIM",
        ),
        {
            "title_es": "Archivos ocupados temporalmente por otro proceso",
            "explanation_es": (
                "Otro proceso está trabajando sobre los mismos archivos o el espacio de trabajo tiene cambios en curso. "
                "La tarea espera para evitar conflictos."
            ),
            "action_es": "Esperar a que termine la operación concurrente; el sistema reintentará de forma segura.",
            "human_action_required": False,
        },
    ),
    (
        ("GIT_TESTS_FAILED", "TESTS_FAILED", "PYTEST_FAILED", "QUALITY_GATE_FAILED"),
        {
            "title_es": "Pruebas automáticas no aprobadas",
            "explanation_es": (
                "Las verificaciones de calidad detectaron un fallo y detuvieron el avance para proteger la estabilidad "
                "del sistema."
            ),
            "action_es": "Revisar el detalle de incidentes o pruebas para corregir la causa raíz antes de certificar.",
            "human_action_required": False,
        },
    ),
    (
        ("UNASSIGNED_NO_EXECUTOR", "NO_EXECUTOR"),
        {
            "title_es": "Sin ejecutor automático asignado",
            "explanation_es": (
                "El trabajo quedó registrado, pero no cuenta con un ejecutor automático habilitado para llevar a cabo "
                "esta acción."
            ),
            "action_es": "Validar la capacidad solicitada o asignar el trabajo por un canal autorizado.",
            "human_action_required": True,
        },
    ),
    (
        ("PENDING_AUDIT_EVIDENCE", "PENDING_CERTIFICATION"),
        {
            "title_es": "En espera de certificación independiente",
            "explanation_es": (
                "El cambio ya fue procesado o integrado en código, pero falta que el auditor independiente verifique "
                "la evidencia y publique el sello de certificación."
            ),
            "action_es": "Aguardar la publicación de evidencia independiente; no asumir como certificado todavía.",
            "human_action_required": False,
        },
    ),
    (
        ("PRODUCTION_FORBIDDEN", "PRODUCTION_POLICY_VIOLATION", "PRODUCTION_AUTHORIZATION_FORBIDDEN"),
        {
            "title_es": "Bloqueado por protección de Producción",
            "explanation_es": (
                "El sistema detuvo esta operación porque Producción está protegida y nunca se modifica sin "
                "autorización humana explícita fuera del flujo normal."
            ),
            "action_es": "Confirmar que el cambio apunta únicamente a Edarsahub_Desarrollo.",
            "human_action_required": True,
        },
    ),
    (
        ("SCOPE_DRIFT", "STALE_HEAD", "SOURCE_SHA256_STALE"),
        {
            "title_es": "El código cambió después de la solicitud",
            "explanation_es": (
                "Los archivos involucrados fueron modificados después de crear la autorización original, por lo que "
                "el permiso anterior quedó obsoleto por seguridad."
            ),
            "action_es": "Generar una nueva solicitud de consentimiento sobre la versión vigente del código.",
            "human_action_required": True,
        },
    ),
    (
        ("CIRCUIT_OPEN",),
        {
            "title_es": "Pausa automática por reintentos fallidos",
            "explanation_es": (
                "Tras varios intentos fallidos consecutivos, el sistema activó una pausa de protección para evitar "
                "ciclos repetitivos."
            ),
            "action_es": "Revisar la causa raíz del incidente antes de reactivar nuevos intentos.",
            "human_action_required": True,
        },
    ),
    (
        ("PROCESSING_STALE",),
        {
            "title_es": "Tiempo máximo de ejecución excedido",
            "explanation_es": (
                "La ejecución superó el tiempo máximo permitido y se cerró de forma controlada para no bloquear el resto "
                "de trabajos."
            ),
            "action_es": "Consultar el historial del trabajo y decidir si corresponde reenviarlo.",
            "human_action_required": False,
        },
    ),
)


def explain_blocker_plain_es(blocker_code: Any) -> Dict[str, Any]:
    """Traduce un código técnico de bloqueo a una explicación clara en español para operadores no técnicos."""
    raw = str(blocker_code or "").strip()
    upper = raw.upper()
    for tokens, info in _BLOCKER_EXPLANATIONS_ES:
        if any(tok in upper for tok in tokens):
            return {
                "code": raw or "UNKNOWN_BLOCKER",
                "title_es": info["title_es"],
                "explanation_es": info["explanation_es"],
                "action_es": info["action_es"],
                "human_action_required": bool(info["human_action_required"]),
            }
    return {
        "code": raw or "UNKNOWN_BLOCKER",
        "title_es": "Bloqueo técnico registrado",
        "explanation_es": (
            "Se registró una condición técnica que impide continuar de forma automática. "
            "Puedes consultar el código técnico para diagnóstico o escalar al equipo responsable."
        ),
        "action_es": "Revisar el detalle técnico del trabajo o escalar con el responsable del dominio.",
        "human_action_required": False,
    }


def _parse_utc_timestamp(value: Any) -> Optional[datetime]:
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


def list_pending_human_authorizations(
    state_root: Optional[Path] = None,
    *,
    now_utc: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Lista solicitudes de consentimiento humano pendientes y vigentes (SOLO LECTURA, estrictamente sanitizado).

    Nunca expone firmas, nonces, challenge tokens, hashes de sesión ni artefactos de atestación.
    """
    qroot = Path(state_root) if state_root is not None else QUEUE_ROOT
    consent_dir = qroot / "maintenance" / "consent_requests"
    if consent_dir.is_symlink() or not consent_dir.is_dir():
        return []

    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    pending_items: List[Dict[str, Any]] = []
    try:
        candidates = sorted(consent_dir.glob("*.json"))
    except OSError:
        return []

    for path in candidates:
        if path.is_symlink() or not path.is_file():
            continue
        doc = _safe_json(path)
        if not isinstance(doc, dict):
            continue
        if doc.get("production_allowed") is True:
            continue
        status = str(doc.get("status") or "").strip().upper()
        if status not in _PENDING_CONSENT_STATUSES:
            continue
        expires_raw = str(doc.get("expires_at_utc") or "").strip()
        exp_dt = _parse_utc_timestamp(expires_raw)
        if exp_dt is None or exp_dt <= now:
            continue

        cid = str(doc.get("consent_request_id") or path.stem).strip()
        if not cid:
            continue
        objective = str(doc.get("objective") or "").strip()
        if len(objective) > 280:
            objective = objective[:277] + "..."

        pending_items.append({
            "consent_request_id": cid,
            "gate_id": str(doc.get("gate_id") or "").strip() or None,
            "authorization_id": str(doc.get("authorization_id") or "").strip() or None,
            "authorization_class": str(doc.get("authorization_class") or "DEVELOPMENT_MUTATION").strip().upper(),
            "domain": str(doc.get("domain") or "UNSPECIFIED").strip().upper(),
            "objective": objective or "Solicitud de autorización humana para operación acotada",
            "status": status,
            "created_at_utc": str(doc.get("created_at_utc") or "").strip() or None,
            "expires_at_utc": exp_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "approval_path": f"/api/mcp/oauth/consent/{cid}",
            "human_action_required": True,
            "production_allowed": False,
            "production_touched": False,
        })

    pending_items.sort(key=lambda item: (item["expires_at_utc"], item["consent_request_id"]))
    return pending_items


def get_operational_stop_status(
    repo_root: Optional[Path] = None,
    state_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Informa en modo SOLO LECTURA el estado actual de parada de emergencia y pausa operativa."""
    explicit_roots = repo_root is not None or state_root is not None
    rroot = Path(repo_root) if repo_root is not None else REPO_ROOT
    default_repo_root = Path(__file__).resolve().parents[3]
    use_host_runtime_markers = (not explicit_roots) and (rroot == default_repo_root)
    qroot = (
        Path(state_root)
        if state_root is not None
        else (rroot / ".git" / "universal-worker-queue" if repo_root is not None else QUEUE_ROOT)
    )

    mirror_stop_candidates = [
        rroot / ".git" / "mirror-sync" / "STOP",
        rroot / ".git" / "mirror-sync" / "MIRROR_STOP",
        qroot / "STOP",
        qroot / "MIRROR_STOP",
    ]
    if use_host_runtime_markers:
        mirror_stop_candidates.extend([
            Path("/tmp/edarsahub-mirror-sync/STOP"),
            Path("/tmp/edarsahub-universal-worker/STOP"),
        ])

    sync_pause_candidates = [
        rroot / ".git" / "EDARSAHUB_SYNC_PAUSED",
        rroot / ".git" / "SYNC_PAUSE",
        qroot / "SYNC_PAUSE",
    ]

    mirror_stop_active = any(p.exists() for p in mirror_stop_candidates)
    sync_pause_env = use_host_runtime_markers and str(os.environ.get("EDARSAHUB_SYNC_PAUSED") or "").strip() == "1"
    sync_pause_active = sync_pause_env or any(p.exists() for p in sync_pause_candidates)

    auto_path = qroot / "maintenance" / "automation_state.json"
    auto_doc = _safe_json(auto_path) if auto_path.is_file() else None
    automation_state_present = isinstance(auto_doc, dict)
    automation_enabled = bool(
        isinstance(auto_doc, dict)
        and auto_doc.get("enabled") is True
        and auto_doc.get("production_allowed") is False
    )

    active_markers: List[str] = []
    if mirror_stop_active:
        active_markers.append("MIRROR_STOP")
    if sync_pause_active:
        active_markers.append("SYNC_PAUSE")
    if automation_state_present and not automation_enabled:
        active_markers.append("AUTOMATION_DISABLED")

    if mirror_stop_active:
        operational_state = "STOPPED"
        human_guidance_es = (
            "Parada de emergencia activa: el sistema detectó una señal de parada. Revisa por separado el Worker V4 y la sincronización anterior. "
            "No se procesarán nuevos trabajos hasta que una persona autorizada revise el motivo y retire la bandera "
            "de parada. Producción permanece protegida sin cambios."
        )
    elif sync_pause_active:
        operational_state = "PAUSED"
        human_guidance_es = (
            "Sincronización en pausa operativa: las publicaciones automáticas están suspendidas temporalmente. "
            "Puedes seguir consultando trabajos, bloqueos y resultados en solo lectura. Producción permanece protegida."
        )
    else:
        operational_state = "RUNNING"
        human_guidance_es = (
            "Operación normal activa. Si necesitas suspender operaciones de inmediato, solicita al operador de "
            "infraestructura activar la bandera de parada (.git/universal-worker-queue/STOP o .git/mirror-sync/STOP) "
            "o pausar sincronización (.git/EDARSAHUB_SYNC_PAUSED). Esta consola es solo lectura (Fase 1) y Producción "
            "nunca se modifica automáticamente."
        )

    return {
        "operational_state": operational_state,
        "mirror_stop_active": mirror_stop_active,
        "sync_pause_active": sync_pause_active,
        "automation_state_present": automation_state_present,
        "automation_enabled": automation_enabled,
        "active_markers": active_markers,
        "emergency_stop_available": True,
        "read_only_console": True,
        "human_guidance_es": human_guidance_es,
        "production_touched": False,
    }


def get_knowledge_lessons_breakdown(state_root: Optional[Path] = None) -> Dict[str, Any]:
    """Desglose SOLO LECTURA de lecciones del Knowledge Loop: canónicas, dinámicas verificadas y legacy no verificadas."""
    qroot = Path(state_root) if state_root is not None else QUEUE_ROOT
    lessons_dir = qroot / "maintenance" / "knowledge_lessons"

    builtin_count = 0
    total_active_count = 0
    verified_dynamic_ids: set[str] = set()
    legacy_unverified_count = 0

    try:
        from tools.mirror_sync import worker_repair_auto_loop as _al

        builtin_ids = {str(item.get("lesson_id") or "").strip().upper() for item in _al.CANONICAL_KNOWLEDGE_LESSONS}
        builtin_count = len(builtin_ids)
        total_active_count = len(_al.list_knowledge_lessons(lessons_dir=lessons_dir))
    except Exception:
        builtin_ids = set()

    try:
        from tools.mirror_sync.worker_maintenance_history_readonly import verified_knowledge_lessons

        for payload in verified_knowledge_lessons(qroot):
            lid = str(payload.get("lesson_id") or "").strip().upper()
            if lid and lid not in builtin_ids:
                verified_dynamic_ids.add(lid)
    except Exception:
        pass

    if not lessons_dir.is_symlink() and lessons_dir.is_dir():
        try:
            for path in lessons_dir.glob("*.json"):
                if path.is_symlink() or not path.is_file():
                    continue
                doc = _safe_json(path)
                lid = str((doc or {}).get("lesson_id") or path.stem).strip().upper()
                if lid not in verified_dynamic_ids:
                    legacy_unverified_count += 1
        except OSError:
            pass

    return {
        "verified_dynamic_lessons_count": len(verified_dynamic_ids),
        "builtin_canonical_lessons_count": builtin_count,
        "legacy_unverified_lessons_count": legacy_unverified_count,
        "total_active_lessons_count": max(total_active_count, builtin_count + len(verified_dynamic_ids)),
    }


def get_operator_overview(
    *,
    repo_root: Optional[Path] = None,
    state_root: Optional[Path] = None,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Resumen consolidado READ_ONLY para operadores no técnicos en Worker Console."""
    pending_auths = list_pending_human_authorizations(state_root=state_root, now_utc=now_utc)
    stop_status = get_operational_stop_status(repo_root=repo_root, state_root=state_root)
    lessons_breakdown = get_knowledge_lessons_breakdown(state_root=state_root)

    return {
        "schema": "edarsahub.worker-console-operator-overview.v1",
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "read_only": True,
        "pending_authorizations": pending_auths,
        "pending_authorizations_count": len(pending_auths),
        "operational_stop_status": stop_status,
        "knowledge_lessons_breakdown": lessons_breakdown,
        "integration_vs_certification_guide_es": {
            "title": "Diferencia entre Integrado, Certificado y Activo en Preview",
            "summary_es": (
                "Que un trabajo aparezca como integrado en código no significa todavía que esté certificado "
                "ni validado en Preview. Cada etapa requiere evidencia independiente y Producción nunca se modifica "
                "sin autorización humana explícita."
            ),
            "stages": [
                {
                    "code": "INTEGRATED",
                    "label_es": "Integrado en código",
                    "description_es": (
                        "El cambio ya se guardó en la rama de Desarrollo (Edarsahub_Desarrollo), "
                        "pero todavía no tiene sello independiente de certificación."
                    ),
                },
                {
                    "code": "CERTIFIED",
                    "label_es": "Certificado independientemente",
                    "description_es": (
                        "El auditor independiente comprobó las pruebas, la seguridad y el commit exacto; "
                        "aún puede faltar validar su comportamiento en vivo en Preview."
                    ),
                },
                {
                    "code": "ACTIVE_IN_PREVIEW",
                    "label_es": "Activo en Preview",
                    "description_es": (
                        "El código certificado ya está operando en el ambiente de Preview y superó las pruebas "
                        "operativas y funcionales correspondientes."
                    ),
                },
            ],
        },
        "production_touched": False,
    }


def get_v43_orchestration_observability(
    *,
    repo_root: Optional[Path] = None,
    state_root: Optional[Path] = None,
    window_hours: float = 24.0,
) -> Dict[str, Any]:
    """Telemetría canónica READ_ONLY de orquestación V4.3 (Megamultibloques, concurrencia adaptativa y KPIs)."""
    from tools.mirror_sync.worker_v43_observability import collect_v43_observability_metrics

    rroot = Path(repo_root) if repo_root is not None else REPO_ROOT
    qroot = Path(state_root) if state_root is not None else QUEUE_ROOT
    return collect_v43_observability_metrics(
        repo_root=rroot,
        state_root=qroot,
        window_hours=window_hours,
    )
