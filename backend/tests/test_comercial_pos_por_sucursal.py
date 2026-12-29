"""Pruebas herméticas de enrutamiento. Ningún servidor ni folio real."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from modules.comercial_v2 import pos_sales_source as pos


def source(branch, server, **overrides):
    return dict({
        "empresa_id": 91, "server_id": server, "system_type": "SoftRestaurant",
        "rol_conexion": "VENTAS_DIA_API_LOCAL", "tipo_conexion": "API_LOCAL",
        "activo": 1, "visible_en_operaciones": 1, "unidad_pk": "unit-" + branch,
        "sucursal_origen_id": branch, "codigo_sucursal": branch,
    }, **overrides)


@pytest.fixture
def enterprise():
    return [
        source("MID", "pos-mid"), source("GDA", "pos-gda"),
        source("CENTRAL", "shared", system_type="ENTERPRISE",
               rol_conexion="PRINCIPAL_SQL", tipo_conexion="DATA_SOURCE"),
    ]


def test_enterprise_compartido_no_se_elige_como_pos(enterprise, monkeypatch):
    registry = Mock(return_value=enterprise)
    monkeypatch.setattr(pos, "fetch_all_dict_readonly", registry)
    sales = {"pos-mid": ("folio-1", 110), "pos-gda": ("folio-1", 230)}
    for rows in (enterprise, list(reversed(enterprise))):
        registry.return_value = rows
        selected = [pos.resolve_pos_sales_source(server)["server_id"]
                    for server in ("pos-mid", "pos-gda")]
        assert selected == ["pos-mid", "pos-gda"]
        assert [sales[key] for key in selected] == [("folio-1", 110), ("folio-1", 230)]
    with pytest.raises(ValueError):
        pos.resolve_pos_sales_source("shared")


@pytest.mark.parametrize("bad", [
    {"sucursal_origen_id": "GDA"}, {"codigo_sucursal": "GDA"},
    {"unidad_pk": None}, {"activo": 0}, {"visible_en_operaciones": 0},
    {"sucursal_origen_id": ""}, {"tipo_conexion": "DATA_SOURCE"},
])
def test_no_redirigir_a_otra_sucursal(enterprise, bad):
    enterprise[0].update(bad)
    with pytest.raises(ValueError):
        pos.select_pos_sales_source("pos-mid", enterprise)


def test_ambiguedad_y_aislamiento(enterprise):
    enterprise.append(source("MID", "otro-pos"))
    with pytest.raises(ValueError):
        pos.select_pos_sales_source("pos-mid", enterprise)
    assert pos.select_pos_sales_source("pos-gda", enterprise)["server_id"] == "pos-gda"


def test_aislar_empresa_y_conservar_ceros():
    rows = [source("0021", "one"), source("21", "two"), source("0021", "three", empresa_id=92)]
    assert pos.select_pos_sales_source("one", rows)["server_id"] == "one"
    assert pos.select_pos_sales_source("two", rows)["server_id"] == "two"


def test_sql_unico_existente():
    row = source("A", "sql-a", rol_conexion="PRINCIPAL_SQL", tipo_conexion="DATA_SOURCE")
    assert pos.select_pos_sales_source("sql-a", [row])["transporte"] == "DATA_SOURCE"


@pytest.mark.parametrize("code,branch,server", [("ORIGEN", "0023", "alpha"), ("130QRO", "0021", "beta")])
def test_mpro_selecciona_por_sucursal_no_por_prioridad(monkeypatch, code, branch, server):
    from core import empresa_resolver
    from core.unidades_service import UnidadesService
    from core.sql_first import db
    from modules.comercial_v2.mpro_closed_api import resolve_mpro_closed_api

    def relation(key, sid):
        return SimpleNamespace(empresa_id=91, servidor_id=sid, rol_conexion="VENTAS_DIA_API_LOCAL",
                               activo=True, codigo_sucursal_sistema=key, numero_sucursal_sistema=None)

    monkeypatch.setattr(UnidadesService, "resolver_codigo", staticmethod(lambda pk: code))
    monkeypatch.setattr(UnidadesService, "get_by_codigo", staticmethod(lambda unit: {
        "unidad_negocio_pk": "test-pk", "sucursal_origen_id": branch}))
    monkeypatch.setattr(empresa_resolver, "resolve_empresa_by_alias", lambda alias: SimpleNamespace(empresa_id=91))
    relations = [relation("0023", "alpha"), relation("0021", "beta")]
    monkeypatch.setattr(empresa_resolver, "get_empresa_connections", lambda company: relations)
    lookup = Mock(return_value={"nombre": "mock", "system_type": "MPRO", "api_url": "https://pos.invalid"})
    monkeypatch.setattr(db, "fetch_one_dict_readonly", lookup)
    result = resolve_mpro_closed_api("test-pk")
    assert (result["server_id"], result["sucursal_id"]) == (server, branch)
    assert lookup.call_args.args[1] == (server,)
    relations.append(relation(branch, "ambiguous"))
    assert resolve_mpro_closed_api("test-pk") is None
    assert lookup.call_count == 1

    relations[:] = [relation(branch, server)]
    by_role = Mock(return_value=relations[0])
    monkeypatch.setattr(empresa_resolver, "get_connection_for_role", by_role)
    assert resolve_mpro_closed_api("test-pk")["server_id"] == server
    by_role.assert_called_once_with(91, "VENTAS_DIA_API_LOCAL")
    by_role.return_value = relation(branch, "mismatch")
    assert resolve_mpro_closed_api("test-pk") is None
    assert lookup.call_count == 2
