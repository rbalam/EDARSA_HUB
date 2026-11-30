"""Contrato hermetico de parseo de comandos RH WhatsApp."""
from modules.rh.whatsapp_attendance import AttendanceCommand, parse_attendance_command

def test_entrada_salida():
    assert parse_attendance_command(" entrada ") is AttendanceCommand.ENTRADA
    assert parse_attendance_command("terminar jornada") is AttendanceCommand.SALIDA

def test_pausa_reanudar():
    assert parse_attendance_command("Iniciar pausa") is AttendanceCommand.PAUSA
    assert parse_attendance_command("reanudár") is AttendanceCommand.REANUDAR

def test_rechazo_ambiguos():
    for value in ("", "entrada ahora", "mi entrada ayer", "SALIDA 123",
                  "ENTRADA\nSALIDA", "x" * 129, None, 5, {}, []):
        assert parse_attendance_command(value) is None


from modules.rh.whatsapp_attendance import JourneyState, next_journey_state


def test_secuencia_jornada_permitida():
    state = JourneyState.FUERA
    for command, expected in (
        (AttendanceCommand.ENTRADA, JourneyState.ACTIVA),
        (AttendanceCommand.PAUSA, JourneyState.EN_PAUSA),
        (AttendanceCommand.REANUDAR, JourneyState.ACTIVA),
        (AttendanceCommand.SALIDA, JourneyState.FINALIZADA),
    ):
        state = next_journey_state(state, command)
        assert state is expected


def test_secuencias_invalidas_fail_closed():
    assert next_journey_state(JourneyState.FUERA, AttendanceCommand.SALIDA) is None
    assert next_journey_state(JourneyState.ACTIVA, AttendanceCommand.ENTRADA) is None
    assert next_journey_state(JourneyState.EN_PAUSA, AttendanceCommand.PAUSA) is None
    assert next_journey_state(JourneyState.EN_PAUSA, AttendanceCommand.SALIDA) is None
    assert next_journey_state(JourneyState.FINALIZADA, AttendanceCommand.ENTRADA) is None
    assert next_journey_state("ACTIVA", AttendanceCommand.SALIDA) is None
    assert next_journey_state(JourneyState.ACTIVA, "SALIDA") is None
