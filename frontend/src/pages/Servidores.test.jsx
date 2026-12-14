/**
 * Suite hermética de pruebas unitarias y de UI para Conexiones Universales de Servidores (M4).
 *
 * TIPO DE PRUEBA: HERMETIC_SIMULATED_UI (100% simulado en memoria; CERO escrituras SQL,
 * CERO llamadas a SQL compartido, CERO conexiones externas LIVE).
 * Las pruebas reales SQL E2E dependen del entorno SQL DEV aislado (bloqueo externo).
 */

import React, { act } from 'react';
import { createRoot } from 'react-dom/client';

globalThis.IS_REACT_ACT_ENVIRONMENT = true;
jest.setTimeout(15000);

import {
  resolveServidoresPermissions,
  classifyServidoresPermissionsError,
  isCoreProtectedConnection,
  redactSecretPatterns,
  formatSafeLogSummary,
  formatSafeConnectionError,
  getConnectionHealthBucket,
  summarizeConnectionsHealth,
  buildCatalogFilterOptions,
  matchesConnectionFilters,
  validateSqlServerForm,
  validateApiConnectionForm,
  mergeSystemTypeOptions,
} from './servidoresUtils';

jest.mock('@/lib/utils', () => ({ cn: (...args) => args.filter(Boolean).join(' ') }), { virtual: true });
jest.mock('@/lib/formatSucursal', () => ({ formatNombreSucursal: (name) => name || '' }), { virtual: true });

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPut = jest.fn();
const mockDelete = jest.fn();

jest.mock('@/lib/api', () => ({
  __esModule: true,
  default: {
    get: (...args) => mockGet(...args),
    post: (...args) => mockPost(...args),
    put: (...args) => mockPut(...args),
    delete: (...args) => mockDelete(...args),
  },
}), { virtual: true });

jest.mock('@/components/ui/button', () => ({
  Button: ({ children, ...props }) => <button {...props}>{children}</button>,
}), { virtual: true });

jest.mock('@/components/ui/card', () => ({
  Card: ({ children, ...props }) => <div {...props}>{children}</div>,
  CardHeader: ({ children, ...props }) => <div {...props}>{children}</div>,
  CardTitle: ({ children, ...props }) => <h3 {...props}>{children}</h3>,
  CardContent: ({ children, ...props }) => <div {...props}>{children}</div>,
}), { virtual: true });

jest.mock('@/components/ui/input', () => ({
  Input: (props) => <input {...props} />,
}), { virtual: true });

jest.mock('@/components/ui/label', () => ({
  Label: ({ children, ...props }) => <label {...props}>{children}</label>,
}), { virtual: true });

jest.mock('@/components/ui/textarea', () => ({
  Textarea: (props) => <textarea {...props} />,
}), { virtual: true });

jest.mock('@/components/ui/badge', () => ({
  Badge: ({ children, ...props }) => <span {...props}>{children}</span>,
}), { virtual: true });

jest.mock('@/components/ui/checkbox', () => ({
  Checkbox: ({ checked, onCheckedChange, ...props }) => (
    <input
      type="checkbox"
      checked={Boolean(checked)}
      onChange={(e) => onCheckedChange && onCheckedChange(e.target.checked)}
      {...props}
    />
  ),
}), { virtual: true });

jest.mock('@/components/ui/switch', () => ({
  Switch: ({ checked, onCheckedChange, ...props }) => (
    <button
      type="button"
      role="switch"
      aria-checked={Boolean(checked)}
      onClick={() => onCheckedChange && onCheckedChange(!checked)}
      {...props}
    />
  ),
}), { virtual: true });

jest.mock('@/components/ui/select', () => {
  const ReactLocal = require('react');
  const SelectContext = ReactLocal.createContext({ value: '', onValueChange: () => {}, disabled: false });
  return {
    Select: ({ value, onValueChange, disabled, children }) => (
      <SelectContext.Provider value={{ value, onValueChange, disabled: Boolean(disabled) }}>
        <div data-select-value={value || ''} data-select-disabled={String(Boolean(disabled))}>
          {children}
        </div>
      </SelectContext.Provider>
    ),
    SelectTrigger: ({ children, ...props }) => {
      const ctx = ReactLocal.useContext(SelectContext);
      return (
        <div data-disabled={String(ctx.disabled)} aria-disabled={ctx.disabled} {...props}>
          {children}
        </div>
      );
    },
    SelectValue: ({ placeholder }) => {
      const ctx = ReactLocal.useContext(SelectContext);
      return <span>{ctx.value || placeholder || ''}</span>;
    },
    SelectContent: ({ children }) => <div>{children}</div>,
    SelectItem: ({ value, children }) => {
      const ctx = ReactLocal.useContext(SelectContext);
      return (
        <button
          type="button"
          disabled={ctx.disabled}
          data-select-item={value}
          onClick={() => !ctx.disabled && ctx.onValueChange && ctx.onValueChange(value)}
        >
          {children}
        </button>
      );
    },
  };
}, { virtual: true });

jest.mock('@/components/ui/tabs', () => {
  const ReactLocal = require('react');
  const TabsContext = ReactLocal.createContext({ value: '', onValueChange: () => {} });
  return {
    Tabs: ({ value, defaultValue, onValueChange, children }) => {
      const [internal, setInternal] = ReactLocal.useState(defaultValue || '');
      const current = value !== undefined ? value : internal;
      const handleChange = (v) => {
        setInternal(v);
        if (onValueChange) onValueChange(v);
      };
      return (
        <TabsContext.Provider value={{ value: current, onValueChange: handleChange }}>
          <div>{children}</div>
        </TabsContext.Provider>
      );
    },
    TabsList: ({ children, ...props }) => <div role="tablist" {...props}>{children}</div>,
    TabsTrigger: ({ value, children, ...props }) => {
      const ctx = ReactLocal.useContext(TabsContext);
      const tabRole = 'tab';
      return (
        <button
          type="button"
          role={tabRole}
          aria-selected={ctx.value === value}
          onClick={() => ctx.onValueChange(value)}
          {...props}
        >
          {children}
        </button>
      );
    },
    TabsContent: ({ value, children }) => {
      const ctx = ReactLocal.useContext(TabsContext);
      return ctx.value === value ? <div role="tabpanel">{children}</div> : null;
    },
  };
}, { virtual: true });

jest.mock('@/components/ui/dialog', () => ({
  Dialog: ({ open, children }) => (open ? <div>{children}</div> : null),
  DialogContent: ({ children, hideCloseButton, overlayClassName, draggable, ...props }) => (
    <div role="dialog" {...props}>{children}</div>
  ),
  DialogHeader: ({ children }) => <div>{children}</div>,
  DialogTitle: ({ children }) => <h2>{children}</h2>,
  DialogDescription: ({ children }) => <p>{children}</p>,
  DialogFooter: ({ children }) => <div>{children}</div>,
}), { virtual: true });

jest.mock('@/components/ui/alert-dialog', () => ({
  AlertDialog: ({ open, children }) => (open ? <div>{children}</div> : null),
  AlertDialogContent: ({ children, ...props }) => <div role="alertdialog" {...props}>{children}</div>,
  AlertDialogHeader: ({ children }) => <div>{children}</div>,
  AlertDialogTitle: ({ children }) => <h2>{children}</h2>,
  AlertDialogDescription: ({ children }) => <p>{children}</p>,
  AlertDialogFooter: ({ children }) => <div>{children}</div>,
  AlertDialogCancel: ({ children, ...props }) => <button type="button" {...props}>{children}</button>,
  AlertDialogAction: ({ children, ...props }) => <button type="button" {...props}>{children}</button>,
}), { virtual: true });

jest.mock('@/components/servidores/ServidoresFilterBar', () => {
  const RealFilterBar = require('../components/servidores/ServidoresFilterBar').default;
  return { __esModule: true, default: RealFilterBar };
}, { virtual: true });

const mockToast = {
  success: jest.fn(),
  error: jest.fn(),
  warning: jest.fn(),
  info: jest.fn(),
};
jest.mock('sonner', () => ({
  toast: {
    success: (...args) => mockToast.success(...args),
    error: (...args) => mockToast.error(...args),
    warning: (...args) => mockToast.warning(...args),
    info: (...args) => mockToast.info(...args),
  },
}));

jest.mock('@/components/RdpImportPreview', () => () => <div data-testid="mock-rdp-preview">RDP Preview</div>, { virtual: true });
jest.mock('@/components/QueryConfigWizard', () => ({ open }) => (open ? <div data-testid="mock-query-wizard" /> : null), { virtual: true });
jest.mock('@/components/UniversalQueryTester', () => ({ open }) => (open ? <div data-testid="mock-uqt" /> : null), { virtual: true });
jest.mock('@/components/navigation/EnterpriseTabLabel', () => ({ children }) => <span>{children}</span>, { virtual: true });
jest.mock('@/services/unidadesNegocioService', () => ({
  fetchUnidadesNegocio: jest.fn().mockResolvedValue([]),
}), { virtual: true });

import Servidores from './Servidores';

const SAMPLE_ESTRUCTURA = {
  empresas: [
    {
      id: 1,
      codigo: 'EMP_ORIGEN',
      nombre: 'Grupo Origen',
      unidades_negocio: [
        {
          id: 'u-origen',
          codigo: 'ORIGEN',
          nombre: 'Origen Restaurante',
          sucursales: [
            { id: 101, codigo: '0023', nombre: 'Sucursal Origen Centro', empresa_id: 1 },
          ],
        },
      ],
      sucursales: [
        { id: 101, codigo: '0023', nombre: 'Sucursal Origen Centro', empresa_id: 1, unidad_negocio_pk: 'u-origen' },
      ],
    },
    {
      id: 2,
      codigo: 'EMP_ESTELAR',
      nombre: 'Grupo Estelar',
      unidades_negocio: [
        {
          id: 'u-estelar',
          codigo: 'ESTELAR',
          nombre: 'La Estelar',
          sucursales: [
            { id: 201, codigo: '0050', nombre: 'Sucursal Estelar Norte', empresa_id: 2 },
          ],
        },
      ],
      sucursales: [
        { id: 201, codigo: '0050', nombre: 'Sucursal Estelar Norte', empresa_id: 2, unidad_negocio_pk: 'u-estelar' },
      ],
    },
  ],
};

