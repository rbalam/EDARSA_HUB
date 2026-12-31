"""Hermetic contract tests for canonical caller-cursor RBAC resolution.

SQL session metadata is simulated. These tests do not certify real SQL locking,
isolation, connection driver behavior, or an immutable transaction identity.
"""
from __future__ import annotations

from uuid import UUID
from unittest.mock import Mock
import pytest

from modules.rbac_context_sql import context_service as mod
from modules.rbac_context_sql.context_service import RBACContextService


UNIT_A = str(UUID("11111111-1111-4111-8111-111111111111"))
UNIT_B = str(UUID("22222222-2222-4222-8222-222222222222"))


class _TxnCursor:
    """In-memory DB-API cursor simulating an active caller writer transaction."""

    def __init__(
        self,
        *,
        user_row=None,
        scope_rows=None,
        role_rows=None,
        perm_rows=None,
        raise_on_execute=None,
        transaction_states=None,
    ):
        self.user_row = user_row
        self.scope_rows = list(scope_rows or [])
        self.role_rows = list(role_rows or [])
        self.perm_rows = list(perm_rows or [])
        self.raise_on_execute = raise_on_execute
        self.transaction_states = [(1, 1, 71)] if transaction_states is None else list(transaction_states)
        self.transaction_reads = 0
        self.connection = Mock()
        self.description = []
        self._last_rows = []
        self.queries = []
        self.closed = False

    def execute(self, sql, params=()):
        if self.raise_on_execute is not None:
            raise self.raise_on_execute
        compact = " ".join(sql.split())
        self.queries.append((compact, params))
        if compact.startswith("SELECT @@TRANCOUNT"):
            self.description = [("TransactionCount",), ("TransactionState",), ("SessionID",)]
            index = min(self.transaction_reads, len(self.transaction_states) - 1)
            state = self.transaction_states[index] if index >= 0 else None
            self.transaction_reads += 1
            self._last_rows = [] if state is None else [state]
        elif "FROM dbo.Usuario_Catalogo u" in compact:
            self.description = [
                ("UsuarioID",), ("PublicUUID",), ("Email",),
                ("NombreCompleto",), ("Activo",), ("FechaAlta",), ("FechaModificacion",),
            ]
            self._last_rows = [self.user_row] if self.user_row is not None else []
        elif "SELECT DISTINCT urc.UnidadNegocioID" in compact:
            self.description = [
                ("UnidadNegocioID",), ("UnidadNegocioNombre",),
                ("EmpresaID",), ("NombreEmpresa",),
                ("SucursalID",), ("NombreSucursal",),
            ]
            self._last_rows = list(self.scope_rows)
        elif "urc.UsuarioRolContextoID" in compact:
            self.description = [
                ("UsuarioRolContextoID",), ("UsuarioID",), ("RolID",),
                ("CodigoRol",), ("NombreRol",), ("EmpresaID",),
                ("UnidadNegocioID",), ("SucursalID",), ("EsRolPrimario",), ("Activo",),
            ]
            self._last_rows = list(self.role_rows)
        elif "FROM dbo.Usuario_RolesContexto urc" in compact and "Usuario_PermisosRolModulo" in compact:
            self.description = [
                ("RolID",), ("CodigoRol",), ("NombreRol",),
                ("EmpresaID",), ("UnidadNegocioID",), ("SucursalID",),
                ("ModuloID",), ("CodigoModulo",), ("NombreModulo",),
                ("AccionID",), ("CodigoAccion",), ("NombreAccion",),
                ("Permitido",), ("RestriccionPropietario",),
                ("RestriccionSucursal",), ("RequiereAutorizacion",),
            ]
            self._last_rows = list(self.perm_rows)
        else:
            raise AssertionError(f"Unexpected SQL: {compact}")

    def fetchone(self):
        return self._last_rows[0] if self._last_rows else None

    def fetchall(self):
        return list(self._last_rows)

    def close(self):
        self.closed = True


def _valid_cursor(*, perm_module="CAVA_SOCIOS", perm_action="VER", permitido=1):
    return _TxnCursor(
        user_row=(8, "1e18a085-4092-40d8-aefa-bbafd1cdb939", "op@edarsa.com", "Operador", 1, None, None),
        scope_rows=[(UNIT_A, "Unidad Norte", 10, "Empresa 10", 20, "Sucursal 20")],
        role_rows=[(101, 8, 5, "OPERADOR", "Operador", 10, UNIT_A, 20, 1, 1)],
        perm_rows=[(5, "OPERADOR", "Operador", 10, UNIT_A, 20, 40, perm_module, "Cava Socios", 1, perm_action, "Ver", permitido, 0, 0, 0)],
    )


