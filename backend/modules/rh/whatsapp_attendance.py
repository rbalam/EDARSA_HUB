"""Parser seguro de comandos de asistencia WhatsApp; sin efectos SQL ni mensajes.

El adaptador futuro debera verificar firma del proveedor, PersonaID, RBAC,
idempotencia y estado de jornada antes de realizar cualquier registro.
"""
from __future__ import annotations
import re
import unicodedata
from enum import Enum

class AttendanceCommand(str, Enum):
    ENTRADA = "ENTRADA"
    PAUSA = "PAUSA"
    REANUDAR = "REANUDAR"
    SALIDA = "SALIDA"

_COMMANDS = {
    "ENTRADA": AttendanceCommand.ENTRADA,
    "INICIAR JORNADA": AttendanceCommand.ENTRADA,
    "PAUSA": AttendanceCommand.PAUSA,
    "INICIAR PAUSA": AttendanceCommand.PAUSA,
    "REANUDAR": AttendanceCommand.REANUDAR,
    "TERMINAR PAUSA": AttendanceCommand.REANUDAR,
    "SALIDA": AttendanceCommand.SALIDA,
    "TERMINAR JORNADA": AttendanceCommand.SALIDA,
}

def parse_attendance_command(message: str) -> AttendanceCommand | None:
    """Reconoce un comando completo o devuelve None; nunca ejecuta una marcacion."""
    if not isinstance(message, str) or not message or len(message) > 128:
        return None
    text = unicodedata.normalize("NFKD", message)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"\s+", " ", text).strip().upper()
    return _COMMANDS.get(text)


class JourneyState(str, Enum):
    """Estado logico de una jornada, independiente de SQL y WhatsApp."""
    FUERA = "FUERA"
    ACTIVA = "ACTIVA"
    EN_PAUSA = "EN_PAUSA"
    FINALIZADA = "FINALIZADA"


_NEXT_STATE = {
    (JourneyState.FUERA, AttendanceCommand.ENTRADA): JourneyState.ACTIVA,
    (JourneyState.ACTIVA, AttendanceCommand.PAUSA): JourneyState.EN_PAUSA,
    (JourneyState.EN_PAUSA, AttendanceCommand.REANUDAR): JourneyState.ACTIVA,
    (JourneyState.ACTIVA, AttendanceCommand.SALIDA): JourneyState.FINALIZADA,
}


def next_journey_state(state: JourneyState, command: AttendanceCommand) -> JourneyState | None:
    """Valida transiciones fail-closed sin persistencia ni llamadas externas."""
    if not isinstance(state, JourneyState) or not isinstance(command, AttendanceCommand):
        return None
    return _NEXT_STATE.get((state, command))



def verify_twilio_webhook_signature(
    *,
    auth_token: str,
    signature: str,
    request_url: str,
    configured_public_url: str,
    params: object,
) -> bool:
    """Valida firma entrante con RequestValidator oficial y URL HTTPS fijada."""
    from collections.abc import Mapping
    from urllib.parse import urlsplit

    if not all(isinstance(v, str) and v.strip() for v in (
        auth_token, signature, request_url, configured_public_url
    )):
        return False
    if request_url != configured_public_url:
        return False
    try:
        parsed = urlsplit(configured_public_url)
        if (
            parsed.scheme.lower() != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
            or not isinstance(params, Mapping)
        ):
            return False
        from twilio.request_validator import RequestValidator
        return bool(RequestValidator(auth_token).validate(
            configured_public_url, dict(params), signature
        ))
    except Exception:
        return False


def _normalize_positive_ids(values: object) -> set[int] | None:
    """Normaliza IDs efectivos; cualquier valor invalido cierra el acceso."""
    if not isinstance(values, (list, tuple, set, frozenset)) or not values:
        return None
    normalized: set[int] = set()
    for value in values:
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            number = value
        elif isinstance(value, str) and value.isdigit():
            number = int(value)
        else:
            return None
        if number <= 0:
            return None
        normalized.add(number)
    return normalized or None


def resolve_explicit_attendance_identity(
    *,
    sender_phone: str,
    link_records: object,
    allowed_empresa_ids: object,
    allowed_sucursal_ids: object,
) -> dict[str, int]:
    """Resuelve solo vinculo explicito, unico, activo, verificado y dentro del RBAC.

    No busca por nombre/email, no crea vinculos y no infiere PersonaID.
    Los registros deben provenir de una futura consulta al catalogo canonico autorizado.
    """
    if not isinstance(sender_phone, str) or not re.fullmatch(r"\+[1-9]\d{7,14}", sender_phone):
        raise ValueError("WHATSAPP_PHONE_E164_INVALID")
    if not isinstance(link_records, (list, tuple)):
        raise ValueError("WHATSAPP_IDENTITY_LINKS_INVALID")
    matches = [
        row for row in link_records
        if isinstance(row, dict) and row.get("telefono_e164") == sender_phone
    ]
    if len(matches) != 1:
        raise ValueError("WHATSAPP_IDENTITY_LINK_NOT_UNIQUE")
    row = matches[0]
    if row.get("activo") is not True:
        raise ValueError("WHATSAPP_IDENTITY_LINK_INACTIVE")
    if row.get("vinculo_explicito") is not True or row.get("telefono_verificado") is not True:
        raise ValueError("WHATSAPP_IDENTITY_LINK_NOT_VERIFIED")

    ids: dict[str, int] = {}
    for field in ("colaborador_id", "persona_id", "empresa_id", "sucursal_id"):
        value = row.get(field)
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            raise ValueError("WHATSAPP_IDENTITY_LINK_INCOMPLETE")
        if isinstance(value, str) and not value.isdigit():
            raise ValueError("WHATSAPP_IDENTITY_LINK_INCOMPLETE")
        number = int(value)
        if number <= 0:
            raise ValueError("WHATSAPP_IDENTITY_LINK_INCOMPLETE")
        ids[field] = number

    empresas = _normalize_positive_ids(allowed_empresa_ids)
    sucursales = _normalize_positive_ids(allowed_sucursal_ids)
    if empresas is None or sucursales is None:
        raise ValueError("WHATSAPP_IDENTITY_SCOPE_EMPTY_OR_INVALID")
    if ids["empresa_id"] not in empresas or ids["sucursal_id"] not in sucursales:
        raise ValueError("WHATSAPP_IDENTITY_OUT_OF_SCOPE")
    return ids
