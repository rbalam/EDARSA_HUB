"""Offline RH trusted SQL case owner. Not wired into routes or access endpoints."""
from __future__ import annotations

from uuid import UUID
from modules.rh.integridad_access_resolver import VerifiedCaseFacts

_CASE_ACCESS_SQL = """
SELECT
  e.PublicUUID AS CasePublicUUID,
  e.EmpresaID AS EmpresaID,
  e.UnidadNegocioID AS UnidadNegocioID,
  c.Activo AS CaseActive,
  c.Confidencial AS CaseConfidential,
  a.UsuarioID AS AssignedActorID,
  a.AsignacionActiva AS AssignmentActive,
  a.FechaFinUTC AS AssignmentEndedAt,
  cf.Verificado AS ConflictChecked,
  cf.TieneConflicto AS HasConflict,
  cf.VerificadoPorUsuarioID AS ConflictReviewerID,
  CAST(CASE WHEN EXISTS (
    SELECT 1 FROM dbo.RH_Integridad_CasoRevocaciones r
    WHERE r.AsignacionID = a.AsignacionID AND r.Revocado = 1
  ) THEN 1 ELSE 0 END AS bit) AS AccessRevoked
FROM dbo.COA_Expedientes e
INNER JOIN dbo.RH_Integridad_Casos c ON c.ExpedienteID = e.ExpedienteID
INNER JOIN dbo.RH_Integridad_CasoAsignaciones a ON a.IntegridadCasoID = c.IntegridadCasoID
LEFT JOIN dbo.RH_Integridad_CasoConflictos cf ON cf.AsignacionID = a.AsignacionID
WHERE e.PublicUUID = %s AND a.UsuarioID = %s
"""
_ACTOR_ACTIVE_SQL = """
SELECT Activo AS ActorActive
FROM dbo.Usuario_Catalogo
WHERE UsuarioID = %s
"""


def _is_true(value: object) -> bool:
    return value is True or (type(value) is int and value == 1)


def _is_false(value: object) -> bool:
    return value is False or (type(value) is int and value == 0)


class SqlIntegrityCaseOwner:
    """Implements TrustedCaseOwner. Explicitly disabled at application wiring."""

    def load_case_access_facts(self, case_id: UUID, actor_id: int) -> VerifiedCaseFacts | None:
        if not isinstance(case_id, UUID) or case_id.int == 0 or type(actor_id) is not int or actor_id <= 0:
            return None
        from core.sql_first.db import fetch_one_dict_readonly
        try:
            row = fetch_one_dict_readonly(_CASE_ACCESS_SQL, [str(case_id), actor_id])
            if not isinstance(row, dict):
                return None
            canonical_id = row.get("CasePublicUUID")
            if not isinstance(canonical_id, UUID):
                canonical_id = UUID(str(canonical_id))
            if canonical_id != case_id:
                return None
            empresa_id = row.get("EmpresaID")
            if type(empresa_id) is not int or empresa_id <= 0:
                return None
            unidad = row.get("UnidadNegocioID")
            if unidad is not None and not isinstance(unidad, UUID):
                unidad = UUID(str(unidad))
            if unidad is not None and unidad.int == 0:
                return None
            if type(row.get("AssignedActorID")) is not int or row["AssignedActorID"] != actor_id:
                return None
            reviewer = row.get("ConflictReviewerID")
            independent = type(reviewer) is int and reviewer > 0 and reviewer != actor_id
            verified = _is_true(row.get("ConflictChecked")) and independent
            no_conflict = verified and _is_false(row.get("HasConflict"))
            ended = row.get("AssignmentEndedAt") is not None
            return VerifiedCaseFacts(
                case_id=canonical_id, empresa_id=empresa_id, unidad_id=unidad,
                case_active=_is_true(row.get("CaseActive")),
                case_confidential=_is_true(row.get("CaseConfidential")),
                assigned_actor_id=actor_id,
                assignment_active=_is_true(row.get("AssignmentActive")) and not ended,
                conflict_checked=verified, has_conflict=not no_conflict,
                access_revoked=not _is_false(row.get("AccessRevoked")),
            )
        except Exception:
            return None

    def actor_is_active(self, actor_id: int) -> bool:
        if type(actor_id) is not int or actor_id <= 0:
            return False
        from core.sql_first.db import fetch_one_dict_readonly
        try:
            row = fetch_one_dict_readonly(_ACTOR_ACTIVE_SQL, [actor_id])
            return isinstance(row, dict) and _is_true(row.get("ActorActive"))
        except Exception:
            return False
