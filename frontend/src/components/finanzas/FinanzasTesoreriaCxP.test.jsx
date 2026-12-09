import React, { act } from 'react';
import { createRoot } from 'react-dom/client';

jest.mock('@/lib/utils', () => ({ cn: (...args) => args.filter(Boolean).join(' ') }), { virtual: true });

const mockGet = jest.fn();
const mockPost = jest.fn();
jest.mock('../../lib/api', () => ({
  __esModule: true,
  default: {
    get: (...args) => mockGet(...args),
    post: (...args) => mockPost(...args),
  },
}));

import FinanzasTesoreriaCxP from './FinanzasTesoreriaCxP';

function mockWorkspaceResponses() {
  mockGet.mockImplementation((url) => {
    if (url.includes('/tesoreria/disponibilidad')) {
      return Promise.resolve({
        data: {
          presupuesto: {
            estado: 'DISPONIBLE',
            resumen: { presupuestado: 100000, comprometido_cxp: 20000, disponible: 80000 },
          },
          fondos: {
            estado: 'SUFICIENTE',
            resumen: { saldo_bancario_vigente: 150000, programado_cola_cxp: 10000, fondos_disponibles_netos: 140000 },
          },
        },
      });
    }
    if (url.includes('/tesoreria/cuentas-autorizadas')) {
      return Promise.resolve({
        data: {
          cuentas_origen_empresa: [
            {
              cuenta_bancaria_id: 11,
              alias: 'BBVA Operativa',
              banco: 'BBVA',
              numero_cuenta_enmascarado: '****2345',
              unidad_codigo: 'ORIGEN',
              saldo_vigente: 150000,
              autorizada_para_pago: true,
            },
          ],
          cuentas_destino_proveedor: [],
          formas_pago_sat: [{ forma_pago_id: 3, clave: '03', descripcion: 'Transferencia electrónica' }],
        },
      });
    }
    if (url.includes('/tesoreria/scheduler-estado')) {
      return Promise.resolve({
        data: {
          frescura_ok: true,
          pausa_estado: 'ACTIVO',
          ultima_sincronizacion: '2026-12-08 04:30:07',
          filas_sincronizadas: 3124,
        },
      });
    }
    if (url.includes('/tesoreria/priorizacion')) {
      return Promise.resolve({
        data: {
          obligaciones: [
            {
              factura_id: 'CXP_111',
              folio_factura: 'FAC-900',
              proveedor_nombre: 'Proveedor Crítico',
              unidad_codigo: 'ORIGEN',
              saldo: 25000,
              prioridad: 'CRITICA',
              puntaje_prioridad: 95,
              estado_autorizacion_pago: 'AUTORIZADO',
              bloqueos_financieros: [],
            },
          ],
        },
      });
    }
    if (url.includes('/tesoreria/programacion')) {
      return Promise.resolve({
        data: {
          ordenes: [
            {
              pago_origen_queue_id: 50,
              folio_factura: 'FAC-900',
              proveedor_nombre: 'Proveedor Crítico',
              fecha_programada: '2026-12-10',
              importe_programado: 25000,
              estado_envio: 'PENDIENTE',
              intentos: 0,
            },
          ],
        },
      });
    }
    if (url.includes('/tesoreria/conciliacion')) {
      return Promise.resolve({
        data: {
          resumen: {
            financiera_total: 1,
            financiera_discrepancias: 0,
            bancaria_total: 0,
            bancaria_discrepancias: 0,
            bancaria_monto_confirmado: 0,
            fiscal_total: 1,
            fiscal_discrepancias: 1,
          },
        },
      });
    }
    if (url.includes('/tesoreria/excepciones')) {
      return Promise.resolve({
        data: {
          resumen: { total: 1, bloqueantes: 1, advertencias: 0 },
          excepciones: [
            {
              codigo: 'PRESUPUESTO_NO_CONFIGURADO',
              severidad: 'BLOQUEANTE',
              dominio: 'PRESUPUESTOS',
              mensaje: 'Sin presupuesto configurado.',
            },
          ],
        },
      });
    }
    if (url.includes('/tesoreria/trazabilidad/')) {
      return Promise.resolve({
        data: {
          cadena_trazabilidad: {
            decisiones: [{ decision_pago_id: 1 }],
            autorizaciones: [{ autorizacion_id: 2 }],
            cola_programacion: [{ pago_origen_queue_id: 50 }],
            pagos_confirmados: [],
            documentos_fiscales: [],
          },
        },
      });
    }
    return Promise.resolve({ data: {} });
  });
}

let host;
let root;

