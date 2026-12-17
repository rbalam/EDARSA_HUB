import { applyServerPermissionTimeout } from './api';

describe('Tiempo de espera de permisos de Servidores', () => {
  test.each([
    ['/servidores', 'get', '/auth/effective-permissions', 15000, 30000],
    ['/servidores/', 'GET', '/api/auth/menu-permissions?view=all', 15000, 30000],
    ['/servidores', 'get', '/auth/effective-permissions', 4000, 4000],
    ['/servidores', 'post', '/auth/effective-permissions', 15000, 15000],
    ['/servidores', 'post', '/api-connections', 15000, 15000],
    ['/servidores', 'get', '/auth/menu-permissions/archive', 15000, 15000],
    ['/usuarios', 'get', '/auth/menu-permissions', 15000, 15000],
    ['/servidores', 'get', 'https://example.invalid/auth/menu-permissions', 15000, 15000],
  ])('%s %s %s timeout %i -> %i', (pathname, method, url, timeout, expected) => {
    const request = { method, url, timeout, signal: {}, headers: {} };
    const initial = { ...request };
    const result = applyServerPermissionTimeout(request, 15000, pathname);
    expect(result).toEqual({ ...initial, timeout: expected });
    expect(result.signal).toBe(initial.signal);
  });
});
