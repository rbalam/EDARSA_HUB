import React, { act } from 'react';
import { createRoot } from 'react-dom/client';

jest.mock('@/lib/utils', () => ({ cn: (...args) => args.filter(Boolean).join(' ') }), { virtual: true });
jest.mock('@/components/ui/input', () => ({
  Input: (props) => <input {...props} />,
}), { virtual: true });

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPut = jest.fn();
jest.mock('../../lib/api', () => ({
  __esModule: true,
  default: {
    get: (...args) => mockGet(...args),
    post: (...args) => mockPost(...args),
    put: (...args) => mockPut(...args),
  },
}));

const mockToastSuccess = jest.fn();
const mockToastError = jest.fn();
jest.mock('sonner', () => ({
  toast: {
    success: (...args) => mockToastSuccess(...args),
    error: (...args) => mockToastError(...args),
  },
}));

jest.mock('../../services/logger', () => ({
  __esModule: true,
  default: {
    error: jest.fn(),
    warn: jest.fn(),
    info: jest.fn(),
  },
}));

import RhAsistencia, { VALIDAR_ASISTENCIA_PERMISSION } from './RhAsistencia';

const SUCURSALES = [
  { SucursalID: 1, Nombre_Sucursal: 'Sucursal Norte' },
  { SucursalID: 2, Nombre_Sucursal: 'Sucursal Sur' },
  { SucursalID: 3, Nombre_Sucursal: 'Sucursal Centro' },
];

const COLABORADORES = [
  { ColaboradorID: 101, Nombre_Completo: 'Ana Perez', SucursalID: 1, Nombre_Sucursal: 'Sucursal Norte' },
  { ColaboradorID: 102, Nombre_Completo: 'Luis Gomez', SucursalID: 2, Nombre_Sucursal: 'Sucursal Sur' },
];

const ASISTENCIAS = [
  {
    CheckID: 501,
    ColaboradorID: 101,
    Nombre_Completo: 'Ana Perez',
    SucursalID: 1,
    Nombre_Sucursal: 'Sucursal Norte',
    Puesto: 'Cajera',
    Tipo_Registro: 'Entrada',
    FechaHora: '2026-12-08T08:05:00',
    Geolocalizacion: '20.967370, -89.592586',
    Validado_Gerencia: false,
  },
  {
    CheckID: 502,
    ColaboradorID: 102,
    Nombre_Completo: 'Luis Gomez',
    SucursalID: 2,
    Nombre_Sucursal: 'Sucursal Sur',
    Puesto: 'Mesero',
    Tipo_Registro: 'Salida',
    FechaHora: '2026-12-08T17:10:00',
    Geolocalizacion: null,
    Validado_Gerencia: true,
  },
];

const mockStandardGets = ({
  permissionsFlat = [VALIDAR_ASISTENCIA_PERMISSION],
  scope = { tiene_acceso_global: true, sucursales_por_server: {} },
  asistencias = ASISTENCIAS,
  colaboradores = COLABORADORES,
  permissionsReject = false,
  asistenciasReject = null,
} = {}) => {
  mockGet.mockImplementation((url) => {
    if (url === '/auth/me/effective-permissions') {
      if (permissionsReject) {
        return Promise.reject(new Error('Network error'));
      }
      return Promise.resolve({
        data: {
          permissions_flat: permissionsFlat,
          scope,
        },
      });
    }
    if (url === '/rrhh/colaboradores') {
      return Promise.resolve({
        data: { colaboradores },
      });
    }
    if (url === '/rrhh/asistencia') {
      if (asistenciasReject) {
        return Promise.reject(asistenciasReject);
      }
      return Promise.resolve({
        data: {
          asistencias,
          total: asistencias.length,
          page: 1,
          limit: 50,
        },
      });
    }
    return Promise.resolve({ data: {} });
  });
};