def test_require_permission_in_transaction_uses_same_cursor_and_never_opens_new_connection(monkeypatch):
    def _forbid_new_connection():
        raise AssertionError("Transactional RBAC must NEVER open a second SQL connection")

    monkeypatch.setattr(mod, "get_sql_connection", _forbid_new_connection)
    monkeypatch.setattr(mod, "resolve_sql_usuario_id", lambda _user: (_ for _ in ()).throw(AssertionError("no identity connection")))
    cur = _valid_cursor()
    svc = RBACContextService()

    proof = svc.require_permission_in_transaction(
        cur,
        usuario_id=8,
        empresa_id=10,
        unidad_negocio_id=UNIT_A,
        sucursal_id=20,
        permission_code="cava_socios_ver",
    )

    assert proof["authorized"] is True
    assert proof["same_transaction"] is True
    assert proof["usuario_id"] == 8
    assert proof["empresa_id"] == 10
    assert proof["unidad_negocio_id"] == UNIT_A
    assert proof["sucursal_id"] == 20
    assert proof["permission_code"] == "CAVA_SOCIOS_VER"
    assert len(cur.queries) == 6
    assert cur.transaction_reads == 2
    statements = " ".join(sql for sql, _ in cur.queries)
    for alias in ("r", "u", "um", "ua"):
        assert f"ISNULL({alias}.Activo" not in statements
        assert f"{alias}.Activo = 1" in statements
    assert all(sql.startswith("SELECT ") for sql, _params in cur.queries)
    assert cur.connection.mock_calls == []
    assert cur.closed is False


def test_require_permission_in_transaction_rejects_cross_company_unit_or_branch(monkeypatch):
    monkeypatch.setattr(mod, "get_sql_connection", lambda: (_ for _ in ()).throw(AssertionError("no conn")))
    svc = RBACContextService()

    # Cross-empresa
    with pytest.raises(PermissionError):
        svc.require_permission_in_transaction(
            _valid_cursor(), usuario_id=8, empresa_id=99,
            unidad_negocio_id=UNIT_A, sucursal_id=20, permission_code="CAVA_SOCIOS_VER",
        )
    # Cross-unidad
    with pytest.raises(PermissionError):
        svc.require_permission_in_transaction(
            _valid_cursor(), usuario_id=8, empresa_id=10,
            unidad_negocio_id=UNIT_B, sucursal_id=20, permission_code="CAVA_SOCIOS_VER",
        )
    # Cross-sucursal
    with pytest.raises(PermissionError):
        svc.require_permission_in_transaction(
            _valid_cursor(), usuario_id=8, empresa_id=10,
            unidad_negocio_id=UNIT_A, sucursal_id=999, permission_code="CAVA_SOCIOS_VER",
        )


def test_require_permission_in_transaction_rejects_inactive_user_and_missing_permission(monkeypatch):
    monkeypatch.setattr(mod, "get_sql_connection", lambda: (_ for _ in ()).throw(AssertionError("no conn")))
    svc = RBACContextService()

    inactive_cur = _TxnCursor(
        user_row=(8, "1e18a085-4092-40d8-aefa-bbafd1cdb939", "op@edarsa.com", "Operador", 0, None, None),
    )
    with pytest.raises(PermissionError, match="CANONICAL_SQL_USER_INACTIVE_OR_NOT_FOUND"):
        svc.require_permission_in_transaction(
            inactive_cur, usuario_id=8, empresa_id=10,
            unidad_negocio_id=UNIT_A, sucursal_id=20, permission_code="CAVA_SOCIOS_VER",
        )

    denied_cur = _valid_cursor(perm_module="CAVA_SOCIOS", perm_action="VER", permitido=1)
    with pytest.raises(PermissionError, match="TRANSACTIONAL_PERMISSION_DENIED:CAVA_SOCIOS_EDITAR"):
        svc.require_permission_in_transaction(
            denied_cur, usuario_id=8, empresa_id=10,
            unidad_negocio_id=UNIT_A, sucursal_id=20, permission_code="CAVA_SOCIOS_EDITAR",
        )

    unpermitted_cur = _valid_cursor(perm_module="CAVA_SOCIOS", perm_action="VER", permitido=0)
    with pytest.raises(PermissionError, match="TRANSACTIONAL_PERMISSION_DENIED:CAVA_SOCIOS_VER"):
        svc.require_permission_in_transaction(
            unpermitted_cur, usuario_id=8, empresa_id=10,
            unidad_negocio_id=UNIT_A, sucursal_id=20, permission_code="CAVA_SOCIOS_VER",
        )


