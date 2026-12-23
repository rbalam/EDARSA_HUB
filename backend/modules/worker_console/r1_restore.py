"""R1: restauración de 7 controles de doble autorización de SUPERADMIN con 3 aprobaciones humanas canónicas.

Aprobadores: SUPERADMIN (SEC_RBAC, TABLAJERIA, CAVA_SOCIOS). Ejecutor: RBAC_ADMIN distinto de todo aprobador.
"""
from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping

from core.rbac_helper_sql import es_superadmin
from core.sql_first.db import fetch_all_dict_readonly, fetch_one_dict_readonly, sql_connection
from tools.mirror_sync import worker_lifecycle_recovery as L

from .governance_review import REPO_ROOT, STATE_ROOT, GovernanceError

R1_SQL_FILE = REPO_ROOT / "memory" / "R1_RESTAURAR_7_CONTROLES_DOBLE_AUTORIZACION_20261223.sql"
R1_GATE_ID = "R1-RESTAURAR-7-CONTROLES-DOBLE-AUTORIZACION-20261223"
R1_IDS = (101, 112, 123, 130, 138, 300, 325)
R1_DOMAINS = ("SEC_RBAC", "TABLAJERIA", "CAVA_SOCIOS")
INCIDENT_ID = "INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223"
FULL_ACCESS_TAG = "P0-SUPERADMIN-FULL-ACCESS-20261223"
RESTORE_TAG = "P0-R1-RESTORE-DUAL-AUTH-20261223"
_IDS_SQL = ",".join(str(i) for i in R1_IDS)


def _digest() -> str:
    try:
        return hashlib.sha256(R1_SQL_FILE.read_bytes()).hexdigest()
    except OSError as exc:
        raise GovernanceError("R1_SCRIPT_UNAVAILABLE", 503) from exc


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _sql_user(current_user: Mapping[str, Any]) -> Dict[str, Any]:
    email = str(current_user.get("email") or "").strip().lower()
    row = fetch_one_dict_readonly(
        "SELECT UsuarioID FROM dbo.Usuario_Catalogo WHERE LOWER(Email) = %s AND Activo = 1", [email]
    )
    if not email or not row:
        raise GovernanceError("R1_SQL_USER_REQUIRED", 403)
    return {"usuario_id": int(row["UsuarioID"]), "email": email}


def _rows() -> List[Dict[str, Any]]:
    return fetch_all_dict_readonly(
        f"""SELECT prm.PermisoRolModuloID AS id, m.CodigoModulo AS modulo, prm.Activo, prm.Permitido,
                   prm.RequiereAutorizacion, prm.NivelAutorizacionRequerido, prm.ModifiedBy
            FROM dbo.Usuario_PermisosRolModulo prm JOIN dbo.Usuario_Modulos m ON m.ModuloID = prm.ModuloID
            WHERE prm.PermisoRolModuloID IN ({_IDS_SQL}) AND prm.RolID = 6 ORDER BY prm.PermisoRolModuloID""",
        [],
    )


def _state(rows: List[Dict[str, Any]]) -> str:
    if len(rows) != len(R1_IDS):
        return "INCONSISTENTE"
    if all(r["Activo"] and r["Permitido"] and not r["RequiereAutorizacion"] and r["ModifiedBy"] == FULL_ACCESS_TAG for r in rows):
        return "PENDIENTE"
    if all(not r["Activo"] and not r["Permitido"] and r["RequiereAutorizacion"] and int(r["NivelAutorizacionRequerido"] or 0) == 2 for r in rows):
        return "RESTAURADO"
    return "INCONSISTENTE"


