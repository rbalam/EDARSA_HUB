import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import PaymentsPage from './PaymentsPage';
import AccountStatusPage from './AccountStatusPage';

jest.mock('sonner', () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock('../../services/logger', () => ({ error: jest.fn(), info: jest.fn(), warn: jest.fn() }));

const response = (body, ok = true) => ({ ok, json: async () => body });

let host;
let root;
let originalFetch;

beforeEach(() => {
  originalFetch = global.fetch;
  global.fetch = jest.fn();
  global.IS_REACT_ACT_ENVIRONMENT = true;
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  global.fetch = originalFetch;
});

test('PaymentsPage loads real payments, displays overdue PPD warning, filters and uploads PPD XML', async () => {
  const payload = {
    payments: [
      {
        id: '10',
        referencia: 'SPEI-9001',
        fecha: '2026-12-02',
        facturas: 'FAC-100',
        unidad_negocio: 'ORIGEN',
        moneda: 'MXN',
        monto: 1500,
        metodo: 'PPD',
        estado: 'Aplicado',
        complemento_ppd_estado: 'PENDIENTE',
      },
    ],
    resumen: {
      total_pagado: 1500,
      pagos_del_mes: 1,
      saldo_pendiente: 500,
      facturas_pagadas: 1,
      ppd_pendientes: 1,
      ppd_vencidos: 1,
      bloqueado_nuevas_facturas: true,
    },
    ppd_compliance: {
      pending_documents: [
        {
          uuid: '11111111-1111-1111-1111-111111111111',
          folio: 'FAC-100',
          fecha_pago: '2026-10-15',
          fecha_limite_complemento: '2026-11-05',
          monto_pagado: 1500,
          monto_pendiente_complemento: 1500,
          moneda: 'MXN',
          vencido: true,
          dias_atraso: 33,
        },
      ],
    },
  };

  global.fetch
    .mockResolvedValueOnce(response(payload))
    .mockResolvedValueOnce(response({
      message: 'Complemento PPD recibido',
      complement: { uuid: 'AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA' },
    }))
    .mockResolvedValueOnce(response({ ...payload, resumen: { ...payload.resumen, ppd_vencidos: 0, bloqueado_nuevas_facturas: false } }));

  await act(async () => {
    root.render(<PaymentsPage supplier={{ id: '7', rfc: 'ABC010101AA1' }} onNavigate={jest.fn()} />);
  });

  expect(host.querySelector('[data-testid="portal-ppd-overdue-alert"]')).not.toBeNull();
  expect(host.textContent).toContain('SPEI-9001');
  expect(host.textContent).toContain('FAC-100');
  expect(host.querySelector('[data-testid="kpi-ppd-pendientes"]').textContent).toBe('1');

  const xmlInput = host.querySelector('[aria-label="Archivo XML Complemento PPD"]');
  Object.defineProperty(xmlInput, 'files', {
    configurable: true,
    value: [new File(['<cfdi/>'], 'rep.xml', { type: 'application/xml' })],
  });
  await act(async () => xmlInput.dispatchEvent(new Event('change', { bubbles: true })));

  const uploadBtn = host.querySelector('[data-testid="portal-ppd-upload-btn"]');
  expect(uploadBtn.disabled).toBe(false);
  await act(async () => uploadBtn.click());

  const [, uploadCall] = global.fetch.mock.calls;
  expect(uploadCall[0]).toContain('/api/portal/ppd-complements/upload');
  expect(uploadCall[1].method).toBe('POST');
  expect(uploadCall[1].body.get('xml_file').name).toBe('rep.xml');
  expect(host.querySelector('[data-testid="portal-ppd-upload-result"]').textContent).toContain('Complemento PPD recibido');
});

test('AccountStatusPage renders cleanly without ReferenceError and shows PPD overdue notice', async () => {
  global.fetch.mockResolvedValueOnce(response({
    rfc: 'ABC010101AA1',
    razon_social: 'Proveedor Uno',
    resumen: {
      total_facturado: 2000,
      total_pagado: 1500,
      saldo_pendiente: 500,
      facturas_subidas: 2,
      facturas_conciliadas: 1,
      facturas_pagadas: 1,
      complementos_ppd_vencidos: 1,
      bloqueado_nuevas_facturas: true,
    },
  }));
  const onNavigate = jest.fn();

  await act(async () => {
    root.render(
      <AccountStatusPage
        supplier={{ id: '7', banco: 'BBVA', clabe: '012180001234567890', cuenta_bancaria_validada: true }}
        onNavigate={onNavigate}
      />
    );
  });

  expect(host.textContent).toContain('Proveedor Uno');
  expect(host.textContent).toContain('Cuenta validada');
  expect(host.querySelector('[data-testid="account-ppd-blocked-banner"]')).not.toBeNull();
});