@pytest.mark.parametrize("bad_perm", ["", "   ", "*", "CAVA_*", None, 123])
def test_require_permission_in_transaction_rejects_wildcard_or_invalid_permission_code(bad_perm):
    svc = RBACContextService()
    with pytest.raises(PermissionError):
        svc.require_permission_in_transaction(
            _valid_cursor(), usuario_id=8, empresa_id=10,
            unidad_negocio_id=UNIT_A, sucursal_id=20, permission_code=bad_perm,
        )


def test_require_permission_in_transaction_rejects_invalid_cursor_and_sql_errors():
    svc = RBACContextService()
    with pytest.raises(PermissionError, match="TRANSACTION_CURSOR_REQUIRED"):
        svc.require_permission_in_transaction(
            None, usuario_id=8, empresa_id=10,
            unidad_negocio_id=UNIT_A, sucursal_id=20, permission_code="CAVA_SOCIOS_VER",
        )

    broken_cur = _TxnCursor(raise_on_execute=RuntimeError("sql deadlocked"))
    with pytest.raises(PermissionError, match="TRANSACTIONAL_RBAC_RESOLUTION_FAILED"):
        svc.require_permission_in_transaction(
            broken_cur, usuario_id=8, empresa_id=10,
            unidad_negocio_id=UNIT_A, sucursal_id=20, permission_code="CAVA_SOCIOS_VER",
        )


def test_get_user_context_in_transaction_ignores_forged_jwt_role_claims(monkeypatch):
    monkeypatch.setattr(mod, "get_sql_connection", lambda: (_ for _ in ()).throw(AssertionError("no conn")))
    svc = RBACContextService()
    # Caller supplies forged SUPERADMIN role claim in dict, but SQL has no matching scope/roles
    empty_cur = _TxnCursor(
        user_row=(8, "1e18a085-4092-40d8-aefa-bbafd1cdb939", "op@edarsa.com", "Operador", 1, None, None),
        scope_rows=[],
        role_rows=[],
        perm_rows=[],
    )
    forged_user = {"UsuarioID": 8, "role": "SUPERADMIN", "permissions": ["*"]}
    with pytest.raises(PermissionError):
        svc.get_user_context_in_transaction(
            empty_cur, forged_user, empresa_id=10, unidad_negocio_id=UNIT_A, sucursal_id=20,
        )

def _proof(cur, **overrides):
    args = dict(usuario_id=8, empresa_id=10, unidad_negocio_id=UNIT_A,
                sucursal_id=20, permission_code="CAVA_SOCIOS_VER")
    args.update(overrides)
    return RBACContextService().require_permission_in_transaction(cur, **args)


@pytest.mark.parametrize("index", [13, 15])
@pytest.mark.parametrize("value", [1, True, None, "0", "1", 2])
def test_conditioned_or_ambiguous_grant_is_not_an_authorization(index, value):
    cur = _valid_cursor()
    row = list(cur.perm_rows[0])
    row[index] = value
    cur.perm_rows = [tuple(row)]
    with pytest.raises(PermissionError, match="CONDITION_UNVERIFIED"):
        _proof(cur)
    assert cur.connection.mock_calls == []
    assert cur.closed is False


@pytest.mark.parametrize("value", [None, "0", "1", 2])
def test_ambiguous_branch_restriction_does_not_authorize(value):
    cur = _valid_cursor()
    row = list(cur.perm_rows[0])
    row[14] = value
    cur.perm_rows = [tuple(row)]
    with pytest.raises(PermissionError, match="CONDITION_UNVERIFIED"):
        _proof(cur)


def test_exact_branch_satisfies_branch_restriction():
    cur = _valid_cursor()
    row = list(cur.perm_rows[0])
    row[14] = 1
    cur.perm_rows = [tuple(row)]
    assert _proof(cur)["authorized"] is True
    with pytest.raises(PermissionError):
        _proof(cur, sucursal_id=21)


