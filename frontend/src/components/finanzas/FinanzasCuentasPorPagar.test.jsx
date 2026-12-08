import React, { act } from 'react';
import { createRoot } from 'react-dom/client';

jest.mock('@/lib/utils', () => ({ cn: (...args) => args.filter(Boolean).join(' ') }), { virtual: true });

import FinanzasCuentasPorPagar from './FinanzasCuentasPorPagar';

const invoice = {
  factura_id: 'INV-1',
  folio_entrada: 'ENT-1',
  folio_factura: 'FAC-1',
  fecha_entrada: '2026-11-01T10:00:00',
  fecha_vencimiento: '2026-12-01',
  dias_vencida: 6,
  referencia: 'REF-1',
  empresa_nombre: 'ORIGEN',
  sucursal_nombre: 'ORIGEN',
  moneda: 'MXN',
  importe_original: 1250,
  monto_pagado: 500,
  saldo: 750,
  estado_financiero: 'VENCIDA',
  estado_fiscal: 'SIN_CFDI_VINCULADO',
  decision_pago: false,
  fuente: 'MPRO',
};
const provider = {
  proveedor_id: 'PROV-1',
  proveedor_nombre: 'Proveedor Uno',
  proveedor_rfc: 'RFC-1',
  sucursal: 'ORIGEN',
  facturas: [invoice],
  cantidad_facturas: 1,
  cantidad_vencidas: 1,
  subtotal_importe: 1250,
  subtotal_pagado: 500,
  subtotal_saldo: 750,
};
const category = {
  tipo: 'A',
  nombre: 'Alimentos',
  proveedores: [provider],
  cantidad_facturas: 1,
  cantidad_vencidas: 1,
  subtotal_saldo: 750,
};
const makeProps = (overrides = {}) => ({
  cxpData: {
    proveedores: [{ proveedor_id: 'A', facturas: [invoice] }],
    ultima_sincronizacion: '2026-12-04 04:30:06',
    totales: {
      total_proveedores: 1,
      total_facturas: 1,
      cantidad_facturas: 1,
      cantidad_vencidas: 1,
      total_importe: 1250,
      total_pagado: 500,
      total_saldo: 750,
      total_a_pagar: 0,
    },
  },
  cxpResumen: {
    ultima_sincronizacion: '2026-12-04 04:30:06',
    resumen: { total_facturas: 1, total_saldo: 750, total_pagado: 500, ultima_sincronizacion: '2026-12-04 04:30:06' },
    antiguedad: {
      corriente: { monto: 0, cantidad: 0 },
      vencidas_1_30: { monto: 750, cantidad: 1 },
      vencidas_31_60: { monto: 0, cantidad: 0 },
      vencidas_61_90: { monto: 0, cantidad: 0 },
      vencidas_90_plus: { monto: 0, cantidad: 0 },
    },
  },
  cxpProveedores: [provider],
  cxpSucursales: [],
  unidadesNegocio: [{ id: 'UN-1', nombre: 'Unidad Uno' }, { id: 'UN-2', nombre: 'Unidad Dos' }],
  selectedUnidad: '',
  loadingUnidades: false,
  userPermissions: { canSeeAll: true, allowedSucursales: [] },
  cxpFiltroSucursal: '',
  cxpFiltroProveedor: '',
  cxpBusquedaProveedor: '',
  cxpFechaCorte: '',
  cxpSoloVencidas: false,
  cxpSoloDecision: false,
  cxpExpandidos: { 'A_Proveedor Uno': true },
  cxpCategoriasExpandidas: { A: true },
  cxpVistaMode: 'categorias',
  savingDecision: null,
  loading: false,
  onUnidadChange: jest.fn(),
  onFechaCorteChange: jest.fn(),
  onFiltroSucursalChange: jest.fn(),
  onBusquedaProveedorChange: jest.fn(),
  onFiltroProveedorSelect: jest.fn(),
  onLimpiarFiltroProveedor: jest.fn(),
  onSoloVencidasChange: jest.fn(),
  onSoloDecisionChange: jest.fn(),
  onFiltrar: jest.fn(),
  onExportarCSV: jest.fn(),
  onMarcarTodasVencidas: jest.fn(),
  onDesmarcarTodas: jest.fn(),
  onExpandirTodos: jest.fn(),
  onColapsarTodos: jest.fn(),
  onVistaModeChange: jest.fn(),
  onToggleCategoria: jest.fn(),
  onToggleProveedor: jest.fn(),
  onDecisionPago: jest.fn(),
  onAutorizarDecisionPago: jest.fn(),
  onTogglePagoProveedor: jest.fn(),
  onIrADecisionPago: jest.fn(),
  formatCurrency: (value) => `MXN ${Number(value).toFixed(2)}`,
  reagruparCxPPorProveedores: () => [category],
  consultationOnly: true,
  ...overrides,
});

