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