def _approvals(digest: str) -> Dict[str, Dict[str, Any]]:
    now = _now().strftime("%Y-%m-%dT%H:%M:%SZ")
    found: Dict[str, Dict[str, Any]] = {}
    for path in sorted((STATE_ROOT / "maintenance" / "approvals").glob("APPROVAL-R1-*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (
            doc.get("gate_id") == R1_GATE_ID and doc.get("scope_digest") == digest and doc.get("domain") in R1_DOMAINS
            and doc.get("revoked") is not True and doc.get("consumed") is not True and str(doc.get("expires_at_utc")) > now
        ):
            found[doc["domain"]] = {k: doc.get(k) for k in ("approval_id", "domain", "email", "usuario_id", "approved_at_utc", "expires_at_utc")}
    return found


def status(current_user: Mapping[str, Any]) -> Dict[str, Any]:
    digest, rows = _digest(), _rows()
    approvals = _approvals(digest)
    me = _sql_user(current_user)
    approver_ids = {a["usuario_id"] for a in approvals.values()}
    state = _state(rows)
    return {
        "gate_id": R1_GATE_ID,
        "incident_id": INCIDENT_ID,
        "scope_digest": digest,
        "state": state,
        "rows": rows,
        "domains": list(R1_DOMAINS),
        "approvals": approvals,
        "can_approve": es_superadmin(current_user) and state == "PENDIENTE",
        "can_execute": state == "PENDIENTE" and len(approvals) == len(R1_DOMAINS) and me["usuario_id"] not in approver_ids,
        "executor_is_approver": me["usuario_id"] in approver_ids,
        "shared_with_production": True,
    }


def approve(domain: str, current_user: Mapping[str, Any]) -> Dict[str, Any]:
    domain = str(domain or "").strip().upper()
    if domain not in R1_DOMAINS:
        raise GovernanceError("R1_DOMAIN_INVALID")
    if not es_superadmin(current_user):
        raise GovernanceError("R1_APPROVER_SUPERADMIN_REQUIRED", 403)
    if _state(_rows()) != "PENDIENTE":
        raise GovernanceError("R1_NOT_PENDING", 409)
    digest = _digest()
    existing = _approvals(digest).get(domain)
    if existing:
        return {"status": "ALREADY_APPROVED", "approval": existing}
    me = _sql_user(current_user)
    doc = L.record_human_approval_artifact(
        approval_id=f"APPROVAL-R1-{domain}-{digest[:12].upper()}-{uuid.uuid4().hex[:6].upper()}",
        usuario_id=me["usuario_id"], email=me["email"], gate_id=R1_GATE_ID, domain=domain,
        scope_digest=digest, ttl_hours=72, state_root=STATE_ROOT,
    )
    return {"status": "APPROVED", "approval": {k: doc.get(k) for k in ("approval_id", "domain", "email", "approved_at_utc", "expires_at_utc")}}


def _consume(approvals: Dict[str, Dict[str, Any]]) -> None:
    stamp = _now().strftime("%Y-%m-%dT%H:%M:%SZ")
    for a in approvals.values():
        path = STATE_ROOT / "maintenance" / "approvals" / f"{a['approval_id']}.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc.update(consumed=True, consumed_at_utc=stamp, consumed_by_gate_id=R1_GATE_ID)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)


def execute(current_user: Mapping[str, Any], client_ip: str | None) -> Dict[str, Any]:
    st = status(current_user)
    if st["state"] != "PENDIENTE":
        raise GovernanceError("R1_NOT_PENDING", 409)
    if len(st["approvals"]) != len(R1_DOMAINS):
        raise GovernanceError("R1_APPROVALS_INCOMPLETE", 409)
    if st["executor_is_approver"]:
        raise GovernanceError("R1_EXECUTOR_MUST_DIFFER_FROM_APPROVERS", 403)
    me = _sql_user(current_user)
    details = {
        "incident_id": INCIDENT_ID, "gate_id": R1_GATE_ID, "scope_digest": st["scope_digest"], "ids": list(R1_IDS),
        "antes": {"Activo": 1, "Permitido": 1, "RequiereAutorizacion": 0, "Nivel": None},
        "despues": {"Activo": 0, "Permitido": 0, "RequiereAutorizacion": 1, "Nivel": 2},
        "aprobaciones": [a["approval_id"] for a in st["approvals"].values()], "ejecutor": me["email"],
    }
    with sql_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                f"""SELECT COUNT(*) FROM dbo.Usuario_PermisosRolModulo WITH (UPDLOCK, HOLDLOCK)
                    WHERE PermisoRolModuloID IN ({_IDS_SQL}) AND RolID = 6 AND Activo = 1 AND Permitido = 1
                      AND RequiereAutorizacion = 0 AND ModifiedBy = %s""",
                (FULL_ACCESS_TAG,),
            )
            if int(cur.fetchone()[0]) != len(R1_IDS):
                raise GovernanceError("R1_PRECONDITION_FAILED", 409)
            cur.execute(
                f"""UPDATE dbo.Usuario_PermisosRolModulo
                    SET Activo = 0, Permitido = 0, RequiereAutorizacion = 1, NivelAutorizacionRequerido = 2,
                        RestriccionPropietario = 0, RestriccionSucursal = 0, ModifiedBy = %s, FechaModificacion = SYSDATETIME()
                    WHERE PermisoRolModuloID IN ({_IDS_SQL}) AND RolID = 6""",
                (RESTORE_TAG,),
            )
            if cur.rowcount != len(R1_IDS):
                raise GovernanceError("R1_UNEXPECTED_ROWCOUNT", 409)
            cur.execute(
                """INSERT INTO dbo.Usuario_RBAC_Bitacora
                   (EventoUUID, FechaEvento, Tipo, Accion, Resultado, Descripcion, Detalles, IP, AdministradorID, AdministradorEmail)
                   VALUES (%s, SYSDATETIME(), 'PERMISO', 'RESTAURAR_CONTROL_AUTORIZACION', 'exitoso', %s, %s, %s, %s, %s)""",
                (str(uuid.uuid4()), f"Restauración R1 de 7 controles de doble autorización ({INCIDENT_ID})",
                 json.dumps(details, ensure_ascii=False), client_ip, me["usuario_id"], me["email"]),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    _consume(st["approvals"])
    after = _rows()
    return {"status": "EXECUTED", "state": _state(after), "rows": after, "audit": details}
