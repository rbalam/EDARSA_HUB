"""Read-only identity resolution for RH WhatsApp attendance.

This module links an inbound WhatsApp E.164 number to the existing HCM identity
chain. A matching phone is NOT proof of possession: the returned identity stays
PENDING_PHONE_VERIFICATION and cannot authorize attendance by itself.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from modules.rh import repository as rh_repository


class WhatsAppIdentityResolutionError(ValueError):
    """Fail-closed identity resolution error."""


_E164 = re.compile(r"^\+[1-9][0-9]{7,14}$")


def _positive_scope_ids(values: object, field: str) -> tuple[int, ...]:
    if not isinstance(values, (list, tuple, set, frozenset)):
        raise WhatsAppIdentityResolutionError(f"{field}_INVALID")
    parsed: set[int] = set()
    for value in values:
        if isinstance(value, bool):
            raise WhatsAppIdentityResolutionError(f"{field}_INVALID")
        if isinstance(value, int):
            number = value
        elif isinstance(value, str) and value.isdigit():
            number = int(value)
        else:
            raise WhatsAppIdentityResolutionError(f"{field}_INVALID")
        if number <= 0:
            raise WhatsAppIdentityResolutionError(f"{field}_INVALID")
        parsed.add(number)
    if not parsed:
        raise WhatsAppIdentityResolutionError(f"{field}_EMPTY")
    return tuple(sorted(parsed))


def _canonical_e164(value: object) -> str:
    if not isinstance(value, str):
        raise WhatsAppIdentityResolutionError("WHATSAPP_PHONE_INVALID")
    candidate = value.strip()
    if candidate.lower().startswith("whatsapp:"):
        candidate = candidate[len("whatsapp:"):].strip()
    candidate = re.sub(r"[\s().-]", "", candidate)
    if not _E164.fullmatch(candidate):
        raise WhatsAppIdentityResolutionError("WHATSAPP_PHONE_NOT_E164")
    return candidate


def resolve_rh_whatsapp_identity(
    *,
    server: Mapping[str, Any],
    sender_phone: str,
    allowed_empresa_ids: object,
    allowed_sucursal_ids: object,
) -> dict[str, Any]:
    """Resolve one active RH -> Usuario -> Gobierno_Persona link, without writes.

    The phone must be stored in canonical E.164 form and match BOTH
    RH_Colaboradores_Expediente.TelefonoMovil and Usuario_Catalogo.Celular.
    The employee, user, persona link, person and branch must be active.
    Company and branch are always constrained by caller-supplied effective RBAC.
    """
    if not isinstance(server, Mapping) or not all(
        str(server.get(key) or "").strip()
        for key in ("host", "database", "username")
    ):
        raise WhatsAppIdentityResolutionError("EDARSAHUB_SERVER_CONFIG_INVALID")

    phone = _canonical_e164(sender_phone)
    empresa_ids = _positive_scope_ids(allowed_empresa_ids, "EMPRESA_SCOPE")
    sucursal_ids = _positive_scope_ids(allowed_sucursal_ids, "SUCURSAL_SCOPE")

    empresa_slots = ", ".join(["%s"] * len(empresa_ids))
    sucursal_slots = ", ".join(["%s"] * len(sucursal_ids))
    query = f"""
        SELECT TOP (2)
            c.ColaboradorID AS colaborador_id,
            c.UsuarioID AS usuario_id,
            pv.PersonaID AS persona_id,
            s.EmpresaID AS empresa_id,
            c.SucursalID AS sucursal_id
        FROM dbo.RH_Colaboradores_Expediente AS c
        INNER JOIN dbo.Usuario_Catalogo AS u
            ON u.UsuarioID = c.UsuarioID
           AND u.Activo = 1
        INNER JOIN dbo.Gobierno_PersonaVinculo AS pv
            ON pv.UsuarioID = u.UsuarioID
           AND pv.Activo = 1
        INNER JOIN dbo.Gobierno_Persona AS p
            ON p.PersonaID = pv.PersonaID
           AND p.Activo = 1
        INNER JOIN dbo.Sistema_Sucursales AS s
            ON s.SucursalID = c.SucursalID
           AND s.Activo = 1
        WHERE c.Colaborador_Activo = 1
          AND UPPER(LTRIM(RTRIM(ISNULL(c.Estatus_Laboral, '')))) = 'ACTIVO'
          AND LTRIM(RTRIM(ISNULL(c.TelefonoMovil, ''))) = %s
          AND LTRIM(RTRIM(ISNULL(u.Celular, ''))) = %s
          AND c.SucursalID IN ({sucursal_slots})
          AND s.EmpresaID IN ({empresa_slots})
        ORDER BY c.ColaboradorID, pv.PersonaID
    """
    params = (phone, phone, *sucursal_ids, *empresa_ids)

    rows = rh_repository.execute_hub_query_params(dict(server), query, params)
    if not isinstance(rows, list):
        raise WhatsAppIdentityResolutionError("WHATSAPP_IDENTITY_QUERY_INVALID")
    if len(rows) == 0:
        raise WhatsAppIdentityResolutionError("WHATSAPP_IDENTITY_NOT_FOUND")
    if len(rows) != 1:
        raise WhatsAppIdentityResolutionError("WHATSAPP_IDENTITY_NOT_UNIQUE")

    row = rows[0]
    if not isinstance(row, Mapping):
        raise WhatsAppIdentityResolutionError("WHATSAPP_IDENTITY_ROW_INVALID")

    required = ("colaborador_id", "usuario_id", "persona_id", "empresa_id", "sucursal_id")
    identity: dict[str, int] = {}
    for field in required:
        value = row.get(field)
        if isinstance(value, bool):
            raise WhatsAppIdentityResolutionError("WHATSAPP_IDENTITY_INCOMPLETE")
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise WhatsAppIdentityResolutionError("WHATSAPP_IDENTITY_INCOMPLETE") from None
        if number <= 0:
            raise WhatsAppIdentityResolutionError("WHATSAPP_IDENTITY_INCOMPLETE")
        identity[field] = number

    if identity["empresa_id"] not in empresa_ids:
        raise WhatsAppIdentityResolutionError("WHATSAPP_IDENTITY_OUT_OF_COMPANY_SCOPE")
    if identity["sucursal_id"] not in sucursal_ids:
        raise WhatsAppIdentityResolutionError("WHATSAPP_IDENTITY_OUT_OF_BRANCH_SCOPE")

    return {
        **identity,
        "identity_status": "PENDING_PHONE_VERIFICATION",
        "phone_match": "RH_TELEFONOMOVIL_AND_USER_CELULAR",
        "phone_e164": phone,
        "attendance_authorized": False,
        "write_performed": False,
    }
