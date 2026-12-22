/**
 * Utilidades puras del módulo Conexiones Universales de Servidores.
 *
 * Responsabilidades:
 * - Resolución fail-closed de permisos efectivos (/auth/me/effective-permissions).
 * - Identificación de conexiones CORE protegidas.
 * - Sanitización de errores (sin exponer contraseñas, API keys ni tokens).
 * - Clasificación honesta de estados de salud (nunca inferir salud por activo=true).
 * - Filtrado canónico por Empresa, Unidad de Negocio, Sucursal, Estado y Salud.
 * - Validación clara de formularios SQL y API para usuarios no técnicos.
 */

const normalizeRbacCode = (value) => (
  String(value || '')
    .trim()
    .toUpperCase()
    .replace(/[^A-Z0-9_]/g, '')
);

/**
 * Resuelve permisos efectivos de forma fail-closed y autoritativa desde backend.
 * Mientras loading=true, si falta respuesta del backend o identity_resolved===false,
 * todas las capacidades devuelven false para evitar habilitar acciones no autorizadas.
 *
 * REGLA CRITICA (coherencia SQL -> Backend -> Frontend):
 * - Backend (/auth/me/effective-permissions) ya calcula el conjunto efectivo SQL
 *   (incluyendo supremum de SUPERADMIN sobre permisos existentes en Usuario_PermisosRolModulo
 *   y respetando denegaciones explicitas).
 * - Frontend NUNCA inventa permisos ausentes en permissions_flat (en especial
 *   SERVIDORES_EJECUTAR para Probar conexion), ni siquiera para SUPERADMIN.
 * - isSuperAdmin exige codigo canonico SQL 'SUPERADMIN' (nunca etiqueta visual
 *   ni nivel_jerarquia aislado sin codigo canonico) y solo restringe controles CORE.
 */
export const resolveServidoresPermissions = (effectivePermissions, loading = false) => {
  if (
    loading
    || !effectivePermissions
    || typeof effectivePermissions !== 'object'
    || effectivePermissions.identity_resolved === false
  ) {
    return {
      loaded: !loading,
      isSuperAdmin: false,
      canView: false,
      canCreate: false,
      canEdit: false,
      canDelete: false,
      canExecute: false,
      canViewAuditLog: false,
      isReadOnly: false,
      permissionCodes: [],
    };
  }

  const rawCodes = Array.isArray(effectivePermissions.permissions_flat)
    ? effectivePermissions.permissions_flat
    : Array.isArray(effectivePermissions.permissions)
      ? effectivePermissions.permissions.map((perm) => (
        typeof perm === 'string'
          ? perm
          : perm?.codigo || perm?.code || perm?.permission || perm?.name || ''
      ))
      : [];

  const codeSet = new Set(rawCodes.map(normalizeRbacCode).filter(Boolean));

  const rawRoles = Array.isArray(effectivePermissions.roles) ? effectivePermissions.roles : [];
  // Solo usar códigos canónicos de rol devueltos por SQL RBAC (nunca texto legacy ni nombre de pantalla).
  const roleSet = new Set(
    rawRoles
      .map((role) => (
        typeof role === 'string'
          ? role
          : role?.codigo || role?.code || ''
      ))
      .map(normalizeRbacCode)
      .filter(Boolean)
  );

  const isSuperAdmin = roleSet.has('SUPERADMIN');

  // Autorización estrictamente basada en permisos efectivos resueltos por backend SQL.
  const has = (code) => codeSet.has(normalizeRbacCode(code));

  const canCreate = has('SERVIDORES_CREAR');
  const canEdit = has('SERVIDORES_EDITAR');
  const canDelete = has('SERVIDORES_ELIMINAR');
  const canExecute = has('SERVIDORES_EJECUTAR');
  // Backend exige SERVIDORES_VER en inventario (/integrations-center/connections, /servers, /api-connections).
  // Mantener coherencia fail-closed: sin SERVIDORES_VER efectivo desde SQL, no se habilita lectura del inventario.
  const canView = has('SERVIDORES_VER');
  const canViewAuditLog = has('SERVIDORES_VER') || has('SISTEMA_RBAC_BITACORA_VER');
  const isReadOnly = canView && !canCreate && !canEdit && !canDelete && !canExecute;

  return {
    loaded: true,
    isSuperAdmin,
    canView,
    canCreate,
    canEdit,
    canDelete,
    canExecute,
    canViewAuditLog,
    isReadOnly,
    permissionCodes: Array.from(codeSet),
  };
};

