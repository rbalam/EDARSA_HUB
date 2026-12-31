"""
Pruebas aisladas (herméticas, sin LIVE ni dependencias de conftest global) para:
Seguridad -> Usuarios -> Permisos (Gate SEC-RBAC-USUARIOS-P0-BATCH-R3).

Cobertura:
1. Contratos UI/fail-closed de frontend/src/pages/Usuarios.js:
   - Manejo explícito de errores HTTP 400/401/403/404/422/500 al guardar permisos.
   - Estados explícitos de catálogos (loading, empty, unauthorized, error, loaded) + reintento.
   - Bloqueo fail-closed del guardado si hay catálogos sin verificar o fallidos.
   - Eliminación de etiquetas peligrosas 'vacío = todas' / 'vacío = todos'.
   - Distinción entre almacenes físicos (/almacenes + Inventarios) y departamentos (/departamentos).
   - 4 vistas independientes (Grupo, Corporativo, Empresa, Servidor) con Grupo != Corporativo.
   - Selección masiva y parcial respetando elegibilidad, conteos, confirmación y trazabilidad.
2. Contratos backend aislados de update_user_permissions (sin BD LIVE):
   - Guardado válido con persistencia SQL (servidores, sucursales, almacenes) y commit.
   - Validación HTTP 400 (payload inválido, llaves prohibidas anti-escalamiento RBAC, llaves desconocidas, tipos).
   - HTTP 403 por falta de autorización RBAC, jerarquía SuperAdmin y fuera de alcance organizacional.
   - HTTP 404 cuando usuario no existe en repositorio o Usuario_Catalogo activo.
   - Sucursales y almacenes vacíos (desactiva previas sin insertar vacíos).
   - Rollback SQL atómico ante error pymssql -> HTTP 500.
   - Resolución de identificador tanto UsuarioID numérico como PublicUUID.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

# Hermetic non-live env defaults strictly for import-time config loaders
# (the isolated worker worktree intentionally has no backend/.env and never hits SQL LIVE).
for _k, _v in {
    "EDARSAHUB_SQL_HOST": "127.0.0.1",
    "EDARSAHUB_SQL_PORT": "1433",
    "EDARSAHUB_SQL_DATABASE": "EDARSAHUB_HERMETIC_TEST",
    "EDARSAHUB_SQL_USER": "hermetic_ro",
    "EDARSAHUB_SQL_PASSWORD": "hermetic_not_used_in_unit_tests",
    "JWT_SECRET": "hermetic_unit_test_jwt_signing_material_only",
    "SERVER_SECRET_KEY": "hermetic_unit_test_server_key_only",
}.items():
    os.environ.setdefault(_k, _v)


def _usuarios_js_path() -> Path:
    override = os.environ.get("TEST_USUARIOS_JS_PATH")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "Usuarios.js"


def _usuarios_source() -> str:
    return _usuarios_js_path().read_text(encoding="utf-8")


def test_usuarios_unverified_selected_catalogs_fail_closed_for_missing_unknown_and_idle_states():
    src = _usuarios_source()
    guard = src.split("const getUnverifiedSelectedCatalogs = useCallback(() => {", 1)[1].split("const retryFailedCatalogs = async () => {", 1)[0]
    assert "scopeCatalogMeta.status !== 'loaded'" in guard
    assert "if (!sucState || !['loaded', 'empty'].includes(sucState.status))" in guard
    assert "if (!almState || !['loaded', 'empty'].includes(almState.status))" in guard
    assert "sucState?.status || 'unverified'" in guard
    assert "almState?.status || 'unverified'" in guard



# ============================================================================
# 1. CONTRATOS FRONTEND: GUARDADO, CATÁLOGOS, 4 VISTAS, SELECCIÓN MASIVA, INVENTARIOS
# ============================================================================


def test_usuarios_candidate_jsx_parses_and_rejects_orphan_table_cell():
    """Parse the candidate itself. Do not load React, issue HTTP requests or save permissions."""
    import json
    import os
    from pathlib import Path
    import shutil
    import subprocess

    root = Path(__file__).resolve().parents[2]
    frontend = root / "frontend"
    page = Path(_usuarios_js_path()).resolve(strict=True)
    assert page == frontend / "src" / "pages" / "Usuarios.js", (
        "La prueba de Usuarios debe leer la revisión candidata del Worker"
    )
    node = shutil.which("node")
    assert node, "Falta Node en el entorno de verificación del frontend"
    # Use the same installed Babel as the frontend. Read only the candidate's JSX.
    tool_root = frontend
    parser_package = Path("node_modules") / "@babel" / "parser" / "package.json"
    node_dirs = [Path(p) for p in os.environ.get("NODE_PATH", "").split(os.pathsep) if p]
    inherited = any((p / "@babel" / "parser" / "package.json").is_file() for p in node_dirs)
    if not inherited and not (frontend / parser_package).is_file():
        # A linked worktree contains tracked files but normally no node_modules.
        common = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=root, text=True, capture_output=True, timeout=10, check=True,
        ).stdout.strip()
        tool_root = Path(common).resolve(strict=True).parent / "frontend"
        for filename in ("package.json", "yarn.lock", "package-lock.json", "pnpm-lock.yaml"):
            candidate_file, installed_file = frontend / filename, tool_root / filename
            if filename == "package.json" or candidate_file.exists() or installed_file.exists():
                assert candidate_file.read_bytes() == installed_file.read_bytes(), (
                    f"Las dependencias de la revisión no coinciden en {filename}"
                )
        assert (tool_root / parser_package).is_file(), "Falta @babel/parser en el frontend canónico"
    script = r"""