const setNativeValue = (element, value) => {
  const proto = Object.getPrototypeOf(element);
  const descriptor = Object.getOwnPropertyDescriptor(proto, 'value');
  if (descriptor && descriptor.set) {
    descriptor.set.call(element, value);
  } else {
    element.value = value;
  }
  element.dispatchEvent(new Event('input', { bubbles: true }));
  element.dispatchEvent(new Event('change', { bubbles: true }));
};

let host;
let root;

beforeEach(() => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  mockGet.mockReset();
  mockPost.mockReset();
  mockPut.mockReset();
  mockToastSuccess.mockReset();
  mockToastError.mockReset();
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

test('renders attendance table, summary counts, and RBAC validation action when user has recursos_humanos.VALIDAR', async () => {
  mockStandardGets({ permissionsFlat: [VALIDAR_ASISTENCIA_PERMISSION] });

  await act(async () => {
    root.render(<RhAsistencia sucursales={SUCURSALES} />);
  });

  expect(host.querySelector('[data-testid="asistencia-table"]')).not.toBeNull();
  expect(host.textContent).toContain('Ana Perez');
  expect(host.textContent).toContain('Luis Gomez');
  expect(host.textContent).toContain('Sucursal Norte');
  expect(host.textContent).toContain('Entrada');
  expect(host.textContent).toContain('Salida');
  expect(host.querySelector('[data-testid="asistencia-validar-btn-501"]')).not.toBeNull();
  expect(host.querySelector('[data-testid="asistencia-validar-btn-502"]')).toBeNull();
  expect(host.querySelector('[data-testid="asistencia-rbac-readonly-notice"]')).toBeNull();
});

test('fails closed and hides validation button when user lacks recursos_humanos.VALIDAR or permissions endpoint fails', async () => {
  mockStandardGets({ permissionsFlat: ['recursos_humanos.VER'] });

  await act(async () => {
    root.render(<RhAsistencia sucursales={SUCURSALES} />);
  });

  expect(host.querySelector('[data-testid="asistencia-validar-btn-501"]')).toBeNull();
  expect(host.querySelector('[data-testid="asistencia-rbac-readonly-notice"]')).not.toBeNull();
  expect(host.textContent).toContain('recursos_humanos.VALIDAR');

  mockGet.mockReset();
  mockStandardGets({ permissionsReject: true });
  await act(async () => {
    root.unmount();
    root = createRoot(host);
    root.render(<RhAsistencia sucursales={SUCURSALES} />);
  });

  expect(host.querySelector('[data-testid="asistencia-validar-btn-501"]')).toBeNull();
  expect(host.querySelector('[data-testid="asistencia-rbac-readonly-notice"]')).not.toBeNull();
});

test('restricts visible branch options to effective multi-sucursal scope when user is not global', async () => {
  mockStandardGets({
    permissionsFlat: [],
    scope: {
      tiene_acceso_global: false,
      sucursales_por_server: { srv1: [1, '3'] },
    },
  });

  await act(async () => {
    root.render(<RhAsistencia sucursales={SUCURSALES} />);
  });

  const select = host.querySelector('[data-testid="asistencia-filter-sucursal"]');
  const optionTexts = Array.from(select.querySelectorAll('option')).map((o) => o.textContent);
  expect(optionTexts).toContain('Sucursal Norte');
  expect(optionTexts).toContain('Sucursal Centro');
  expect(optionTexts).not.toContain('Sucursal Sur');
});

test('blocks invalid date range (fecha_desde > fecha_hasta) with clear Spanish error message', async () => {
  mockStandardGets();

  await act(async () => {
    root.render(<RhAsistencia sucursales={SUCURSALES} />);
  });

  const desde = host.querySelector('[data-testid="asistencia-filter-fecha-desde"]');
  const hasta = host.querySelector('[data-testid="asistencia-filter-fecha-hasta"]');
  await act(async () => {
    setNativeValue(desde, '2026-12-10');
  });
  await act(async () => {
    setNativeValue(hasta, '2026-12-05');
  });

  const errorBanner = host.querySelector('[data-testid="asistencia-error-banner"]');
  expect(errorBanner).not.toBeNull();
  expect(errorBanner.textContent).toContain('La fecha inicial no puede ser mayor que la fecha final');
});

test('registers attendance via POST /rrhh/asistencia and handles denied geolocation gracefully', async () => {
  mockStandardGets();
  mockPost.mockResolvedValueOnce({
    data: { success: true, message: 'Asistencia registrada', check_id: 999 },
  });

  const origGeo = navigator.geolocation;
  Object.defineProperty(navigator, 'geolocation', {
    configurable: true,
    value: {
      getCurrentPosition: (_ok, err) => err({ code: 1 }),
    },
  });

  try {
    await act(async () => {
      root.render(<RhAsistencia sucursales={SUCURSALES} />);
    });

    await act(async () => {
      host.querySelector('[data-testid="asistencia-nuevo-btn"]').click();
    });
    expect(host.querySelector('[data-testid="asistencia-modal-registro"]')).not.toBeNull();

    // Trigger denied geolocation -> should inform user without blocking submission
    await act(async () => {
      host.querySelector('[data-testid="asistencia-geo-btn"]').click();
    });
    expect(host.querySelector('[data-testid="asistencia-geo-status"]').textContent).toContain(
      'Permiso de ubicación denegado'
    );

    const colabSelect = host.querySelector('[data-testid="asistencia-form-colaborador"]');
    await act(async () => {
      setNativeValue(colabSelect, '101');
    });
    await act(async () => {
      host.querySelector('[data-testid="asistencia-tipo-salida"]').click();
    });
    await act(async () => {
      host.querySelector('[data-testid="asistencia-submit-btn"]').click();
    });

    expect(mockPost).toHaveBeenCalledWith('/rrhh/asistencia', {
      colaborador_id: 101,
      tipo_registro: 'Salida',
    });
    expect(mockToastSuccess).toHaveBeenCalledWith(expect.stringContaining('#999'));
    expect(host.querySelector('[data-testid="asistencia-modal-registro"]')).toBeNull();
  } finally {
    Object.defineProperty(navigator, 'geolocation', {
      configurable: true,
      value: origGeo,
    });
  }
});

test('executes gerencial validation via PUT /rrhh/asistencia/{check_id}/validar after confirmation', async () => {
  mockStandardGets({ permissionsFlat: [VALIDAR_ASISTENCIA_PERMISSION] });
  mockPut.mockResolvedValueOnce({
    data: { success: true, message: 'Asistencia validada' },
  });

  await act(async () => {
    root.render(<RhAsistencia sucursales={SUCURSALES} />);
  });

  await act(async () => {
    host.querySelector('[data-testid="asistencia-validar-btn-501"]').click();
  });
  expect(host.querySelector('[data-testid="asistencia-modal-validar"]')).not.toBeNull();
  expect(host.textContent).toContain('#501');

  await act(async () => {
    host.querySelector('[data-testid="asistencia-confirmar-validar-btn"]').click();
  });

  expect(mockPut).toHaveBeenCalledWith('/rrhh/asistencia/501/validar');
  expect(mockToastSuccess).toHaveBeenCalledWith(expect.stringContaining('#501'));
  expect(host.querySelector('[data-testid="asistencia-modal-validar"]')).toBeNull();
});

test('shows Spanish error banner and retry button when GET /rrhh/asistencia returns HTTP 403', async () => {
  mockStandardGets({
    asistenciasReject: {
      response: { status: 403, data: { detail: 'Sucursal fuera de alcance RH' } },
    },
  });

  await act(async () => {
    root.render(<RhAsistencia sucursales={SUCURSALES} />);
  });

  const banner = host.querySelector('[data-testid="asistencia-error-banner"]');
  expect(banner).not.toBeNull();
  expect(banner.textContent).toContain('Sucursal fuera de alcance RH');
  expect(host.querySelector('[data-testid="asistencia-retry-btn"]')).not.toBeNull();
});
