from pathlib import Path
from unittest.mock import MagicMock

import pytest
from modules.api_connections import routes as api
from modules.api_connections import assignment_repository as repo
from core.rbac_sql.service import RBACSQLService

SERVER = "11111111-2222-3333-4444-555555555555"
UNIT = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


@pytest.mark.parametrize("admin,count", [(False, 1), (True, 2)])
def test_scoped_units(monkeypatch, admin, count):
    monkeypatch.setattr(api, "_resolve_verified_usuario_id", lambda _: 7)
    monkeypatch.setattr(RBACSQLService, "_has_superadmin_role", lambda uid: admin)
    monkeypatch.setattr(RBACSQLService, "get_unidades", lambda uid: [{"UnidadNegocioID": UNIT.upper()}])
    def rows(sql, params):
        assert params == (SERVER,) and "sc.id = %s" in sql and "u.activo = 1" in sql
        return [{"id": UNIT}, {"id": SERVER}]
    monkeypatch.setattr(repo, "fetch_all_dict_readonly", rows)
    assert len(api._authorized_api_units({}, SERVER)) == count


def test_identity_required(monkeypatch):
    monkeypatch.setattr(api, "_resolve_verified_usuario_id", lambda _: None)
    with pytest.raises(api.HTTPException) as err:
        api._authorized_api_units({}, SERVER)
    assert err.value.status_code == 403


@pytest.mark.parametrize("company", [6, 7, None])
def test_origin_from_locked_mapping(monkeypatch, company):
    conn = MagicMock()
    cur = conn.cursor.return_value
    cur.fetchone.side_effect = [{"id": SERVER}, {"EmpresaID": 6}, None, {"EmpresaServidorID": 12}]
    cur.fetchall.return_value = [{"empresa": company, "origen": "05", "nombre": "Unidad"}]
    monkeypatch.setattr(repo, "open_validated_writer_connection", lambda: (conn, None))
    def save():
        return repo.upsert_api_operational_assignment(SERVER, empresa_id=6,
            rol_conexion="VENTAS_DIA_API_LOCAL", unidad_negocio_id=UNIT)
    if company == 6:
        assert save()["assignment_id"] == 12
        assert cur.execute.call_args.args[1][4:6] == ("05", "Unidad")
        conn.commit.assert_called_once()
    else:
        with pytest.raises(ValueError, match="UNIT_MAPPING_CONFLICT"):
            save()
        conn.rollback.assert_called_once()
        conn.commit.assert_not_called()


@pytest.mark.parametrize("change,allowed", [
    ({}, True),
    ({"Activo": 0}, True),
    ({"NombreSucursalSistema": "Local", "CodigoSucursalSistema": "05"}, True),
    ({"Activo": 0, "NombreSucursalSistema": "Local", "CodigoSucursalSistema": "05"}, True),
    ({"Activo": 0, "NombreSucursalSistema": "Otra", "CodigoSucursalSistema": "05"}, False),
    ({"coincidencias": 2}, False),
    ({"NombreSucursalSistema": "Existente"}, False),
    ({"NumeroSucursalSistema": 0}, False),
    ({"CodigoSucursalSistema": "01"}, False),
])
def test_complete_or_reactivate_only_empty_or_identical_assignment(monkeypatch, change, allowed):
    conn = MagicMock()
    cur = conn.cursor.return_value
    cur.fetchone.side_effect = [{"id": SERVER}, {"EmpresaID": 6}, {
        "EmpresaServidorID": 12, "Activo": 1, "coincidencias": 1,
        "Prioridad": 3, "EsPrincipal": False, **change}]
    cur.fetchall.return_value = [{"empresa": 6, "origen": "05", "nombre": "Local"}]
    monkeypatch.setattr(repo, "open_validated_writer_connection", lambda: (conn, None))
    def save():
        return repo.upsert_api_operational_assignment(SERVER, empresa_id=6,
            rol_conexion="VENTAS_DIA_API_LOCAL", unidad_negocio_id=UNIT)
    if not allowed:
        with pytest.raises(ValueError, match="UNIT_MAPPING_CONFLICT"):
            save()
        conn.rollback.assert_called_once()
        conn.commit.assert_not_called()
    else:
        saved = save()
        assert saved["assignment_id"] == 12
        assert saved["unidad_negocio_id"] == UNIT
        assert saved["codigo_sucursal_sistema"] == "05"
        assert saved["nombre_sucursal_sistema"] == "Local"
        assert saved["activo"] is True
        assert cur.execute.call_args.args[1] == (None, "05", "Local", 3, 0, 12)
        conn.commit.assert_called_once()


