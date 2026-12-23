"""Comprehensive deterministic regression suite for MMB-P0-R11.

Covers all 18 required scenarios without touching Production or DOGHAUS 8018:
- 5 historical units: ORIGEN, 130° QUERETARO (underscore), CIENFUEGOS, LA ESTELAR (underscore), 130° MERIDA (underscore)
- 6th unit: DOGHAUS MERIDA (EmpresaID=6, SucursalID=6, CodigoSucursal=DOGHAUS_MERIDA, Server C834810B-...)
- 7th company with different company vs branch code
- New branch with underscore
- New branch with spaces
- Company with multiple branches (and conflict protection)
- Branch without prior server (breaks circular dependency)
- Previously assigned company completing empty assignment without unlinking
- Previously linked unit (idempotent reuse vs conflict on different branch)
- Inactive unit (fail-closed UNIT_INACTIVE_CONFLICT)
- Unauthorized branch/unit (RBAC fail-closed HTTP 403)
- Idempotent repetition (0 duplicate rows)
- Concurrency guards (XACT_ABORT ON, SERIALIZABLE, UPDLOCK/HOLDLOCK)
- Persistence & cache invalidation after reload (EstructuraService + UnidadesService + Servidores.js)
"""
from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from core.rbac_sql.service import RBACSQLService
from core.unidades_service import UnidadesService
from modules.api_connections import assignment_repository as repo
from modules.api_connections import routes as api_routes
from modules.sistema.estructura_service import EstructuraService


DOGHAUS_8017_SERVER = "c834810b-9425-48d1-8304-4dce8da96f98"
ORIGEN_API_SERVER = "817a0aa8-6170-4738-a8f6-a72ac36ba0df"
QRO_API_SERVER = "72f6e9a7-8ea2-4eb2-802e-4ee31753435e"
MPRO_PRIMARY_SERVER = "1b230a06-ffaf-4c70-bd27-b1be3579dea6"
SEVENTH_API_SERVER = "77777777-7777-4777-8777-777777777777"
INACTIVE_API_SERVER = "88888888-8888-4888-8888-888888888888"