const fs = require("fs");
const parser = require("@babel/parser");
const options = {sourceType: "module", plugins: ["jsx"], errorRecovery: false};
const cases = JSON.parse(fs.readFileSync(0, "utf8"));
const results = cases.map(source => {
  try {
    parser.parse(source, options);
    return {ok: true};
  } catch (err) {
    if (err.code !== "BABEL_PARSER_SYNTAX_ERROR" || !err.loc) throw err;
    return {ok: false, line: err.loc.line, column: err.loc.column,
            reason: err.reasonCode || "syntax"};
  }
});
process.stdout.write(JSON.stringify(results));
"""
    good = "const Example = () => <div><p>{label}</p></div>;"
    orphan = "const Example = () => <div><p>{label}</p></td></div>;"
    candidate = page.read_text(encoding="utf-8")
    assert candidate.strip(), "Usuarios.js está vacío"
    result = subprocess.run(
        [node, "-e", script],
        cwd=tool_root,
        input=json.dumps([good, orphan, candidate]),
        text=True,
        capture_output=True,
        timeout=45,
        check=False,
    )
    assert result.returncode == 0, (
        "Falló el analizador Babel del frontend canónico"
    )
    valid, invalid, actual = json.loads(result.stdout)
    assert valid["ok"] and not invalid["ok"], "El control JSX no detecta una celda huérfana"
    assert actual["ok"], f"Usuarios.js contiene JSX inválido en {actual}"




def test_usuarios_three_deactivations_and_permission_reentry():
    """Exercise candidate callbacks with isolated promises, no browser or live API."""
    import shutil
    import subprocess

    src = _usuarios_source()
    assert 'data-testid="usuarios-access-loading"' in src
    assert 'data-testid="usuarios-access-error"' in src
    assert 'onClick={retryAccess}' in src
    assert 'accessError || !visibleTab' in src
    assert '<Tabs value={visibleTab}' in src
    start = src.index("  const handleToggleActivo = useCallback(")
    toggle = src[start:src.index("  }, [togglingUserId,", start)] + "  });"
    pos = src.index("const loadEffectivePermissions =")
    effect = src[src.rindex("  useEffect(() => {", 0, pos):src.index("  }, [accessAttempt]);", pos)] + "  });"
    selection = src[src.index("  const allowedTabs ="):src.index("  useEffect(", src.index("  const allowedTabs ="))]
    runner = r"""
