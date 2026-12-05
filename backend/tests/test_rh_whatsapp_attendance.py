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



def _identity_row(**overrides):
    row = {
        "telefono_e164": "+5219991234567",
        "colaborador_id": 17,
        "persona_id": 9001,
        "empresa_id": 2,
        "sucursal_id": 8,
        "activo": True,
        "vinculo_explicito": True,
        "telefono_verificado": True,
    }
    row.update(overrides)
    return row


def test_twilio_signature_uses_official_validator_and_exact_https_url(monkeypatch):
    import sys
    import types
    from modules.rh.whatsapp_attendance import verify_twilio_webhook_signature

    captured = {}
    class FakeRequestValidator:
        def __init__(self, token):
            captured["token"] = token
        def validate(self, url, params, signature):
            captured.update(url=url, params=params, signature=signature)
            return True

    twilio_module = types.ModuleType("twilio")
    validator_module = types.ModuleType("twilio.request_validator")
    validator_module.RequestValidator = FakeRequestValidator
    twilio_module.request_validator = validator_module
    monkeypatch.setitem(sys.modules, "twilio", twilio_module)
    monkeypatch.setitem(sys.modules, "twilio.request_validator", validator_module)

    url = "https://erp.example.com/api/rh/whatsapp/webhook"
    assert verify_twilio_webhook_signature(
        auth_token="test-token", signature="signed-value",
        request_url=url, configured_public_url=url,
        params={"From": "whatsapp:+5219991234567", "Body": "ENTRADA"},
    ) is True
    assert captured["token"] == "test-token"
    assert captured["url"] == url


def test_twilio_signature_rejects_host_mismatch_and_non_https():
    from modules.rh.whatsapp_attendance import verify_twilio_webhook_signature
    assert not verify_twilio_webhook_signature(
        auth_token="token", signature="sig",
        request_url="https://evil.example/webhook",
        configured_public_url="https://erp.example/webhook", params={},
    )
    assert not verify_twilio_webhook_signature(
        auth_token="token", signature="sig",
        request_url="http://erp.example/webhook",
        configured_public_url="http://erp.example/webhook", params={},
    )


def test_explicit_identity_resolution_requires_one_verified_link_and_scope():
    from modules.rh.whatsapp_attendance import resolve_explicit_attendance_identity
    result = resolve_explicit_attendance_identity(
        sender_phone="+5219991234567", link_records=[_identity_row()],
        allowed_empresa_ids=["2"], allowed_sucursal_ids=[8],
    )
    assert result == {
        "colaborador_id": 17, "persona_id": 9001,
        "empresa_id": 2, "sucursal_id": 8,
    }


def test_explicit_identity_rejects_ambiguous_inactive_or_unverified_links():
    import pytest
    from modules.rh.whatsapp_attendance import resolve_explicit_attendance_identity
    base = dict(sender_phone="+5219991234567", allowed_empresa_ids=[2], allowed_sucursal_ids=[8])
    with pytest.raises(ValueError, match="NOT_UNIQUE"):
        resolve_explicit_attendance_identity(link_records=[_identity_row(), _identity_row()], **base)
    with pytest.raises(ValueError, match="INACTIVE"):
        resolve_explicit_attendance_identity(link_records=[_identity_row(activo=False)], **base)
    with pytest.raises(ValueError, match="NOT_VERIFIED"):
        resolve_explicit_attendance_identity(link_records=[_identity_row(telefono_verificado=False)], **base)


def test_explicit_identity_rejects_invalid_phone_and_out_of_scope():
    import pytest
    from modules.rh.whatsapp_attendance import resolve_explicit_attendance_identity
    with pytest.raises(ValueError, match="E164_INVALID"):
        resolve_explicit_attendance_identity(
            sender_phone="9991234567", link_records=[_identity_row()],
            allowed_empresa_ids=[2], allowed_sucursal_ids=[8],
        )
    with pytest.raises(ValueError, match="OUT_OF_SCOPE"):
        resolve_explicit_attendance_identity(
            sender_phone="+5219991234567", link_records=[_identity_row()],
            allowed_empresa_ids=[3], allowed_sucursal_ids=[8],
        )
