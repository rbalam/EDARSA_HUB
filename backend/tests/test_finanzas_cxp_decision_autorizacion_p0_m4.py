"""Pruebas P0 M4 de Decisiones de Pago, Autorizaciones AUT_TES_PAGOS y Producer SQL."""
import asyncio
from contextlib import contextmanager
from decimal import Decimal
import importlib
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from modules.finanzas.payment_executor import producer as prod

UNIT_ID = "00000000-0000-0000-0000-000000000001"
HASH_A = "a" * 64
HASH_B = "b" * 64


@pytest.fixture
def cxp(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "hermetic-cxp-decision-secret")
    monkeypatch.setenv("EDARSAHUB_SQL_HOST", "hermetic.local")
    monkeypatch.setenv("EDARSAHUB_SQL_PORT", "1433")
    monkeypatch.setenv("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
    monkeypatch.setenv("EDARSAHUB_SQL_USER", "HRLectura")
    monkeypatch.setenv("EDARSAHUB_SQL_PASSWORD", "hermetic-placeholder")
    return importlib.import_module("modules.finanzas.cuentas_por_pagar")


def _decision(decision_id=101, amount=Decimal("500.00"), usuario_id=10, hash_origen=HASH_A):
    return {
        "DecisionPagoID": decision_id,
        "HashOrigen": hash_origen,
        "CxpSyncID": 55,
        "UnidadNegocioID": UNIT_ID,
        "DecisionPago": 1,
        "ImporteAPagar": amount,
        "UsuarioID": usuario_id,
        "EstadoAutorizacion": "PENDIENTE_AUTORIZACION",
        "Activo": 1,
    }


def _row(hash_origen=HASH_A, decision_id=101, saldo=Decimal("1000.00")):
    return {
        "CxpSyncID": 55,
        "HashOrigen": hash_origen,
        "UnidadNegocioIDCanonica": UNIT_ID,
        "UnidadNegocioCodigoCanonico": "ORIGEN",
        "UnidadNegocioNombreCanonico": "ORIGEN",
        "FolioFactura": "FAC-100",
        "FolioEntrada": "ENT-100",
        "Saldo": saldo,
        "MontoOriginal": saldo,
        "MontoPagado": Decimal("0.00"),
        "DecisionPagoCanonica": 1,
        "DecisionPagoIDCanonica": decision_id,
        "ImporteAPagarCanonico": Decimal("500.00"),
        "EstadoAutorizacionPago": "PENDIENTE_AUTORIZACION",
        "Fuente": "MPRO",
    }


def test_material_amount_change_invalidates_prior_authorized_and_creates_new(monkeypatch, cxp):
    executed = []
    auth_state = [
        {
            "AutorizacionID": 700,
            "FolioAutorizacion": "CXP-101-OLD",
            "EstatusAutorizacion": "AUTORIZADA",
            "ModoAutorizacion": "PARALELO",
            "NivelActual": 1,
            "NivelFinalRequerido": 1,
            "UsuarioSolicitanteID": 10,
            "Monto": Decimal("400.00"),
        }
    ]
    new_auth = {
        "AutorizacionID": 701,
        "FolioAutorizacion": "CXP-101-NEW",
        "EstatusAutorizacion": "PENDIENTE",
        "ModoAutorizacion": "PARALELO",
        "NivelActual": 1,
        "NivelFinalRequerido": 1,
        "UsuarioSolicitanteID": 10,
        "Monto": Decimal("500.00"),
    }

    def fake_get_auth(_decision):
        return auth_state[0]

    def fake_exec(sql, params=None):
        executed.append((sql, params))
        if "sp_Usuario_CrearAutorizacion" in sql:
            auth_state[0] = new_auth
        return 1

    monkeypatch.setattr(cxp, "_cxp_get_canonical_authorization", fake_get_auth)
    monkeypatch.setattr(cxp, "_execute_cxp_write", fake_exec)

    created = cxp._cxp_create_canonical_authorization(
        _row(),
        _decision(amount=Decimal("500.00")),
        {"_sql_usuario_id": 10},
    )

    assert created["AutorizacionID"] == 701
    assert created["EstatusAutorizacion"] == "PENDIENTE"
    assert any("UPDATE dbo.Usuario_AutorizacionesDetalle" in s for s, _ in executed)
    assert any("EstatusAutorizacion = 'CANCELADA'" in s for s, _ in executed)
    create_calls = [p for s, p in executed if "sp_Usuario_CrearAutorizacion" in s]
    assert len(create_calls) == 1
    assert create_calls[0][1].startswith("CXP-101-")
    assert create_calls[0][1] != "CXP-101"


def test_reuses_pending_authorization_only_when_exact_amount_matches(monkeypatch, cxp):
    existing = {
        "AutorizacionID": 800,
        "EstatusAutorizacion": "PENDIENTE",
        "UsuarioSolicitanteID": 10,
        "Monto": Decimal("500.00"),
    }
    executed = []
    monkeypatch.setattr(cxp, "_cxp_get_canonical_authorization", lambda _d: existing)
    monkeypatch.setattr(cxp, "_execute_cxp_write", lambda sql, params=None: executed.append(sql) or 1)

    res = cxp._cxp_create_canonical_authorization(
        _row(),
        _decision(amount=Decimal("500.00")),
        {"_sql_usuario_id": 10},
    )
    assert res is existing
    assert executed == []


def test_sod_blocks_self_authorization_in_resolve_and_visibility(monkeypatch, cxp):
    auth = {
        "AutorizacionID": 900,
        "EstatusAutorizacion": "PENDIENTE",
        "ModoAutorizacion": "PARALELO",
        "NivelActual": 1,
        "NivelFinalRequerido": 1,
        "UsuarioSolicitanteID": 10,
        "Monto": Decimal("500.00"),
    }
    monkeypatch.setattr(cxp, "_cxp_get_canonical_authorization", lambda _d: auth)
    monkeypatch.setattr(
        cxp,
        "fetch_all_dict",
        lambda _sql, _params=None: [
            {"UsuarioAutorizadorID": 10, "NivelAutorizacion": 1, "Resultado": "PENDIENTE", "Activo": 1},
            {"UsuarioAutorizadorID": 22, "NivelAutorizacion": 1, "Resultado": "PENDIENTE", "Activo": 1},
        ],
    )

    vis_self = cxp._cxp_authorization_visibility(_decision(usuario_id=10), {"_sql_usuario_id": 10})
    assert vis_self["es_autorizador_actual"] is True
    assert vis_self["es_solicitante_actual"] is True
    assert vis_self["bloqueo_segregacion_funciones"] is True
    assert vis_self["puede_resolver_autorizacion"] is False

    vis_other = cxp._cxp_authorization_visibility(_decision(usuario_id=10), {"_sql_usuario_id": 22})
    assert vis_other["es_autorizador_actual"] is True
    assert vis_other["es_solicitante_actual"] is False
    assert vis_other["bloqueo_segregacion_funciones"] is False
    assert vis_other["puede_resolver_autorizacion"] is True

    with pytest.raises(HTTPException) as exc:
        cxp._cxp_resolve_canonical_authorization(
            _decision(usuario_id=10),
            autorizar=True,
            comentario="Autoaprobacion indebida",
            current_user={"_sql_usuario_id": 10},
        )
    assert exc.value.status_code == 403
    assert "Segregacion de funciones" in exc.value.detail


def test_resolve_and_visibility_fail_closed_when_amount_mismatches_or_null(monkeypatch, cxp):
    auth_mismatch = {
        "AutorizacionID": 901,
        "EstatusAutorizacion": "PENDIENTE",
        "UsuarioSolicitanteID": 10,
        "Monto": Decimal("250.00"),
    }
    monkeypatch.setattr(cxp, "_cxp_get_canonical_authorization", lambda _d: auth_mismatch)
    monkeypatch.setattr(
        cxp,
        "fetch_all_dict",
        lambda _sql, _params=None: [
            {"UsuarioAutorizadorID": 22, "NivelAutorizacion": 1, "Resultado": "PENDIENTE", "Activo": 1},
        ],
    )

    vis = cxp._cxp_authorization_visibility(_decision(amount=Decimal("500.00")), {"_sql_usuario_id": 22})
    assert vis["autorizacion_desactualizada_monto"] is True
    assert vis["puede_resolver_autorizacion"] is False

    with pytest.raises(HTTPException) as exc:
        cxp._cxp_resolve_canonical_authorization(
            _decision(amount=Decimal("500.00")),
            autorizar=True,
            comentario="Monto alterado",
            current_user={"_sql_usuario_id": 22},
        )
    assert exc.value.status_code == 409

    # Null Monto must also fail closed
    assert cxp._cxp_amount_matches_authorization(_decision(amount=Decimal("500.00")), {"Monto": None}) is False


def test_unselecting_decision_invalidates_active_authorization(monkeypatch, cxp):
    invalidated = []
    monkeypatch.setattr(cxp, "require_any_finanzas_permission", lambda _u, _p: {"permission_code": cxp.FINANZAS_EDITAR})
    monkeypatch.setattr(cxp, "_cxp_require_decisiones_schema", lambda: None)
    monkeypatch.setattr(cxp, "resolve_finanzas_unit_filter", lambda _u, **_kw: (None, [UNIT_ID]))
    monkeypatch.setattr(cxp, "_cxp_row_for_ref", lambda _fid, _u: (_row(), "CXP_" + HASH_A))
    monkeypatch.setattr(cxp, "_cxp_upsert_decision", lambda _r, _d, _u: Decimal("0.00"))
    monkeypatch.setattr(
        cxp,
        "_cxp_invalidate_canonical_authorization",
        lambda decision, motivo="": invalidated.append((decision["DecisionPagoID"], motivo)) or 1,
    )
    monkeypatch.setattr(cxp, "_cxp_factura_dict", lambda _r, _u=None: {"factura_id": "CXP_" + HASH_A})

    import core.auditoria_helpers as audit_mod
    async def _noop_audit(**_kw):
        return None
    monkeypatch.setattr(audit_mod, "registrar_auditoria_cxp", _noop_audit)

    result = asyncio.run(
        cxp.actualizar_decision_pago(
            factura_id="CXP_" + HASH_A,
            data=cxp.ActualizarDecisionPago(decision_pago=False),
            current_user={"_sql_usuario_id": 10},
        )
    )
    assert result["success"] is True
    assert result["decision_pago"] is False
    assert len(invalidated) == 1
    assert invalidated[0][0] == 101


def test_massive_decision_creates_or_invalidates_canonical_authorizations(monkeypatch, cxp):
    created_ids = []
    projected_ids = []
    invalidated_ids = []

    monkeypatch.setattr(cxp, "require_any_finanzas_permission", lambda _u, _p: {"permission_code": cxp.FINANZAS_EDITAR})
    monkeypatch.setattr(cxp, "_cxp_require_decisiones_schema", lambda: None)
    monkeypatch.setattr(cxp, "resolve_finanzas_unit_filter", lambda _u, **_kw: (None, [UNIT_ID]))
    monkeypatch.setattr(cxp, "_cxp_rows_for_refs", lambda _ids, _u: [_row(HASH_A, 101), _row(HASH_B, 102)])
    monkeypatch.setattr(cxp, "_cxp_upsert_decision", lambda _r, d, _u: Decimal("500.00") if d.decision_pago else Decimal("0.00"))
    monkeypatch.setattr(
        cxp,
        "_cxp_decision_row_for_hash",
        lambda h: _decision(decision_id=101 if h == HASH_A else 102, hash_origen=h),
    )
    monkeypatch.setattr(
        cxp,
        "_cxp_create_canonical_authorization",
        lambda _r, d, _u: created_ids.append(d["DecisionPagoID"]) or {"AutorizacionID": 990, "EstatusAutorizacion": "PENDIENTE"},
    )
    monkeypatch.setattr(
        cxp,
        "_cxp_project_authorization_state",
        lambda d, _a: projected_ids.append(d["DecisionPagoID"]) or "PENDIENTE_AUTORIZACION",
    )
    monkeypatch.setattr(
        cxp,
        "_cxp_invalidate_canonical_authorization",
        lambda d, motivo="": invalidated_ids.append(d["DecisionPagoID"]) or 1,
    )

    import core.auditoria_helpers as audit_mod
    async def _noop_audit(**_kw):
        return None
    monkeypatch.setattr(audit_mod, "registrar_auditoria_cxp", _noop_audit)

    res_select = asyncio.run(
        cxp.actualizar_decision_pago_masivo(
            data=cxp.ActualizarDecisionPagoMasivo(
                facturas_ids=["CXP_" + HASH_A, "CXP_" + HASH_B],
                decision_pago=True,
            ),
            current_user={"_sql_usuario_id": 10},
        )
    )
    assert res_select["actualizadas"] == 2
    assert created_ids == [101, 102]
    assert projected_ids == [101, 102]

    res_unselect = asyncio.run(
        cxp.actualizar_decision_pago_masivo(
            data=cxp.ActualizarDecisionPagoMasivo(
                facturas_ids=["CXP_" + HASH_A, "CXP_" + HASH_B],
                decision_pago=False,
            ),
            current_user={"_sql_usuario_id": 10},
        )
    )
    assert res_unselect["actualizadas"] == 2
    assert invalidated_ids == [101, 102]


def test_producer_atomic_uses_writer_profile_and_serializable_without_nested_begin(monkeypatch):
    profiles_used = []
    executed_sql = []
    conn = Mock()
    cur = conn.cursor.return_value
    cur.execute.side_effect = lambda sql, *args: executed_sql.append(sql)

    @contextmanager
    def canonical_factory(profile="default"):
        profiles_used.append(profile)
        yield conn

    monkeypatch.setattr(prod, "sql_connection", canonical_factory)
    monkeypatch.setattr(prod, "_DEFAULT_SQL_CONNECTION", canonical_factory)

    prod._atomic(lambda c: c.execute("SELECT 1"))

    assert profiles_used == ["writer"]
    assert executed_sql[0] == "SET XACT_ABORT ON"
    assert executed_sql[1] == "SET TRANSACTION ISOLATION LEVEL SERIALIZABLE"
    assert all("BEGIN TRANSACTION" not in sql.upper() for sql in executed_sql)
    conn.commit.assert_called_once()
    conn.rollback.assert_not_called()
