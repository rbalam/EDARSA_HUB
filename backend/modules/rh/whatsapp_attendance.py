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
