"""EDARSAHUB_QA metadata only. The canonical consent journal is the sole authority."""
from datetime import datetime, timezone, timedelta
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
import re

from modules.agent_harness import sql_lab_metadata_policy as policy
from tools.mirror_sync import worker_lifecycle_recovery as gates

OP = "LAB_QA_DBA_ACCREDITATION"
GATE = "LAB-EDARSAHUB-QA-DBA"
DOMAIN = policy.DBA_AUTHORITY_DOMAIN
PROFILE = "LAB_EDARSAHUB_QA_SCHEMA_METADATA_V1"


def require(ok):
    if not ok:
        raise gates.GateAuthorizationError("LAB_QA_DBA_SCOPE_INVALID")


def normalize(s):
    require(isinstance(s, dict) and set(s) == {
        "operation", "profile_code", "server_id", "expected_server_name",
        "database", "login", "host", "port", "handoff_id", "isolation_confirmed",
    })
    require(s["operation"] == OP and s["profile_code"] == PROFILE)
    require(s["database"] == "EDARSAHUB_QA" and s["login"] == "HRLectura")
    require(s["isolation_confirmed"] is True)
    require(all(type(v) is str for k, v in s.items() if k not in ("port", "isolation_confirmed")))
    require(policy.UUID_RE.fullmatch(s["server_id"]) and s["server_id"] == s["server_id"].lower())
    require(re.fullmatch(r"HO-[A-Z0-9-]{5,115}", s["handoff_id"]))
    require(re.fullmatch(r"[A-Za-z0-9_.\\-]{1,128}", s["expected_server_name"]))
    require(type(s["port"]) is int and 1 <= s["port"] <= 65535 and s["port"] not in (8017, 8018))
    try:
        addr = IPv4Address(s["host"])
    except ValueError as exc:
        raise gates.GateAuthorizationError("LAB_QA_PRIVATE_ROUTE_REQUIRED") from exc
    require(any(addr in IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
    return dict(s)


def build(doc):
    s = normalize(doc["administrative_scope"])
    require(doc["gate_id"] == GATE and doc["authorization_id"] == "GO-" + GATE)
    require(doc["scope"] == {"domains": [DOMAIN], "allowed_paths": []})
    require(doc["authorized_operations"] == [OP] and doc["mutation_authorized"] is False)
    require(doc["authorization_class"] == gates.ADMINISTRATIVE_AUTHORIZATION_CLASS)
    require(doc["administrative_mutation_authorized"] is True and doc["revoked"] is False)
    require(doc["production_allowed"] is False and doc["production_touched"] is False)
    require(doc["actor_roles"] == ["SUPERADMIN"])
    cv = doc["consent_evidence"]
    require(cv.get("dual_channel_verified") is True and cv.get("approval_verified") is True)
    require(cv.get("consent_request_id") and cv.get("approval_id"))
    fields = dict(attestation_id=GATE, authorization_ref=doc["authorization_id"],
                  server_id=s["server_id"], system_family="EDARSAHUB_QA",
                  expected_server_name=s["expected_server_name"], expected_database=s["database"],
                  expected_login=s["login"], attested_by=doc["granted_by"],
                  issued_at_utc=doc["granted_at_utc"], expires_at_utc=doc["expires_at_utc"])
    return policy.LabIsolationAttestation(
        **fields, binding_sha256=policy.compute_lab_attestation_binding_sha256(**fields))


def issue(doc):
    att = build(doc)
    policy.verify_lab_isolation_attestation(att, expected_system_family="EDARSAHUB_QA",
                                          verify_authority=False)
    doc["lab_attestation_binding_sha256"] = att.binding_sha256


def resolve(state_root=None, server=None):
    root = Path(state_root) if state_root is not None else policy._default_worker_state_root()
    try:
        doc = gates._read_json_safe(gates._authorization_dir(root) / (GATE + ".json"))
        if not doc:
            return None
        att = build(doc)
        scope = doc["administrative_scope"]
        if server is not None:
            require(server.get("host") == scope["host"] and str(server.get("port")) == str(scope["port"]))
        now = datetime.now(timezone.utc)
        granted = gates._parse_iso_utc_dt(doc["granted_at_utc"])
        expires = gates._parse_iso_utc_dt(doc["expires_at_utc"])
        ttl = doc["ttl_hours"]
        require(type(ttl) is int and 1 <= ttl <= 24 and granted <= now < expires
                and expires - granted <= timedelta(hours=ttl))
        digest = gates.compute_authorization_scope_digest(
            domain=DOMAIN, gate_id=GATE, objective=doc["objective"], authorized_operations=[OP],
            allowed_paths=[], source_sha256={}, base_head_sha=doc["base_head_sha"],
            ttl_hours=ttl, verification_tests=doc["verification_tests"], rollback_plan=doc["rollback_plan"],
            authorization_class=gates.ADMINISTRATIVE_AUTHORIZATION_CLASS, administrative_scope=scope)
        require(digest == doc["scope_digest"])
        gates._verify_materialized_scoped_consent(
            doc, actor={"usuario_id": doc["sql_usuario_id"], "email": doc["granted_by"]},
            domain=DOMAIN, digest=digest, authorization_class=gates.ADMINISTRATIVE_AUTHORIZATION_CLASS,
            scope_field="administrative_scope", approved_scope=scope, state_root=root,
            granted=granted, now=now, require_human_request=True)
        return policy.verify_lab_isolation_attestation(att, expected_system_family="EDARSAHUB_QA",
                                                      state_root=root, now_utc=now)
    except (KeyError, AttributeError, TypeError, ValueError, OSError, gates.GateAuthorizationError,
            policy.LabMetadataPolicyError):
        return None
