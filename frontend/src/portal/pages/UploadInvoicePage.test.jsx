import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import UploadInvoicePage from './UploadInvoicePage';

jest.mock('sonner', () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const context = {
  TipoContexto: 'RECEPCION',
  ContextoKey: 'RECEPCION:91',
  RecepcionCompraID: 91,
  FolioRecepcion: 'REC-91',
  SinOC: true,
  UnidadNegocioNombre: 'Unidad Uno',
  AlmacenID: 8,
};
const ocContext = {
  TipoContexto: 'ORDEN_COMPRA',
  ContextoKey: 'ORDEN_COMPRA:41',
  OrdenCompraID: 41,
  FolioOrden: 'OC-41',
  SinOC: false,
  UnidadNegocioNombre: 'Unidad Uno',
  AlmacenID: 8,
};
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

test('requires a supplier-owned receipt and posts multipart CFDI with that context', async () => {
  global.fetch
    .mockResolvedValueOnce(response([context]))
    .mockResolvedValueOnce(response({
      message: 'CFDI recibido',
      invoice: { uuid: '12345678-1234-1234-1234-123456789012', nombre_receptor: 'Empresa Uno' },
    }));

  await act(async () => root.render(<UploadInvoicePage supplier={{ id: '7' }} onNavigate={jest.fn()} />));
  expect(global.fetch).toHaveBeenCalledWith('/api/portal/invoices/contexts', { credentials: 'include' });

  const receipt = host.querySelector('[aria-label="Recepción autorizada"]');
  await act(async () => {
    receipt.value = '91';
    receipt.dispatchEvent(new Event('change', { bubbles: true }));
  });

  const xmlInput = host.querySelector('input[type="file"]');
  Object.defineProperty(xmlInput, 'files', {
    configurable: true,
    value: [new File(['<cfdi/>'], 'invoice.xml', { type: 'application/xml' })],
  });
  await act(async () => xmlInput.dispatchEvent(new Event('change', { bubbles: true })));
  const submitButton = Array.from(host.querySelectorAll('button'))
    .find((button) => button.textContent.includes('Registrar en EDARSAHUB'));
  await act(async () => submitButton.click());

  const [, uploadCall] = global.fetch.mock.calls;
  expect(uploadCall[0]).toBe('/api/portal/invoices/upload');
  expect(uploadCall[1].method).toBe('POST');
  expect(uploadCall[1].credentials).toBe('include');
  expect(uploadCall[1].body.get('recepcion_compra_id')).toBe('91');
  expect(uploadCall[1].body.get('xml_file').name).toBe('invoice.xml');
  expect(host.textContent).toContain('CFDI recibido');
  expect(host.textContent).toContain('Empresa Uno');
});

test('keeps upload disabled when no authorized receipt context exists', async () => {
  global.fetch.mockResolvedValueOnce(response([]));
  await act(async () => root.render(<UploadInvoicePage supplier={{ id: '7' }} onNavigate={jest.fn()} />));
  expect(host.textContent).toContain('No hay recepciones autorizadas disponibles');
  expect(host.querySelector('button').disabled).toBe(true);
});

test('supports orden_compra context and renders server-returned fiscal ambiguity options', async () => {
  global.fetch
    .mockResolvedValueOnce(response([ocContext]))
    .mockResolvedValueOnce(response({
      detail: {
        code: 'FISCAL_IDENTITY_AMBIGUOUS',
        message: 'Seleccione una identidad fiscal',
        options: [
          { SucursalFiscalID: 11, RazonSocial: 'Empresa A', RegimenFiscal: '601' },
          { SucursalFiscalID: 12, RazonSocial: 'Empresa B', RegimenFiscal: '603' },
        ],
      },
    }, false))
    .mockResolvedValueOnce(response({
      message: 'CFDI vinculado con OC',
      invoice: { uuid: '12345678-1234-1234-1234-123456789012', nombre_receptor: 'Empresa B' },
    }));

  await act(async () => root.render(<UploadInvoicePage supplier={{ id: '7' }} onNavigate={jest.fn()} />));

  const selector = host.querySelector('[aria-label="Recepción autorizada"]');
  await act(async () => {
    selector.value = 'OC:41';
    selector.dispatchEvent(new Event('change', { bubbles: true }));
  });

  const xmlInput = host.querySelector('input[type="file"]');
  Object.defineProperty(xmlInput, 'files', {
    configurable: true,
    value: [new File(['<cfdi/>'], 'invoice.xml', { type: 'application/xml' })],
  });
  await act(async () => xmlInput.dispatchEvent(new Event('change', { bubbles: true })));

  const submitButton = Array.from(host.querySelectorAll('button'))
    .find((button) => button.textContent.includes('Registrar en EDARSAHUB'));
  await act(async () => submitButton.click());

  const fiscalSelect = host.querySelector('[aria-label="Identidad fiscal autorizada"]');
  expect(fiscalSelect).not.toBeNull();
  expect(host.textContent).toContain('Empresa B · 603');

  await act(async () => {
    fiscalSelect.value = '12';
    fiscalSelect.dispatchEvent(new Event('change', { bubbles: true }));
  });
  await act(async () => submitButton.click());

  const [, , secondUpload] = global.fetch.mock.calls;
  expect(secondUpload[1].body.get('orden_compra_id')).toBe('41');
  expect(secondUpload[1].body.get('sucursal_fiscal_id')).toBe('12');
  expect(host.textContent).toContain('CFDI vinculado con OC');
});