const SAMPLE_CONNECTIONS = [
  {
    id: 'srv-sql-1',
    name: 'SQL ORIGEN',
    connection_type: 'DATA_SOURCE',
    system_type: 'MPRO',
    active: true,
    visible_en_operaciones: true,
    editable: true,
    deletable: true,
    host: '10.0.0.10',
    port: 1433,
    database_name: 'DB_ORIGEN',
    username: 'svc_origen',
    scope: {
      empresa_id: 1,
      empresa_ids: [1],
      unidad_negocio_ids: ['u-origen'],
      unidades_negocio: [{ id: 'u-origen', codigo: 'ORIGEN', nombre: 'Origen Restaurante' }],
      sucursales: [{ id: 101, codigo: '0023', nombre: 'Sucursal Origen Centro', empresa_id: 1 }],
    },
    health: {
      status: 'UNKNOWN',
      has_evidence: false,
      source: 'dbo.Servidores_ConexionEstado',
    },
    homologation: {
      status: 'CERTIFIED',
      certification_source: 'REUSED',
      profile_code: 'MPRO_V1',
    },
  },
  {
    id: 'srv-core-1',
    name: 'EDARSAHUB CORE',
    connection_type: 'CORE',
    system_type: 'SQLSERVER',
    active: true,
    visible_en_operaciones: false,
    editable: false,
    deletable: false,
    host: 'core.edarsa.internal',
    port: 1433,
    database_name: 'EDARSAHUB',
    username: 'core_svc',
    scope: {
      empresa_id: null,
      empresa_ids: [],
      unidad_negocio_ids: [],
      unidades_negocio: [],
      sucursales: [],
    },
    health: {
      status: 'CONNECTED',
      has_evidence: true,
      last_test_utc: '2026-12-10T12:00:00Z',
      last_success_utc: '2026-12-10T12:00:00Z',
      latency_ms: 42,
      source: 'dbo.Servidores_ConexionEstado',
    },
    homologation: {
      status: 'NOT_APPLICABLE',
    },
  },
  {
    id: 'api-local-1',
    name: 'API ESTELAR LOCAL',
    connection_type: 'API_LOCAL',
    system_type: 'SOFTRESTAURANT',
    active: true,
    visible_en_operaciones: false,
    editable: true,
    deletable: true,
    api_url: 'https://estelar.local/query',
    scope: {
      empresa_id: 2,
      empresa_ids: [2],
      unidad_negocio_ids: ['u-estelar'],
      unidades_negocio: [{ id: 'u-estelar', codigo: 'ESTELAR', nombre: 'La Estelar' }],
      sucursales: [{ id: 201, codigo: '0050', nombre: 'Sucursal Estelar Norte', empresa_id: 2 }],
    },
    health: {
      status: 'ERROR',
      has_evidence: true,
      last_test_utc: '2026-12-10T11:30:00Z',
      last_error_code: 'TIMEOUT',
      last_error_message: 'Timeout con api_key=SECRET_KEY_999 al conectar',
      source: 'dbo.Servidores_ConexionEstado',
    },
    homologation: {
      status: 'PENDING',
    },
  },
];

function setupHermeticApi({
  permissionsPayload = { permissions_flat: ['SERVIDORES_VER'], roles: [{ codigo: 'OPERADOR', nivel_jerarquia: 20 }] },
  connections = SAMPLE_CONNECTIONS,
  connectionsError = null,
  auditLogError = null,
  auditLogRows = [],
  sistemasActivos = [
    { SistemaID: 1, Codigo: 'MPRO', Descripcion: 'ManagementPro' },
    { SistemaID: 2, Codigo: 'SOFTRESTAURANT', Descripcion: 'SoftRestaurant' },
  ],
  sistemasPermisos = { puede_crear: true, puede_solicitar: true, mostrar_nuevo: true },
} = {}) {
  mockGet.mockImplementation((url) => {
    if (url === '/auth/me/effective-permissions') {
      return Promise.resolve({ data: permissionsPayload });
    }
    if (url === '/integrations-center/connections') {
      if (connectionsError) return Promise.reject(connectionsError);
      return Promise.resolve({ data: { status: 'SUCCESS', data: connections } });
    }
    if (url === '/servers') {
      if (connectionsError) return Promise.reject(connectionsError);
      return Promise.resolve({ data: [] });
    }
    if (url === '/api-connections') {
      if (connectionsError) return Promise.reject(connectionsError);
      return Promise.resolve({ data: { success: true, data: [] } });
    }
    if (url === '/sistema/estructura-organizacional') {
      return Promise.resolve({ data: SAMPLE_ESTRUCTURA });
    }
    if (url === '/catalogos/sistemas/activos') {
      return Promise.resolve({
        data: {
          success: true,
          data: sistemasActivos,
          permisos: sistemasPermisos,
        },
      });
    }
    if (url === '/catalogos/sistemas-capacidades') {
      return Promise.resolve({
        data: {
          success: true,
          data: [
            { codigo_sistema: 'MPRO', nombre_sistema: 'ManagementPro' },
            { codigo_sistema: 'SOFTRESTAURANT', nombre_sistema: 'SoftRestaurant' },
          ],
        },
      });
    }
    if (url === '/vtiger/connections') {
      return Promise.resolve({ data: { connections: [] } });
    }
    if (url === '/admin/core-connections/audit-log') {
      if (auditLogError) return Promise.reject(auditLogError);
      return Promise.resolve({ data: { status: 'SUCCESS', data: auditLogRows } });
    }
    if (url.endsWith('/ping')) {
      return Promise.resolve({
        data: { status: 'connected', server_name: 'SQL ORIGEN', response_time_ms: 35, message: 'OK' },
      });
    }
    return Promise.resolve({ data: {} });
  });

  mockPost.mockImplementation((url) => {
    if (url.includes('/admin/core-connections/') && url.endsWith('/test')) {
      return Promise.resolve({ data: { status: 'SUCCESS', duration_ms: 19 } });
    }
    return Promise.resolve({ data: { success: true } });
  });

  mockPut.mockResolvedValue({ data: { success: true, message: 'Actualizado' } });
  mockDelete.mockResolvedValue({ data: { success: true } });
}

