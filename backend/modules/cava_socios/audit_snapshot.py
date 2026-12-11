"""Immutable audit snapshot contract for the future SQL repository.

This module performs no database IO or permission grant. Inventory rows, scope,
complete count, capture references and effective policy must come from trusted
server-side resolvers. Before persisting, the SQL owner must verify consistent
inventory scope/snapshot, RBAC and evidence provenance within its transaction.
A checksum is integrity evidence, not proof of an authenticated SQL read.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import re
from typing import Any, Iterable, Mapping
from uuid import UUID

from .blind_audit import AuditFinding, BlindAuditStatus
from .blind_audit_operational_service import get_cava_blind_audit_operational_service
from .evidence_chain import sha256_bytes
from .investigation_scope import InvestigationScope, bind_bottle_to_investigation


class AuditSnapshotError(ValueError):
    pass


@dataclass(frozen=True)
class AuditSnapshot:
    scope: InvestigationScope
    request_key_hash: str
    audit_fingerprint: str
    fingerprint_version: int
    snapshot_json: str
    snapshot_sha256: str


def _encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _sha(value: str) -> str:
    return sha256_bytes(value.encode("utf-8"))


def _uuid(value: Any) -> str:
    try:
        parsed = UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise AuditSnapshotError("INVALID_UUID") from exc
    if parsed.int == 0:
        raise AuditSnapshotError("INVALID_UUID")
    return str(parsed)


def _scope_payload(scope: InvestigationScope) -> dict:
    if not isinstance(scope, InvestigationScope):
        raise AuditSnapshotError("CANONICAL_SCOPE_REQUIRED")
    if any(type(v) is not int or v <= 0 for v in
           (scope.empresa_id, scope.sucursal_id, scope.usuario_id)):
        raise AuditSnapshotError("CANONICAL_SCOPE_REQUIRED")
    if not isinstance(scope.unidad_negocio_id, UUID):
        raise AuditSnapshotError("CANONICAL_SCOPE_REQUIRED")
    return {
        "empresa_id": scope.empresa_id,
        "unidad_negocio_id": _uuid(scope.unidad_negocio_id),
        "sucursal_id": scope.sucursal_id,
        "usuario_id": scope.usuario_id,
    }


def _text(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AuditSnapshotError("REQUIRED_TEXT")
    return value.strip()


def _number(value: Any, maximum: float, *, nullable: bool = False) -> float | None:
    if value is None and nullable:
        return None
    if isinstance(value, bool) or value is None:
        raise AuditSnapshotError("INVALID_NUMBER")
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise AuditSnapshotError("INVALID_NUMBER") from exc
    if not math.isfinite(result) or not 0 <= result <= maximum:
        raise AuditSnapshotError("INVALID_NUMBER")
    return 0.0 if result == 0 else result


def _build_snapshot(*, scope: InvestigationScope, request_key_hash: str,
                    inventory_rows: Iterable[Mapping[str, Any]], inventory_total: int,
                    observations: Iterable[Mapping[str, Any]],
                    observation_to_bottle: Mapping[str, str],
                    level_tolerance_pct: float,
                    min_recognition_confidence: float) -> AuditSnapshot:
    context = _scope_payload(scope)
    if not isinstance(request_key_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", request_key_hash):
        raise AuditSnapshotError("INVALID_REQUEST_KEY_HASH")
    rows = tuple(inventory_rows)
    if type(inventory_total) is not int or inventory_total <= 0 or len(rows) != inventory_total:
        raise AuditSnapshotError("INCOMPLETE_OR_EMPTY_INVENTORY")
    inventory = []
    seen_bottles = set()
    for row in rows:
        if not isinstance(row, Mapping) or "NivelActual" not in row:
            raise AuditSnapshotError("CANONICAL_BOTTLE_ROW_REQUIRED")
        bottle_id = _uuid(row.get("BotellaID"))
        unit_id = _uuid(row.get("EmpresaID"))
        socio_id = _uuid(row.get("SocioID"))
        bind_bottle_to_investigation(scope, bottle_id=bottle_id, bottle_row=row)
        if bottle_id in seen_bottles:
            raise AuditSnapshotError("DUPLICATE_BOTTLE")
        seen_bottles.add(bottle_id)
        inventory.append({"BotellaID": bottle_id, "EmpresaID": unit_id,
                          "SocioID": socio_id, "NivelActual": _number(
                              row["NivelActual"], 100.0, nullable=True)})
    inventory.sort(key=lambda row: row["BotellaID"])

    captures = []
    seen_observations = set()
    for row in observations:
        if not isinstance(row, Mapping):
            raise AuditSnapshotError("CAPTURE_ROW_REQUIRED")
        observation_id = _text(row.get("observation_id"))
        if observation_id in seen_observations:
            raise AuditSnapshotError("DUPLICATE_OBSERVATION")
        seen_observations.add(observation_id)
        quantity = row.get("observed_quantity")
        if type(quantity) is not int or quantity < 0:
            raise AuditSnapshotError("INVALID_OBSERVED_QUANTITY")
        if "observed_level_pct" not in row:
            raise AuditSnapshotError("OBSERVED_LEVEL_REQUIRED")
        evidence_id = row.get("evidence_id")
        captures.append({
            "observation_id": observation_id,
            "observed_reference": _text(row.get("observed_reference")),
            "observed_quantity": quantity,
            "observed_level_pct": _number(row["observed_level_pct"], 100.0, nullable=True),
            "recognition_confidence": _number(row.get("recognition_confidence"), 1.0, nullable=True),
            "evidence_id": _text(evidence_id) if evidence_id is not None else None,
        })
    captures.sort(key=lambda row: row["observation_id"])
    if not isinstance(observation_to_bottle, Mapping):
        raise AuditSnapshotError("CANONICAL_MAPPING_REQUIRED")
    mapping = {}
    for raw_observation_id, raw_bottle_id in observation_to_bottle.items():
        observation_id = _text(raw_observation_id)
        bottle_id = _uuid(raw_bottle_id)
        if observation_id in mapping or observation_id not in seen_observations or bottle_id not in seen_bottles:
            raise AuditSnapshotError("MAPPING_OUTSIDE_SNAPSHOT")
        mapping[observation_id] = bottle_id
    tolerance = _number(level_tolerance_pct, 100.0)
    confidence = _number(min_recognition_confidence, 1.0)
    # The persisted path uses the hashed opaque key as its effective key.
    # Existing stateless endpoint fingerprints are not migrated or equated to
    # this canonical persisted request; both reuse the same v2 reconciler.
    result = get_cava_blind_audit_operational_service().reconcile(
        inventory_rows=[{"botella_id": row["BotellaID"],
                         "porcentaje_restante": row["NivelActual"]} for row in inventory],
        observations=captures, observation_to_bottle=mapping,
        idempotency_key=request_key_hash,
        level_tolerance_pct=tolerance, min_recognition_confidence=confidence,
    )
    if result.get("automatic_inventory_adjustment") is not False or result.get("automatic_inventory_movement") is not False:
        raise AuditSnapshotError("NON_READ_ONLY_AUDIT_RESULT")
    fingerprint = result.get("request_fingerprint")
    version = result.get("fingerprint_version")
    if type(version) is not int or version <= 0 or not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        raise AuditSnapshotError("INVALID_RECONCILIATION_FINGERPRINT")
    payload = {
        "snapshot_version": 1, "scope": context,
        "request_key_hash": request_key_hash,
        "inventory_total": inventory_total, "inventory": inventory,
        "observations": captures, "mapping": mapping,
        "level_tolerance_pct": tolerance, "min_recognition_confidence": confidence,
        "result": result,
    }
    encoded = _encode(payload)
    return AuditSnapshot(scope, request_key_hash, fingerprint, version, encoded, _sha(encoded))


def prepare_audit_snapshot(*, scope: InvestigationScope, request_key: str,
                           inventory_rows: Iterable[Mapping[str, Any]], inventory_total: int,
                           observations: Iterable[Mapping[str, Any]],
                           observation_to_bottle: Mapping[str, str],
                           level_tolerance_pct: float,
                           min_recognition_confidence: float) -> AuditSnapshot:
    """Pure preparation only. All policy parameters are explicit effective values."""
    return _build_snapshot(
        scope=scope, request_key_hash=_sha(_text(request_key)),
        inventory_rows=inventory_rows, inventory_total=inventory_total,
        observations=observations, observation_to_bottle=observation_to_bottle,
        level_tolerance_pct=level_tolerance_pct,
        min_recognition_confidence=min_recognition_confidence,
    )


def verified_audit_findings(snapshot: AuditSnapshot, *,
                            scope: InvestigationScope) -> tuple[AuditFinding, ...]:
    """Verify trusted stored bytes and recompute findings using the same reconciler.

    The requester may differ from the original auditor. The authorized
    company/unit/branch must match, and the SQL adapter must independently
    revalidate the requester's current RBAC and historical evidence.
    """
    if not isinstance(snapshot, AuditSnapshot):
        raise AuditSnapshotError("CANONICAL_SNAPSHOT_REQUIRED")
    original = _scope_payload(snapshot.scope)
    current = _scope_payload(scope)
    if any(original[k] != current[k] for k in ("empresa_id", "unidad_negocio_id", "sucursal_id")):
        raise AuditSnapshotError("AUDIT_SCOPE_MISMATCH")
    if not isinstance(snapshot.snapshot_json, str) or _sha(snapshot.snapshot_json) != snapshot.snapshot_sha256:
        raise AuditSnapshotError("SNAPSHOT_HASH_MISMATCH")
    try:
        payload = json.loads(snapshot.snapshot_json)
        if payload.get("scope") != original or type(payload.get("snapshot_version")) is not int or payload["snapshot_version"] != 1:
            raise AuditSnapshotError("SNAPSHOT_CONTEXT_OR_VERSION_MISMATCH")
        rebuilt = _build_snapshot(
            scope=snapshot.scope, request_key_hash=snapshot.request_key_hash,
            inventory_rows=payload["inventory"], inventory_total=payload["inventory_total"],
            observations=payload["observations"], observation_to_bottle=payload["mapping"],
            level_tolerance_pct=payload["level_tolerance_pct"],
            min_recognition_confidence=payload["min_recognition_confidence"],
        )
        if rebuilt != snapshot:
            raise AuditSnapshotError("SNAPSHOT_RECONCILIATION_MISMATCH")
        return tuple(AuditFinding(
            status=BlindAuditStatus(row["status"]),
            expected_bottle_id=row["expected_bottle_id"],
            observation_id=row["observation_id"],
            expected_quantity=row["expected_quantity"],
            observed_quantity=row["observed_quantity"],
            expected_level_pct=row["expected_level_pct"],
            observed_level_pct=row["observed_level_pct"],
            reason=row["reason"],
        ) for row in payload["result"]["findings"])
    except AuditSnapshotError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, PermissionError, OverflowError) as exc:
        raise AuditSnapshotError("INVALID_STORED_SNAPSHOT") from exc