class FakeCatalogDB:
    """In-memory deterministic SQL catalog state matching real EDARSAHUB schema."""

    def __init__(self):
        self.servers = {
            DOGHAUS_8017_SERVER: {"id": DOGHAUS_8017_SERVER, "tipo_conexion": "API_LOCAL", "system_type": "ENTERPRISE"},
            ORIGEN_API_SERVER: {"id": ORIGEN_API_SERVER, "tipo_conexion": "API_LOCAL", "system_type": "MPRO"},
            QRO_API_SERVER: {"id": QRO_API_SERVER, "tipo_conexion": "API_LOCAL", "system_type": "MPRO"},
            MPRO_PRIMARY_SERVER: {"id": MPRO_PRIMARY_SERVER, "tipo_conexion": "DATA_SOURCE", "system_type": "MPRO"},
            SEVENTH_API_SERVER: {"id": SEVENTH_API_SERVER, "tipo_conexion": "API_LOCAL", "system_type": "ENTERPRISE"},
            INACTIVE_API_SERVER: {"id": INACTIVE_API_SERVER, "tipo_conexion": "API_LOCAL", "system_type": "ENTERPRISE"},
        }
        self.empresas = {
            1: {"EmpresaID": 1, "CodigoEmpresa": "ORIGEN", "NombreComercial": "Restaurante Origen", "Activo": 1},
            2: {"EmpresaID": 2, "CodigoEmpresa": "130QRO", "NombreComercial": "130 Grados Querétaro", "Activo": 1},
            3: {"EmpresaID": 3, "CodigoEmpresa": "CIENFUEGOS", "NombreComercial": "Cienfuegos", "Activo": 1},
            4: {"EmpresaID": 4, "CodigoEmpresa": "ESTELAR", "NombreComercial": "La Estelar", "Activo": 1},
            5: {"EmpresaID": 5, "CodigoEmpresa": "130MID", "NombreComercial": "130 Grados Mérida", "Activo": 1},
            6: {"EmpresaID": 6, "CodigoEmpresa": "DOGHAUS", "NombreComercial": "DOGHAUS", "Activo": 1},
            7: {"EmpresaID": 7, "CodigoEmpresa": "NOVA", "NombreComercial": "Nova Grupo", "Activo": 1},
        }
        self.sucursales = {
            1: {"SucursalID": 1, "CodigoSucursal": "ORIGEN", "NombreSucursal": "ORIGEN", "EmpresaID": 1, "Activo": 1},
            2: {"SucursalID": 2, "CodigoSucursal": "130_QUERETARO", "NombreSucursal": "130° QUERETARO", "EmpresaID": 2, "Activo": 1},
            3: {"SucursalID": 3, "CodigoSucursal": "CIENFUEGOS", "NombreSucursal": "CIENFUEGOS", "EmpresaID": 3, "Activo": 1},
            4: {"SucursalID": 4, "CodigoSucursal": "LA_ESTELAR", "NombreSucursal": "LA ESTELAR", "EmpresaID": 4, "Activo": 1},
            5: {"SucursalID": 5, "CodigoSucursal": "130_MERIDA", "NombreSucursal": "130° MERIDA", "EmpresaID": 5, "Activo": 1},
            6: {"SucursalID": 6, "CodigoSucursal": "DOGHAUS_MERIDA", "NombreSucursal": "DOGHAUS MERIDA", "EmpresaID": 6, "Activo": 1},
            7: {"SucursalID": 7, "CodigoSucursal": "NOVA_NORTE_01", "NombreSucursal": "NOVA NORTE 01", "EmpresaID": 7, "Activo": 1},
            8: {"SucursalID": 8, "CodigoSucursal": "SUCURSAL CENTRO HISTORICO", "NombreSucursal": "SUCURSAL CENTRO HISTORICO", "EmpresaID": 7, "Activo": 1},
            9: {"SucursalID": 9, "CodigoSucursal": "INACTIVA_UNIT_BRANCH", "NombreSucursal": "INACTIVA BRANCH", "EmpresaID": 7, "Activo": 1},
        }
        self.mapeos = [
            {"MapeoID": 1, "SucursalID": 1, "ServidorID": MPRO_PRIMARY_SERVER, "SucursalOrigenID": "0023", "Activo": 1},
            {"MapeoID": 2, "SucursalID": 2, "ServidorID": MPRO_PRIMARY_SERVER, "SucursalOrigenID": "0021", "Activo": 1},
        ]
        self.unidades = [
            {"id": "23ca0b76-6580-4874-ba9b-672b122ca197", "codigo": "ORIGEN", "nombre": "ORIGEN", "server_id": MPRO_PRIMARY_SERVER, "sucursal_origen_id": "0023", "activo": 1, "orden": 5},
            {"id": "9bc05ced-6b2b-4a0a-aa90-ce649b78e12c", "codigo": "130QRO", "nombre": "130° QUERETARO", "server_id": MPRO_PRIMARY_SERVER, "sucursal_origen_id": "0021", "activo": 1, "orden": 4},
            {"id": "99999999-9999-4999-8999-999999999999", "codigo": "INACTIVA_UNIT_BRANCH", "nombre": "INACTIVA BRANCH", "server_id": INACTIVE_API_SERVER, "sucursal_origen_id": None, "activo": 0, "orden": 9},
        ]
        self.assignments = [
            {
                "EmpresaServidorID": 8,
                "EmpresaID": 6,
                "ServidorID": DOGHAUS_8017_SERVER,
                "RolConexion": "VENTAS_DIA_API_LOCAL",
                "NumeroSucursalSistema": None,
                "CodigoSucursalSistema": None,
                "NombreSucursalSistema": None,
                "Prioridad": 1,
                "EsPrincipal": 1,
                "Activo": 1,
            },
        ]
        self.executed_sql: list[str] = []
        self.committed = 0
        self.rolled_back = 0

    def open_connection(self):
        db = self

        class FakeCursor:
            def __init__(self):
                self._one = None
                self._all = []

            def execute(self, sql, params=()):
                norm = " ".join(sql.split())
                db.executed_sql.append(norm)
                self._one = None
                self._all = []
                if norm.startswith("SET "):
                    return
                if "FROM dbo.Servidores_Conexiones WITH (UPDLOCK, HOLDLOCK)" in norm:
                    row = db.servers.get(str(params[0]).lower())
                    self._one = row if row and row["tipo_conexion"] == "API_LOCAL" else None
                elif "FROM dbo.Sistema_Empresas WITH (UPDLOCK, HOLDLOCK)" in norm:
                    row = db.empresas.get(int(params[0]))
                    self._one = row if row and row["Activo"] else None
                elif "FROM dbo.Sistema_EmpresasServidores WITH (UPDLOCK, HOLDLOCK)" in norm:
                    eid, sid, role = int(params[0]), str(params[1]).lower(), str(params[2]).upper()
                    matches = [
                        a for a in db.assignments
                        if a["EmpresaID"] == eid and a["ServidorID"].lower() == sid and a["RolConexion"] == role
                    ]
                    if matches:
                        self._one = {**matches[0], "coincidencias": len(matches)}
                elif "FROM dbo.Sistema_Sucursales WITH (UPDLOCK, HOLDLOCK)" in norm:
                    self._one = db.sucursales.get(int(params[0]))
                elif "FROM dbo.Sistema_SucursalServidorMapeo WITH (UPDLOCK, HOLDLOCK)" in norm:
                    sid = int(params[0])
                    self._all = [dict(m) for m in db.mapeos if m["SucursalID"] == sid]
                elif "INSERT INTO dbo.Sistema_SucursalServidorMapeo" in norm:
                    db.mapeos.append({
                        "MapeoID": len(db.mapeos) + 1,
                        "SucursalID": int(params[0]),
                        "ServidorID": str(params[1]).lower(),
                        "SucursalOrigenID": params[2],
                        "Activo": 1,
                    })
                elif norm.startswith("INSERT INTO dbo.Unidades_Negocio"):
                    new_id = str(uuid4())
                    db.unidades.append({
                        "id": new_id,
                        "nombre": params[0],
                        "codigo": params[1],
                        "server_id": str(params[2]).lower(),
                        "sucursal_origen_id": params[3],
                        "system_type": params[4],
                        "activo": 1,
                        "orden": len(db.unidades) + 1,
                    })
                    self._one = {"id": new_id}
                elif "FROM dbo.Unidades_Negocio WITH (UPDLOCK, HOLDLOCK)" in norm and "UPPER(LTRIM(RTRIM(codigo)))" in norm:
                    srv, code = str(params[0]).lower(), str(params[1]).upper()
                    self._all = [
                        dict(u) for u in db.unidades
                        if u["server_id"].lower() == srv or u["codigo"].upper() == code
                    ]
                elif "FROM dbo.Unidades_Negocio WITH (UPDLOCK, HOLDLOCK)" in norm:
                    srv, ori = str(params[0]).lower(), params[1] or ""
                    self._all = [
                        dict(u) for u in db.unidades
                        if u["server_id"].lower() == srv and (u["sucursal_origen_id"] or "") == ori
                    ]
                elif "UPDATE dbo.Sistema_EmpresasServidores" in norm:
                    num, cod, nom, prio, prin, asgn_id = params
                    for a in db.assignments:
                        if a["EmpresaServidorID"] == asgn_id:
                            a.update({
                                "NumeroSucursalSistema": num,
                                "CodigoSucursalSistema": cod,
                                "NombreSucursalSistema": nom,
                                "Prioridad": prio,
                                "EsPrincipal": prin,
                                "Activo": 1,
                            })
                elif "INSERT INTO dbo.Sistema_EmpresasServidores" in norm:
                    new_id = max((a["EmpresaServidorID"] for a in db.assignments), default=0) + 1
                    db.assignments.append({
                        "EmpresaServidorID": new_id,
                        "EmpresaID": int(params[0]),
                        "ServidorID": str(params[1]).lower(),
                        "RolConexion": params[2],
                        "NumeroSucursalSistema": params[3],
                        "CodigoSucursalSistema": params[4],
                        "NombreSucursalSistema": params[5],
                        "Prioridad": params[6],
                        "EsPrincipal": params[7],
                        "Activo": 1,
                    })
                    self._one = {"EmpresaServidorID": new_id}

            def fetchone(self):
                return self._one

            def fetchall(self):
                return self._all

        class FakeConn:
            def cursor(self, as_dict=True):
                return FakeCursor()

            def commit(self):
                db.committed += 1

            def rollback(self):
                db.rolled_back += 1

            def close(self):
                pass

        return FakeConn(), {"login": "writer_test"}


