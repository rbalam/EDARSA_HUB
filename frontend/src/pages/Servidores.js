import logger from '../services/logger';
import { useEffect, useState, useCallback, useRef, useMemo } from 'react';
import api from '@/lib/api';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter, DialogDescription } from '@/components/ui/dialog';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Checkbox } from '@/components/ui/checkbox';
import { Textarea } from '@/components/ui/textarea';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Badge } from '@/components/ui/badge';
import { Switch } from '@/components/ui/switch';
import { Plus, Edit, Trash2, Database, Settings, Loader2, Check, Filter, Code, CheckCircle2, AlertCircle, Wifi, WifiOff, Globe, Link2, Clock, Zap, Building2, Eye, EyeOff, RefreshCw, GripVertical, TestTube2, AlertTriangle, Play, Table2, LayoutGrid, List, Minus, Maximize2, X, Move, Mail, History, ScrollText, User, Shield, Lock, Power } from 'lucide-react';
import { toast } from 'sonner';
import RdpImportPreview from '@/components/RdpImportPreview';
import EnterpriseTabLabel from '@/components/navigation/EnterpriseTabLabel';
import QueryConfigWizard from '@/components/QueryConfigWizard';
import UniversalQueryTester from '@/components/UniversalQueryTester';
import ServidoresFilterBar from '@/components/servidores/ServidoresFilterBar';
import { formatNombreSucursal } from '@/lib/formatSucursal';
import { fetchUnidadesNegocio } from '@/services/unidadesNegocioService';
import {
  resolveServidoresPermissions,
  classifyServidoresPermissionsError,
  isCoreProtectedConnection,
  redactSecretPatterns,
  formatSafeLogSummary,
  formatSafeConnectionError,
  apiCompanyOptions,
  summarizeConnectionsHealth,
  buildCatalogFilterOptions,
  matchesConnectionFilters,
  validateSqlServerForm,
  validateApiConnectionForm,
  mergeSystemTypeOptions,
} from './servidoresUtils';

// Histórico: conservar la fecha recibida sin inferir la zona horaria.
const historicalCheckLabel = (status) => status?.historical
  ? `Última prueba registrada: ${status.lastCheck ? String(status.lastCheck).replace('T', ' ') : 'fecha no disponible'}`
  : null;

// Helper: Renderiza indicador de estado del servidor
const StatusIndicator = ({ pingStatus }) => {
  if (pingStatus?.loading) {
    return <span className="absolute -top-1 -right-1 h-3 w-3 rounded-full bg-yellow-400 animate-pulse border-2 border-white" title="Verificando..." />;
  }
  if (pingStatus?.status === 'connected') {
    return <span className="absolute -top-1 -right-1 h-3 w-3 rounded-full bg-green-500 border-2 border-white" title={historicalCheckLabel(pingStatus) || "Online"} />;
  }
  if (pingStatus?.status) {
    return <span className="absolute -top-1 -right-1 h-3 w-3 rounded-full bg-red-500 border-2 border-white" title={historicalCheckLabel(pingStatus) || "Offline"} />;
  }
  return <span className="absolute -top-1 -right-1 h-3 w-3 rounded-full bg-zinc-300 border-2 border-white" title="Sin verificar" />;
};

// Helper: Renderiza botón de estado del servidor
const StatusButton = ({ pingStatus, serverId, onPing, canExecute = true }) => {
  if (pingStatus?.loading) {
    return (
      <Button variant="outline" size="sm" disabled className="h-7 px-3 text-xs border-blue-200 text-blue-600">
        <Loader2 className="h-3 w-3 mr-1 animate-spin" />
        Probando...
      </Button>
    );
  }
  if (!canExecute) {
    if (pingStatus?.status === 'connected') {
      return (
        <Badge
          variant="outline"
          className="h-7 px-2.5 text-xs bg-green-50 border-green-300 text-green-700"
          title={historicalCheckLabel(pingStatus) || `Conectado en ${pingStatus?.responseTime}ms`}
        >
          <Wifi className="h-3 w-3 mr-1" />
          {pingStatus?.historical ? 'Último: Conectado' : `Online (${pingStatus?.responseTime}ms)`}
        </Badge>
      );
    }
    if (pingStatus?.status) {
      return (
        <Badge
          variant="outline"
          className="h-7 px-2.5 text-xs bg-red-50 border-red-300 text-red-700"
          title={historicalCheckLabel(pingStatus) || 'Offline'}
        >
          <WifiOff className="h-3 w-3 mr-1" />
          {pingStatus?.historical ? 'Último: Error' : 'Offline'}
        </Badge>
      );
    }
    return (
      <Badge variant="outline" className="h-7 px-2.5 text-xs border-zinc-200 text-zinc-500">
        Sin evidencia
      </Badge>
    );
  }
  if (pingStatus?.status === 'connected') {
    return (
      <Button
        variant="outline"
        size="sm"
        onClick={() => onPing(serverId)}
        className="h-7 px-3 text-xs bg-green-50 border-green-300 text-green-700 hover:bg-green-100"
        title={historicalCheckLabel(pingStatus) || `Conectado en ${pingStatus?.responseTime}ms`}
        data-testid={`ping-server-btn-${serverId}`}
      >
        <Wifi className="h-3 w-3 mr-1" />
        {pingStatus?.historical ? 'Último: Conectado' : `Online (${pingStatus?.responseTime}ms)`}
      </Button>
    );
  }
  if (pingStatus?.status) {
    return (
      <Button
        variant="outline"
        size="sm"
        onClick={() => onPing(serverId)}
        className="h-7 px-3 text-xs bg-red-50 border-red-300 text-red-700 hover:bg-red-100"
        title={historicalCheckLabel(pingStatus) || 'Offline'}
        data-testid={`ping-server-btn-${serverId}`}
      >
        <WifiOff className="h-3 w-3 mr-1" />
        {pingStatus?.historical ? 'Último: Error' : 'Offline'}
      </Button>
    );
  }
  return (
    <Button
      variant="outline"
      size="sm"
      onClick={() => onPing(serverId)}
      className="h-7 px-3 text-xs border-zinc-200 text-zinc-600 hover:bg-zinc-100"
      data-testid={`ping-server-btn-${serverId}`}
    >
      <Wifi className="h-3 w-3 mr-1" />
      Probar
    </Button>
  );
};