@pytest.mark.parametrize("active", [0, 1])
def test_branch_reuses_existing_canonical_map_and_unit(monkeypatch, active):
    conn = MagicMock()
    cur = conn.cursor.return_value
    cur.fetchone.side_effect = [
        {"id": SERVER, "system_type": "ENTERPRISE"},
        {"EmpresaID": 6},
        {"EmpresaServidorID": 12, "Activo": active, "coincidencias": 1,
         "NumeroSucursalSistema": None, "CodigoSucursalSistema": None,
         "NombreSucursalSistema": "Local", "Prioridad": 3, "EsPrincipal": False},
        {"SucursalID": 9, "CodigoSucursal": "LOCAL", "NombreSucursal": "Local",
         "EmpresaID": 6, "Activo": 1},
    ]
    cur.fetchall.side_effect = [
        [{"MapeoID": 10, "SucursalID": 9, "ServidorID": SERVER,
          "SucursalOrigenID": None, "Activo": 1}],
        [{"id": UNIT, "codigo": "LOCAL", "nombre": "Local", "server_id": SERVER,
          "sucursal_origen_id": None, "activo": 1}],
    ]
    monkeypatch.setattr(repo, "open_validated_writer_connection", lambda: (conn, None))
    saved = repo.upsert_api_operational_assignment(
        SERVER, empresa_id=6, rol_conexion="VENTAS_DIA_API_LOCAL", sucursal_id=9
    )
    assert saved["assignment_id"] == 12
    assert saved["unidad_negocio_id"] == UNIT
    assert saved["sucursal_id"] == 9
    assert saved["nombre_sucursal_sistema"] == "Local"
    assert not saved["mapping_reconciled"] and not saved["unidad_reconciled"]
    assert cur.execute.call_args.args[1] == (None, None, "Local", 3, 0, 12)
    conn.commit.assert_called_once()
    conn.rollback.assert_not_called()
    assert not any("INSERT INTO" in call.args[0] for call in cur.execute.call_args_list)


def test_separate_selection_and_permission():
    root = Path(__file__).resolve().parents[2]
    ui = (root / "frontend/src/pages/Servidores.js").read_text(encoding="utf8")
    assert 'id="api-business-unit"' in ui
    edit = ui.split("const pendingTarget = Boolean(", 1)[1].split("// Crear nueva conexión", 1)[0]
    assert edit.index("await addApiAssignment(existingTarget, true)") < edit.index("toast.success(")
    assert "candidates.length === 1" in edit
    assert "return;" in edit.split("await addApiAssignment(existingTarget, true)", 1)[1].split("toast.success(", 1)[0]
    assign = ui.split("const addApiAssignment =", 1)[1].split("const removeApiAssignment", 1)[0]
    assert assign.index("await api.post(") < assign.index("await api.get(") < assign.index("return true;")
    assert "matches.length !== 1" in assign and "codigo_sucursal_sistema" in assign
    assert "saved?.assignment_id == null" in assign
    assert "saved.unidad_negocio_id" in assign and "saved.sucursal_id" in assign
    assert "if (fromSave) throw error" in assign
    assert "formatSafeConnectionError(assignmentError" in edit
    assert ui.count("unidad_negocio_id: businessUnitId") == 2
    code = (root / "backend/modules/api_connections/routes.py").read_text(encoding="utf8")
    route = code.split("async def test_query_by_connection(", 1)[1].split("@router.", 1)[0]
    assert 'require_explicit_permission("SERVIDORES_EJECUTAR")' in route
    assert route.index("_authorized_api_units") < route.index("await execute_test_query")