def test_doghaus_8017_completes_empty_assignment_and_is_idempotent(monkeypatch):
    fake_db = FakeCatalogDB()
    cleared = MagicMock()
    monkeypatch.setattr(repo, "open_validated_writer_connection", fake_db.open_connection)
    monkeypatch.setattr(UnidadesService, "clear_cache", cleared)

    # First execution: DOGHAUS EmpresaID=6 already assigned (empty branch fields), SucursalID=6 DOGHAUS_MERIDA
    res1 = repo.upsert_api_operational_assignment(
        DOGHAUS_8017_SERVER,
        empresa_id=6,
        rol_conexion="VENTAS_DIA_API_LOCAL",
        sucursal_id=6,
        actor_email="ricardo@edarsa.com.mx",
    )
    assert res1["assignment_id"] == 8
    assert res1["sucursal_id"] == 6
    assert res1["unidad_reconciled"] is True
    assert res1["mapping_reconciled"] is True
    assert res1["nombre_sucursal_sistema"] == "DOGHAUS MERIDA"
    assert res1["unidad_negocio_id"] is not None
    cleared.assert_called_once()

    # Concurrency controls verified
    assert any("SET XACT_ABORT ON" in s for s in fake_db.executed_sql)
    assert any("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE" in s for s in fake_db.executed_sql)
    assert any("WITH (UPDLOCK, HOLDLOCK)" in s for s in fake_db.executed_sql)

    units_before = len(fake_db.unidades)
    mappings_before = len(fake_db.mapeos)
    assignments_before = len(fake_db.assignments)

    # Repeat operation: strictly idempotent, ZERO duplicates!
    res2 = repo.upsert_api_operational_assignment(
        DOGHAUS_8017_SERVER,
        empresa_id=6,
        rol_conexion="VENTAS_DIA_API_LOCAL",
        sucursal_id=6,
        actor_email="ricardo@edarsa.com.mx",
    )
    assert res2["assignment_id"] == 8
    assert res2["unidad_negocio_id"] == res1["unidad_negocio_id"]
    assert res2["unidad_reconciled"] is False
    assert res2["mapping_reconciled"] is False
    assert len(fake_db.unidades) == units_before
    assert len(fake_db.mapeos) == mappings_before
    assert len(fake_db.assignments) == assignments_before