/**
 * Clasifica el fallo de carga de /auth/me/effective-permissions en estados
 * diferenciados (siempre fail-closed):
 * - session_expired (HTTP 401)
 * - identity_unresolved (HTTP 403 SQL_IDENTITY_UNRESOLVED / IDENTIDAD_NO_RESUELTA)
 * - permission_denied (HTTP 403 PERMISO_DENEGADO)
 * - backend_unavailable (timeout, error de red, HTTP 5xx / RBAC_BACKEND_UNAVAILABLE)
 */
export const classifyServidoresPermissionsError = (error) => {
  const status = error?.response?.status;
  const detail = error?.response?.data?.detail;
  const errorCode = String(
    (detail && typeof detail === 'object' ? detail.error_code : null)
    || error?.response?.data?.error_code
    || ''
  ).trim().toUpperCase();
  const errorKey = String(
    (detail && typeof detail === 'object' ? detail.error : null)
    || error?.response?.data?.error
    || ''
  ).trim().toUpperCase();

  if (status === 401) {
    return {
      kind: 'session_expired',
      title: 'Sesión caducada',
      message: 'Tu sesión expiró o fue revocada. Inicia sesión nuevamente para consultar las Conexiones Universales de Servidores.',
      canRetry: false,
      requiresRelogin: true,
    };
  }

  if (
    status === 403
    && (errorCode === 'SQL_IDENTITY_UNRESOLVED' || errorKey === 'IDENTIDAD_NO_RESUELTA')
  ) {
    return {
      kind: 'identity_unresolved',
      title: 'Identidad SQL no resuelta',
      message: 'No se pudo verificar una identidad activa en EDARSAHUB para tu sesión actual. Contacta al administrador del sistema.',
      canRetry: true,
      requiresRelogin: false,
    };
  }

  if (status === 403) {
    return {
      kind: 'permission_denied',
      title: 'Acceso restringido',
      message: 'Tu cuenta no tiene el permiso SERVIDORES_VER para consultar las Conexiones Universales de Servidores. Solicita acceso al administrador del sistema si necesitas consultar o administrar conexiones.',
      canRetry: false,
      requiresRelogin: false,
    };
  }

  return {
    kind: 'backend_unavailable',
    title: 'Servicio de permisos no disponible',
    message: 'No fue posible consultar tus permisos efectivos en el servidor (tiempo de espera agotado o servicio temporalmente no disponible). Intenta nuevamente.',
    canRetry: true,
    requiresRelogin: false,
  };
};

/**
 * Determina si una conexión pertenece al núcleo CORE del sistema y está protegida
 * contra edición, desactivación o eliminación desde la interfaz.
 */
export const isCoreProtectedConnection = (connection) => {
  if (!connection || typeof connection !== 'object') return false;
  const connType = String(
    connection.connection_type || connection.tipo_conexion || ''
  ).trim().toUpperCase();
  if (connType === 'CORE') return true;
  if (connection.editable === false && connection.deletable === false) return true;
  if (connection.es_editable_ui === false && connection.es_eliminable_ui === false) return true;
  return false;
};

/**
 * Redacta cualquier fragmento que parezca contraseña, token, API key o cadena
 * de conexión sensible antes de mostrarlo al usuario.
 */
