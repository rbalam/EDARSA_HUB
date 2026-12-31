import React, { act } from 'react';
import { createRoot } from 'react-dom/client';

jest.mock('@/lib/utils', () => ({ cn: (...args) => args.filter(Boolean).join(' ') }), { virtual: true });

const mockGet = jest.fn();
jest.mock('../../lib/api', () => ({
  __esModule: true,
  default: {
    get: (...args) => mockGet(...args),
  },
}));

import FinanzasDecisionPago from './FinanzasDecisionPago';

const dashboardPayload = {
  resumen: {
    saldo_cxp: 150000,
    comprometido: 45000,
    autorizado: 20000,
    limite_pago_efectivo: 80000,
    disponible_para_comprometer: 35000,
    disponible_para_autorizar: 60000,
  },
  periodo_referencia: {
    fecha_inicio: '2026-11-01',
    fecha_fin: '2026-11-30',
    meses_considerados: 1,
    aplicado_como_limite: false,
  },
};

const makeProps = (overrides = {}) => ({
  unidadesNegocio: [{ id: 'UN-1', nombre: 'ORIGEN' }],
  selectedUnidad: '',
  loadingUnidades: false,
  onUnidadChange: jest.fn(),
  onAbrirCxp: jest.fn(),
  canApplyPeriodOverride: true,
  formatCurrency: (v) => `MXN ${Number(v || 0).toFixed(2)}`,
  ...overrides,
});

let host;
let root;

beforeEach(() => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  mockGet.mockReset();
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

test('renders dashboard without ReferenceError crash and shows canonical AUT_TES_PAGOS notice', async () => {
  mockGet.mockResolvedValueOnce({ data: dashboardPayload });

  await act(async () => {
    root.render(<FinanzasDecisionPago {...makeProps()} />);
  });

  expect(host.textContent).toContain('Tablero de Decisión de Pago');
  expect(host.textContent).toContain('MXN 150000.00');
  expect(host.textContent).toContain('MXN 45000.00');
  expect(host.textContent).toContain('MXN 20000.00');
  expect(host.textContent).toContain('AUT_TES_PAGOS');
});

test('renders empty fallback cleanly without crashing when dashboard is empty', async () => {
  mockGet.mockResolvedValueOnce({ data: null });

  await act(async () => {
    root.render(<FinanzasDecisionPago {...makeProps()} />);
  });

  expect(host.textContent).toContain('Sin CxP disponible');
});

test('renders interactive obligacionesSection and triggers navigation back to Consulta CxP', async () => {
  mockGet.mockResolvedValueOnce({ data: dashboardPayload });
  const props = makeProps({
    obligacionesSection: (
      <div data-testid="mock-obligaciones-workspace">
        Obligaciones interactivas CxP
      </div>
    ),
  });

  await act(async () => {
    root.render(<FinanzasDecisionPago {...props} />);
  });

  expect(host.querySelector('[data-testid="decision-pago-obligaciones-section"]')).not.toBeNull();
  expect(host.querySelector('[data-testid="mock-obligaciones-workspace"]')).not.toBeNull();
  expect(host.textContent).toContain('segregación de funciones');

  const abrirBtn = Array.from(host.querySelectorAll('button')).find((btn) =>
    btn.textContent.includes('Ver Cuentas por Pagar')
  );
  expect(abrirBtn).not.toBeNull();
  await act(async () => abrirBtn.click());
  expect(props.onAbrirCxp).toHaveBeenCalledTimes(1);
});

test('renders P1 presupuesto y fondos availability blocks and triggers Tesoreria CxP navigation', async () => {
  const onAbrirTesoreriaCxp = jest.fn();
  mockGet.mockResolvedValueOnce({
    data: {
      ...dashboardPayload,
      disponibilidad_presupuestal: {
        estado: 'DISPONIBLE',
        resumen: { presupuestado: 200000, disponible: 155000 },
      },
      disponibilidad_fondos: {
        estado: 'SUFICIENTE',
        resumen: { saldo_bancario_vigente: 300000, fondos_disponibles_netos: 280000 },
      },
    },
  });

  await act(async () => {
    root.render(
      <FinanzasDecisionPago {...makeProps({ onAbrirTesoreriaCxp })} />
    );
  });

  expect(host.querySelector('[data-testid="decision-pago-disponibilidad-p1"]')).not.toBeNull();
  expect(host.textContent).toContain('Disponibilidad Presupuestal (DISPONIBLE)');
  expect(host.textContent).toContain('MXN 155000.00');
  expect(host.textContent).toContain('Disponibilidad de Fondos (SUFICIENTE)');
  expect(host.textContent).toContain('MXN 280000.00');

  const tesBtn = Array.from(host.querySelectorAll('button')).find((btn) =>
    btn.textContent.includes('Tesorería CxP')
  );
  expect(tesBtn).not.toBeNull();
  await act(async () => tesBtn.click());
  expect(onAbrirTesoreriaCxp).toHaveBeenCalledTimes(1);
});
