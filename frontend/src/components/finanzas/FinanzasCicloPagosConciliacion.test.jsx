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

jest.mock('sonner', () => ({
  toast: {
    success: jest.fn(),
    error: jest.fn(),
  },
}));

import FinanzasCicloPagosConciliacion from './FinanzasCicloPagosConciliacion';

const MOCK_CONCILIACION = {
  resumen: {
    total_dominios: 11,
    dominios_disponibles: 11,
    dominios_conciliados: 10,
    dominios_con_discrepancias: 1,
    total_discrepancias: 1,
    discrepancias_criticas: 0,
    pagos_efectivos_confirmados: 2,
    monto_pagos_efectivos: 15000,
    instrucciones_enviadas_no_efectivas: 1,
    monto_instrucciones_no_efectivas: 4500,
  },
  dominios: [
    { dominio: 'COMPRAS', estado: 'CONCILIADO', registros_evaluados: 5, discrepancias: 0 },
    { dominio: 'PAGOS', estado: 'CON_DISCREPANCIAS', registros_evaluados: 3, discrepancias: 1 },
  ],
  hallazgos: [
    {
      dominio: 'PAGOS',
      codigo: 'INSTRUCCION_SIN_CONFIRMACION_BANCARIA',
      severidad: 'MEDIA',
      referencia: 'QUEUE-51',
      proveedor: 'Proveedor Demo',
      diferencia: 4500,
      estados_separados: {
        financiero: 'PENDIENTE',
        fiscal: 'SIN_CFDI',
        bancario: 'INSTRUCCION_ENVIADA',
        autorizacion: 'AUTORIZADA',
      },
      mensaje: 'Instrucción bancaria enviada aún NO confirmada por el banco.',
      accion_sugerida: 'Confirmar con comprobante bancario.',
    },
  ],
};

const MOCK_CICLO = {
  factura_id: '1001',
  folio_factura: 'F-1001',
  cuatro_estados: {
    estado_financiero: 'PENDIENTE',
    estado_autorizacion: 'AUTORIZADA',
    estado_bancario: 'INSTRUCCION_ENVIADA',
    estado_fiscal: 'PPD_PENDIENTE_PAGO',
    es_pago_efectivo: false,
    instruccion_enviada_sin_confirmar: true,
  },
  parciales: {
    monto_original: 10000,
    monto_pagado_confirmado: 0,
    monto_en_transito_no_efectivo: 4500,
    saldo_disponible_para_programar: 5500,
    porcentaje_pagado: 0,
  },
  etapas_11: [
    { orden: 1, codigo: 'OBLIGACION', nombre: '1. Obligación', estado: 'COMPLETADA' },
    { orden: 6, codigo: 'INSTRUCCION_BANCARIA', nombre: '6. Instrucción bancaria', estado: 'EN_PROCESO' },
    { orden: 11, codigo: 'CIERRE', nombre: '11. Cierre', estado: 'PENDIENTE' },
  ],
  cierre: {
    cerrable: false,
    estado_cierre: 'BLOQUEADA',
    bloqueos: ['SALDO_PENDIENTE_MAYOR_A_CERO', 'SIN_CONFIRMACION_BANCARIA_EFECTIVA'],
  },
};

describe('FinanzasCicloPagosConciliacion', () => {
  let container;
  let root;

  beforeEach(() => {
    jest.clearAllMocks();
    global.IS_REACT_ACT_ENVIRONMENT = true;
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);

    mockGet.mockImplementation((url) => {
      if (url.includes('/conciliacion-integral/export')) {
        return Promise.resolve({ data: '\ufeffDominio,Codigo\nPAGOS,OK\n' });
      }
      if (url.includes('/conciliacion-integral')) {
        return Promise.resolve({ data: MOCK_CONCILIACION });
      }
      if (url.includes('/ciclo/estado/')) {
        return Promise.resolve({ data: MOCK_CICLO });
      }
      return Promise.resolve({ data: {} });
    });
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  test('muestra conciliación integral separando pagos efectivos vs instrucciones no efectivas', async () => {
    await act(async () => {
      root.render(
        <FinanzasCicloPagosConciliacion
          unidadesNegocio={[{ unidad_negocio_pk: 'u1', nombre: 'Unidad 1' }]}
          selectedUnidad=""
          canEdit={false}
          canAdmin={false}
        />
      );
    });

    expect(container.querySelector('[data-testid="kpi-pagos-efectivos"]').textContent).toContain('15,000');
    expect(container.querySelector('[data-testid="kpi-instrucciones-no-efectivas"]').textContent).toContain('4,500');
    expect(container.textContent).toContain('QUEUE-51');
    expect(container.textContent).toContain('Ban: INSTRUCCION_ENVIADA');
  });

  test('consulta ciclo de 11 etapas, muestra aviso de instrucción no efectiva y respeta RBAC solo lectura', async () => {
    await act(async () => {
      root.render(
        <FinanzasCicloPagosConciliacion
          unidadesNegocio={[]}
          selectedUnidad=""
          canEdit={false}
          canAdmin={false}
        />
      );
    });

    const tabCiclo = container.querySelector('[data-testid="tab-ciclo-11"]');
    await act(async () => {
      tabCiclo.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });

    const input = container.querySelector('[data-testid="input-ciclo-factura-id"]');
    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
    await act(async () => {
      setter.call(input, '1001');
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });

    const btn = container.querySelector('[data-testid="btn-consultar-ciclo"]');
    await act(async () => {
      btn.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    });

    expect(container.querySelector('[data-testid="aviso-instruccion-no-efectiva"]')).not.toBeNull();
    expect(container.textContent).toContain('6. Instrucción bancaria');
    expect(container.querySelector('[data-testid="btn-cerrar-obligacion"]').disabled).toBe(true);
  });
});