let host;
let root;
beforeEach(() => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});
const render = async (overrides) => act(async () => root.render(<FinanzasCuentasPorPagar {...makeProps(overrides)} />));

test('read only renders query data, partial payments, separated states and hides payment actions', async () => {
  await render();
  expect(host.textContent).toContain('Proveedor Uno');
  expect(host.textContent).toContain('FAC-1');
  expect(host.textContent).toContain('2026-12-01');
  expect(host.textContent).toContain('MXN 500.00');
  expect(host.textContent).toContain('MXN 750.00');
  expect(host.textContent).toContain('1-30 días');
  expect(host.textContent).toContain('Vencida');
  expect(host.textContent).toContain('Fiscal: Sin CFDI');
  expect(host.textContent).toContain('2026-12-04 04:30:06');
  expect(host.querySelector('[data-testid=cxp-acciones-masivas]')).toBeNull();
  expect(host.querySelector('[data-testid=cxp-solo-decision]')).toBeNull();
  expect(host.querySelector('[data-testid^=pagar-header-]')?.className).toContain('hidden');
  expect(Array.from(host.querySelectorAll('th')).find((cell) => cell.textContent.includes('Importe a Pagar'))?.className).toContain('hidden');
  expect(host.textContent).not.toContain('TOTAL A PAGAR');
  expect(host.querySelector('[data-testid=cxp-exportar-btn]').getAttribute('aria-label')).toBe('Exportar cuentas por pagar a CSV');
});

test('unit/date filters, navigation to decision de pago and query/export actions remain available', async () => {
  const props = makeProps();
  await act(async () => root.render(<FinanzasCuentasPorPagar {...props} />));
  const unit = host.querySelector('[data-testid=cxp-unidad-select]');
  await act(async () => {
    unit.value = 'UN-2';
    unit.dispatchEvent(new Event('change', { bubbles: true }));
  });
  expect(props.onUnidadChange).toHaveBeenCalledWith('UN-2');
  const date = host.querySelector('[data-testid=cxp-fecha-corte]');
  const setInputValue = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
  await act(async () => {
    setInputValue.call(date, '2026-12-01');
    date.dispatchEvent(new Event('input', { bubbles: true }));
    date.dispatchEvent(new Event('change', { bubbles: true }));
  });
  expect(props.onFechaCorteChange).toHaveBeenCalledWith('2026-12-01');
  await act(async () => host.querySelector('[data-testid=cxp-filtrar-btn]').click());
  await act(async () => host.querySelector('[data-testid=cxp-exportar-btn]').click());
  await act(async () => host.querySelector('[data-testid=cxp-ir-decision-pago-btn]').click());
  expect(props.onFiltrar).toHaveBeenCalledTimes(1);
  expect(props.onExportarCSV).toHaveBeenCalledTimes(1);
  expect(props.onIrADecisionPago).toHaveBeenCalledTimes(1);
});

test('opens and closes read-only document detail modal with canonical fields', async () => {
  await render();
  const detailBtn = host.querySelector('[data-testid="cxp-ver-detalle-INV-1"]');
  expect(detailBtn).not.toBeNull();
  await act(async () => detailBtn.click());
  const modal = host.querySelector('[data-testid="cxp-detalle-modal"]');
  expect(modal).not.toBeNull();
  expect(modal.textContent).toContain('Detalle Documental CxP');
  expect(modal.textContent).toContain('ENT-1');
  expect(modal.textContent).toContain('MXN 500.00');
  expect(modal.textContent).toContain('MXN 750.00');
  await act(async () => host.querySelector('[data-testid="cxp-detalle-cerrar-btn"]').click());
  expect(host.querySelector('[data-testid="cxp-detalle-modal"]')).toBeNull();
});

test('empty state keeps query controls and reports no invoices', async () => {
  await render({ cxpData: { proveedores: [] }, cxpResumen: { antiguedad: {} } });
  expect(host.textContent).toContain('No hay facturas pendientes con los filtros seleccionados');
  expect(host.querySelector('[data-testid=cxp-unidad-select]')).not.toBeNull();
  expect(host.querySelector('[data-testid=cxp-exportar-btn]')).not.toBeNull();
});
