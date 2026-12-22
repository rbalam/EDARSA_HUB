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


@pytest.mark.parametrize("change", [{}, {"Activo": 0}, {"coincidencias": 2},
                                    {"NombreSucursalSistema": "Existente"},
                                    {"NumeroSucursalSistema": 0}, {"CodigoSucursalSistema": "01"}])
def test_complete_only_empty_assignment(monkeypatch, change):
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
    if change:
        with pytest.raises(ValueError, match="UNIT_MAPPING_CONFLICT"):
            save()
        conn.rollback.assert_called_once()
        conn.commit.assert_not_called()
    else:
        assert save()["assignment_id"] == 12
        assert cur.execute.call_args.args[1] == (None, "05", "Local", 3, 0, 12)
        conn.commit.assert_called_once()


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
    assert ui.count("unidad_negocio_id: businessUnitId") == 2
    code = (root / "backend/modules/api_connections/routes.py").read_text(encoding="utf8")
    route = code.split("async def test_query_by_connection(", 1)[1].split("@router.", 1)[0]
    assert 'require_explicit_permission("SERVIDORES_EJECUTAR")' in route
    assert route.index("_authorized_api_units") < route.index("await execute_test_query")