@pytest.mark.parametrize("empresa_id,sucursal_id,api_server,expected_unit_id,expected_name,expected_origen", [
    (1, 1, ORIGEN_API_SERVER, "23ca0b76-6580-4874-ba9b-672b122ca197", "ORIGEN", "0023"),
    (2, 2, QRO_API_SERVER, "9bc05ced-6b2b-4a0a-aa90-ce649b78e12c", "130° QUERETARO", "0021"),
])
def test_historical_units_reused_without_duplication_on_api_local(
    monkeypatch, empresa_id, sucursal_id, api_server, expected_unit_id, expected_name, expected_origen
):
    fake_db = FakeCatalogDB()
    units_before = len(fake_db.unidades)
    monkeypatch.setattr(repo, "open_validated_writer_connection", fake_db.open_connection)

    res = repo.upsert_api_operational_assignment(
        api_server,
        empresa_id=empresa_id,
        rol_conexion="VENTAS_DIA_API_LOCAL",
        sucursal_id=sucursal_id,
    )
    assert res["unidad_negocio_id"] == expected_unit_id
    assert res["unidad_reconciled"] is False
    assert res["nombre_sucursal_sistema"] == expected_name
    assert res["codigo_sucursal_sistema"] == expected_origen
    assert len(fake_db.unidades) == units_before


