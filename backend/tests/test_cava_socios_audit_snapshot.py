"""Offline tests of canonical Cavas audit snapshot; never use live SQL."""
from dataclasses import replace
from decimal import Decimal
import json
from uuid import UUID

import pytest

from modules.cava_socios.audit_snapshot import (
    AuditSnapshotError, prepare_audit_snapshot, verified_audit_findings,
)
from modules.cava_socios.blind_audit import BlindAuditStatus
from modules.cava_socios.evidence_chain import sha256_bytes
from modules.cava_socios.investigation_scope import InvestigationScope, InvestigationScopeError

UNIT = UUID("11111111-1111-4111-8111-111111111111")
OTHER_UNIT = UUID("22222222-2222-4222-8222-222222222222")
B1 = "33333333-3333-4333-8333-333333333333"
B2 = "44444444-4444-4444-8444-444444444444"
SOCIO = "55555555-5555-4555-8555-555555555555"
SCOPE = InvestigationScope(1, UNIT, 2, 3)
TOKEN = "opaque-test-audit-key"


def _args():
    return dict(
        scope=SCOPE, request_key=TOKEN, inventory_total=2,
        inventory_rows=[
            {"BotellaID": B1, "EmpresaID": UNIT, "SocioID": SOCIO,
             "NivelActual": Decimal("0.00")},
            {"BotellaID": B2, "EmpresaID": UNIT, "SocioID": SOCIO,
             "NivelActual": None},
        ],
        observations=[{
            "observation_id": "O1", "observed_reference": "scan:O1",
            "observed_quantity": 1, "observed_level_pct": 0,
            "recognition_confidence": .99, "evidence_id": "evidence-1",
        }],
        observation_to_bottle={"O1": B1},
        level_tolerance_pct=5, min_recognition_confidence=.90,
    )


def test_snapshot_is_reproducible_and_preserves_null_and_zero():
    args = _args()
    first = prepare_audit_snapshot(**args)
    args["inventory_rows"].reverse()
    second = prepare_audit_snapshot(**args)
    assert first == second
    assert TOKEN not in first.snapshot_json
    assert first.request_key_hash == sha256_bytes(TOKEN.encode())
    assert first.snapshot_sha256 == sha256_bytes(first.snapshot_json.encode())
    findings = verified_audit_findings(first, scope=SCOPE)
    assert {f.status for f in findings} == {BlindAuditStatus.MATCH, BlindAuditStatus.MISSING}
    assert next(f for f in findings if f.expected_bottle_id == B1).expected_level_pct == 0
    assert next(f for f in findings if f.expected_bottle_id == B2).expected_level_pct is None


def test_changed_content_or_policy_conflicts_under_same_request_hash():
    args = _args()
    first = prepare_audit_snapshot(**args)
    args["observations"][0]["observed_level_pct"] = 40
    changed = prepare_audit_snapshot(**args)
    args["level_tolerance_pct"] = 50
    policy = prepare_audit_snapshot(**args)
    assert first.request_key_hash == changed.request_key_hash == policy.request_key_hash
    assert len({first.audit_fingerprint, changed.audit_fingerprint, policy.audit_fingerprint}) == 3
    assert len({first.snapshot_sha256, changed.snapshot_sha256, policy.snapshot_sha256}) == 3
    assert verified_audit_findings(changed, scope=SCOPE)[0].status is BlindAuditStatus.LEVEL_MISMATCH


def test_rejects_incomplete_inventory_duplicate_and_wrong_unit():
    args = _args()
    args["inventory_total"] = 3
    with pytest.raises(AuditSnapshotError, match="INCOMPLETE_OR_EMPTY_INVENTORY"):
        prepare_audit_snapshot(**args)
    args = _args()
    args["inventory_rows"][1]["BotellaID"] = B1
    with pytest.raises(AuditSnapshotError, match="DUPLICATE_BOTTLE"):
        prepare_audit_snapshot(**args)
    args = _args()
    args["inventory_rows"][1]["EmpresaID"] = OTHER_UNIT
    with pytest.raises(InvestigationScopeError, match="BOTTLE_SCOPE_MISMATCH"):
        prepare_audit_snapshot(**args)


@pytest.mark.parametrize("key,value", [
    ("observed_quantity", True), ("observed_quantity", 1.5),
    ("observed_level_pct", float("nan")), ("observed_level_pct", -1),
    ("recognition_confidence", True), ("recognition_confidence", 2),
])
def test_invalid_capture_values_fail_closed(key, value):
    args = _args()
    args["observations"][0][key] = value
    with pytest.raises(AuditSnapshotError):
        prepare_audit_snapshot(**args)


def test_mapping_must_stay_within_expected_inventory_and_capture():
    args = _args()
    args["observation_to_bottle"] = {"O2": B1}
    with pytest.raises(AuditSnapshotError, match="MAPPING_OUTSIDE_SNAPSHOT"):
        prepare_audit_snapshot(**args)
    args = _args()
    args["observation_to_bottle"] = {"O1": str(OTHER_UNIT)}
    with pytest.raises(AuditSnapshotError, match="MAPPING_OUTSIDE_SNAPSHOT"):
        prepare_audit_snapshot(**args)


def test_hash_validity_alone_does_not_make_a_finding_valid():
    snapshot = prepare_audit_snapshot(**_args())
    with pytest.raises(AuditSnapshotError, match="SNAPSHOT_HASH_MISMATCH"):
        verified_audit_findings(replace(snapshot, snapshot_json=snapshot.snapshot_json + " "), scope=SCOPE)
    payload = json.loads(snapshot.snapshot_json)
    payload["result"]["findings"][0]["status"] = "MISSING"
    tampered = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    with pytest.raises(AuditSnapshotError, match="SNAPSHOT_RECONCILIATION_MISMATCH"):
        verified_audit_findings(replace(snapshot, snapshot_json=tampered,
            snapshot_sha256=sha256_bytes(tampered.encode())), scope=SCOPE)
    with pytest.raises(AuditSnapshotError, match="SNAPSHOT_RECONCILIATION_MISMATCH"):
        verified_audit_findings(replace(snapshot, audit_fingerprint="0" * 64), scope=SCOPE)


def test_only_same_company_unit_branch_may_read_snapshot():
    snapshot = prepare_audit_snapshot(**_args())
    assert verified_audit_findings(snapshot, scope=replace(SCOPE, usuario_id=4))
    for scope in (replace(SCOPE, empresa_id=9), replace(SCOPE, sucursal_id=9),
                  replace(SCOPE, unidad_negocio_id=OTHER_UNIT)):
        with pytest.raises(AuditSnapshotError, match="AUDIT_SCOPE_MISMATCH"):
            verified_audit_findings(snapshot, scope=scope)