export const redactSecretPatterns = (rawText) => {
  if (rawText == null) return '';
  let text = String(rawText);
  // Pares clave=valor, clave: valor o JSON "clave": "valor" sensibles
  text = text.replace(
    /(["']?(?:password|passwd|pwd|contrase(?:ñ|n)a|clave|x-api-key|api[_-]?key|apikey|access[_-]?key|secret|token|authorization)["']?\s*[:=]\s*["']?)([^\s;,}"']+)/gi,
    '$1[PROTEGIDO]'
  );
  // Bearer / Basic tokens explícitos
  text = text.replace(/\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+/gi, '$1 [PROTEGIDO]');
  // Valores cifrados Fernet (enc:v1:...)
  text = text.replace(/enc:v1:[A-Za-z0-9._~+/=-]+/gi, '[PROTEGIDO]');
  // Credenciales embebidas en URL (https://user:pass@host)
  text = text.replace(/(https?:\/\/[^/\s:@]+):([^@\s/]+)@/gi, '$1:[PROTEGIDO]@');
  return text.trim();
};

/**
 * Resume un error de red/API en texto plano sanitizado para consola/logger
 * sin volcar objetos Axios que puedan contener headers Authorization, password o api_key.
 */
export const formatSafeLogSummary = (error) => {
  if (!error) return 'unknown_error';
  const status = error?.response?.status;
  const code = error?.response?.data?.error_code || error?.code || '';
  const rawDetail = error?.response?.data?.detail ?? error?.response?.data?.message ?? error?.message ?? '';
  let detailStr = '';
  if (typeof rawDetail === 'string') {
    detailStr = redactSecretPatterns(rawDetail);
  } else if (rawDetail && typeof rawDetail === 'object') {
    detailStr = redactSecretPatterns(rawDetail.message || rawDetail.detail || '');
  }
  const parts = [];
  if (status != null) parts.push(`HTTP ${status}`);
  if (code) parts.push(String(code));
  if (detailStr) parts.push(detailStr.slice(0, 160));
  return parts.join(' | ') || 'request_failed';
};

/**
 * Traduce errores técnicos o HTTP a mensajes claros en español para usuarios sin
 * formación técnica, garantizando que jamás se filtren secretos.
 */
export const apiCompanyOptions = (companies, assignments) => {
  const assigned = new Set(assignments.map(item => String(item.empresa_id)));
  return companies.map(company => {
    const isAssigned = assigned.has(String(company.id));
    const units = (Array.isArray(company.unidades_negocio) ? company.unidades_negocio : [])
      .map(unit => unit.nombre || unit.codigo).filter(Boolean);
    const branches = (Array.isArray(company.sucursales) ? company.sucursales : [])
      .map(branch => branch.nombre || branch.codigo).filter(Boolean);
    const name = company.nombre || company.codigo || String(company.id);
    const code = company.codigo && company.codigo !== name ? ' (' + company.codigo + ')' : '';
    const detail = units.length
      ? ' · ' + units.join(', ')
      : branches.length
        ? ' · Sucursales disponibles: ' + branches.join(', ')
        : ' · Sin unidad vinculada en el catálogo';
    return { id: company.id, isAssigned, label: name + code + (isAssigned ? ' · Ya asignada' : '') + detail };
  });
};

export const formatSafeConnectionError = (error, fallbackMessage = 'Ocurrió un problema al completar la operación.') => {
  if (!error) return fallbackMessage;

  const status = error?.response?.status;
  const code = String(error?.code || '').toUpperCase();
  const errorCode = String(error?.response?.data?.error_code || error?.response?.data?.error || '').toUpperCase();
  const rawDetail = error?.response?.data?.detail ?? error?.response?.data?.message ?? error?.message;

  let detailText = '';
  if (typeof rawDetail === 'string') {
    detailText = redactSecretPatterns(rawDetail);
  } else if (Array.isArray(rawDetail) && rawDetail.length > 0) {
    const firstMsg = rawDetail
      .map((item) => (typeof item === 'string' ? item : item?.msg))
      .filter(Boolean)
      .join('. ');
    detailText = redactSecretPatterns(firstMsg);
  } else if (rawDetail && typeof rawDetail === 'object') {
    detailText = redactSecretPatterns(rawDetail.message || rawDetail.detail || '');
  }

  // Conectividad: timeout
  if (code === 'ECONNABORTED' || errorCode === 'TIMEOUT' || /timeout|timed out/i.test(detailText)) {
    return 'El servidor tardó demasiado en responder. Verifica que el equipo esté encendido y con red disponible, e intenta de nuevo.';
  }

  // Credenciales inválidas en destino (sin confundir con expiración de sesión del HUB)
  if (
    errorCode === 'AUTH_ERROR'
    || errorCode === 'API_LOCAL_HTTP_401_AUTH'
    || errorCode === 'API_LOCAL_KEY_REQUIRED'
    || /login failed|18456|credenciales inválidas|usuario o contraseña inválidos|api key.*requerid/i.test(detailText)
  ) {
    return detailText && detailText.length <= 220
      ? detailText
      : 'Credenciales rechazadas por el servidor o API destino. Verifica usuario, contraseña o API Key.';
  }

  // Conectividad: DNS / host inalcanzable / red
  if (
    errorCode === 'DNS_ERROR'
    || /name or service not known|getaddrinfo|nodename nor servname|error dns/i.test(detailText)
  ) {
    return 'No se pudo resolver la dirección del servidor (error DNS). Verifica el host o la URL capturada.';
  }
  if (
    errorCode === 'UNREACHABLE'
    || errorCode === 'API_LOCAL_OFFLINE'
    || /econnrefused|connection refused|adaptive server is unavailable|unable to connect|host\/puerto inaccesible/i.test(detailText)
  ) {
    return 'No se pudo establecer conexión de red con el servidor destino. Verifica red, VPN, puerto o firewall.';
  }

  if (status === 401) {
    return 'Tu sesión expiró o no es válida. Inicia sesión nuevamente para continuar.';
  }
  if (status === 403) {
    if (rawDetail?.error === 'PERMISO_DENEGADO') {
      const permission = rawDetail.permiso_requerido;
      if (['SERVIDORES_EJECUTAR', 'SERVIDORES_VER', 'SERVIDORES_EDITAR'].includes(permission)) {
        return 'El sistema denegó el permiso ' + permission + '. Revisa los permisos efectivos de tu sesión.';
      }
    }
    if (detailText && !/forbidden|403/i.test(detailText) && detailText.length <= 200) {
      return detailText;
    }
    return 'No tienes permiso para realizar esta acción o la conexión está protegida.';
  }
  if (status === 404) {
    return detailText && detailText.length <= 180
      ? detailText
      : 'No se encontró la conexión solicitada. Puede haber sido eliminada o estar fuera de tu alcance.';
  }
  if (status === 409) {
    return detailText && detailText.length <= 240
      ? detailText
      : 'Ya existe un registro con esos datos (nombre, URL o código duplicado). Verifica e intenta con otro valor.';
  }
  if (status === 422 || status === 400) {
    return detailText && detailText.length <= 240
      ? detailText
      : 'Revisa los datos capturados: alguno tiene un formato no válido o está incompleto.';
  }
  if (status === 502 || status === 503 || status === 504 || errorCode === 'COOLDOWN') {
    return 'El servicio de base de datos o el servidor remoto no está disponible en este momento. Intenta de nuevo en unos momentos.';
  }
  if (status >= 500) {
    return 'Ocurrió un error interno en el servidor al procesar la solicitud. No se realizaron cambios parciales.';
  }
  if (/network error|failed to fetch/i.test(detailText)) {
    return 'No se pudo comunicar con el servidor de EDARSA HUB. Revisa tu conexión de red e intenta nuevamente.';
  }

  if (detailText && detailText.length <= 220) {
    return detailText;
  }

  return fallbackMessage;
};

/**
 * Clasifica la salud real de una conexión sin inventar estados.
 * REGLA CRÍTICA: una conexión activa SIN evidencia registrada devuelve 'no_evidence',
 * jamás 'healthy'.
 */
export const getConnectionHealthBucket = (connection, runtimeStatus = null) => {
  if (runtimeStatus && !runtimeStatus.loading && runtimeStatus.status) {
    const rt = String(runtimeStatus.status).toLowerCase();
    if (rt === 'connected' || rt === 'success') return 'healthy';
    if (rt === 'warning') return 'warning';
    if (rt === 'error' || rt === 'offline' || rt === 'failed') return 'error';
  }

  const health = connection?.health;
  if (!health || health.has_evidence !== true) {
    return 'no_evidence';
  }

  const state = String(health.status || '').trim().toUpperCase();
  if (state === 'CONNECTED' || state === 'OK' || state === 'HEALTHY' || state === 'SUCCESS') {
    return 'healthy';
  }
  if (state === 'WARNING' || state === 'DEGRADED' || state === 'PARTIAL') {
    return 'warning';
  }
  if (state === 'ERROR' || state === 'DISCONNECTED' || state === 'OFFLINE' || state === 'FAILED') {
    return 'error';
  }
  return 'no_evidence';
};

export const HEALTH_BUCKET_META = Object.freeze({
  healthy: {
    label: 'Con evidencia saludable',
    shortLabel: 'Saludable',
    badgeClass: 'bg-green-50 text-green-700 border-green-200',
  },
  warning: {
    label: 'Conexión parcial',
    shortLabel: 'Parcial',
    badgeClass: 'bg-amber-50 text-amber-700 border-amber-200',
  },
  error: {
    label: 'Con error registrado',
    shortLabel: 'Con error',
    badgeClass: 'bg-red-50 text-red-700 border-red-200',
  },
  no_evidence: {
    label: 'Sin evidencia',
    shortLabel: 'Sin evidencia',
    badgeClass: 'bg-zinc-50 text-zinc-600 border-zinc-200',
  },
});

export const summarizeConnectionsHealth = (connections = [], runtimeStatusMap = {}) => {
  const summary = {
    total: 0,
    active: 0,
    inactive: 0,
    healthy: 0,
    warning: 0,
    error: 0,
    noEvidence: 0,
    coreProtected: 0,
  };

  for (const conn of connections) {
    summary.total += 1;
    const isActive = conn.activo !== false && conn.active !== false;
    if (isActive) summary.active += 1;
    else summary.inactive += 1;

    if (isCoreProtectedConnection(conn)) {
      summary.coreProtected += 1;
    }

    const bucket = getConnectionHealthBucket(conn, runtimeStatusMap[conn.id]);
    if (bucket === 'healthy') summary.healthy += 1;
    else if (bucket === 'warning') summary.warning += 1;
    else if (bucket === 'error') summary.error += 1;
    else summary.noEvidence += 1;
  }

  return summary;
};

/**
 * Construye las opciones canónicas de filtros Empresa / Unidad / Sucursal
 * exclusivamente desde el catálogo organizacional del backend (sin derivar
 * unidades desde datos operativos).
 */
export const buildCatalogFilterOptions = (
  estructuraData,
  fallbackUnidades = [],
  selectedEmpresaId = 'all',
  selectedUnidadId = 'all'
) => {
  const empresasRaw = Array.isArray(estructuraData?.empresas) ? estructuraData.empresas : [];

  const empresas = empresasRaw
    .map((emp) => ({
      id: String(emp.id ?? ''),
      codigo: emp.codigo || '',
      nombre: emp.nombre || emp.codigo || String(emp.id ?? ''),
      unidades_negocio: Array.isArray(emp.unidades_negocio) ? emp.unidades_negocio : [],
      sucursales: Array.isArray(emp.sucursales) ? emp.sucursales : [],
    }))
    .filter((emp) => emp.id);

  const scopedEmpresas = selectedEmpresaId && selectedEmpresaId !== 'all'
    ? empresas.filter((emp) => emp.id === String(selectedEmpresaId))
    : empresas;

  const unidadesMap = new Map();
  for (const emp of scopedEmpresas) {
    for (const unit of emp.unidades_negocio) {
      const id = String(unit.id ?? '').trim();
      if (!id || unidadesMap.has(id)) continue;
      unidadesMap.set(id, {
        id,
        codigo: unit.codigo || '',
        nombre: unit.nombre || unit.codigo || id,
        empresaId: emp.id,
        sucursales: Array.isArray(unit.sucursales) ? unit.sucursales : [],
      });
    }
  }

  // Fallback canónico desde /unidades-negocio si la estructura aún no pobló unidades
  if (unidadesMap.size === 0 && Array.isArray(fallbackUnidades)) {
    for (const unit of fallbackUnidades) {
      const id = String(unit.unidad_negocio_pk ?? unit.id ?? '').trim();
      if (!id || unidadesMap.has(id)) continue;
      unidadesMap.set(id, {
        id,
        codigo: unit.codigo || '',
        nombre: unit.nombre || unit.codigo || id,
        empresaId: unit.empresa_id != null ? String(unit.empresa_id) : '',
        sucursales: Array.isArray(unit.sucursales) ? unit.sucursales : [],
      });
    }
  }

  const unidades = Array.from(unidadesMap.values());

  const sucursalesMap = new Map();
  if (selectedUnidadId && selectedUnidadId !== 'all') {
    const selectedUnit = unidadesMap.get(String(selectedUnidadId));
    const unitBranches = selectedUnit?.sucursales || [];
    for (const branch of unitBranches) {
      const id = String(branch.id ?? branch.sucursal_origen_id ?? '').trim();
      if (!id || sucursalesMap.has(id)) continue;
      sucursalesMap.set(id, {
        id,
        codigo: branch.codigo || '',
        nombre: branch.nombre || branch.codigo || id,
        empresaId: branch.empresa_id != null ? String(branch.empresa_id) : '',
      });
    }
  } else {
    for (const emp of scopedEmpresas) {
      for (const branch of emp.sucursales) {
        const id = String(branch.id ?? branch.sucursal_origen_id ?? '').trim();
        if (!id || sucursalesMap.has(id)) continue;
        sucursalesMap.set(id, {
          id,
          codigo: branch.codigo || '',
          nombre: branch.nombre || branch.codigo || id,
          empresaId: emp.id,
        });
      }
    }
  }

  return {
    empresas,
    unidades,
    sucursales: Array.from(sucursalesMap.values()),
  };
};

const collectConnectionEmpresaIds = (conn) => {
  const ids = new Set();
  if (conn?.EmpresaID != null) ids.add(String(conn.EmpresaID));
  if (conn?.empresa_id != null) ids.add(String(conn.empresa_id));
  if (conn?.scope?.empresa_id != null) ids.add(String(conn.scope.empresa_id));
  if (Array.isArray(conn?.scope?.empresa_ids)) {
    conn.scope.empresa_ids.forEach((id) => {
      if (id != null) ids.add(String(id));
    });
  }
  if (Array.isArray(conn?.scope?.sucursales)) {
    conn.scope.sucursales.forEach((suc) => {
      if (suc && typeof suc === 'object' && suc.empresa_id != null) {
        ids.add(String(suc.empresa_id));
      }
    });
  }
  return ids;
};

const collectConnectionUnidadIds = (conn) => {
  const ids = new Set();
  if (Array.isArray(conn?.scope?.unidad_negocio_ids)) {
    conn.scope.unidad_negocio_ids.forEach((id) => {
      if (id != null) ids.add(String(id).toLowerCase());
    });
  }
  if (Array.isArray(conn?.scope?.unidades_negocio)) {
    conn.scope.unidades_negocio.forEach((u) => {
      if (u && typeof u === 'object') {
        if (u.id != null) ids.add(String(u.id).toLowerCase());
        if (u.codigo) ids.add(String(u.codigo).toLowerCase());
      }
    });
  }
  return ids;
};

const collectConnectionSucursalIds = (conn) => {
  const ids = new Set();
  const list = [
    ...(Array.isArray(conn?.scope?.sucursales) ? conn.scope.sucursales : []),
    ...(Array.isArray(conn?.sucursales) ? conn.sucursales : []),
  ];
  list.forEach((suc) => {
    if (suc && typeof suc === 'object') {
      if (suc.id != null) ids.add(String(suc.id).toLowerCase());
      if (suc.codigo) ids.add(String(suc.codigo).toLowerCase());
      if (suc.sucursal_origen_id != null) ids.add(String(suc.sucursal_origen_id).toLowerCase());
    } else if (suc != null) {
      ids.add(String(suc).toLowerCase());
    }
  });
  return ids;
};

/**
 * Evalúa si una conexión cumple los filtros activos (búsqueda, empresa, unidad,
 * sucursal, estado activo/inactivo y estado de salud).
 */
export const matchesConnectionFilters = (conn, filters = {}, runtimeStatus = null) => {
  const {
    search = '',
    empresaId = 'all',
    unidadId = 'all',
    sucursalId = 'all',
    activeState = 'all',
    healthState = 'all',
  } = filters;

  if (search && search.trim()) {
    const needle = search.trim().toLowerCase();
    const haystack = [
      conn.name,
      conn.nombre,
      conn.host,
      conn.database,
      conn.database_name,
      conn.url,
      conn.api_url,
      conn.system_type,
      conn.tipo,
      conn.connection_type,
      ...(Array.isArray(conn.scope?.unidades_negocio)
        ? conn.scope.unidades_negocio.map((u) => `${u.nombre || ''} ${u.codigo || ''}`)
        : []),
      ...(Array.isArray(conn.scope?.sucursales)
        ? conn.scope.sucursales.map((s) => (typeof s === 'object' ? `${s.nombre || ''} ${s.codigo || ''}` : String(s)))
        : []),
    ]
      .filter(Boolean)
      .join(' ')
      .toLowerCase();

    if (!haystack.includes(needle)) {
      return false;
    }
  }

  if (empresaId && empresaId !== 'all') {
    const empIds = collectConnectionEmpresaIds(conn);
    if (!empIds.has(String(empresaId))) {
      return false;
    }
  }

  if (unidadId && unidadId !== 'all') {
    const unitIds = collectConnectionUnidadIds(conn);
    if (!unitIds.has(String(unidadId).toLowerCase())) {
      return false;
    }
  }

  if (sucursalId && sucursalId !== 'all') {
    const sucIds = collectConnectionSucursalIds(conn);
    if (!sucIds.has(String(sucursalId).toLowerCase())) {
      return false;
    }
  }

  const isActive = conn.activo !== false && conn.active !== false;
  if (activeState === 'active' && !isActive) return false;
  if (activeState === 'inactive' && isActive) return false;

  if (healthState && healthState !== 'all') {
    const bucket = getConnectionHealthBucket(conn, runtimeStatus);
    if (bucket !== healthState) return false;
  }

  return true;
};

/**
 * Validación clara para formulario de Servidor SQL (alta/edición).
 */
export const validateSqlServerForm = (formData, isEditing = false) => {
  const errors = {};
  if (!String(formData?.name || '').trim()) {
    errors.name = 'Ingresa un nombre para identificar esta conexión.';
  }
  if (!String(formData?.system_type || '').trim() || String(formData?.system_type) === '__NUEVO__') {
    errors.system_type = 'Selecciona un tipo de sistema válido.';
  }
  if (!String(formData?.host || '').trim()) {
    errors.host = 'Ingresa el host o dirección IP del servidor.';
  }
  const portNum = Number(formData?.port);
  if (!Number.isInteger(portNum) || portNum < 1 || portNum > 65535) {
    errors.port = 'El puerto debe ser un número entero entre 1 y 65535 (por ejemplo 1433).';
  }
  if (!String(formData?.database || '').trim()) {
    errors.database = 'Ingresa el nombre de la base de datos.';
  }
  if (!String(formData?.username || '').trim()) {
    errors.username = 'Ingresa el usuario de conexión.';
  }
  if (!isEditing && !String(formData?.password || '').trim()) {
    errors.password = 'Ingresa la contraseña para crear la nueva conexión.';
  }

  const messages = Object.values(errors);
  return {
    valid: messages.length === 0,
    errors,
    message: messages[0] || '',
  };
};

/**
 * Validación clara para formulario de Conexión API Local (alta/edición).
 */
export const validateApiConnectionForm = (formData) => {
  const errors = {};
  if (!String(formData?.name || '').trim()) {
    errors.name = 'Ingresa un nombre para identificar esta conexión API.';
  }
  const url = String(formData?.url || '').trim();
  if (!url) {
    errors.url = 'Ingresa la dirección web (URL) del servicio local.';
  } else if (!/^https?:\/\/.+/i.test(url)) {
    errors.url = 'La URL debe iniciar con http:// o https:// (por ejemplo https://servidor-local/query).';
  }
  if (!String(formData?.tipo || '').trim() || String(formData?.tipo) === '__NUEVO__') {
    errors.tipo = 'Selecciona un tipo de sistema válido.';
  }
  const messages = Object.values(errors);
  return {
    valid: messages.length === 0,
    errors,
    message: messages[0] || '',
  };
};

/**
 * Combina y deduplica opciones de Tipos de Sistema desde /catalogos/sistemas/activos
 * (Sistema_Catalogo) y /catalogos/sistemas-capacidades (Sistema_Tipos), conservando
 * cualquier valor actual para no dejar selectores en blanco al editar o crear.
 */
export const mergeSystemTypeOptions = (
  activosList = [],
  capacidadesList = [],
  currentValue = ''
) => {
  const byCode = new Map();

  const pushItem = (rawCode, rawDesc) => {
    const code = String(rawCode || '').trim();
    if (!code || code === '__NUEVO__') return;
    const key = code.toUpperCase();
    const desc = String(rawDesc || code).trim() || code;
    if (!byCode.has(key)) {
      byCode.set(key, { Codigo: code, Descripcion: desc });
    }
  };

  if (Array.isArray(activosList)) {
    for (const item of activosList) {
      if (!item || typeof item !== 'object') continue;
      pushItem(
        item.Codigo ?? item.codigo ?? item.codigo_sistema,
        item.Descripcion ?? item.descripcion ?? item.nombre_sistema ?? item.Codigo
      );
    }
  }

  if (Array.isArray(capacidadesList)) {
    for (const item of capacidadesList) {
      if (!item || typeof item !== 'object') continue;
      pushItem(
        item.codigo_sistema ?? item.Codigo ?? item.codigo,
        item.nombre_sistema ?? item.Descripcion ?? item.descripcion ?? item.codigo_sistema
      );
    }
  }

  const currentClean = String(currentValue || '').trim();
  if (currentClean && currentClean !== '__NUEVO__' && !byCode.has(currentClean.toUpperCase())) {
    pushItem(currentClean, currentClean);
  }

  return Array.from(byCode.values()).sort((a, b) =>
    a.Descripcion.localeCompare(b.Descripcion, 'es', { sensitivity: 'base' })
  );
};