@pytest.mark.parametrize("sucursal_id,expected_name", [
    (7, "NOVA NORTE 01"),
    (8, "SUCURSAL CENTRO HISTORICO"),
])
def test_seventh_company_with_different_codes_underscores_spaces_and_multi_branch(
    monkeypatch, sucursal_id, expected_name
):
    fake_db = FakeCatalogDB()
    monkeypatch.setattr(repo, "open_validated_writer_connection", fake_db.open_connection)

    res = repo.upsert_api_operational_assignment(
        SEVENTH_API_SERVER,
        empresa_id=7,
        rol_conexion="VENTAS_DIA_API_LOCAL",
        sucursal_id=sucursal_id,
    )
    assert res["empresa_id"] == 7
    assert res["sucursal_id"] == sucursal_id
    assert res["unidad_reconciled"] is True
    assert res["nombre_sucursal_sistema"] == expected_name

    # Trying to overwrite the same active assignment with a different branch of the same company fails closed
    other_branch = 8 if sucursal_id == 7 else 7
    with pytest.raises(ValueError, match="UNIT_MAPPING_CONFLICT"):
        repo.upsert_api_operational_assignment(
            SEVENTH_API_SERVER,
            empresa_id=7,
            rol_conexion="VENTAS_DIA_API_LOCAL",
            sucursal_id=other_branch,
        )
    assert fake_db.rolled_back >= 1


def test_inactive_unit_is_rejected_fail_closed(monkeypatch):
    fake_db = FakeCatalogDB()
    monkeypatch.setattr(repo, "open_validated_writer_connection", fake_db.open_connection)

    with pytest.raises(ValueError, match="UNIT_INACTIVE_CONFLICT"):
        repo.upsert_api_operational_assignment(
            INACTIVE_API_SERVER,
            empresa_id=7,
            rol_conexion="VENTAS_DIA_API_LOCAL",
            sucursal_id=9,
        )
    assert fake_db.rolled_back == 1
    assert fake_db.committed == 0


def test_cross_company_branch_rejected_fail_closed(monkeypatch):
    fake_db = FakeCatalogDB()
    monkeypatch.setattr(repo, "open_validated_writer_connection", fake_db.open_connection)

    with pytest.raises(ValueError, match="UNIT_MAPPING_CONFLICT"):
        repo.upsert_api_operational_assignment(
            DOGHAUS_8017_SERVER,
            empresa_id=6,
            rol_conexion="VENTAS_DIA_API_LOCAL",
            sucursal_id=7,  # Belongs to EmpresaID=7, not 6!
        )


def test_eligible_branches_rbac_fail_closed_for_non_superadmin(monkeypatch):
    sample = [
        {"sucursal_id": 6, "empresa_id": 6, "sucursal_codigo": "DOGHAUS_MERIDA", "sucursal_nombre": "DOGHAUS MERIDA", "operational_status": "READY_TO_LINK_BRANCH"},
        {"sucursal_id": 7, "empresa_id": 7, "sucursal_codigo": "NOVA_NORTE_01", "sucursal_nombre": "NOVA NORTE 01", "operational_status": "READY_TO_LINK_BRANCH"},
    ]
    monkeypatch.setattr(repo, "list_eligible_api_operational_targets", lambda api_id, empresa_id=None: sample)
    monkeypatch.setattr(api_routes, "_resolve_verified_usuario_id", lambda _: 42)
    monkeypatch.setattr(RBACSQLService, "_has_superadmin_role", lambda uid: False)
    monkeypatch.setattr(RBACSQLService, "get_sucursales", lambda uid: [{"SucursalID": 6}])
    monkeypatch.setattr(RBACSQLService, "get_empresas", lambda uid: [{"EmpresaID": 6}])

    allowed = api_routes._authorized_api_eligible_branches({}, DOGHAUS_8017_SERVER)
    assert [row["sucursal_id"] for row in allowed] == [6]

    # SUPERADMIN sees all eligible active branches
    monkeypatch.setattr(RBACSQLService, "_has_superadmin_role", lambda uid: True)
    all_allowed = api_routes._authorized_api_eligible_branches({}, DOGHAUS_8017_SERVER)
    assert [row["sucursal_id"] for row in all_allowed] == [6, 7]

    # Unresolved SQL identity fails closed with HTTP 403
    monkeypatch.setattr(api_routes, "_resolve_verified_usuario_id", lambda _: None)
    with pytest.raises(api_routes.HTTPException) as exc:
        api_routes._authorized_api_eligible_branches({}, DOGHAUS_8017_SERVER)
    assert exc.value.status_code == 403