def test_independent_unconditional_grant_survives_a_conditioned_grant():
    cur = _valid_cursor()
    conditioned = list(cur.perm_rows[0])
    conditioned[13] = 1
    cur.perm_rows.append(tuple(conditioned))
    proof = _proof(cur)
    assert proof["authorized"] is True
    assert len(proof["permisos_efectivos"]) == 1
    assert proof["permisos_efectivos"][0]["RestriccionPropietario"] == 0


@pytest.mark.parametrize("value", [None, "1", "0", 2, -1])
def test_only_explicit_sql_permission_bit_authorizes(value):
    cur = _valid_cursor(permitido=value)
    with pytest.raises(PermissionError, match="TRANSACTIONAL_PERMISSION_DENIED"):
        _proof(cur)


@pytest.mark.parametrize("value", [True, False, 0, -1, "8", None, {"UsuarioID": 8}])
def test_transactional_identity_requires_a_positive_sql_integer_without_resolver(monkeypatch, value):
    resolver = Mock(side_effect=AssertionError("identity lookup must not open another connection"))
    connection = Mock(side_effect=AssertionError("no new connection"))
    monkeypatch.setattr(mod, "resolve_sql_usuario_id", resolver)
    monkeypatch.setattr(mod, "get_sql_connection", connection)
    cur = _valid_cursor()
    with pytest.raises(PermissionError, match="CANONICAL_SQL_USER_REQUIRED"):
        _proof(cur, usuario_id=value)
    resolver.assert_not_called()
    connection.assert_not_called()
    assert cur.queries == []


@pytest.mark.parametrize("states", [[(0, 0, 71)], [(1, -1, 71)], [(1, 0, 71)], [(True, 1, 71)], [(1, 1, None)], []])
def test_active_committable_transaction_is_required_before_context_reads(states):
    cur = _valid_cursor()
    cur.transaction_states = states
    with pytest.raises(PermissionError, match="ACTIVE_SQL_TRANSACTION_REQUIRED"):
        _proof(cur)
    assert len(cur.queries) == 1
    assert cur.connection.mock_calls == []


def test_nested_caller_transaction_is_valid_and_not_owned_by_resolver():
    cur = _valid_cursor()
    cur.transaction_states = [(2, 1, 71), (2, 1, 71)]
    assert _proof(cur)["same_transaction"] is True
    assert cur.connection.mock_calls == []
    assert cur.closed is False


@pytest.mark.parametrize("last,error", [
    ((0, 0, 71), "ACTIVE_SQL_TRANSACTION_REQUIRED"),
    ((1, -1, 71), "ACTIVE_SQL_TRANSACTION_REQUIRED"),
    ((2, 1, 71), "CALLER_TRANSACTION_CONTEXT_CHANGED"),
    ((1, 1, 72), "CALLER_TRANSACTION_CONTEXT_CHANGED"),
])
def test_changed_transaction_observation_fails_closed(last, error):
    cur = _valid_cursor()
    cur.transaction_states = [(1, 1, 71), last]
    with pytest.raises(PermissionError, match=error):
        _proof(cur)
    assert cur.connection.mock_calls == []


def test_permission_requires_the_same_active_contextual_role():
    cur = _valid_cursor()
    row = list(cur.perm_rows[0])
    row[0] = 999
    cur.perm_rows = [tuple(row)]
    with pytest.raises(PermissionError, match="TRANSACTIONAL_PERMISSION_DENIED"):
        _proof(cur)


class _LegacyConnection:
    def __init__(self, cursor):
        self._cursor = cursor

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def cursor(self):
        return self._cursor


def _legacy(monkeypatch, cur, *, current_user=None, resolved_id=8, **kwargs):
    user = current_user if current_user is not None else {"UsuarioID": 8, "public_uuid": "legacy-fallback"}
    resolver = Mock(return_value=resolved_id)
    connection = Mock(return_value=_LegacyConnection(cur))
    monkeypatch.setattr(mod, "resolve_sql_usuario_id", resolver)
    monkeypatch.setattr(mod, "get_sql_connection", connection)
    result = RBACContextService().get_user_context(user, **kwargs)
    resolver.assert_called_once_with(user)
    if resolved_id:
        connection.assert_called_once_with()
    else:
        connection.assert_not_called()
    assert cur.transaction_reads == 0
    return result


