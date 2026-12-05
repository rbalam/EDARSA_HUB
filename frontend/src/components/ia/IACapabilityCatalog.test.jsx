import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import IACapabilityCatalog, { normalizeCatalog } from './IACapabilityCatalog';
import { listarCapacidades } from '../../services/iaAssistantApi';

jest.mock('../../services/iaAssistantApi', () => ({ listarCapacidades: jest.fn() }));

const item = {
  code: 'TEST_READ', domain: 'COMERCIAL', display_name: 'Consultar datos',
  execution_ready: false, status: 'REGISTERED_NOT_ACTIVATED',
};
const response = (items = [item]) => ({
  success: true, source: 'AGENT_HARNESS', visibility_only: true,
  execution_ready: false, capabilities: items,
});

let host;
let root;
let oldActEnvironment;
beforeEach(() => {
  oldActEnvironment = global.IS_REACT_ACT_ENVIRONMENT;
  global.IS_REACT_ACT_ENVIRONMENT = true;
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  listarCapacidades.mockReset();
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  global.IS_REACT_ACT_ENVIRONMENT = oldActEnvironment;
});
const toggle = async () => {
  await act(async () => host.querySelector('[data-testid="ia-capability-catalog-toggle"]').click());
};

test('only the certified visibility-only response is accepted', () => {
  expect(normalizeCatalog(response())).toEqual([{ code: 'TEST_READ', domain: 'COMERCIAL', displayName: 'Consultar datos' }]);
  expect(normalizeCatalog(response([]))).toEqual([]);
  expect(normalizeCatalog(response([item, item]))).toBeNull();
  expect(normalizeCatalog(response([{ ...item, execution_ready: true }]))).toBeNull();
  expect(normalizeCatalog({ ...response(), visibility_only: false })).toBeNull();
  expect(normalizeCatalog({ ...response(), execution_ready: true })).toBeNull();
  expect(normalizeCatalog(response([{ ...item, status: 'UNKNOWN' }]))).toBeNull();
  expect(normalizeCatalog(response([{ ...item, display_name: '' }]))).toBeNull();
});

test('loads only on opening; reopening never shows revoked or stale entries', async () => {
  listarCapacidades.mockResolvedValueOnce(response()).mockRejectedValueOnce(new Error('denied'));
  await act(async () => root.render(<IACapabilityCatalog />));
  expect(listarCapacidades).not.toHaveBeenCalled();
  await toggle();
  expect(host.textContent).toContain('Consultar datos');
  expect(host.textContent).toContain('No habilitada');
  expect(host.querySelectorAll('button')).toHaveLength(1);
  await toggle();
  expect(host.textContent).not.toContain('Consultar datos');
  await toggle();
  expect(host.textContent).toContain('No se pudo consultar');
  expect(host.textContent).not.toContain('Consultar datos');
  expect(listarCapacidades).toHaveBeenCalledTimes(2);
});

test('late response from closed panel cannot override the reopened catalog', async () => {
  let resolveOld;
  listarCapacidades.mockReturnValueOnce(new Promise((resolve) => { resolveOld = resolve; }))
    .mockResolvedValueOnce(response([]));
  await act(async () => root.render(<IACapabilityCatalog dark />));
  await toggle();
  expect(host.textContent).toContain('Consultando capacidades');
  await toggle();
  await toggle();
  expect(host.textContent).toContain('No hay capacidades');
  await act(async () => resolveOld(response()));
  expect(host.textContent).not.toContain('Consultar datos');
  expect(host.textContent).toContain('No hay capacidades');
});
