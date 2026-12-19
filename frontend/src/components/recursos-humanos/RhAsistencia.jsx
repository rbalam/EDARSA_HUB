/**
 * EDARSA HUB - RH Registro de Asistencia V1.0
 * ===========================================
 * Gestión operativa del reloj checador conectada a los endpoints
 * canónicos certificados de EDARSA HUB (/api/rrhh/asistencia).
 *
 * Fuente de verdad SQL: RH_Reloj_Checador + RH_Colaboradores_Expediente (HCM).
 * Autorización: fail-closed vía backend (/api/auth/me/effective-permissions y
 * require_explicit_permission_dual("recursos_humanos.VALIDAR")).
 */

import React, { useState, useEffect, useCallback, useMemo } from 'react';
import api from '../../lib/api';
import logger from '../../services/logger';
import { toast } from 'sonner';
import { Card, CardContent } from '../ui/card';
import { Button } from '../ui/button';
import { Input } from '../ui/input';
import { Label } from '../ui/label';
import {
  Clock,
  Plus,
  RefreshCw,
  CheckCircle2,
  AlertCircle,
  MapPin,
  ShieldCheck,
  ShieldAlert,
  Filter,
  X,
  LogIn,
  LogOut,
  ChevronLeft,
  ChevronRight,
  Calendar,
  Users,
} from 'lucide-react';
import { RhLoadingState, RhEmptyState } from './shared/RhSharedComponents';

export const VALIDAR_ASISTENCIA_PERMISSION = 'recursos_humanos.VALIDAR';
const DEFAULT_LIMIT = 50;
const MAX_GEO_LENGTH = 500;

const extractApiErrorMessage = (error, fallbackMessage) => {
  const status = error?.response?.status;
  const detail = error?.response?.data?.detail;
  if (typeof detail === 'string' && detail.trim()) {
    return detail.trim();
  }
  if (Array.isArray(detail) && detail.length > 0) {
    const firstMsg = detail[0]?.msg;
    if (typeof firstMsg === 'string' && firstMsg.trim()) {
      return firstMsg.trim();
    }
  }
  if (status === 401) {
    return 'Tu sesión expiró. Inicia sesión nuevamente para continuar.';
  }
  if (status === 403) {
    return 'No cuentas con permisos o alcance de sucursal para esta acción.';
  }
  if (status === 422) {
    return 'Los datos ingresados no son válidos. Revisa los campos requeridos.';
  }
  return fallbackMessage;
};

const extractAllowedSucursalIds = (scope) => {
  if (!scope || typeof scope !== 'object') {
    return [];
  }
  const byServer = scope.sucursales_por_server;
  if (!byServer || typeof byServer !== 'object') {
    return [];
  }
  const ids = new Set();
  Object.values(byServer).forEach((items) => {
    if (!Array.isArray(items)) return;
    items.forEach((raw) => {
      const parsed = Number.parseInt(String(raw).trim(), 10);
      if (Number.isInteger(parsed) && parsed > 0) {
        ids.add(parsed);
      }
    });
  });
  return Array.from(ids).sort((a, b) => a - b);
};

const formatFechaHora = (raw) => {
  if (!raw) return 'Sin fecha';
  const date = new Date(raw);
  if (Number.isNaN(date.getTime())) {
    return String(raw);
  }
  try {
    return date.toLocaleString('es-MX', {
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    });
  } catch (e) {
    return date.toISOString();
  }
};