const assert = require('node:assert/strict');
const useCallback = f => f;
let cleanup, pending, busy, permissions, error, patches = [], togglingUserId = null;
const useEffect = f => { cleanup = f(); };
const setEffectivePermissionsLoading = v => { busy = v; };
const setEffectivePermissions = v => { permissions = v; };
const setAccessError = v => { error = v; };
const setTogglingUserId = v => { togglingUserId = v; };
let users = [1,2,3,4].map(id => ({id,active:true}));
const setUsers = update => { users = update(users); };
const toast = { success() {} };
const api = {
  patch: async url => { patches.push(url); return {data:{active:false}}; },
  get: url => { assert.equal(url, '/auth/me/effective-permissions'); return pending; }
};
function mount() {
__EFFECT__
}
__TOGGLE__
function current(activeTab, allowed) {
  const TAB_PERMISSIONS = {usuarios:1,roles:1,permisosCatalogos:1};
  const canViewTab = key => allowed.includes(key);
__SELECTION__
  return visibleTab;
}
(async () => {
  for (const user of users.slice(1)) await handleToggleActivo(user);
  assert.deepEqual(users.map(u => u.active), [true,false,false,false]);
  assert.deepEqual(patches, [2,3,4].map(id => '/admin-sql/users/'+id+'/toggle-activo'));
  for (const [status, reason] of [[503,'unavailable'],[401,'session'],[403,'denied']]) {
    pending = Promise.reject({response:{status}});
    mount();
    await new Promise(setImmediate);
    assert.equal(error, reason);
    assert.equal(permissions, null);
    assert.equal(busy, false);
    cleanup();
  }
  pending = Promise.resolve({data:{}});
  mount(); await new Promise(setImmediate);
  assert.equal(error, 'invalid'); cleanup();
  let finish;
  pending = new Promise(resolve => { finish = resolve; });
  mount(); assert.equal(busy,true); cleanup();
  const valid = {roles:[],permissions_flat:['SISTEMA_ROLES_VER']};
  pending = Promise.resolve({data:valid});
  mount(); await new Promise(setImmediate);
  finish({data:{roles:[],permissions_flat:[]}});
  await new Promise(setImmediate);
  assert.equal(permissions, valid);
  assert.equal(error, null);
  assert.equal(current('usuarios',['roles']), 'roles');
  assert.equal(current('usuarios',['permisosCatalogos']), 'permisos-catalogos');
  assert.equal(current('usuarios',[]), undefined);
  assert.equal(patches.length,3);
  cleanup();
})().catch(e => { console.error(e); process.exitCode = 1; });
"""
    node = shutil.which("node")
    assert node
    script = runner.replace("__EFFECT__", effect).replace("__TOGGLE__", toggle).replace("__SELECTION__", selection)
    subprocess.run([node, "-e", script], timeout=20, check=True, capture_output=True, text=True)


def test_usuarios_role_permission_tree_batch_and_diff():
    src = _usuarios_source()
    for required in ('rbac-permission-tree', 'modulo_padre_id', 'Conceder rama',
                     'Quitar rama', 'Parcial', 'rbac-permission-diff',
                     'setRoleFormData(previous =>'):
        assert required in src


def test_usuarios_js_handles_http_errors_and_traceability_on_save():
    src = _usuarios_source()
    assert "formatPermissionsSaveError" in src
    assert "status === 401" in src
    assert "status === 403" in src
    assert "status === 404" in src
    assert "status === 400 || status === 422" in src
    assert "status >= 500" in src
    assert "selectedUser.public_uuid || selectedUser.PublicUUID || selectedUser.id" in src
    assert "permissions-user-traceability" in src
    assert "UsuarioID:" in src and "PublicUUID:" in src
    assert "permissions-save-confirmation" in src
    assert "confirm-save-permissions-button" in src


def test_usuarios_js_distinguishes_catalog_states_and_allows_retry():
    src = _usuarios_source()
    for state in ("'loading'", "'empty'", "'unauthorized'", "'error'", "'loaded'"):
        assert state in src, f"Falta estado explícito {state} en Usuarios.js"
    assert "retryFailedCatalogs" in src
    assert "retry-all-catalogs-button" in src
    assert "retry-sucursales-" in src
    assert "retry-almacenes-" in src
    assert "sucursales-unauthorized-" in src
    assert "sucursales-error-" in src
    assert "sucursales-empty-" in src
    assert "almacenes-unauthorized-" in src
    assert "almacenes-error-" in src
    assert "almacenes-empty-" in src
    # Fail-closed guard: no guardar con catálogos sin verificar o con error
    assert "getUnverifiedSelectedCatalogs" in src
    assert "Guardado bloqueado (fail-closed)" in src


def test_usuarios_js_removes_fail_open_empty_means_all_labels_and_separates_warehouses():
    src = _usuarios_source()
    assert "Sucursales (vacío = todas)" not in src
    assert "Departamentos (vacío = todos)" not in src
    # Separación explícita entre almacenes físicos (/almacenes) y departamentos (/departamentos)
    assert "/servers/${serverId}/almacenes" in src
    assert "/servers/${serverId}/departamentos" in src
    assert "/admin-sql/users/scope-catalog" in src
    assert "inventarios-scope-notice" in src
    assert "no genera movimientos de inventario ni altera existencias" in src


def test_usuarios_js_supports_four_independent_views_and_bulk_selection():
    src = _usuarios_source()
    for label in (
        "Ver por Grupo",
        "Ver por Corporativo",
        "Ver por Empresa",
        "Ver por Servidor",
    ):
        assert label in src, f"Falta vista independiente: {label}"
    for testid in (
        "permissions-view-${id}",
        "permissions-bulk-toolbar",
        "bulk-select-all",
        "bulk-deselect-all",
        "bulk-select-servers",
        "bulk-select-sucursales",
        "bulk-select-almacenes",
        "permissions-counts-bar",
    ):
        assert testid in src, f"Falta control {testid}"
    assert "isServerEligibleForBulk" in src
    assert "bulkSetScopeForServers" in src
    # Grupo y Corporativo son entidades independientes y no se fabrican jerarquías
    assert "Sin grupo canónico asignado" in src
    assert "Sin corporativo canónico asignado" in src


# ============================================================================
# 2. CONTRATOS BACKEND AISLADOS: update_user_permissions (SIN BD LIVE)
# ============================================================================


class _FakeSQLCursor:
    def __init__(self, *, user_row=(12,), active_servers=None, fail_on_substring: str | None = None):
        self.user_row = user_row
        self.active_servers = {str(s).lower() for s in (active_servers or [])}
        self.fail_on_substring = fail_on_substring
        self.executed: list[tuple[str, Any]] = []
        self._next_fetchone: Any = None

    def execute(self, sql: str, params: Any = None):
        import pymssql

        self.executed.append((sql, params))
        if self.fail_on_substring and self.fail_on_substring in sql:
            raise pymssql.DatabaseError("Simulated SQL failure")
        upper = " ".join(sql.upper().split())
        if "FROM USUARIO_CATALOGO" in upper:
            self._next_fetchone = self.user_row
        elif "FROM SERVIDORES_CONEXIONES" in upper:
            sid = str(params[0]).lower() if params else ""
            self._next_fetchone = (sid,) if sid in self.active_servers else None
        else:
            self._next_fetchone = None

    def fetchone(self):
        return self._next_fetchone


class _FakeSQLConnection:
    def __init__(self, cursor: _FakeSQLCursor):
        self._cursor = cursor
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def cursor(self):
        return self._cursor

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


@pytest.mark.asyncio
async def test_update_user_permissions_valid_save_commits_servers_sucursales_and_warehouses(monkeypatch):
    from modules.auth import service as auth_service

    srv_id = "6d053c22-523e-48c0-b72b-96081e2d781b"
    cursor = _FakeSQLCursor(user_row=(12,), active_servers=[srv_id])
    conn = _FakeSQLConnection(cursor)

    monkeypatch.setattr(auth_service, "verificar_permiso_rbac", AsyncMock(return_value=True))
    monkeypatch.setattr(auth_service.repo, "find_user_by_id", AsyncMock(return_value={"id": "uuid-12", "role": "Usuario", "email": "op@edarsa.com.mx"}))
    monkeypatch.setattr(auth_service.repo, "get_db", lambda: None)
    monkeypatch.setattr(auth_service, "_can_manage_user", lambda actor, target: True)
    monkeypatch.setattr(auth_service, "verificar_usuario_en_alcance", AsyncMock(return_value={"permitido": True, "razon": "SUPERADMIN"}))
    monkeypatch.setattr(auth_service, "get_edarsahub_pymssql_connection", lambda **kwargs: conn)

    result = await auth_service.update_user_permissions(
        "1e18a085-4092-40d8-aefa-bbafd1cdb939",
        {
            "allowed_servers": [srv_id],
            "allowed_sucursales": {srv_id: ["0021", "0023"]},
            "allowed_warehouses": {srv_id: ["01", "04"]},
        },
        {"email": "ricardo@edarsa.com.mx", "role": "SuperAdministrador"},
    )

    assert result["message"] == "Alcance operativo actualizado"
    assert conn.committed is True
    assert conn.rolled_back is False
    assert conn.closed is True

    inserts_srv = [q for q, _ in cursor.executed if "INSERT INTO Usuario_ServidoresAsignacion" in q]
    inserts_suc = [q for q, _ in cursor.executed if "INSERT INTO Usuario_SucursalesAsignacion" in q]
    inserts_wh = [q for q, _ in cursor.executed if "INSERT INTO Usuario_AlmacenesAsignacion" in q]
    assert len(inserts_srv) == 1
    assert len(inserts_suc) == 2
    assert len(inserts_wh) == 2


@pytest.mark.asyncio
async def test_update_user_permissions_blocks_privilege_escalation_keys_400():
    from modules.auth import service as auth_service

    with pytest.raises(HTTPException) as exc:
        await auth_service.update_user_permissions(
            "12",
            {"allowed_servers": [], "role": "SuperAdministrador", "permisos": ["*"]},
            {"email": "admin@edarsa.com.mx", "role": "Administrador"},
        )
    assert exc.value.status_code == 400
    assert "blocked_keys" in exc.value.detail
    assert "role" in exc.value.detail["blocked_keys"]
    assert "permisos" in exc.value.detail["blocked_keys"]


@pytest.mark.asyncio
async def test_update_user_permissions_rejects_unknown_keys_and_invalid_types_400():
    from modules.auth import service as auth_service

    with pytest.raises(HTTPException) as exc_unknown:
        await auth_service.update_user_permissions(
            "12",
            {"allowed_servers": [], "campo_inventado": True},
            {"email": "admin@edarsa.com.mx", "role": "Administrador"},
        )
    assert exc_unknown.value.status_code == 400

    with pytest.raises(HTTPException) as exc_type:
        await auth_service.update_user_permissions(
            "12",
            {"allowed_servers": "not-a-list"},
            {"email": "admin@edarsa.com.mx", "role": "Administrador"},
        )
    assert exc_type.value.status_code == 400


@pytest.mark.asyncio
async def test_update_user_permissions_denies_unauthorized_and_hierarchy_and_scope_403(monkeypatch):
    from modules.auth import service as auth_service

    # 1) Sin permiso RBAC y rol bajo
    monkeypatch.setattr(auth_service, "verificar_permiso_rbac", AsyncMock(return_value=False))
    with pytest.raises(HTTPException) as exc_no_perm:
        await auth_service.update_user_permissions(
            "12",
            {"allowed_servers": []},
            {"email": "user@edarsa.com.mx", "role": "Usuario"},
        )
    assert exc_no_perm.value.status_code == 403

    # 2) Jerarquía: no-SuperAdmin intentando modificar SuperAdmin
    monkeypatch.setattr(auth_service, "verificar_permiso_rbac", AsyncMock(return_value=True))
    monkeypatch.setattr(auth_service.repo, "find_user_by_id", AsyncMock(return_value={"id": "sa-1", "role": "SuperAdministrador"}))
    monkeypatch.setattr(auth_service, "_can_manage_user", lambda actor, target: False)
    with pytest.raises(HTTPException) as exc_hier:
        await auth_service.update_user_permissions(
            "sa-1",
            {"allowed_servers": []},
            {"email": "admin@edarsa.com.mx", "role": "Administrador"},
        )
    assert exc_hier.value.status_code == 403

    # 3) Fuera de alcance organizacional
    monkeypatch.setattr(auth_service, "_can_manage_user", lambda actor, target: True)
    monkeypatch.setattr(auth_service.repo, "get_db", lambda: None)
    monkeypatch.setattr(
        auth_service,
        "verificar_usuario_en_alcance",
        AsyncMock(return_value={"permitido": False, "razon": "FUERA_DE_ALCANCE"}),
    )
    with pytest.raises(HTTPException) as exc_scope:
        await auth_service.update_user_permissions(
            "12",
            {"allowed_servers": []},
            {"email": "admin@edarsa.com.mx", "role": "Administrador"},
        )
    assert exc_scope.value.status_code == 403


@pytest.mark.asyncio
async def test_update_user_permissions_returns_404_when_user_missing_or_inactive(monkeypatch):
    from modules.auth import service as auth_service

    monkeypatch.setattr(auth_service, "verificar_permiso_rbac", AsyncMock(return_value=True))
    monkeypatch.setattr(auth_service.repo, "find_user_by_id", AsyncMock(return_value=None))
    with pytest.raises(HTTPException) as exc_repo:
        await auth_service.update_user_permissions(
            "99999",
            {"allowed_servers": []},
            {"email": "ricardo@edarsa.com.mx", "role": "SuperAdministrador"},
        )
    assert exc_repo.value.status_code == 404

    # Existe en repo pero inactivo en SQL Usuario_Catalogo
    cursor = _FakeSQLCursor(user_row=None)
    conn = _FakeSQLConnection(cursor)
    monkeypatch.setattr(auth_service.repo, "find_user_by_id", AsyncMock(return_value={"id": "99", "role": "Usuario"}))
    monkeypatch.setattr(auth_service.repo, "get_db", lambda: None)
    monkeypatch.setattr(auth_service, "_can_manage_user", lambda actor, target: True)
    monkeypatch.setattr(auth_service, "verificar_usuario_en_alcance", AsyncMock(return_value={"permitido": True, "razon": "SUPERADMIN"}))
    monkeypatch.setattr(auth_service, "get_edarsahub_pymssql_connection", lambda **kwargs: conn)

    with pytest.raises(HTTPException) as exc_sql:
        await auth_service.update_user_permissions(
            "99",
            {"allowed_servers": []},
            {"email": "ricardo@edarsa.com.mx", "role": "SuperAdministrador"},
        )
    assert exc_sql.value.status_code == 404
    assert conn.rolled_back is True
    assert conn.committed is False
    assert conn.closed is True


@pytest.mark.asyncio
async def test_update_user_permissions_empty_sucursales_warehouses_and_sql_rollback(monkeypatch):
    from modules.auth import service as auth_service

    srv_id = "6d053c22-523e-48c0-b72b-96081e2d781b"

    # Caso 1: sucursales y almacenes vacíos -> desactiva anteriores y hace commit limpio
    cursor_empty = _FakeSQLCursor(user_row=(12,), active_servers=[srv_id])
    conn_empty = _FakeSQLConnection(cursor_empty)
    monkeypatch.setattr(auth_service, "verificar_permiso_rbac", AsyncMock(return_value=True))
    monkeypatch.setattr(auth_service.repo, "find_user_by_id", AsyncMock(return_value={"id": "12", "role": "Usuario"}))
    monkeypatch.setattr(auth_service.repo, "get_db", lambda: None)
    monkeypatch.setattr(auth_service, "_can_manage_user", lambda actor, target: True)
    monkeypatch.setattr(auth_service, "verificar_usuario_en_alcance", AsyncMock(return_value={"permitido": True, "razon": "SUPERADMIN"}))
    monkeypatch.setattr(auth_service, "get_edarsahub_pymssql_connection", lambda **kwargs: conn_empty)

    res = await auth_service.update_user_permissions(
        "12",
        {"allowed_servers": [srv_id], "allowed_sucursales": {}, "allowed_warehouses": {}},
        {"email": "ricardo@edarsa.com.mx", "role": "SuperAdministrador"},
    )
    assert res["message"] == "Alcance operativo actualizado"
    assert conn_empty.committed is True
    assert not any("INSERT INTO Usuario_SucursalesAsignacion" in q for q, _ in cursor_empty.executed)
    assert not any("INSERT INTO Usuario_AlmacenesAsignacion" in q for q, _ in cursor_empty.executed)

    # Caso 2: fallo SQL durante escritura -> rollback atómico y HTTP 500
    cursor_fail = _FakeSQLCursor(
        user_row=(12,),
        active_servers=[srv_id],
        fail_on_substring="INSERT INTO Usuario_AlmacenesAsignacion",
    )
    conn_fail = _FakeSQLConnection(cursor_fail)
    monkeypatch.setattr(auth_service, "get_edarsahub_pymssql_connection", lambda **kwargs: conn_fail)

    with pytest.raises(HTTPException) as exc_500:
        await auth_service.update_user_permissions(
            "12",
            {"allowed_servers": [srv_id], "allowed_sucursales": {srv_id: ["0021"]}, "allowed_warehouses": {srv_id: ["01"]}},
            {"email": "ricardo@edarsa.com.mx", "role": "SuperAdministrador"},
        )
    assert exc_500.value.status_code == 500
    assert conn_fail.rolled_back is True
    assert conn_fail.committed is False
    assert conn_fail.closed is True


# ============================================================================
# 3. CONTRATOS FRENTE 2 + FRENTE 3 FRONTEND (FORMULARIO INTEGRADO Y RENDIMIENTO)
# ============================================================================


def test_usuarios_js_integrated_create_reactivate_modal_and_g1_readiness_handling():
    src = _usuarios_source()
    assert "user-integrated-dialog" in src
    assert "user-activation-readiness-banner" in src
    assert "USER_ACTIVATION_REQUIREMENTS_NOT_MET" in src
    assert "nested-create-role-button" in src
    assert "nested-companies-section" in src
    assert "nested-configure-scope-button" in src
    assert "submit-user-draft-button" in src
    assert "submit-user-activate-button" in src
    assert "/admin-sql/users/${editUserId}/empresas" in src


def test_usuarios_js_removes_dead_proveedores_mount_and_lazy_loads_secondary_tabs():
    src = _usuarios_source()
    mount_idx = src.index("// Frente 3 Rendimiento:")
    mount_block = src[mount_idx : mount_idx + 450]
    assert "loadProveedores()" not in mount_block
    assert "loadModulos()" not in mount_block
    assert "loadUsuariosCatalogos()" not in mount_block
    assert "handleTabChange" in src
    assert "onValueChange={handleTabChange}" in src
    assert "togglingUserId" in src