beforeEach(() => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  mockGet.mockReset();
  mockPost.mockReset();
  mockWorkspaceResponses();
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

test('renders disponibilidad presupuestal, fondos enmascarados y estado de scheduler', async () => {
  await act(async () => {
    root.render(
      <FinanzasTesoreriaCxP
        unidadesNegocio={[{ id: 'UN-1', nombre: 'ORIGEN' }]}
        canEdit={true}
        canAdmin={true}
        formatCurrency={(v) => `MXN ${Number(v || 0).toFixed(2)}`}
      />
    );
  });

  expect(host.textContent).toContain('Tesorería de Obligaciones CxP');
  expect(host.textContent).toContain('MXN 80000.00');
  expect(host.textContent).toContain('MXN 140000.00');
  expect(host.textContent).toContain('****2345');
  expect(host.textContent).toContain('Fresco y Activo');
  expect(host.textContent).toContain('3124 filas');
});

test('gates confirmacion efectiva form when user lacks FINANZAS_ADMINISTRAR', async () => {
  await act(async () => {
    root.render(<FinanzasTesoreriaCxP canEdit={true} canAdmin={false} />);
  });

  const tabBtn = Array.from(host.querySelectorAll('button[role="tab"]')).find((b) =>
    b.textContent.includes('Confirmación de Pagos')
  );
  await act(async () => tabBtn.click());

  expect(host.textContent).toContain('FINANZAS_ADMINISTRAR');
  expect(host.querySelector('#conf-ref')).toBeNull();
});

test('navigates to priorizacion, conciliacion y excepciones/trazabilidad', async () => {
  await act(async () => {
    root.render(<FinanzasTesoreriaCxP canEdit={true} canAdmin={true} />);
  });

  const progTab = Array.from(host.querySelectorAll('button[role="tab"]')).find((b) =>
    b.textContent.includes('Priorización y Programación')
  );
  await act(async () => progTab.click());
  expect(host.textContent).toContain('CRITICA (95)');
  expect(host.textContent).toContain('FAC-900');

  const concTab = Array.from(host.querySelectorAll('button[role="tab"]')).find((b) =>
    b.textContent.includes('Conciliación 3 Vías')
  );
  await act(async () => concTab.click());
  expect(host.textContent).toContain('Fiscal (CFDI / PPD Pagos 2.0)');

  const excTab = Array.from(host.querySelectorAll('button[role="tab"]')).find((b) =>
    b.textContent.includes('Excepciones y Trazabilidad')
  );
  await act(async () => excTab.click());
  expect(host.textContent).toContain('PRESUPUESTO_NO_CONFIGURADO');
});

test('navigates to P3 Ciclo de Pagos y Conciliacion 11 Dominios tab and preserves RBAC gates', async () => {
  const prevImpl = mockGet.getMockImplementation();
  mockGet.mockImplementation((url) => {
    if (url.includes('/conciliacion-integral')) {
      return Promise.resolve({
        data: {
          resumen: {
            total_dominios: 11,
            dominios_disponibles: 11,
            dominios_conciliados: 11,
            dominios_con_discrepancias: 0,
            total_discrepancias: 0,
            discrepancias_criticas: 0,
            pagos_efectivos_confirmados: 1,
            monto_pagos_efectivos: 12000,
            instrucciones_enviadas_no_efectivas: 0,
            monto_instrucciones_no_efectivas: 0,
          },
          dominios: [{ dominio: 'PAGOS', estado: 'CONCILIADO', registros_evaluados: 1, discrepancias: 0 }],
          hallazgos: [],
        },
      });
    }
    return prevImpl(url);
  });

  await act(async () => {
    root.render(
      <FinanzasTesoreriaCxP
        unidadesNegocio={[{ id: 'UN-1', nombre: 'ORIGEN' }]}
        canEdit={true}
        canAdmin={false}
        formatCurrency={(v) => 'MXN ' + Number(v || 0).toFixed(2)}
      />
    );
  });

  const p3Tab = Array.from(host.querySelectorAll('button[role="tab"]')).find((b) =>
    b.textContent.includes('Ciclo de Pagos y Conciliación 11 Dominios')
  );
  expect(p3Tab).toBeTruthy();
  await act(async () => p3Tab.click());

  expect(host.querySelector('[data-testid="finanzas-ciclo-conciliacion"]')).toBeTruthy();
  expect(host.textContent).toContain('11 / 11');
  expect(host.textContent).toContain('MXN 12000.00');

  const cicloBtn = host.querySelector('[data-testid="tab-ciclo-11"]');
  expect(cicloBtn).toBeTruthy();
  await act(async () => cicloBtn.click());
  const revertBtn = Array.from(host.querySelectorAll('button')).find((b) =>
    b.textContent.includes('Revertir pago confirmado')
  );
  expect(revertBtn).toBeTruthy();
  expect(revertBtn.disabled).toBe(true);
});
