"""MB15: Pipeline aislado y sintético E2E de reporte automático de fallos.

Reutiliza exclusivamente componentes canónicos existentes (sin infraestructura paralela):
- `backend/modules/reporte_fallos/contract.py` (`validate_report`)
- `tools/mirror_sync/worker_repair_auto_loop.py` (`classify_failure_taxonomy`, `list_knowledge_lessons`)

Reglas de seguridad y aislamiento (fail-closed):
- Solo acepta datos sintéticos (`synthetic_only=True`, prefijo `SYNTH-TESTER-` en `tester_id`).
- Solo escribe trazabilidad en un directorio de laboratorio aislado explícito (`isolated_lab_root`),
  rechazando cualquier intento de escribir dentro del repositorio operativo `/app` o en SQL/Producción.
- Nunca modifica SQL EDARSAHUB ni Producción (`production_touched=False`, `live_sql_persistence_skipped=True`).
"""
from __future__ import annotations

import hashlib
import json
import re
import runpy
import struct
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence


SCHEMA_FAULT_REPORT_TRACE = "edarsahub.fault-report-e2e-trace.v1"
SYNTHETIC_TESTER_PREFIX = "SYNTH-TESTER-"
_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_JPEG_SOI = b"\xff\xd8"
_JPEG_EOI = b"\xff\xd9"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_synthetic_png_bytes(width: int = 2, height: int = 2) -> bytes:
    """Genera un PNG válido mínimo 100% sintético (sin datos reales ni PII)."""
    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw_rows = b"".join(b"\x00" + (b"\x20\x60\xa0" * width) for _ in range(height))
    idat = zlib.compress(raw_rows)
    return _PNG_SIG + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def sanitize_screenshot_bytes(raw: bytes) -> bytes:
    """Valida encabezado binario PNG/JPEG y rechaza payloads vacíos, oversize o no-imagen (fail-closed)."""
    if not isinstance(raw, bytes) or not (8 < len(raw) <= 2_097_152):
        raise ValueError("INVALID_SCREENSHOT_SIZE")
    if raw.startswith(_PNG_SIG) and b"IEND" in raw:
        return raw
    if raw.startswith(_JPEG_SOI) and raw.endswith(_JPEG_EOI):
        return raw
    raise ValueError("UNSUPPORTED_SCREENSHOT_FORMAT")


def detect_live_persistence_isolation_status(repo_root: Path) -> dict[str, Any]:
    """Audita de solo lectura si existe endpoint backend y montaje UI en vivo para `reporte_fallos`."""
    server_src = (repo_root / "backend/server.py").read_text(encoding="utf-8", errors="replace") if (repo_root / "backend/server.py").is_file() else ""
    layout_src = (repo_root / "frontend/src/pages/Layout.js").read_text(encoding="utf-8", errors="replace") if (repo_root / "frontend/src/pages/Layout.js").is_file() else ""
    has_backend_route = "reporte_fallos" in server_src or "reporte-fallos" in server_src
    has_ui_mount = "ReporteFallos" in layout_src
    live_ready = has_backend_route and has_ui_mount
    return {
        "has_backend_route": has_backend_route,
        "has_ui_mount": has_ui_mount,
        "live_persistence_available": live_ready,
        "mode": "LIVE_PERSISTENCE_ACTIVE" if live_ready else "ISOLATED_SYNTHETIC_LAB_ONLY",
        "stop_reason": None if live_ready else "NO_ACCREDITED_SQL_WRITE_ISOLATION_OR_LIVE_ENDPOINT",
    }