export default function RhAsistencia({ sucursales = [] }) {
  // Datos principales
  const [asistencias, setAsistencias] = useState([]);
  const [colaboradores, setColaboradores] = useState([]);
  const [loading, setLoading] = useState(false);
  const [loadingColaboradores, setLoadingColaboradores] = useState(false);
  const [errorMsg, setErrorMsg] = useState('');

  // Permisos efectivos (fail-closed: por defecto sin permiso de validación)
  const [canValidate, setCanValidate] = useState(false);
  const [permissionsLoaded, setPermissionsLoaded] = useState(false);
  const [permissionsError, setPermissionsError] = useState(false);
  const [scopeInfo, setScopeInfo] = useState({
    loaded: false,
    tieneAccesoGlobal: null,
    allowedSucursalIds: [],
  });

  // Filtros
  const [filtroSucursal, setFiltroSucursal] = useState('');
  const [filtroColaborador, setFiltroColaborador] = useState('');
  const [modoFecha, setModoFecha] = useState('rango'); // 'especifica' | 'rango'
  const [filtroFecha, setFiltroFecha] = useState('');
  const [filtroFechaDesde, setFiltroFechaDesde] = useState('');
  const [filtroFechaHasta, setFiltroFechaHasta] = useState('');
  const [page, setPage] = useState(1);
  const [limit, setLimit] = useState(DEFAULT_LIMIT);

  // Modal Registrar Asistencia
  const [modalRegistroOpen, setModalRegistroOpen] = useState(false);
  const [formRegistro, setFormRegistro] = useState({
    colaborador_id: '',
    tipo_registro: 'Entrada',
    geolocalizacion: '',
  });
  const [savingRegistro, setSavingRegistro] = useState(false);
  const [registroError, setRegistroError] = useState('');
  const [geoLoading, setGeoLoading] = useState(false);
  const [geoStatusMsg, setGeoStatusMsg] = useState('');

  // Modal Confirmar Validación Gerencial
  const [registroAValidar, setRegistroAValidar] = useState(null);
  const [validatingId, setValidatingId] = useState(null);

  // Cargar permisos efectivos y alcance RBAC desde backend (fail-closed)
  const loadEffectivePermissions = useCallback(async () => {
    try {
      const response = await api.get('/auth/me/effective-permissions');
      const payload = response?.data || {};
      const flat = Array.isArray(payload.permissions_flat)
        ? payload.permissions_flat.map((p) => String(p || '').trim())
        : [];
      const hasValidar = flat.includes(VALIDAR_ASISTENCIA_PERMISSION);
      const scope = payload.scope || {};
      const tieneAccesoGlobal = scope.tiene_acceso_global === true;
      const allowedSucursalIds = extractAllowedSucursalIds(scope);

      setCanValidate(hasValidar);
      setPermissionsError(false);
      setScopeInfo({
        loaded: true,
        tieneAccesoGlobal,
        allowedSucursalIds,
      });
    } catch (error) {
      logger.error('Error cargando permisos efectivos para asistencia:', error);
      // Fail-closed: nunca asumir permisos si falla la consulta
      setCanValidate(false);
      setPermissionsError(true);
      setScopeInfo({
        loaded: true,
        tieneAccesoGlobal: false,
        allowedSucursalIds: [],
      });
    } finally {
      setPermissionsLoaded(true);
    }
  }, []);

  // Sucursales visibles restringidas al alcance efectivo cuando aplica
  const sucursalesDisponibles = useMemo(() => {
    if (!Array.isArray(sucursales)) return [];
    if (
      scopeInfo.loaded &&
      scopeInfo.tieneAccesoGlobal === false &&
      scopeInfo.allowedSucursalIds.length > 0
    ) {
      const allowedSet = new Set(scopeInfo.allowedSucursalIds);
      return sucursales.filter((s) => allowedSet.has(Number(s.SucursalID)));
    }
    return sucursales;
  }, [sucursales, scopeInfo]);

  // Cargar colaboradores activos (respetando sucursal filtrada y alcance backend)
  const loadColaboradores = useCallback(async () => {
    setLoadingColaboradores(true);
    try {
      const params = {
        estatus: 'Activo',
        page: 1,
        limit: 200,
      };
      if (filtroSucursal) {
        params.sucursal_id = Number(filtroSucursal);
      }
      const response = await api.get('/rrhh/colaboradores', { params });
      const rows = response?.data?.colaboradores;
      setColaboradores(Array.isArray(rows) ? rows : []);
    } catch (error) {
      logger.error('Error cargando colaboradores para asistencia:', error);
      setColaboradores([]);
    } finally {
      setLoadingColaboradores(false);
    }
  }, [filtroSucursal]);

  // Cargar registros de asistencia
  const loadAsistencias = useCallback(async () => {
    if (
      modoFecha === 'rango' &&
      filtroFechaDesde &&
      filtroFechaHasta &&
      filtroFechaDesde > filtroFechaHasta
    ) {
      setErrorMsg('La fecha inicial no puede ser mayor que la fecha final.');
      setAsistencias([]);
      return;
    }

    setLoading(true);
    setErrorMsg('');
    try {
      const params = { page, limit };
      if (filtroSucursal) params.sucursal_id = Number(filtroSucursal);
      if (filtroColaborador) params.colaborador_id = Number(filtroColaborador);
      if (modoFecha === 'especifica' && filtroFecha) {
        params.fecha = filtroFecha;
      } else if (modoFecha === 'rango') {
        if (filtroFechaDesde) params.fecha_desde = filtroFechaDesde;
        if (filtroFechaHasta) params.fecha_hasta = filtroFechaHasta;
      }

      const response = await api.get('/rrhh/asistencia', { params });
      const rows = response?.data?.asistencias;
      setAsistencias(Array.isArray(rows) ? rows : []);
    } catch (error) {
      logger.error('Error cargando asistencias:', error);
      const message = extractApiErrorMessage(
        error,
        'No se pudo cargar el registro de asistencia. Intenta nuevamente.'
      );
      setErrorMsg(message);
      setAsistencias([]);
    } finally {
      setLoading(false);
    }
  }, [
    page,
    limit,
    filtroSucursal,
    filtroColaborador,
    modoFecha,
    filtroFecha,
    filtroFechaDesde,
    filtroFechaHasta,
  ]);

  useEffect(() => {
    loadEffectivePermissions();
  }, [loadEffectivePermissions]);

  useEffect(() => {
    loadColaboradores();
  }, [loadColaboradores]);

  useEffect(() => {
    loadAsistencias();
  }, [loadAsistencias]);

  // Resumen de la página visible (presentación pura de los datos devueltos por backend)
  const resumenVista = useMemo(() => {
    let entradas = 0;
    let salidas = 0;
    let validadas = 0;
    let pendientes = 0;
    asistencias.forEach((item) => {
      if (item.Tipo_Registro === 'Entrada') entradas += 1;
      else if (item.Tipo_Registro === 'Salida') salidas += 1;
      if (item.Validado_Gerencia) validadas += 1;
      else pendientes += 1;
    });
    return {
      total: asistencias.length,
      entradas,
      salidas,
      validadas,
      pendientes,
    };
  }, [asistencias]);

  const handleSucursalChange = (value) => {
    setFiltroSucursal(value);
    setFiltroColaborador('');
    setPage(1);
  };

  const handleColaboradorFilterChange = (value) => {
    setFiltroColaborador(value);
    setPage(1);
  };

  const handleModoFechaChange = (nextMode) => {
    setModoFecha(nextMode);
    if (nextMode === 'especifica') {
      setFiltroFechaDesde('');
      setFiltroFechaHasta('');
    } else {
      setFiltroFecha('');
    }
    setPage(1);
  };

  const handleLimpiarFiltros = () => {
    setFiltroSucursal('');
    setFiltroColaborador('');
    setFiltroFecha('');
    setFiltroFechaDesde('');
    setFiltroFechaHasta('');
    setPage(1);
    setErrorMsg('');
  };

  const handleAbrirModalRegistro = () => {
    setFormRegistro({
      colaborador_id: filtroColaborador || '',
      tipo_registro: 'Entrada',
      geolocalizacion: '',
    });
    setRegistroError('');
    setGeoStatusMsg('');
    setModalRegistroOpen(true);
  };

  const handleCapturarGeolocalizacion = () => {
    setGeoStatusMsg('');
    if (typeof navigator === 'undefined' || !navigator.geolocation) {
      setGeoStatusMsg(
        'Tu navegador no soporta geolocalización. Puedes registrar sin ubicación o ingresarla manualmente.'
      );
      return;
    }

    setGeoLoading(true);
    navigator.geolocation.getCurrentPosition(
      (position) => {
        const lat = Number(position?.coords?.latitude).toFixed(6);
        const lng = Number(position?.coords?.longitude).toFixed(6);
        setFormRegistro((prev) => ({
          ...prev,
          geolocalizacion: `${lat}, ${lng}`,
        }));
        setGeoStatusMsg('Ubicación capturada correctamente.');
        setGeoLoading(false);
      },
      (geoError) => {
        let msg = 'No fue posible obtener la ubicación. Puedes continuar sin ella.';
        if (geoError?.code === 1) {
          msg = 'Permiso de ubicación denegado. Puedes continuar sin geolocalización.';
        } else if (geoError?.code === 2) {
          msg = 'Ubicación no disponible en este dispositivo. Puedes continuar sin ella.';
        } else if (geoError?.code === 3) {
          msg = 'Tiempo agotado al obtener ubicación. Puedes continuar sin ella.';
        }
        setGeoStatusMsg(msg);
        setGeoLoading(false);
      },
      {
        enableHighAccuracy: false,
        timeout: 8000,
        maximumAge: 60000,
      }
    );
  };

  const handleGuardarRegistro = async (event) => {
    if (event) event.preventDefault();
    setRegistroError('');

    const colabId = Number.parseInt(String(formRegistro.colaborador_id || ''), 10);
    if (!Number.isInteger(colabId) || colabId <= 0) {
      setRegistroError('Selecciona un colaborador activo para registrar la asistencia.');
      return;
    }
    if (formRegistro.tipo_registro !== 'Entrada' && formRegistro.tipo_registro !== 'Salida') {
      setRegistroError('El tipo de registro debe ser Entrada o Salida.');
      return;
    }

    const geoTrimmed = String(formRegistro.geolocalizacion || '').trim();
    if (geoTrimmed.length > MAX_GEO_LENGTH) {
      setRegistroError(`La geolocalización no puede exceder ${MAX_GEO_LENGTH} caracteres.`);
      return;
    }

    setSavingRegistro(true);
    try {
      const payload = {
        colaborador_id: colabId,
        tipo_registro: formRegistro.tipo_registro,
        ...(geoTrimmed ? { geolocalizacion: geoTrimmed } : {}),
      };
      const response = await api.post('/rrhh/asistencia', payload);
      const checkId = response?.data?.check_id;
      toast.success(
        checkId
          ? `Asistencia registrada correctamente (#${checkId}).`
          : 'Asistencia registrada correctamente.'
      );
      setModalRegistroOpen(false);
      setPage(1);
      await loadAsistencias();
    } catch (error) {
      logger.error('Error registrando asistencia:', error);
      const msg = extractApiErrorMessage(
        error,
        'No se pudo registrar la asistencia. Verifica que el colaborador esté activo y dentro de tu sucursal.'
      );
      setRegistroError(msg);
      toast.error(msg);
    } finally {
      setSavingRegistro(false);
    }
  };

  const handleConfirmarValidacion = async () => {
    if (!registroAValidar || !canValidate) return;

    const checkId = registroAValidar.CheckID;
    setValidatingId(checkId);
    try {
      await api.put(`/rrhh/asistencia/${checkId}/validar`);
      toast.success(`Registro #${checkId} validado correctamente.`);
      setRegistroAValidar(null);
      await loadAsistencias();
    } catch (error) {
      logger.error('Error validando asistencia:', error);
      const msg = extractApiErrorMessage(
        error,
        'No se pudo validar el registro. Verifica el permiso recursos_humanos.VALIDAR y tu alcance de sucursal.'
      );
      toast.error(msg);
    } finally {
      setValidatingId(null);
    }
  };

  const hasNextPage = asistencias.length >= limit;

  return (
    <div className="space-y-4" data-testid="rh-asistencia">
      {/* Encabezado operativo */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-zinc-900 flex items-center gap-2">
            <Clock className="h-5 w-5 text-zinc-700" />
            Registro de Asistencia
          </h2>
          <p className="text-xs text-zinc-500">
            Reloj checador corporativo conectado a RH_Reloj_Checador y expediente HCM (RH_Colaboradores_Expediente).
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={loadAsistencias}
            disabled={loading}
            data-testid="asistencia-refresh-btn"
          >
            <RefreshCw className={`h-4 w-4 mr-1 ${loading ? 'animate-spin' : ''}`} />
            Actualizar
          </Button>
          <Button
            type="button"
            size="sm"
            className="bg-zinc-900 text-white hover:bg-zinc-800"
            onClick={handleAbrirModalRegistro}
            data-testid="asistencia-nuevo-btn"
          >
            <Plus className="h-4 w-4 mr-1" />
            Registrar Asistencia
          </Button>
        </div>
      </div>

      {/* Aviso de permisos RBAC (fail-closed) */}
      {permissionsLoaded && !canValidate && (
        <div
          className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900"
          data-testid="asistencia-rbac-readonly-notice"
        >
          <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5 text-amber-600" />
          <span>
            {permissionsError
              ? 'No se pudieron verificar tus permisos efectivos de validación. La acción de validación gerencial permanece bloqueada por seguridad.'
              : 'La validación gerencial requiere el permiso explícito recursos_humanos.VALIDAR (habilitado para SUPERADMIN y DIRECCION). Puedes consultar y registrar asistencias dentro de tu alcance de sucursal.'}
          </span>
        </div>
      )}

      {/* Indicadores de la vista actual */}
      <div className="grid grid-cols-2 sm:grid-cols-5 gap-3" data-testid="asistencia-resumen">
        <Card>
          <CardContent className="p-3">
            <p className="text-xs text-zinc-500">Registros en vista</p>
            <p className="text-xl font-bold text-zinc-900">{resumenVista.total}</p>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="p-3">
            <p className="text-xs text-zinc-500">Entradas</p>
            <p className="text-xl font-bold text-emerald-700">{resumenVista.entradas}</p>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="p-3">
            <p className="text-xs text-zinc-500">Salidas</p>
            <p className="text-xl font-bold text-sky-700">{resumenVista.salidas}</p>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="p-3">
            <p className="text-xs text-zinc-500">Validadas</p>
            <p className="text-xl font-bold text-green-700">{resumenVista.validadas}</p>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="p-3">
            <p className="text-xs text-zinc-500">Pendientes</p>
            <p className="text-xl font-bold text-amber-700">{resumenVista.pendientes}</p>
          </CardContent>
        </Card>
      </div>

      {/* Panel de filtros */}
      <Card>
        <CardContent className="p-4 space-y-3">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold uppercase tracking-wide text-zinc-500 flex items-center gap-1.5">
              <Filter className="h-3.5 w-3.5" />
              Filtros de consulta
            </span>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={handleLimpiarFiltros}
              data-testid="asistencia-limpiar-filtros-btn"
              className="text-xs text-zinc-600 h-7"
            >
              Limpiar filtros
            </Button>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-4 gap-3">
            {/* Filtro sucursal */}
            <div>
              <Label className="text-xs text-zinc-600">Sucursal</Label>
              <select
                value={filtroSucursal}
                onChange={(e) => handleSucursalChange(e.target.value)}
                className="mt-1 w-full px-3 py-2 border border-zinc-300 rounded-lg text-sm bg-white text-zinc-900"
                data-testid="asistencia-filter-sucursal"
              >
                <option value="">Todas las sucursales autorizadas</option>
                {sucursalesDisponibles.map((s) => (
                  <option key={s.SucursalID} value={s.SucursalID}>
                    {s.Nombre_Sucursal}
                  </option>
                ))}
              </select>
            </div>

            {/* Filtro colaborador */}
            <div>
              <Label className="text-xs text-zinc-600">Colaborador</Label>
              <select
                value={filtroColaborador}
                onChange={(e) => handleColaboradorFilterChange(e.target.value)}
                disabled={loadingColaboradores}
                className="mt-1 w-full px-3 py-2 border border-zinc-300 rounded-lg text-sm bg-white text-zinc-900 disabled:opacity-60"
                data-testid="asistencia-filter-colaborador"
              >
                <option value="">Todos los colaboradores</option>
                {colaboradores.map((c) => (
                  <option key={c.ColaboradorID} value={c.ColaboradorID}>
                    {c.Nombre_Completo}
                  </option>
                ))}
              </select>
            </div>

            {/* Modo fecha */}
            <div>
              <Label className="text-xs text-zinc-600">Tipo de filtro de fecha</Label>
              <select
                value={modoFecha}
                onChange={(e) => handleModoFechaChange(e.target.value)}
                className="mt-1 w-full px-3 py-2 border border-zinc-300 rounded-lg text-sm bg-white text-zinc-900"
                data-testid="asistencia-filter-modo-fecha"
              >
                <option value="rango">Rango de fechas</option>
                <option value="especifica">Fecha específica</option>
              </select>
            </div>

            {/* Límite por página */}
            <div>
              <Label className="text-xs text-zinc-600">Registros por página</Label>
              <select
                value={limit}
                onChange={(e) => {
                  setLimit(Number(e.target.value));
                  setPage(1);
                }}
                className="mt-1 w-full px-3 py-2 border border-zinc-300 rounded-lg text-sm bg-white text-zinc-900"
                data-testid="asistencia-filter-limit"
              >
                <option value={25}>25</option>
                <option value={50}>50</option>
                <option value={100}>100</option>
              </select>
            </div>
          </div>

          {/* Controles de fecha */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {modoFecha === 'especifica' ? (
              <div>
                <Label className="text-xs text-zinc-600 flex items-center gap-1">
                  <Calendar className="h-3.5 w-3.5" />
                  Fecha específica
                </Label>
                <Input
                  type="date"
                  value={filtroFecha}
                  onChange={(e) => {
                    setFiltroFecha(e.target.value);
                    setPage(1);
                  }}
                  className="mt-1"
                  data-testid="asistencia-filter-fecha"
                />
              </div>
            ) : (
              <>
                <div>
                  <Label className="text-xs text-zinc-600 flex items-center gap-1">
                    <Calendar className="h-3.5 w-3.5" />
                    Fecha desde
                  </Label>
                  <Input
                    type="date"
                    value={filtroFechaDesde}
                    onChange={(e) => {
                      setFiltroFechaDesde(e.target.value);
                      setPage(1);
                    }}
                    className="mt-1"
                    data-testid="asistencia-filter-fecha-desde"
                  />
                </div>
                <div>
                  <Label className="text-xs text-zinc-600 flex items-center gap-1">
                    <Calendar className="h-3.5 w-3.5" />
                    Fecha hasta
                  </Label>
                  <Input
                    type="date"
                    value={filtroFechaHasta}
                    onChange={(e) => {
                      setFiltroFechaHasta(e.target.value);
                      setPage(1);
                    }}
                    className="mt-1"
                    data-testid="asistencia-filter-fecha-hasta"
                  />
                </div>
              </>
            )}
          </div>
        </CardContent>
      </Card>

      {/* Mensaje de error con reintento */}
      {errorMsg && (
        <div
          className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
          role="alert"
          data-testid="asistencia-error-banner"
        >
          <div className="flex items-center gap-2">
            <AlertCircle className="h-4 w-4 shrink-0 text-red-600" />
            <span>{errorMsg}</span>
          </div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={loadAsistencias}
            data-testid="asistencia-retry-btn"
          >
            Reintentar
          </Button>
        </div>
      )}

      {/* Tabla de asistencias */}
      <Card>
        <CardContent className="p-0">
          {loading ? (
            <RhLoadingState />
          ) : asistencias.length === 0 ? (
            <RhEmptyState
              icon={Clock}
              message="No se encontraron registros de asistencia con los filtros seleccionados."
            />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-sm" data-testid="asistencia-table">
                <thead className="bg-zinc-800 text-white">
                  <tr>
                    <th className="text-left p-3 font-medium">Colaborador</th>
                    <th className="text-left p-3 font-medium">Sucursal / Puesto</th>
                    <th className="text-center p-3 font-medium">Tipo</th>
                    <th className="text-left p-3 font-medium">Fecha y Hora</th>
                    <th className="text-left p-3 font-medium">Ubicación</th>
                    <th className="text-center p-3 font-medium">Estado</th>
                    <th className="text-right p-3 font-medium">Acciones</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-zinc-200">
                  {asistencias.map((row) => {
                    const esEntrada = row.Tipo_Registro === 'Entrada';
                    const validado = Boolean(row.Validado_Gerencia);
                    return (
                      <tr
                        key={row.CheckID}
                        className="hover:bg-zinc-50"
                        data-testid={`asistencia-row-${row.CheckID}`}
                      >
                        <td className="p-3">
                          <div className="font-medium text-zinc-900">
                            {row.Nombre_Completo || `Colaborador #${row.ColaboradorID}`}
                          </div>
                          <div className="text-xs text-zinc-400">
                            ID #{row.ColaboradorID} · Check #{row.CheckID}
                          </div>
                        </td>
                        <td className="p-3">
                          <div className="text-zinc-800">{row.Nombre_Sucursal || 'Sin sucursal'}</div>
                          <div className="text-xs text-zinc-500">{row.Puesto || 'Sin puesto'}</div>
                        </td>
                        <td className="p-3 text-center">
                          <span
                            className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs font-medium ${
                              esEntrada
                                ? 'bg-emerald-100 text-emerald-800'
                                : 'bg-sky-100 text-sky-800'
                            }`}
                          >
                            {esEntrada ? (
                              <LogIn className="h-3.5 w-3.5" />
                            ) : (
                              <LogOut className="h-3.5 w-3.5" />
                            )}
                            {row.Tipo_Registro}
                          </span>
                        </td>
                        <td className="p-3 font-mono text-xs text-zinc-700">
                          {formatFechaHora(row.FechaHora)}
                        </td>
                        <td className="p-3 text-xs text-zinc-600">
                          {row.Geolocalizacion ? (
                            <span className="inline-flex items-center gap-1">
                              <MapPin className="h-3.5 w-3.5 text-zinc-400 shrink-0" />
                              <span className="truncate max-w-[180px]" title={row.Geolocalizacion}>
                                {row.Geolocalizacion}
                              </span>
                            </span>
                          ) : (
                            <span className="text-zinc-400">Sin ubicación</span>
                          )}
                        </td>
                        <td className="p-3 text-center">
                          {validado ? (
                            <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs font-medium bg-green-100 text-green-800">
                              <CheckCircle2 className="h-3.5 w-3.5" />
                              Validado
                            </span>
                          ) : (
                            <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs font-medium bg-amber-100 text-amber-800">
                              <Clock className="h-3.5 w-3.5" />
                              Pendiente
                            </span>
                          )}
                        </td>
                        <td className="p-3 text-right">
                          {validado ? (
                            <span className="text-xs text-green-700 font-medium">Confirmado</span>
                          ) : canValidate ? (
                            <Button
                              type="button"
                              size="sm"
                              variant="outline"
                              disabled={validatingId === row.CheckID}
                              onClick={() => setRegistroAValidar(row)}
                              data-testid={`asistencia-validar-btn-${row.CheckID}`}
                            >
                              <ShieldCheck className="h-3.5 w-3.5 mr-1 text-green-700" />
                              Validar
                            </Button>
                          ) : (
                            <span className="text-xs text-zinc-400">Sin permiso</span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </CardContent>
      </Card>

      {/* Paginación */}
      <div
        className="flex items-center justify-between text-xs text-zinc-600"
        data-testid="asistencia-pagination"
      >
        <span>
          Página {page} · Mostrando {asistencias.length} registro(s)
        </span>
        <div className="flex items-center gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={page <= 1 || loading}
            onClick={() => setPage((prev) => Math.max(1, prev - 1))}
            data-testid="asistencia-prev-page"
          >
            <ChevronLeft className="h-4 w-4 mr-1" />
            Anterior
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={!hasNextPage || loading}
            onClick={() => setPage((prev) => prev + 1)}
            data-testid="asistencia-next-page"
          >
            Siguiente
            <ChevronRight className="h-4 w-4 ml-1" />
          </Button>
        </div>
      </div>

      {/* Modal: Registrar nueva asistencia */}
      {modalRegistroOpen && (
        <div
          className="fixed inset-0 bg-black/60 flex items-center justify-center z-50 p-4"
          data-testid="asistencia-modal-registro"
        >
          <div className="bg-white rounded-xl shadow-2xl w-full max-w-md overflow-hidden">
            <div className="bg-zinc-900 text-white px-5 py-4 flex items-center justify-between">
              <h3 className="text-base font-semibold flex items-center gap-2">
                <Clock className="h-5 w-5" />
                Registrar Asistencia
              </h3>
              <button
                type="button"
                onClick={() => setModalRegistroOpen(false)}
                className="p-1 hover:bg-white/20 rounded"
                aria-label="Cerrar modal de registro"
              >
                <X className="h-5 w-5" />
              </button>
            </div>

            <form onSubmit={handleGuardarRegistro} className="p-5 space-y-4">
              {registroError && (
                <div
                  className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800 flex items-center gap-2"
                  role="alert"
                  data-testid="asistencia-modal-error"
                >
                  <AlertCircle className="h-4 w-4 shrink-0 text-red-600" />
                  <span>{registroError}</span>
                </div>
              )}

              <div>
                <Label className="text-sm font-medium flex items-center gap-1.5">
                  <Users className="h-4 w-4 text-zinc-500" />
                  Colaborador activo *
                </Label>
                <select
                  value={formRegistro.colaborador_id}
                  onChange={(e) =>
                    setFormRegistro((prev) => ({ ...prev, colaborador_id: e.target.value }))
                  }
                  className="mt-1 w-full px-3 py-2 border border-zinc-300 rounded-lg text-sm bg-white"
                  data-testid="asistencia-form-colaborador"
                  required
                >
                  <option value="">Seleccionar colaborador...</option>
                  {colaboradores.map((c) => (
                    <option key={c.ColaboradorID} value={c.ColaboradorID}>
                      {c.Nombre_Completo}
                      {c.Nombre_Sucursal ? ` — ${c.Nombre_Sucursal}` : ''}
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <Label className="text-sm font-medium">Tipo de registro *</Label>
                <div className="grid grid-cols-2 gap-2 mt-1">
                  <button
                    type="button"
                    onClick={() =>
                      setFormRegistro((prev) => ({ ...prev, tipo_registro: 'Entrada' }))
                    }
                    className={`flex items-center justify-center gap-2 py-2.5 px-3 rounded-lg border text-sm font-medium transition-colors ${
                      formRegistro.tipo_registro === 'Entrada'
                        ? 'bg-emerald-600 text-white border-emerald-600'
                        : 'bg-white text-zinc-700 border-zinc-300 hover:bg-zinc-50'
                    }`}
                    data-testid="asistencia-tipo-entrada"
                  >
                    <LogIn className="h-4 w-4" />
                    Entrada
                  </button>
                  <button
                    type="button"
                    onClick={() =>
                      setFormRegistro((prev) => ({ ...prev, tipo_registro: 'Salida' }))
                    }
                    className={`flex items-center justify-center gap-2 py-2.5 px-3 rounded-lg border text-sm font-medium transition-colors ${
                      formRegistro.tipo_registro === 'Salida'
                        ? 'bg-sky-600 text-white border-sky-600'
                        : 'bg-white text-zinc-700 border-zinc-300 hover:bg-zinc-50'
                    }`}
                    data-testid="asistencia-tipo-salida"
                  >
                    <LogOut className="h-4 w-4" />
                    Salida
                  </button>
                </div>
              </div>

              <div>
                <div className="flex items-center justify-between">
                  <Label className="text-sm font-medium">Geolocalización (opcional)</Label>
                  <button
                    type="button"
                    onClick={handleCapturarGeolocalizacion}
                    disabled={geoLoading}
                    className="text-xs text-blue-600 hover:underline inline-flex items-center gap-1 disabled:opacity-50"
                    data-testid="asistencia-geo-btn"
                  >
                    <MapPin className="h-3.5 w-3.5" />
                    {geoLoading ? 'Obteniendo...' : 'Usar ubicación actual'}
                  </button>
                </div>
                <Input
                  value={formRegistro.geolocalizacion}
                  onChange={(e) =>
                    setFormRegistro((prev) => ({ ...prev, geolocalizacion: e.target.value }))
                  }
                  placeholder="Ej. 20.967370, -89.592586 (opcional)"
                  maxLength={MAX_GEO_LENGTH}
                  className="mt-1"
                  data-testid="asistencia-form-geo"
                />
                {geoStatusMsg && (
                  <p className="text-xs text-zinc-500 mt-1" data-testid="asistencia-geo-status">
                    {geoStatusMsg}
                  </p>
                )}
              </div>

              <div className="flex justify-end gap-2 pt-2 border-t">
                <Button
                  type="button"
                  variant="outline"
                  onClick={() => setModalRegistroOpen(false)}
                  disabled={savingRegistro}
                >
                  Cancelar
                </Button>
                <Button
                  type="submit"
                  className="bg-zinc-900 text-white hover:bg-zinc-800"
                  disabled={savingRegistro}
                  data-testid="asistencia-submit-btn"
                >
                  {savingRegistro ? 'Guardando...' : 'Guardar Registro'}
                </Button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Modal: Confirmar validación gerencial */}
      {registroAValidar && (
        <div
          className="fixed inset-0 bg-black/60 flex items-center justify-center z-50 p-4"
          data-testid="asistencia-modal-validar"
        >
          <div className="bg-white rounded-xl shadow-2xl w-full max-w-md overflow-hidden">
            <div className="bg-green-800 text-white px-5 py-4 flex items-center justify-between">
              <h3 className="text-base font-semibold flex items-center gap-2">
                <ShieldCheck className="h-5 w-5" />
                Validar Asistencia
              </h3>
              <button
                type="button"
                onClick={() => setRegistroAValidar(null)}
                className="p-1 hover:bg-white/20 rounded"
                aria-label="Cerrar confirmación de validación"
              >
                <X className="h-5 w-5" />
              </button>
            </div>

            <div className="p-5 space-y-4">
              <p className="text-sm text-zinc-700">
                ¿Confirmas la validación gerencial de este registro de asistencia?
              </p>

              <div className="rounded-lg bg-zinc-50 border border-zinc-200 p-3 text-xs space-y-1.5">
                <div>
                  <span className="text-zinc-500">Registro:</span>{' '}
                  <strong className="text-zinc-900">#{registroAValidar.CheckID}</strong>
                </div>
                <div>
                  <span className="text-zinc-500">Colaborador:</span>{' '}
                  <strong className="text-zinc-900">
                    {registroAValidar.Nombre_Completo || `#${registroAValidar.ColaboradorID}`}
                  </strong>
                </div>
                <div>
                  <span className="text-zinc-500">Sucursal:</span>{' '}
                  <strong className="text-zinc-900">
                    {registroAValidar.Nombre_Sucursal || 'Sin sucursal'}
                  </strong>
                </div>
                <div>
                  <span className="text-zinc-500">Tipo:</span>{' '}
                  <strong className="text-zinc-900">{registroAValidar.Tipo_Registro}</strong>
                </div>
                <div>
                  <span className="text-zinc-500">Fecha y hora:</span>{' '}
                  <strong className="text-zinc-900">
                    {formatFechaHora(registroAValidar.FechaHora)}
                  </strong>
                </div>
              </div>

              <div className="flex justify-end gap-2 pt-2 border-t">
                <Button
                  type="button"
                  variant="outline"
                  onClick={() => setRegistroAValidar(null)}
                  disabled={validatingId !== null}
                >
                  Cancelar
                </Button>
                <Button
                  type="button"
                  className="bg-green-700 text-white hover:bg-green-800"
                  onClick={handleConfirmarValidacion}
                  disabled={validatingId !== null}
                  data-testid="asistencia-confirmar-validar-btn"
                >
                  {validatingId !== null ? 'Validando...' : 'Confirmar Validación'}
                </Button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