const Servidores = () => {
  const [servers, setServers] = useState([]);
  const [loading, setLoading] = useState(true);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [configDialogOpen, setConfigDialogOpen] = useState(false);
  const [queryWizardOpen, setQueryWizardOpen] = useState(false);
  const [selectedServer, setSelectedServer] = useState(null);
  const [testingConnection, setTestingConnection] = useState(false);
  const [connectionValid, setConnectionValid] = useState(false);

  // Estado para UniversalQueryTester
  const [universalTestOpen, setUniversalTestOpen] = useState(false);
  const [serverForUniversalTest, setServerForUniversalTest] = useState(null);
  const [universalTestConnectionType, setUniversalTestConnectionType] = useState('sql');  // 'sql' | 'api'

  // Estado para configuración de sucursales
  const [sucursalesConfigOpen, setSucursalesConfigOpen] = useState(false);
  const [sucursalesConfig, setSucursalesConfig] = useState([]);
  const [loadingSucursalesConfig, setLoadingSucursalesConfig] = useState(false);
  const [syncingSucursales, setSyncingSucursales] = useState(false);
  const [serverForSucursales, setServerForSucursales] = useState(null);

  // Estado para el tab activo
  const [activeMainTab, setActiveMainTab] = useState('sql');

  // ========== PERMISOS EFECTIVOS RBAC (FAIL-CLOSED) ==========
  const [effectivePermissions, setEffectivePermissions] = useState(null);
  const [effectivePermissionsLoading, setEffectivePermissionsLoading] = useState(true);
  const [effectivePermissionsError, setEffectivePermissionsError] = useState(null);
  const permissions = useMemo(
    () => resolveServidoresPermissions(effectivePermissions, effectivePermissionsLoading),
    [effectivePermissions, effectivePermissionsLoading]
  );

  // ========== CATÁLOGO CANÓNICO DE FILTROS (EMPRESA / UNIDAD / SUCURSAL) ==========
  const [estructuraCatalog, setEstructuraCatalog] = useState(null);
  const [fallbackUnidades, setFallbackUnidades] = useState([]);
  const [loadingEstructuraCatalog, setLoadingEstructuraCatalog] = useState(false);
  const [estructuraCatalogError, setEstructuraCatalogError] = useState(null);
  const [connectionFilters, setConnectionFilters] = useState({
    search: '',
    empresaId: 'all',
    unidadId: 'all',
    sucursalId: 'all',
    activeState: 'all',
    healthState: 'all',
  });

  const handleFilterChange = useCallback((patch) => {
    setConnectionFilters((prev) => ({ ...prev, ...patch }));
  }, []);

  const handleClearFilters = useCallback(() => {
    setConnectionFilters({
      search: '',
      empresaId: 'all',
      unidadId: 'all',
      sucursalId: 'all',
      activeState: 'all',
      healthState: 'all',
    });
  }, []);

  const catalogFilterOptions = useMemo(
    () => buildCatalogFilterOptions(
      estructuraCatalog,
      fallbackUnidades,
      connectionFilters.empresaId,
      connectionFilters.unidadId
    ),
    [estructuraCatalog, fallbackUnidades, connectionFilters.empresaId, connectionFilters.unidadId]
  );

  // ========== ESTADOS DE ERROR, CONFIRMACIÓN Y VALIDACIÓN ==========
  const [sqlLoadError, setSqlLoadError] = useState(null);
  const [vtigerLoadError, setVtigerLoadError] = useState(null);
  const [deleteConfirmTarget, setDeleteConfirmTarget] = useState(null);
  const [deletingTarget, setDeletingTarget] = useState(false);
  const [sqlFormErrors, setSqlFormErrors] = useState({});
  const [apiFormErrors, setApiFormErrors] = useState({});
  const [sqlSaveError, setSqlSaveError] = useState(null);
  const [apiSaveError, setApiSaveError] = useState(null);
  const [savingApi, setSavingApi] = useState(false);
  const [testingSqlDraft, setTestingSqlDraft] = useState(false);
  const [sqlDraftTestResult, setSqlDraftTestResult] = useState(null);
  const [testingApiModal, setTestingApiModal] = useState(false);
  const [apiModalTestResult, setApiModalTestResult] = useState(null);

  // ========== API FACTORY H8 - SOLO LECTURA ==========
  const [apiFactoryOverview, setApiFactoryOverview] = useState({
    apis: 0,
    versions: 0,
    consumers: 0,
    grants: 0
  });
  const [apiFactoryApis, setApiFactoryApis] = useState([]);
  const [apiFactoryConsumers, setApiFactoryConsumers] = useState([]);
  const [loadingApiFactory, setLoadingApiFactory] = useState(false);
  const [apiFactoryError, setApiFactoryError] = useState(null);

  const loadApiFactory = useCallback(async () => {
    setLoadingApiFactory(true);
    setApiFactoryError(null);
    try {
      const [overviewResponse, apisResponse, consumersResponse] = await Promise.all([
        api.get('/integrations-center/api-factory/overview'),
        api.get('/integrations-center/api-factory/apis'),
        api.get('/integrations-center/api-factory/consumers')
      ]);
      setApiFactoryOverview(overviewResponse.data?.data || {
        apis: 0,
        versions: 0,
        consumers: 0,
        grants: 0
      });
      setApiFactoryApis(apisResponse.data?.data || []);
      setApiFactoryConsumers(consumersResponse.data?.data || []);
    } catch (error) {
      logger.error('Error cargando API Factory:', formatSafeLogSummary(error));
      setApiFactoryOverview({ apis: 0, versions: 0, consumers: 0, grants: 0 });
      setApiFactoryApis([]);
      setApiFactoryConsumers([]);
      const safeMsg = formatSafeConnectionError(error, 'No se pudo cargar el catálogo de API Factory.');
      setApiFactoryError(safeMsg);
      toast.error(safeMsg);
    } finally {
      setLoadingApiFactory(false);
    }
  }, []);

  // ========== ESTADO BITÁCORA ADMIN CORE ==========
  const [coreAuditLog, setCoreAuditLog] = useState([]);
  const [loadingCoreAudit, setLoadingCoreAudit] = useState(false);
  const [coreAuditError, setCoreAuditError] = useState(null);
  const [coreAuditFilter, setCoreAuditFilter] = useState({
    search: '',
    serverId: '',
    serverName: '',
    status: 'all',
  });

  // Cargar bitácora de acciones CORE (lectura SQL-First de Servidores_Conexiones_Log)
  const loadCoreAuditLog = useCallback(async (serverIdOverride = null) => {
    setLoadingCoreAudit(true);
    setCoreAuditError(null);
    try {
      const effectiveServerId = serverIdOverride !== null ? serverIdOverride : coreAuditFilter.serverId;
      const params = { limit: 100 };
      if (effectiveServerId) {
        params.server_id = effectiveServerId;
      }
      const response = await api.get('/admin/core-connections/audit-log', { params });
      setCoreAuditLog(response.data?.data || []);
    } catch (error) {
      logger.error('Error cargando bitácora CORE:', formatSafeLogSummary(error));
      const safeMsg = error?.response?.status === 403
        ? 'La bitácora de conexiones CORE requiere perfil SuperAdministrador para su consulta.'
        : formatSafeConnectionError(error, 'No se pudo cargar el historial de ejecuciones.');
      setCoreAuditError(safeMsg);
      setCoreAuditLog([]);
    } finally {
      setLoadingCoreAudit(false);
    }
  }, [coreAuditFilter.serverId]);

  // Cargar bitácora cuando se abre su tab (lazy)
  useEffect(() => {
    if (activeMainTab === 'bitacora' && permissions.canView) {
      loadCoreAuditLog();
    }
    if (activeMainTab === 'api-factory' && permissions.canView) {
      loadApiFactory();
    }
  }, [activeMainTab, loadCoreAuditLog, loadApiFactory, permissions.canView]);

  // Estado para Conexiones API
  const [apiConnections, setApiConnections] = useState([]);
  const [loadingApis, setLoadingApis] = useState(false);
  const [apiLoadError, setApiLoadError] = useState(null);
  const [apiDialogOpen, setApiDialogOpen] = useState(false);
  const [editingApi, setEditingApi] = useState(null);
  const [apiFormData, setApiFormData] = useState({
    name: '',
    url: '',
    api_key: '',
    tipo: 'MPRO',
    activo: true,
    visible_en_operaciones: false
  });
  const [apiOperationalUnits, setApiOperationalUnits] = useState([]);
  const [apiAssignments, setApiAssignments] = useState([]);
  const [selectedApiUnitId, setSelectedApiUnitId] = useState('');
  const [businessUnits, setBusinessUnits] = useState([]);
  const [eligibleBranches, setEligibleBranches] = useState([]);
  const [businessUnitId, setBusinessUnitId] = useState('');
  const [selectedBranchId, setSelectedBranchId] = useState('');
  const [businessUnitError, setBusinessUnitError] = useState('');
  const [businessUnitEmptyReason, setBusinessUnitEmptyReason] = useState('');
  const [savingApiAssignment, setSavingApiAssignment] = useState(false);
  const businessUnitRequest = useRef(0);

  const loadBusinessUnits = async (id, empresaId = null) => {
    const seq = ++businessUnitRequest.current;
    setBusinessUnitId('');
    setSelectedBranchId('');
    setBusinessUnits([]);
    setEligibleBranches([]);
    setBusinessUnitError('');
    setBusinessUnitEmptyReason('');
    try {
      const qs = empresaId ? `?empresa_id=${encodeURIComponent(empresaId)}` : '';
      const res = await api.get(`/api-connections/${id}/business-units${qs}`);
      if (seq !== businessUnitRequest.current) return;
      if (!res.data?.success || !Array.isArray(res.data.data)) throw new Error();
      setBusinessUnits(res.data.data);
      setEligibleBranches(Array.isArray(res.data.eligible_branches) ? res.data.eligible_branches : []);
      setBusinessUnitEmptyReason(String(res.data?.meta?.empty_reason || ''));
    } catch (error) {
      if (seq === businessUnitRequest.current) {
        setBusinessUnitError(
          formatSafeConnectionError(error, 'No se pudo cargar el catálogo de unidades.')
        );
      }
    }
  };
  const [selectedApiCreateEmpresaId, setSelectedApiCreateEmpresaId] = useState('');
  const [loadingApiAssignments, setLoadingApiAssignments] = useState(false);
  const [apiReplicationPolicy, setApiReplicationPolicy] = useState({
    enabled: true,
    cutoff_time: '',
    timezone: ''
  });
  const [savingApiReplicationPolicy, setSavingApiReplicationPolicy] = useState(false);
  const [apiTimezoneOptions] = useState(() => {
    try {
      return Intl.supportedValuesOf('timeZone') || [];
    } catch {
      return [];
    }
  });

  // Estado para sección de consulta de prueba en el modal de conexión API
  // CONSULTA DEFAULT para nuevas conexiones: prueba técnica básica
  const DEFAULT_SQL_QUERY = 'SELECT TOP 1 name FROM sys.tables ORDER BY name';

  const [queryTestData, setQueryTestData] = useState({
    tipo_uso: 'Otro',
    nombre_consulta: '',
    sql_query: DEFAULT_SQL_QUERY,
    timeout: 30
  });
  const [testingQuery, setTestingQuery] = useState(false);
  const [queryTestResult, setQueryTestResult] = useState(null);

  // Tipos de uso disponibles
  const TIPOS_USO = ['Ventas del día', 'Inventario', 'Cortes', 'Compras', 'Otro'];

  // Estado para vista compacta (APIs y Servidores SQL)
  const [apiViewMode, setApiViewMode] = useState('cards'); // 'cards' | 'list'
  const [sqlViewMode, setSqlViewMode] = useState('cards'); // 'cards' | 'list'

  // Estado para modal arrastrable (API y SQL)
  const [apiModalPosition, setApiModalPosition] = useState({ x: 0, y: 0 });
  const [sqlModalPosition, setSqlModalPosition] = useState({ x: 0, y: 0 });
  const [isDragging, setIsDragging] = useState(false);
  const [dragOffset, setDragOffset] = useState({ x: 0, y: 0 });
  const [apiModalMinimized, setApiModalMinimized] = useState(false);
  const [sqlModalMinimized, setSqlModalMinimized] = useState(false);

  // ========== ESTADO VTIGER CRM ==========
  const [vtigerConnections, setVtigerConnections] = useState([]);
  const [loadingVtiger, setLoadingVtiger] = useState(false);
  const [vtigerDialogOpen, setVtigerDialogOpen] = useState(false);
  const [editingVtiger, setEditingVtiger] = useState(null);
  const [vtigerFormData, setVtigerFormData] = useState({
    name: 'Vtiger CRM',
    base_url: '',
    username: '',
    access_key: '',
    sync_modules: ['Leads', 'Contacts', 'Accounts', 'Potentials'],
    sync_direction: 'bidirectional',
    active: true
  });
  const [testingVtiger, setTestingVtiger] = useState(false);
  const [vtigerTestResult, setVtigerTestResult] = useState(null);
  const [vtigerTestStatus, setVtigerTestStatus] = useState({}); // { connection_id: { status, message, loading } }

  // Estado para tipos de sistema (cargados desde catálogo canónico)
  const [tiposSistema, setTiposSistema] = useState([]);
  const [loadingTiposSistema, setLoadingTiposSistema] = useState(false);
  const [tiposSistemaError, setTiposSistemaError] = useState(null);
  const [permisosSistemas, setPermisosSistemas] = useState({
    puede_crear: false,
    puede_solicitar: false,
    mostrar_nuevo: false
  });

  // Estado para modal de nuevo tipo de sistema (contextual: 'sql' | 'api')
  const [nuevoSistemaModalOpen, setNuevoSistemaModalOpen] = useState(false);
  const [nuevoSistemaContext, setNuevoSistemaContext] = useState('sql');
  const [nuevoSistemaDescripcion, setNuevoSistemaDescripcion] = useState('');
  const [nuevoSistemaError, setNuevoSistemaError] = useState(null);
  const [creandoSistema, setCreandoSistema] = useState(false);

  // Cargar tipos de sistema desde catálogo canónico sin bloquear el selector ni perder permisos.
  // Fuente primaria para alta y permisos: /catalogos/sistemas/activos (Sistema_Catalogo).
  // Fuente complementaria (opcional, no fatal): /catalogos/sistemas-capacidades (Sistema_Tipos).
  const loadTiposSistema = async () => {
    setLoadingTiposSistema(true);
    setTiposSistemaError(null);
    try {
      let activosRows = [];
      let capacidadesRows = [];
      let resolvedPermisos = null;
      let anySuccess = false;

      const [activosResult, capacidadesResult] = await Promise.allSettled([
        api.get('/catalogos/sistemas/activos', { timeout: 10000 }),
        api.get('/catalogos/sistemas-capacidades', { timeout: 10000 }),
      ]);

      if (activosResult.status === 'fulfilled') {
        const resData = activosResult.value?.data || {};
        if (resData.permisos && typeof resData.permisos === 'object') {
          resolvedPermisos = {
            puede_crear: Boolean(resData.permisos.puede_crear),
            puede_solicitar: Boolean(resData.permisos.puede_solicitar),
            mostrar_nuevo: Boolean(
              resData.permisos.mostrar_nuevo
              ?? (resData.permisos.puede_crear || resData.permisos.puede_solicitar)
            ),
          };
        }
        if (resData.success && Array.isArray(resData.data)) {
          activosRows = resData.data;
          anySuccess = true;
        }
      }

      if (capacidadesResult.status === 'fulfilled') {
        const capData = capacidadesResult.value?.data || {};
        if (capData.success && Array.isArray(capData.data)) {
          capacidadesRows = capData.data;
          anySuccess = true;
        }
      }

      const merged = mergeSystemTypeOptions(activosRows, capacidadesRows);
      setTiposSistema(merged);

      if (resolvedPermisos) {
        setPermisosSistemas(resolvedPermisos);
      } else {
        setPermisosSistemas({
          puede_crear: false,
          puede_solicitar: false,
          mostrar_nuevo: false,
        });
      }

      if (!anySuccess) {
        const failedReason = activosResult.status === 'rejected'
          ? activosResult.reason
          : capacidadesResult.status === 'rejected'
            ? capacidadesResult.reason
            : null;
        setTiposSistemaError(
          formatSafeConnectionError(failedReason, 'No se pudo cargar el catálogo de tipos de sistema.')
        );
      }
    } catch (error) {
      logger.error('Error cargando tipos de sistema:', formatSafeLogSummary(error));
      // Fail closed: el catalogo canonico es la unica autoridad.
      setTiposSistema([]);
      setTiposSistemaError(
        formatSafeConnectionError(error, 'No se pudo cargar el catálogo de tipos de sistema.')
      );
    } finally {
      setLoadingTiposSistema(false);
    }
  };

  const openNuevoSistemaModal = (context = 'sql') => {
    if (!permisosSistemas.mostrar_nuevo) {
      toast.error('No tienes permiso para crear ni solicitar tipos de sistema.');
      return;
    }
    setNuevoSistemaContext(context);
    setNuevoSistemaDescripcion('');
    setNuevoSistemaError(null);
    setNuevoSistemaModalOpen(true);
  };

  // Crear o solicitar nuevo tipo de sistema respetando contexto (SQL o API)
  const handleCrearNuevoSistema = async () => {
    if (!permisosSistemas.puede_crear && !permisosSistemas.puede_solicitar) {
      const msg = 'No tienes permiso para crear ni solicitar tipos de sistema.';
      setNuevoSistemaError(msg);
      toast.error(msg);
      return;
    }
    const cleanDesc = nuevoSistemaDescripcion.trim();
    if (!cleanDesc) {
      setNuevoSistemaError('La descripción es obligatoria.');
      toast.error('La descripción es obligatoria');
      return;
    }

    setCreandoSistema(true);
    setNuevoSistemaError(null);
    try {
      // Si puede crear, crear directamente. Si solo puede solicitar, solicitar.
      const endpoint = permisosSistemas.puede_crear 
        ? '/catalogos/sistemas' 
        : '/catalogos/sistemas/solicitar';

      const response = await api.post(endpoint, {
        datos: {
          Descripcion: cleanDesc
        }
      });

      if (response.data?.success) {
        if (permisosSistemas.puede_crear) {
          const createdCode = response.data.codigo || response.data.Codigo || response.data.data?.codigo || response.data.data?.Codigo;
          const createdDesc = response.data.descripcion || response.data.Descripcion || response.data.data?.descripcion || cleanDesc;
          toast.success(`Sistema "${createdDesc}" creado exitosamente`);
          await loadTiposSistema();
          if (createdCode) {
            setTiposSistema((prev) =>
              mergeSystemTypeOptions(
                [...prev, { Codigo: createdCode, Descripcion: createdDesc }],
                [],
                createdCode
              )
            );
            if (nuevoSistemaContext === 'api') {
              setApiFormData((prev) => ({ ...prev, tipo: createdCode }));
              setApiFormErrors((prev) => ({ ...prev, tipo: undefined }));
            } else {
              setFormData((prev) => ({ ...prev, system_type: createdCode }));
              setSqlFormErrors((prev) => ({ ...prev, system_type: undefined }));
            }
          }
        } else {
          // Solicitud enviada
          toast.success('Solicitud enviada para autorización');
        }
        setNuevoSistemaModalOpen(false);
        setNuevoSistemaDescripcion('');
        setNuevoSistemaError(null);
      } else {
        const safeMsg = redactSecretPatterns(response.data?.message || 'Error al procesar la solicitud');
        setNuevoSistemaError(safeMsg);
        toast.error(safeMsg);
      }
    } catch (error) {
      logger.error('Error creando sistema:', formatSafeLogSummary(error));
      const safeMsg = formatSafeConnectionError(error, 'Error al crear/solicitar tipo de sistema.');
      setNuevoSistemaError(safeMsg);
      toast.error(safeMsg);
      if (error?.response?.status === 409) {
        // Si ya existía en el catálogo (duplicado), refrescar opciones sin borrar la captura
        loadTiposSistema();
      }
    } finally {
      setCreandoSistema(false);
    }
  };

  // Manejar selección del combo de tipo de sistema (SQL)
  const handleTipoSistemaChange = (value) => {
    if (value === '__NUEVO__') {
      openNuevoSistemaModal('sql');
    } else {
      setFormData((prev) => ({ ...prev, system_type: value }));
      if (sqlFormErrors.system_type) {
        setSqlFormErrors((prev) => ({ ...prev, system_type: undefined }));
      }
    }
  };

  // Manejar selección del combo de tipo de sistema (API)
  const handleTipoSistemaApiChange = (value) => {
    if (value === '__NUEVO__') {
      openNuevoSistemaModal('api');
    } else {
      setApiFormData((prev) => ({ ...prev, tipo: value }));
      if (apiFormErrors.tipo) {
        setApiFormErrors((prev) => ({ ...prev, tipo: undefined }));
      }
    }
  };

  // Cargar conexiones API desde backend
  const loadApiConnections = async () => {
    setLoadingApis(true);
    setApiLoadError(null);

    try {
      const response = await api.get('/api-connections');

      if (!response.data?.success || !Array.isArray(response.data?.data)) {
        throw new Error('Respuesta inválida del endpoint de conexiones API');
      }

      setApiConnections(response.data.data);
    } catch (error) {
      logger.error('Error cargando conexiones API:', formatSafeLogSummary(error));

      const safeMsg = formatSafeConnectionError(
        error,
        'No se pudieron cargar las conexiones API locales.'
      );

      // Un error no equivale a cero conexiones.
      // Conservar los últimos datos válidos.
      setApiLoadError(safeMsg);

      toast.error(safeMsg);
    } finally {
      setLoadingApis(false);
    }
  };

  // ========== FUNCIONES VTIGER CRM ==========

  // Cargar conexiones Vtiger desde backend
  const loadVtigerConnections = async () => {
    setLoadingVtiger(true);
    setVtigerLoadError(null);
    try {
      const response = await api.get('/vtiger/connections');
      if (response.data.connections) {
        setVtigerConnections(response.data.connections);
      }
    } catch (error) {
      logger.error('Error cargando conexiones Vtiger:', formatSafeLogSummary(error));
      setVtigerLoadError(
        formatSafeConnectionError(error, 'No se pudieron cargar las conexiones Vtiger CRM.')
      );
      setVtigerConnections([]);
    } finally {
      setLoadingVtiger(false);
    }
  };

  // Probar conexión Vtiger
  const testVtigerConnection = async (connectionId) => {
    if (!permissions.canExecute) {
      toast.error('No tienes permiso para ejecutar pruebas de conectividad.');
      return;
    }
    setVtigerTestStatus(prev => ({
      ...prev,
      [connectionId]: { loading: true, status: null, message: 'Probando conexión...' }
    }));

    try {
      const response = await api.post(`/vtiger/connections/${connectionId}/test`);

      if (response.data.success) {
        setVtigerTestStatus(prev => ({
          ...prev,
          [connectionId]: {
            loading: false,
            status: 'success',
            message: `Conectado (${response.data.response_time_ms}ms)`,
            user: response.data.user_info
          }
        }));
        toast.success('Vtiger: Conexión exitosa');
      } else {
        const safeMsg = redactSecretPatterns(response.data.message || 'No se pudo establecer conexión con Vtiger.');
        setVtigerTestStatus(prev => ({
          ...prev,
          [connectionId]: {
            loading: false,
            status: 'error',
            message: safeMsg
          }
        }));
        toast.error(`Vtiger: ${safeMsg}`);
      }
    } catch (error) {
      const safeMsg = formatSafeConnectionError(error, 'No se pudo probar la conexión con Vtiger.');
      setVtigerTestStatus(prev => ({
        ...prev,
        [connectionId]: {
          loading: false,
          status: 'error',
          message: safeMsg
        }
      }));
      toast.error(safeMsg);
    }
  };

  // Guardar conexión Vtiger (crear o actualizar)
  const saveVtigerConnection = async () => {
    if (editingVtiger && !permissions.canEdit) {
      toast.error('No tienes permiso para editar conexiones.');
      return;
    }
    if (!editingVtiger && !permissions.canCreate) {
      toast.error('No tienes permiso para crear nuevas conexiones.');
      return;
    }
    setTestingVtiger(true);
    try {
      if (editingVtiger) {
        // Actualizar
        await api.put(`/vtiger/connections/${editingVtiger.id}`, vtigerFormData);
        toast.success('Conexión Vtiger actualizada');
      } else {
        // Crear nueva
        await api.post('/vtiger/connections', vtigerFormData);
        toast.success('Conexión Vtiger creada');
      }

      setVtigerDialogOpen(false);
      setEditingVtiger(null);
      loadVtigerConnections();
    } catch (error) {
      toast.error(formatSafeConnectionError(error, 'No se pudo guardar la conexión Vtiger.'));
    } finally {
      setTestingVtiger(false);
    }
  };

  // Eliminar conexión Vtiger (abre confirmación accesible)
  const deleteVtigerConnection = (connOrId) => {
    if (!permissions.canDelete) {
      toast.error('No tienes permiso para eliminar conexiones.');
      return;
    }
    const target = typeof connOrId === 'object' && connOrId !== null
      ? connOrId
      : vtigerConnections.find((c) => c.id === connOrId) || { id: connOrId, name: 'Conexión Vtiger' };
    setDeleteConfirmTarget({
      type: 'vtiger',
      id: target.id,
      name: target.name || 'Conexión Vtiger',
    });
  };

  // Abrir modal para editar Vtiger
  const openEditVtiger = (conn) => {
    setEditingVtiger(conn);
    setVtigerFormData({
      name: conn.name || 'Vtiger CRM',
      base_url: conn.base_url || '',
      username: conn.username || '',
      access_key: '', // No mostrar el key existente por seguridad
      sync_modules: conn.sync_modules || ['Leads', 'Contacts', 'Accounts', 'Potentials'],
      sync_direction: conn.sync_direction || 'bidirectional',
      active: conn.active !== false
    });
    setVtigerDialogOpen(true);
  };

  // Abrir modal para nueva conexión Vtiger
  const openNewVtiger = () => {
    setEditingVtiger(null);
    setVtigerFormData({
      name: 'Vtiger CRM',
      base_url: '',
      username: '',
      access_key: '',
      sync_modules: ['Leads', 'Contacts', 'Accounts', 'Potentials'],
      sync_direction: 'bidirectional',
      active: true
    });
    setVtigerTestResult(null);
    setVtigerDialogOpen(true);
  };

  // Probar conexión desde el formulario (antes de guardar)
  const testVtigerFromForm = async () => {
    setTestingVtiger(true);
    setVtigerTestResult(null);

    try {
      const response = await api.post('/vtiger/test', vtigerFormData);

      const safeVtigerMsg = redactSecretPatterns(response.data.message || '');
      setVtigerTestResult({
        success: response.data.success,
        message: safeVtigerMsg,
        user: response.data.user_info,
        responseTime: response.data.response_time_ms
      });

      if (response.data.success) {
        toast.success('Conexión verificada correctamente');
      } else {
        toast.error(safeVtigerMsg || 'No se pudo verificar la conexión Vtiger.');
      }
    } catch (error) {
      const safeErr = formatSafeConnectionError(error, 'No se pudo conectar con Vtiger CRM.');
      setVtigerTestResult({
        success: false,
        message: safeErr
      });
      toast.error(safeErr);
    } finally {
      setTestingVtiger(false);
    }
  };

  // Estado para ping de servidores
  const [pingStatus, setPingStatus] = useState({}); // { server_id: { status, message, loading } }

  // Estado para testing de APIs locales
  const [apiTestStatus, setApiTestStatus] = useState({}); // { api_id: { status: 'success'|'warning'|'error', message, loading } }

  // Función para probar conexión de API local (sin exigir homologación previa).
  // - Si la conexión tiene asignación operativa, usa /test-connectivity (con fallback a /test si devuelve 409).
  // - Si aún no tiene asignación operativa (nueva/sin homologar), usa /api-connections/{id}/test bajo RBAC_ADMIN.
  const runAdminApiHealthTest = async (apiConn) => {
    const response = await api.post(
      `/api-connections/${apiConn.id}/test`,
      {},
      { timeout: 40000 }
    );
    const data = response.data || {};
    if (data.success) {
      const msg = redactSecretPatterns(
        data.message || `Conexión exitosa${data.response_time_ms ? ` (${data.response_time_ms}ms)` : ''}`
      );
      return {
        ok: true,
        status: 'success',
        message: msg,
        errorCode: null,
        responseTime: data.response_time_ms,
      };
    }
    const errCode = data.error_code || data.error || 'API_LOCAL_ERROR';
    const safeMsg = redactSecretPatterns(data.message || data.error || 'No se pudo conectar con la API local.');
    return {
      ok: false,
      status: 'error',
      message: safeMsg,
      errorCode: errCode,
      responseTime: data.response_time_ms,
    };
  };

  const testApiConnection = async (apiConn) => {
    if (!permissions.canExecute) {
      toast.error('No tienes permiso para ejecutar pruebas de conectividad.');
      return;
    }
    setApiTestStatus(prev => ({
      ...prev,
      [apiConn.id]: { loading: true, status: null, message: 'Probando conexión...' }
    }));

    const hasOperationalAssignment = Boolean(
      apiConn?.scope?.empresa_id
      || (Array.isArray(apiConn?.scope?.empresa_ids) && apiConn.scope.empresa_ids.length > 0)
    );

    try {
      if (!hasOperationalAssignment) {
        const diag = await runAdminApiHealthTest(apiConn);
        setApiTestStatus(prev => ({
          ...prev,
          [apiConn.id]: {
            loading: false,
            status: diag.status,
            message: diag.message.substring(0, 180),
            errorCode: diag.errorCode,
            responseTime: diag.responseTime,
          }
        }));
        if (diag.ok) {
          toast.success(`${apiConn.name}: ${diag.message}`);
        } else {
          toast.error(`${apiConn.name}: ${diag.message.substring(0, 140)}`);
        }
        return;
      }

      let response;
      try {
        response = await api.post(
          `/api-connections/${apiConn.id}/test-connectivity`,
          {},
          { timeout: 40000 }
        );
      } catch (connErr) {
        if (connErr?.response?.status === 409) {
          const diag = await runAdminApiHealthTest(apiConn);
          setApiTestStatus(prev => ({
            ...prev,
            [apiConn.id]: {
              loading: false,
              status: diag.status,
              message: diag.message.substring(0, 180),
              errorCode: diag.errorCode,
              responseTime: diag.responseTime,
            }
          }));
          if (diag.ok) {
            toast.success(`${apiConn.name}: ${diag.message}`);
          } else {
            toast.error(`${apiConn.name}: ${diag.message.substring(0, 140)}`);
          }
          return;
        }
        throw connErr;
      }

      if (response.data.success) {
        if (response.data.sql_connected) {
          setApiTestStatus(prev => ({
            ...prev,
            [apiConn.id]: {
              loading: false,
              status: 'success',
              message: redactSecretPatterns(response.data.message || 'API y SQL Server conectados')
            }
          }));
          toast.success(`${apiConn.name}: Conexión exitosa`);
        } else {
          const safeSqlErr = redactSecretPatterns(response.data.sql_error || 'SQL Server no respondió');
          setApiTestStatus(prev => ({
            ...prev,
            [apiConn.id]: {
              loading: false,
              status: 'warning',
              message: `API responde pero SQL Server no disponible: ${safeSqlErr}`
            }
          }));
          toast.warning(`${apiConn.name}: API responde, pero SQL Server no está disponible`);
        }
      } else {
        const errorText = redactSecretPatterns(
          response.data.sql_error || response.data.message || 'No se pudo completar la prueba de conexión'
        );
        setApiTestStatus(prev => ({
          ...prev,
          [apiConn.id]: {
            loading: false,
            status: 'error',
            message: errorText.substring(0, 150)
          }
        }));
        toast.error(`${apiConn.name}: ${errorText.substring(0, 120)}`);
      }
    } catch (error) {
      const status = error.response?.status === 409 ? 'warning' : 'error';
      const errorMsg = formatSafeConnectionError(
        error,
        'No se pudo comprobar la conectividad con esta API local.'
      );

      setApiTestStatus(prev => ({
        ...prev,
        [apiConn.id]: {
          loading: false,
          status,
          message: errorMsg.substring(0, 180)
        }
      }));

      if (status === 'warning') {
        toast.warning(`${apiConn.name}: ${errorMsg.substring(0, 120)}`);
      } else {
        toast.error(`${apiConn.name}: ${errorMsg.substring(0, 120)}`);
      }
    }
  };

  // Prueba técnica de conectividad desde el modal de API (alta nueva o edición)
  // Sin exigir homologación previa ni bloquear el botón Guardar.
  const handleTestApiModalConnectivity = async () => {
    if (!permissions.canExecute) {
      toast.error('No tienes permiso para ejecutar pruebas de conectividad.');
      return;
    }

    const cleanUrl = String(apiFormData.url || '').trim();
    const shouldUseSavedConnection = Boolean(
      editingApi?.id
      && !apiFormData.api_key
      && cleanUrl === String(editingApi.url || '').trim()
    );

    if (!shouldUseSavedConnection) {
      if (!cleanUrl || !/^https?:\/\/.+/i.test(cleanUrl)) {
        const urlErr = !cleanUrl
          ? 'Ingresa la dirección web (URL) del servicio local.'
          : 'La URL debe iniciar con http:// o https:// (por ejemplo https://servidor-local/query).';
        setApiFormErrors((prev) => ({ ...prev, url: urlErr }));
        toast.error(urlErr);
        return;
      }
    }

    setTestingApiModal(true);
    setApiModalTestResult(null);
    try {
      let diag;
      if (shouldUseSavedConnection) {
        diag = await runAdminApiHealthTest(editingApi);
        setApiTestStatus(prev => ({
          ...prev,
          [editingApi.id]: {
            loading: false,
            status: diag.status,
            message: diag.message.substring(0, 180),
            errorCode: diag.errorCode,
            responseTime: diag.responseTime,
          }
        }));
      } else {
        const response = await api.post(
          '/api-connections/test',
          {
            url: cleanUrl,
            api_key: apiFormData.api_key || undefined,
          },
          { timeout: 40000 }
        );
        const data = response.data || {};
        if (data.success) {
          diag = {
            ok: true,
            status: 'success',
            message: redactSecretPatterns(
              data.message || `Conexión exitosa${data.response_time_ms ? ` (${data.response_time_ms}ms)` : ''}`
            ),
            errorCode: null,
            responseTime: data.response_time_ms,
          };
        } else {
          diag = {
            ok: false,
            status: 'error',
            message: redactSecretPatterns(data.message || data.error || 'No se pudo conectar con la API local.'),
            errorCode: data.error_code || data.error || 'API_LOCAL_ERROR',
            responseTime: data.response_time_ms,
          };
        }
      }

      setApiModalTestResult(diag);
      const label = String(apiFormData.name || editingApi?.name || 'Conexión API').trim();
      if (diag.ok) {
        toast.success(`${label}: ${diag.message}`);
      } else {
        toast.error(`${label}: ${diag.message}`);
      }
    } catch (error) {
      const safeMsg = formatSafeConnectionError(error, 'No se pudo ejecutar la prueba técnica de conectividad.');
      setApiModalTestResult({ ok: false, status: 'error', message: safeMsg, errorCode: String(error?.response?.status || 'ERROR') });
      toast.error(safeMsg);
    } finally {
      setTestingApiModal(false);
    }
  };

  /**
   * Ejecuta una consulta SQL de prueba contra una conexión API.
   * Si la conexión ya existe (editingApi), usa el endpoint test-query.
   * Si es nueva, usa test-query-draft con URL y API key manuales.
   */
  const executeTestQuery = async () => {
    if (!queryTestData.sql_query.trim()) {
      toast.error('Ingresa una consulta SQL');
      return;
    }

    setTestingQuery(true);
    setQueryTestResult(null);

    try {
      let response;

      if (editingApi?.id) {
        // Conexión existente: usar credenciales guardadas
        response = await api.post(`/api-connections/${editingApi.id}/test-query`, {
          sql_query: queryTestData.sql_query,
          ...(businessUnitId ? { unidad_negocio_id: businessUnitId } : {}),
          tipo_uso: queryTestData.tipo_uso,
          nombre_consulta: queryTestData.nombre_consulta,
          timeout: queryTestData.timeout
        });
      } else {
        // Conexión nueva: usar URL y API key del formulario
        if (!apiFormData.url) {
          toast.error('Configura primero la URL del endpoint');
          setTestingQuery(false);
          return;
        }
        response = await api.post('/api-connections/test-query-draft', {
          url: apiFormData.url,
          api_key: apiFormData.api_key || undefined,
          sql_query: queryTestData.sql_query,
          timeout: queryTestData.timeout
        });
      }

      const safeQueryData = response.data?.error
        ? { ...response.data, error: redactSecretPatterns(response.data.error) }
        : response.data;
      setQueryTestResult(safeQueryData);

      if (safeQueryData.success) {
        toast.success(`Consulta ejecutada: ${safeQueryData.rows_count || 0} filas`);
      } else if (safeQueryData.sql_blocked) {
        toast.error('SQL bloqueado: ' + redactSecretPatterns(safeQueryData.validation_errors?.[0] || 'Consulta no permitida'));
      } else {
        toast.error(safeQueryData.error || 'Error ejecutando consulta');
      }
    } catch (error) {
      const errorMsg = 'Probar consulta · ' + formatSafeConnectionError(error, 'No se pudo ejecutar la consulta de prueba.');
      setQueryTestResult({
        success: false,
        status_code: error?.response?.status,
        error: errorMsg
      });
      toast.error(errorMsg);
    } finally {
      setTestingQuery(false);
    }
  };

  // Función para probar todas las APIs activas visibles en el filtro actual
  const testAllApis = async () => {
    if (!permissions.canExecute) {
      toast.error('No tienes permiso para ejecutar pruebas de conectividad.');
      return;
    }
    for (const apiConn of filteredApiConnections) {
      if (apiConn.activo) {
        await testApiConnection(apiConn);
      }
    }
  };

  // Estado para modo edición
  const [editingServer, setEditingServer] = useState(null);

  // Listas de opciones desde SQL Server
  const [tiposMovimiento, setTiposMovimiento] = useState([]);
  const [categorias, setCategorias] = useState([]);
  const [departamentos, setDepartamentos] = useState([]);
  const [loadingOptions, setLoadingOptions] = useState(false);
  const [savingFilters, setSavingFilters] = useState(false);
  const [filterLoadError, setFilterLoadError] = useState(null);
  const [persistedFiltersSnapshot, setPersistedFiltersSnapshot] = useState(null);
  const configRequestTokenRef = useRef(0);

  const [formData, setFormData] = useState({
    name: '',
    host: '',
    port: 1433,
    database: '',
    username: '',
    password: '',
    system_type: 'MPRO',
    empresa_id: '',
    date_calculation_method: 'inventory_dates',
    sucursales: [],
    tipos_movimiento: [],
    categorias: [],
    departamentos: [],
    active: true,
    visible_en_operaciones: false
  });

  // Estado para los filtros seleccionados en configuración
  const [selectedFilters, setSelectedFilters] = useState({
    tipos_movimiento: [],
    categorias: [],
    departamentos: []
  });

  const loadCatalogoOrganizacional = useCallback(async () => {
    setLoadingEstructuraCatalog(true);
    setEstructuraCatalogError(null);
    try {
      const response = await api.get('/sistema/estructura-organizacional');
      setEstructuraCatalog(response.data || null);
    } catch (error) {
      logger.warn('Estructura organizacional no disponible para filtros, usando unidades canónicas:', formatSafeLogSummary(error));
      setEstructuraCatalog(null);
      setEstructuraCatalogError(
        formatSafeConnectionError(error, 'No se pudo cargar el catálogo de empresas y sucursales.')
      );
      try {
        const unidades = await fetchUnidadesNegocio();
        setFallbackUnidades(Array.isArray(unidades) ? unidades : []);
      } catch {
        setFallbackUnidades([]);
      }
    } finally {
      setLoadingEstructuraCatalog(false);
    }
  }, []);

  const loadEffectivePermissions = useCallback(async () => {
    setEffectivePermissionsLoading(true);
    setEffectivePermissionsError(null);
    try {
      const response = await api.get('/auth/me/effective-permissions');
      const data = response.data || {};
      if (data.identity_resolved === false) {
        setEffectivePermissions(null);
        setEffectivePermissionsError({
          kind: 'identity_unresolved',
          title: 'Identidad SQL no resuelta',
          message: 'No se pudo verificar una identidad activa en EDARSAHUB para tu sesión actual. Contacta al administrador del sistema.',
          canRetry: true,
          requiresRelogin: false,
        });
      } else {
        setEffectivePermissions(data);
      }
    } catch (error) {
      logger.error('Error cargando permisos efectivos de Servidores:', formatSafeLogSummary(error));
      setEffectivePermissions(null);
      setEffectivePermissionsError(classifyServidoresPermissionsError(error));
    } finally {
      setEffectivePermissionsLoading(false);
    }
  }, []);

  useEffect(() => {
    loadEffectivePermissions();
  }, [loadEffectivePermissions]);

  useEffect(() => {
    if (effectivePermissionsLoading || !permissions.canView) return;
    loadServers();         // Inventario canonico SQL + API_LOCAL + CORE autorizado
    loadTiposSistema();    // Cargar tipos de sistema desde catálogo
    loadVtigerConnections(); // Cargar conexiones Vtiger
    loadCatalogoOrganizacional(); // Catálogo canónico empresa/unidad/sucursal
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [effectivePermissionsLoading, permissions.canView]);

  // Las comprobaciones de conectividad requieren acción explícita del usuario.
  // La carga del menú no realiza pruebas automáticas a servidores ni APIs.

  // ========== FUNCIONES DE DRAG PARA MODALES ==========
  // Usar refs para almacenar setPosition callback actual
  const currentSetPositionRef = useRef(null);

  const handleDragStart = (e, setPosition) => {
    // Solo permitir drag desde el header (no desde inputs, buttons, etc.)
    if (e.target.tagName === 'INPUT' || e.target.tagName === 'BUTTON' || 
        e.target.tagName === 'TEXTAREA' || e.target.tagName === 'SELECT' ||
        e.target.closest('button') || e.target.closest('input')) {
      return;
    }
    e.preventDefault();
    setIsDragging(true);
    currentSetPositionRef.current = setPosition;

    // Guardar offset desde donde se hizo click respecto al centro actual del modal
    setDragOffset({
      x: e.clientX,
      y: e.clientY
    });
  };

  // Usar useEffect para manejar drag globalmente
  useEffect(() => {
    const handleGlobalMouseMove = (e) => {
      if (!isDragging || !currentSetPositionRef.current) return;

      const deltaX = e.clientX - dragOffset.x;
      const deltaY = e.clientY - dragOffset.y;

      currentSetPositionRef.current(prev => ({
        x: prev.x + deltaX,
        y: prev.y + deltaY
      }));

      setDragOffset({
        x: e.clientX,
        y: e.clientY
      });
    };

    const handleGlobalMouseUp = () => {
      setIsDragging(false);
      currentSetPositionRef.current = null;
    };

    if (isDragging) {
      document.addEventListener('mousemove', handleGlobalMouseMove);
      document.addEventListener('mouseup', handleGlobalMouseUp);
    }

    return () => {
      document.removeEventListener('mousemove', handleGlobalMouseMove);
      document.removeEventListener('mouseup', handleGlobalMouseUp);
    };
  }, [isDragging, dragOffset]);

  const handleDrag = useCallback((e, setPosition) => {
    // Ya no se usa - el drag se maneja globalmente
  }, []);

  const handleDragEnd = () => {
    setIsDragging(false);
    currentSetPositionRef.current = null;
  };

  // Reset posición cuando se cierra el modal
  const resetApiModalPosition = () => {
    setApiModalPosition({ x: 0, y: 0 });
    setApiModalMinimized(false);
    setSelectedApiCreateEmpresaId('');
    setApiDialogOpen(false);
  };

  const resetSqlModalPosition = () => {
    setSqlModalPosition({ x: 0, y: 0 });
    setSqlModalMinimized(false);
    setDialogOpen(false);
  };

  // Restaurar al centro
  const centerApiModal = () => {
    setApiModalPosition({ x: 0, y: 0 });
  };

  const centerSqlModal = () => {
    setSqlModalPosition({ x: 0, y: 0 });
  };

  const loadServers = async () => {
    setLoading(true);
    setLoadingApis(true);
    setSqlLoadError(null);
    setApiLoadError(null);
    try {
      // Lectura canonica unificada. Los writers legacy se conservan sin cambios.
      const response = await api.get('/integrations-center/connections', {
        params: { include_inactive: true }
      });
      const connections = response.data?.data || [];

      const sqlConnections = connections
        .filter((conn) => {
          const ct = String(conn.connection_type || '').toUpperCase();
          return ct === 'DATA_SOURCE' || ct === 'CORE';
        })
        .map(conn => ({
          ...conn,
          nombre: conn.name,
          tipo_conexion: conn.connection_type,
          activo: conn.active,
          visible_en_operaciones: conn.visible_en_operaciones ?? conn.visible,
          database: conn.database_name,
          EmpresaID: conn.scope?.empresa_id,
          sucursales: conn.scope?.sucursales || []
        }));

      const localApis = connections
        .filter(conn => String(conn.connection_type || '').toUpperCase() === 'API_LOCAL')
        .map(conn => ({
          ...conn,
          name: conn.name,
          tipo: conn.system_type,
          activo: conn.active,
          visible_en_operaciones: conn.visible_en_operaciones ?? conn.visible,
          url: conn.api_url,
          sucursales: conn.scope?.sucursales || []
        }));

      setServers(sqlConnections);
      setApiConnections(localApis);

      // Evidencia histórica desde EDARSAHUB; nunca iniciar pruebas al cargar.
      // Las pruebas manuales existentes tienen prioridad sobre el historial.
      setPingStatus(prev => {
        const next = { ...prev };
        sqlConnections.forEach(conn => {
          if (next[conn.id] || conn.health?.has_evidence !== true) return;
          const state = String(conn.health.status || '').toUpperCase();
          next[conn.id] = {
            loading: false,
            status: state === 'CONNECTED' ? 'connected' : state === 'ERROR' ? 'error' : null,
            historical: true,
            lastCheck: conn.health.last_test_utc || conn.health.last_check || conn.health.updated_at_utc,
            responseTime: conn.health.latency_ms,
          };
        });
        return next;
      });
      setApiTestStatus(prev => {
        const next = { ...prev };
        localApis.forEach(conn => {
          if (next[conn.id] || conn.health?.has_evidence !== true) return;
          const state = String(conn.health.status || '').toUpperCase();
          next[conn.id] = {
            loading: false,
            status: state === 'CONNECTED' ? 'success' : state === 'ERROR' ? 'error' : null,
            historical: true,
            lastCheck: conn.health.last_test_utc || conn.health.last_check || conn.health.updated_at_utc,
          };
        });
        return next;
      });
    } catch (error) {
      logger.error('Error cargando inventario canonico de conexiones:', formatSafeLogSummary(error));

      // Failover operativo: mantener la fachada unificada como ruta primaria.
      // Si falla su composicion, reutilizar contratos canonicos existentes.
      let sqlFallbackOk = false;
      try {
        const sqlResponse = await api.get('/servers');
        setServers(Array.isArray(sqlResponse.data) ? sqlResponse.data : []);
        sqlFallbackOk = true;
      } catch (sqlError) {
        logger.error(
          'Error cargando servidores SQL por fallback canonico:',
          formatSafeLogSummary(sqlError)
        );
        setSqlLoadError(
          formatSafeConnectionError(sqlError, 'No se pudieron cargar las conexiones SQL.')
        );
      }

      await loadApiConnections();

      if (sqlFallbackOk) {
        toast.warning(
          'Inventario unificado no disponible; se usaron contratos canónicos de compatibilidad.'
        );
      } else {
        toast.error(
          formatSafeConnectionError(error, 'No se pudo cargar el inventario de conexiones.')
        );
      }
    } finally {
      setLoading(false);
      setLoadingApis(false);
    }
  };

  // Ping silencioso (para auto-ping al cargar, sin toasts ni errores que rompan la UI)
  const pingServerSilent = async (serverId) => {
    setPingStatus(prev => ({
      ...prev,
      [serverId]: { loading: true, status: null, message: 'Verificando...' }
    }));

    try {
      const response = await api.get(`/servers/${serverId}/ping`, { timeout: 10000 }); // 10s timeout
      const data = response.data;

      setPingStatus(prev => ({
        ...prev,
        [serverId]: {
          loading: false,
          status: data.status,
          message: data.message,
          responseTime: data.response_time_ms,
          serverTime: data.server_time
        }
      }));
    } catch (error) {
      // Silencioso - no mostrar toast, solo actualizar estado
      setPingStatus(prev => ({
        ...prev,
        [serverId]: {
          loading: false,
          status: 'error',
          message: 'Sin conexión'
        }
      }));
    }
  };

  // Función para hacer ping a un servidor (con toasts para acción manual)
  const pingServer = async (serverId) => {
    if (!permissions.canExecute) {
      toast.error('No tienes permiso para ejecutar pruebas de conectividad.');
      return;
    }
    const targetServer = servers.find((s) => s.id === serverId);
    const targetIsCore = isCoreProtectedConnection(targetServer);

    if (targetIsCore && !permissions.isSuperAdmin) {
      toast.error('Solo SuperAdministrador puede probar conexiones CORE protegidas.');
      return;
    }

    setPingStatus(prev => ({
      ...prev,
      [serverId]: { loading: true, status: null, message: 'Probando conexión...' }
    }));

    try {
      if (targetIsCore) {
        const response = await api.post(`/admin/core-connections/${serverId}/test`);
        const data = response.data || {};
        const ok = data.status === 'SUCCESS';
        const safeMsg = ok
          ? 'Conexión CORE verificada'
          : redactSecretPatterns(data.safe_error || 'No se pudo conectar con la base CORE.');

        setPingStatus(prev => ({
          ...prev,
          [serverId]: {
            loading: false,
            status: ok ? 'connected' : 'error',
            message: safeMsg,
            responseTime: data.duration_ms,
          }
        }));

        if (ok) {
          toast.success(`${targetServer?.name || 'CORE'}: Conectado en ${data.duration_ms ?? 0}ms`);
        } else {
          toast.error(`${targetServer?.name || 'CORE'}: ${safeMsg}`);
        }
        return;
      }

      const response = await api.get(`/servers/${serverId}/ping`);
      const data = response.data;
      const safeMessage = redactSecretPatterns(data.message || '');

      setPingStatus(prev => ({
        ...prev,
        [serverId]: {
          loading: false,
          status: data.status,
          message: safeMessage,
          responseTime: data.response_time_ms,
          serverTime: data.server_time
        }
      }));

      if (data.status === 'connected') {
        toast.success(`${data.server_name}: Conectado en ${data.response_time_ms}ms`);
      } else {
        toast.error(`${data.server_name}: ${safeMessage || 'No se pudo establecer conexión.'}`);
      }
    } catch (error) {
      const safeMsg = formatSafeConnectionError(error, 'No se pudo probar la conexión con el servidor.');
      setPingStatus(prev => ({
        ...prev,
        [serverId]: {
          loading: false,
          status: 'error',
          message: safeMsg
        }
      }));
      toast.error(safeMsg);
    }
  };

  // Función para hacer ping a todos los servidores visibles en el filtro actual
  const pingAllServers = async () => {
    if (!permissions.canExecute) {
      toast.error('No tienes permiso para ejecutar pruebas de conectividad.');
      return;
    }
    for (const server of filteredServers) {
      if (isCoreProtectedConnection(server) && !permissions.isSuperAdmin) continue;
      await pingServer(server.id);
    }
  };

  // Prueba técnica de conexión SQL en borrador o edición (sin bloquear guardado ni exigir homologación)
  const handleTestSqlDraftConnection = async () => {
    if (!permissions.canExecute) {
      toast.error('No tienes permiso para ejecutar pruebas de conectividad.');
      return;
    }
    const validation = validateSqlServerForm(formData, Boolean(editingServer));
    setSqlFormErrors(validation.errors);
    if (!validation.valid) {
      toast.error(validation.message || 'Completa los campos obligatorios antes de probar la conexión.');
      return;
    }

    setTestingSqlDraft(true);
    setSqlDraftTestResult(null);
    try {
      const payload = {
        host: String(formData.host).trim(),
        port: Number(formData.port),
        database: String(formData.database).trim(),
        username: String(formData.username).trim(),
        password: formData.password || undefined,
        server_id: editingServer?.id || undefined,
        system_type: String(formData.system_type || '').trim(),
      };
      const response = await api.post('/servers/test-connection', payload);
      const data = response.data || {};
      const safeMsg = redactSecretPatterns(data.message || (data.success ? 'Conexión exitosa' : 'No se pudo conectar'));
      setSqlDraftTestResult({
        success: Boolean(data.success),
        status: data.status || (data.success ? 'connected' : 'error'),
        errorCode: data.error_code || null,
        latencyMs: data.latency_ms ?? null,
        message: safeMsg,
      });
      if (data.success) {
        setConnectionValid(true);
        toast.success(safeMsg);
      } else {
        setConnectionValid(false);
        toast.error(safeMsg);
      }
    } catch (error) {
      const safeMsg = formatSafeConnectionError(error, 'No se pudo ejecutar la prueba técnica de conexión.');
      setSqlDraftTestResult({
        success: false,
        status: 'error',
        errorCode: String(error?.response?.status || 'ERROR'),
        latencyMs: null,
        message: safeMsg,
      });
      setConnectionValid(false);
      toast.error(safeMsg);
    } finally {
      setTestingSqlDraft(false);
    }
  };

  const testConnection = async () => {
    if (editingServer && !permissions.canEdit) {
      toast.error('No tienes permiso para editar conexiones.');
      return;
    }
    if (!editingServer && !permissions.canCreate) {
      toast.error('No tienes permiso para crear nuevas conexiones.');
      return;
    }
    if (editingServer && isCoreProtectedConnection(editingServer)) {
      toast.error('Esta conexión es CORE protegida y no se puede modificar desde la interfaz.');
      return;
    }

    const validation = validateSqlServerForm(formData, Boolean(editingServer));
    setSqlFormErrors(validation.errors);
    if (!validation.valid || !formData.name || !formData.host || !formData.database || !formData.username || (!editingServer && !formData.password)) {
      toast.error(validation.message || 'Completa todos los campos obligatorios de conexión.');
      return;
    }

    setTestingConnection(true);
    setSqlSaveError(null);

    try {
      let response;
      const rawEmpresaId = formData.empresa_id && formData.empresa_id !== '__NONE__'
        ? Number(formData.empresa_id)
        : null;
      const normalizedEmpresaId = Number.isInteger(rawEmpresaId) && rawEmpresaId > 0
        ? rawEmpresaId
        : null;
      const sanitizedPayload = {
        ...formData,
        name: String(formData.name).trim(),
        host: String(formData.host).trim(),
        port: Number(formData.port),
        database: String(formData.database).trim(),
        username: String(formData.username).trim(),
        system_type: String(formData.system_type).trim(),
        empresa_id: normalizedEmpresaId,
        active: formData.active !== false,
        activo: formData.active !== false,
        visible_en_operaciones: Boolean(formData.visible_en_operaciones),
        test_before_save: false,
      };

      if (editingServer) {
        // Modo edición: actualizar servidor existente sin borrar secretos ni empresa involuntariamente
        const updateData = { ...sanitizedPayload };
        delete updateData.test_before_save;
        if (updateData.empresa_id === null) {
          delete updateData.empresa_id;
        }
        // Si la contraseña está vacía, no actualizarla (mantener la existente)
        if (!updateData.password) {
          delete updateData.password;
        }
        response = await api.put(`/servers/${editingServer.id}`, updateData);
        if (response.data?.success === false) {
          const msg = redactSecretPatterns(response.data?.message || response.data?.detail || 'No se pudo confirmar la actualización del servidor.');
          setSqlSaveError(msg);
          toast.error(msg);
          return;
        }
        toast.success('Servidor actualizado correctamente');
        setDialogOpen(false);
        await loadServers();
        resetForm();
      } else {
        // Modo creación: registrar sin exigir homologación previa ni conectividad inmediata
        response = await api.post('/servers', sanitizedPayload);
        if (!response.data?.id) {
          const msg = redactSecretPatterns(response.data?.message || response.data?.detail || 'No se pudo confirmar el guardado del servidor SQL.');
          setSqlSaveError(msg);
          toast.error(msg);
          return;
        }
        setConnectionValid(true);
        toast.success('Conexión guardada correctamente (homologación independiente: No evaluada).');
        setDialogOpen(false);
        await loadServers();
        resetForm();
      }

    } catch (error) {
      const safeMsg = formatSafeConnectionError(error, 'No se pudo guardar la conexión SQL.');
      setSqlSaveError(safeMsg);
      toast.error(safeMsg);
      setConnectionValid(false);
    } finally {
      setTestingConnection(false);
    }
  };

  // Activar / desactivar conexión SQL (respetando permisos y protección CORE)
  const toggleServerActive = async (server) => {
    if (!permissions.canEdit) {
      toast.error('No tienes permiso para activar o desactivar conexiones.');
      return;
    }
    if (isCoreProtectedConnection(server)) {
      toast.error('Esta conexión es CORE protegida y no puede desactivarse desde la interfaz.');
      return;
    }
    const currentlyActive = server.activo !== false && server.active !== false;
    const newValue = !currentlyActive;
    try {
      await api.put(`/servers/${server.id}`, { active: newValue, activo: newValue });
      toast.success(newValue ? 'Conexión activada correctamente' : 'Conexión desactivada correctamente');
      await loadServers();
    } catch (error) {
      toast.error(formatSafeConnectionError(error, 'No se pudo cambiar el estado de la conexión.'));
    }
  };

  // Activar / desactivar conexión API local
  const toggleApiActive = async (apiConn) => {
    if (!permissions.canEdit) {
      toast.error('No tienes permiso para activar o desactivar conexiones.');
      return;
    }
    const currentlyActive = apiConn.activo !== false && apiConn.active !== false;
    const newValue = !currentlyActive;
    try {
      await api.put(`/api-connections/${apiConn.id}`, { activo: newValue });
      setApiConnections((prev) => prev.map((a) => (
        a.id === apiConn.id ? { ...a, activo: newValue, active: newValue } : a
      )));
      toast.success(newValue ? 'Conexión API activada correctamente' : 'Conexión API desactivada correctamente');
    } catch (error) {
      toast.error(formatSafeConnectionError(error, 'No se pudo cambiar el estado de la conexión API.'));
    }
  };

  // Toggle visibilidad en operaciones
  const toggleVisibilidadOperaciones = async (server) => {
    if (!permissions.canEdit) {
      toast.error('No tienes permiso para cambiar la visibilidad en operaciones.');
      return;
    }
    if (isCoreProtectedConnection(server)) {
      toast.error('Las conexiones CORE están protegidas y no se muestran en operaciones.');
      return;
    }
    try {
      const newValue = server.visible_en_operaciones === false ? true : false;
      if (newValue && !isOperationallyEligible(server)) {
        toast.error('Para habilitar operaciones se requiere Unidad de Negocio y homologación certificada');
        return;
      }
      await api.put(`/servers/${server.id}`, { visible_en_operaciones: newValue });
      toast.success(newValue ? 'Servidor visible en operaciones' : 'Servidor oculto en operaciones');
      loadServers();
    } catch (error) {
      toast.error(formatSafeConnectionError(error, 'Error al cambiar visibilidad en operaciones.'));
    }
  };

  const normalizeFilterCodes = (values) => (
    Array.isArray(values)
      ? [...new Set(
          values
            .map(value => {
              if (value && typeof value === 'object') {
                return String(
                  value.codigo ?? value.code ?? value.id ?? value.value ?? ''
                ).trim();
              }
              return String(value ?? '').trim();
            })
            .filter(Boolean)
        )].sort()
      : []
  );

  // Lectura de la fuente SQL canonica bajo SERVIDORES_VER.
  // El endpoint de lista usa el mismo registry SQL que administra Servidores;
  // evita condicionar el modal al RBAC adicional de /servers/{id}.
  const readServerFiltersFromSql = async (serverId) => {
    const response = await api.get('/servers');
    if (!Array.isArray(response.data)) {
      throw new Error('El Server Registry SQL no devolvió una lista verificable');
    }
    const currentServer = response.data.find(
      item => String(item.id || '').toLowerCase() === String(serverId).toLowerCase()
    );
    if (!currentServer || !Array.isArray(currentServer.tipos_movimiento)) {
      throw new Error('El servidor o sus filtros no están disponibles en el registro SQL');
    }
    return currentServer;
  };

  // La selección visible y la línea base para guardar provienen exclusivamente
  // del Server Registry SQL. No utilizar la fachada/lista de conexiones en caché.
  const normalizeServerFilters = (server) => ({
    tipos_movimiento: normalizeFilterCodes(server?.tipos_movimiento || []),
    categorias: normalizeFilterCodes(server?.categorias || []),
    departamentos: normalizeFilterCodes(server?.departamentos || [])
  });

  const loadFilterOptions = async (serverId) => {
    const token = ++configRequestTokenRef.current;
    setLoadingOptions(true);
    setFilterLoadError(null);
    setPersistedFiltersSnapshot(null);
    try {
      const persistedServer = await readServerFiltersFromSql(serverId);
      if (token !== configRequestTokenRef.current) return;
      if (!persistedServer || String(persistedServer.id).toLowerCase() !== String(serverId).toLowerCase()
        || !Array.isArray(persistedServer.tipos_movimiento)) {
        throw new Error('El servidor no devolvió una configuración SQL verificable');
      }

      const [tiposRes, categoriasRes, departamentosRes] = await Promise.all([
        api.get(`/servers/${serverId}/tipos-movimiento`),
        api.get(`/servers/${serverId}/categorias`),
        api.get(`/servers/${serverId}/departamentos`)
      ]);
      if (token !== configRequestTokenRef.current) return;

      const persistedFilters = normalizeServerFilters(persistedServer);
      setTiposMovimiento(Array.isArray(tiposRes.data) ? tiposRes.data : []);
      setCategorias(Array.isArray(categoriasRes.data) ? categoriasRes.data : []);
      setDepartamentos(Array.isArray(departamentosRes.data) ? departamentosRes.data : []);
      setSelectedServer(persistedServer);
      setSelectedFilters(persistedFilters);
      setPersistedFiltersSnapshot(persistedFilters);
    } catch (error) {
      if (token !== configRequestTokenRef.current) return;
      logger.error('Error cargando configuración canónica del servidor:', formatSafeLogSummary(error));
      setTiposMovimiento([]);
      setCategorias([]);
      setDepartamentos([]);
      setPersistedFiltersSnapshot(null);
      const status = error.response?.status;
      setFilterLoadError(
        status
          ? `No se pudo cargar la configuración SQL (HTTP ${status}). No se modificaron los filtros guardados.`
          : 'No se pudo cargar la configuración SQL o sus catálogos. No se modificaron los filtros guardados.'
      );
      toast.error('Error leyendo Filtros desde SQL. No se borró la configuración guardada.');
    } finally {
      if (token === configRequestTokenRef.current) {
        setLoadingOptions(false);
      }
    }
  };

  // ============ FUNCIONES PARA CONFIGURACIÓN DE SUCURSALES ============

  const openSucursalesConfig = async (server) => {
    setServerForSucursales(server);
    setSucursalesConfigOpen(true);
    await loadSucursalesConfig(server.id);
  };

  const loadSucursalesConfig = async (serverId) => {
    setLoadingSucursalesConfig(true);
    try {
      const response = await api.get(`/servers/${serverId}/sucursales-config`);
      setSucursalesConfig(response.data.sucursales || []);
    } catch (error) {
      logger.error('Error cargando config de sucursales:', formatSafeLogSummary(error));
      toast.error('Error al cargar configuración de sucursales');
      setSucursalesConfig([]);
    } finally {
      setLoadingSucursalesConfig(false);
    }
  };

  const syncSucursalesFromSQL = async () => {
    if (!serverForSucursales) return;

    setSyncingSucursales(true);
    try {
      const response = await api.post(`/servers/${serverForSucursales.id}/sucursales-config/sync`);
      toast.success(response.data.message || 'Sucursales sincronizadas');
      setSucursalesConfig(response.data.sucursales || []);
    } catch (error) {
      logger.error('Error sincronizando sucursales:', formatSafeLogSummary(error));
      toast.error('Error al sincronizar sucursales desde SQL Server');
    } finally {
      setSyncingSucursales(false);
    }
  };

  const toggleSucursalVisibility = async (sucursalOrigenId, currentVisible) => {
    if (!serverForSucursales) return;

    try {
      await api.put(`/servers/${serverForSucursales.id}/sucursales-config/${sucursalOrigenId}`, {
        visible_en_operaciones: !currentVisible
      });

      // Actualizar estado local
      setSucursalesConfig(prev => prev.map(s => 
        s.sucursal_origen_id === sucursalOrigenId 
          ? {...s, visible_en_operaciones: !currentVisible}
          : s
      ));

      toast.success(!currentVisible ? 'Sucursal visible en operaciones' : 'Sucursal oculta en operaciones');
    } catch (error) {
      logger.error('Error cambiando visibilidad:', formatSafeLogSummary(error));
      toast.error('Error al cambiar visibilidad');
    }
  };

  const saveSucursalesOrder = async () => {
    if (!serverForSucursales) return;

    try {
      const updates = sucursalesConfig.map((s, idx) => ({
        sucursal_origen_id: s.sucursal_origen_id,
        orden: idx
      }));

      await api.put(`/servers/${serverForSucursales.id}/sucursales-config/bulk`, {
        sucursales: updates
      });

      toast.success('Orden guardado');
    } catch (error) {
      logger.error('Error guardando orden:', formatSafeLogSummary(error));
      toast.error('Error al guardar orden');
    }
  };

  // ============ FIN FUNCIONES PARA CONFIGURACIÓN DE SUCURSALES ============

  const openConfigDialog = async (server) => {
    setSelectedServer(server);
    // Nunca mostrar ni guardar filtros procedentes de un registro en caché.
    setSelectedFilters({ tipos_movimiento: [], categorias: [], departamentos: [] });
    setPersistedFiltersSnapshot(null);
    setFilterLoadError(null);
    setConfigDialogOpen(true);
    await loadFilterOptions(server.id);
  };

  const saveFilters = async () => {
    if (!selectedServer || !persistedFiltersSnapshot || loadingOptions || savingFilters) return;

    const filterKeys = ['tipos_movimiento', 'categorias', 'departamentos'];
    const expectedFilters = normalizeServerFilters(selectedFilters);
    const sameCodes = (a, b) => JSON.stringify(a) === JSON.stringify(b);
    const changedKeys = filterKeys.filter(
      key => !sameCodes(expectedFilters[key], persistedFiltersSnapshot[key])
    );

    if (changedKeys.length === 0) {
      toast.info('No hay cambios pendientes de guardar');
      return;
    }

    setSavingFilters(true);
    try {
      // Evitar sobrescribir silenciosamente la selección de otra sesión.
      const latestServer = await readServerFiltersFromSql(selectedServer.id);
      if (String(latestServer.id).toLowerCase() !== String(selectedServer.id).toLowerCase()) {
        throw new Error('No se pudo verificar el servidor antes de guardar');
      }
      const latestFilters = normalizeServerFilters(latestServer);
      if (changedKeys.some(key => !sameCodes(latestFilters[key], persistedFiltersSnapshot[key]))) {
        toast.error('La configuración cambió en otra sesión. Se recargará antes de permitir guardar.');
        await loadFilterOptions(selectedServer.id);
        return;
      }

      // Sólo se actualizan los filtros realmente modificados, preservando
      // categorías, departamentos y demás configuración del servidor.
      const payload = Object.fromEntries(
        changedKeys.map(key => [key, expectedFilters[key]])
      );
      let uncertainWrite = null;
      try {
        await api.put(`/servers/${selectedServer.id}`, payload);
      } catch (error) {
        const status = error.response?.status;
        // Ante 502/503/504/red, la escritura pudo haber llegado a SQL.
        // No reintentar automáticamente; consultar el estado canónico.
        if (status && ![502, 503, 504].includes(status)) throw error;
        uncertainWrite = error;
      }

      let verifyResponse;
      try {
        verifyResponse = { data: await readServerFiltersFromSql(selectedServer.id) };
      } catch (error) {
        logger.error('No fue posible verificar la escritura del servidor:', formatSafeLogSummary(error));
        // La escritura pudo completarse: bloquear cualquier reintento hasta
        // recuperar una nueva línea base directamente desde SQL.
        setPersistedFiltersSnapshot(null);
        toast.error('Guardado sin confirmar por error de conexión. Cierra y vuelve a abrir la configuración antes de intentarlo.');
        return;
      }

      const persistedServer = verifyResponse.data || {};
      if (String(persistedServer.id || '').toLowerCase() !== String(selectedServer.id).toLowerCase()
        || !Array.isArray(persistedServer.tipos_movimiento)) {
        setPersistedFiltersSnapshot(null);
        throw new Error('La lectura posterior no permitió verificar el servidor y sus movimientos.');
      }
      const persistedFilters = normalizeServerFilters(persistedServer);
      if (changedKeys.some(key => !sameCodes(persistedFilters[key], expectedFilters[key]))) {
        setPersistedFiltersSnapshot(null);
        toast.error('Los filtros no coinciden con lo solicitado. Cierra y vuelve a abrir la configuración.');
        return;
      }

      setSelectedServer(persistedServer);
      setSelectedFilters(persistedFilters);
      setPersistedFiltersSnapshot(persistedFilters);
      if (uncertainWrite) {
        toast.warning('La respuesta inicial falló, pero se verificó la configuración guardada en SQL.');
      } else {
        toast.success('Filtros guardados y verificados en EDARSAHUB SQL');
      }
      setConfigDialogOpen(false);
      await loadServers();
    } catch (error) {
      logger.error('Error guardando filtros del servidor:', formatSafeLogSummary(error));
      toast.error(formatSafeConnectionError(error, 'No se pudo guardar la configuración'));
    } finally {
      setSavingFilters(false);
    }
  };

  const toggleFilter = (type, codigo) => {
    setSelectedFilters(prev => {
      const current = prev[type] || [];
      const isSelected = current.includes(codigo);

      return {
        ...prev,
        [type]: isSelected 
          ? current.filter(c => c !== codigo)
          : [...current, codigo]
      };
    });
  };

  const selectAll = (type, items) => {
    const selectableItems = items;

    setSelectedFilters(prev => ({
      ...prev,
      [type]: selectableItems.map(item => String(item.codigo || '').trim()).filter(Boolean)
    }));
  };

  const deselectAll = (type) => {
    setSelectedFilters(prev => ({
      ...prev,
      [type]: []
    }));
  };

  const handleDelete = (serverOrId) => {
    if (!permissions.canDelete) {
      toast.error('No tienes permiso para eliminar conexiones.');
      return;
    }
    const target = typeof serverOrId === 'object' && serverOrId !== null
      ? serverOrId
      : servers.find((s) => s.id === serverOrId) || { id: serverOrId, name: 'Servidor SQL' };

    if (isCoreProtectedConnection(target)) {
      toast.error('Esta conexión es CORE protegida y no puede eliminarse desde la interfaz.');
      return;
    }

    setDeleteConfirmTarget({
      type: 'sql',
      id: target.id,
      name: formatNombreSucursal(target.name) || 'Servidor SQL',
    });
  };

  const requestDeleteApiConnection = (apiConn) => {
    if (!permissions.canDelete) {
      toast.error('No tienes permiso para eliminar conexiones.');
      return;
    }
    if (isCoreProtectedConnection(apiConn)) {
      toast.error('Esta conexión está protegida y no puede eliminarse desde la interfaz.');
      return;
    }
    setDeleteConfirmTarget({
      type: 'api',
      id: apiConn.id,
      name: apiConn.name || 'Conexión API',
    });
  };

  const confirmDeleteConnection = async () => {
    if (!deleteConfirmTarget || deletingTarget) return;
    setDeletingTarget(true);
    try {
      if (deleteConfirmTarget.type === 'sql') {
        await api.delete(`/servers/${deleteConfirmTarget.id}`);
        toast.success('Servidor desactivado/eliminado correctamente');
        await loadServers();
      } else if (deleteConfirmTarget.type === 'api') {
        await api.delete(`/api-connections/${deleteConfirmTarget.id}`);
        toast.success('Conexión API eliminada correctamente');
        await loadServers();
      } else if (deleteConfirmTarget.type === 'vtiger') {
        await api.delete(`/vtiger/connections/${deleteConfirmTarget.id}`);
        toast.success('Conexión Vtiger eliminada correctamente');
        await loadVtigerConnections();
      }
      setDeleteConfirmTarget(null);
    } catch (error) {
      toast.error(formatSafeConnectionError(error, 'No se pudo eliminar la conexión.'));
    } finally {
      setDeletingTarget(false);
    }
  };

  const openConnectionHistory = (conn) => {
    const connName = conn.name || conn.nombre || 'Conexión';
    setCoreAuditFilter({
      search: '',
      serverId: conn.id || '',
      serverName: connName,
      status: 'all',
    });
    setActiveMainTab('bitacora');
    loadCoreAuditLog(conn.id || '');
  };

  const filteredServers = useMemo(
    () => servers.filter((srv) => matchesConnectionFilters(srv, connectionFilters, pingStatus[srv.id])),
    [servers, connectionFilters, pingStatus]
  );

  const apiAssignmentLabel = (conn) => {
    const names = conn.scope?.operational_company_names;
    if (!Array.isArray(names)) return 'Asignación no disponible';
    return names.length ? names.join(', ') : 'Sin asignación';
  };

  const filteredApiConnections = useMemo(
    () => apiConnections.filter((conn) => matchesConnectionFilters(conn, connectionFilters, apiTestStatus[conn.id])),
    [apiConnections, connectionFilters, apiTestStatus]
  );

  const sqlHealthSummary = useMemo(
    () => summarizeConnectionsHealth(servers, pingStatus),
    [servers, pingStatus]
  );

  const apiHealthSummary = useMemo(
    () => summarizeConnectionsHealth(apiConnections, apiTestStatus),
    [apiConnections, apiTestStatus]
  );

  const filteredCoreAuditLog = useMemo(() => {
    return coreAuditLog.filter((row) => {
      if (coreAuditFilter.status !== 'all') {
        const st = String(row.estado || '').toUpperCase();
        if (coreAuditFilter.status === 'success' && st !== 'SUCCESS') return false;
        if (coreAuditFilter.status === 'error' && st === 'SUCCESS') return false;
      }
      if (coreAuditFilter.search.trim()) {
        const needle = coreAuditFilter.search.trim().toLowerCase();
        const text = [row.servidor_nombre, row.accion, row.usuario, row.estado, row.ip_origen]
          .filter(Boolean)
          .join(' ')
          .toLowerCase();
        if (!text.includes(needle)) return false;
      }
      return true;
    });
  }, [coreAuditLog, coreAuditFilter]);

  const resetForm = () => {
    setFormData({
      name: '',
      host: '',
      port: 1433,
      database: '',
      username: '',
      password: '',
      system_type: 'MPRO',
      empresa_id: '',
      date_calculation_method: 'inventory_dates',
      sucursales: [],
      tipos_movimiento: [],
      categorias: [],
      departamentos: [],
      active: true,
      visible_en_operaciones: false
    });
    setSqlFormErrors({});
    setSqlSaveError(null);
    setSqlDraftTestResult(null);
    setConnectionValid(false);
    setEditingServer(null);
  };

  // Edición: hidratar detalle desde el contrato legacy por ID.
  // La membresía del inventario sigue siendo integrations-center.
  const openEditDialog = async (server) => {
    if (!permissions.canEdit) {
      toast.error('No tienes permiso para editar conexiones.');
      return;
    }
    if (isCoreProtectedConnection(server)) {
      toast.error('Esta conexión es CORE protegida y no puede editarse desde la interfaz.');
      return;
    }
    try {
      const response = await api.get(`/servers/${server.id}`);
      const detail = response.data || {};
      const resolvedEmpresaRaw = detail.empresa_id ?? detail.EmpresaID ?? server.empresa_id ?? server.EmpresaID ?? server.scope?.empresa_id ?? '';
      const resolvedEmpresaStr = resolvedEmpresaRaw !== null && resolvedEmpresaRaw !== undefined && String(resolvedEmpresaRaw).trim() !== '' && String(resolvedEmpresaRaw).trim() !== '0'
        ? String(resolvedEmpresaRaw).trim()
        : '';
      const resolvedVisible = detail.visible_en_operaciones !== undefined
        ? Boolean(detail.visible_en_operaciones)
        : Boolean(server.visible_en_operaciones);
      setFormData({
        name: detail.name || '',
        host: detail.host || '',
        port: detail.port || 1433,
        database: detail.database || detail.database_name || '',
        username: detail.username || '',
        password: '',
        system_type: detail.system_type || 'MPRO',
        empresa_id: resolvedEmpresaStr,
        date_calculation_method: detail.date_calculation_method || 'inventory_dates',
        sucursales: detail.sucursales || [],
        tipos_movimiento: detail.tipos_movimiento || [],
        categorias: detail.categorias || [],
        departamentos: detail.departamentos || [],
        active: detail.active !== false && detail.activo !== false,
        visible_en_operaciones: resolvedVisible
      });
      setSqlFormErrors({});
      setSqlSaveError(null);
      setSqlDraftTestResult(null);
      setEditingServer({ ...server, ...detail });
      setConnectionValid(false);
      setDialogOpen(true);
    } catch (error) {
      logger.error('Error cargando detalle del servidor:', formatSafeLogSummary(error));
      toast.error(formatSafeConnectionError(error, 'No se pudo cargar el detalle del servidor.'));
    }
  };

  const loadApiAssignments = async (apiId) => {
    setLoadingApiAssignments(true);
    try {
      const [estructuraRes, assignmentsRes] = await Promise.allSettled([
        api.get('/sistema/estructura-organizacional'),
        api.get(`/api-connections/${apiId}/assignments`)
      ]);
      if (estructuraRes.status === 'fulfilled') {
        const empresas = (estructuraRes.value.data?.empresas || []).map(emp => ({
          id: Number(emp.id),
          codigo: emp.codigo,
          unidades_negocio: emp.unidades_negocio,
          sucursales: emp.sucursales || [],
          nombre: emp.nombre || emp.codigo || String(emp.id)
        })).filter(emp => Number.isInteger(emp.id) && emp.id > 0);
        setApiOperationalUnits(empresas);
      } else {
        logger.warn('Estructura organizacional no disponible en editor API:', formatSafeLogSummary(estructuraRes.reason));
        const fallbackEmpresas = (catalogFilterOptions.empresas || []).map(emp => ({
          id: Number(emp.id),
          codigo: emp.codigo,
          unidades_negocio: emp.unidades_negocio || [],
          sucursales: emp.sucursales || [],
          nombre: emp.nombre || emp.codigo || String(emp.id)
        })).filter(emp => Number.isInteger(emp.id) && emp.id > 0);
        setApiOperationalUnits(fallbackEmpresas);
      }
      if (assignmentsRes.status === 'fulfilled') {
        setApiAssignments(assignmentsRes.value.data?.data || []);
      } else {
        logger.error('Error cargando asignaciones operativas:', formatSafeLogSummary(assignmentsRes.reason));
        setApiAssignments([]);
        toast.error(formatSafeConnectionError(assignmentsRes.reason, 'No se pudieron cargar las asignaciones operativas'));
      }
    } finally {
      setLoadingApiAssignments(false);
    }
  };

  const addApiAssignment = async (existing = null, fromSave = false) => {
    const companyId = existing ? String(existing.empresa_id) : selectedApiUnitId;
    const hasOperationalTarget = Boolean(businessUnitId || selectedBranchId);
    if (savingApiAssignment || !editingApi?.id || !companyId || (existing && !hasOperationalTarget)) return;
    if (!existing && apiAssignments.some(item => String(item.empresa_id) === selectedApiUnitId)) return;
    setSavingApiAssignment(true);
    try {
      const written = await api.post(`/api-connections/${editingApi.id}/assignments`, {
        empresa_id: Number(companyId),
        ...(businessUnitId ? { unidad_negocio_id: businessUnitId } : {}),
        ...(selectedBranchId ? { sucursal_id: Number(selectedBranchId) } : {}),
        rol_conexion: existing?.rol_conexion || 'VENTAS_DIA_API_LOCAL',
        prioridad: existing?.prioridad || 1,
        es_principal: existing?.es_principal ?? true
      });
      const saved = written.data?.data;
      if (!written.data?.success || saved?.assignment_id == null ||
          String(saved.empresa_id) !== String(companyId) ||
          String(saved.servidor_id).toLowerCase() !== String(editingApi.id).toLowerCase() ||
          (businessUnitId && String(saved.unidad_negocio_id).toLowerCase() !== String(businessUnitId).toLowerCase()) ||
          (selectedBranchId && String(saved.sucursal_id) !== String(selectedBranchId))) {
        throw new Error('ASSIGNMENT_REJECTED');
      }
      const readback = await api.get(`/api-connections/${editingApi.id}/assignments`);
      const rows = readback.data?.data;
      const origin = String(saved.codigo_sucursal_sistema ?? '').trim();
      const targetName = String(saved.nombre_sucursal_sistema ?? '').trim();
      const matches = Array.isArray(rows) ? rows.filter(row =>
        String(row.empresa_id) === String(companyId) &&
        String(row.servidor_id).toLowerCase() === String(editingApi.id).toLowerCase() &&
        row.rol_conexion === (existing?.rol_conexion || 'VENTAS_DIA_API_LOCAL') &&
        (row.activo === true || row.activo === 1)
      ) : [];
      if (!readback.data?.success || matches.length !== 1 ||
          String(matches[0].assignment_id) !== String(saved.assignment_id) ||
          (hasOperationalTarget && (!targetName ||
            String(matches[0].codigo_sucursal_sistema ?? '').trim() !== origin ||
            String(matches[0].nombre_sucursal_sistema ?? '').trim() !== targetName))) {
        throw new Error('ASSIGNMENT_NOT_CONFIRMED');
      }
      setSelectedApiUnitId('');
      await Promise.all([
        loadApiAssignments(editingApi.id),
        loadBusinessUnits(editingApi.id),
        loadCatalogoOrganizacional()
      ]);
      await loadServers();
      if (!fromSave) toast.success(existing ? 'Unidad / sucursal vinculada a la empresa' : 'Empresa asignada');
      return true;
    } catch (error) {
      logger.error('Error asignando unidad:', formatSafeLogSummary(error));
      if (fromSave) throw error;
      toast.error(error.response?.status === 409
        ? formatSafeConnectionError(error, 'Verifica que la sucursal corresponda a esta empresa y que la asignación siga vacía.')
        : formatSafeConnectionError(error, 'No se pudo guardar la asignación'));
    } finally {
      setSavingApiAssignment(false);
    }
  };

  const removeApiAssignment = async (assignment) => {
    if (savingApiAssignment || !editingApi?.id) return;
    setSavingApiAssignment(true);
    try {
      await api.delete(
        `/api-connections/${editingApi.id}/assignments/${assignment.empresa_id}/${assignment.rol_conexion}`
      );
      await Promise.all([
        loadApiAssignments(editingApi.id),
        loadBusinessUnits(editingApi.id),
        loadCatalogoOrganizacional()
      ]);
      await loadServers();
      toast.success('Empresa desasignada');
    } catch (error) {
      logger.error('Error desasignando unidad:', formatSafeLogSummary(error));
      toast.error(formatSafeConnectionError(error, 'No se pudo desasignar la unidad'));
    } finally {
      setSavingApiAssignment(false);
    }
  };

  const loadApiReplicationPolicy = async (apiId) => {
    try {
      const response = await api.get(`/api-connections/${apiId}/replication-policy`);
      const policy = response.data?.data || {};
      setApiReplicationPolicy({
        enabled: policy.enabled !== false,
        cutoff_time: policy.cutoff_time || '',
        timezone: policy.timezone || ''
      });
    } catch (error) {
      logger.error('Error cargando política de réplica:', formatSafeLogSummary(error));
      toast.error('No se pudo cargar la política de réplica');
    }
  };

  const saveApiReplicationPolicy = async () => {
    if (!editingApi?.id) return;
    setSavingApiReplicationPolicy(true);
    try {
      const response = await api.put(
        `/api-connections/${editingApi.id}/replication-policy`,
        apiReplicationPolicy
      );
      setApiReplicationPolicy(response.data?.data || apiReplicationPolicy);
      toast.success('Política de réplica guardada');
    } catch (error) {
      logger.error('Error guardando política de réplica:', formatSafeLogSummary(error));
      toast.error(formatSafeConnectionError(error, 'No se pudo guardar la política de réplica'));
    } finally {
      setSavingApiReplicationPolicy(false);
    }
  };

  const openEditApi = async (apiConn) => {
    if (!permissions.canEdit) {
      toast.error('No tienes permiso para editar conexiones.');
      return;
    }
    if (isCoreProtectedConnection(apiConn)) {
      toast.error('Esta conexión está protegida y no puede editarse desde la interfaz.');
      return;
    }
    try {
      const response = await api.get(`/api-connections/${apiConn.id}`);
      const detail = response.data?.data || {};
      setEditingApi({ ...apiConn, ...detail });
      setApiFormData({
        name: detail.name || apiConn.name || '',
        url: detail.url || apiConn.url || '',
        api_key: '',
        tipo: detail.tipo || apiConn.tipo || '',
        activo: detail.activo !== false,
        visible_en_operaciones: detail.visible_en_operaciones === true
      });
      setApiFormErrors({});
      setApiSaveError(null);
      setApiModalTestResult(null);
      setSelectedApiUnitId('');
      await Promise.all([
        loadApiAssignments(apiConn.id),
        loadBusinessUnits(apiConn.id),
        loadApiReplicationPolicy(apiConn.id)
      ]);
      setQueryTestData({
        tipo_uso: detail.tipo_uso || 'Otro',
        nombre_consulta: detail.nombre_consulta || '',
        sql_query: detail.sql_query || DEFAULT_SQL_QUERY,
        timeout: 30
      });
      setQueryTestResult(null);
      setApiDialogOpen(true);
    } catch (error) {
      logger.error('Error cargando detalle de la conexión API:', formatSafeLogSummary(error));
      toast.error(formatSafeConnectionError(error, 'No se pudo cargar el detalle de la conexión API.'));
    }
  };

  const getFilterCount = (server) => {
    const tiposCount = server.tipos_movimiento?.length || 0;
    const catCount = server.categorias?.length || 0;
    const deptCount = server.departamentos?.length || 0;
    return tiposCount + catCount + deptCount;
  };

  const getHomologationPresentation = (connection) => {
    const homologation = connection?.homologation || {};
    const status = String(homologation.status || 'NOT_ASSESSED').toUpperCase();
    const source = homologation.certification_source;
    const labels = {
      NOT_ASSESSED: 'No evaluada',
      PENDING: 'Pendiente',
      IN_PROGRESS: 'En proceso',
      PARTIAL: 'Parcial',
      CERTIFIED: source === 'REUSED' ? 'Certificada · Reutilizada' : 'Certificada',
      REVALIDATION_REQUIRED: 'Revalidación requerida',
      BLOCKED: 'Bloqueada',
      NOT_APPLICABLE: 'No aplica'
    };
    const classes = {
      NOT_ASSESSED: 'bg-zinc-50 text-zinc-600 border-zinc-200',
      PENDING: 'bg-amber-50 text-amber-700 border-amber-200',
      IN_PROGRESS: 'bg-blue-50 text-blue-700 border-blue-200',
      PARTIAL: 'bg-orange-50 text-orange-700 border-orange-200',
      CERTIFIED: 'bg-green-50 text-green-700 border-green-200',
      REVALIDATION_REQUIRED: 'bg-red-50 text-red-700 border-red-200',
      BLOCKED: 'bg-red-50 text-red-700 border-red-200',
      NOT_APPLICABLE: 'bg-zinc-50 text-zinc-500 border-zinc-200'
    };
    return {
      status,
      label: labels[status] || status,
      className: classes[status] || classes.NOT_ASSESSED,
      source,
      sourceContractVersion: homologation.source_contract_version,
      edarsahubContractVersion: homologation.edarsahub_contract_version,
      domains: homologation.domains || []
    };
  };

  const isOperationallyEligible = (connection) => {
    const unitCount = connection?.scope?.unidad_negocio_ids?.length || 0;
    const homologation = getHomologationPresentation(connection);
    return unitCount > 0 && homologation.status === 'CERTIFIED';
  };

  const renderHomologationBadge = (connection) => {
    const state = getHomologationPresentation(connection);
    return (
      <Badge
        variant="outline"
        className={`text-xs ${state.className}`}
        title={
          state.sourceContractVersion || state.edarsahubContractVersion
            ? `Origen: ${state.sourceContractVersion || '-'} · EDARSAHUB: ${state.edarsahubContractVersion || '-'}`
            : state.label
        }
      >
        {state.label}
      </Badge>
    );
  };

  if (effectivePermissionsLoading) {
    return (
      <div className="flex flex-col items-center justify-center h-64 gap-3 text-zinc-600" data-testid="servidores-permissions-loading">
        <Loader2 className="h-8 w-8 animate-spin text-zinc-700" />
        <p className="text-sm">Verificando permisos de acceso a Conexiones Universales...</p>
      </div>
    );
  }

  if (effectivePermissionsError) {
    const isPermissionDenied = effectivePermissionsError.kind === 'permission_denied';
    const isSessionExpired = effectivePermissionsError.kind === 'session_expired';
    const containerClasses = isPermissionDenied
      ? 'max-w-xl mx-auto my-12 rounded-xl border border-amber-200 bg-amber-50/70 p-6 text-center space-y-3'
      : 'max-w-xl mx-auto my-12 rounded-xl border border-red-200 bg-red-50/70 p-6 text-center space-y-3';
    return (
      <div
        className={containerClasses}
        role="alert"
        data-testid={isPermissionDenied ? 'servidores-access-denied' : `servidores-permissions-error-${effectivePermissionsError.kind}`}
      >
        {isPermissionDenied ? (
          <Lock className="h-10 w-10 text-amber-600 mx-auto" />
        ) : (
          <AlertTriangle className="h-10 w-10 text-red-600 mx-auto" />
        )}
        <h1 className="text-xl font-bold text-zinc-900">{effectivePermissionsError.title}</h1>
        <p className="text-sm text-zinc-700">{effectivePermissionsError.message}</p>
        <div className="flex items-center justify-center gap-2 pt-2">
          {effectivePermissionsError.canRetry && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => loadEffectivePermissions()}
              data-testid="servidores-retry-permissions-btn"
            >
              <RefreshCw className="h-4 w-4 mr-2" />
              Reintentar
            </Button>
          )}
          {isSessionExpired && (
            <Button
              type="button"
              size="sm"
              onClick={() => {
                window.location.href = '/login';
              }}
              data-testid="servidores-relogin-btn"
            >
              Iniciar sesión
            </Button>
          )}
        </div>
      </div>
    );
  }

  if (permissions.loaded && !permissions.canView) {
    return (
      <div
        className="max-w-xl mx-auto my-12 rounded-xl border border-amber-200 bg-amber-50/70 p-6 text-center space-y-3"
        role="alert"
        data-testid="servidores-access-denied"
      >
        <Lock className="h-10 w-10 text-amber-600 mx-auto" />
        <h1 className="text-xl font-bold text-zinc-900">Acceso restringido</h1>
        <p className="text-sm text-zinc-700">
          Tu cuenta no tiene el permiso <strong>SERVIDORES_VER</strong> para consultar las Conexiones Universales de Servidores.
          Solicita acceso al administrador del sistema si necesitas consultar o administrar conexiones.
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-6" data-testid="servidores-page">
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <div>
          <h1 className="text-2xl sm:text-3xl font-extrabold text-zinc-900" style={{ fontFamily: 'Manrope, sans-serif' }}>
            Conexiones Universales de Servidores
          </h1>
          <p className="text-sm sm:text-base text-zinc-600 mt-1">
            Administra y supervisa conexiones a bases de datos SQL, APIs locales y enlaces del sistema en un solo lugar.
          </p>
        </div>
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={() => loadServers()}
          disabled={loading}
          className="self-start sm:self-auto"
          data-testid="refresh-connections-button"
        >
          <RefreshCw className={`h-4 w-4 mr-2 ${loading ? 'animate-spin' : ''}`} />
          Actualizar inventario
        </Button>
      </div>

      {permissions.isReadOnly && (
        <div
          className="flex items-start gap-2.5 rounded-lg border border-blue-200 bg-blue-50/70 px-4 py-3 text-sm text-blue-900"
          role="status"
          data-testid="servidores-readonly-banner"
        >
          <Eye className="h-4 w-4 mt-0.5 shrink-0 text-blue-600" />
          <div>
            <strong>Modo solo lectura:</strong> puedes consultar conexiones y revisar su estado de salud, pero las acciones de alta, edición, eliminación y prueba de conectividad no están habilitadas para tu perfil.
          </div>
        </div>
      )}

      {/* Tabs principales del Centro de Conexiones */}
      <Tabs value={activeMainTab} onValueChange={setActiveMainTab} className="w-full">
        <TabsList className="grid w-full max-w-5xl grid-cols-2 sm:grid-cols-3 md:grid-cols-5 lg:grid-cols-6 h-auto gap-1 mb-6">
          <TabsTrigger value="sql" className="flex items-center gap-2 py-2">
            <Database className="h-4 w-4 shrink-0" />
            <span>SQL Servers</span>
          </TabsTrigger>
          <TabsTrigger value="api" className="flex items-center gap-2 py-2">
            <Globe className="h-4 w-4 shrink-0" />
            <span>Conexiones API</span>
          </TabsTrigger>
          <TabsTrigger value="vtiger" className="flex items-center gap-2 py-2">
            <Link2 className="h-4 w-4 shrink-0" />
            <span>Vtiger CRM</span>
          </TabsTrigger>
          <TabsTrigger value="api-factory" className="flex items-center gap-2 py-2" data-testid="tab-api-factory" data-enterprise-tab-id="sistema.servidores.api-factory">
            <Code className="h-4 w-4 shrink-0" />
            <span>API Factory</span>
          </TabsTrigger>
          <TabsTrigger value="remote-access" data-enterprise-tab-id="sistema.servidores.remote-access">
            <EnterpriseTabLabel tabId="sistema.servidores.remote-access">Acceso remoto</EnterpriseTabLabel>
          </TabsTrigger>
          <TabsTrigger value="bitacora" className="flex items-center gap-2 py-2" data-testid="tab-bitacora-core">
            <History className="h-4 w-4 shrink-0" />
            <span>Bitácora</span>
          </TabsTrigger>
        </TabsList>

        {/* Tab: SQL Servers */}
        <TabsContent value="sql">
          <div className="flex flex-wrap items-center justify-end mb-4 gap-2">
            {permissions.canExecute && (
              <Button
                onClick={pingAllServers}
                variant="outline"
                disabled={filteredServers.length === 0}
                className="border-blue-200 text-blue-700 hover:bg-blue-50"
                data-testid="ping-all-servers-button"
              >
                <Wifi className="h-4 w-4 mr-2" />
                Probar Todos
              </Button>
            )}
            {permissions.canCreate && (
              <Button
                onClick={() => {
                  resetForm();
                  setDialogOpen(true);
                }}
                className="bg-zinc-900 text-zinc-50 hover:bg-zinc-800"
                data-testid="add-server-button"
              >
                <Plus className="h-4 w-4 mr-2" />
                Agregar Servidor
              </Button>
            )}
          </div>

          {sqlLoadError && (
            <div
              role="alert"
              className="mb-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-900"
              data-testid="sql-load-error-banner"
            >
              <div className="flex items-start gap-2.5">
                <AlertCircle className="h-5 w-5 text-red-600 shrink-0 mt-0.5" />
                <div>
                  <p className="font-semibold">No se pudieron cargar las conexiones SQL</p>
                  <p className="text-red-800 mt-0.5">{sqlLoadError}</p>
                </div>
              </div>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => loadServers()}
                className="border-red-300 text-red-800 hover:bg-red-100 self-start sm:self-auto"
                data-testid="sql-retry-load-button"
              >
                <RefreshCw className="h-4 w-4 mr-1.5" />
                Reintentar
              </Button>
            </div>
          )}

          <ServidoresFilterBar
            summary={sqlHealthSummary}
            filters={connectionFilters}
            onFilterChange={handleFilterChange}
            onClearFilters={handleClearFilters}
            catalogOptions={catalogFilterOptions}
            totalCount={servers.length}
            filteredCount={filteredServers.length}
            loadingCatalog={loadingEstructuraCatalog}
            testIdPrefix="sql"
          />

          {/* Selector de vista SQL */}
          <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
            <span className="text-sm text-zinc-500">
              {filteredServers.length} de {servers.length} servidores SQL
            </span>
            <div className="flex items-center gap-1 bg-zinc-100 rounded-lg p-1" role="group" aria-label="Modo de vista SQL">
              <Button
                variant={sqlViewMode === 'cards' ? 'default' : 'ghost'}
                size="sm"
                className={`h-7 px-3 ${sqlViewMode === 'cards' ? 'bg-white shadow-sm' : ''}`}
                onClick={() => setSqlViewMode('cards')}
              >
                <LayoutGrid className="h-4 w-4 mr-1" />
                Tarjetas
              </Button>
              <Button
                variant={sqlViewMode === 'list' ? 'default' : 'ghost'}
                size="sm"
                className={`h-7 px-3 ${sqlViewMode === 'list' ? 'bg-white shadow-sm' : ''}`}
                onClick={() => setSqlViewMode('list')}
              >
                <List className="h-4 w-4 mr-1" />
                Lista
              </Button>
            </div>
          </div>

          {loading ? (
            <div className="flex flex-col items-center justify-center h-64 gap-3" data-testid="sql-loading-state">
              <div className="animate-spin rounded-full h-10 w-10 border-b-2 border-zinc-900"></div>
              <p className="text-sm text-zinc-500">Cargando conexiones SQL...</p>
            </div>
          ) : (
            <>
            {/* VISTA LISTA COMPACTA - SERVIDORES SQL */}
            {sqlViewMode === 'list' && (
              <div className="border border-zinc-200 rounded-lg overflow-hidden mb-4 bg-white">
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead className="bg-zinc-50 border-b border-zinc-200">
                      <tr>
                        <th className="px-3 py-2 text-left font-medium text-zinc-600">Estado</th>
                        <th className="px-3 py-2 text-left font-medium text-zinc-600">Nombre</th>
                        <th className="px-3 py-2 text-left font-medium text-zinc-600">Sistema</th>
                        <th className="px-3 py-2 text-left font-medium text-zinc-600">Host:Puerto</th>
                        <th className="px-3 py-2 text-left font-medium text-zinc-600">Base de datos</th>
                        <th className="px-3 py-2 text-left font-medium text-zinc-600">Homologación</th>
                        <th className="px-3 py-2 text-left font-medium text-zinc-600">Visible Op.</th>
                        <th className="px-3 py-2 text-left font-medium text-zinc-600">Activo</th>
                        <th className="px-3 py-2 text-right font-medium text-zinc-600">Acciones</th>
                      </tr>
                    </thead>
                    <tbody>
                      {filteredServers.map((server) => {
                        const isCore = isCoreProtectedConnection(server);
                        const isActive = server.activo !== false && server.active !== false;
                        const canTestThis = permissions.canExecute && (!isCore || permissions.isSuperAdmin);
                        return (
                        <tr key={server.id} className={`border-b border-zinc-100 hover:bg-zinc-50 ${isCore ? 'bg-amber-50/30' : ''}`}>
                          {/* Estado */}
                          <td className="px-3 py-2">
                            {pingStatus[server.id]?.loading ? (
                              <span className="inline-flex items-center gap-1 text-blue-600">
                                <Loader2 className="h-3 w-3 animate-spin" />
                                <span className="text-xs">Probando...</span>
                              </span>
                            ) : pingStatus[server.id]?.status === 'connected' ? (
                              <span className="inline-flex items-center gap-1 text-green-600">
                                <Wifi className="h-3 w-3" />
                                <span className="text-xs">{pingStatus[server.id]?.historical ? 'Último: Conectado' : 'Online'}</span>
                              </span>
                            ) : pingStatus[server.id]?.status === 'error' ? (
                              <span className="inline-flex items-center gap-1 text-red-600">
                                <WifiOff className="h-3 w-3" />
                                <span className="text-xs">{pingStatus[server.id]?.historical ? 'Último: Error' : 'Offline'}</span>
                              </span>
                            ) : (
                              <span className="inline-flex items-center gap-1 text-zinc-400">
                                <Clock className="h-3 w-3" />
                                <span className="text-xs">Sin evidencia</span>
                              </span>
                            )}
                            {pingStatus[server.id]?.historical && (
                              <div className="mt-1 text-xs text-zinc-500">{historicalCheckLabel(pingStatus[server.id])}</div>
                            )}
                          </td>
                          {/* Nombre */}
                          <td className="px-3 py-2 font-medium text-zinc-800">
                            <div className="flex items-center gap-1.5 flex-wrap">
                              <span>{formatNombreSucursal(server.name)}</span>
                              {isCore && (
                                <Badge
                                  variant="outline"
                                  className="text-[11px] bg-amber-50 text-amber-800 border-amber-300"
                                  data-testid={`core-badge-${server.id}`}
                                >
                                  <Shield className="h-3 w-3 mr-1" />
                                  CORE · Protegida
                                </Badge>
                              )}
                            </div>
                          </td>
                          {/* Sistema */}
                          <td className="px-3 py-2">
                            <Badge variant="outline" className="text-xs">{server.system_type}</Badge>
                          </td>
                          {/* Host:Puerto */}
                          <td className="px-3 py-2 text-zinc-600 text-xs font-mono max-w-40 truncate" title={`${server.host}:${server.port}`}>
                            {server.host ? `${server.host.substring(0, 25)}${server.host.length > 25 ? '...' : ''}:${server.port}` : '-'}
                          </td>
                          {/* Base de datos */}
                          <td className="px-3 py-2 text-zinc-600 text-xs">{server.database || '-'}</td>
                          {/* Homologación */}
                          <td className="px-3 py-2">
                            {renderHomologationBadge(server)}
                          </td>
                          {/* Visible Operaciones */}
                          <td className="px-3 py-2">
                            {isCore ? (
                              <span className="text-xs text-amber-700">Protegida</span>
                            ) : permissions.canEdit ? (
                              <button
                                type="button"
                                role="switch"
                                aria-checked={server.visible_en_operaciones !== false}
                                aria-label={`Visibilidad en operaciones para ${formatNombreSucursal(server.name)}`}
                                onClick={() => toggleVisibilidadOperaciones(server)}
                                className={`relative inline-flex h-5 w-9 items-center rounded-full transition-colors ${
                                  server.visible_en_operaciones !== false ? 'bg-green-500' : 'bg-zinc-300'
                                }`}
                              >
                                <span
                                  className={`inline-block h-4 w-4 transform rounded-full bg-white shadow transition-transform ${
                                    server.visible_en_operaciones !== false ? 'translate-x-4' : 'translate-x-0.5'
                                  }`}
                                />
                              </button>
                            ) : (
                              <span className={`text-xs ${server.visible_en_operaciones ? 'text-green-600' : 'text-zinc-400'}`}>
                                {server.visible_en_operaciones ? 'Sí' : 'No'}
                              </span>
                            )}
                          </td>
                          {/* Activo */}
                          <td className="px-3 py-2">
                            {isCore ? (
                              <Badge variant="outline" className="text-xs bg-amber-50 text-amber-800 border-amber-200">
                                Sistema
                              </Badge>
                            ) : permissions.canEdit ? (
                              <Button
                                type="button"
                                variant="ghost"
                                size="sm"
                                className={`h-7 px-2 text-xs ${isActive ? 'text-green-700 hover:bg-green-50' : 'text-zinc-500 hover:bg-zinc-100'}`}
                                onClick={() => toggleServerActive(server)}
                                aria-label={isActive ? `Desactivar ${formatNombreSucursal(server.name)}` : `Activar ${formatNombreSucursal(server.name)}`}
                              >
                                <Power className="h-3 w-3 mr-1" />
                                {isActive ? 'Activa' : 'Inactiva'}
                              </Button>
                            ) : (
                              <span className={`text-xs ${isActive ? 'text-green-600' : 'text-zinc-400'}`}>
                                {isActive ? 'Activa' : 'Inactiva'}
                              </span>
                            )}
                          </td>
                          {/* Acciones */}
                          <td className="px-3 py-2">
                            <div className="flex items-center justify-end gap-1">
                              {canTestThis && (
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  className="h-7 w-7 p-0"
                                  onClick={() => pingServer(server.id)}
                                  disabled={pingStatus[server.id]?.loading}
                                  title="Probar conexión SQL"
                                  aria-label={`Probar conexión ${formatNombreSucursal(server.name)}`}
                                >
                                  {pingStatus[server.id]?.loading ? (
                                    <Loader2 className="h-3 w-3 animate-spin" />
                                  ) : (
                                    <Wifi className="h-3 w-3" />
                                  )}
                                </Button>
                              )}
                              {permissions.canEdit && !isCore && (
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  className="h-7 w-7 p-0"
                                  onClick={() => openEditDialog(server)}
                                  title="Editar servidor"
                                  aria-label={`Editar servidor ${formatNombreSucursal(server.name)}`}
                                >
                                  <Edit className="h-3 w-3" />
                                </Button>
                              )}
                              {permissions.canExecute && !isCore && (
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  className="h-7 w-7 p-0"
                                  onClick={() => {
                                    setServerForUniversalTest(server);
                                    setUniversalTestConnectionType('sql');
                                    setUniversalTestOpen(true);
                                  }}
                                  title="Test Universal"
                                  aria-label={`Abrir Test Universal para ${formatNombreSucursal(server.name)}`}
                                >
                                  <TestTube2 className="h-3 w-3" />
                                </Button>
                              )}
                              {permissions.canViewAuditLog && (
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  className="h-7 w-7 p-0"
                                  onClick={() => openConnectionHistory(server)}
                                  title="Ver historial de ejecuciones"
                                  aria-label={`Ver historial de ${formatNombreSucursal(server.name)}`}
                                >
                                  <History className="h-3 w-3" />
                                </Button>
                              )}
                              {permissions.canDelete && !isCore && (
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  className="h-7 w-7 p-0 text-red-600 hover:text-red-700 hover:bg-red-50"
                                  onClick={() => handleDelete(server)}
                                  title="Eliminar servidor"
                                  aria-label={`Eliminar servidor ${formatNombreSucursal(server.name)}`}
                                >
                                  <Trash2 className="h-3 w-3" />
                                </Button>
                              )}
                            </div>
                          </td>
                        </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
                {servers.length === 0 ? (
                  <div className="text-center py-10 text-zinc-500" data-testid="sql-empty-state">
                    <Database className="h-10 w-10 mx-auto mb-3 opacity-40" />
                    <p className="font-medium text-zinc-700">No hay servidores SQL configurados</p>
                    <p className="text-xs mt-1">Agrega una conexión SQL para empezar a administrar fuentes de datos.</p>
                  </div>
                ) : filteredServers.length === 0 && (
                  <div className="text-center py-10 text-zinc-500" data-testid="sql-filtered-empty-state">
                    <p className="font-medium text-zinc-700">Ningún servidor coincide con los filtros seleccionados</p>
                    <Button type="button" variant="outline" size="sm" className="mt-3" onClick={handleClearFilters}>
                      Limpiar filtros
                    </Button>
                  </div>
                )}
              </div>
            )}

            {/* VISTA TARJETAS - SERVIDORES SQL */}
            {sqlViewMode === 'cards' && (
            <>
            {servers.length === 0 ? (
              <div className="text-center py-12 text-zinc-500 border border-dashed border-zinc-200 rounded-lg bg-white" data-testid="sql-empty-state">
                <Database className="h-12 w-12 mx-auto mb-3 opacity-40" />
                <p className="font-medium text-zinc-700">No hay servidores SQL configurados</p>
                <p className="text-sm mt-1">Usa el botón &ldquo;Agregar Servidor&rdquo; para dar de alta tu primera conexión.</p>
              </div>
            ) : filteredServers.length === 0 ? (
              <div className="text-center py-12 text-zinc-500 border border-dashed border-zinc-200 rounded-lg bg-white" data-testid="sql-filtered-empty-state">
                <p className="font-medium text-zinc-700">No hay conexiones SQL que coincidan con los filtros actuales</p>
                <p className="text-sm mt-1">Prueba cambiando la empresa, unidad, sucursal o estado de salud.</p>
                <Button type="button" variant="outline" size="sm" className="mt-3" onClick={handleClearFilters}>
                  Limpiar filtros
                </Button>
              </div>
            ) : (
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
              {filteredServers.map((server) => {
                const isCore = isCoreProtectedConnection(server);
                const isActive = server.activo !== false && server.active !== false;
                const canTestThis = permissions.canExecute && (!isCore || permissions.isSuperAdmin);
                return (
            <Card
              key={server.id}
              className={`border shadow-sm transition-colors ${isCore ? 'border-amber-300 bg-amber-50/20' : 'border-zinc-200 hover:border-zinc-300'}`}
              data-testid={isCore ? 'core-server-card' : 'server-card'}
            >
              <CardHeader className="pb-3">
                <div className="flex items-start justify-between gap-2">
                  <div className="flex items-center gap-3 min-w-0">
                    <div className="relative shrink-0">
                      <div className={`p-2 rounded-lg ${isCore ? 'bg-amber-100' : 'bg-blue-50'}`}>
                        {isCore ? (
                          <Shield className="h-5 w-5 text-amber-700" />
                        ) : (
                          <Database className="h-5 w-5 text-blue-600" />
                        )}
                      </div>
                      {/* Indicador de estado Online/Offline */}
                      <StatusIndicator pingStatus={pingStatus[server.id]} />
                    </div>
                    <div className="min-w-0">
                      <CardTitle className="text-lg font-semibold truncate">{formatNombreSucursal(server.name)}</CardTitle>
                      <div className="flex flex-wrap items-center gap-1.5 mt-1">
                        <span className="text-xs text-zinc-500">{server.system_type}</span>
                        <Badge
                          variant="outline"
                          className={`text-[11px] ${isActive ? 'bg-green-50 text-green-700 border-green-200' : 'bg-zinc-100 text-zinc-600 border-zinc-200'}`}
                        >
                          {isActive ? 'Activa' : 'Inactiva'}
                        </Badge>
                        {isCore && (
                          <Badge
                            variant="outline"
                            className="text-[11px] bg-amber-50 text-amber-800 border-amber-300"
                            data-testid={`core-badge-${server.id}`}
                          >
                            <Shield className="h-3 w-3 mr-1" />
                            CORE · Protegida
                          </Badge>
                        )}
                      </div>
                    </div>
                  </div>
                  {/* Botón de estado Online/Offline */}
                  <div className="shrink-0 text-right">
                    <StatusButton
                      pingStatus={pingStatus[server.id]}
                      serverId={server.id}
                      onPing={pingServer}
                      canExecute={canTestThis}
                    />
                    {pingStatus[server.id]?.historical && (
                      <div className="mt-1 text-xs text-zinc-500">{historicalCheckLabel(pingStatus[server.id])}</div>
                    )}
                  </div>
                </div>
              </CardHeader>
              <CardContent>
                {isCore && (
                  <div className="mb-3 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900 flex items-start gap-2" data-testid="core-protection-notice">
                    <Lock className="h-3.5 w-3.5 shrink-0 mt-0.5 text-amber-700" />
                    <span>
                      Conexión central del sistema (CORE). Está protegida contra edición, desactivación y eliminación desde esta pantalla.
                    </span>
                  </div>
                )}

                <div className="space-y-2 text-sm">
                  <div className="flex justify-between gap-2">
                    <span className="text-zinc-600">Host:</span>
                    <span className="font-mono text-zinc-900 text-xs truncate max-w-[180px]" title={server.host || ''}>{server.host || '—'}</span>
                  </div>
                  <div className="flex justify-between gap-2">
                    <span className="text-zinc-600">Puerto:</span>
                    <span className="font-mono text-zinc-900">{server.port || '—'}</span>
                  </div>
                  <div className="flex justify-between gap-2">
                    <span className="text-zinc-600">Base de Datos:</span>
                    <span className="font-mono text-zinc-900 truncate max-w-[180px]">{server.database || '—'}</span>
                  </div>
                  <div className="flex justify-between gap-2">
                    <span className="text-zinc-600">Usuario:</span>
                    <span className="font-mono text-zinc-900">{server.username || '—'}</span>
                  </div>
                  {server.scope?.unidades_negocio?.length > 0 && (
                    <div className="flex justify-between gap-2">
                      <span className="text-zinc-600">Unidades:</span>
                      <span className="text-xs text-zinc-800 text-right truncate max-w-[190px]" title={server.scope.unidades_negocio.map((u) => u.nombre || u.codigo).join(', ')}>
                        {server.scope.unidades_negocio.map((u) => u.nombre || u.codigo).join(', ')}
                      </span>
                    </div>
                  )}

                  <div className="pt-2 border-t border-zinc-100 text-xs text-zinc-600 space-y-0.5" data-testid="sql-connection-health-evidence">
                    <p>Salud registrada: <strong>{server.health?.has_evidence === true ? (server.health.status || 'Desconocida') : 'Sin evidencia'}</strong></p>
                    {server.health?.has_evidence === true && <>
                      <p>Última prueba: {server.health.last_test_utc || server.health.last_check || 'Sin registro'}</p>
                      <p>Latencia: {server.health.latency_ms == null ? 'Sin registro' : String(server.health.latency_ms) + ' ms'}</p>
                      {server.health.last_success_utc && <p>Último éxito: {server.health.last_success_utc}</p>}
                      {server.health.last_error_utc && <p className="text-red-700">Último error: {server.health.last_error_utc}</p>}
                      <p>Último sync: {server.health.last_sync_utc || 'Sin registro'}</p>
                      <p>Último sync exitoso: {server.health.last_successful_sync_utc || 'Sin registro'}</p>
                      {server.health.last_error_code && <p className="text-red-700">Código error: {String(server.health.last_error_code)}</p>}
                      {server.health.last_error_message && (
                        <p className="text-red-700 break-words">Detalle: {redactSecretPatterns(server.health.last_error_message)}</p>
                      )}
                      <p className="text-zinc-400">Evidencia histórica; no es prueba en vivo.</p>
                    </>}
                    {server.health?.has_evidence !== true && (
                      <p className="text-zinc-400">Aún sin prueba registrada; estar activa no implica salud confirmada.</p>
                    )}
                  </div>

                  {/* Homologación canónica */}
                  <div className="pt-2 border-t border-zinc-100">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs text-zinc-500">Homologación:</span>
                      {renderHomologationBadge(server)}
                    </div>
                    {server.homologation?.profile_code && (
                      <p className="text-xs text-zinc-400 mt-1">
                        Perfil: {server.homologation.profile_code}
                      </p>
                    )}
                  </div>

                  {!isCore && (
                    <>
                      {/* Mostrar estado de consultas SQL */}
                      <div className="pt-2 border-t border-zinc-100">
                        <div className="flex items-center justify-between">
                          <span className="text-xs text-zinc-500">Consultas SQL:</span>
                          {server.queries_configured ? (
                            <Badge variant="outline" className="bg-green-50 text-green-700 border-green-200 text-xs">
                              <CheckCircle2 className="h-3 w-3 mr-1" />
                              Configuradas
                            </Badge>
                          ) : (
                            <Badge variant="outline" className="bg-orange-50 text-orange-700 border-orange-200 text-xs">
                              <AlertCircle className="h-3 w-3 mr-1" />
                              Pendientes
                            </Badge>
                          )}
                        </div>
                      </div>

                      {/* Mostrar estado de filtros */}
                      <div className="pt-2 border-t border-zinc-100">
                        <div className="flex items-center justify-between">
                          <span className="text-xs text-zinc-500">Filtros configurados:</span>
                          <span className={`text-xs font-medium ${getFilterCount(server) > 0 ? 'text-green-600' : 'text-orange-500'}`}>
                            {getFilterCount(server) > 0 ? `${getFilterCount(server)} activos` : 'Sin configurar'}
                          </span>
                        </div>
                        {getFilterCount(server) > 0 && (
                          <div className="mt-1 text-xs text-zinc-600">
                            <span className="inline-block bg-zinc-100 rounded px-1.5 py-0.5 mr-1">
                              Mov: {server.tipos_movimiento?.length || 0}
                            </span>
                            <span className="inline-block bg-zinc-100 rounded px-1.5 py-0.5 mr-1">
                              Cat: {server.categorias?.length || 0}
                            </span>
                            <span className="inline-block bg-zinc-100 rounded px-1.5 py-0.5">
                              Dept: {server.departamentos?.length || 0}
                            </span>
                          </div>
                        )}
                      </div>

                      {/* Estado Activar / Desactivar */}
                      <div className="pt-2 border-t border-zinc-100">
                        <div className="flex items-center justify-between">
                          <span className="text-xs text-zinc-500">Conexión activa:</span>
                          <button
                            type="button"
                            role="switch"
                            aria-checked={isActive}
                            aria-label={`Activar o desactivar ${formatNombreSucursal(server.name)}`}
                            disabled={!permissions.canEdit}
                            onClick={() => toggleServerActive(server)}
                            data-testid={`toggle-active-server-${server.id}`}
                            className={`relative inline-flex h-5 w-9 items-center rounded-full transition-colors ${
                              isActive ? 'bg-green-500' : 'bg-zinc-300'
                            } ${!permissions.canEdit ? 'opacity-50 cursor-not-allowed' : ''}`}
                            title={permissions.canEdit ? (isActive ? 'Desactivar conexión' : 'Activar conexión') : 'Requiere permiso SERVIDORES_EDITAR'}
                          >
                            <span
                              className={`inline-block h-4 w-4 transform rounded-full bg-white shadow transition-transform ${
                                isActive ? 'translate-x-4' : 'translate-x-0.5'
                              }`}
                            />
                          </button>
                        </div>
                      </div>

                      {/* Mostrar visibilidad en operaciones */}
                      <div className="pt-2 border-t border-zinc-100">
                        <div className="flex items-center justify-between">
                          <span className="text-xs text-zinc-500">Visible en Operaciones:</span>
                          <button
                            type="button"
                            role="switch"
                            aria-checked={server.visible_en_operaciones !== false}
                            aria-label={`Mostrar u ocultar en Operaciones ${formatNombreSucursal(server.name)}`}
                            disabled={!permissions.canEdit}
                            onClick={() => toggleVisibilidadOperaciones(server)}
                            data-testid={`toggle-visible-server-${server.id}`}
                            className={`relative inline-flex h-5 w-9 items-center rounded-full transition-colors ${
                              server.visible_en_operaciones !== false ? 'bg-green-500' : 'bg-zinc-300'
                            } ${!permissions.canEdit ? 'opacity-50 cursor-not-allowed' : ''}`}
                            title={
                              !permissions.canEdit
                                ? 'Requiere permiso SERVIDORES_EDITAR'
                                : server.visible_en_operaciones !== false
                                  ? 'Visible en dashboards'
                                  : 'Oculto en dashboards'
                            }
                          >
                            <span
                              className={`inline-block h-4 w-4 transform rounded-full bg-white shadow transition-transform ${
                                server.visible_en_operaciones !== false ? 'translate-x-4' : 'translate-x-0.5'
                              }`}
                            />
                          </button>
                        </div>
                        <p className="text-xs text-zinc-400 mt-1">
                          {server.visible_en_operaciones !== false
                            ? 'Aparece en reportes, compras, comercial, etc.'
                            : 'Solo visible aquí para administración'}
                        </p>
                      </div>
                    </>
                  )}
                </div>

                {pingStatus[server.id]?.message && !pingStatus[server.id]?.loading && pingStatus[server.id]?.status === 'error' && (
                  <div className="mt-3 rounded-md border border-red-200 bg-red-50 px-2.5 py-2 text-xs text-red-800" role="alert">
                    {pingStatus[server.id].message}
                  </div>
                )}

                <div className="flex flex-col gap-2 mt-4">
                  {/* Botón principal: Configurar Consultas SQL */}
                  {permissions.canEdit && !isCore && (
                    <Button
                      variant={server.queries_configured ? "outline" : "default"}
                      size="sm"
                      className={server.queries_configured ? "" : "bg-blue-600 hover:bg-blue-700 text-white"}
                      onClick={() => {
                        setSelectedServer(server);
                        setQueryWizardOpen(true);
                      }}
                      data-testid="config-queries-button"
                    >
                      <Code className="h-4 w-4 mr-1" />
                      {server.queries_configured ? 'Editar Consultas SQL' : 'Configurar Consultas SQL'}
                    </Button>
                  )}

                  {/* Botón Test Universal SQL/API */}
                  {permissions.canExecute && !isCore && (
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => {
                        setServerForUniversalTest(server);
                        setUniversalTestConnectionType('sql');
                        setUniversalTestOpen(true);
                      }}
                      data-testid="universal-test-button"
                    >
                      <TestTube2 className="h-4 w-4 mr-1" />
                      Test Universal
                    </Button>
                  )}

                  {!isCore && (permissions.canEdit || permissions.canDelete) && (
                    <div className="flex gap-2">
                      {permissions.canEdit && (
                        <>
                          <Button
                            variant="outline"
                            size="sm"
                            onClick={() => openEditDialog(server)}
                            aria-label={`Editar servidor ${formatNombreSucursal(server.name)}`}
                            data-testid="edit-server-button"
                          >
                            <Edit className="h-4 w-4" />
                          </Button>
                          <Button
                            variant="outline"
                            size="sm"
                            className="flex-1"
                            onClick={() => openConfigDialog(server)}
                            data-testid="config-server-button"
                          >
                            <Filter className="h-4 w-4 mr-1" />
                            Filtros
                          </Button>
                        </>
                      )}
                      {permissions.canDelete && (
                        <Button
                          variant="outline"
                          size="sm"
                          className="text-red-600 hover:text-red-700 hover:bg-red-50"
                          onClick={() => handleDelete(server)}
                          aria-label={`Eliminar servidor ${formatNombreSucursal(server.name)}`}
                          data-testid="delete-server-button"
                        >
                          <Trash2 className="h-4 w-4" />
                        </Button>
                      )}
                    </div>
                  )}

                  {/* Botón para configurar sucursales visibles (solo MPRO) */}
                  {permissions.canEdit && !isCore && server.system_type === 'MPRO' && (
                    <Button 
                      variant="outline" 
                      size="sm"
                      className="w-full border-blue-200 text-blue-700 hover:bg-blue-50"
                      onClick={() => openSucursalesConfig(server)}
                      data-testid="config-sucursales-button"
                    >
                      <Building2 className="h-4 w-4 mr-1" />
                      Sucursales Visibles
                    </Button>
                  )}

                  {permissions.canViewAuditLog && (
                    <Button
                      variant="ghost"
                      size="sm"
                      className="w-full text-xs text-zinc-600 hover:text-zinc-900"
                      onClick={() => openConnectionHistory(server)}
                      data-testid={`history-server-btn-${server.id}`}
                    >
                      <History className="h-3.5 w-3.5 mr-1.5" />
                      Ver historial de ejecuciones
                    </Button>
                  )}
                </div>
              </CardContent>
            </Card>
                );
              })}
            </div>
            )}
            </>
            )}
        </>
      )}
        </TabsContent>

        {/* Tab: Conexiones API */}
        <TabsContent value="api">
          <div className="flex flex-wrap items-center justify-end mb-4 gap-2">
            {permissions.canCreate && (
              <Button
                onClick={() => {
                  setEditingApi(null);
                  setApiFormErrors({});
                  setApiFormData({
                    name: '',
                    url: '',
                    api_key: '',
                    tipo: 'MPRO',
                    activo: true,
                    visible_en_operaciones: false
                  });
                  setApiOperationalUnits([]);
                  setApiAssignments([]);
                  setBusinessUnits([]);
                  setEligibleBranches([]);
                  setBusinessUnitId('');
                  setSelectedBranchId('');
                  setBusinessUnitError('');
                  setBusinessUnitEmptyReason('');
                  setSelectedApiUnitId('');
                  setSelectedApiCreateEmpresaId('');
                  setApiReplicationPolicy({
                    enabled: true,
                    cutoff_time: '',
                    timezone: ''
                  });
                  setQueryTestData({
                    tipo_uso: 'Otro',
                    nombre_consulta: '',
                    sql_query: DEFAULT_SQL_QUERY,
                    timeout: 30
                  });
                  setApiFormErrors({});
                  setApiSaveError(null);
                  setApiModalTestResult(null);
                  setQueryTestResult(null);
                  setApiDialogOpen(true);
                }}
                className="bg-zinc-900 text-zinc-50 hover:bg-zinc-800"
                data-testid="add-api-button"
              >
                <Plus className="h-4 w-4 mr-2" />
                Agregar Conexión API
              </Button>
            )}
            {permissions.canExecute && (
              <Button
                onClick={testAllApis}
                variant="outline"
                disabled={filteredApiConnections.length === 0}
                className="border-purple-200 text-purple-700 hover:bg-purple-50"
                data-testid="test-all-apis-button"
              >
                <Zap className="h-4 w-4 mr-2" />
                Probar Todas
              </Button>
            )}
          </div>

          {apiLoadError && (
            <div
              role="alert"
              className="mb-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-900"
              data-testid="api-load-error-banner"
            >
              <div className="flex items-start gap-2.5">
                <AlertCircle className="h-5 w-5 text-red-600 shrink-0 mt-0.5" />
                <div>
                  <p className="font-semibold">No se pudieron actualizar las conexiones API</p>
                  <p className="text-red-800 mt-0.5">{apiLoadError}</p>
                </div>
              </div>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => loadServers()}
                className="border-red-300 text-red-800 hover:bg-red-100 self-start sm:self-auto"
                data-testid="api-retry-load-button"
              >
                <RefreshCw className="h-4 w-4 mr-1.5" />
                Reintentar
              </Button>
            </div>
          )}

          {/* Info Box */}
          <div className="bg-blue-50 border border-blue-200 rounded-lg p-4 mb-4">
            <div className="flex items-start gap-3">
              <AlertCircle className="h-5 w-5 text-blue-600 mt-0.5 shrink-0" />
              <div>
                <h4 className="font-semibold text-blue-900">Conexiones API Locales</h4>
                <p className="text-sm text-blue-800 mt-1">
                  Estas conexiones obtienen las <strong>ventas del día en tiempo real</strong> desde servidores locales. 
                  Los datos se replican al servidor en la nube por la noche, evitando duplicación automáticamente.
                </p>
              </div>
            </div>
          </div>

          <ServidoresFilterBar
            summary={apiHealthSummary}
            filters={connectionFilters}
            onFilterChange={handleFilterChange}
            onClearFilters={handleClearFilters}
            catalogOptions={catalogFilterOptions}
            totalCount={apiConnections.length}
            filteredCount={filteredApiConnections.length}
            loadingCatalog={loadingEstructuraCatalog}
            testIdPrefix="api"
          />

          {/* Selector de vista */}
          <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
            <span className="text-sm text-zinc-500">
              {filteredApiConnections.length} de {apiConnections.length} conexiones API
            </span>
            <div className="flex items-center gap-1 bg-zinc-100 rounded-lg p-1" role="group" aria-label="Modo de vista API">
              <Button
                variant={apiViewMode === 'cards' ? 'default' : 'ghost'}
                size="sm"
                className={`h-7 px-3 ${apiViewMode === 'cards' ? 'bg-white shadow-sm' : ''}`}
                onClick={() => setApiViewMode('cards')}
              >
                <LayoutGrid className="h-4 w-4 mr-1" />
                Tarjetas
              </Button>
              <Button
                variant={apiViewMode === 'list' ? 'default' : 'ghost'}
                size="sm"
                className={`h-7 px-3 ${apiViewMode === 'list' ? 'bg-white shadow-sm' : ''}`}
                onClick={() => setApiViewMode('list')}
              >
                <List className="h-4 w-4 mr-1" />
                Lista
              </Button>
            </div>
          </div>

          {loadingApis ? (
            <div className="flex flex-col items-center justify-center h-48 gap-3" data-testid="api-loading-state">
              <Loader2 className="h-8 w-8 animate-spin text-purple-600" />
              <p className="text-sm text-zinc-500">Cargando conexiones API...</p>
            </div>
          ) : (
          <>
          {/* VISTA LISTA COMPACTA - APIs */}
          {apiViewMode === 'list' && (
            <div className="border border-zinc-200 rounded-lg overflow-hidden mb-4 bg-white">
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead className="bg-zinc-50 border-b border-zinc-200">
                    <tr>
                      <th className="px-3 py-2 text-left font-medium text-zinc-600">Estado</th>
                      <th className="px-3 py-2 text-left font-medium text-zinc-600">Nombre</th>
                      <th className="px-3 py-2 text-left font-medium text-zinc-600">Sistema</th>
                      <th className="px-3 py-2 text-left font-medium text-zinc-600">URL/Host</th>
                      <th className="px-3 py-2 text-left font-medium text-zinc-600">Asignación</th>
                      <th className="px-3 py-2 text-left font-medium text-zinc-600">Homologación</th>
                      <th className="px-3 py-2 text-left font-medium text-zinc-600">Activo</th>
                      <th className="px-3 py-2 text-right font-medium text-zinc-600">Acciones</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredApiConnections.map((apiConn) => (
                      <tr key={apiConn.id} className="border-b border-zinc-100 hover:bg-zinc-50">
                        {/* Estado */}
                        <td className="px-3 py-2">
                          {apiTestStatus[apiConn.id]?.loading ? (
                            <span className="inline-flex items-center gap-1 text-blue-600">
                              <Loader2 className="h-3 w-3 animate-spin" />
                              <span className="text-xs">Probando</span>
                            </span>
                          ) : apiTestStatus[apiConn.id]?.status === 'error' ? (
                            <span className="inline-flex items-center gap-1 text-red-600">
                              <WifiOff className="h-3 w-3" />
                              <span className="text-xs">{apiTestStatus[apiConn.id]?.historical ? 'Último: Error' : 'Error'}</span>
                            </span>
                          ) : apiTestStatus[apiConn.id]?.status === 'warning' ? (
                            <span className="inline-flex items-center gap-1 text-amber-600">
                              <AlertTriangle className="h-3 w-3" />
                              <span className="text-xs">{apiTestStatus[apiConn.id]?.historical ? 'Último: Parcial' : 'Parcial'}</span>
                            </span>
                          ) : apiTestStatus[apiConn.id]?.status === 'success' ? (
                            <span className="inline-flex items-center gap-1 text-green-600">
                              <Wifi className="h-3 w-3" />
                              <span className="text-xs">{apiTestStatus[apiConn.id]?.historical ? 'Último: OK' : 'OK'}</span>
                            </span>
                          ) : (
                            <span className="inline-flex items-center gap-1 text-zinc-400">
                              <Clock className="h-3 w-3" />
                              <span className="text-xs">Sin evidencia</span>
                            </span>
                          )}
                            {apiTestStatus[apiConn.id]?.historical && (
                              <div className="mt-1 text-xs text-zinc-500">{historicalCheckLabel(apiTestStatus[apiConn.id])}</div>
                            )}
                        </td>
                        {/* Nombre */}
                        <td className="px-3 py-2 font-medium text-zinc-800">{apiConn.name}</td>
                        {/* Sistema */}
                        <td className="px-3 py-2">
                          <Badge variant="outline" className="text-xs">{apiConn.tipo}</Badge>
                        </td>
                        {/* URL abreviada */}
                        <td className="px-3 py-2 text-zinc-600 text-xs font-mono max-w-40 truncate" title={apiConn.url}>
                          {apiConn.url ? apiConn.url.replace(/^https?:\/\//, '').substring(0, 30) + (apiConn.url.length > 30 ? '...' : '') : '-'}
                        </td>
                        {/* Asignación operativa */}
                        <td className="px-3 py-2 text-zinc-600">
                          {apiAssignmentLabel(apiConn)}
                        </td>
                        {/* Homologación */}
                        <td className="px-3 py-2">
                          {renderHomologationBadge(apiConn)}
                        </td>
                        {/* Activo */}
                        <td className="px-3 py-2">
                          {permissions.canEdit ? (
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              className={`h-7 px-2 text-xs ${apiConn.activo ? 'text-green-700 hover:bg-green-50' : 'text-zinc-500 hover:bg-zinc-100'}`}
                              onClick={() => toggleApiActive(apiConn)}
                              aria-label={apiConn.activo ? `Desactivar ${apiConn.name}` : `Activar ${apiConn.name}`}
                            >
                              <Power className="h-3 w-3 mr-1" />
                              {apiConn.activo ? 'Activa' : 'Inactiva'}
                            </Button>
                          ) : (
                            <span className={`text-xs ${apiConn.activo ? 'text-green-600' : 'text-zinc-400'}`}>
                              {apiConn.activo ? 'Activa' : 'Inactiva'}
                            </span>
                          )}
                        </td>
                        {/* Acciones */}
                        <td className="px-3 py-2">
                          <div className="flex items-center justify-end gap-1">
                            {permissions.canExecute && (
                              <Button
                                variant="ghost"
                                size="sm"
                                className="h-7 w-7 p-0"
                                onClick={() => testApiConnection(apiConn)}
                                disabled={apiTestStatus[apiConn.id]?.loading}
                                title="Probar conexión"
                                aria-label={`Probar conexión ${apiConn.name}`}
                              >
                                {apiTestStatus[apiConn.id]?.loading ? (
                                  <Loader2 className="h-3 w-3 animate-spin" />
                                ) : (
                                  <Zap className="h-3 w-3" />
                                )}
                              </Button>
                            )}
                            {permissions.canEdit && (
                              <Button
                                variant="ghost"
                                size="sm"
                                className="h-7 w-7 p-0"
                                onClick={() => openEditApi(apiConn)}
                                title="Editar conexión"
                                aria-label={`Editar conexión ${apiConn.name}`}
                              >
                                <Edit className="h-3 w-3" />
                              </Button>
                            )}
                            {permissions.canExecute && (
                              <Button
                                variant="ghost"
                                size="sm"
                                className="h-7 w-7 p-0"
                                onClick={() => {
                                  setServerForUniversalTest(apiConn);
                                  setUniversalTestConnectionType('api');
                                  setUniversalTestOpen(true);
                                }}
                                title="Test Universal"
                                aria-label={`Abrir Test Universal para ${apiConn.name}`}
                              >
                                <TestTube2 className="h-3 w-3" />
                              </Button>
                            )}
                            {permissions.canViewAuditLog && (
                              <Button
                                variant="ghost"
                                size="sm"
                                className="h-7 w-7 p-0"
                                onClick={() => openConnectionHistory(apiConn)}
                                title="Ver historial"
                                aria-label={`Ver historial de ${apiConn.name}`}
                              >
                                <History className="h-3 w-3" />
                              </Button>
                            )}
                            {permissions.canDelete && (
                              <Button
                                variant="ghost"
                                size="sm"
                                className="h-7 w-7 p-0 text-red-600 hover:text-red-700 hover:bg-red-50"
                                onClick={() => requestDeleteApiConnection(apiConn)}
                                title="Eliminar conexión"
                                aria-label={`Eliminar conexión ${apiConn.name}`}
                              >
                                <Trash2 className="h-3 w-3" />
                              </Button>
                            )}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {apiConnections.length === 0 ? (
                <div className="text-center py-8 text-zinc-500" data-testid="api-empty-state">
                  No hay conexiones API configuradas
                </div>
              ) : filteredApiConnections.length === 0 && (
                <div className="text-center py-8 text-zinc-500" data-testid="api-filtered-empty-state">
                  <p>Ninguna conexión API coincide con los filtros actuales.</p>
                  <Button type="button" variant="outline" size="sm" className="mt-2" onClick={handleClearFilters}>
                    Limpiar filtros
                  </Button>
                </div>
              )}
            </div>
          )}

          {/* VISTA TARJETAS - APIs */}
          {apiViewMode === 'cards' && (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
            {filteredApiConnections.map((apiConn) => (
              <Card key={apiConn.id} className="border border-zinc-200 shadow-sm hover:border-zinc-300 transition-colors" data-testid="api-connection-card">
                <CardHeader className="pb-3">
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-3 min-w-0">
                      <div className="relative shrink-0">
                        <div className="bg-purple-50 p-2 rounded-lg">
                          <Globe className="h-5 w-5 text-purple-600" />
                        </div>
                        {/* Indicador de estado basado en el test de conexión */}
                        {apiTestStatus[apiConn.id]?.status === 'error' ? (
                          <span className="absolute -top-1 -right-1 h-3 w-3 rounded-full bg-red-500 border-2 border-white" title="Sin Conexión" />
                        ) : apiTestStatus[apiConn.id]?.status === 'warning' ? (
                          <span className="absolute -top-1 -right-1 h-3 w-3 rounded-full bg-amber-500 border-2 border-white" title="Conexión Parcial" />
                        ) : apiTestStatus[apiConn.id]?.status === 'success' ? (
                          <span className="absolute -top-1 -right-1 h-3 w-3 rounded-full bg-green-500 border-2 border-white" title="Conectado" />
                        ) : apiConn.activo ? (
                          <span className="absolute -top-1 -right-1 h-3 w-3 rounded-full bg-zinc-400 border-2 border-white" title="Sin evidencia registrada" />
                        ) : (
                          <span className="absolute -top-1 -right-1 h-3 w-3 rounded-full bg-zinc-300 border-2 border-white" title="Inactivo" />
                        )}
                      </div>
                      <div className="min-w-0">
                        <CardTitle className="text-lg font-semibold truncate">{apiConn.name}</CardTitle>
                        <div className="flex flex-wrap items-center gap-1.5 mt-1">
                          <span className="text-xs text-zinc-500">API {apiConn.tipo}</span>
                          <Badge
                            variant="outline"
                            className={`text-[11px] ${apiConn.activo ? 'bg-green-50 text-green-700 border-green-200' : 'bg-zinc-100 text-zinc-600 border-zinc-200'}`}
                          >
                            {apiConn.activo ? 'Activa' : 'Inactiva'}
                          </Badge>
                        </div>
                      </div>
                    </div>
                    {/* Badge de status basado en el resultado del test de conexión */}
                    {apiTestStatus[apiConn.id]?.status === 'error' ? (
                      <Badge variant="outline" className="bg-red-50 text-red-700 border-red-200 shrink-0">
                        {apiTestStatus[apiConn.id]?.historical ? 'Último: Sin conexión' : 'Sin Conexión'}
                      </Badge>
                    ) : apiTestStatus[apiConn.id]?.status === 'warning' ? (
                      <Badge variant="outline" className="bg-amber-50 text-amber-700 border-amber-200 shrink-0">
                        Parcial
                      </Badge>
                    ) : apiTestStatus[apiConn.id]?.status === 'success' ? (
                      <Badge variant="outline" className="bg-green-50 text-green-700 border-green-200 shrink-0">
                        {apiTestStatus[apiConn.id]?.historical ? 'Último: Conectado' : 'Conectado'}
                      </Badge>
                    ) : apiConn.activo ? (
                      <Badge variant="outline" className="bg-zinc-50 text-zinc-600 border-zinc-200 shrink-0">
                        Sin evidencia
                      </Badge>
                    ) : (
                      <Badge variant="outline" className="bg-zinc-100 text-zinc-500 shrink-0">
                        Inactivo
                      </Badge>
                    )}
                  </div>
                    {apiTestStatus[apiConn.id]?.historical && (
                      <div className="mt-1 text-xs text-zinc-500">{historicalCheckLabel(apiTestStatus[apiConn.id])}</div>
                    )}
                </CardHeader>
                <CardContent>
                  <div className="space-y-2 text-sm">
                    <div className="flex justify-between gap-2">
                      <span className="text-zinc-600">URL:</span>
                      <span className="font-mono text-zinc-900 text-xs truncate max-w-[180px]" title={apiConn.url || ''}>{apiConn.url}</span>
                    </div>
                    <div className="flex justify-between gap-2">
                      <span className="text-zinc-600">Asignación operativa:</span>
                      <span className="text-zinc-900 text-right">
                        {apiAssignmentLabel(apiConn)}
                      </span>
                    </div>

                    {/* Salud historica desde la misma fachada canonica SQL; no ejecuta pruebas. */}
                    <div className="pt-2 border-t border-zinc-100 text-xs text-zinc-600" data-testid="api-connection-health-evidence">
                      <p>Salud registrada: <strong>{apiConn.health?.has_evidence === true ? (apiConn.health.status || 'Desconocida') : 'Sin evidencia'}</strong></p>
                      {apiConn.health?.has_evidence === true && (
                        <div className="space-y-1 mt-1">
                          <p>Última prueba: {apiConn.health.last_test_utc || apiConn.health.last_check || 'Sin registro'}</p>
                          <p>Latencia: {apiConn.health.latency_ms == null ? 'Sin registro' : String(apiConn.health.latency_ms) + ' ms'}</p>
                          {apiConn.health.last_success_utc && <p>Último éxito: {apiConn.health.last_success_utc}</p>}
                          {apiConn.health.last_error_utc && <p className="text-red-700">Último error: {apiConn.health.last_error_utc}</p>}
                          <p>Último sync: {apiConn.health.last_sync_utc || 'Sin registro'}</p>
                          <p>Último sync exitoso: {apiConn.health.last_successful_sync_utc || 'Sin registro'}</p>
                          {apiConn.health.last_error_code && <p className="text-red-700">Código error: {String(apiConn.health.last_error_code)}</p>}
                          {apiConn.health.last_error_message && (
                            <p className="text-red-700 break-words">Detalle: {redactSecretPatterns(apiConn.health.last_error_message)}</p>
                          )}
                        </div>
                      )}
                      <p className="text-zinc-400">Evidencia histórica; no es prueba en vivo.</p>
                    </div>
                    <div className="pt-2 border-t border-zinc-100">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs text-zinc-500">Homologación:</span>
                        {renderHomologationBadge(apiConn)}
                      </div>
                      {apiConn.homologation?.profile_code && (
                        <p className="text-xs text-zinc-400 mt-1">
                          Perfil: {apiConn.homologation.profile_code}
                        </p>
                      )}
                    </div>

                    <div className="pt-2 border-t border-zinc-100">
                      <div className="flex items-center justify-between">
                        <span className="text-xs text-zinc-500">Solo Ventas del Día:</span>
                        <Badge variant="outline" className="text-xs bg-blue-50 text-blue-700 border-blue-200">
                          {apiConn.solo_ventas_dia ? 'Sí' : 'No'}
                        </Badge>
                      </div>
                    </div>

                    {/* Toggle Activar / Desactivar */}
                    <div className="pt-2 border-t border-zinc-100">
                      <div className="flex items-center justify-between">
                        <span className="text-xs text-zinc-500">Conexión activa:</span>
                        <button
                          type="button"
                          role="switch"
                          aria-checked={Boolean(apiConn.activo)}
                          aria-label={`Activar o desactivar conexión API ${apiConn.name}`}
                          disabled={!permissions.canEdit}
                          onClick={() => toggleApiActive(apiConn)}
                          data-testid={`toggle-active-api-${apiConn.id}`}
                          className={`relative inline-flex h-5 w-9 items-center rounded-full transition-colors ${
                            apiConn.activo ? 'bg-green-500' : 'bg-zinc-300'
                          } ${!permissions.canEdit ? 'opacity-50 cursor-not-allowed' : ''}`}
                          title={permissions.canEdit ? (apiConn.activo ? 'Desactivar conexión API' : 'Activar conexión API') : 'Requiere permiso SERVIDORES_EDITAR'}
                        >
                          <span
                            className={`inline-block h-4 w-4 transform rounded-full bg-white shadow transition-transform ${
                              apiConn.activo ? 'translate-x-4' : 'translate-x-0.5'
                            }`}
                          />
                        </button>
                      </div>
                    </div>

                    {/* Toggle Visible en Operaciones */}
                    <div className="pt-2 border-t border-zinc-100">
                      <div className="flex items-center justify-between">
                        <span className="text-xs text-zinc-500">Visible en Operaciones:</span>
                        <button
                          type="button"
                          role="switch"
                          aria-checked={Boolean(apiConn.visible_en_operaciones)}
                          aria-label={`Mostrar u ocultar en Operaciones ${apiConn.name}`}
                          disabled={!permissions.canEdit}
                          data-testid={`toggle-visible-api-${apiConn.id}`}
                          onClick={async () => {
                            if (!permissions.canEdit) {
                              toast.error('No tienes permiso para cambiar visibilidad en operaciones.');
                              return;
                            }
                            // CORRECCIÓN P0-CHAPUR: Persistir visible_en_operaciones en EDARSAHUB SQL
                            const newValue = !apiConn.visible_en_operaciones;
                            if (newValue && !isOperationallyEligible(apiConn)) {
                              toast.error('Para habilitar operaciones se requiere Unidad de Negocio y homologación certificada');
                              return;
                            }
                            try {
                              await api.put(`/api-connections/${apiConn.id}`, {
                                visible_en_operaciones: newValue
                              });
                              // Actualizar estado local DESPUÉS de éxito del backend
                              setApiConnections(prev => prev.map(a => 
                                a.id === apiConn.id 
                                  ? {...a, visible_en_operaciones: newValue} 
                                  : a
                              ));
                              toast.success(newValue ? 'Visible en operaciones' : 'Oculto en operaciones');
                            } catch (error) {
                              logger.error('Error actualizando visible_en_operaciones:', formatSafeLogSummary(error));
                              toast.error(formatSafeConnectionError(error, 'Error al guardar cambio de visibilidad.'));
                            }
                          }}
                          className={`relative inline-flex h-5 w-9 items-center rounded-full transition-colors ${
                            apiConn.visible_en_operaciones ? 'bg-green-500' : 'bg-zinc-300'
                          } ${!permissions.canEdit ? 'opacity-50 cursor-not-allowed' : ''}`}
                          title={
                            !permissions.canEdit
                              ? 'Requiere permiso SERVIDORES_EDITAR'
                              : apiConn.visible_en_operaciones
                                ? 'Visible en dashboards'
                                : 'Oculto en dashboards'
                          }
                        >
                          <span
                            className={`inline-block h-4 w-4 transform rounded-full bg-white shadow transition-transform ${
                              apiConn.visible_en_operaciones ? 'translate-x-4' : 'translate-x-0.5'
                            }`}
                          />
                        </button>
                      </div>
                      <p className="text-xs text-zinc-400 mt-1">
                        {apiConn.visible_en_operaciones 
                          ? 'Aparece en reportes, compras, comercial, etc.' 
                          : 'Solo visible aquí para administración'}
                      </p>
                    </div>
                  </div>

                  {/* Estado del test de conexión */}
                  {apiTestStatus[apiConn.id] && (apiTestStatus[apiConn.id].loading || apiTestStatus[apiConn.id].message) && (
                    <div className={`mt-3 p-2 rounded-lg text-xs ${
                      apiTestStatus[apiConn.id].status === 'success' ? 'bg-green-50 text-green-800 border border-green-200' :
                      apiTestStatus[apiConn.id].status === 'warning' ? 'bg-amber-50 text-amber-800 border border-amber-200' :
                      apiTestStatus[apiConn.id].status === 'error' ? 'bg-red-50 text-red-800 border border-red-200' :
                      'bg-zinc-50 text-zinc-600 border border-zinc-200'
                    }`}>
                      {apiTestStatus[apiConn.id].loading ? (
                        <div className="flex items-center gap-2">
                          <Loader2 className="h-3 w-3 animate-spin" />
                          <span>Probando conexión...</span>
                        </div>
                      ) : (
                        <span>{apiTestStatus[apiConn.id].message}</span>
                      )}
                    </div>
                  )}

                  {/* Botones de acciones */}
                  <div className="flex flex-col gap-2 mt-4">
                    {/* Botón Probar Conexión */}
                    {permissions.canExecute && (
                      <Button
                        variant="outline"
                        size="sm"
                        className={`w-full ${
                          apiTestStatus[apiConn.id]?.status === 'success' ? 'border-green-300 text-green-700 hover:bg-green-50' :
                          apiTestStatus[apiConn.id]?.status === 'warning' ? 'border-amber-300 text-amber-700 hover:bg-amber-50' :
                          apiTestStatus[apiConn.id]?.status === 'error' ? 'border-red-300 text-red-700 hover:bg-red-50' :
                          ''
                        }`}
                        onClick={() => testApiConnection(apiConn)}
                        disabled={apiTestStatus[apiConn.id]?.loading}
                        data-testid={`test-api-btn-${apiConn.id}`}
                      >
                        {apiTestStatus[apiConn.id]?.loading ? (
                          <Loader2 className="h-4 w-4 mr-1 animate-spin" />
                        ) : (
                          <Zap className="h-4 w-4 mr-1" />
                        )}
                        Probar Conexión
                      </Button>
                    )}

                    {/* Botón: Editar Consultas SQL */}
                    {permissions.canEdit && (
                      <Button 
                        variant="outline"
                        size="sm"
                        className="w-full"
                        onClick={() => {
                          // Crear un pseudo-servidor para el wizard de consultas
                          setSelectedServer({
                            id: apiConn.id,
                            name: apiConn.name,
                            system_type: apiConn.tipo,
                            tipo_conexion: 'API_LOCAL',
                            url: apiConn.url,
                            queries_configured: true,
                            is_api_connection: true
                          });
                          setQueryWizardOpen(true);
                        }}
                      >
                        <Code className="h-4 w-4 mr-1" />
                        Editar Consultas SQL
                      </Button>
                    )}

                    {/* FASE API-UQT1: Botón Test Universal para Conexiones API */}
                    {permissions.canExecute && (
                      <Button 
                        variant="outline"
                        size="sm"
                        className="w-full border-purple-200 text-purple-700 hover:bg-purple-50"
                        onClick={() => {
                          setServerForUniversalTest({
                            id: apiConn.id,
                            name: apiConn.name,
                            system_type: apiConn.tipo
                          });
                          setUniversalTestConnectionType('api');
                          setUniversalTestOpen(true);
                        }}
                        data-testid="api-universal-test-button"
                      >
                        <TestTube2 className="h-4 w-4 mr-1" />
                        Test Universal
                      </Button>
                    )}

                    {(permissions.canEdit || permissions.canDelete) && (
                      <div className="flex gap-2">
                        {permissions.canEdit && (
                          <>
                            <Button
                              variant="outline"
                              size="sm"
                              onClick={() => openEditApi(apiConn)}
                              aria-label={`Editar conexión API ${apiConn.name}`}
                              data-testid={`edit-api-btn-${apiConn.id}`}
                            >
                              <Edit className="h-4 w-4" />
                            </Button>
                            <Button
                              variant="outline"
                              size="sm"
                              className="flex-1"
                              onClick={() => {
                                // Crear un pseudo-servidor para el diálogo de filtros
                                const pseudoServer = {
                                  id: apiConn.id,
                                  name: apiConn.name,
                                  system_type: apiConn.tipo,
                                  tipo_conexion: 'API_LOCAL',
                                  url: apiConn.url,
                                  is_api_connection: true,
                                  // Copiar filtros existentes si los hay
                                  tipos_movimiento: apiConn.config?.tipos_movimiento || [],
                                  categorias: apiConn.config?.categorias || [],
                                  departamentos: apiConn.config?.departamentos || []
                                };
                                setSelectedServer(pseudoServer);
                                setConfigDialogOpen(true);
                              }}
                            >
                              <Filter className="h-4 w-4 mr-1" />
                              Filtros
                            </Button>
                          </>
                        )}
                        {permissions.canDelete && (
                          <Button
                            variant="outline"
                            size="sm"
                            className="text-red-600 hover:text-red-700 hover:bg-red-50"
                            onClick={() => requestDeleteApiConnection(apiConn)}
                            aria-label={`Eliminar conexión API ${apiConn.name}`}
                            data-testid={`delete-api-btn-${apiConn.id}`}
                          >
                            <Trash2 className="h-4 w-4" />
                          </Button>
                        )}
                      </div>
                    )}

                    {permissions.canViewAuditLog && (
                      <Button
                        variant="ghost"
                        size="sm"
                        className="w-full text-xs text-zinc-600 hover:text-zinc-900"
                        onClick={() => openConnectionHistory(apiConn)}
                      >
                        <History className="h-3.5 w-3.5 mr-1.5" />
                        Ver historial de ejecuciones
                      </Button>
                    )}
                  </div>
                </CardContent>
              </Card>
            ))}
          </div>
          )}

          {apiConnections.length === 0 && apiViewMode === 'cards' && (
            <div className="text-center py-12 text-zinc-500 border border-dashed border-zinc-200 rounded-lg bg-white" data-testid="api-empty-state">
              <Globe className="h-12 w-12 mx-auto mb-4 opacity-50" />
              <p className="font-medium text-zinc-700">No hay conexiones API configuradas</p>
              <p className="text-sm mt-1">Agrega una conexión para obtener datos en tiempo real</p>
            </div>
          )}

          {apiConnections.length > 0 && filteredApiConnections.length === 0 && apiViewMode === 'cards' && (
            <div className="text-center py-12 text-zinc-500 border border-dashed border-zinc-200 rounded-lg bg-white" data-testid="api-filtered-empty-state">
              <p className="font-medium text-zinc-700">No hay conexiones API que coincidan con los filtros actuales</p>
              <Button type="button" variant="outline" size="sm" className="mt-3" onClick={handleClearFilters}>
                Limpiar filtros
              </Button>
            </div>
          )}
          </>
          )}
        </TabsContent>

        {/* Tab: API Factory H8 - solo lectura */}
        <TabsContent value="api-factory">
          <div className="space-y-6" data-testid="api-factory-readonly">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-lg font-semibold text-zinc-800">API Factory</h3>
                <p className="text-sm text-zinc-500">
                  Catálogo administrativo de APIs, versiones y consumidores. Solo lectura.
                </p>
              </div>
              <Badge variant="outline" className="bg-blue-50 text-blue-700 border-blue-200">
                H8 · READ ONLY
              </Badge>
            </div>

            {apiFactoryError && (
              <div
                role="alert"
                className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-900"
              >
                <div className="flex items-start gap-2">
                  <AlertCircle className="h-5 w-5 text-red-600 shrink-0 mt-0.5" />
                  <span>{apiFactoryError}</span>
                </div>
                <Button type="button" variant="outline" size="sm" onClick={loadApiFactory}>
                  <RefreshCw className="h-4 w-4 mr-1.5" />
                  Reintentar
                </Button>
              </div>
            )}

            {loadingApiFactory ? (
              <div className="flex items-center justify-center py-12">
                <Loader2 className="h-8 w-8 animate-spin text-zinc-500" />
              </div>
            ) : (
              <>
                <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
                  {[
                    ['APIs', apiFactoryOverview.apis],
                    ['Versiones', apiFactoryOverview.versions],
                    ['Consumidores', apiFactoryOverview.consumers],
                    ['Permisos', apiFactoryOverview.grants]
                  ].map(([label, value]) => (
                    <Card key={label}>
                      <CardContent className="pt-5">
                        <p className="text-xs uppercase tracking-wide text-zinc-500">{label}</p>
                        <p className="text-2xl font-bold text-zinc-900 mt-1">{value || 0}</p>
                      </CardContent>
                    </Card>
                  ))}
                </div>

                <Card>
                  <CardHeader>
                    <CardTitle className="text-base">APIs registradas</CardTitle>
                  </CardHeader>
                  <CardContent>
                    {apiFactoryApis.length === 0 ? (
                      <div className="text-sm text-zinc-500 py-4">
                        No hay APIs registradas todavía.
                      </div>
                    ) : (
                      <div className="space-y-2">
                        {apiFactoryApis.map((item) => (
                          <div key={item.api_id} className="flex items-center justify-between rounded-lg border border-zinc-200 p-3">
                            <div>
                              <p className="font-medium text-zinc-900">{item.name || item.api_code}</p>
                              <p className="text-xs text-zinc-500">{item.api_code} · {item.auth_mode}</p>
                            </div>
                            <div className="flex items-center gap-2">
                              <Badge variant="outline">{item.status}</Badge>
                              <span className="text-xs text-zinc-500">{item.version_count || 0} versiones</span>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </CardContent>
                </Card>

                <Card>
                  <CardHeader>
                    <CardTitle className="text-base">Consumidores</CardTitle>
                  </CardHeader>
                  <CardContent>
                    {apiFactoryConsumers.length === 0 ? (
                      <div className="text-sm text-zinc-500 py-4">
                        No hay consumidores registrados todavía.
                      </div>
                    ) : (
                      <div className="space-y-2">
                        {apiFactoryConsumers.map((item) => (
                          <div key={item.consumer_id} className="flex items-center justify-between rounded-lg border border-zinc-200 p-3">
                            <div>
                              <p className="font-medium text-zinc-900">{item.name || item.consumer_code}</p>
                              <p className="text-xs text-zinc-500">{item.consumer_code}</p>
                            </div>
                            <div className="flex items-center gap-2">
                              <Badge variant="outline">{item.status}</Badge>
                              <span className="text-xs text-zinc-500">{item.grant_count || 0} permisos</span>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </CardContent>
                </Card>
              </>
            )}
          </div>
        </TabsContent>

        {/* Tab: Vtiger CRM */}
        <TabsContent value="vtiger">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
            <div>
              <h3 className="text-lg font-semibold text-zinc-800">Conexiones Vtiger CRM</h3>
              <p className="text-sm text-zinc-500">Integración bidireccional con Vtiger CRM</p>
            </div>
            {permissions.canCreate && (
              <Button onClick={openNewVtiger} className="bg-purple-600 hover:bg-purple-700" data-testid="add-vtiger-button">
                <Plus className="h-4 w-4 mr-2" />
                Nueva Conexión
              </Button>
            )}
          </div>

          {vtigerLoadError && (
            <div
              role="alert"
              className="mb-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-900"
            >
              <div className="flex items-start gap-2">
                <AlertCircle className="h-5 w-5 text-red-600 shrink-0 mt-0.5" />
                <span>{vtigerLoadError}</span>
              </div>
              <Button type="button" variant="outline" size="sm" onClick={loadVtigerConnections}>
                <RefreshCw className="h-4 w-4 mr-1.5" />
                Reintentar
              </Button>
            </div>
          )}

          {loadingVtiger ? (
            <div className="flex items-center justify-center py-12">
              <Loader2 className="h-8 w-8 animate-spin text-purple-600" />
            </div>
          ) : vtigerConnections.length === 0 ? (
            <div className="text-center py-12 text-zinc-500 border border-dashed border-zinc-200 rounded-lg bg-white">
              <Link2 className="h-12 w-12 mx-auto mb-4 opacity-50" />
              <p>No hay conexiones Vtiger configuradas</p>
              <p className="text-sm mt-1">Conecta tu CRM para sincronizar Leads, Contactos y Oportunidades</p>
            </div>
          ) : (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {vtigerConnections.map((conn) => (
                <Card key={conn.id} className="border-purple-100 hover:border-purple-300 transition-colors">
                  <CardHeader className="pb-2">
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-2">
                        <div className="relative">
                          <Link2 className="h-5 w-5 text-purple-600" />
                          {vtigerTestStatus[conn.id]?.status === 'success' && (
                            <span className="absolute -top-1 -right-1 h-2 w-2 rounded-full bg-green-500" />
                          )}
                          {vtigerTestStatus[conn.id]?.status === 'error' && (
                            <span className="absolute -top-1 -right-1 h-2 w-2 rounded-full bg-red-500" />
                          )}
                        </div>
                        <CardTitle className="text-base">{conn.name}</CardTitle>
                      </div>
                      <div className="flex gap-1">
                        {conn.source !== 'environment' && (
                          <>
                            {permissions.canEdit && (
                              <Button
                                variant="ghost"
                                size="sm"
                                onClick={() => openEditVtiger(conn)}
                                className="h-7 w-7 p-0"
                                aria-label={`Editar conexión Vtiger ${conn.name}`}
                              >
                                <Edit className="h-3.5 w-3.5" />
                              </Button>
                            )}
                            {permissions.canDelete && (
                              <Button
                                variant="ghost"
                                size="sm"
                                onClick={() => deleteVtigerConnection(conn)}
                                className="h-7 w-7 p-0 text-red-600 hover:text-red-700"
                                aria-label={`Eliminar conexión Vtiger ${conn.name}`}
                              >
                                <Trash2 className="h-3.5 w-3.5" />
                              </Button>
                            )}
                          </>
                        )}
                      </div>
                    </div>
                  </CardHeader>
                  <CardContent className="pt-0 space-y-3">
                    <div className="text-xs text-zinc-500 space-y-1">
                      <div className="flex items-center gap-1">
                        <Globe className="h-3 w-3" />
                        <span className="truncate">{conn.base_url}</span>
                      </div>
                      <div className="flex items-center gap-1">
                        <Mail className="h-3 w-3" />
                        <span>{conn.username}</span>
                      </div>
                    </div>

                    <div className="flex flex-wrap gap-1">
                      {conn.sync_modules?.map((mod) => (
                        <Badge key={mod} variant="secondary" className="text-xs bg-purple-50 text-purple-700">
                          {mod}
                        </Badge>
                      ))}
                    </div>

                    <div className="flex items-center justify-between pt-2 border-t">
                      <div className="flex items-center gap-2">
                        <Badge variant={conn.active ? 'default' : 'secondary'} className={conn.active ? 'bg-green-100 text-green-700' : ''}>
                          {conn.active ? 'Activo' : 'Inactivo'}
                        </Badge>
                        {conn.source === 'environment' && (
                          <Badge variant="outline" className="text-xs">ENV</Badge>
                        )}
                      </div>

                      {permissions.canExecute && (
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() => testVtigerConnection(conn.id)}
                          disabled={vtigerTestStatus[conn.id]?.loading}
                          className="h-7 px-2 text-xs"
                        >
                          {vtigerTestStatus[conn.id]?.loading ? (
                            <>
                              <Loader2 className="h-3 w-3 mr-1 animate-spin" />
                              Probando...
                            </>
                          ) : vtigerTestStatus[conn.id]?.status === 'success' ? (
                            <>
                              <CheckCircle2 className="h-3 w-3 mr-1 text-green-600" />
                              Online
                            </>
                          ) : vtigerTestStatus[conn.id]?.status === 'error' ? (
                            <>
                              <AlertCircle className="h-3 w-3 mr-1 text-red-600" />
                              Reintentar
                            </>
                          ) : (
                            <>
                              <Wifi className="h-3 w-3 mr-1" />
                              Probar
                            </>
                          )}
                        </Button>
                      )}
                    </div>

                    {vtigerTestStatus[conn.id]?.user && (
                      <div className="text-xs bg-green-50 p-2 rounded text-green-700">
                        <p>Usuario: {vtigerTestStatus[conn.id].user.username}</p>
                        <p>Vtiger v{vtigerTestStatus[conn.id].user.vtigerVersion}</p>
                      </div>
                    )}
                    {vtigerTestStatus[conn.id]?.status === 'error' && vtigerTestStatus[conn.id]?.message && (
                      <div className="text-xs bg-red-50 p-2 rounded text-red-700" role="alert">
                        {vtigerTestStatus[conn.id].message}
                      </div>
                    )}
                  </CardContent>
                </Card>
              ))}
            </div>
          )}
        </TabsContent>

        {/* Tab: Bitácora Admin CORE */}
        <TabsContent value="remote-access"><RdpImportPreview /></TabsContent>
        <TabsContent value="bitacora">
          <div className="flex flex-wrap items-center justify-between gap-3 mb-4" data-testid="bitacora-core-panel">
            <div className="flex items-start gap-3">
              <div className="bg-amber-50 p-2 rounded-lg shrink-0">
                <ScrollText className="h-5 w-5 text-amber-600" />
              </div>
              <div>
                <h3 className="text-lg font-semibold text-zinc-800" style={{ fontFamily: 'Manrope, sans-serif' }}>
                  Historial de Ejecuciones y Bitácora
                </h3>
                <p className="text-sm text-zinc-500">
                  Registro de pruebas y acciones sobre conexiones del HUB (auditoría EDARSAHUB SQL).
                </p>
              </div>
            </div>
            <Button
              onClick={() => loadCoreAuditLog()}
              variant="outline"
              size="sm"
              disabled={loadingCoreAudit}
              className="border-amber-200 text-amber-700 hover:bg-amber-50"
              data-testid="bitacora-refresh-button"
            >
              {loadingCoreAudit ? (
                <Loader2 className="h-4 w-4 mr-2 animate-spin" />
              ) : (
                <RefreshCw className="h-4 w-4 mr-2" />
              )}
              Actualizar
            </Button>
          </div>

          {/* Filtros de Bitácora */}
          <div className="flex flex-wrap items-center gap-2 mb-4 rounded-lg border border-zinc-200 bg-zinc-50/70 p-3">
            <Input
              type="search"
              value={coreAuditFilter.search}
              onChange={(e) => setCoreAuditFilter((prev) => ({ ...prev, search: e.target.value }))}
              placeholder="Buscar por conexión, acción o usuario..."
              aria-label="Buscar en bitácora de ejecuciones"
              className="bg-white h-9 text-sm max-w-xs"
              data-testid="bitacora-search-input"
            />
            <Select
              value={coreAuditFilter.status}
              onValueChange={(value) => setCoreAuditFilter((prev) => ({ ...prev, status: value }))}
            >
              <SelectTrigger className="bg-white h-9 text-sm w-44" aria-label="Filtrar bitácora por resultado">
                <SelectValue placeholder="Todos los estados" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">Todos los resultados</SelectItem>
                <SelectItem value="success">Exitosos</SelectItem>
                <SelectItem value="error">Con error</SelectItem>
              </SelectContent>
            </Select>
            {coreAuditFilter.serverId && (
              <Badge variant="outline" className="bg-amber-50 text-amber-800 border-amber-200 flex items-center gap-1.5 py-1">
                <span>Conexión: {coreAuditFilter.serverName || coreAuditFilter.serverId}</span>
                <button
                  type="button"
                  aria-label="Quitar filtro de conexión en bitácora"
                  onClick={() => {
                    setCoreAuditFilter((prev) => ({ ...prev, serverId: '', serverName: '' }));
                    loadCoreAuditLog('');
                  }}
                  className="hover:text-amber-950"
                >
                  <X className="h-3 w-3" />
                </button>
              </Badge>
            )}
          </div>

          {coreAuditError ? (
            <div
              role="alert"
              className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900"
              data-testid="bitacora-error-banner"
            >
              <div className="flex items-start gap-2.5">
                <AlertCircle className="h-5 w-5 text-amber-700 shrink-0 mt-0.5" />
                <div>
                  <p className="font-semibold">No se pudo consultar el historial de ejecuciones</p>
                  <p className="mt-0.5">{coreAuditError}</p>
                </div>
              </div>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => loadCoreAuditLog()}
                className="self-start sm:self-auto"
                data-testid="bitacora-retry-button"
              >
                <RefreshCw className="h-4 w-4 mr-1.5" />
                Reintentar
              </Button>
            </div>
          ) : loadingCoreAudit ? (
            <div className="flex flex-col items-center justify-center h-48 gap-2" data-testid="bitacora-loading">
              <div className="animate-spin rounded-full h-10 w-10 border-b-2 border-amber-500"></div>
              <p className="text-xs text-zinc-500">Cargando historial de ejecuciones...</p>
            </div>
          ) : filteredCoreAuditLog.length === 0 ? (
            <div className="text-center py-12 text-zinc-500 border border-dashed border-zinc-200 rounded-lg bg-white" data-testid="bitacora-empty">
              <History className="h-10 w-10 mx-auto mb-3 text-zinc-300" />
              {coreAuditLog.length === 0
                ? 'Sin registros de auditoría todavía.'
                : 'Ningún registro coincide con los filtros de la bitácora.'}
            </div>
          ) : (
            <div className="border border-zinc-200 rounded-lg overflow-hidden bg-white">
              <div className="overflow-x-auto">
                <table className="w-full text-sm" data-testid="bitacora-table">
                  <thead className="bg-zinc-50 border-b border-zinc-200">
                    <tr>
                      <th className="px-3 py-2 text-left font-medium text-zinc-600">Fecha</th>
                      <th className="px-3 py-2 text-left font-medium text-zinc-600">Conexión</th>
                      <th className="px-3 py-2 text-left font-medium text-zinc-600">Acción</th>
                      <th className="px-3 py-2 text-left font-medium text-zinc-600">Usuario</th>
                      <th className="px-3 py-2 text-left font-medium text-zinc-600">Estado</th>
                      <th className="px-3 py-2 text-left font-medium text-zinc-600">Origen</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredCoreAuditLog.map((row) => (
                      <tr key={row.log_id} className="border-b border-zinc-100 hover:bg-zinc-50" data-testid="bitacora-row">
                        <td className="px-3 py-2 text-zinc-700 text-xs whitespace-nowrap font-mono">
                          {row.fecha ? new Date(row.fecha).toLocaleString('es-MX', { dateStyle: 'short', timeStyle: 'short' }) : '—'}
                        </td>
                        <td className="px-3 py-2 font-medium text-zinc-800">{row.servidor_nombre || '—'}</td>
                        <td className="px-3 py-2">
                          <Badge variant="outline" className="text-xs font-mono">{row.accion || '—'}</Badge>
                        </td>
                        <td className="px-3 py-2 text-zinc-600">
                          <span className="inline-flex items-center gap-1">
                            <User className="h-3 w-3 text-zinc-400" />
                            {row.usuario || 'Sistema'}
                          </span>
                        </td>
                        <td className="px-3 py-2">
                          {row.estado ? (
                            <Badge
                              variant="outline"
                              className={`text-xs ${row.estado === 'SUCCESS' ? 'bg-green-50 text-green-700 border-green-200' : 'bg-red-50 text-red-700 border-red-200'}`}
                            >
                              {row.estado === 'SUCCESS' ? 'Exitoso' : row.estado}
                            </Badge>
                          ) : (
                            <span className="text-zinc-400 text-xs">—</span>
                          )}
                        </td>
                        <td className="px-3 py-2 text-zinc-500 text-xs font-mono">{row.ip_origen || '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="bg-zinc-50 px-3 py-2 text-xs text-zinc-500 border-t border-zinc-200">
                Mostrando {filteredCoreAuditLog.length} de {coreAuditLog.length} registros (más recientes primero)
              </div>
            </div>
          )}
        </TabsContent>
      </Tabs>

      {/* Dialog para agregar/editar Conexión API */}
      <Dialog open={apiDialogOpen} onOpenChange={(open) => { if (!open) resetApiModalPosition(); else setApiDialogOpen(true); }}>
        <DialogContent 
          draggable={true}
          hideCloseButton={true}
          overlayClassName="bg-black/50"
          className={`max-w-lg flex flex-col transition-all duration-200 ${
            apiModalMinimized 
              ? 'max-h-16 overflow-hidden' 
              : 'max-h-[85vh]'
          }`}
          style={{
            transform: `translate(calc(-50% + ${apiModalPosition.x}px), calc(-50% + ${apiModalPosition.y}px))`,
            transition: isDragging ? 'none' : 'transform 0.15s ease-out',
            boxShadow: '0 25px 50px -12px rgba(0, 0, 0, 0.25)'
          }}
        >
          {/* Header arrastrable con controles de ventana */}
          <div 
            className="flex items-center justify-between border-b border-zinc-200 pb-3 cursor-move select-none bg-zinc-50 -mx-6 -mt-6 px-6 pt-4 rounded-t-lg"
            onMouseDown={(e) => handleDragStart(e, setApiModalPosition)}
          >
            <div className="flex items-center gap-2">
              <Move className="h-4 w-4 text-zinc-400" />
              <Globe className="h-5 w-5 text-zinc-700" />
              <span className="font-semibold text-zinc-800">
                {editingApi ? 'Editar Conexión API' : 'Nueva Conexión API'}
              </span>
            </div>

            {/* Controles de ventana */}
            <div className="flex items-center gap-1">
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-7 w-7 p-0 hover:bg-zinc-200"
                onClick={centerApiModal}
                title="Centrar ventana"
              >
                <Maximize2 className="h-4 w-4" />
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-7 w-7 p-0 hover:bg-zinc-200"
                onClick={() => setApiModalMinimized(!apiModalMinimized)}
                title={apiModalMinimized ? "Restaurar" : "Minimizar"}
              >
                <Minus className="h-4 w-4" />
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-7 w-7 p-0 hover:bg-red-100 hover:text-red-600"
                onClick={resetApiModalPosition}
                title="Cerrar"
              >
                <X className="h-4 w-4" />
              </Button>
            </div>
          </div>

          {/* Contenido (oculto cuando minimizado) */}
          {!apiModalMinimized && (
            <>
              <DialogHeader className="pt-3">
                <DialogDescription>
                  Configura la conexión a una API local para obtener ventas en tiempo real
                </DialogDescription>
              </DialogHeader>

              {/* Cuerpo con scroll */}
              <div className="flex-1 overflow-y-auto pr-2 space-y-4 min-h-0 max-h-[60vh]">
                <div className="space-y-2">
                  <Label htmlFor="api_name">Nombre</Label>
                  <Input
                    id="api_name"
                    value={apiFormData.name}
                    onChange={(e) => {
                      setApiFormData((prev) => ({ ...prev, name: e.target.value }));
                      if (apiFormErrors.name) setApiFormErrors((prev) => ({ ...prev, name: undefined }));
                    }}
                    placeholder="130° QRO LOCAL"
                    aria-invalid={Boolean(apiFormErrors.name)}
                    data-testid="api-name-input"
                  />
                  {apiFormErrors.name && (
                    <p className="text-xs text-red-600" role="alert">{apiFormErrors.name}</p>
                  )}
                </div>

            <div className="space-y-2">
              <Label htmlFor="api_url">URL del Endpoint</Label>
              <Input
                id="api_url"
                value={apiFormData.url}
                onChange={(e) => {
                  setApiFormData((prev) => ({ ...prev, url: e.target.value }));
                  if (apiFormErrors.url) setApiFormErrors((prev) => ({ ...prev, url: undefined }));
                }}
                placeholder="https://servidor-local/query"
                aria-invalid={Boolean(apiFormErrors.url)}
                data-testid="api-url-input"
              />
              {apiFormErrors.url && (
                <p className="text-xs text-red-600" role="alert">{apiFormErrors.url}</p>
              )}
            </div>

            <div className="space-y-2">
              <Label htmlFor="api_key">API Key</Label>
              <Input
                id="api_key"
                type="password"
                value={apiFormData.api_key}
                onChange={(e) => setApiFormData((prev) => ({ ...prev, api_key: e.target.value }))}
                placeholder={editingApi ? '(sin cambios)' : 'Ingrese API Key'}
                autoComplete="new-password"
              />
              <p className="text-xs text-zinc-500">
                Se almacena cifrada. No se muestra el valor actual por seguridad.
              </p>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              <div className="space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <Label htmlFor="api_tipo">Tipo de Sistema</Label>
                  {permisosSistemas.mostrar_nuevo && (
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      className="h-6 px-2 text-xs text-blue-600 hover:text-blue-700"
                      onClick={() => openNuevoSistemaModal('api')}
                      data-testid="api-add-system-type-btn"
                    >
                      <Plus className="h-3 w-3 mr-1" />
                      Nuevo
                    </Button>
                  )}
                </div>
                <Select 
                  value={apiFormData.tipo} 
                  onValueChange={handleTipoSistemaApiChange}
                  disabled={loadingTiposSistema && tiposSistema.length === 0}
                >
                  <SelectTrigger data-testid="api-system-type-select">
                    <SelectValue placeholder={loadingTiposSistema && tiposSistema.length === 0 ? "Cargando..." : "Seleccionar tipo"} />
                  </SelectTrigger>
                  <SelectContent>
                    {mergeSystemTypeOptions(tiposSistema, [], apiFormData.tipo).map((tipo) => (
                      <SelectItem key={tipo.Codigo} value={tipo.Codigo}>
                        {tipo.Descripcion}
                      </SelectItem>
                    ))}
                    {permisosSistemas.mostrar_nuevo && (
                      <SelectItem value="__NUEVO__" className="text-blue-600 font-medium border-t mt-1 pt-1">
                        + Nuevo tipo de sistema
                      </SelectItem>
                    )}
                  </SelectContent>
                </Select>
                {apiFormErrors.tipo && (
                  <p className="text-xs text-red-600" role="alert">{apiFormErrors.tipo}</p>
                )}
                {tiposSistemaError && (
                  <div className="flex items-center justify-between gap-2 text-xs text-amber-700">
                    <span>{tiposSistemaError}</span>
                    <Button type="button" variant="link" size="sm" className="h-auto p-0 text-xs" onClick={loadTiposSistema}>
                      Reintentar
                    </Button>
                  </div>
                )}
              </div>

            </div>

            <div className="flex items-center justify-between rounded-md border border-zinc-200 px-3 py-2">
              <div>
                <Label htmlFor="api-active-switch" className="text-sm font-medium">Conexión API activa</Label>
                <p className="text-xs text-zinc-500">Permite habilitar o pausar esta conexión sin eliminar su configuración</p>
              </div>
              <Switch
                id="api-active-switch"
                checked={apiFormData.activo !== false}
                onCheckedChange={(checked) => setApiFormData((prev) => ({ ...prev, activo: checked }))}
                data-testid="api-active-switch"
              />
            </div>

            <div className="flex items-center justify-between rounded-md border border-zinc-200 px-3 py-2">
              <div>
                <div className="flex items-center gap-2">
                  <Label htmlFor="api-visible-operaciones-switch" className="text-sm font-medium">Visible en Operaciones:</Label>
                  <Badge
                    variant="outline"
                    className={apiFormData.visible_en_operaciones ? 'bg-green-50 text-green-700 border-green-200' : 'bg-zinc-50 text-zinc-600 border-zinc-200'}
                    data-testid="api-visible-operaciones-value"
                  >
                    {apiFormData.visible_en_operaciones ? 'Sí' : 'No'}
                  </Badge>
                </div>
                <p className="text-xs text-zinc-500">
                  Indica si esta conexión aparecerá disponible en Operaciones. Valor inicial seguro: No.
                </p>
              </div>
              <Switch
                id="api-visible-operaciones-switch"
                checked={Boolean(apiFormData.visible_en_operaciones)}
                onCheckedChange={(checked) => setApiFormData((prev) => ({ ...prev, visible_en_operaciones: checked }))}
                data-testid="api-visible-operaciones-switch"
              />
            </div>

            <div className="border border-zinc-200 rounded-md p-3 space-y-3">
              <div>
                <Label>Empresa y asignación operativa (opcional)</Label>
                <p className="text-xs text-zinc-500 mt-1">
                  Puedes vincular esta conexión con una empresa autorizada o dejarla sin asignar para pruebas o infraestructura.
                </p>
              </div>

              {editingApi ? (
                <>
                  {loadingApiAssignments ? (
                    <div className="flex items-center gap-2 text-sm text-zinc-500">
                      <Loader2 className="h-4 w-4 animate-spin" />
                      Cargando asignaciones...
                    </div>
                  ) : (
                    <>
                      <Label>Empresa</Label>
                      <div className="flex gap-2">
                        <Select
                          value={selectedApiUnitId}
                          onValueChange={(value) => {
                            setSelectedApiUnitId(value);
                            if (editingApi?.id && value) {
                              loadBusinessUnits(editingApi.id, value);
                            }
                          }}
                        >
                          <SelectTrigger className="flex-1">
                            <SelectValue placeholder="Seleccionar empresa..." />
                          </SelectTrigger>
                          <SelectContent>
                            {apiCompanyOptions(apiOperationalUnits, apiAssignments).map(option => (
                              <SelectItem key={option.id} value={String(option.id)} disabled={option.isAssigned}>
                                {option.label}
                              </SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                        <Button
                          type="button"
                          variant="outline"
                          onClick={() => addApiAssignment()}
                          disabled={!selectedApiUnitId || savingApiAssignment}
                        >
                          <Plus className="h-4 w-4 mr-1" />
                          Asignar
                        </Button>
                      </div>
                      <div className="space-y-1">
                        <Label htmlFor="api-business-unit">Unidad de negocio / Sucursal operativa</Label>
                        <Select
                          value={businessUnitId ? `unit:${businessUnitId}` : selectedBranchId ? `branch:${selectedBranchId}` : 'none'}
                          disabled={testingQuery || (!businessUnits.length && !eligibleBranches.length)}
                          onValueChange={val => {
                            if (val === 'none') {
                              setBusinessUnitId('');
                              setSelectedBranchId('');
                            } else if (val.startsWith('unit:')) {
                              setBusinessUnitId(val.slice(5));
                              setSelectedBranchId('');
                            } else if (val.startsWith('branch:')) {
                              setBusinessUnitId('');
                              setSelectedBranchId(val.slice(7));
                            }
                            setQueryTestResult(null);
                          }}
                        >
                          <SelectTrigger id="api-business-unit">
                            <SelectValue placeholder="Seleccionar unidad o sucursal..." />
                          </SelectTrigger>
                          <SelectContent>
                            <SelectItem value="none">Sin selección de unidad o sucursal</SelectItem>
                            {businessUnits.map(unit => (
                              <SelectItem key={`unit:${unit.id}`} value={`unit:${unit.id}`}>
                                {unit.nombre || unit.codigo}{unit.origen ? ' · ' + unit.origen : ''} (Unidad vinculada)
                              </SelectItem>
                            ))}
                            {eligibleBranches
                              .filter(br => !businessUnits.some(u => br.unidad_negocio_id && String(u.id).toLowerCase() === String(br.unidad_negocio_id).toLowerCase()))
                              .map(br => (
                                <SelectItem key={`branch:${br.sucursal_id}`} value={`branch:${br.sucursal_id}`}>
                                  {br.sucursal_nombre || br.sucursal_codigo}
                                  {br.sucursal_origen_id ? ` · ${br.sucursal_origen_id}` : ''}
                                  {br.operational_status === 'UNIT_EXISTS_ON_PRIMARY_SERVER'
                                    ? ' · Unidad existente en servidor principal'
                                    : ' · Sucursal activa lista para vincular'}
                                </SelectItem>
                              ))}
                          </SelectContent>
                        </Select>
                        <p className="text-xs text-zinc-500" role="status">
                          {businessUnitError || (businessUnits.length || eligibleBranches.length
                            ? 'Selecciona la empresa, luego la unidad o sucursal activa y pulsa Guardar Cambios. Para completar una asignación existente, usa Vincular unidad en su fila.'
                            : businessUnitEmptyReason === 'NO_LINKED_ACTIVE_UNITS_IN_CATALOG'
                              ? 'Esta conexión aún no tiene sucursales ni unidades de negocio activas disponibles para las empresas asignadas. Verifica el catálogo de Sucursales de la empresa.'
                              : businessUnitEmptyReason === 'NO_AUTHORIZED_UNITS_FOR_SESSION'
                                ? 'Existen unidades vinculadas a esta conexión, pero tu cuenta no tiene permiso de acceso a ellas.'
                                : 'No hay unidades ni sucursales disponibles. Verifica que la sucursal esté activa y que tengas acceso.')}
                        </p>
                        {(businessUnitError || (!businessUnits.length && !eligibleBranches.length)) && (
                          <Button type="button" variant="outline" onClick={() => Promise.all([loadBusinessUnits(editingApi.id, selectedApiUnitId || null), loadApiAssignments(editingApi.id)])}>Actualizar catálogo</Button>
                        )}
                      </div>

                      <div className="space-y-2">
                        {apiAssignments.length === 0 ? (
                          <p className="text-xs text-zinc-500">Sin asignación operativa.</p>
                        ) : apiAssignments.map(assignment => (
                          <div
                            key={`${assignment.empresa_id}-${assignment.rol_conexion}`}
                            className="flex items-center justify-between rounded border border-zinc-200 px-3 py-2"
                          >
                            <div>
                              <p className="text-sm font-medium">
                                {assignment.empresa_nombre || assignment.empresa_codigo || assignment.empresa_id}
                              </p>
                              <p className="text-xs text-zinc-500">
                                {assignment.rol_conexion}
                                {assignment.nombre_sucursal_sistema && (
                                  <span className="block">Unidad asignada · {assignment.nombre_sucursal_sistema}</span>
                                )}
                              </p>
                              {assignment.rol_conexion === 'VENTAS_DIA_API_LOCAL' &&
                                assignment.numero_sucursal_sistema == null &&
                                !assignment.codigo_sucursal_sistema && !assignment.nombre_sucursal_sistema && (
                                <div className="mt-1">
                                  <p className="text-xs text-zinc-600">Empresa asignada · Falta vincular unidad</p>
                                  <Button type="button" size="sm" variant="outline"
                                    disabled={(!businessUnitId && !selectedBranchId) || testingQuery || savingApiAssignment}
                                    onClick={() => addApiAssignment(assignment)}>
                                    Vincular unidad
                                  </Button>
                                </div>
                              )}
                            </div>
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              onClick={() => removeApiAssignment(assignment)}
                              title="Quitar asignación"
                            >
                              <X className="h-4 w-4" />
                            </Button>
                          </div>
                        ))}
                      </div>
                    </>
                  )}
                </>
              ) : (
                <div className="space-y-2">
                  <Select
                    value={selectedApiCreateEmpresaId || '__NONE__'}
                    onValueChange={(value) => setSelectedApiCreateEmpresaId(value === '__NONE__' ? '' : value)}
                    disabled={loadingEstructuraCatalog && catalogFilterOptions.empresas.length === 0}
                  >
                    <SelectTrigger data-testid="api-create-empresa-select" aria-label="Empresa para nueva conexión API">
                      <SelectValue
                        placeholder={
                          loadingEstructuraCatalog && catalogFilterOptions.empresas.length === 0
                            ? 'Cargando empresas...'
                            : 'Sin empresa asignada por ahora'
                        }
                      />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="__NONE__">Sin empresa asignada por ahora</SelectItem>
                      {catalogFilterOptions.empresas.map((emp) => (
                        <SelectItem key={emp.id} value={String(emp.id)}>
                          {emp.nombre || emp.codigo || emp.id}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  {estructuraCatalogError && (
                    <div className="flex items-center justify-between gap-2 text-xs text-amber-700">
                      <span>{estructuraCatalogError}</span>
                      <Button type="button" variant="link" size="sm" className="h-auto p-0 text-xs" onClick={loadCatalogoOrganizacional}>
                        Reintentar
                      </Button>
                    </div>
                  )}
                  <p className="text-xs text-zinc-500">
                    Si eliges una empresa, se registrará automáticamente su asignación operativa al guardar la conexión.
                  </p>
                </div>
              )}
            </div>

            <div className="border border-zinc-200 rounded-md p-3 space-y-3">
              <div>
                <Label>Política de réplica (opcional)</Label>
                <p className="text-xs text-zinc-500 mt-1">
                  Define cuándo esta fuente local deja de usarse porque sus datos ya fueron replicados a nube.
                </p>
              </div>

              {editingApi ? (
                <>
                  <div className="flex items-center justify-between">
                    <Label htmlFor="api_replication_enabled">Réplica a nube</Label>
                    <Switch
                      id="api_replication_enabled"
                      checked={apiReplicationPolicy.enabled}
                      onCheckedChange={(checked) => setApiReplicationPolicy({
                        ...apiReplicationPolicy,
                        enabled: checked
                      })}
                    />
                  </div>

                  {apiReplicationPolicy.enabled && (
                    <div className="grid grid-cols-2 gap-3">
                      <div className="space-y-2">
                        <Label htmlFor="api_replication_cutoff">Hora de réplica</Label>
                        <Input
                          id="api_replication_cutoff"
                          type="time"
                          value={apiReplicationPolicy.cutoff_time}
                          onChange={(e) => setApiReplicationPolicy({
                            ...apiReplicationPolicy,
                            cutoff_time: e.target.value
                          })}
                        />
                      </div>
                      <div className="space-y-2">
                        <Label>Zona horaria</Label>
                        <Select
                          value={apiReplicationPolicy.timezone}
                          onValueChange={(value) => setApiReplicationPolicy({
                            ...apiReplicationPolicy,
                            timezone: value
                          })}
                        >
                          <SelectTrigger>
                            <SelectValue placeholder="Seleccionar zona..." />
                          </SelectTrigger>
                          <SelectContent>
                            {[
                              ...(apiReplicationPolicy.timezone &&
                              !apiTimezoneOptions.includes(apiReplicationPolicy.timezone)
                                ? [apiReplicationPolicy.timezone]
                                : []),
                              ...apiTimezoneOptions
                            ].map((timezoneName) => (
                              <SelectItem key={timezoneName} value={timezoneName}>
                                {timezoneName}
                              </SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      </div>
                    </div>
                  )}

                  <div className="flex justify-end">
                    <Button
                      type="button"
                      variant="outline"
                      onClick={saveApiReplicationPolicy}
                      disabled={
                        savingApiReplicationPolicy ||
                        (apiReplicationPolicy.enabled &&
                          (!apiReplicationPolicy.cutoff_time || !apiReplicationPolicy.timezone))
                      }
                    >
                      {savingApiReplicationPolicy && (
                        <Loader2 className="h-4 w-4 mr-2 animate-spin" />
                      )}
                      Guardar política
                    </Button>
                  </div>
                </>
              ) : (
                <p className="text-xs text-zinc-500">
                  Guarda primero la conexión. Después podrás definir su horario y zona horaria de réplica.
                </p>
              )}
            </div>

            <div className="bg-blue-50 border border-blue-200 rounded-md p-3">
              <p className="text-xs text-blue-900">
                <strong>Ventas del día:</strong> se habilita mediante la relación canónica VENTAS_DIA_API_LOCAL; no depende de host, puerto ni nombre de sucursal.
              </p>
            </div>

            {/* ========== SECCIÓN DE CONSULTA DE PRUEBA ========== */}
            <div className="border-t border-zinc-200 pt-4 mt-4">
              <div className="flex items-center gap-2 mb-3">
                <TestTube2 className="h-4 w-4 text-blue-600" />
                <h4 className="text-sm font-medium text-zinc-800">Consulta de prueba / Consulta operativa</h4>
              </div>

              <div className="space-y-3">
                {/* Fila 1: Tipo de uso y Nombre */}
                <div className="grid grid-cols-2 gap-3">
                  <div className="space-y-1">
                    <Label className="text-xs">Tipo de uso</Label>
                    <Select 
                      value={queryTestData.tipo_uso} 
                      onValueChange={(v) => setQueryTestData({...queryTestData, tipo_uso: v})}
                    >
                      <SelectTrigger className="h-8">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {TIPOS_USO.map(tipo => (
                          <SelectItem key={tipo} value={tipo}>{tipo}</SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>

                  <div className="space-y-1">
                    <Label className="text-xs">Nombre de consulta</Label>
                    <Input
                      className="h-8 text-sm"
                      value={queryTestData.nombre_consulta}
                      onChange={(e) => setQueryTestData({...queryTestData, nombre_consulta: e.target.value})}
                      placeholder="Ej: Ventas diarias"
                    />
                  </div>
                </div>

                {/* Fila 2: Consulta SQL */}
                <div className="space-y-1">
                  <Label className="text-xs">Consulta SELECT</Label>
                  <Textarea
                    className="font-mono text-xs min-h-20 resize-none"
                    value={queryTestData.sql_query}
                    onChange={(e) => setQueryTestData({...queryTestData, sql_query: e.target.value})}
                    placeholder="SELECT TOP 10 * FROM cheques WHERE fecha = CAST(GETDATE() AS DATE)"
                    data-testid="api-query-sql-input"
                  />
                  <p className="text-xs text-zinc-500 flex items-center gap-1">
                    <AlertTriangle className="h-3 w-3 text-amber-500" />
                    Solo consultas SELECT. DELETE, UPDATE, INSERT están bloqueados.
                  </p>
                </div>

                {/* Fila 3: Timeout y Botón */}
                <div className="flex items-end gap-3">
                  <div className="space-y-1 w-24">
                    <Label className="text-xs">Timeout</Label>
                    <Select 
                      value={String(queryTestData.timeout)} 
                      onValueChange={(v) => setQueryTestData({...queryTestData, timeout: Number(v)})}
                    >
                      <SelectTrigger className="h-8">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="15">15s</SelectItem>
                        <SelectItem value="30">30s</SelectItem>
                        <SelectItem value="60">60s</SelectItem>
                        <SelectItem value="90">90s</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>

                  <Button
                    type="button"
                    size="sm"
                    onClick={executeTestQuery}
                    disabled={testingQuery || !queryTestData.sql_query.trim()}
                    className="bg-blue-600 hover:bg-blue-700 text-white h-8"
                    data-testid="api-test-query-btn"
                  >
                    {testingQuery ? (
                      <>
                        <Loader2 className="h-3 w-3 mr-1 animate-spin" />
                        Ejecutando...
                      </>
                    ) : (
                      <>
                        <Play className="h-3 w-3 mr-1" />
                        Probar consulta
                      </>
                    )}
                  </Button>
                </div>

                {/* Resultado de la consulta */}
                {queryTestResult && (
                  <div className={`rounded-md p-3 text-sm ${
                    queryTestResult.success 
                      ? 'bg-green-50 border border-green-200' 
                      : 'bg-red-50 border border-red-200'
                  }`}>
                    <div className="flex items-center gap-2 mb-2">
                      {queryTestResult.success ? (
                        <CheckCircle2 className="h-4 w-4 text-green-600" />
                      ) : (
                        <AlertCircle className="h-4 w-4 text-red-600" />
                      )}
                      <span className={queryTestResult.success ? 'text-green-800' : 'text-red-800'}>
                        {queryTestResult.success ? 'Consulta exitosa' : 'Error'}
                      </span>
                      {queryTestResult.response_time_ms && (
                        <span className="text-xs text-zinc-500 ml-auto">
                          {queryTestResult.response_time_ms}ms
                        </span>
                      )}
                    </div>

                    {queryTestResult.success ? (
                      <div className="space-y-2">
                        <div className="flex gap-4 text-xs text-zinc-600">
                          <span><strong>Filas:</strong> {queryTestResult.rows_count || 0}</span>
                          <span><strong>Columnas:</strong> {queryTestResult.columns?.length || 0}</span>
                        </div>

                        {/* Preview de datos */}
                        {queryTestResult.preview_data?.length > 0 && (
                          <div className="max-h-40 overflow-auto border border-zinc-200 rounded bg-white">
                            <table className="w-full text-xs">
                              <thead className="bg-zinc-50 sticky top-0">
                                <tr>
                                  {queryTestResult.columns?.map((col, i) => (
                                    <th key={i} className="px-2 py-1 text-left font-medium text-zinc-700 border-b">
                                      {col}
                                    </th>
                                  ))}
                                </tr>
                              </thead>
                              <tbody>
                                {queryTestResult.preview_data.slice(0, 5).map((row, rowIdx) => (
                                  <tr key={rowIdx} className="border-b border-zinc-100">
                                    {queryTestResult.columns?.map((col, colIdx) => (
                                      <td key={colIdx} className="px-2 py-1 text-zinc-600 truncate max-w-32">
                                        {String(row[col] ?? '')}
                                      </td>
                                    ))}
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                            {queryTestResult.preview_data.length > 5 && (
                              <div className="px-2 py-1 text-xs text-zinc-500 bg-zinc-50 text-center">
                                +{queryTestResult.preview_data.length - 5} filas más...
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    ) : (
                      <div className="text-xs text-red-700">
                        {queryTestResult.sql_blocked && queryTestResult.validation_errors?.length > 0 ? (
                          <ul className="list-disc list-inside">
                            {queryTestResult.validation_errors.map((err, i) => (
                              <li key={i}>{err}</li>
                            ))}
                          </ul>
                        ) : (
                          <p>{redactSecretPatterns(queryTestResult.error || 'Error desconocido')}</p>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </div>
            </div>
            {/* ========== FIN SECCIÓN DE CONSULTA DE PRUEBA ========== */}
          </div>

          {/* Error de guardado o resultado de conectividad del modal API */}
          {apiSaveError && (
            <div role="alert" className="rounded-md border border-red-200 bg-red-50 p-3 text-xs text-red-800 flex items-start gap-2" data-testid="api-save-error">
              <AlertCircle className="h-4 w-4 shrink-0 text-red-600 mt-0.5" />
              <span>{apiSaveError}</span>
            </div>
          )}
          {apiModalTestResult && (
            <div
              role="status"
              className={`rounded-md border p-3 text-xs flex items-start gap-2 ${
                apiModalTestResult.ok
                  ? 'border-green-200 bg-green-50 text-green-800'
                  : 'border-red-200 bg-red-50 text-red-800'
              }`}
              data-testid="api-modal-test-result"
            >
              {apiModalTestResult.ok ? (
                <CheckCircle2 className="h-4 w-4 shrink-0 text-green-600 mt-0.5" />
              ) : (
                <AlertCircle className="h-4 w-4 shrink-0 text-red-600 mt-0.5" />
              )}
              <div>
                <p className="font-medium">
                  {apiModalTestResult.ok ? 'Prueba técnica exitosa' : `Diagnóstico técnico (${apiModalTestResult.errorCode || 'ERROR'})`}
                </p>
                <p>{apiModalTestResult.message}</p>
              </div>
            </div>
          )}

          {/* Footer fijo con botones */}
          <DialogFooter className="border-t border-zinc-100 pt-4 mt-2 flex-shrink-0 gap-2">
            <Button variant="outline" onClick={resetApiModalPosition} disabled={savingApi}>
              Cancelar
            </Button>
            {permissions.canExecute && (
              <Button
                type="button"
                variant="outline"
                onClick={handleTestApiModalConnectivity}
                disabled={testingApiModal || savingApi}
                data-testid="api-modal-test-connectivity-btn"
              >
                {testingApiModal ? (
                  <>
                    <Loader2 className="h-4 w-4 mr-2 animate-spin" />
                    Probando...
                  </>
                ) : (
                  <>
                    <Wifi className="h-4 w-4 mr-2" />
                    Probar conexión
                  </>
                )}
              </Button>
            )}
            <Button 
              onClick={async () => {
                if (editingApi && !permissions.canEdit) {
                  toast.error('No tienes permiso para editar conexiones.');
                  return;
                }
                if (!editingApi && !permissions.canCreate) {
                  toast.error('No tienes permiso para crear nuevas conexiones.');
                  return;
                }
                const validation = validateApiConnectionForm(apiFormData);
                setApiFormErrors(validation.errors);
                if (!validation.valid) {
                  toast.error(validation.message);
                  return;
                }

                setSavingApi(true);
                setApiSaveError(null);
                try {
                  const payload = {
                    ...apiFormData,
                    name: String(apiFormData.name).trim(),
                    url: String(apiFormData.url).trim(),
                    tipo: String(apiFormData.tipo).trim(),
                  };
                  if (editingApi) {
                    const pendingTarget = Boolean(businessUnitId || selectedBranchId);
                    const candidates = apiAssignments.filter(row =>
                      row.rol_conexion === 'VENTAS_DIA_API_LOCAL' && row.numero_sucursal_sistema == null &&
                      !row.codigo_sucursal_sistema && !row.nombre_sucursal_sistema);
                    const existingTarget = !selectedApiUnitId && pendingTarget && candidates.length === 1
                      ? candidates[0] : null;
                    if (pendingTarget && !selectedApiUnitId && !existingTarget) {
                      const msg = 'Selecciona una empresa o pulsa Vincular unidad en la fila correspondiente antes de guardar.';
                      setApiSaveError(msg);
                      toast.error(msg);
                      return;
                    }
                    // Actualizar conexión existente (sin sobreescribir API Key si quedó en blanco)
                    if (!String(payload.api_key || '').trim()) {
                      delete payload.api_key;
                    }
                    const response = await api.put(`/api-connections/${editingApi.id}`, payload);
                    if (!response.data?.success) {
                      const msg = redactSecretPatterns(response.data?.message || 'No se pudo actualizar la conexión API.');
                      setApiSaveError(msg);
                      toast.error(msg);
                      return;
                    }
                    if (selectedApiUnitId || pendingTarget) {
                      try {
                        if (!(await addApiAssignment(existingTarget, true))) {
                          throw new Error('ASSIGNMENT_NOT_CONFIRMED');
                        }
                      } catch (assignmentError) {
                        const detail = formatSafeConnectionError(assignmentError, 'No se pudo confirmar la asignación. Recarga las asignaciones antes de reintentar.');
                        const msg = `Se actualizaron los datos de conexión; la asignación no se confirmó. ${detail}`;
                        setApiSaveError(msg);
                        toast.error(msg);
                        return;
                      }
                    }
                    await loadServers();  // Recargar inventario canonico
                    toast.success('Conexión actualizada');
                  } else {
                    // Crear nueva conexión sin exigir homologación previa
                    const response = await api.post('/api-connections', {
                      ...payload,
                      visible_en_operaciones: Boolean(apiFormData.visible_en_operaciones),
                    });
                    if (!response.data?.success) {
                      const msg = redactSecretPatterns(response.data?.message || 'No se pudo agregar la conexión API.');
                      setApiSaveError(msg);
                      toast.error(msg);
                      return;
                    }
                    const createdApiId = response.data?.data?.id;
                    let assignmentWarning = null;
                    if (selectedApiCreateEmpresaId && createdApiId) {
                      try {
                        await api.post(`/api-connections/${createdApiId}/assignments`, {
                          empresa_id: Number(selectedApiCreateEmpresaId),
                          rol_conexion: 'VENTAS_DIA_API_LOCAL',
                          prioridad: 1,
                          es_principal: true,
                        });
                      } catch (assignErr) {
                        logger.error('Error asignando empresa tras crear API:', formatSafeLogSummary(assignErr));
                        assignmentWarning = formatSafeConnectionError(assignErr, 'No se pudo asignar la empresa seleccionada.');
                      }
                    }
                    await loadServers();  // Recargar inventario canonico
                    if (assignmentWarning) {
                      toast.warning(`Conexión API guardada, pero no se pudo asignar la empresa: ${assignmentWarning}`);
                    } else if (selectedApiCreateEmpresaId && createdApiId) {
                      toast.success('Conexión API guardada y empresa asignada correctamente.');
                    } else {
                      toast.success('Conexión API agregada (homologación independiente: No evaluada).');
                    }
                  }
                  resetApiModalPosition();
                } catch (error) {
                  logger.error('Error guardando conexión API:', formatSafeLogSummary(error));
                  const safeMsg = formatSafeConnectionError(error, 'No se pudo guardar la conexión API.');
                  setApiSaveError(safeMsg);
                  toast.error(safeMsg);
                } finally {
                  setSavingApi(false);
                }
              }}
              disabled={savingApi || savingApiAssignment || loadingApiAssignments}
              className="bg-zinc-900 text-zinc-50 hover:bg-zinc-800"
              data-testid="submit-api-button"
            >
              {savingApi ? (
                <>
                  <Loader2 className="h-4 w-4 mr-2 animate-spin" />
                  Guardando...
                </>
              ) : (
                editingApi ? 'Guardar Cambios' : 'Agregar Conexión'
              )}
            </Button>
          </DialogFooter>
            </>
          )}
        </DialogContent>
      </Dialog>

      {/* Dialog para Vtiger CRM */}
      <Dialog open={vtigerDialogOpen} onOpenChange={setVtigerDialogOpen}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Link2 className="h-5 w-5 text-purple-600" />
              {editingVtiger ? 'Editar Conexión Vtiger' : 'Nueva Conexión Vtiger'}
            </DialogTitle>
            <DialogDescription>
              Configura la conexión con tu instancia de Vtiger CRM
            </DialogDescription>
          </DialogHeader>

          <div className="space-y-4 py-4">
            <div className="space-y-2">
              <Label htmlFor="vtiger-name">Nombre de la conexión</Label>
              <Input
                id="vtiger-name"
                placeholder="Vtiger CRM - Mi Empresa"
                value={vtigerFormData.name}
                onChange={(e) => setVtigerFormData({...vtigerFormData, name: e.target.value})}
              />
            </div>

            <div className="space-y-2">
              <Label htmlFor="vtiger-url">URL de Vtiger</Label>
              <Input
                id="vtiger-url"
                placeholder="https://miempresa.vtiger.com"
                value={vtigerFormData.base_url}
                onChange={(e) => setVtigerFormData({...vtigerFormData, base_url: e.target.value})}
              />
              <p className="text-xs text-zinc-500">URL completa de tu instancia Vtiger</p>
            </div>

            <div className="grid grid-cols-2 gap-4">
              <div className="space-y-2">
                <Label htmlFor="vtiger-user">Usuario</Label>
                <Input
                  id="vtiger-user"
                  placeholder="admin"
                  value={vtigerFormData.username}
                  onChange={(e) => setVtigerFormData({...vtigerFormData, username: e.target.value})}
                />
              </div>
              <div className="space-y-2">
                <Label htmlFor="vtiger-key">Access Key</Label>
                <Input
                  id="vtiger-key"
                  type="password"
                  placeholder={editingVtiger ? '(sin cambios)' : 'Ingrese Access Key'}
                  autoComplete="new-password"
                  value={vtigerFormData.access_key}
                  onChange={(e) => setVtigerFormData({...vtigerFormData, access_key: e.target.value})}
                />
              </div>
            </div>
            <p className="text-xs text-zinc-500">
              Encuentra el Access Key en Vtiger: Mi Perfil → Mis Preferencias → Access Key
            </p>

            <div className="space-y-2">
              <Label>Módulos a sincronizar</Label>
              <div className="flex flex-wrap gap-2">
                {['Leads', 'Contacts', 'Accounts', 'Potentials'].map((mod) => (
                  <Button
                    key={mod}
                    type="button"
                    variant={vtigerFormData.sync_modules.includes(mod) ? 'default' : 'outline'}
                    size="sm"
                    className={vtigerFormData.sync_modules.includes(mod) ? 'bg-purple-600 hover:bg-purple-700' : ''}
                    onClick={() => {
                      const modules = vtigerFormData.sync_modules.includes(mod)
                        ? vtigerFormData.sync_modules.filter(m => m !== mod)
                        : [...vtigerFormData.sync_modules, mod];
                      setVtigerFormData({...vtigerFormData, sync_modules: modules});
                    }}
                  >
                    {mod === 'Potentials' ? 'Oportunidades' : mod === 'Accounts' ? 'Cuentas' : mod === 'Contacts' ? 'Contactos' : mod}
                  </Button>
                ))}
              </div>
            </div>

            <div className="space-y-2">
              <Label>Dirección de sincronización</Label>
              <Select 
                value={vtigerFormData.sync_direction} 
                onValueChange={(v) => setVtigerFormData({...vtigerFormData, sync_direction: v})}
              >
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="read_only">Solo lectura (Vtiger → EDARSA)</SelectItem>
                  <SelectItem value="bidirectional">Bidireccional</SelectItem>
                </SelectContent>
              </Select>
            </div>

            <div className="flex items-center gap-2">
              <Switch
                checked={vtigerFormData.active}
                onCheckedChange={(checked) => setVtigerFormData({...vtigerFormData, active: checked})}
              />
              <Label>Conexión activa</Label>
            </div>

            {/* Resultado del test */}
            {vtigerTestResult && (
              <div className={`p-3 rounded-lg text-sm ${
                vtigerTestResult.success 
                  ? 'bg-green-50 text-green-700 border border-green-200' 
                  : 'bg-red-50 text-red-700 border border-red-200'
              }`}>
                {vtigerTestResult.success ? (
                  <>
                    <p className="font-medium">✓ Conexión exitosa ({vtigerTestResult.responseTime}ms)</p>
                    {vtigerTestResult.user && (
                      <p className="text-xs mt-1">
                        Usuario: {vtigerTestResult.user.username} | Vtiger v{vtigerTestResult.user.vtigerVersion}
                      </p>
                    )}
                  </>
                ) : (
                  <p>✗ {vtigerTestResult.message}</p>
                )}
              </div>
            )}
          </div>

          <DialogFooter className="flex gap-2">
            <Button 
              variant="outline" 
              onClick={testVtigerFromForm}
              disabled={testingVtiger || !vtigerFormData.base_url || !vtigerFormData.username || !vtigerFormData.access_key}
            >
              {testingVtiger ? (
                <>
                  <Loader2 className="h-4 w-4 mr-2 animate-spin" />
                  Probando...
                </>
              ) : (
                <>
                  <Wifi className="h-4 w-4 mr-2" />
                  Probar Conexión
                </>
              )}
            </Button>
            <Button 
              onClick={saveVtigerConnection}
              disabled={testingVtiger || !vtigerFormData.base_url || !vtigerFormData.username}
              className="bg-purple-600 hover:bg-purple-700"
            >
              {editingVtiger ? 'Guardar Cambios' : 'Crear Conexión'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Add/Edit Server Dialog */}
      <Dialog open={dialogOpen} onOpenChange={(open) => { if (!open) { resetForm(); resetSqlModalPosition(); } else setDialogOpen(true); }}>
        <DialogContent 
          draggable={true}
          hideCloseButton={true}
          overlayClassName="bg-black/50"
          className={`max-w-2xl flex flex-col transition-all duration-200 ${
            sqlModalMinimized 
              ? 'max-h-16 overflow-hidden' 
              : 'max-h-[85vh]'
          }`}
          style={{
            transform: `translate(calc(-50% + ${sqlModalPosition.x}px), calc(-50% + ${sqlModalPosition.y}px))`,
            transition: isDragging ? 'none' : 'transform 0.15s ease-out',
            boxShadow: '0 25px 50px -12px rgba(0, 0, 0, 0.25)'
          }}
        >
          {/* Header arrastrable con controles de ventana */}
          <div 
            className="flex items-center justify-between border-b border-zinc-200 pb-3 cursor-move select-none bg-zinc-50 -mx-6 -mt-6 px-6 pt-4 rounded-t-lg"
            onMouseDown={(e) => handleDragStart(e, setSqlModalPosition)}
          >
            <div className="flex items-center gap-2">
              <Move className="h-4 w-4 text-zinc-400" />
              <Database className="h-5 w-5 text-zinc-700" />
              <span className="font-semibold text-zinc-800">
                {editingServer ? 'Editar Servidor' : 'Agregar Nuevo Servidor'}
              </span>
            </div>

            {/* Controles de ventana */}
            <div className="flex items-center gap-1">
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-7 w-7 p-0 hover:bg-zinc-200"
                onClick={centerSqlModal}
                title="Centrar ventana"
              >
                <Maximize2 className="h-4 w-4" />
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-7 w-7 p-0 hover:bg-zinc-200"
                onClick={() => setSqlModalMinimized(!sqlModalMinimized)}
                title={sqlModalMinimized ? "Restaurar" : "Minimizar"}
              >
                <Minus className="h-4 w-4" />
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-7 w-7 p-0 hover:bg-red-100 hover:text-red-600"
                onClick={() => { resetForm(); resetSqlModalPosition(); }}
                title="Cerrar"
              >
                <X className="h-4 w-4" />
              </Button>
            </div>
          </div>

          {/* Contenido (oculto cuando minimizado) */}
          {!sqlModalMinimized && (
            <>
              <DialogHeader className="pt-3">
                <DialogDescription>
                  {editingServer ? 'Modifica los parámetros de conexión' : 'Configura la conexión a un servidor SQL'}
                </DialogDescription>
              </DialogHeader>

              {/* Cuerpo con scroll */}
              <div className="flex-1 overflow-y-auto pr-2 space-y-4 min-h-0 max-h-[55vh]">
                <div className="grid grid-cols-2 gap-4">
                  <div className="space-y-2">
                    <Label htmlFor="name">Nombre</Label>
                    <Input
                      id="name"
                      value={formData.name}
                      onChange={(e) => {
                        setFormData((prev) => ({ ...prev, name: e.target.value }));
                        if (sqlFormErrors.name) setSqlFormErrors((prev) => ({ ...prev, name: undefined }));
                      }}
                      required
                      placeholder="Mi Servidor"
                      aria-invalid={Boolean(sqlFormErrors.name)}
                      data-testid="server-name-input"
                    />
                    {sqlFormErrors.name && (
                      <p className="text-xs text-red-600" role="alert">{sqlFormErrors.name}</p>
                    )}
                  </div>

                  <div className="space-y-2">
                    <div className="flex items-center justify-between gap-2">
                      <Label htmlFor="system_type">Tipo de Sistema</Label>
                      {permisosSistemas.mostrar_nuevo && (
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          className="h-6 px-2 text-xs text-blue-600 hover:text-blue-700"
                          onClick={() => openNuevoSistemaModal('sql')}
                          data-testid="sql-add-system-type-btn"
                        >
                          <Plus className="h-3 w-3 mr-1" />
                          Nuevo
                        </Button>
                      )}
                    </div>
                <Select 
                  value={formData.system_type} 
                  onValueChange={handleTipoSistemaChange}
                  disabled={loadingTiposSistema && tiposSistema.length === 0}
                >
                  <SelectTrigger data-testid="system-type-select">
                    <SelectValue placeholder={loadingTiposSistema && tiposSistema.length === 0 ? "Cargando..." : "Seleccionar tipo"} />
                  </SelectTrigger>
                  <SelectContent>
                    {mergeSystemTypeOptions(tiposSistema, [], formData.system_type).map((tipo) => (
                      <SelectItem key={tipo.Codigo} value={tipo.Codigo}>
                        {tipo.Descripcion}
                      </SelectItem>
                    ))}
                    {permisosSistemas.mostrar_nuevo && (
                      <SelectItem value="__NUEVO__" className="text-blue-600 font-medium border-t mt-1 pt-1">
                        + Nuevo tipo de sistema
                      </SelectItem>
                    )}
                  </SelectContent>
                </Select>
                {sqlFormErrors.system_type && (
                  <p className="text-xs text-red-600" role="alert">{sqlFormErrors.system_type}</p>
                )}
                {tiposSistemaError && (
                  <div className="flex items-center justify-between gap-2 text-xs text-amber-700">
                    <span>{tiposSistemaError}</span>
                    <Button type="button" variant="link" size="sm" className="h-auto p-0 text-xs" onClick={loadTiposSistema}>
                      Reintentar
                    </Button>
                  </div>
                )}
              </div>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              <div className="space-y-2">
                <Label htmlFor="host">Host/IP</Label>
                <Input
                  id="host"
                  value={formData.host}
                  onChange={(e) => {
                    setFormData((prev) => ({ ...prev, host: e.target.value }));
                    if (sqlFormErrors.host) setSqlFormErrors((prev) => ({ ...prev, host: undefined }));
                  }}
                  required
                  placeholder="192.168.1.100"
                  aria-invalid={Boolean(sqlFormErrors.host)}
                  data-testid="server-host-input"
                />
                {sqlFormErrors.host && (
                  <p className="text-xs text-red-600" role="alert">{sqlFormErrors.host}</p>
                )}
              </div>

              <div className="space-y-2">
                <Label htmlFor="port">Puerto</Label>
                <Input
                  id="port"
                  type="number"
                  min={1}
                  max={65535}
                  value={formData.port}
                  onChange={(e) => {
                    const val = e.target.value;
                    setFormData((prev) => ({ ...prev, port: val === '' ? '' : Number.parseInt(val, 10) }));
                    if (sqlFormErrors.port) setSqlFormErrors((prev) => ({ ...prev, port: undefined }));
                  }}
                  required
                  aria-invalid={Boolean(sqlFormErrors.port)}
                  data-testid="server-port-input"
                />
                {sqlFormErrors.port && (
                  <p className="text-xs text-red-600" role="alert">{sqlFormErrors.port}</p>
                )}
              </div>
            </div>

            <div className="space-y-2">
              <Label htmlFor="database">Base de Datos</Label>
              <Input
                id="database"
                value={formData.database}
                onChange={(e) => {
                  setFormData((prev) => ({ ...prev, database: e.target.value }));
                  if (sqlFormErrors.database) setSqlFormErrors((prev) => ({ ...prev, database: undefined }));
                }}
                required
                placeholder="CENTRAL2020"
                aria-invalid={Boolean(sqlFormErrors.database)}
                data-testid="server-database-input"
              />
              {sqlFormErrors.database && (
                <p className="text-xs text-red-600" role="alert">{sqlFormErrors.database}</p>
              )}
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              <div className="space-y-2">
                <Label htmlFor="username">Usuario</Label>
                <Input
                  id="username"
                  value={formData.username}
                  onChange={(e) => {
                    setFormData((prev) => ({ ...prev, username: e.target.value }));
                    if (sqlFormErrors.username) setSqlFormErrors((prev) => ({ ...prev, username: undefined }));
                  }}
                  required
                  placeholder="sa"
                  aria-invalid={Boolean(sqlFormErrors.username)}
                  data-testid="server-username-input"
                />
                {sqlFormErrors.username && (
                  <p className="text-xs text-red-600" role="alert">{sqlFormErrors.username}</p>
                )}
              </div>

              <div className="space-y-2">
                <Label htmlFor="password">
                  Contraseña
                  {editingServer && <span className="text-xs text-zinc-400 ml-2">(dejar vacío para mantener)</span>}
                </Label>
                <Input
                  id="password"
                  type="password"
                  autoComplete="new-password"
                  value={formData.password}
                  onChange={(e) => {
                    setFormData((prev) => ({ ...prev, password: e.target.value }));
                    if (sqlFormErrors.password) setSqlFormErrors((prev) => ({ ...prev, password: undefined }));
                  }}
                  required={!editingServer}
                  placeholder={editingServer ? '••••••••' : ''}
                  aria-invalid={Boolean(sqlFormErrors.password)}
                  data-testid="server-password-input"
                />
                {sqlFormErrors.password && (
                  <p className="text-xs text-red-600" role="alert">{sqlFormErrors.password}</p>
                )}
              </div>
            </div>

            <div className="space-y-2">
              <Label htmlFor="server_empresa_id">Empresa (catálogo autorizado)</Label>
              <Select
                value={formData.empresa_id || '__NONE__'}
                onValueChange={(value) => setFormData((prev) => ({ ...prev, empresa_id: value === '__NONE__' ? '' : value }))}
                disabled={loadingEstructuraCatalog && catalogFilterOptions.empresas.length === 0}
              >
                <SelectTrigger id="server_empresa_id" data-testid="server-empresa-select" aria-label="Empresa del servidor SQL">
                  <SelectValue
                    placeholder={
                      loadingEstructuraCatalog && catalogFilterOptions.empresas.length === 0
                        ? 'Cargando empresas...'
                        : 'Sin empresa asignada por ahora'
                    }
                  />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="__NONE__">Sin empresa asignada por ahora</SelectItem>
                  {catalogFilterOptions.empresas.map((emp) => (
                    <SelectItem key={emp.id} value={String(emp.id)}>
                      {emp.nombre || emp.codigo || emp.id}
                    </SelectItem>
                  ))}
                  {formData.empresa_id
                    && !catalogFilterOptions.empresas.some((emp) => String(emp.id) === String(formData.empresa_id)) && (
                      <SelectItem value={String(formData.empresa_id)}>
                        {`Empresa #${formData.empresa_id}`}
                      </SelectItem>
                  )}
                </SelectContent>
              </Select>
              {estructuraCatalogError && (
                <div className="flex items-center justify-between gap-2 text-xs text-amber-700">
                  <span>{estructuraCatalogError}</span>
                  <Button type="button" variant="link" size="sm" className="h-auto p-0 text-xs" onClick={loadCatalogoOrganizacional}>
                    Reintentar
                  </Button>
                </div>
              )}
            </div>

            <div className="flex items-center justify-between rounded-md border border-zinc-200 px-3 py-2">
              <div>
                <Label htmlFor="server-active-switch" className="text-sm font-medium">Servidor activo</Label>
                <p className="text-xs text-zinc-500">Habilita el servidor desde el alta o edición</p>
              </div>
              <Switch
                id="server-active-switch"
                checked={formData.active !== false}
                onCheckedChange={(checked) => setFormData((prev) => ({ ...prev, active: checked, activo: checked }))}
                data-testid="server-active-switch"
              />
            </div>

            <div className="flex items-center justify-between rounded-md border border-zinc-200 px-3 py-2">
              <div>
                <div className="flex items-center gap-2">
                  <Label htmlFor="server-visible-operaciones-switch" className="text-sm font-medium">Visible en Operaciones:</Label>
                  <Badge
                    variant="outline"
                    className={formData.visible_en_operaciones ? 'bg-green-50 text-green-700 border-green-200' : 'bg-zinc-50 text-zinc-600 border-zinc-200'}
                    data-testid="server-visible-operaciones-value"
                  >
                    {formData.visible_en_operaciones ? 'Sí' : 'No'}
                  </Badge>
                </div>
                <p className="text-xs text-zinc-500">
                  Indica si este servidor aparecerá disponible en Operaciones. Valor inicial seguro: No.
                </p>
              </div>
              <Switch
                id="server-visible-operaciones-switch"
                checked={Boolean(formData.visible_en_operaciones)}
                onCheckedChange={(checked) => setFormData((prev) => ({ ...prev, visible_en_operaciones: checked }))}
                data-testid="server-visible-operaciones-switch"
              />
            </div>

            <div className="bg-blue-50 border border-blue-200 rounded-md p-3">
              <p className="text-xs text-blue-900 font-medium mb-1">Cálculo automático de fechas:</p>
              <ul className="text-xs text-blue-800 space-y-1">
                <li>• <strong>MPRO:</strong> Usa fechas exactas de inventarios inicial y final</li>
                <li>• <strong>SoftRestaurant:</strong> Fecha inicial +1 seg, fecha final -1 seg</li>
              </ul>
            </div>
            {sqlSaveError && (
              <div role="alert" className="rounded-md border border-red-200 bg-red-50 p-3 text-xs text-red-800 flex items-start gap-2" data-testid="sql-save-error">
                <AlertCircle className="h-4 w-4 shrink-0 text-red-600 mt-0.5" />
                <span>{sqlSaveError}</span>
              </div>
            )}

            {sqlDraftTestResult && (
              <div
                role="status"
                className={`rounded-md border p-3 text-xs flex items-start gap-2 ${
                  sqlDraftTestResult.success
                    ? 'border-green-200 bg-green-50 text-green-800'
                    : 'border-red-200 bg-red-50 text-red-800'
                }`}
                data-testid="sql-draft-test-result"
              >
                {sqlDraftTestResult.success ? (
                  <CheckCircle2 className="h-4 w-4 shrink-0 text-green-600 mt-0.5" />
                ) : (
                  <AlertCircle className="h-4 w-4 shrink-0 text-red-600 mt-0.5" />
                )}
                <div>
                  <p className="font-medium">
                    {sqlDraftTestResult.success
                      ? `Conexión SQL verificada${sqlDraftTestResult.latencyMs != null ? ` (${sqlDraftTestResult.latencyMs}ms)` : ''}`
                      : `Diagnóstico técnico (${sqlDraftTestResult.errorCode || 'ERROR'})`}
                  </p>
                  <p>{sqlDraftTestResult.message}</p>
                </div>
              </div>
            )}
          </div>

          {/* Footer fijo con botones */}
          <DialogFooter className="border-t border-zinc-100 pt-4 flex-shrink-0 gap-2">
              <Button type="button" variant="outline" onClick={() => { resetForm(); resetSqlModalPosition(); }} disabled={testingConnection}>
                Cancelar
              </Button>
              {permissions.canExecute && (
                <Button
                  type="button"
                  variant="outline"
                  onClick={handleTestSqlDraftConnection}
                  disabled={testingSqlDraft || testingConnection}
                  data-testid="test-sql-draft-button"
                >
                  {testingSqlDraft ? (
                    <>
                      <Loader2 className="h-4 w-4 mr-2 animate-spin" />
                      Probando...
                    </>
                  ) : (
                    <>
                      <Wifi className="h-4 w-4 mr-2" />
                      Probar conexión
                    </>
                  )}
                </Button>
              )}
              <Button 
                onClick={testConnection}
                disabled={testingConnection}
                className="bg-zinc-900 text-zinc-50 hover:bg-zinc-800" 
                data-testid="submit-server-button"
              >
                {testingConnection ? (
                  <>
                    <Loader2 className="h-4 w-4 mr-2 animate-spin" />
                    Guardando...
                  </>
                ) : (
                  <>
                    <Database className="h-4 w-4 mr-2" />
                    {editingServer ? 'Guardar Cambios' : 'Guardar Servidor'}
                  </>
                )}
              </Button>
          </DialogFooter>
            </>
          )}
        </DialogContent>
      </Dialog>

      {/* Configuration Dialog */}
      <Dialog open={configDialogOpen} onOpenChange={setConfigDialogOpen}>
        <DialogContent className="max-w-4xl max-h-[80vh] overflow-hidden flex flex-col">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Settings className="h-5 w-5" />
              Configurar Filtros - {selectedServer?.name}
            </DialogTitle>
            <DialogDescription>
              Selecciona los tipos de movimiento, categorías y departamentos que deseas incluir en los análisis de inventario
            </DialogDescription>
          </DialogHeader>
          
          {loadingOptions ? (
            <div className="flex items-center justify-center py-12">
              <Loader2 className="h-8 w-8 animate-spin text-zinc-400" />
              <span className="ml-2 text-zinc-600">Cargando opciones...</span>
            </div>
          ) : filterLoadError ? (
            <div role="alert" className="flex flex-col gap-3 rounded-md border border-red-200 bg-red-50 p-4 text-red-900">
              <div className="flex items-center gap-2">
                <AlertCircle className="h-5 w-5 shrink-0" />
                <span>{filterLoadError}</span>
              </div>
              <p className="text-sm">No se reemplazaron ni eliminaron movimientos. La configuración sigue protegida.</p>
              <Button
                type="button"
                variant="outline"
                className="w-fit"
                onClick={() => selectedServer && loadFilterOptions(selectedServer.id)}
              >
                <RefreshCw className="h-4 w-4 mr-2" />
                Reintentar carga
              </Button>
            </div>
          ) : (
            <Tabs defaultValue="tipos" className="flex-1 overflow-hidden flex flex-col">
              <TabsList className="grid w-full grid-cols-3">
                <TabsTrigger value="tipos" className="flex items-center gap-2">
                  Tipos de Movimiento
                  <span className="bg-zinc-200 text-zinc-700 text-xs px-1.5 py-0.5 rounded">
                    {selectedFilters.tipos_movimiento.length}/{tiposMovimiento.length}
                  </span>
                </TabsTrigger>
                <TabsTrigger value="categorias" className="flex items-center gap-2">
                  Categorías
                  <span className="bg-zinc-200 text-zinc-700 text-xs px-1.5 py-0.5 rounded">
                    {selectedFilters.categorias.length}/{categorias.length}
                  </span>
                </TabsTrigger>
                <TabsTrigger value="departamentos" className="flex items-center gap-2">
                  Departamentos
                  <span className="bg-zinc-200 text-zinc-700 text-xs px-1.5 py-0.5 rounded">
                    {selectedFilters.departamentos.length}/{departamentos.length}
                  </span>
                </TabsTrigger>
              </TabsList>
              
              <TabsContent value="tipos" className="flex-1 overflow-auto mt-4">
                <div className="flex gap-2 mb-4">
                  <Button size="sm" variant="outline" onClick={() => selectAll('tipos_movimiento', tiposMovimiento)}>
                    Seleccionar todos
                  </Button>
                  <Button size="sm" variant="outline" onClick={() => deselectAll('tipos_movimiento')}>
                    Deseleccionar todos
                  </Button>
                </div>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-2 max-h-[400px] overflow-y-auto pr-2">
                  {tiposMovimiento.map((tipo) => (
                    <div 
                      key={tipo.codigo} 
                      className={`flex items-center space-x-3 p-3 rounded-lg border cursor-pointer transition-colors ${
                        selectedFilters.tipos_movimiento.includes(tipo.codigo)
                          ? 'bg-blue-50 border-blue-300'
                          : 'bg-white border-zinc-200 hover:border-zinc-300'
                      }`}
                      onClick={() => {
                        toggleFilter('tipos_movimiento', tipo.codigo);
                      }}
                    >
                      <Checkbox
                        checked={selectedFilters.tipos_movimiento.includes(tipo.codigo)}
                        onClick={(event) => event.stopPropagation()}
                        onCheckedChange={() => {
                          toggleFilter('tipos_movimiento', tipo.codigo);
                        }}
                      />
                      <div className="flex-1">
                        <div className="flex items-center gap-2">
                          <span className="font-mono text-sm bg-zinc-100 px-2 py-0.5 rounded">
                            {tipo.codigo}
                          </span>
                          <span className={`text-xs px-1.5 py-0.5 rounded ${
                            (tipo.tipo === '+' || tipo.tipo === 'EN') ? 'bg-green-100 text-green-700' : 'bg-red-100 text-red-700'
                          }`}>
                            {(tipo.tipo === '+' || tipo.tipo === 'EN') ? 'Entrada' : 'Salida'}
                          </span>
                        </div>
                        <p className="text-sm text-zinc-700 mt-1">{tipo.descripcion}</p>
                      </div>
                    </div>
                  ))}
                </div>
              </TabsContent>
              
              <TabsContent value="categorias" className="flex-1 overflow-auto mt-4">
                <div className="flex gap-2 mb-4">
                  <Button size="sm" variant="outline" onClick={() => selectAll('categorias', categorias)}>
                    Seleccionar todos
                  </Button>
                  <Button size="sm" variant="outline" onClick={() => deselectAll('categorias')}>
                    Deseleccionar todos
                  </Button>
                </div>
                <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2 max-h-[400px] overflow-y-auto pr-2">
                  {categorias.map((cat) => (
                    <div 
                      key={cat.codigo} 
                      className={`flex items-center space-x-3 p-3 rounded-lg border cursor-pointer transition-colors ${
                        selectedFilters.categorias.includes(cat.codigo)
                          ? 'bg-green-50 border-green-300'
                          : 'bg-white border-zinc-200 hover:border-zinc-300'
                      }`}
                      onClick={() => toggleFilter('categorias', cat.codigo)}
                    >
                      <Checkbox 
                        checked={selectedFilters.categorias.includes(cat.codigo)}
                        onCheckedChange={() => toggleFilter('categorias', cat.codigo)}
                      />
                      <div className="flex-1">
                        <span className="font-mono text-xs bg-zinc-100 px-2 py-0.5 rounded">
                          {cat.codigo}
                        </span>
                        <p className="text-sm text-zinc-700 mt-1">{cat.descripcion}</p>
                      </div>
                    </div>
                  ))}
                </div>
              </TabsContent>
              
              <TabsContent value="departamentos" className="flex-1 overflow-auto mt-4">
                <div className="flex gap-2 mb-4">
                  <Button size="sm" variant="outline" onClick={() => selectAll('departamentos', departamentos)}>
                    Seleccionar todos
                  </Button>
                  <Button size="sm" variant="outline" onClick={() => deselectAll('departamentos')}>
                    Deseleccionar todos
                  </Button>
                </div>
                <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2 max-h-[400px] overflow-y-auto pr-2">
                  {departamentos.map((dept) => (
                    <div 
                      key={dept.codigo} 
                      className={`flex items-center space-x-3 p-3 rounded-lg border cursor-pointer transition-colors ${
                        selectedFilters.departamentos.includes(dept.codigo)
                          ? 'bg-purple-50 border-purple-300'
                          : 'bg-white border-zinc-200 hover:border-zinc-300'
                      }`}
                      onClick={() => toggleFilter('departamentos', dept.codigo)}
                    >
                      <Checkbox 
                        checked={selectedFilters.departamentos.includes(dept.codigo)}
                        onCheckedChange={() => toggleFilter('departamentos', dept.codigo)}
                      />
                      <div className="flex-1">
                        <span className="font-mono text-xs bg-zinc-100 px-2 py-0.5 rounded">
                          {dept.codigo}
                        </span>
                        <p className="text-sm text-zinc-700 mt-1">{dept.descripcion}</p>
                      </div>
                    </div>
                  ))}
                </div>
              </TabsContent>
            </Tabs>
          )}

          <DialogFooter className="mt-4 pt-4 border-t">
            <div className="flex items-center justify-between w-full">
              <div className="text-sm text-zinc-600">
                <span className="font-medium">Resumen:</span>
                <span className="ml-2">{selectedFilters.tipos_movimiento.length} tipos</span>
                <span className="mx-1">•</span>
                <span>{selectedFilters.categorias.length} categorías</span>
                <span className="mx-1">•</span>
                <span>{selectedFilters.departamentos.length} departamentos</span>
              </div>
              <div className="flex gap-2">
                <Button type="button" variant="outline" onClick={() => setConfigDialogOpen(false)}>
                  Cancelar
                </Button>
                <Button 
                  onClick={saveFilters}
                  disabled={!persistedFiltersSnapshot || Boolean(filterLoadError) || loadingOptions || savingFilters}
                  className="bg-zinc-900 text-zinc-50 hover:bg-zinc-800"
                  data-testid="save-filters-button"
                >
                  {savingFilters ? <Loader2 className="h-4 w-4 mr-2 animate-spin" /> : <Check className="h-4 w-4 mr-2" />}
                  {savingFilters ? 'Guardando...' : 'Guardar Configuración'}
                </Button>
              </div>
            </div>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Dialog de Configuración de Sucursales Visibles */}
      <Dialog open={sucursalesConfigOpen} onOpenChange={setSucursalesConfigOpen}>
        <DialogContent className="max-w-2xl max-h-[80vh] overflow-hidden flex flex-col">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Building2 className="h-5 w-5" />
              Sucursales Visibles - {serverForSucursales?.name}
            </DialogTitle>
            <DialogDescription>
              Configura qué sucursales aparecerán en tableros, filtros y reportes operativos.
              Las sucursales no marcadas seguirán existiendo pero no aparecerán en operaciones.
            </DialogDescription>
          </DialogHeader>
          
          <div className="flex-1 overflow-auto">
            {/* Botón de sincronizar */}
            <div className="flex items-center justify-between mb-4 pb-4 border-b">
              <div className="text-sm text-zinc-500">
                {sucursalesConfig.length > 0 
                  ? `${sucursalesConfig.filter(s => s.visible_en_operaciones).length} de ${sucursalesConfig.length} sucursales visibles`
                  : 'Sin configuración - Todas las sucursales están visibles'
                }
              </div>
              <Button
                variant="outline"
                size="sm"
                onClick={syncSucursalesFromSQL}
                disabled={syncingSucursales}
                className="border-blue-200 text-blue-700 hover:bg-blue-50"
              >
                {syncingSucursales ? (
                  <Loader2 className="h-4 w-4 mr-2 animate-spin" />
                ) : (
                  <RefreshCw className="h-4 w-4 mr-2" />
                )}
                Sincronizar desde SQL
              </Button>
            </div>
            
            {/* Loading */}
            {loadingSucursalesConfig && (
              <div className="flex items-center justify-center py-12">
                <Loader2 className="h-8 w-8 animate-spin text-zinc-400" />
              </div>
            )}
            
            {/* Sin configuración */}
            {!loadingSucursalesConfig && sucursalesConfig.length === 0 && (
              <div className="text-center py-12">
                <Building2 className="h-12 w-12 mx-auto text-zinc-300 mb-4" />
                <h3 className="font-medium text-zinc-900 mb-2">Sin configuración de sucursales</h3>
                <p className="text-sm text-zinc-500 mb-4">
                  Actualmente todas las sucursales de este servidor son visibles en operaciones.
                  <br />
                  Haz clic en &quot;Sincronizar desde SQL&quot; para cargar las sucursales y configurar su visibilidad.
                </p>
              </div>
            )}
            
            {/* Lista de sucursales */}
            {!loadingSucursalesConfig && sucursalesConfig.length > 0 && (
              <div className="space-y-2">
                {sucursalesConfig.map((sucursal, index) => (
                  <div 
                    key={sucursal.sucursal_origen_id}
                    className={`flex items-center justify-between p-3 rounded-lg border transition-colors ${
                      sucursal.visible_en_operaciones 
                        ? 'bg-green-50 border-green-200' 
                        : 'bg-zinc-50 border-zinc-200'
                    }`}
                  >
                    <div className="flex items-center gap-3">
                      <div className="text-zinc-400 cursor-move">
                        <GripVertical className="h-4 w-4" />
                      </div>
                      <div>
                        <div className="font-medium text-sm">
                          {sucursal.nombre_visible || sucursal.sucursal_nombre}
                        </div>
                        <div className="text-xs text-zinc-500">
                          ID: {sucursal.sucursal_origen_id}
                          {sucursal.nombre_visible && (
                            <span className="ml-2 text-zinc-400">
                              (Original: {sucursal.sucursal_nombre})
                            </span>
                          )}
                        </div>
                      </div>
                    </div>
                    
                    <div className="flex items-center gap-3">
                      <span className={`text-xs font-medium ${
                        sucursal.visible_en_operaciones ? 'text-green-700' : 'text-zinc-500'
                      }`}>
                        {sucursal.visible_en_operaciones ? 'Visible' : 'Oculta'}
                      </span>
                      <button
                        onClick={() => toggleSucursalVisibility(sucursal.sucursal_origen_id, sucursal.visible_en_operaciones)}
                        className={`relative inline-flex h-6 w-11 items-center rounded-full transition-colors ${
                          sucursal.visible_en_operaciones ? 'bg-green-500' : 'bg-zinc-300'
                        }`}
                      >
                        <span
                          className={`inline-block h-5 w-5 transform rounded-full bg-white shadow transition-transform ${
                            sucursal.visible_en_operaciones ? 'translate-x-5' : 'translate-x-0.5'
                          }`}
                        />
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
          
          <DialogFooter className="border-t pt-4">
            <div className="flex items-center justify-between w-full">
              <div className="text-xs text-zinc-500">
                Los cambios se aplican inmediatamente
              </div>
              <Button variant="outline" onClick={() => setSucursalesConfigOpen(false)}>
                Cerrar
              </Button>
            </div>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Query Configuration Wizard */}
      <QueryConfigWizard
        open={queryWizardOpen}
        onClose={() => setQueryWizardOpen(false)}
        server={selectedServer}
        onComplete={() => loadServers()}
      />

      {/* Universal Query Tester - Herramienta agnóstica */}
      {/* FASE API-UQT1: Soporta connectionType 'sql' (servidores SQL) y 'api' (conexiones API) */}
      <UniversalQueryTester
        open={universalTestOpen}
        onClose={() => setUniversalTestOpen(false)}
        server={serverForUniversalTest}
        connectionType={universalTestConnectionType}
      />

      {/* Modal para crear nuevo tipo de sistema */}
      <Dialog
        open={nuevoSistemaModalOpen}
        onOpenChange={(open) => {
          setNuevoSistemaModalOpen(open);
          if (!open) setNuevoSistemaError(null);
        }}
      >
        <DialogContent className="sm:max-w-md" data-testid="nuevo-sistema-dialog">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Plus className="h-5 w-5" />
              Nuevo Tipo de Sistema ({nuevoSistemaContext === 'api' ? 'Conexión API' : 'Servidor SQL'})
            </DialogTitle>
            <DialogDescription>
              {permisosSistemas.puede_crear 
                ? `Crear un nuevo tipo de sistema que se seleccionará automáticamente en el formulario de ${nuevoSistemaContext === 'api' ? 'Conexión API' : 'Servidor SQL'}.`
                : 'Solicitar un nuevo tipo de sistema. Quedará pendiente de autorización.'
              }
            </DialogDescription>
          </DialogHeader>

          <div className="space-y-4 py-4">
            <div className="space-y-2">
              <Label htmlFor="nuevo_sistema_desc">Nombre / Descripción</Label>
              <Input
                id="nuevo_sistema_desc"
                value={nuevoSistemaDescripcion}
                onChange={(e) => {
                  setNuevoSistemaDescripcion(e.target.value);
                  if (nuevoSistemaError) setNuevoSistemaError(null);
                }}
                placeholder="Ej: Soft Enterprise"
                disabled={creandoSistema}
                data-testid="nuevo-sistema-input"
              />
            </div>

            {nuevoSistemaError && (
              <div
                role="alert"
                className="rounded-md border border-red-200 bg-red-50 p-3 text-xs text-red-800 flex items-start gap-2"
                data-testid="nuevo-sistema-error"
              >
                <AlertCircle className="h-4 w-4 shrink-0 text-red-600 mt-0.5" />
                <span>{nuevoSistemaError}</span>
              </div>
            )}

            {!permisosSistemas.puede_crear && (
              <div className="bg-amber-50 border border-amber-200 rounded-md p-3 text-sm text-amber-800">
                <strong>Nota:</strong> No tiene permisos para crear sistemas directamente. 
                Su solicitud será enviada para autorización.
              </div>
            )}
          </div>

          <DialogFooter className="gap-2">
            <Button 
              variant="outline" 
              onClick={() => {
                setNuevoSistemaModalOpen(false);
                setNuevoSistemaDescripcion('');
                setNuevoSistemaError(null);
              }}
              disabled={creandoSistema}
            >
              Cancelar
            </Button>
            <Button 
              onClick={handleCrearNuevoSistema}
              disabled={creandoSistema || !nuevoSistemaDescripcion.trim()}
              data-testid="crear-sistema-btn"
            >
              {creandoSistema ? (
                <>
                  <Loader2 className="h-4 w-4 mr-2 animate-spin" />
                  Procesando...
                </>
              ) : permisosSistemas.puede_crear ? (
                'Crear Sistema'
              ) : (
                'Solicitar'
              )}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Confirmación accesible de eliminación (reemplaza window.confirm) */}
      <AlertDialog
        open={Boolean(deleteConfirmTarget)}
        onOpenChange={(open) => {
          if (!open && !deletingTarget) {
            setDeleteConfirmTarget(null);
          }
        }}
      >
        <AlertDialogContent data-testid="delete-confirm-dialog">
          <AlertDialogHeader>
            <AlertDialogTitle className="flex items-center gap-2 text-red-700">
              <AlertTriangle className="h-5 w-5 shrink-0" />
              Confirmar eliminación de conexión
            </AlertDialogTitle>
            <AlertDialogDescription>
              ¿Seguro que deseas eliminar la conexión{' '}
              <strong className="text-zinc-900">{deleteConfirmTarget?.name}</strong>?{' '}
              {deleteConfirmTarget?.type === 'sql'
                ? 'La conexión se desactivará de forma segura en EDARSAHUB SQL (soft delete) sin borrar históricos.'
                : 'Esta acción retirará la conexión del inventario activo.'}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deletingTarget} data-testid="delete-cancel-button">
              Cancelar
            </AlertDialogCancel>
            <AlertDialogAction
              disabled={deletingTarget}
              onClick={(event) => {
                event.preventDefault();
                confirmDeleteConnection();
              }}
              className="bg-red-600 text-white hover:bg-red-700"
              data-testid="delete-confirm-button"
            >
              {deletingTarget ? (
                <>
                  <Loader2 className="h-4 w-4 mr-2 animate-spin" />
                  Eliminando...
                </>
              ) : (
                'Sí, eliminar conexión'
              )}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
};

export default Servidores;