def _classify_ux_fault(validated: Mapping[str, Any]) -> dict[str, Any]:
    """Clasifica el fallo reportado reutilizando la taxonomía del Knowledge Loop."""
    from tools.mirror_sync import worker_repair_auto_loop as auto_loop

    combined = " ".join(
        str(validated.get(k) or "") for k in ("action", "actual", "expected")
    )
    upper = combined.upper()
    event_kinds = sorted({str(ev.get("kind") or "") for ev in (validated.get("events") or ())})

    blockers: list[str] = []
    if "ISTRANSIENTERROR" in upper or "520" in upper or "SESION" in upper or "SESIÓN" in upper or "LOGIN" in upper:
        ux_category = "AUTH_RECOVERY_FRONTEND"
        blockers.append("ISTRANSIENTERROR_NOT_A_FUNCTION_CLOUDFLARE_520_SAFARI_UNLOAD_XHR")
    elif "AGENT_STORAGE_POLICY_V1" in upper or "DISCO" in upper or "ALMACENAMIENTO" in upper:
        ux_category = "STORAGE_SATURATION"
        blockers.append("AUDIT_RELAY_DEAD_CREDENTIAL_CACHE_SOCKET_AND_APP_DISK_90PCT")
    elif "timeout" in event_kinds or "LENTO" in upper or "504" in upper:
        ux_category = "PERFORMANCE_TIMEOUT"
        blockers.append("GO_CONTEXT_UNINDEXED_FULL_SCAN_TIMEOUT_504")
    elif "js" in event_kinds:
        ux_category = "FRONTEND_JS_RUNTIME"
        blockers.append("FRONTEND_JS_RUNTIME_ERROR")
    elif "server" in event_kinds or "network" in event_kinds:
        ux_category = "BACKEND_OR_NETWORK_ERROR"
        blockers.append("BACKEND_OR_NETWORK_ERROR")
    else:
        ux_category = "UX_FUNCTIONAL_DEFECT"
        blockers.append("UX_FUNCTIONAL_DEFECT")

    taxonomy = auto_loop.classify_failure_taxonomy(
        blockers=blockers,
        error_code=blockers[0],
    )
    severity = "P0_BLOCKER" if validated.get("blocked") is True else "P1_DEGRADED"
    return {
        "ux_category": ux_category,
        "severity": severity,
        "event_kinds": event_kinds,
        "taxonomy_class": taxonomy.get("failure_class"),
        "taxonomy_blockers": blockers,
        "human_approval_required": bool(taxonomy.get("human_approval_required", False)),
    }


def _match_knowledge_lessons(
    classification: Mapping[str, Any],
    validated: Mapping[str, Any],
    *,
    state_root: Path | None = None,
) -> list[dict[str, Any]]:
    from tools.mirror_sync import worker_repair_auto_loop as auto_loop

    lessons_dir = (state_root / "maintenance" / "knowledge_lessons") if state_root is not None else None
    lessons = auto_loop.list_knowledge_lessons(lessons_dir=lessons_dir)
    haystack = " ".join(
        [
            str(validated.get("action") or ""),
            str(validated.get("actual") or ""),
            str(validated.get("expected") or ""),
            str(classification.get("ux_category") or ""),
            str(classification.get("taxonomy_class") or ""),
            " ".join(classification.get("taxonomy_blockers") or ()),
        ]
    ).upper()

    matches: list[dict[str, Any]] = []
    for lesson in lessons:
        sig = str(lesson.get("problem_signature") or "").upper()
        fc = str(lesson.get("failure_class") or "").upper()
        lid = str(lesson.get("lesson_id") or "")
        tokens = [t for t in re.split(r"[^A-Z0-9]+", f"{sig} {fc}") if len(t) >= 5]
        hit = (
            (sig and sig in haystack)
            or (fc and fc in haystack)
            or sum(1 for tok in set(tokens) if tok in haystack) >= 2
        )
        if hit:
            matches.append({
                "lesson_id": lid,
                "failure_class": lesson.get("failure_class"),
                "problem_signature": lesson.get("problem_signature"),
                "reusable_guardrail": lesson.get("reusable_guardrail"),
                "prevention_rule": lesson.get("prevention_rule"),
                "certification": lesson.get("certification"),
            })
    return matches