@pytest.mark.parametrize("active", [None, 0])
def test_legacy_missing_or_inactive_user_still_returns_none_with_forbidden_flag(monkeypatch, active):
    cur = _valid_cursor()
    if active is None:
        cur.user_row = None
    else:
        user = list(cur.user_row)
        user[4] = active
        cur.user_row = tuple(user)
    assert _legacy(monkeypatch, cur, raise_on_forbidden=True) is None


def test_legacy_missing_identity_does_not_open_a_connection(monkeypatch):
    assert _legacy(monkeypatch, _valid_cursor(), resolved_id=None) is None


def test_legacy_no_roles_returns_context_with_empty_permissions(monkeypatch):
    cur = _valid_cursor()
    cur.role_rows = []
    result = _legacy(monkeypatch, cur, raise_on_forbidden=True)
    assert result["usuario_id"] == 8
    assert result["roles_contexto"] == []
    assert result["permisos_efectivos"] == []


def test_legacy_no_scopes_without_explicit_scope_returns_empty_context(monkeypatch):
    cur = _valid_cursor()
    cur.scope_rows = []
    result = _legacy(monkeypatch, cur, raise_on_forbidden=True)
    assert result["unidades_permitidas"] == []
    assert result["empresa_activa"] is None
    assert result["unidad_activa"] is None
    assert result["sucursal_activa"] is None


def test_legacy_scope_denial_retains_optional_raise(monkeypatch):
    cur = _valid_cursor()
    assert _legacy(monkeypatch, cur, empresa_id=99) is None
    with pytest.raises(PermissionError, match="fuera del alcance autorizado"):
        _legacy(monkeypatch, _valid_cursor(), empresa_id=99, raise_on_forbidden=True)


def test_legacy_reports_condition_metadata_without_transaction_requirement(monkeypatch):
    cur = _valid_cursor()
    cur.transaction_states = [(0, 0, 71)]
    row = list(cur.perm_rows[0])
    row[13] = 1
    row[15] = 1
    cur.perm_rows = [tuple(row)]
    result = _legacy(monkeypatch, cur, raise_on_forbidden=True)
    assert result["permisos_efectivos"][0]["RequiereAutorizacion"] == 1
    assert result["permisos_efectivos"][0]["RestriccionPropietario"] == 1
    assert result["permisos_efectivos"][0]["CodigoPermiso"] == "CAVA_SOCIOS_VER"


def test_legacy_sql_failure_and_permission_error_keep_distinct_behavior(monkeypatch):
    assert _legacy(monkeypatch, _TxnCursor(raise_on_execute=RuntimeError("SQL unavailable"))) is None
    with pytest.raises(PermissionError, match="legacy denied"):
        _legacy(monkeypatch, _TxnCursor(raise_on_execute=PermissionError("legacy denied")))


def test_legacy_identity_resolver_error_still_propagates_outside_sql_try(monkeypatch):
    monkeypatch.setattr(mod, "resolve_sql_usuario_id", Mock(side_effect=RuntimeError("identity failed")))
    connection = Mock(side_effect=AssertionError("connection should not be attempted"))
    monkeypatch.setattr(mod, "get_sql_connection", connection)
    with pytest.raises(RuntimeError, match="identity failed"):
        RBACContextService().get_user_context({"UsuarioID": 8})
    connection.assert_not_called()


@pytest.mark.parametrize("active", ["0", "1", 2, None])
def test_transactional_user_requires_explicit_active_sql_bit(active):
    cur = _valid_cursor()
    row = list(cur.user_row)
    row[4] = active
    cur.user_row = tuple(row)
    with pytest.raises(PermissionError, match="CANONICAL_SQL_USER_INACTIVE_OR_NOT_FOUND"):
        _proof(cur)


def test_transactional_mapping_user_without_active_column_fails_closed():
    cur = _valid_cursor()
    columns = ["UsuarioID", "PublicUUID", "Email", "NombreCompleto", "Activo", "FechaAlta", "FechaModificacion"]
    cur.user_row = dict(zip(columns, cur.user_row))
    del cur.user_row["Activo"]
    with pytest.raises(PermissionError, match="CANONICAL_SQL_USER_INACTIVE_OR_NOT_FOUND"):
        _proof(cur)
