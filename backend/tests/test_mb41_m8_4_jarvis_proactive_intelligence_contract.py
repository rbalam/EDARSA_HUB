"""M8.4 synthetic contract tests: JARVIS proactive collective advisor (zero real client data)."""
from modules.ia_assistant.proactive_collective_advisor import build_jarvis_proactive_insight


def _valid_sql_ctx() -> dict:
    return {
        "authorized": True,
        "source": "RBAC_SQL",
        "source_policy": "EDARSAHUB_ONLY",
        "usuario_id": "9001",
    }


def test_m8_4_emits_r1_advisory_insight_with_verifiable_baseline() -> None:
    res = build_jarvis_proactive_insight(
        access_context=_valid_sql_ctx(),
        collective_envelope={
            "suppressed": False,
            "envelope": {
                "valor_propio": 210.0,
                "mediana_grupo": 250.0,
                "diferencia_porcentual": -16.0,
                "cobertura_unidades": 6,
            },
        },
        consent_verified=True,
        neutrality_approved=True,
    )
    assert res["allowed"] is True
    assert res["risk_level"] == "R1"
    assert res["advisory_only"] is True
    assert res["side_effect"] is False
    assert len(res["insights"]) == 1
    assert res["insights"][0]["verifiable_benefit_baseline"]["target_value"] == 250.0
    assert res["production_touched"] is False


def test_m8_4_fails_closed_without_sql_rbac_consent_or_neutrality() -> None:
    bad_ctx = {"authorized": True, "source": "MOCK", "source_policy": "ANY", "usuario_id": "1"}
    assert build_jarvis_proactive_insight(
        access_context=bad_ctx,
        collective_envelope={"suppressed": False, "envelope": {"diferencia_porcentual": -10.0, "cobertura_unidades": 6}},
        consent_verified=True,
        neutrality_approved=True,
    )["reason"] == "JARVIS_RBAC_SQL_DENIED"

    assert build_jarvis_proactive_insight(
        access_context=_valid_sql_ctx(),
        collective_envelope={"suppressed": False, "envelope": {"diferencia_porcentual": -10.0, "cobertura_unidades": 6}},
        consent_verified=False,
        neutrality_approved=True,
    )["reason"] == "COLLECTIVE_CONSENT_REQUIRED"

    assert build_jarvis_proactive_insight(
        access_context=_valid_sql_ctx(),
        collective_envelope={"suppressed": False, "envelope": {"diferencia_porcentual": -10.0, "cobertura_unidades": 6}},
        consent_verified=True,
        neutrality_approved=False,
    )["reason"] == "COMMERCIAL_NEUTRALITY_REQUIRED"