def process_synthetic_fault_report(
    payload: Mapping[str, Any],
    *,
    tester_id: str,
    trusted_scope: Mapping[str, Any],
    permitted: bool,
    images: Sequence[bytes],
    repo_root: Path,
    isolated_lab_root: Path,
    state_root: Path | None = None,
    synthetic_only: bool = True,
) -> dict[str, Any]:
    """Ejecuta el recorrido completo E2E aislado para un reporte sintético de tester:
    captura -> validación RBAC/credenciales/imagen -> clasificación -> diagnóstico ->
    vinculación con Knowledge Loop -> trazabilidad aislada en laboratorio sintético.
    """
    if synthetic_only is not True:
        raise PermissionError("LIVE_NON_SYNTHETIC_PERSISTENCE_FORBIDDEN")
    clean_tester = str(tester_id or "").strip()
    if not clean_tester.startswith(SYNTHETIC_TESTER_PREFIX):
        raise ValueError("SYNTHETIC_TESTER_PREFIX_REQUIRED")

    rroot = Path(repo_root).resolve()
    lab_root = Path(isolated_lab_root).resolve()
    # Fail-closed: NEVER allow lab writes inside repo_root (/app)
    try:
        lab_root.relative_to(rroot)
        raise PermissionError("ISOLATED_LAB_MUST_BE_OUTSIDE_REPO")
    except ValueError:
        pass

    contract_path = rroot / "backend/modules/reporte_fallos/contract.py"
    validate_report = runpy.run_path(str(contract_path))["validate_report"]
    validated = validate_report(
        dict(payload),
        trusted_scope=dict(trusted_scope),
        permitted=permitted,
        images=list(images),
        sanitize_image=sanitize_screenshot_bytes,
    )

    screenshot_digests = [hashlib.sha256(img).hexdigest() for img in validated["images"]]
    classification = _classify_ux_fault(validated)
    matched_lessons = _match_knowledge_lessons(classification, validated, state_root=state_root)
    live_status = detect_live_persistence_isolation_status(rroot)

    fingerprint_src = json.dumps(
        {
            "tester_id": clean_tester,
            "scope": validated["scope"],
            "action": validated["action"],
            "actual": validated["actual"],
            "expected": validated["expected"],
            "events": validated["events"],
            "screenshot_digests": screenshot_digests,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    digest = hashlib.sha256(fingerprint_src.encode("utf-8")).hexdigest()
    report_id = f"SYNTH-RPT-{digest[:12].upper()}"
    trace_id = f"TRACE-{digest[12:24].upper()}"

    diagnosis = {
        "ux_category": classification["ux_category"],
        "severity": classification["severity"],
        "known_pattern_matched": len(matched_lessons) > 0,
        "recommended_guardrails": [m["reusable_guardrail"] for m in matched_lessons if m.get("reusable_guardrail")],
        "summary": (
            f"Fallo clasificado como {classification['ux_category']} ({classification['severity']}); "
            f"{len(matched_lessons)} leccion(es) certificada(s) del Knowledge Loop aplicables."
        ),
    }

    trace_record: dict[str, Any] = {
        "schema": SCHEMA_FAULT_REPORT_TRACE,
        "report_id": report_id,
        "trace_id": trace_id,
        "recorded_at_utc": _utc_now(),
        "synthetic_only": True,
        "tester_id": clean_tester,
        "scope": validated["scope"],
        "blocked": validated["blocked"],
        "event_count": len(validated["events"]),
        "screenshot_count": len(screenshot_digests),
        "screenshot_sha256s": screenshot_digests,
        "classification": classification,
        "diagnosis": diagnosis,
        "knowledge_loop_matches": matched_lessons,
        "persistence_mode": "ISOLATED_SYNTHETIC_LAB_ONLY",
        "live_sql_persistence_skipped": True,
        "live_persistence_audit": live_status,
        "production_touched": False,
    }

    lab_root.mkdir(parents=True, exist_ok=True)
    trace_file = lab_root / f"{report_id}.json"
    trace_file.write_text(json.dumps(trace_record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    trace_record["trace_artifact_path"] = str(trace_file)
    trace_record["trace_artifact_sha256"] = hashlib.sha256(trace_file.read_bytes()).hexdigest()
    return trace_record
