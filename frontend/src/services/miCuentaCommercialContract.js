/**
 * MMB15 — Mi Cuenta EDARSA (Customer Commercial Experience Contract).
 *
 * Owners: UX, BILLING & COMMERCIAL_STRATEGY.
 * Reuses MMB02 UX coordination without creating parallel portals or duplicating business rules.
 * Backend SQL canonical endpoints are the single source of truth; frontend only presents
 * verified payloads and fails closed on missing RBAC/data.
 */

export const MI_CUENTA_REQUIRED_SECTIONS = Object.freeze([
  { id: 'consumo', label: 'Consumo', backendSource: '/api/v2/comercial/mi-cuenta/consumo' },
  { id: 'presupuestos', label: 'Presupuestos', backendSource: '/api/v2/comercial/mi-cuenta/presupuestos' },
  { id: 'costos', label: 'Costos', backendSource: '/api/v2/comercial/mi-cuenta/costos' },
  { id: 'trabajos_delegados', label: 'Trabajos delegados', backendSource: '/api/v2/comercial/mi-cuenta/trabajos-delegados' },
  { id: 'resultados_certificados', label: 'Resultados certificados', backendSource: '/api/v2/comercial/mi-cuenta/resultados-certificados' },
  { id: 'facturas', label: 'Facturas', backendSource: '/api/v2/comercial/mi-cuenta/facturas' },
  { id: 'creditos_beneficios', label: 'Créditos y beneficios', backendSource: '/api/v2/comercial/mi-cuenta/creditos-beneficios' },
  { id: 'autorizaciones', label: 'Autorizaciones', backendSource: '/api/v2/comercial/mi-cuenta/autorizaciones' },
  { id: 'privacidad_consentimiento', label: 'Privacidad y consentimiento', backendSource: '/api/v2/comercial/mi-cuenta/privacidad' },
  { id: 'aclaraciones', label: 'Aclaraciones', backendSource: '/api/v2/comercial/mi-cuenta/aclaraciones' },
]);

export function buildMiCuentaPresentationState({
  rbacAuthorized = false,
  rbacPending = false,
  connectionError = null,
  backendSummary = null,
} = {}) {
  if (rbacPending) {
    return {
      status: 'RBAC_PENDING',
      canRenderData: false,
      sections: MI_CUENTA_REQUIRED_SECTIONS,
      message: 'Verificando permisos de Mi Cuenta EDARSA...',
      parallelPortalCreated: false,
      tariffsApproved: false,
    };
  }
  if (connectionError) {
    return {
      status: 'TRANSIENT_CONNECTION_ERROR',
      canRenderData: Boolean(backendSummary),
      sections: MI_CUENTA_REQUIRED_SECTIONS,
      data: backendSummary || null,
      message: 'Conexión interrumpida temporalmente. Se conservan los últimos datos verificados.',
      parallelPortalCreated: false,
      tariffsApproved: false,
    };
  }
  if (!rbacAuthorized) {
    return {
      status: 'RBAC_DENIED_FAIL_CLOSED',
      canRenderData: false,
      sections: [],
      data: null,
      message: 'No cuentas con autorización vigente para consultar Mi Cuenta EDARSA.',
      parallelPortalCreated: false,
      tariffsApproved: false,
    };
  }
  return {
    status: 'READY',
    canRenderData: true,
    sections: MI_CUENTA_REQUIRED_SECTIONS,
    data: backendSummary || {},
    message: null,
    parallelPortalCreated: false,
    tariffsApproved: false,
  };
}
