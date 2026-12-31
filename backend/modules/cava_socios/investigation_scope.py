"""Bridge from canonical RBAC context to Cavas/COA investigation ownership.

No database connection, authorization grant, persistence or inventory mutation.
The context and bottle row MUST come from authenticated server-side resolvers.
"""
from dataclasses import dataclass
from typing import Any, Mapping
from uuid import UUID


class InvestigationScopeError(PermissionError):
    pass


def _uuid(value: Any) -> UUID:
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise InvestigationScopeError("INVALID_CANONICAL_UUID") from exc


def _sql_id(value: Any) -> int:
    if type(value) is not int or value <= 0:
        raise InvestigationScopeError("INVALID_CANONICAL_SQL_ID")
    return value


@dataclass(frozen=True)
class InvestigationScope:
    empresa_id: int
    unidad_negocio_id: UUID
    sucursal_id: int
    usuario_id: int

    @property
    def cava_empresa_id(self) -> UUID:
        """Legacy Cavas EmpresaID represents the unit UUID, not the COA company."""
        return self.unidad_negocio_id


def resolve_investigation_scope(
    context: Mapping[str, Any], *, unidad_negocio_id: Any,
    empresa_id: int, sucursal_id: int,
) -> InvestigationScope:
    """Bind explicit selectors to an exact allowed triple in SQL RBAC context.

    The caller must first resolve contextual permissions for the action.
    Missing/ambiguous or mismatched context cannot fall back to the first unit.
    """
    if not isinstance(context, Mapping):
        raise InvestigationScopeError("CANONICAL_CONTEXT_REQUIRED")
    company = _sql_id(empresa_id)
    unit = _uuid(unidad_negocio_id)
    branch = _sql_id(sucursal_id)
    actor = _sql_id(context.get("usuario_id"))
    if (
        _sql_id(context.get("empresa_activa")) != company
        or _uuid(context.get("unidad_activa")) != unit
        or _sql_id(context.get("sucursal_activa")) != branch
    ):
        raise InvestigationScopeError("ACTIVE_CONTEXT_MISMATCH")
    rows = context.get("unidades_permitidas")
    if not isinstance(rows, (list, tuple)):
        raise InvestigationScopeError("CANONICAL_SCOPE_REQUIRED")
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        try:
            triple = (_sql_id(row.get("EmpresaID")),
                      _uuid(row.get("UnidadNegocioID")),
                      _sql_id(row.get("SucursalID")))
        except InvestigationScopeError:
            continue
        if triple == (company, unit, branch):
            return InvestigationScope(company, unit, branch, actor)
    raise InvestigationScopeError("COMPANY_UNIT_BRANCH_NOT_AUTHORIZED")


def bind_bottle_to_investigation(
    scope: InvestigationScope, *, bottle_id: Any,
    bottle_row: Mapping[str, Any],
) -> UUID:
    """Check persisted Cavas ownership; return the canonical socio UUID.

    The repository must read the row under the authorized unit, and separately
    validate current physical custody before executing a resolution.
    """
    if not isinstance(scope, InvestigationScope) or not isinstance(bottle_row, Mapping):
        raise InvestigationScopeError("CANONICAL_BOTTLE_REQUIRED")
    if (
        _uuid(bottle_row.get("BotellaID")) != _uuid(bottle_id)
        or _uuid(bottle_row.get("EmpresaID")) != scope.cava_empresa_id
    ):
        raise InvestigationScopeError("BOTTLE_SCOPE_MISMATCH")
    return _uuid(bottle_row.get("SocioID"))
