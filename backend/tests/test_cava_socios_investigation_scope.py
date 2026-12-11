"""Offline scope contract tests; never open SQL or mutate Cavas."""
from uuid import UUID
import pytest

from modules.cava_socios.investigation_scope import (
    InvestigationScopeError, resolve_investigation_scope,
    bind_bottle_to_investigation,
)

UNIT = "12345678-1234-5678-1234-567812345678"
OTHER = "87654321-4321-8765-4321-876543218765"
BOTTLE = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
SOCIO = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"

def context():
    return {
        "usuario_id": 8, "empresa_activa": 4, "unidad_activa": UNIT,
        "sucursal_activa": 11,
        "unidades_permitidas": [
            {"EmpresaID": 4, "UnidadNegocioID": UNIT, "SucursalID": 11},
            {"EmpresaID": 5, "UnidadNegocioID": UNIT, "SucursalID": 12},
            {"EmpresaID": 4, "UnidadNegocioID": OTHER, "SucursalID": 11},
        ],
    }

def resolve(ctx=None, **overrides):
    args = {"empresa_id": 4, "unidad_negocio_id": UNIT, "sucursal_id": 11}
    args.update(overrides)
    return resolve_investigation_scope(context() if ctx is None else ctx, **args)

def test_company_integer_and_unit_uuid_are_not_interchangeable():
    s = resolve()
    assert s.empresa_id == 4
    assert s.unidad_negocio_id == UUID(UNIT)
    assert s.cava_empresa_id == UUID(UNIT)
    assert s.sucursal_id == 11 and s.usuario_id == 8

@pytest.mark.parametrize("key,value", [
    ("empresa_id", 5), ("sucursal_id", 12), ("unidad_negocio_id", OTHER),
    ("empresa_id", UNIT), ("empresa_id", True), ("sucursal_id", None),
    ("unidad_negocio_id", "invalid"),
])
def test_explicit_selectors_must_match_active_context(key, value):
    with pytest.raises(InvestigationScopeError):
        resolve(**{key: value})

def test_scope_cannot_mix_individually_permitted_company_unit_branch():
    c = context()
    c["empresa_activa"] = 5
    with pytest.raises(InvestigationScopeError, match="NOT_AUTHORIZED"):
        resolve(c, empresa_id=5)

@pytest.mark.parametrize("key", ["usuario_id", "empresa_activa", "unidad_activa",
                                "sucursal_activa", "unidades_permitidas"])
def test_missing_context_fails_closed(key):
    c = context()
    del c[key]
    with pytest.raises(InvestigationScopeError):
        resolve(c)

def test_no_first_row_fallback():
    c = context()
    c["unidades_permitidas"] = c["unidades_permitidas"][1:]
    with pytest.raises(InvestigationScopeError, match="NOT_AUTHORIZED"):
        resolve(c)

def bottle():
    return {"BotellaID": BOTTLE, "EmpresaID": UNIT, "SocioID": SOCIO}

def test_bind_bottle_owner_from_canonical_row():
    assert bind_bottle_to_investigation(resolve(), bottle_id=BOTTLE,
                                        bottle_row=bottle()) == UUID(SOCIO)

@pytest.mark.parametrize("key,value", [
    ("BotellaID", OTHER), ("EmpresaID", OTHER), ("EmpresaID", 4),
    ("SocioID", None),
])
def test_invalid_or_cross_unit_bottle_denied(key, value):
    b = bottle()
    b[key] = value
    with pytest.raises(InvestigationScopeError):
        bind_bottle_to_investigation(resolve(), bottle_id=BOTTLE, bottle_row=b)