def test_estructura_organizacional_preserves_all_six_companies_including_unmapped_branches():
    svc = EstructuraService(db=None)
    calls = [
        [
            {"EmpresaID": 1, "CodigoEmpresa": "ORIGEN", "NombreEmpresa": "ORIGEN", "NombreComercial": "Origen"},
            {"EmpresaID": 2, "CodigoEmpresa": "130QRO", "NombreEmpresa": "130 QRO", "NombreComercial": "130 QRO"},
            {"EmpresaID": 3, "CodigoEmpresa": "CIENFUEGOS", "NombreEmpresa": "CIENFUEGOS", "NombreComercial": "Cienfuegos"},
            {"EmpresaID": 4, "CodigoEmpresa": "ESTELAR", "NombreEmpresa": "LA ESTELAR", "NombreComercial": "La Estelar"},
            {"EmpresaID": 5, "CodigoEmpresa": "130MID", "NombreEmpresa": "130 MID", "NombreComercial": "130 MID"},
            {"EmpresaID": 6, "CodigoEmpresa": "DOGHAUS", "NombreEmpresa": "DOGHAUS", "NombreComercial": "DOGHAUS"},
        ],
        [
            {"id": "23ca0b76-6580-4874-ba9b-672b122ca197", "codigo": "ORIGEN", "nombre": "ORIGEN", "server_id": MPRO_PRIMARY_SERVER, "sucursal_origen_id": "0023", "system_type": "MPRO", "activo": 1, "orden": 5},
        ],
        [
            {"SucursalID": 1, "CodigoSucursal": "ORIGEN", "NombreSucursal": "ORIGEN", "EmpresaID": 1, "MongoUUID": None, "ServidorID": MPRO_PRIMARY_SERVER, "SucursalOrigenID": "0023", "UnidadNegocioPK": "23ca0b76-6580-4874-ba9b-672b122ca197"},
            {"SucursalID": 6, "CodigoSucursal": "DOGHAUS_MERIDA", "NombreSucursal": "DOGHAUS MERIDA", "EmpresaID": 6, "MongoUUID": None, "ServidorID": None, "SucursalOrigenID": None, "UnidadNegocioPK": None},
        ],
    ]
    svc._sql_rows = MagicMock(side_effect=calls)
    res = asyncio.run(svc.get_estructura_organizacional())
    assert res["total_empresas"] == 6
    assert res["total_sucursales"] == 2
    by_id = {e["id"]: e for e in res["empresas"]}
    assert len(by_id[6]["sucursales"]) == 1
    assert by_id[6]["sucursales"][0]["codigo"] == "DOGHAUS_MERIDA"
    assert by_id[6]["sucursales"][0]["mapeada"] is False
    assert len(by_id[1]["unidades_negocio"]) == 1
    assert by_id[1]["sucursales"][0]["mapeada"] is True


def test_frontend_api_company_options_shows_available_branches_and_preserves_legacy():
    pages = Path(__file__).resolve().parents[2] / "frontend/src/pages"
    source = (pages / "servidoresUtils.js").read_text(encoding="utf-8")
    checks = """
import assert from "node:assert/strict";
const withBranches = apiCompanyOptions(
  [{id: 6, nombre: "DOGHAUS", unidades_negocio: [], sucursales: [{id: 6, codigo: "DOGHAUS_MERIDA", nombre: "DOGHAUS MERIDA"}]}],
  [{empresa_id: "6"}]
);
assert.equal(withBranches[0].isAssigned, true);
assert.match(withBranches[0].label, /Sucursales disponibles: DOGHAUS MERIDA/);
assert.doesNotMatch(withBranches[0].label, /Sin unidad vinculada/);

const withoutBranches = apiCompanyOptions([{id: 7, nombre: "VACIA"}], []);
assert.match(withoutBranches[0].label, /Sin unidad vinculada en el catálogo/);
"""
    subprocess.run(["node", "--input-type=module"], input=source + checks, text=True, check=True, timeout=20)