async function flushPromises() {
  for (let i = 0; i < 3; i += 1) {
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

describe('HERMETIC_SIMULATED_UNIT — servidoresUtils (sin SQL)', () => {
  test('resuelve permisos fail-closed mientras carga o sin datos', () => {
    const loadingPerms = resolveServidoresPermissions({ permissions_flat: ['SERVIDORES_VER'] }, true);
    expect(loadingPerms.canView).toBe(false);
    expect(loadingPerms.canCreate).toBe(false);
    expect(loadingPerms.canEdit).toBe(false);
    expect(loadingPerms.canDelete).toBe(false);
    expect(loadingPerms.canExecute).toBe(false);

    const emptyPerms = resolveServidoresPermissions(null, false);
    expect(emptyPerms.canView).toBe(false);

    // Coherencia estricta con backend: sin SERVIDORES_VER (ni SUPERADMIN), canView falla cerrado
    const withoutView = resolveServidoresPermissions({ permissions_flat: ['SERVIDORES_CREAR'], roles: [] }, false);
    expect(withoutView.canView).toBe(false);
    expect(withoutView.canCreate).toBe(true);
  });

  test('diferencia permisos finos de lectura, creación, edición, eliminación, ejecución y SUPERADMIN', () => {
    const readOnly = resolveServidoresPermissions({ permissions_flat: ['SERVIDORES_VER'], roles: [] }, false);
    expect(readOnly.canView).toBe(true);
    expect(readOnly.isReadOnly).toBe(true);
    expect(readOnly.canCreate).toBe(false);
    expect(readOnly.canEdit).toBe(false);
    expect(readOnly.canDelete).toBe(false);
    expect(readOnly.canExecute).toBe(false);

    const creator = resolveServidoresPermissions({ permissions_flat: ['SERVIDORES_VER', 'SERVIDORES_CREAR'], roles: [] }, false);
    expect(creator.canCreate).toBe(true);
    expect(creator.canEdit).toBe(false);
    expect(creator.canDelete).toBe(false);
    expect(creator.canExecute).toBe(false);

    const executor = resolveServidoresPermissions({ permissions_flat: ['SERVIDORES_VER', 'SERVIDORES_EJECUTAR'], roles: [] }, false);
    expect(executor.canExecute).toBe(true);
    expect(executor.canEdit).toBe(false);

    // SUPERADMIN SQL sin SERVIDORES_EJECUTAR en SQL (estado real actual): nunca inventa canExecute
    const superadminWithoutExecute = resolveServidoresPermissions(
      {
        identity_resolved: true,
        permissions_flat: ['SERVIDORES_VER', 'SERVIDORES_CREAR', 'SERVIDORES_EDITAR', 'SERVIDORES_ELIMINAR'],
        roles: [{ codigo: 'SUPERADMIN', nivel_jerarquia: 100 }],
      },
      false
    );
    expect(superadminWithoutExecute.isSuperAdmin).toBe(true);
    expect(superadminWithoutExecute.canView).toBe(true);
    expect(superadminWithoutExecute.canCreate).toBe(true);
    expect(superadminWithoutExecute.canEdit).toBe(true);
    expect(superadminWithoutExecute.canDelete).toBe(true);
    expect(superadminWithoutExecute.canExecute).toBe(false);

    // SUPERADMIN SQL con permissions_flat vacio falla cerrado: frontend no fabrica permisos ausentes en SQL
    const superadminEmpty = resolveServidoresPermissions(
      { identity_resolved: true, permissions_flat: [], roles: [{ codigo: 'SUPERADMIN', nivel_jerarquia: 100 }] },
      false
    );
    expect(superadminEmpty.isSuperAdmin).toBe(true);
    expect(superadminEmpty.canView).toBe(false);
    expect(superadminEmpty.canCreate).toBe(false);
    expect(superadminEmpty.canEdit).toBe(false);
    expect(superadminEmpty.canDelete).toBe(false);
    expect(superadminEmpty.canExecute).toBe(false);

    // SUPERADMIN SQL CON SERVIDORES_EJECUTAR efectivo en SQL si habilita canExecute
    const superadminWithExecute = resolveServidoresPermissions(
      {
        identity_resolved: true,
        permissions_flat: ['SERVIDORES_VER', 'SERVIDORES_CREAR', 'SERVIDORES_EDITAR', 'SERVIDORES_ELIMINAR', 'SERVIDORES_EJECUTAR'],
        roles: [{ codigo: 'SUPERADMIN', nivel_jerarquia: 100 }],
      },
      false
    );
    expect(superadminWithExecute.isSuperAdmin).toBe(true);
    expect(superadminWithExecute.canExecute).toBe(true);

    // Rol suplantado con nivel_jerarquia=100 o etiqueta visual sin codigo SQL SUPERADMIN falla cerrado
    const spoofedHighLevel = resolveServidoresPermissions(
      {
        identity_resolved: true,
        role_legacy: 'SuperAdministrador',
        nivel_jerarquia: 100,
        permissions_flat: [],
        roles: [{ nombre: 'SuperAdministrador', nivel_jerarquia: 100 }],
      },
      false
    );
    expect(spoofedHighLevel.isSuperAdmin).toBe(false);
    expect(spoofedHighLevel.canView).toBe(false);
    expect(spoofedHighLevel.canExecute).toBe(false);

    // identity_resolved=false falla cerrado incluso si el payload trae SUPERADMIN + SERVIDORES_EJECUTAR
    const unresolvedIdentity = resolveServidoresPermissions(
      {
        identity_resolved: false,
        permissions_flat: ['SERVIDORES_VER', 'SERVIDORES_EJECUTAR'],
        roles: [{ codigo: 'SUPERADMIN', nivel_jerarquia: 100 }],
      },
      false
    );
    expect(unresolvedIdentity.isSuperAdmin).toBe(false);
    expect(unresolvedIdentity.canView).toBe(false);
    expect(unresolvedIdentity.canExecute).toBe(false);
  });

  test('identifica conexiones CORE protegidas correctamente', () => {
    expect(isCoreProtectedConnection(SAMPLE_CONNECTIONS[1])).toBe(true);
    expect(isCoreProtectedConnection(SAMPLE_CONNECTIONS[0])).toBe(false);
    expect(isCoreProtectedConnection({ editable: false, deletable: false })).toBe(true);
  });

  test('redacta secretos y traduce errores técnicos a español claro', () => {
    const raw = 'Error con Password=MiClaveSecreta123; "api_key": "abc999", enc:v1:FERNETTOKEN123 y Bearer eyJhbGci.token.xyz https://sa:topsecret@10.0.0.1/db';
    const redacted = redactSecretPatterns(raw);
    expect(redacted).not.toContain('MiClaveSecreta123');
    expect(redacted).not.toContain('abc999');
    expect(redacted).not.toContain('FERNETTOKEN123');
    expect(redacted).not.toContain('eyJhbGci');
    expect(redacted).not.toContain('topsecret');
    expect(redacted).toContain('[PROTEGIDO]');

    // Conectividad (timeout, DNS, unreachable)
    const timeoutMsg = formatSafeConnectionError({ code: 'ECONNABORTED', message: 'timeout of 10000ms exceeded' });
    expect(timeoutMsg).toMatch(/tardó demasiado/i);

    const dnsMsg = formatSafeConnectionError({ response: { status: 400, data: { error_code: 'DNS_ERROR', detail: 'getaddrinfo failed' } } });
    expect(dnsMsg).toMatch(/dns/i);

    const offlineMsg = formatSafeConnectionError({ response: { status: 400, data: { error_code: 'API_LOCAL_OFFLINE', detail: 'connection refused' } } });
    expect(offlineMsg).toMatch(/conexión de red/i);

    // Duplicado (409)
    const dupMsg = formatSafeConnectionError({ response: { status: 409, data: { detail: 'Ya existe una conexión API con el nombre Soft Enterprise' } } });
    expect(dupMsg).toMatch(/Ya existe/i);

    // Sin permiso (403)
    const forbiddenMsg = formatSafeConnectionError({ response: { status: 403, data: { detail: 'Forbidden' } } });
    expect(forbiddenMsg).toMatch(/No tienes permiso/i);

    // Credenciales destino vs sesión expirada (401)
    const credMsg = formatSafeConnectionError({ response: { status: 400, data: { error_code: 'AUTH_ERROR', detail: 'Login failed for user sa password=NoLeak99' } } });
    expect(credMsg).not.toContain('NoLeak99');
    expect(credMsg).toMatch(/Login failed|Credenciales/i);

    const sessionMsg = formatSafeConnectionError({ response: { status: 401, data: { detail: 'Token expired' } } });
    expect(sessionMsg).toMatch(/sesión expiró/i);

    // Servidor no disponible (503) y error interno (500) sin filtrar secretos
    const unavailableMsg = formatSafeConnectionError({ response: { status: 503, data: { detail: 'SQL unavailable pwd=Hidden503' } } });
    expect(unavailableMsg).not.toContain('Hidden503');
    expect(unavailableMsg).toMatch(/no está disponible/i);

    const authErr = formatSafeConnectionError({
      response: { status: 500, data: { detail: 'SQL pwd=Secreto999 crashed' } },
    });
    expect(authErr).not.toContain('Secreto999');
    expect(authErr).toMatch(/error interno/i);
  });

  test('nunca infiere salud saludable por activo=true cuando has_evidence es false', () => {
    expect(getConnectionHealthBucket(SAMPLE_CONNECTIONS[0])).toBe('no_evidence');
    expect(getConnectionHealthBucket(SAMPLE_CONNECTIONS[1])).toBe('healthy');
    expect(getConnectionHealthBucket(SAMPLE_CONNECTIONS[2])).toBe('error');

    const summary = summarizeConnectionsHealth(SAMPLE_CONNECTIONS, {});
    expect(summary.total).toBe(3);
    expect(summary.active).toBe(3);
    expect(summary.healthy).toBe(1);
    expect(summary.error).toBe(1);
    expect(summary.noEvidence).toBe(1);
    expect(summary.coreProtected).toBe(1);
  });

  test('filtra en cascada por empresa, unidad de negocio, sucursal y salud', () => {
    const optsEmp1 = buildCatalogFilterOptions(SAMPLE_ESTRUCTURA, [], '1', 'all');
    expect(optsEmp1.unidades.map((u) => u.id)).toEqual(['u-origen']);
    expect(optsEmp1.sucursales.map((s) => s.id)).toEqual(['101']);

    expect(matchesConnectionFilters(SAMPLE_CONNECTIONS[0], { empresaId: '1' })).toBe(true);
    expect(matchesConnectionFilters(SAMPLE_CONNECTIONS[0], { empresaId: '2' })).toBe(false);
    expect(matchesConnectionFilters(SAMPLE_CONNECTIONS[0], { unidadId: 'u-origen' })).toBe(true);
    expect(matchesConnectionFilters(SAMPLE_CONNECTIONS[0], { sucursalId: '101' })).toBe(true);
    expect(matchesConnectionFilters(SAMPLE_CONNECTIONS[0], { healthState: 'no_evidence' })).toBe(true);
    expect(matchesConnectionFilters(SAMPLE_CONNECTIONS[0], { healthState: 'healthy' })).toBe(false);
  });

  test('valida formularios SQL y API con mensajes comprensibles', () => {
    const badSql = validateSqlServerForm({ name: 'Test', system_type: 'MPRO', host: '10.0.0.1', port: NaN, database: 'DB', username: 'sa', password: '' }, false);
    expect(badSql.valid).toBe(false);
    expect(badSql.errors.port).toBeDefined();
    expect(badSql.errors.password).toBeDefined();

    const okSqlEdit = validateSqlServerForm({ name: 'Test', system_type: 'MPRO', host: '10.0.0.1', port: 1433, database: 'DB', username: 'sa', password: '' }, true);
    expect(okSqlEdit.valid).toBe(true);

    const badApi = validateApiConnectionForm({ name: 'API', url: 'ftp://invalido', tipo: 'MPRO' });
    expect(badApi.valid).toBe(false);
    expect(badApi.errors.url).toMatch(/http/i);

    const merged = mergeSystemTypeOptions(
      [{ Codigo: 'SOFT_ENTERPRISE', Descripcion: 'Soft Enterprise' }],
      [{ codigo_sistema: 'MPRO', nombre_sistema: 'ManagementPro' }],
      'CUSTOM_POS'
    );
    expect(merged.map((m) => m.Codigo)).toEqual(['CUSTOM_POS', 'MPRO', 'SOFT_ENTERPRISE']);
  });
});

describe('HERMETIC_SIMULATED_UI — <Servidores /> RBAC, CORE, filtros, estados y confirmación (sin SQL)', () => {
  let container;
  let root;

  beforeEach(() => {
    jest.clearAllMocks();
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  test('sin permiso SERVIDORES_VER falla cerrado y no consulta inventario', async () => {
    setupHermeticApi({
      permissionsPayload: { permissions_flat: [], roles: [{ codigo: 'VISOR', nivel_jerarquia: 10 }] },
    });

    await act(async () => {
      root.render(<Servidores />);
    });
    await flushPromises();

    expect(container.querySelector('[data-testid="servidores-access-denied"]')).not.toBeNull();
    expect(mockGet).not.toHaveBeenCalledWith('/integrations-center/connections', expect.anything());
  });

  test('permiso solo lectura (SERVIDORES_VER): oculta acciones mutadoras/pruebas y muestra aviso solo lectura', async () => {
    setupHermeticApi({
      permissionsPayload: { permissions_flat: ['SERVIDORES_VER'], roles: [{ codigo: 'AUDITOR', nivel_jerarquia: 30 }] },
      connections: [SAMPLE_CONNECTIONS[0], SAMPLE_CONNECTIONS[2]],
    });

    await act(async () => {
      root.render(<Servidores />);
    });
    await flushPromises();

    expect(container.querySelector('[data-testid="servidores-readonly-banner"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="add-server-button"]')).toBeNull();
    expect(container.querySelector('[data-testid="ping-all-servers-button"]')).toBeNull();
    expect(container.querySelector('[data-testid="edit-server-button"]')).toBeNull();
    expect(container.querySelector('[data-testid="delete-server-button"]')).toBeNull();
    expect(container.querySelector('[data-testid="universal-test-button"]')).toBeNull();

    // Toggles existen para informar estado pero están deshabilitados
    const activeToggle = container.querySelector('[data-testid="toggle-active-server-srv-sql-1"]');
    expect(activeToggle.disabled).toBe(true);
    const visToggle = container.querySelector('[data-testid="toggle-visible-server-srv-sql-1"]');
    expect(visToggle.disabled).toBe(true);

    // Conexión activa sin evidencia de salud muestra "Sin evidencia" honestamente
    const healthBlock = container.querySelector('[data-testid="sql-connection-health-evidence"]');
    expect(healthBlock.textContent).toContain('Sin evidencia');
  });

  test('permiso SERVIDORES_CREAR habilita alta pero no edición/eliminación/ejecución', async () => {
    setupHermeticApi({
      permissionsPayload: { permissions_flat: ['SERVIDORES_VER', 'SERVIDORES_CREAR'], roles: [] },
      connections: [SAMPLE_CONNECTIONS[0]],
    });

    await act(async () => {
      root.render(<Servidores />);
    });
    await flushPromises();

    expect(container.querySelector('[data-testid="add-server-button"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="edit-server-button"]')).toBeNull();
    expect(container.querySelector('[data-testid="delete-server-button"]')).toBeNull();
    expect(container.querySelector('[data-testid="ping-all-servers-button"]')).toBeNull();
  });

  test('permiso SERVIDORES_EDITAR permite activar/desactivar sin habilitar alta/eliminación/ejecución', async () => {
    setupHermeticApi({
      permissionsPayload: { permissions_flat: ['SERVIDORES_VER', 'SERVIDORES_EDITAR'], roles: [] },
      connections: [SAMPLE_CONNECTIONS[0]],
    });

    await act(async () => {
      root.render(<Servidores />);
    });
    await flushPromises();

    expect(container.querySelector('[data-testid="add-server-button"]')).toBeNull();
    expect(container.querySelector('[data-testid="delete-server-button"]')).toBeNull();
    expect(container.querySelector('[data-testid="edit-server-button"]')).not.toBeNull();

    const activeToggle = container.querySelector('[data-testid="toggle-active-server-srv-sql-1"]');
    expect(activeToggle.disabled).toBe(false);

    await act(async () => {
      activeToggle.click();
    });
    await flushPromises();

    expect(mockPut).toHaveBeenCalledWith('/servers/srv-sql-1', { active: false, activo: false });
  });

  test('permiso SERVIDORES_EJECUTAR habilita pruebas de conectividad sin edición ni eliminación', async () => {
    setupHermeticApi({
      permissionsPayload: { permissions_flat: ['SERVIDORES_VER', 'SERVIDORES_EJECUTAR'], roles: [] },
      connections: [SAMPLE_CONNECTIONS[0]],
    });

    await act(async () => {
      root.render(<Servidores />);
    });
    await flushPromises();

    expect(container.querySelector('[data-testid="add-server-button"]')).toBeNull();
    expect(container.querySelector('[data-testid="edit-server-button"]')).toBeNull();
    expect(container.querySelector('[data-testid="delete-server-button"]')).toBeNull();

    const pingBtn = container.querySelector('[data-testid="ping-server-btn-srv-sql-1"]');
    expect(pingBtn).not.toBeNull();

    await act(async () => {
      pingBtn.click();
    });
    await flushPromises();

    expect(mockGet).toHaveBeenCalledWith('/servers/srv-sql-1/ping');
  });

  test('permiso SERVIDORES_ELIMINAR abre confirmación accesible AlertDialog sin window.confirm', async () => {
    const confirmSpy = jest.spyOn(window, 'confirm').mockImplementation(() => true);
    setupHermeticApi({
      permissionsPayload: { permissions_flat: ['SERVIDORES_VER', 'SERVIDORES_ELIMINAR'], roles: [] },
      connections: [SAMPLE_CONNECTIONS[0]],
    });

    await act(async () => {
      root.render(<Servidores />);
    });
    await flushPromises();

    const delBtn = container.querySelector('[data-testid="delete-server-button"]');
    expect(delBtn).not.toBeNull();

    await act(async () => {
      delBtn.click();
    });
    await flushPromises();

    expect(confirmSpy).not.toHaveBeenCalled();
    const confirmDialog = document.body.querySelector('[data-testid="delete-confirm-dialog"]');
    expect(confirmDialog).not.toBeNull();
    expect(confirmDialog.textContent).toContain('SQL ORIGEN');

    const confirmBtn = document.body.querySelector('[data-testid="delete-confirm-button"]');
    await act(async () => {
      confirmBtn.click();
    });
    await flushPromises();

    expect(mockDelete).toHaveBeenCalledWith('/servers/srv-sql-1');
    confirmSpy.mockRestore();
  });

  test('SUPERADMIN con SERVIDORES_EJECUTAR identifica conexiones CORE protegidas, bloquea edición/borrado y prueba vía /admin/core-connections/{id}/test', async () => {
    setupHermeticApi({
      permissionsPayload: {
        identity_resolved: true,
        permissions_flat: ['SERVIDORES_VER', 'SERVIDORES_CREAR', 'SERVIDORES_EDITAR', 'SERVIDORES_ELIMINAR', 'SERVIDORES_EJECUTAR'],
        roles: [{ codigo: 'SUPERADMIN', nivel_jerarquia: 100 }],
      },
      connections: SAMPLE_CONNECTIONS,
    });

    await act(async () => {
      root.render(<Servidores />);
    });
    await flushPromises();

    const coreCard = container.querySelector('[data-testid="core-server-card"]');
    expect(coreCard).not.toBeNull();
    expect(coreCard.querySelector('[data-testid="core-badge-srv-core-1"]')).not.toBeNull();
    expect(coreCard.querySelector('[data-testid="core-protection-notice"]')).not.toBeNull();

    // CORE jamás muestra edición, eliminación ni toggles destructivos
    expect(coreCard.querySelector('[data-testid="edit-server-button"]')).toBeNull();
    expect(coreCard.querySelector('[data-testid="delete-server-button"]')).toBeNull();
    expect(coreCard.querySelector('[data-testid="toggle-active-server-srv-core-1"]')).toBeNull();
    expect(coreCard.querySelector('[data-testid="toggle-visible-server-srv-core-1"]')).toBeNull();

    // Prueba CORE usa endpoint canónico POST /admin/core-connections/{id}/test cuando SERVIDORES_EJECUTAR está concedido
    const corePingBtn = coreCard.querySelector('[data-testid="ping-server-btn-srv-core-1"]');
    expect(corePingBtn).not.toBeNull();
    await act(async () => {
      corePingBtn.click();
    });
    await flushPromises();

    expect(mockPost).toHaveBeenCalledWith('/admin/core-connections/srv-core-1/test');
  });

  test('SUPERADMIN sin SERVIDORES_EJECUTAR efectivo mantiene oculto Probar conexión en tarjetas, lista y modales (fail-closed coherente con backend 403)', async () => {
    setupHermeticApi({
      permissionsPayload: {
        identity_resolved: true,
        permissions_flat: ['SERVIDORES_VER', 'SERVIDORES_CREAR', 'SERVIDORES_EDITAR', 'SERVIDORES_ELIMINAR'],
        roles: [{ codigo: 'SUPERADMIN', nivel_jerarquia: 100 }],
      },
      connections: SAMPLE_CONNECTIONS,
    });

    await act(async () => {
      root.render(<Servidores />);
    });
    await flushPromises();

    // Inventario y administración CRUD sí visibles (porque SERVIDORES_VER/CREAR/EDITAR/ELIMINAR están en SQL)
    expect(container.querySelector('[data-testid="server-card"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="core-server-card"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="add-server-button"]')).not.toBeNull();

    // Botones de prueba de conexión ocultos fail-closed porque SERVIDORES_EJECUTAR NO está en permissions_flat
    expect(container.querySelector('[data-testid="ping-server-btn-srv-sql-1"]')).toBeNull();
    expect(container.querySelector('[data-testid="ping-server-btn-srv-core-1"]')).toBeNull();
    expect(container.querySelector('[data-testid="ping-all-servers-btn"]')).toBeNull();
    expect(container.textContent).not.toContain('Probar conexión');

    // Abrir modal de alta SQL: botón Probar conexión NO aparece sin SERVIDORES_EJECUTAR
    await act(async () => {
      container.querySelector('[data-testid="add-server-button"]').click();
    });
    await flushPromises();
    expect(document.body.querySelector('[data-testid="test-sql-draft-button"]')).toBeNull();
    expect(document.body.querySelector('[data-testid="submit-server-button"]')).not.toBeNull();
  });

  test('muestra estado de error con Reintentar sin exponer secretos cuando falla la carga', async () => {
    setupHermeticApi({
      permissionsPayload: { permissions_flat: ['SERVIDORES_VER'], roles: [] },
      connectionsError: {
        response: { status: 503, data: { detail: 'DB unavailable Password=TopSecretPassword987' } },
      },
    });

    await act(async () => {
      root.render(<Servidores />);
    });
    await flushPromises();

    const errBanner = container.querySelector('[data-testid="sql-load-error-banner"]');
    expect(errBanner).not.toBeNull();
    expect(errBanner.textContent).not.toContain('TopSecretPassword987');
    expect(container.querySelector('[data-testid="sql-retry-load-button"]')).not.toBeNull();
  });

  test('muestra estado vacío cuando no hay conexiones configuradas', async () => {
    setupHermeticApi({
      permissionsPayload: { permissions_flat: ['SERVIDORES_VER'], roles: [] },
      connections: [],
    });

    await act(async () => {
      root.render(<Servidores />);
    });
    await flushPromises();

    expect(container.querySelector('[data-testid="sql-empty-state"]')).not.toBeNull();
  });

  test('historial de ejecuciones navega filtrado y muestra error 403 claro sin confundirlo con vacío', async () => {
    setupHermeticApi({
      permissionsPayload: { permissions_flat: ['SERVIDORES_VER'], roles: [] },
      connections: [SAMPLE_CONNECTIONS[0]],
      auditLogError: { response: { status: 403, data: { detail: 'Solo SuperAdministrador' } } },
    });

    await act(async () => {
      root.render(<Servidores />);
    });
    await flushPromises();

    const histBtn = container.querySelector('[data-testid="history-server-btn-srv-sql-1"]');
    expect(histBtn).not.toBeNull();

    await act(async () => {
      histBtn.click();
    });
    await flushPromises();

    expect(mockGet).toHaveBeenCalledWith('/admin/core-connections/audit-log', {
      params: { limit: 100, server_id: 'srv-sql-1' },
    });
    const errBanner = container.querySelector('[data-testid="bitacora-error-banner"]');
    expect(errBanner).not.toBeNull();
    expect(errBanner.textContent).toMatch(/SuperAdministrador/i);
  });

  test('P0 alta Soft Enterprise: desbloquea selector, conserva permisos, crea tipo contextualmente y guarda sin homologación', async () => {
    const setInputValue = (el, value) => {
      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
      setter.call(el, value);
      el.dispatchEvent(new Event('input', { bubbles: true }));
    };

    setupHermeticApi({
      permissionsPayload: {
        permissions_flat: ['SERVIDORES_VER', 'SERVIDORES_CREAR', 'SERVIDORES_EJECUTAR'],
        roles: [{ codigo: 'SUPERADMIN', nivel_jerarquia: 100 }],
      },
      connections: [SAMPLE_CONNECTIONS[0]],
    });

    mockPost.mockImplementation((url, body) => {
      if (url === '/catalogos/sistemas') {
        return Promise.resolve({
          data: {
            success: true,
            id: 99,
            codigo: 'SOFT_ENTERPRISE',
            descripcion: 'Soft Enterprise',
            estado: 'ACTIVO',
          },
        });
      }
      if (url === '/servers/test-connection') {
        return Promise.resolve({
          data: {
            success: false,
            status: 'unreachable',
            error_code: 'UNREACHABLE',
            latency_ms: 120,
            message: 'No se pudo alcanzar el servidor SQL (host/puerto inaccesible o servicio detenido).',
            homologation_required: false,
          },
        });
      }
      if (url === '/servers') {
        return Promise.resolve({
          data: {
            id: 'srv-soft-ent-1',
            name: body.name,
            system_type: body.system_type,
            homologation_status: 'NOT_ASSESSED',
            connectivity_tested: false,
          },
        });
      }
      if (url === '/api-connections') {
        return Promise.resolve({
          data: {
            success: true,
            data: { id: 'api-soft-ent-1', name: body.name, tipo: body.tipo, url: body.url },
            homologation_status: 'NOT_ASSESSED',
          },
        });
      }
      return Promise.resolve({ data: { success: true } });
    });

    await act(async () => {
      root.render(<Servidores />);
    });
    await flushPromises();

    // 1. Abrir modal SQL y confirmar que el selector NO está atascado en loading/disabled
    const addSqlBtn = container.querySelector('[data-testid="add-server-button"]');
    await act(async () => {
      addSqlBtn.click();
    });
    await flushPromises();

    const sqlSelectTrigger = document.body.querySelector('[data-testid="system-type-select"]');
    expect(sqlSelectTrigger).not.toBeNull();
    expect(sqlSelectTrigger.getAttribute('data-disabled')).toBe('false');

    // 2. Alta contextual de "Soft Enterprise" desde modal SQL
    const sqlAddTypeBtn = document.body.querySelector('[data-testid="sql-add-system-type-btn"]');
    expect(sqlAddTypeBtn).not.toBeNull();
    await act(async () => {
      sqlAddTypeBtn.click();
    });
    await flushPromises();

    const nuevoInput = document.body.querySelector('[data-testid="nuevo-sistema-input"]');
    await act(async () => {
      setInputValue(nuevoInput, 'Soft Enterprise');
    });
    const crearTipoBtn = document.body.querySelector('[data-testid="crear-sistema-btn"]');
    await act(async () => {
      crearTipoBtn.click();
    });
    await flushPromises();

    expect(mockPost).toHaveBeenCalledWith('/catalogos/sistemas', {
      datos: { Descripcion: 'Soft Enterprise' },
    });

    // 3. Llenar formulario SQL, ejecutar diagnóstico técnico (falla con UNREACHABLE) y guardar sin bloqueo
    await act(async () => {
      setInputValue(document.body.querySelector('[data-testid="server-name-input"]'), 'DOG HAUS Soft Enterprise');
      setInputValue(document.body.querySelector('[data-testid="server-host-input"]'), '10.10.10.55');
      setInputValue(document.body.querySelector('[data-testid="server-database-input"]'), 'SOFT_ENT_DB');
      setInputValue(document.body.querySelector('[data-testid="server-username-input"]'), 'sa_readonly');
      setInputValue(document.body.querySelector('[data-testid="server-password-input"]'), 'PassPrueba#2026');
    });

    const draftTestBtn = document.body.querySelector('[data-testid="test-sql-draft-button"]');
    await act(async () => {
      draftTestBtn.click();
    });
    await flushPromises();

    const diagBox = document.body.querySelector('[data-testid="sql-draft-test-result"]');
    expect(diagBox).not.toBeNull();
    expect(diagBox.textContent).toContain('UNREACHABLE');

    const saveSqlBtn = document.body.querySelector('[data-testid="submit-server-button"]');
    await act(async () => {
      saveSqlBtn.click();
    });
    await flushPromises();

    expect(mockPost).toHaveBeenCalledWith(
      '/servers',
      expect.objectContaining({
        name: 'DOG HAUS Soft Enterprise',
        system_type: 'SOFT_ENTERPRISE',
        test_before_save: false,
      })
    );

    // 4. Cambiar a tab API, alta contextual desde API selecciona tipo en apiFormData y guarda
    const apiTab = Array.from(container.querySelectorAll('[role="tab"]')).find((el) =>
      /Conexiones API/i.test(el.textContent)
    );
    await act(async () => {
      apiTab.click();
    });
    await flushPromises();

    const addApiBtn = container.querySelector('[data-testid="add-api-button"]');
    await act(async () => {
      addApiBtn.click();
    });
    await flushPromises();

    const apiSelectTrigger = document.body.querySelector('[data-testid="api-system-type-select"]');
    expect(apiSelectTrigger).not.toBeNull();
    expect(apiSelectTrigger.getAttribute('data-disabled')).toBe('false');

    const apiAddTypeBtn = document.body.querySelector('[data-testid="api-add-system-type-btn"]');
    await act(async () => {
      apiAddTypeBtn.click();
    });
    await flushPromises();

    await act(async () => {
      setInputValue(document.body.querySelector('[data-testid="nuevo-sistema-input"]'), 'Soft Enterprise');
    });
    await act(async () => {
      document.body.querySelector('[data-testid="crear-sistema-btn"]').click();
    });
    await flushPromises();

    await act(async () => {
      setInputValue(document.body.querySelector('#api_name'), 'API Soft Enterprise DOG HAUS');
      setInputValue(document.body.querySelector('#api_url'), 'https://soft-enterprise.example.com/query');
    });
    await act(async () => {
      document.body.querySelector('[data-testid="submit-api-button"]').click();
    });
    await flushPromises();

    expect(mockPost).toHaveBeenCalledWith(
      '/api-connections',
      expect.objectContaining({
        name: 'API Soft Enterprise DOG HAUS',
        tipo: 'SOFT_ENTERPRISE',
        url: 'https://soft-enterprise.example.com/query',
      })
    );
  });

  test('P0 prueba técnica API sin asignación ni homologación usa /api-connections/{id}/test con error específico', async () => {
    const unassignedSoftEntApi = {
      ...SAMPLE_CONNECTIONS[2],
      id: 'api-soft-unassigned',
      name: 'API SOFT ENT SIN HOMOLOGAR',
      system_type: 'SOFT_ENTERPRISE',
      scope: { empresa_id: null, empresa_ids: [], unidad_negocio_ids: [], unidades_negocio: [], sucursales: [] },
      health: { status: 'UNKNOWN', has_evidence: false, source: 'dbo.Servidores_ConexionEstado' },
      homologation: { status: 'NOT_ASSESSED' },
    };

    setupHermeticApi({
      permissionsPayload: {
        permissions_flat: ['SERVIDORES_VER', 'SERVIDORES_EJECUTAR'],
        roles: [{ codigo: 'SUPERADMIN', nivel_jerarquia: 100 }],
      },
      connections: [unassignedSoftEntApi],
    });

    mockPost.mockImplementation((url) => {
      if (url === '/api-connections/api-soft-unassigned/test') {
        return Promise.resolve({
          data: {
            success: false,
            error: 'API_LOCAL_OFFLINE',
            error_code: 'API_LOCAL_OFFLINE',
            message: 'No se pudo establecer conexión de red con el endpoint API local.',
            homologation_required: false,
          },
        });
      }
      return Promise.resolve({ data: { success: true } });
    });

    await act(async () => {
      root.render(<Servidores />);
    });
    await flushPromises();

    const apiTab = Array.from(container.querySelectorAll('[role="tab"]')).find((el) =>
      /Conexiones API/i.test(el.textContent)
    );
    await act(async () => {
      apiTab.click();
    });
    await flushPromises();

    const testBtn = container.querySelector('[data-testid="test-api-btn-api-soft-unassigned"]')
      || Array.from(container.querySelectorAll('button')).find((b) => /Probar/i.test(b.textContent) && !/Todas/i.test(b.textContent));
    expect(testBtn).not.toBeNull();
    await act(async () => {
      testBtn.click();
    });
    await flushPromises();

    expect(mockPost).toHaveBeenCalledWith('/api-connections/api-soft-unassigned/test', {}, { timeout: 40000 });
    expect(mockToast.error).toHaveBeenCalledWith(expect.stringMatching(/API SOFT ENT SIN HOMOLOGAR/i));
  });

  test('P0 API alta nueva: separa botones Probar conexión (/api-connections/test) y Guardar, conserva formulario ante fallo 409 y no expone secretos', async () => {
    const setInputValue = (el, value) => {
      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
      setter.call(el, value);
      el.dispatchEvent(new Event('input', { bubbles: true }));
    };

    setupHermeticApi({
      permissionsPayload: {
        permissions_flat: ['SERVIDORES_VER', 'SERVIDORES_CREAR', 'SERVIDORES_EJECUTAR'],
        roles: [{ codigo: 'ADMIN', nivel_jerarquia: 80 }],
      },
      sistemasActivos: [
        { SistemaID: 1, Codigo: 'MPRO', Descripcion: 'ManagementPro' },
        { SistemaID: 2, Codigo: 'SOFTRESTAURANT', Descripcion: 'SoftRestaurant' },
        { SistemaID: 3, Codigo: 'SOFT_ENTERPRISE', Descripcion: 'Soft Enterprise' },
      ],
      sistemasPermisos: { puede_crear: false, puede_solicitar: true, mostrar_nuevo: true },
    });

    mockPost.mockImplementation((url) => {
      if (url === '/api-connections/test') {
        return Promise.resolve({
          data: {
            success: false,
            status_code: 401,
            error_code: 'API_LOCAL_HTTP_401_AUTH',
            message: 'La API local rechazó la autenticación (HTTP 401) con api_key=MiApiKeySecreta#2026',
            homologation_required: false,
          },
        });
      }
      if (url === '/api-connections') {
        return Promise.reject({
          response: {
            status: 409,
            data: { detail: 'Ya existe una conexión API con el nombre API DOG HAUS SE' },
          },
        });
      }
      return Promise.resolve({ data: { success: true } });
    });

    await act(async () => {
      root.render(<Servidores />);
    });
    await flushPromises();

    // Ir a tab Conexiones API y abrir modal de nueva conexión
    const apiTab = Array.from(container.querySelectorAll('[role="tab"]')).find((el) => /Conexiones API/i.test(el.textContent));
    await act(async () => {
      apiTab.click();
    });
    await flushPromises();

    await act(async () => {
      container.querySelector('[data-testid="add-api-button"]').click();
    });
    await flushPromises();

    // Seleccionar Soft Enterprise directamente del catálogo canónico
    const softEntOption = document.body.querySelector('[data-select-item="SOFT_ENTERPRISE"]');
    expect(softEntOption).not.toBeNull();
    await act(async () => {
      softEntOption.click();
    });

    await act(async () => {
      setInputValue(document.body.querySelector('#api_name'), 'API DOG HAUS SE');
      setInputValue(document.body.querySelector('#api_url'), 'https://doghaus-se.example.com/query');
      setInputValue(document.body.querySelector('#api_key'), 'MiApiKeySecreta#2026');
    });

    // Botón Probar conexión existe en alta nueva y llama a POST /api-connections/test
    const apiTestBtn = document.body.querySelector('[data-testid="api-modal-test-connectivity-btn"]');
    expect(apiTestBtn).not.toBeNull();
    await act(async () => {
      apiTestBtn.click();
    });
    await flushPromises();

    expect(mockPost).toHaveBeenCalledWith(
      '/api-connections/test',
      { url: 'https://doghaus-se.example.com/query', api_key: 'MiApiKeySecreta#2026' },
      { timeout: 40000 }
    );
    const apiDiagBox = document.body.querySelector('[data-testid="api-modal-test-result"]');
    expect(apiDiagBox).not.toBeNull();
    expect(apiDiagBox.textContent).toContain('API_LOCAL_HTTP_401_AUTH');
    expect(apiDiagBox.textContent).not.toContain('MiApiKeySecreta#2026');

    // Intentar Guardar -> backend devuelve 409 duplicado -> muestra mensaje claro y CONSERVA los datos del formulario
    await act(async () => {
      document.body.querySelector('[data-testid="submit-api-button"]').click();
    });
    await flushPromises();

    const saveErr = document.body.querySelector('[data-testid="api-save-error"]');
    expect(saveErr).not.toBeNull();
    expect(saveErr.textContent).toMatch(/Ya existe/i);
    expect(document.body.querySelector('#api_name').value).toBe('API DOG HAUS SE');
    expect(document.body.querySelector('#api_url').value).toBe('https://doghaus-se.example.com/query');
    expect(document.body.querySelector('#api_key').value).toBe('MiApiKeySecreta#2026');
  });

  test('P0 SQL conserva datos del formulario ante error 403/503 y respeta RBAC de solicitud vs sin permiso de nuevos sistemas', async () => {
    const setInputValue = (el, value) => {
      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
      setter.call(el, value);
      el.dispatchEvent(new Event('input', { bubbles: true }));
    };

    setupHermeticApi({
      permissionsPayload: {
        permissions_flat: ['SERVIDORES_VER', 'SERVIDORES_CREAR'],
        roles: [{ codigo: 'OPERADOR', nivel_jerarquia: 30 }],
      },
      sistemasPermisos: { puede_crear: false, puede_solicitar: true, mostrar_nuevo: true },
    });

    mockPost.mockImplementation((url) => {
      if (url === '/catalogos/sistemas/solicitar') {
        return Promise.resolve({
          data: { success: true, codigo: 'TOAST_POS', descripcion: 'Toast POS', estado: 'PENDIENTE' },
        });
      }
      if (url === '/servers') {
        return Promise.reject({
          response: { status: 503, data: { detail: 'BD no disponible password=NoMostrarPass77' } },
        });
      }
      return Promise.resolve({ data: { success: true } });
    });

    await act(async () => {
      root.render(<Servidores />);
    });
    await flushPromises();

    await act(async () => {
      container.querySelector('[data-testid="add-server-button"]').click();
    });
    await flushPromises();

    // Con puede_solicitar=true y puede_crear=false, usa /catalogos/sistemas/solicitar
    await act(async () => {
      document.body.querySelector('[data-testid="sql-add-system-type-btn"]').click();
    });
    await flushPromises();

    await act(async () => {
      setInputValue(document.body.querySelector('[data-testid="nuevo-sistema-input"]'), 'Toast POS');
    });
    await act(async () => {
      document.body.querySelector('[data-testid="crear-sistema-btn"]').click();
    });
    await flushPromises();

    expect(mockPost).toHaveBeenCalledWith('/catalogos/sistemas/solicitar', {
      datos: { Descripcion: 'Toast POS' },
    });

    // Llenar formulario SQL y simular error 503 al guardar -> conserva campos y no expone password
    await act(async () => {
      setInputValue(document.body.querySelector('[data-testid="server-name-input"]'), 'SQL Preservado');
      setInputValue(document.body.querySelector('[data-testid="server-host-input"]'), '10.20.30.40');
      setInputValue(document.body.querySelector('[data-testid="server-database-input"]'), 'MPRO_DB');
      setInputValue(document.body.querySelector('[data-testid="server-username-input"]'), 'sa_ops');
      setInputValue(document.body.querySelector('[data-testid="server-password-input"]'), 'NoMostrarPass77');
    });

    await act(async () => {
      document.body.querySelector('[data-testid="submit-server-button"]').click();
    });
    await flushPromises();

    const sqlErr = document.body.querySelector('[data-testid="sql-save-error"]');
    expect(sqlErr).not.toBeNull();
    expect(sqlErr.textContent).toMatch(/no está disponible/i);
    expect(sqlErr.textContent).not.toContain('NoMostrarPass77');
    expect(document.body.querySelector('[data-testid="server-name-input"]').value).toBe('SQL Preservado');
    expect(document.body.querySelector('[data-testid="server-host-input"]').value).toBe('10.20.30.40');
    expect(document.body.querySelector('[data-testid="server-database-input"]').value).toBe('MPRO_DB');
  });

  test('P0 sin permiso de catálogo oculta creación de nuevos sistemas y protege compatibilidad ManagementPro y SoftRestaurant', async () => {
    const setInputValue = (el, value) => {
      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
      setter.call(el, value);
      el.dispatchEvent(new Event('input', { bubbles: true }));
    };

    setupHermeticApi({
      permissionsPayload: {
        permissions_flat: ['SERVIDORES_VER', 'SERVIDORES_CREAR', 'SERVIDORES_EDITAR'],
        roles: [{ codigo: 'OPERADOR', nivel_jerarquia: 40 }],
      },
      sistemasPermisos: { puede_crear: false, puede_solicitar: false, mostrar_nuevo: false },
    });

    mockPost.mockImplementation((url, body) => {
      if (url === '/servers') {
        return Promise.resolve({
          data: { id: 'srv-compat-1', name: body.name, system_type: body.system_type, homologation_status: 'NOT_ASSESSED' },
        });
      }
      if (url === '/api-connections') {
        return Promise.resolve({
          data: { success: true, data: { id: 'api-compat-1', name: body.name, tipo: body.tipo, url: body.url } },
        });
      }
      return Promise.resolve({ data: { success: true } });
    });

    await act(async () => {
      root.render(<Servidores />);
    });
    await flushPromises();

    // Regresión ManagementPro: botón Sucursales Visibles presente para servidor MPRO
    expect(container.querySelector('[data-testid="config-sucursales-button"]')).not.toBeNull();

    // Abrir modal SQL: no muestra "+ Nuevo" cuando mostrar_nuevo=false
    await act(async () => {
      container.querySelector('[data-testid="add-server-button"]').click();
    });
    await flushPromises();

    expect(document.body.querySelector('[data-testid="sql-add-system-type-btn"]')).toBeNull();
    expect(document.body.querySelector('[data-select-item="__NUEVO__"]')).toBeNull();
    expect(document.body.querySelector('[data-select-item="MPRO"]')).not.toBeNull();
    expect(document.body.querySelector('[data-select-item="SOFTRESTAURANT"]')).not.toBeNull();

    // Seleccionar SoftRestaurant y guardar SQL sin regresión
    await act(async () => {
      document.body.querySelector('[data-select-item="SOFTRESTAURANT"]').click();
      setInputValue(document.body.querySelector('[data-testid="server-name-input"]'), 'SQL SoftRestaurant Matriz');
      setInputValue(document.body.querySelector('[data-testid="server-host-input"]'), '10.0.1.50');
      setInputValue(document.body.querySelector('[data-testid="server-database-input"]'), 'SOFTREST_DB');
      setInputValue(document.body.querySelector('[data-testid="server-username-input"]'), 'sr_reader');
      setInputValue(document.body.querySelector('[data-testid="server-password-input"]'), 'PassSR#2026');
    });
    await act(async () => {
      document.body.querySelector('[data-testid="submit-server-button"]').click();
    });
    await flushPromises();

    expect(mockPost).toHaveBeenCalledWith(
      '/servers',
      expect.objectContaining({
        name: 'SQL SoftRestaurant Matriz',
        system_type: 'SOFTRESTAURANT',
        test_before_save: false,
      })
    );

    // Cambiar a tab API y registrar ManagementPro (MPRO) sin regresión
    const apiTab = Array.from(container.querySelectorAll('[role="tab"]')).find((el) => /Conexiones API/i.test(el.textContent));
    await act(async () => {
      apiTab.click();
    });
    await flushPromises();

    await act(async () => {
      container.querySelector('[data-testid="add-api-button"]').click();
    });
    await flushPromises();

    expect(document.body.querySelector('[data-testid="api-add-system-type-btn"]')).toBeNull();
    await act(async () => {
      document.body.querySelector('[data-select-item="MPRO"]').click();
      setInputValue(document.body.querySelector('#api_name'), 'API ManagementPro Norte');
      setInputValue(document.body.querySelector('#api_url'), 'https://mpro-norte.example.com/query');
    });
    await act(async () => {
      document.body.querySelector('[data-testid="submit-api-button"]').click();
    });
    await flushPromises();

    expect(mockPost).toHaveBeenCalledWith(
      '/api-connections',
      expect.objectContaining({
        name: 'API ManagementPro Norte',
        tipo: 'MPRO',
        url: 'https://mpro-norte.example.com/query',
      })
    );
  });

  test('formatSafeLogSummary nunca expone contraseñas, api_key ni tokens en consola/logger', () => {
    const axiosLikeErr = {
      code: 'ERR_BAD_RESPONSE',
      config: { data: '{"api_key":"SuperSecretApiKey#99","password":"TopSecretPass#88"}', headers: { Authorization: 'Bearer jwt-secret-123' } },
      response: {
        status: 503,
        data: { detail: 'SQL failed password=TopSecretPass#88 api_key=SuperSecretApiKey#99 Bearer jwt-secret-123 enc:v1:AAAABBBB' },
      },
    };
    const summary = formatSafeLogSummary(axiosLikeErr);
    expect(summary).toContain('HTTP 503');
    expect(summary).not.toContain('TopSecretPass#88');
    expect(summary).not.toContain('SuperSecretApiKey#99');
    expect(summary).not.toContain('jwt-secret-123');
    expect(summary).not.toContain('AAAABBBB');
  });

  test('errores en alta/carga jamás filtran secretos a console.error y edición API omite api_key vacía', async () => {
    const setInputValue = (el, value) => {
      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
      setter.call(el, value);
      el.dispatchEvent(new Event('input', { bubbles: true }));
    };

    const consoleErrorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
    try {
      setupHermeticApi({
        permissionsPayload: {
          permissions_flat: ['SERVIDORES_VER', 'SERVIDORES_CREAR', 'SERVIDORES_EDITAR'],
          roles: [{ codigo: 'ADMIN', nivel_jerarquia: 80 }],
        },
        apiConnections: [
          {
            id: 'api-edit-1',
            name: 'API Edit Target',
            url: 'https://edit-target.example.com/query',
            tipo: 'MPRO',
            activo: true,
            tipo_conexion: 'API_LOCAL',
          },
        ],
      });

      mockGet.mockImplementation((url) => {
        if (url === '/auth/me/effective-permissions') {
          return Promise.resolve({
            data: {
              permissions_flat: ['SERVIDORES_VER', 'SERVIDORES_CREAR', 'SERVIDORES_EDITAR'],
              roles: [{ codigo: 'ADMIN', nivel_jerarquia: 80 }],
            },
          });
        }
        if (url === '/integrations-center/connections') {
          return Promise.resolve({
            data: {
              data: [
                {
                  id: 'api-edit-1',
                  name: 'API Edit Target',
                  url: 'https://edit-target.example.com/query',
                  api_url: 'https://edit-target.example.com/query',
                  system_type: 'MPRO',
                  tipo: 'MPRO',
                  connection_type: 'API_LOCAL',
                  tipo_conexion: 'API_LOCAL',
                  active: true,
                  activo: true,
                  health: { status: 'UNKNOWN', has_evidence: false },
                },
              ],
            },
          });
        }
        if (url === '/api-connections/api-edit-1') {
          return Promise.resolve({
            data: {
              success: true,
              data: {
                id: 'api-edit-1',
                name: 'API Edit Target',
                url: 'https://edit-target.example.com/query',
                tipo: 'MPRO',
                activo: true,
              },
            },
          });
        }
        if (url === '/api-connections/api-edit-1/assignments') {
          return Promise.resolve({ data: { success: true, data: [] } });
        }
        if (url === '/api-connections/api-edit-1/replication-policy') {
          return Promise.resolve({ data: { success: true, data: { enabled: false, cutoff_time: '23:59', timezone: 'America/Mexico_City' } } });
        }
        if (url === '/catalogos/sistemas/activos') {
          return Promise.resolve({
            data: {
              success: true,
              data: [{ Codigo: 'MPRO', Descripcion: 'ManagementPro' }],
              permisos: { puede_crear: false, puede_solicitar: false, mostrar_nuevo: false },
            },
          });
        }
        if (url === '/catalogos/sistemas-capacidades') {
          return Promise.resolve({ data: { success: true, data: [] } });
        }
        if (url === '/sistema/estructura') {
          return Promise.resolve({ data: { empresas: [] } });
        }
        return Promise.resolve({ data: { data: [] } });
      });

      mockPut.mockRejectedValueOnce({
        config: { data: '{"api_key":"LeakGuardKey#555"}' },
        response: { status: 503, data: { detail: 'Error SQL api_key=LeakGuardKey#555' } },
      });
      mockPut.mockResolvedValueOnce({ data: { success: true, data: { id: 'api-edit-1' } } });

      await act(async () => {
        root.render(<Servidores />);
      });
      await flushPromises();

      const apiTab = Array.from(container.querySelectorAll('[role="tab"]')).find((el) => /Conexiones API/i.test(el.textContent));
      await act(async () => {
        apiTab.click();
      });
      await flushPromises();

      const editBtn = container.querySelector('[data-testid="edit-api-btn-api-edit-1"]')
        || container.querySelector('[aria-label="Editar conexión API Edit Target"]');
      expect(editBtn).not.toBeNull();
      await act(async () => {
        editBtn.click();
      });
      await flushPromises();

      await act(async () => {
        setInputValue(document.body.querySelector('#api_name'), 'API Edit Target Renombrada');
      });

      // Primer guardado falla con secreto en error -> jamás aparece en consola ni en pantalla
      await act(async () => {
        document.body.querySelector('[data-testid="submit-api-button"]').click();
      });
      await flushPromises();

      const serializedConsole = JSON.stringify(consoleErrorSpy.mock.calls);
      expect(serializedConsole).not.toContain('LeakGuardKey#555');
      expect(document.body.textContent).not.toContain('LeakGuardKey#555');

      // Segundo guardado exitoso sin capturar nueva api_key -> payload PUT omite api_key
      await act(async () => {
        document.body.querySelector('[data-testid="submit-api-button"]').click();
      });
      await flushPromises();

      const lastPutCall = mockPut.mock.calls[mockPut.mock.calls.length - 1];
      expect(lastPutCall[0]).toBe('/api-connections/api-edit-1');
      expect(lastPutCall[1]).not.toHaveProperty('api_key');
      expect(lastPutCall[1].name).toBe('API Edit Target Renombrada');
    } finally {
      consoleErrorSpy.mockRestore();
    }
  });

  test('P0 RBAC: nunca autoriza por texto SuperAdministrador legacy y distingue sesión caducada, identidad no resuelta, backend caído y permiso denegado', async () => {
    // 1. Texto legacy "SuperAdministrador" sin rol SQL SUPERADMIN ni SERVIDORES_VER falla cerrado
    const spoofed = resolveServidoresPermissions(
      {
        role_legacy: 'SuperAdministrador',
        roles: [{ nombre: 'SuperAdministrador', nivel_jerarquia: 20 }],
        permissions_flat: [],
      },
      false
    );
    expect(spoofed.isSuperAdmin).toBe(false);
    expect(spoofed.canView).toBe(false);

    // 2. Clasificación unitaria de los 4 estados
    expect(classifyServidoresPermissionsError({ response: { status: 401 } }).kind).toBe('session_expired');
    expect(
      classifyServidoresPermissionsError({
        response: { status: 403, data: { detail: { error_code: 'SQL_IDENTITY_UNRESOLVED' } } },
      }).kind
    ).toBe('identity_unresolved');
    expect(
      classifyServidoresPermissionsError({
        response: { status: 403, data: { detail: { error: 'PERMISO_DENEGADO' } } },
      }).kind
    ).toBe('permission_denied');
    expect(
      classifyServidoresPermissionsError({ code: 'ECONNABORTED', message: 'timeout of 15000ms exceeded' }).kind
    ).toBe('backend_unavailable');
    expect(
      classifyServidoresPermissionsError({
        response: { status: 503, data: { detail: { error_code: 'RBAC_BACKEND_UNAVAILABLE' } } },
      }).kind
    ).toBe('backend_unavailable');

    const consoleErrorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
    try {
      // 3. UI: timeout/503 NO muestra falso "Falta SERVIDORES_VER", muestra backend no disponible y permite reintentar
      mockGet.mockReset();
      mockGet.mockRejectedValueOnce({ code: 'ECONNABORTED', message: 'timeout of 15000ms exceeded' });
      mockGet.mockImplementation((url) => {
        if (url === '/auth/me/effective-permissions') {
          return Promise.resolve({
            data: {
              identity_resolved: true,
              usuario_id: 8,
              permissions_flat: ['SERVIDORES_VER', 'SERVIDORES_CREAR'],
              roles: [{ codigo: 'SUPERADMIN', nivel_jerarquia: 100 }],
            },
          });
        }
        if (url === '/integrations-center/connections') {
          return Promise.resolve({ data: { data: [SAMPLE_CONNECTIONS[0]] } });
        }
        if (url === '/vtiger/connections') return Promise.resolve({ data: [] });
        if (url === '/catalogos/sistemas-capacidades') return Promise.resolve({ data: { data: [] } });
        if (url === '/sistema/estructura') return Promise.resolve({ data: { empresas: [] } });
        return Promise.resolve({ data: { data: [] } });
      });

      await act(async () => {
        root.render(<Servidores />);
      });
      await flushPromises();

      expect(container.querySelector('[data-testid="servidores-permissions-error-backend_unavailable"]')).not.toBeNull();
      expect(container.querySelector('[data-testid="servidores-access-denied"]')).toBeNull();
      expect(container.textContent).not.toContain('SERVIDORES_VER');

      // Reintentar recupera acceso legítimo para SUPERADMIN
      const retryBtn = container.querySelector('[data-testid="servidores-retry-permissions-btn"]');
      expect(retryBtn).not.toBeNull();
      await act(async () => {
        retryBtn.click();
      });
      await flushPromises();

      expect(container.querySelector('[data-testid="servidores-page"]')).not.toBeNull();

      // 4. UI: 401 -> sesión caducada (no permiso denegado)
      mockGet.mockReset();
      mockGet.mockRejectedValueOnce({ response: { status: 401, data: { detail: 'Sesión revocada o expirada' } } });
      await act(async () => {
        root.unmount();
      });
      root = createRoot(container);
      await act(async () => {
        root.render(<Servidores />);
      });
      await flushPromises();
      expect(container.querySelector('[data-testid="servidores-permissions-error-session_expired"]')).not.toBeNull();
      expect(container.querySelector('[data-testid="servidores-relogin-btn"]')).not.toBeNull();

      // 5. UI: 403 SQL_IDENTITY_UNRESOLVED -> identidad no resuelta (no permiso denegado)
      mockGet.mockReset();
      mockGet.mockRejectedValueOnce({
        response: { status: 403, data: { detail: { error_code: 'SQL_IDENTITY_UNRESOLVED' } } },
      });
      await act(async () => {
        root.unmount();
      });
      root = createRoot(container);
      await act(async () => {
        root.render(<Servidores />);
      });
      await flushPromises();
      expect(container.querySelector('[data-testid="servidores-permissions-error-identity_unresolved"]')).not.toBeNull();
    } finally {
      consoleErrorSpy.mockRestore();
    }
  });

  test('Macrolote 3/4 SQL alta y edición: selecciona Empresa canónica, Visible en Operaciones inicia en No, guarda sin prueba y preserva datos sin exponer secreto', async () => {
    const rbalamPerms = {
      identity_resolved: true,
      usuario_id: 8,
      permissions_flat: ['SERVIDORES_VER', 'SERVIDORES_CREAR', 'SERVIDORES_EDITAR', 'SERVIDORES_EJECUTAR'],
      roles: [{ codigo: 'SUPERADMIN', nivel_jerarquia: 100 }],
    };

    mockGet.mockImplementation((url) => {
      if (url === '/auth/me/effective-permissions') return Promise.resolve({ data: rbalamPerms });
      if (url === '/integrations-center/connections') {
        return Promise.resolve({
          data: {
            data: [
              {
                ...SAMPLE_CONNECTIONS[0],
                id: 'sql-edit-1',
                name: 'SQL Chihuahua',
                empresa_id: 20,
                EmpresaID: 20,
                visible_en_operaciones: true,
                scope: { empresa_id: 20, sucursales: [{ id: 'SUC-20', nombre: 'Sucursal 20' }] },
              },
            ],
          },
        });
      }
      if (url === '/servers/sql-edit-1') {
        return Promise.resolve({
          data: {
            id: 'sql-edit-1',
            name: 'SQL Chihuahua',
            host: '10.20.0.10',
            port: 1433,
            database: 'DB_CHIH',
            username: 'svc_chih',
            system_type: 'MPRO',
            empresa_id: 20,
            sucursales: ['SUC-20'],
            tipos_movimiento: ['VENTA'],
            categorias: ['CAT-1'],
            departamentos: ['DEP-1'],
            active: true,
            visible_en_operaciones: true,
          },
        });
      }
      if (url === '/catalogos/sistemas/activos') {
        return Promise.resolve({
          data: {
            success: true,
            data: [
              { Codigo: 'MPRO', Descripcion: 'ManagementPro' },
              { Codigo: 'SOFT_ENTERPRISE', Descripcion: 'Soft Enterprise' },
            ],
            permisos: { puede_crear: true, puede_solicitar: false, mostrar_nuevo: true },
          },
        });
      }
      if (url === '/catalogos/sistemas-capacidades') return Promise.resolve({ data: { success: true, data: [] } });
      if (url === '/sistema/estructura-organizacional') {
        return Promise.resolve({
          data: {
            empresas: [
              { id: 10, codigo: 'EMP10', nombre: 'Empresa Chihuahua Norte', unidades_negocio: [], sucursales: [] },
              { id: 20, codigo: 'EMP20', nombre: 'Empresa Dog Haus', unidades_negocio: [], sucursales: [] },
            ],
          },
        });
      }
      if (url === '/vtiger/connections') return Promise.resolve({ data: [] });
      return Promise.resolve({ data: { data: [] } });
    });

    mockPost.mockResolvedValueOnce({ data: { id: 'sql-new-99', name: 'SQL Nuevo SE', system_type: 'SOFT_ENTERPRISE' } });
    mockPut.mockResolvedValueOnce({ data: { success: true, id: 'sql-edit-1' } });

    await act(async () => {
      root.render(<Servidores />);
    });
    await flushPromises();

    // 1. Abrir modal de alta SQL
    await act(async () => {
      container.querySelector('[data-testid="add-server-button"]').click();
    });
    await flushPromises();

    // Valor inicial seguro de Visible en Operaciones debe ser No (false)
    const visBadge = container.querySelector('[data-testid="server-visible-operaciones-value"]');
    const visSwitch = container.querySelector('[data-testid="server-visible-operaciones-switch"]');
    expect(visBadge.textContent).toBe('No');
    expect(visSwitch.getAttribute('aria-checked')).toBe('false');

    // Seleccionar Empresa canónica (Empresa Dog Haus = 20) y tipo Soft Enterprise
    const empresaWrapper = container.querySelector('[data-testid="server-empresa-select"]').parentElement;
    const emp20Btn = empresaWrapper.querySelector('[data-select-item="20"]');
    expect(emp20Btn).not.toBeNull();
    await act(async () => {
      emp20Btn.click();
    });

    const sysWrapper = container.querySelector('[data-testid="system-type-select"]').parentElement;
    const softEntBtn = sysWrapper.querySelector('[data-select-item="SOFT_ENTERPRISE"]');
    expect(softEntBtn).not.toBeNull();
    await act(async () => {
      softEntBtn.click();
    });

    const setInputValue = async (selector, value) => {
      const el = container.querySelector(selector);
      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
      await act(async () => {
        setter.call(el, value);
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
      });
    };

    await setInputValue('[data-testid="server-name-input"]', 'SQL Nuevo SE');
    await setInputValue('[data-testid="server-host-input"]', '10.30.1.50');
    await setInputValue('[data-testid="server-database-input"]', 'SOFT_ENT_DB');
    await setInputValue('[data-testid="server-username-input"]', 'sa_readonly');
    await setInputValue('[data-testid="server-password-input"]', 'SuperSecret#2026');

    // Guardar sin ejecutar prueba de conexión
    await act(async () => {
      container.querySelector('[data-testid="submit-server-button"]').click();
    });
    await flushPromises();

    const postCall = mockPost.mock.calls.find(([u]) => u === '/servers');
    expect(postCall).toBeDefined();
    expect(postCall[1]).toMatchObject({
      name: 'SQL Nuevo SE',
      system_type: 'SOFT_ENTERPRISE',
      empresa_id: 20,
      visible_en_operaciones: false,
      test_before_save: false,
    });
    expect(mockPost.mock.calls.some(([u]) => u === '/servers/test-connection')).toBe(false);

    // 2. Abrir edición de servidor existente y confirmar preservación de empresa, sucursales y visibilidad sin exponer password
    const editBtn = container.querySelector('[data-testid="edit-server-button"]');
    expect(editBtn).not.toBeNull();
    await act(async () => {
      editBtn.click();
    });
    await flushPromises();

    expect(container.querySelector('[data-testid="server-password-input"]').value).toBe('');
    expect(container.querySelector('[data-testid="server-visible-operaciones-value"]').textContent).toBe('Sí');
    expect(container.querySelector('[data-testid="server-empresa-select"]').parentElement.getAttribute('data-select-value')).toBe('20');

    // Cambiar Visible en Operaciones a No y guardar sin tocar password
    await act(async () => {
      container.querySelector('[data-testid="server-visible-operaciones-switch"]').click();
    });
    expect(container.querySelector('[data-testid="server-visible-operaciones-value"]').textContent).toBe('No');

    await act(async () => {
      container.querySelector('[data-testid="submit-server-button"]').click();
    });
    await flushPromises();

    const putCall = mockPut.mock.calls.find(([u]) => u === '/servers/sql-edit-1');
    expect(putCall).toBeDefined();
    expect(putCall[1]).toMatchObject({
      empresa_id: 20,
      sucursales: ['SUC-20'],
      tipos_movimiento: ['VENTA'],
      visible_en_operaciones: false,
    });
    expect(putCall[1]).not.toHaveProperty('password');
  });

  test('Macrolote 3/4 API alta y edición: elige Empresa en alta, Visible en Operaciones inicia en No y persiste asignación operativa', async () => {
    const rbalamPerms = {
      identity_resolved: true,
      usuario_id: 8,
      permissions_flat: ['SERVIDORES_VER', 'SERVIDORES_CREAR', 'SERVIDORES_EDITAR', 'SERVIDORES_EJECUTAR'],
      roles: [{ codigo: 'SUPERADMIN', nivel_jerarquia: 100 }],
    };

    mockGet.mockImplementation((url) => {
      if (url === '/auth/me/effective-permissions') return Promise.resolve({ data: rbalamPerms });
      if (url === '/integrations-center/connections') return Promise.resolve({ data: { data: [] } });
      if (url === '/catalogos/sistemas/activos') {
        return Promise.resolve({
          data: {
            success: true,
            data: [{ Codigo: 'SOFT_ENTERPRISE', Descripcion: 'Soft Enterprise' }],
            permisos: { puede_crear: true, puede_solicitar: false, mostrar_nuevo: true },
          },
        });
      }
      if (url === '/catalogos/sistemas-capacidades') return Promise.resolve({ data: { success: true, data: [] } });
      if (url === '/sistema/estructura-organizacional') {
        return Promise.resolve({
          data: {
            empresas: [
              { id: 15, codigo: 'EMP15', nombre: 'Empresa Chihuahua Centro', unidades_negocio: [], sucursales: [] },
            ],
          },
        });
      }
      if (url === '/vtiger/connections') return Promise.resolve({ data: [] });
      return Promise.resolve({ data: { data: [] } });
    });

    mockPost.mockImplementation((url) => {
      if (url === '/api-connections') {
        return Promise.resolve({ data: { success: true, data: { id: 'api-new-15' } } });
      }
      if (url === '/api-connections/api-new-15/assignments') {
        return Promise.resolve({ data: { success: true } });
      }
      return Promise.resolve({ data: { success: true } });
    });

    await act(async () => {
      root.render(<Servidores />);
    });
    await flushPromises();

    // Ir a pestaña Conexiones API y abrir modal de alta
    const apiTabBtn = Array.from(container.querySelectorAll('button[role="tab"]'))
      .find((btn) => btn.textContent.includes('Conexiones API'));
    expect(apiTabBtn).not.toBeNull();
    await act(async () => {
      apiTabBtn.click();
    });
    await flushPromises();
    await act(async () => {
      container.querySelector('[data-testid="add-api-button"]').click();
    });
    await flushPromises();

    // Visible en Operaciones inicia en No (false)
    expect(container.querySelector('[data-testid="api-visible-operaciones-value"]').textContent).toBe('No');
    expect(container.querySelector('[data-testid="api-visible-operaciones-switch"]').getAttribute('aria-checked')).toBe('false');

    // Activar Visible en Operaciones a Sí y seleccionar Empresa 15 y sistema Soft Enterprise
    await act(async () => {
      container.querySelector('[data-testid="api-visible-operaciones-switch"]').click();
    });
    expect(container.querySelector('[data-testid="api-visible-operaciones-value"]').textContent).toBe('Sí');

    const empApiWrapper = container.querySelector('[data-testid="api-create-empresa-select"]').parentElement;
    await act(async () => {
      empApiWrapper.querySelector('[data-select-item="15"]').click();
    });

    const sysApiWrapper = container.querySelector('[data-testid="api-system-type-select"]').parentElement;
    await act(async () => {
      sysApiWrapper.querySelector('[data-select-item="SOFT_ENTERPRISE"]').click();
    });

    const setInputValue = async (selector, value) => {
      const el = container.querySelector(selector);
      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
      await act(async () => {
        setter.call(el, value);
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
      });
    };
    await setInputValue('#api_name', 'API Chihuahua SE');
    await setInputValue('#api_url', 'https://api-chih.example.com/query');
    await setInputValue('#api_key', 'ApiSecret-999');

    await act(async () => {
      container.querySelector('[data-testid="submit-api-button"]').click();
    });
    await flushPromises();

    const apiCreateCall = mockPost.mock.calls.find(([u]) => u === '/api-connections');
    expect(apiCreateCall).toBeDefined();
    expect(apiCreateCall[1]).toMatchObject({
      name: 'API Chihuahua SE',
      url: 'https://api-chih.example.com/query',
      tipo: 'SOFT_ENTERPRISE',
      visible_en_operaciones: true,
    });

    const assignCall = mockPost.mock.calls.find(([u]) => u === '/api-connections/api-new-15/assignments');
    expect(assignCall).toBeDefined();
    expect(assignCall[1]).toMatchObject({
      empresa_id: 15,
      rol_conexion: 'VENTAS_DIA_API_LOCAL',
    });
  });
});
