import logger from '../services/logger';
// FASE AUTH-SECURITY-01 / FASE 4.1: getToken eliminado, auth viaja en cookie httpOnly
import { useEffect, useState, useCallback, useMemo } from 'react';
import api from '@/lib/api';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter, DialogDescription } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Badge } from '@/components/ui/badge';
import { Checkbox } from '@/components/ui/checkbox';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Plus, Trash2, User, Shield, Eye, Settings, Server, Building2, Warehouse, Edit, Key, Lock, CheckCircle2, XCircle, RefreshCw, Layers, X, Check, Mail, Phone, Clock, ExternalLink, Search, ChevronDown, ChevronUp, FileText, AlertTriangle, ShieldAlert, FolderTree, Briefcase, Info, RotateCcw } from 'lucide-react';
import { toast } from 'sonner';
// FASE 12: Componente de Bitácora RBAC (solo lectura)
import BitacoraRBAC from '@/components/admin/BitacoraRBAC';
// FASE 6: Utilidades de estilo para evitar ternarios anidados
import { getRoleBgClass, getNivelAprobacionClass, getNivelAprobacionDesc } from '../utils/styleHelpers';
import { PasswordInput, PasswordRules, isPasswordPolicySatisfied } from '@/components/auth/PasswordControls';


const Usuarios = () => {
  // RBAC canónico para visibilidad de tabs: fuente primaria /auth/me/effective-permissions
  const [effectivePermissions, setEffectivePermissions] = useState(null);
  const [effectivePermissionsLoading, setEffectivePermissionsLoading] = useState(true);

  // ============= ESTADOS USUARIOS =============
  const [users, setUsers] = useState([]);
  const [servers, setServers] = useState([]);
  const [loading, setLoading] = useState(true);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [permissionsDialogOpen, setPermissionsDialogOpen] = useState(false);
  const [selectedUser, setSelectedUser] = useState(null);
  // Estados explícitos de catálogos por servidor: idle | loading | loaded | empty | unauthorized | error
  const [sucursalesCatalog, setSucursalesCatalog] = useState({});
  const [almacenesCatalog, setAlmacenesCatalog] = useState({});
  const [departamentosCatalog, setDepartamentosCatalog] = useState({});
  const [scopeCatalogMeta, setScopeCatalogMeta] = useState({
    source: 'legacy',
    status: 'idle',
    httpStatus: null,
    errorMessage: '',
    grupos: [],
    corporativos: [],
    empresas: [],
    serverRelations: {},
  });
  const [permissionsViewMode, setPermissionsViewMode] = useState('servidor');
  const [permissionsSearch, setPermissionsSearch] = useState('');
  const [savingPermissions, setSavingPermissions] = useState(false);
  const [permissionsSaveError, setPermissionsSaveError] = useState('');
  const [confirmPermissionsSave, setConfirmPermissionsSave] = useState(false);
  const [permissionsInitialSnapshot, setPermissionsInitialSnapshot] = useState({
    allowed_servers: [],
    allowed_sucursales: {},
    allowed_warehouses: {},
  });

  // ============= ESTADOS ROLES =============
  const [roles, setRoles] = useState([]);
  const [modulos, setModulos] = useState([]);
  const [rolesLoading, setRolesLoading] = useState(true);
  const [roleDialogOpen, setRoleDialogOpen] = useState(false);
  const [editingRole, setEditingRole] = useState(null);
  const [roleFormData, setRoleFormData] = useState({
    nombre: '',
    descripcion: '',
    permisos: []
  });

  // ============= ESTADOS VISTA EXPANDIR/CONTRAER =============
  const [usersExpanded, setUsersExpanded] = useState(true);
  const [rolesExpanded, setRolesExpanded] = useState(true);

  // ============= ESTADOS BÚSQUEDA =============
  const [searchUsers, setSearchUsers] = useState('');
  const [searchRoles, setSearchRoles] = useState('');
  // P0 USUARIOS: mostrar/ocultar inactivos (default: ocultos)
  const [showInactive, setShowInactive] = useState(false);

  // ============= ESTADOS PERMISOS CATÁLOGOS =============
  const [usuariosCatalogos, setUsuariosCatalogos] = useState([]);
  const [catalogosDisponibles, setCatalogosDisponibles] = useState([]);
  const [modalPermisosCatalogos, setModalPermisosCatalogos] = useState(false);
  const [usuarioSeleccionadoCat, setUsuarioSeleccionadoCat] = useState(null);
  const [formPermisosCat, setFormPermisosCat] = useState({
    catalogos_permitidos: [],
    puede_solicitar: true,
    puede_autorizar: false,
    puede_liberar: false
  });
  const [savingPermisosCat, setSavingPermisosCat] = useState(false);

  // ============= ESTADOS ESTRUCTURA =============
  const [estructuraData, setEstructuraData] = useState(null);
  const [mapeoData, setMapeoData] = useState(null);
  const [estructuraLoading, setEstructuraLoading] = useState(false);

  // ============= ESTADOS PROVEEDORES =============
  const [proveedores, setProveedores] = useState([]);
  const [filtroProveedores, setFiltroProveedores] = useState('all');
  const [searchProveedores, setSearchProveedores] = useState('');
  const [modalProveedor, setModalProveedor] = useState(false);
  const [proveedorSeleccionado, setProveedorSeleccionado] = useState(null);
  const [sucursalesProveedor, setSucursalesProveedor] = useState([]);
  const [savingProveedor, setSavingProveedor] = useState(false);

  // ============= ESTADOS FORMULARIO USUARIOS =============
  const [formData, setFormData] = useState({
    name: '',
    email: '',
    password: '',
    role: 'Usuario',
    sucursales: []
  });

  const [editMode, setEditMode] = useState(false);
  const [editUserId, setEditUserId] = useState(null);
  const [dialogIntent, setDialogIntent] = useState('create'); // 'create' | 'edit' | 'reactivate'
  const [selectedEmpresasIds, setSelectedEmpresasIds] = useState([]);
  const [activationReadinessError, setActivationReadinessError] = useState(null);
  const [savingUser, setSavingUser] = useState(false);
  const [togglingUserId, setTogglingUserId] = useState(null);
  const [activeTab, setActiveTab] = useState('usuarios');
  const [loadedSecondaryTabs, setLoadedSecondaryTabs] = useState({ roles: false, permisosCatalogos: false });

  const [permissionsData, setPermissionsData] = useState({
    allowed_servers: [],
    allowed_sucursales: {},
    allowed_warehouses: {}
  });

  const loadUsers = useCallback(async () => {
    try {
      // SQL-FIRST: Usuarios desde EDARSAHUB SQL.
      // incluir_inactivos=true para poder mostrar/reactivar usuarios inactivos
      // (el filtrado visual lo controla el checkbox "Mostrar inactivos").
      const response = await api.get('/admin-sql/users?incluir_inactivos=true');
      setUsers(Array.isArray(response.data) ? response.data : []);
    } catch (error) {
      toast.error('Error al cargar usuarios');
      setUsers([]);
    } finally {
      setLoading(false);
    }
  }, []);

  // P0 USUARIOS (SEC_RBAC G1 + Frente 2/3): activar/desactivar usuario con bloqueo anti-doble-clic,
  // actualización local y apertura automática del diálogo integrado de reactivación ante HTTP 409.
  const handleToggleActivo = useCallback(async (user) => {
    if (togglingUserId && String(togglingUserId) === String(user.id)) return;
    const accion = user.active ? 'inactivar' : 'activar';
    setTogglingUserId(user.id);
    try {
      const { data } = await api.patch(`/admin-sql/users/${user.id}/toggle-activo`);
      const nextActive = Boolean(data?.active);
      setUsers((prev) =>
        prev.map((u) =>
          String(u.id) === String(user.id) ? { ...u, active: nextActive, activo: nextActive } : u
        )
      );
      if (nextActive) {
        toast.success('Usuario activado correctamente');
      } else {
        const ses = data?.sesiones_revocadas || 0;
        toast.success(`Usuario inactivado${ses ? ` · ${ses} sesión(es) cerrada(s)` : ''}`);
      }
    } catch (error) {
      const status = error?.response?.status;
      const detail = error?.response?.data?.detail;
      if (
        !user.active &&
        status === 409 &&
        detail &&
        typeof detail === 'object' &&
        detail.code === 'USER_ACTIVATION_REQUIREMENTS_NOT_MET'
      ) {
        toast.error(detail.message || 'Faltan requisitos de RBAC o alcance para activar este usuario.');
        setDialogIntent('reactivate');
        setEditMode(true);
        setEditUserId(user.id);
        setSelectedUser(user);
        setFormData({
          name: user.name || '',
          email: user.email || '',
          password: '',
          role: user.role || 'Usuario',
          sucursales: user.sucursales || []
        });
        setSelectedEmpresasIds(Array.isArray(user.empresas_ids) ? user.empresas_ids : []);
        const normalized = normalizeScopeSnapshot({
          allowed_servers: user.allowed_servers || [],
          allowed_sucursales: user.allowed_sucursales || {},
          allowed_warehouses: user.allowed_warehouses || {},
        });
        setPermissionsData(normalized);
        setPermissionsInitialSnapshot(normalized);
        setActivationReadinessError(detail);
        setDialogOpen(true);
        if (scopeCatalogMeta.status !== 'loaded') {
          loadAdminScopeCatalog();
        }
        return;
      }
      const msg = extractApiErrorDetail(error, `No se pudo ${accion} el usuario`);
      toast.error(msg);
    } finally {
      setTogglingUserId(null);
    }
  }, [togglingUserId, scopeCatalogMeta.status]);

  const loadServers = useCallback(async () => {
    try {
      // SQL-FIRST: Servidores desde EDARSAHUB SQL
      const response = await api.get('/admin-sql/servers');
      const data = Array.isArray(response.data) ? response.data : [];
      setServers(data);
    } catch (error) {
      logger.error('Error loading servers:', error);
      setServers([]);
    }
  }, []);

  // ============= FUNCIONES ESTRUCTURA =============
  const loadEstructura = useCallback(async () => {
    setEstructuraLoading(true);
    try {
      const [estructuraRes, mapeoRes] = await Promise.all([
        api.get('/sistema/estructura-organizacional'),
        api.get('/sistema/mapeo-servidores')
      ]);

      setEstructuraData(estructuraRes.data);
      setMapeoData(mapeoRes.data);
    } catch (error) {
      logger.error('Error cargando estructura organizacional:', error);
    } finally {
      setEstructuraLoading(false);
    }
  }, []);

  useEffect(() => {
    let mounted = true;

    const loadEffectivePermissions = async () => {
      setEffectivePermissionsLoading(true);
      try {
        const response = await api.get('/auth/me/effective-permissions');
        if (mounted) {
          setEffectivePermissions(response.data || {});
        }
      } catch (error) {
        logger.error('Error cargando permisos efectivos:', error);
        if (mounted) {
          setEffectivePermissions({});
        }
      } finally {
        if (mounted) {
          setEffectivePermissionsLoading(false);
        }
      }
    };

    loadEffectivePermissions();

    return () => {
      mounted = false;
    };
  }, []);

  useEffect(() => {
    // Frente 3 Rendimiento: cargar solo catálogos críticos del tab inicial ("usuarios").
    // Se elimina el GET muerto /portal/admin/all-suppliers y se difieren modulos y permisos-catalogos por tab.
    loadUsers();
    loadServers();
    loadRoles();
  }, [loadUsers, loadServers]);

  const handleTabChange = (nextTab) => {
    setActiveTab(nextTab);
    if (nextTab === 'roles' && !loadedSecondaryTabs.roles) {
      setLoadedSecondaryTabs((prev) => ({ ...prev, roles: true }));
      loadModulos();
    } else if (nextTab === 'permisos-catalogos' && !loadedSecondaryTabs.permisosCatalogos) {
      setLoadedSecondaryTabs((prev) => ({ ...prev, permisosCatalogos: true }));
      loadUsuariosCatalogos();
      loadCatalogosDisponibles();
    } else if (nextTab === 'estructura' && !estructuraData && !estructuraLoading) {
      loadEstructura();
    }
  };

  // ============= FUNCIONES PROVEEDORES =============
  const loadProveedores = async () => {
    try {
      const response = await api.get('/portal/admin/all-suppliers');
      setProveedores(response.data || []);
    } catch (error) {
      logger.error('Error cargando proveedores:', error);
    }
  };

  const proveedoresFiltrados = proveedores
    .filter(s => filtroProveedores === 'all' || s.status === filtroProveedores)
    .filter(s =>
      s.rfc?.toLowerCase().includes(searchProveedores.toLowerCase()) ||
      s.razon_social?.toLowerCase().includes(searchProveedores.toLowerCase()) ||
      s.email?.toLowerCase().includes(searchProveedores.toLowerCase())
    );

  const proveedoresPendientesCount = proveedores.filter(s => s.status === 'pending').length;

  const handleAprobarProveedor = async () => {
    if (!proveedorSeleccionado) return;

    setSavingProveedor(true);
    try {
      await api.post('/portal/admin/approve-supplier', {
        supplier_id: proveedorSeleccionado.id,
        action: 'approve',
        sucursales: sucursalesProveedor,
        approved_by: 'admin'
      });

      toast.success(`Proveedor ${proveedorSeleccionado.rfc} aprobado`);
      loadProveedores();
      setModalProveedor(false);
      setProveedorSeleccionado(null);
      setSucursalesProveedor([]);
    } catch (error) {
      toast.error(error.response?.data?.detail || 'Error de conexión');
    } finally {
      setSavingProveedor(false);
    }
  };

  const handleRechazarProveedor = async (supplier) => {
    if (!confirm(`¿Rechazar proveedor ${supplier.rfc}?`)) return;

    try {
      await api.post('/portal/admin/approve-supplier', {
        supplier_id: supplier.id,
        action: 'reject',
        notes: 'Rechazado por administrador',
        approved_by: 'admin'
      });

      toast.success(`Proveedor ${supplier.rfc} rechazado`);
      loadProveedores();
    } catch (error) {
      toast.error(error.response?.data?.detail || 'Error de conexión');
    }
  };

  const openProveedorModal = (supplier) => {
    setProveedorSeleccionado(supplier);
    setSucursalesProveedor(supplier.sucursales_asignadas || []);
    setModalProveedor(true);
  };

  const formatDateProv = (dateStr) => {
    if (!dateStr) return '-';
    return new Date(dateStr).toLocaleDateString('es-MX', {
      day: '2-digit',
      month: 'short',
      year: 'numeric'
    });
  };

  const getProveedorStatusBadge = (status) => {
    const styles = {
      pending: { bg: 'bg-yellow-100', text: 'text-yellow-700', label: 'Pendiente' },
      approved: { bg: 'bg-green-100', text: 'text-green-700', label: 'Aprobado' },
      rejected: { bg: 'bg-red-100', text: 'text-red-700', label: 'Rechazado' },
      suspended: { bg: 'bg-gray-100', text: 'text-gray-700', label: 'Suspendido' }
    };
    const s = styles[status] || styles.pending;
    return <span className={`px-2 py-1 rounded text-xs font-medium ${s.bg} ${s.text}`}>{s.label}</span>;
  };

  // ============= FUNCIONES PERMISOS CATÁLOGOS =============
  const loadUsuariosCatalogos = async () => {
    try {
      // SQL-FIRST: Usuarios asignables desde EDARSAHUB SQL
      const response = await api.get('/admin-sql/usuarios-asignables');
      setUsuariosCatalogos(Array.isArray(response.data) ? response.data : []);
    } catch (error) {
      logger.error('Error cargando usuarios para catálogos:', error);
    }
  };

  const loadCatalogosDisponibles = async () => {
    try {
      // SQL-FIRST: Catálogos desde EDARSAHUB SQL
      const response = await api.get('/admin-sql/catalogos-disponibles');
      setCatalogosDisponibles(Array.isArray(response.data) ? response.data : []);
    } catch (error) {
      logger.error('Error cargando catálogos:', error);
    }
  };

  const handleAbrirPermisosCatalogos = (usuario) => {
    setUsuarioSeleccionadoCat(usuario);
    setFormPermisosCat({
      catalogos_permitidos: (usuario.permisos_catalogos || []).map(String),
      puede_solicitar: usuario.puede_solicitar || false,
      puede_autorizar: usuario.puede_autorizar || false,
      puede_liberar: usuario.puede_liberar || false
    });
    setModalPermisosCatalogos(true);
  };

  const handleGuardarPermisosCatalogos = async () => {
    setSavingPermisosCat(true);
    try {
      // SQL-FIRST: Guardar permisos en EDARSAHUB SQL
      await api.post('/admin-sql/permisos-catalogos', {
        user_id: usuarioSeleccionadoCat.id,
        ...formPermisosCat
      });

      toast.success('Permisos asignados correctamente');
      setModalPermisosCatalogos(false);
      loadUsuariosCatalogos();
    } catch (error) {
      toast.error('Error al guardar permisos');
    } finally {
      setSavingPermisosCat(false);
    }
  };

  const handleConfigurarNiveles = async (catalogoId, niveles) => {
    const nivel = Number(niveles);
    if (!Number.isInteger(nivel) || nivel < 1 || nivel > 3) {
      toast.error('Seleccione entre 1 y 3 niveles de aprobación');
      return;
    }
    try {
      await api.put(`/sistema/catalogos/${encodeURIComponent(catalogoId)}/niveles`, {
        niveles_aprobacion: nivel,
      });
      toast.success(`Niveles de aprobación actualizados a ${nivel}`);
      await loadCatalogosDisponibles();
    } catch (error) {
      const code = error?.response?.status;
      const detail = error?.response?.data?.detail;
      const message = typeof detail === 'string' ? detail : detail?.message;
      toast.error(code === 403
        ? 'No tiene el permiso RBAC_ADMIN para configurar niveles'
        : message || 'No se pudieron guardar los niveles; la configuración anterior se conserva');
      await loadCatalogosDisponibles();
    }
  };

  // ============= FUNCIONES ROLES =============
  const loadRoles = async () => {
    setRolesLoading(true);
    try {
      // SQL-FIRST: Roles desde EDARSAHUB SQL
      const response = await api.get('/admin-sql/roles');
      const rolesData = Array.isArray(response.data) ? response.data : [];
      setRoles(rolesData.map(role => ({
        ...role,
        permisos: (role.permisos || [])
          .filter((permiso) =>
            permiso &&
            permiso.modulo_id != null &&
            permiso.accion_id != null
          )
          .map((permiso) => ({
            modulo_id: String(permiso.modulo_id),
            accion_id: Number(permiso.accion_id),
            accion_codigo: permiso.accion_codigo || ''
          }))
      })));
    } catch (error) {
      logger.error('Error loading roles:', error);
      setRoles([]);
    } finally {
      setRolesLoading(false);
    }
  };

  const loadModulos = async () => {
    try {
      // SQL-FIRST: Módulos desde EDARSAHUB SQL
      const response = await api.get('/admin-sql/roles/modulos');
      const modulosData = Array.isArray(response.data) ? response.data : [];
      const uniqueModulos = Array.from(
        new Map(modulosData.map(modulo => [String(modulo.id), { ...modulo, id: String(modulo.id) }])).values()
      );
      setModulos(uniqueModulos);
    } catch (error) {
      logger.error('Error loading modulos:', error);
      setModulos([]);
    }
  };

  const openRoleDialog = (role = null) => {
    if (role) {
      setEditingRole(role);
      setRoleFormData({
        nombre: role.nombre,
        descripcion: role.descripcion || '',
        permisos: (role.permisos || [])
          .filter((permiso) =>
            permiso &&
            permiso.modulo_id != null &&
            permiso.accion_id != null
          )
          .map((permiso) => ({
            modulo_id: String(permiso.modulo_id),
            accion_id: Number(permiso.accion_id),
            accion_codigo: permiso.accion_codigo || ''
          }))
      });
    } else {
      setEditingRole(null);
      setRoleFormData({
        nombre: '',
        descripcion: '',
        permisos: []
      });
    }
    setRoleDialogOpen(true);
  };

  const handleRoleSubmit = async (e) => {
    e.preventDefault();
    try {
      if (editingRole && !canEditRoles()) {
        toast.error('No tiene permiso efectivo para editar roles');
        return;
      }
      if (!editingRole && !canCreateRoles()) {
        toast.error('No tiene permiso efectivo para crear roles');
        return;
      }
      if (editingRole) {
        await api.put(`/admin-sql/roles/${editingRole.id}`, roleFormData);
        toast.success('Rol actualizado');
      } else {
        const createdRoleName = (roleFormData.nombre || '').trim();
        await api.post('/admin-sql/roles', roleFormData);
        toast.success('Rol creado');
        if (dialogOpen && createdRoleName) {
          setFormData((prev) => ({ ...prev, role: createdRoleName }));
        }
      }
      setRoleDialogOpen(false);
      await loadRoles();
    } catch (error) {
      toast.error(error.response?.data?.detail || 'Error al guardar rol');
    }
  };

  const handleDeleteRole = async (roleId) => {
    if (!canDeleteRoles()) {
      toast.error('No tiene permiso efectivo para eliminar roles');
      return;
    }
    if (!window.confirm('¿Estás seguro de eliminar este rol?')) return;
    try {
      await api.delete(`/admin-sql/roles/${roleId}`);
      toast.success('Rol eliminado');
      loadRoles();
    } catch (error) {
      toast.error(error.response?.data?.detail || 'Error al eliminar rol');
    }
  };

  const hasRolePermission = (moduloId, accionId) => {
    return (roleFormData.permisos || []).some(
      (permiso) =>
        String(permiso.modulo_id) === String(moduloId) &&
        Number(permiso.accion_id) === Number(accionId)
    );
  };

  const togglePermiso = (modulo, accion) => {
    const moduloId = String(modulo.id);
    const accionId = Number(accion.accion_id);

    const exists = hasRolePermission(moduloId, accionId);

    const permisos = exists
      ? (roleFormData.permisos || []).filter(
          (permiso) =>
            !(
              String(permiso.modulo_id) === moduloId &&
              Number(permiso.accion_id) === accionId
            )
        )
      : [
          ...(roleFormData.permisos || []),
          {
            modulo_id: moduloId,
            accion_id: accionId,
            accion_codigo: accion.accion_codigo || ''
          }
        ];

    setRoleFormData({
      ...roleFormData,
      permisos
    });
  };

  // ============= FUNCIONES USUARIOS (P0 ALCANCE OPERATIVO) =============
  const extractApiErrorDetail = (error, fallbackMessage) => {
    const detail = error?.response?.data?.detail;
    if (typeof detail === 'string' && detail.trim()) {
      return detail.trim();
    }
    if (detail && typeof detail === 'object') {
      const base = detail.message || fallbackMessage;
      const blocked = Array.isArray(detail.blocked_keys) && detail.blocked_keys.length
        ? ` (campos bloqueados: ${detail.blocked_keys.join(', ')})`
        : '';
      const unknown = Array.isArray(detail.unknown_keys) && detail.unknown_keys.length
        ? ` (campos no soportados: ${detail.unknown_keys.join(', ')})`
        : '';
      const missing = Array.isArray(detail.missing_requirements) && detail.missing_requirements.length
        ? ` (${detail.missing_requirements.map((item) => item.label || item.message || item.code).join(' · ')})`
        : '';
      return `${base}${blocked}${unknown}${missing}`;
    }
    return fallbackMessage;
  };

  const formatPermissionsSaveError = (error) => {
    const status = error?.response?.status;
    const detailMsg = extractApiErrorDetail(error, '');
    if (status === 401) {
      return 'Su sesión expiró o no está autenticada. Inicie sesión nuevamente.';
    }
    if (status === 403) {
      return detailMsg || 'No tiene autorización RBAC efectiva para modificar el alcance de este usuario.';
    }
    if (status === 404) {
      return detailMsg || 'El usuario o recurso ya no existe o está inactivo. Actualice la pantalla.';
    }
    if (status === 400 || status === 422) {
      return detailMsg || 'Los permisos enviados no son válidos. Revise la selección e intente nuevamente.';
    }
    if (status >= 500) {
      return detailMsg
        ? `Error del servidor al guardar permisos: ${detailMsg}`
        : 'Error interno en SQL Server al guardar permisos. No se aplicaron cambios parciales; intente nuevamente.';
    }
    return detailMsg || 'No se pudieron guardar los permisos por un error de conexión. Intente nuevamente.';
  };

  const normalizeScopeSnapshot = (raw) => {
    const seenServers = new Set();
    const allowedServers = [];
    for (const rawSrv of (raw?.allowed_servers || [])) {
      const id = String(rawSrv || '').trim();
      const key = id.toLowerCase();
      if (id && !seenServers.has(key)) {
        seenServers.add(key);
        allowedServers.push(id);
      }
    }
    const allowedSucursales = {};
    for (const [srvId, list] of Object.entries(raw?.allowed_sucursales || {})) {
      const cleanSrv = String(srvId || '').trim();
      if (!cleanSrv) continue;
      const items = Array.from(new Set((Array.isArray(list) ? list : []).map((x) => String(x || '').trim()).filter(Boolean)));
      if (items.length > 0) allowedSucursales[cleanSrv] = items;
    }
    const allowedWarehouses = {};
    for (const [srvId, list] of Object.entries(raw?.allowed_warehouses || {})) {
      const cleanSrv = String(srvId || '').trim();
      if (!cleanSrv) continue;
      const items = Array.from(new Set((Array.isArray(list) ? list : []).map((x) => String(x || '').trim()).filter(Boolean)));
      if (items.length > 0) allowedWarehouses[cleanSrv] = items;
    }
    return {
      allowed_servers: allowedServers,
      allowed_sucursales: allowedSucursales,
      allowed_warehouses: allowedWarehouses,
    };
  };

  const getServerMapKey = (mapObj, serverId) => {
    if (!mapObj || !serverId) return null;
    if (Object.prototype.hasOwnProperty.call(mapObj, serverId)) return serverId;
    const targetLower = String(serverId).toLowerCase();
    return Object.keys(mapObj).find((k) => String(k).toLowerCase() === targetLower) || null;
  };

  const isServerIdSelected = (allowedList, serverId) => {
    const targetLower = String(serverId || '').toLowerCase();
    return (allowedList || []).some((id) => String(id || '').toLowerCase() === targetLower);
  };

  const getSelectedCodesForServer = (mapObj, serverId) => {
    const key = getServerMapKey(mapObj, serverId);
    return key ? (mapObj[key] || []) : [];
  };

  const loadSucursalesForServer = async (serverId, { force = false } = {}) => {
    const existing = sucursalesCatalog[serverId];
    if (!force && existing && (existing.status === 'loaded' || existing.status === 'empty' || existing.status === 'loading')) {
      return;
    }
    setSucursalesCatalog((prev) => ({
      ...prev,
      [serverId]: { status: 'loading', items: prev[serverId]?.items || [], httpStatus: null, message: '', source: 'servers-sucursales' },
    }));
    try {
      const response = await api.get(`/servers/${serverId}/sucursales`);
      const raw = Array.isArray(response.data) ? response.data : [];
      const items = raw
        .map((suc) => {
          const code = String(suc?.id ?? suc?.codigo ?? '').trim();
          if (!code) return null;
          return {
            id: code,
            codigo: String(suc?.codigo ?? code).trim(),
            nombre: suc?.nombre_visible || suc?.nombre || code,
          };
        })
        .filter(Boolean);
      setSucursalesCatalog((prev) => ({
        ...prev,
        [serverId]: {
          status: items.length > 0 ? 'loaded' : 'empty',
          items,
          httpStatus: response.status || 200,
          message: items.length === 0 ? 'Sin sucursales configuradas en EDARSAHUB para este servidor.' : '',
          source: 'servers-sucursales',
        },
      }));
    } catch (error) {
      const httpStatus = error?.response?.status || null;
      logger.error(`Error loading sucursales for ${serverId}:`, error);
      const isUnauthorized = httpStatus === 401 || httpStatus === 403;
      setSucursalesCatalog((prev) => ({
        ...prev,
        [serverId]: {
          status: isUnauthorized ? 'unauthorized' : 'error',
          items: [],
          httpStatus,
          message: isUnauthorized
            ? extractApiErrorDetail(error, 'Sin autorización efectiva para consultar sucursales de este servidor.')
            : extractApiErrorDetail(error, `Error al cargar sucursales${httpStatus ? ` (HTTP ${httpStatus})` : ''}.`),
          source: 'servers-sucursales',
        },
      }));
    }
  };

  const loadAlmacenesForServer = async (serverId, { force = false } = {}) => {
    const existing = almacenesCatalog[serverId];
    if (!force && existing && (existing.status === 'loaded' || existing.status === 'empty' || existing.status === 'loading')) {
      return;
    }
    setAlmacenesCatalog((prev) => ({
      ...prev,
      [serverId]: { status: 'loading', items: prev[serverId]?.items || [], httpStatus: null, message: '', source: 'servers-almacenes' },
    }));
    try {
      // Almacenes físicos de Inventarios (NO confundir con departamentos)
      const response = await api.get(`/servers/${serverId}/almacenes`);
      const raw = Array.isArray(response.data) ? response.data : [];
      const items = raw
        .map((alm) => {
          const codigo = String(alm?.codigo ?? alm?.id ?? '').trim();
          if (!codigo) return null;
          return {
            codigo,
            nombre: alm?.nombre || alm?.descripcion || codigo,
            tipo: alm?.tipo || 'ALMACEN_FISICO',
            sucursal_id: alm?.sucursal_id || null,
          };
        })
        .filter(Boolean);
      setAlmacenesCatalog((prev) => ({
        ...prev,
        [serverId]: {
          status: items.length > 0 ? 'loaded' : 'empty',
          items,
          httpStatus: response.status || 200,
          message: items.length === 0 ? 'Sin almacenes físicos sincronizados en EDARSAHUB para este servidor.' : '',
          source: 'servers-almacenes',
        },
      }));
    } catch (error) {
      const httpStatus = error?.response?.status || null;
      logger.error(`Error loading almacenes for ${serverId}:`, error);
      const isUnauthorized = httpStatus === 401 || httpStatus === 403;
      setAlmacenesCatalog((prev) => ({
        ...prev,
        [serverId]: {
          status: isUnauthorized ? 'unauthorized' : 'error',
          items: [],
          httpStatus,
          message: isUnauthorized
            ? extractApiErrorDetail(error, 'Sin autorización efectiva para consultar almacenes de este servidor.')
            : extractApiErrorDetail(error, `Error al cargar almacenes${httpStatus ? ` (HTTP ${httpStatus})` : ''}.`),
          source: 'servers-almacenes',
        },
      }));
    }
  };

  const loadDepartamentosForServer = async (serverId, { force = false } = {}) => {
    const existing = departamentosCatalog[serverId];
    if (!force && existing && (existing.status === 'loaded' || existing.status === 'empty' || existing.status === 'loading')) {
      return;
    }
    setDepartamentosCatalog((prev) => ({
      ...prev,
      [serverId]: { status: 'loading', items: prev[serverId]?.items || [], httpStatus: null, message: '' },
    }));
    try {
      const response = await api.get(`/servers/${serverId}/departamentos`);
      const raw = Array.isArray(response.data) ? response.data : [];
      const items = raw
        .map((dep) => {
          const codigo = String(dep?.codigo ?? '').trim();
          if (!codigo) return null;
          return { codigo, descripcion: dep?.descripcion || codigo };
        })
        .filter(Boolean);
      setDepartamentosCatalog((prev) => ({
        ...prev,
        [serverId]: {
          status: items.length > 0 ? 'loaded' : 'empty',
          items,
          httpStatus: response.status || 200,
          message: items.length === 0 ? 'Sin departamentos configurados para este servidor.' : '',
        },
      }));
    } catch (error) {
      const httpStatus = error?.response?.status || null;
      logger.error(`Error loading departamentos for ${serverId}:`, error);
      const isUnauthorized = httpStatus === 401 || httpStatus === 403;
      setDepartamentosCatalog((prev) => ({
        ...prev,
        [serverId]: {
          status: isUnauthorized ? 'unauthorized' : 'error',
          items: [],
          httpStatus,
          message: isUnauthorized
            ? 'Sin autorización para consultar departamentos de este servidor.'
            : extractApiErrorDetail(error, 'Error al cargar departamentos.'),
        },
      }));
    }
  };

  const loadAdminScopeCatalog = async ({ forceLegacyFallback = false } = {}) => {
    setScopeCatalogMeta((prev) => ({ ...prev, status: 'loading', errorMessage: '', httpStatus: null }));
    if (forceLegacyFallback && !estructuraData) {
      loadEstructura();
    }
    try {
      const response = await api.get('/admin-sql/users/scope-catalog');
      const data = response.data || {};
      const nextSuc = {};
      const nextAlm = {};
      const relations = {};
      for (const srv of (data.servers || [])) {
        const sid = String(srv.id || '').trim();
        if (!sid) continue;
        const sucItems = (srv.sucursales || []).map((s) => ({
          id: String(s.id ?? s.codigo ?? '').trim(),
          codigo: String(s.codigo ?? s.id ?? '').trim(),
          nombre: s.nombre || s.codigo || s.id,
        })).filter((s) => s.id);
        nextSuc[sid] = {
          status: sucItems.length > 0 ? 'loaded' : 'empty',
          items: sucItems,
          httpStatus: 200,
          message: sucItems.length === 0 ? 'Sin sucursales configuradas en EDARSAHUB para este servidor.' : '',
          source: 'admin-scope-catalog',
        };
        const almItems = (srv.almacenes || []).map((a) => ({
          codigo: String(a.codigo ?? a.id ?? '').trim(),
          nombre: a.nombre || a.descripcion || a.codigo || a.id,
          tipo: a.tipo || 'ALMACEN_FISICO',
          sucursal_id: a.sucursal_id || null,
        })).filter((a) => a.codigo);
        nextAlm[sid] = {
          status: almItems.length > 0 ? 'loaded' : 'empty',
          items: almItems,
          httpStatus: 200,
          message: almItems.length === 0 ? 'Sin almacenes físicos configurados en EDARSAHUB para este servidor.' : '',
          source: 'admin-scope-catalog',
        };
        relations[sid] = {
          empresa_ids: Array.isArray(srv.empresa_ids) ? srv.empresa_ids : (srv.empresa_id != null ? [srv.empresa_id] : []),
          empresas: Array.isArray(srv.empresas) ? srv.empresas : [],
          grupo_id: srv.grupo_id ?? null,
          grupo_nombre: srv.grupo_nombre ?? null,
          corporativo_id: srv.corporativo_id ?? null,
          corporativo_nombre: srv.corporativo_nombre ?? null,
        };
      }
      setSucursalesCatalog((prev) => ({ ...prev, ...nextSuc }));
      setAlmacenesCatalog((prev) => ({ ...prev, ...nextAlm }));
      setScopeCatalogMeta({
        source: 'canonical',
        status: 'loaded',
        httpStatus: 200,
        errorMessage: '',
        grupos: Array.isArray(data.grupos) ? data.grupos : [],
        corporativos: Array.isArray(data.corporativos) ? data.corporativos : [],
        empresas: Array.isArray(data.empresas) ? data.empresas : [],
        serverRelations: relations,
      });
      return true;
    } catch (error) {
      const httpStatus = error?.response?.status || null;
      if (httpStatus === 401 || httpStatus === 403) {
        // Fail-closed: nunca evadir denegación RBAC con fallback
        setScopeCatalogMeta((prev) => ({
          ...prev,
          source: 'canonical',
          status: 'unauthorized',
          httpStatus,
          errorMessage: extractApiErrorDetail(error, 'Sin autorización RBAC para consultar el catálogo de alcance asignable.'),
        }));
        return false;
      }
      if (httpStatus === 404 || forceLegacyFallback) {
        setScopeCatalogMeta((prev) => ({
          ...prev,
          source: 'legacy',
          status: 'loaded',
          httpStatus: httpStatus || 404,
          errorMessage: '',
        }));
        for (const server of servers) {
          loadSucursalesForServer(server.id, { force: true });
          loadAlmacenesForServer(server.id, { force: true });
          loadDepartamentosForServer(server.id, { force: true });
        }
        return true;
      }
      setScopeCatalogMeta((prev) => ({
        ...prev,
        source: 'canonical',
        status: 'error',
        httpStatus,
        errorMessage: extractApiErrorDetail(error, 'Error al cargar el catálogo de alcance asignable.'),
      }));
      return false;
    }
  };

  const toggleSelectedEmpresa = (empresaId) => {
    const eid = Number(empresaId);
    if (!Number.isFinite(eid) || eid <= 0) return;
    setSelectedEmpresasIds((prev) =>
      prev.includes(eid) ? prev.filter((id) => id !== eid) : [...prev, eid]
    );
  };

  const openCreateUserDialog = () => {
    resetForm();
    setDialogIntent('create');
    setSelectedEmpresasIds([]);
    setPermissionsData({ allowed_servers: [], allowed_sucursales: {}, allowed_warehouses: {} });
    setActivationReadinessError(null);
    setDialogOpen(true);
    if (scopeCatalogMeta.status !== 'loaded') {
      loadAdminScopeCatalog();
    }
  };

  const submitUserIntegrated = async ({ activateNow = false } = {}) => {
    if (savingUser) return;
    const shouldValidatePassword = !editMode || Boolean(formData.password);
    if (!isPasswordPolicySatisfied(formData.password, { required: shouldValidatePassword })) {
      toast.error('La contraseña debe cumplir las reglas de seguridad.');
      return;
    }

    setSavingUser(true);
    setActivationReadinessError(null);
    try {
      const sanitizedScope = buildSanitizedPermissionsPayload(permissionsData);
      if (editMode && editUserId) {
        const targetUser = users.find((user) => String(user.id) === String(editUserId)) || selectedUser;
        if (!canEditUser(targetUser)) {
          toast.error('No tiene permiso efectivo para editar este usuario');
          return;
        }
        const updateData = { ...formData };
        if (!updateData.password) delete updateData.password;
        await api.put(`/users/${editUserId}`, updateData);

        if (selectedEmpresasIds.length > 0 || dialogIntent === 'reactivate') {
          await api.put(`/admin-sql/users/${editUserId}/empresas`, {
            empresas_ids: selectedEmpresasIds,
          });
        }

        if (
          sanitizedScope.allowed_servers.length > 0 ||
          Object.keys(sanitizedScope.allowed_sucursales).length > 0 ||
          Object.keys(sanitizedScope.allowed_warehouses).length > 0
        ) {
          const targetId = targetUser?.public_uuid || targetUser?.PublicUUID || editUserId;
          await api.put(`/users/${targetId}/permissions`, sanitizedScope);
        }

        if (activateNow && targetUser && !targetUser.active) {
          await api.patch(`/admin-sql/users/${editUserId}/toggle-activo`);
          toast.success('Usuario configurado y activado exitosamente');
        } else {
          toast.success(
            dialogIntent === 'reactivate'
              ? 'Configuración guardada en borrador inactivo'
              : 'Usuario actualizado exitosamente'
          );
        }
      } else {
        if (!canCreateUsers()) {
          toast.error('No tiene permiso efectivo para crear usuarios');
          return;
        }
        const createPayload = {
          ...formData,
          active: Boolean(activateNow),
          empresas_ids: selectedEmpresasIds,
          allowed_servers: sanitizedScope.allowed_servers,
          allowed_sucursales: sanitizedScope.allowed_sucursales,
          allowed_warehouses: sanitizedScope.allowed_warehouses,
        };
        const { data } = await api.post('/users', createPayload);
        toast.success(
          data?.active
            ? 'Usuario creado y activado exitosamente'
            : 'Usuario creado como borrador INACTIVO'
        );
      }
      setDialogOpen(false);
      resetForm();
      await loadUsers();
    } catch (error) {
      const status = error?.response?.status;
      const detail = error?.response?.data?.detail;
      if (
        status === 409 &&
        detail &&
        typeof detail === 'object' &&
        detail.code === 'USER_ACTIVATION_REQUIREMENTS_NOT_MET'
      ) {
        setActivationReadinessError(detail);
        toast.error(detail.message || 'Faltan requisitos de RBAC o alcance para activar este usuario.');
        return;
      }
      toast.error(extractApiErrorDetail(error, 'Error al guardar usuario'));
    } finally {
      setSavingUser(false);
    }
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    await submitUserIntegrated({ activateNow: dialogIntent === 'reactivate' });
  };

  const openEditDialog = (user) => {
    setDialogIntent(user.active ? 'edit' : 'reactivate');
    setEditMode(true);
    setEditUserId(user.id);
    setSelectedUser(user);
    setFormData({
      name: user.name,
      email: user.email,
      password: '', // No mostrar contraseña
      role: user.role,
      sucursales: user.sucursales || []
    });
    setSelectedEmpresasIds(Array.isArray(user.empresas_ids) ? user.empresas_ids : []);
    const normalized = normalizeScopeSnapshot({
      allowed_servers: user.allowed_servers || [],
      allowed_sucursales: user.allowed_sucursales || {},
      allowed_warehouses: user.allowed_warehouses || {},
    });
    setPermissionsData(normalized);
    setPermissionsInitialSnapshot(normalized);
    setActivationReadinessError(null);
    setDialogOpen(true);
    if (scopeCatalogMeta.status !== 'loaded') {
      loadAdminScopeCatalog();
    }
  };

  const handleDelete = async (userId) => {
    const targetUser = users.find((user) => String(user.id) === String(userId));
    if (!canDeleteUser(targetUser)) {
      toast.error('No tiene permiso efectivo para eliminar este usuario');
      return;
    }
    if (!window.confirm('¿Estás seguro de eliminar este usuario?')) return;
    try {
      await api.delete(`/users/${userId}`);
      toast.success('Usuario eliminado');
      loadUsers();
    } catch (error) {
      toast.error('Error al eliminar usuario');
    }
  };

  const openPermissionsDialog = async (user) => {
    logger.log('Abriendo permisos para:', user.name);
    const normalized = normalizeScopeSnapshot({
      allowed_servers: user.allowed_servers || [],
      allowed_sucursales: user.allowed_sucursales || {},
      allowed_warehouses: user.allowed_warehouses || {},
    });
    setSelectedUser(user);
    setPermissionsData(normalized);
    setPermissionsInitialSnapshot(normalized);
    setPermissionsSaveError('');
    setConfirmPermissionsSave(false);
    setPermissionsSearch('');
    setPermissionsDialogOpen(true);

    if (scopeCatalogMeta.status !== 'loaded') {
      await loadAdminScopeCatalog();
    }
  };

  const getUnverifiedSelectedCatalogs = useCallback(() => {
    const issues = [];
    if (scopeCatalogMeta.status !== 'loaded') {
      issues.push({
        serverId: '__catalog__',
        serverName: 'Catálogo de alcance asignable',
        resource: 'catálogo',
        status: scopeCatalogMeta.status,
        message: scopeCatalogMeta.errorMessage || 'Catálogo aún no verificado.',
      });
    }
    for (const srvId of (permissionsData.allowed_servers || [])) {
      const srvObj = servers.find((s) => String(s.id).toLowerCase() === String(srvId).toLowerCase());
      const srvName = srvObj?.name || srvId;
      const sucState = sucursalesCatalog[srvObj?.id || srvId];
      const almState = almacenesCatalog[srvObj?.id || srvId];
      if (!sucState || !['loaded', 'empty'].includes(sucState.status)) {
        issues.push({
          serverId: srvObj?.id || srvId,
          serverName: srvName,
          resource: 'sucursales',
          status: sucState?.status || 'unverified',
          message: sucState?.message || 'Catálogo de sucursales no verificado.',
        });
      }
      if (!almState || !['loaded', 'empty'].includes(almState.status)) {
        issues.push({
          serverId: srvObj?.id || srvId,
          serverName: srvName,
          resource: 'almacenes',
          status: almState?.status || 'unverified',
          message: almState?.message || 'Catálogo de almacenes no verificado.',
        });
      }
    }
    return issues;
  }, [permissionsData.allowed_servers, servers, sucursalesCatalog, almacenesCatalog, scopeCatalogMeta]);

  const retryFailedCatalogs = async () => {
    setPermissionsSaveError('');
    if (scopeCatalogMeta.source === 'canonical' && scopeCatalogMeta.status !== 'loaded') {
      await loadAdminScopeCatalog();
      return;
    }
    const targetServers = servers.filter((srv) => {
      const sucSt = sucursalesCatalog[srv.id]?.status;
      const almSt = almacenesCatalog[srv.id]?.status;
      return !sucSt || ['error', 'unauthorized'].includes(sucSt) || !almSt || ['error', 'unauthorized'].includes(almSt);
    });
    await Promise.all(
      targetServers.map(async (srv) => {
        await Promise.all([
          loadSucursalesForServer(srv.id, { force: true }),
          loadAlmacenesForServer(srv.id, { force: true }),
        ]);
      })
    );
  };

  const buildSanitizedPermissionsPayload = () => {
    const clean = normalizeScopeSnapshot(permissionsData);
    const activeServerKeys = new Set(clean.allowed_servers.map((id) => id.toLowerCase()));
    const filteredSuc = {};
    for (const [srvId, list] of Object.entries(clean.allowed_sucursales)) {
      if (activeServerKeys.has(srvId.toLowerCase()) && list.length > 0) {
        filteredSuc[srvId] = list;
      }
    }
    const filteredWh = {};
    for (const [srvId, list] of Object.entries(clean.allowed_warehouses)) {
      if (activeServerKeys.has(srvId.toLowerCase()) && list.length > 0) {
        filteredWh[srvId] = list;
      }
    }
    return {
      allowed_servers: clean.allowed_servers,
      allowed_sucursales: filteredSuc,
      allowed_warehouses: filteredWh,
    };
  };

  const computePermissionsDiff = useCallback(() => {
    const before = normalizeScopeSnapshot(permissionsInitialSnapshot);
    const after = normalizeScopeSnapshot(permissionsData);
    const beforeSrv = new Set(before.allowed_servers.map((x) => x.toLowerCase()));
    const afterSrv = new Set(after.allowed_servers.map((x) => x.toLowerCase()));
    const serversAdded = after.allowed_servers.filter((x) => !beforeSrv.has(x.toLowerCase())).length;
    const serversRemoved = before.allowed_servers.filter((x) => !afterSrv.has(x.toLowerCase())).length;

    const flattenMap = (m) => {
      const s = new Set();
      for (const [k, vals] of Object.entries(m || {})) {
        for (const v of (vals || [])) s.add(`${k.toLowerCase()}::${String(v).toLowerCase()}`);
      }
      return s;
    };
    const bSuc = flattenMap(before.allowed_sucursales);
    const aSuc = flattenMap(after.allowed_sucursales);
    const bWh = flattenMap(before.allowed_warehouses);
    const aWh = flattenMap(after.allowed_warehouses);

    const sucursalesAdded = [...aSuc].filter((x) => !bSuc.has(x)).length;
    const sucursalesRemoved = [...bSuc].filter((x) => !aSuc.has(x)).length;
    const almacenesAdded = [...aWh].filter((x) => !bWh.has(x)).length;
    const almacenesRemoved = [...bWh].filter((x) => !aWh.has(x)).length;
    const hasChanges = (serversAdded + serversRemoved + sucursalesAdded + sucursalesRemoved + almacenesAdded + almacenesRemoved) > 0;
    return {
      serversAdded,
      serversRemoved,
      sucursalesAdded,
      sucursalesRemoved,
      almacenesAdded,
      almacenesRemoved,
      hasChanges,
    };
  }, [permissionsInitialSnapshot, permissionsData]);

  const requestSavePermissions = () => {
    if (!selectedUser) return;
    setPermissionsSaveError('');
    if (!canEditUser(selectedUser)) {
      const msg = 'No tiene permiso efectivo para modificar el alcance de este usuario.';
      setPermissionsSaveError(msg);
      toast.error(msg);
      return;
    }
    const unverified = getUnverifiedSelectedCatalogs();
    if (unverified.length > 0) {
      const msg = `No se puede guardar mientras existan catálogos sin verificar o con error (${unverified.length}). Reintente la carga antes de guardar.`;
      setPermissionsSaveError(msg);
      toast.error(msg);
      return;
    }
    setConfirmPermissionsSave(true);
  };

  const savePermissions = async () => {
    if (!selectedUser) return;
    setPermissionsSaveError('');
    if (!canEditUser(selectedUser)) {
      const msg = 'No tiene permiso efectivo para modificar el alcance de este usuario.';
      setPermissionsSaveError(msg);
      toast.error(msg);
      return;
    }
    const unverified = getUnverifiedSelectedCatalogs();
    if (unverified.length > 0) {
      const msg = `Guardado bloqueado (fail-closed): ${unverified.length} catálogo(s) de servidores seleccionados no están verificados.`;
      setPermissionsSaveError(msg);
      toast.error(msg);
      return;
    }

    const targetUserId = selectedUser.public_uuid || selectedUser.PublicUUID || selectedUser.id;
    const payload = buildSanitizedPermissionsPayload();
    setSavingPermissions(true);
    try {
      await api.put(`/users/${targetUserId}/permissions`, payload);
      const totalSuc = Object.values(payload.allowed_sucursales).reduce((acc, l) => acc + l.length, 0);
      const totalWh = Object.values(payload.allowed_warehouses).reduce((acc, l) => acc + l.length, 0);
      toast.success(
        `Permisos guardados: ${payload.allowed_servers.length} servidor(es), ${totalSuc} sucursal(es), ${totalWh} almacén(es).`
      );
      setConfirmPermissionsSave(false);
      setPermissionsDialogOpen(false);
      await loadUsers();
    } catch (error) {
      const message = formatPermissionsSaveError(error);
      setPermissionsSaveError(message);
      toast.error(message);
    } finally {
      setSavingPermissions(false);
    }
  };

  const toggleServer = (serverId) => {
    setConfirmPermissionsSave(false);
    setPermissionsData((prev) => {
      const exists = isServerIdSelected(prev.allowed_servers, serverId);
      if (exists) {
        const nextServers = prev.allowed_servers.filter((id) => String(id).toLowerCase() !== String(serverId).toLowerCase());
        const newSuc = { ...prev.allowed_sucursales };
        const newWh = { ...prev.allowed_warehouses };
        const sucKey = getServerMapKey(newSuc, serverId);
        const whKey = getServerMapKey(newWh, serverId);
        if (sucKey) delete newSuc[sucKey];
        if (whKey) delete newWh[whKey];
        return { ...prev, allowed_servers: nextServers, allowed_sucursales: newSuc, allowed_warehouses: newWh };
      }
      return { ...prev, allowed_servers: [...prev.allowed_servers, serverId] };
    });
  };

  const toggleSucursal = (serverId, sucursalId) => {
    setConfirmPermissionsSave(false);
    setPermissionsData((prev) => {
      const key = getServerMapKey(prev.allowed_sucursales, serverId) || serverId;
      const currentList = prev.allowed_sucursales[key] || [];
      const exists = currentList.includes(sucursalId);
      const newList = exists ? currentList.filter((s) => s !== sucursalId) : [...currentList, sucursalId];
      const nextServers = isServerIdSelected(prev.allowed_servers, serverId)
        ? prev.allowed_servers
        : [...prev.allowed_servers, serverId];
      return {
        ...prev,
        allowed_servers: nextServers,
        allowed_sucursales: { ...prev.allowed_sucursales, [key]: newList },
      };
    });
  };

  const toggleAlmacen = (serverId, codigo) => {
    setConfirmPermissionsSave(false);
    setPermissionsData((prev) => {
      const key = getServerMapKey(prev.allowed_warehouses, serverId) || serverId;
      const currentList = prev.allowed_warehouses[key] || [];
      const exists = currentList.includes(codigo);
      const newList = exists ? currentList.filter((d) => d !== codigo) : [...currentList, codigo];
      const nextServers = isServerIdSelected(prev.allowed_servers, serverId)
        ? prev.allowed_servers
        : [...prev.allowed_servers, serverId];
      return {
        ...prev,
        allowed_servers: nextServers,
        allowed_warehouses: { ...prev.allowed_warehouses, [key]: newList },
      };
    });
  };

  // ============= RESOLUCIÓN CANÓNICA DE 4 VISTAS Y SELECCIÓN MASIVA =============
  const serverHierarchyMap = useMemo(() => {
    const empresaById = new Map();
    for (const emp of (scopeCatalogMeta.empresas || [])) {
      if (emp?.id != null) empresaById.set(Number(emp.id), emp);
    }
    for (const emp of (estructuraData?.empresas || [])) {
      if (emp?.id != null && !empresaById.has(Number(emp.id))) {
        empresaById.set(Number(emp.id), {
          id: Number(emp.id),
          codigo: emp.codigo || '',
          nombre: emp.nombre || `Empresa ${emp.id}`,
        });
      }
    }

    const mappedEmpresasByServer = new Map();
    for (const m of (mapeoData?.mapeos || [])) {
      const sid = String(m?.server_id || '').toLowerCase();
      if (!sid || m?.empresa_id == null) continue;
      if (!mappedEmpresasByServer.has(sid)) mappedEmpresasByServer.set(sid, new Set());
      mappedEmpresasByServer.get(sid).add(Number(m.empresa_id));
    }

    const out = {};
    for (const srv of servers) {
      const sid = String(srv.id || '').trim();
      const sidLow = sid.toLowerCase();
      const canonicalRel = scopeCatalogMeta.serverRelations?.[sid] || null;
      const empIdSet = new Set();
      if (srv.EmpresaID != null) empIdSet.add(Number(srv.EmpresaID));
      if (srv.empresa_id != null) empIdSet.add(Number(srv.empresa_id));
      for (const eid of (canonicalRel?.empresa_ids || [])) {
        if (eid != null) empIdSet.add(Number(eid));
      }
      for (const eid of (mappedEmpresasByServer.get(sidLow) || [])) {
        empIdSet.add(Number(eid));
      }
      const empresas = Array.from(empIdSet).map((eid) => {
        const meta = empresaById.get(eid) || (canonicalRel?.empresas || []).find((e) => Number(e.id) === eid);
        return {
          id: eid,
          codigo: meta?.codigo || String(eid),
          nombre: meta?.nombre || `Empresa #${eid}`,
        };
      });
      // Grupo y Corporativo son entidades distintas; nunca inventar jerarquías ni duplicar Empresa.
      out[sid] = {
        empresas,
        grupo: canonicalRel?.grupo_id != null
          ? { id: String(canonicalRel.grupo_id), nombre: canonicalRel.grupo_nombre || `Grupo ${canonicalRel.grupo_id}` }
          : null,
        corporativo: canonicalRel?.corporativo_id != null
          ? { id: String(canonicalRel.corporativo_id), nombre: canonicalRel.corporativo_nombre || `Corporativo ${canonicalRel.corporativo_id}` }
          : null,
      };
    }
    return out;
  }, [servers, scopeCatalogMeta, estructuraData, mapeoData]);

  const filteredPermissionServers = useMemo(() => {
    const q = permissionsSearch.trim().toLowerCase();
    if (!q) return servers;
    return servers.filter((srv) => {
      const rel = serverHierarchyMap[srv.id] || {};
      const sucItems = sucursalesCatalog[srv.id]?.items || [];
      const almItems = almacenesCatalog[srv.id]?.items || [];
      return (
        String(srv.name || '').toLowerCase().includes(q) ||
        String(srv.system_type || '').toLowerCase().includes(q) ||
        (rel.empresas || []).some((e) => String(e.nombre || '').toLowerCase().includes(q) || String(e.codigo || '').toLowerCase().includes(q)) ||
        String(rel.grupo?.nombre || '').toLowerCase().includes(q) ||
        String(rel.corporativo?.nombre || '').toLowerCase().includes(q) ||
        sucItems.some((s) => String(s.nombre || '').toLowerCase().includes(q) || String(s.id || '').toLowerCase().includes(q)) ||
        almItems.some((a) => String(a.nombre || '').toLowerCase().includes(q) || String(a.codigo || '').toLowerCase().includes(q))
      );
    });
  }, [servers, permissionsSearch, serverHierarchyMap, sucursalesCatalog, almacenesCatalog]);

  const permissionViewGroups = useMemo(() => {
    const list = filteredPermissionServers;
    if (permissionsViewMode === 'servidor') {
      return list.map((srv) => ({
        key: `srv:${srv.id}`,
        kind: 'servidor',
        title: srv.name,
        subtitle: srv.system_type || 'Servidor',
        isCanonicalEntity: true,
        servers: [srv],
      }));
    }

    const bucketMap = new Map();
    const pushBucket = (key, meta, srv) => {
      if (!bucketMap.has(key)) {
        bucketMap.set(key, { ...meta, servers: [] });
      }
      const bucket = bucketMap.get(key);
      if (!bucket.servers.some((x) => x.id === srv.id)) {
        bucket.servers.push(srv);
      }
    };

    for (const srv of list) {
      const rel = serverHierarchyMap[srv.id] || { empresas: [], grupo: null, corporativo: null };
      if (permissionsViewMode === 'grupo') {
        if (rel.grupo) {
          pushBucket(`grupo:${rel.grupo.id}`, { key: `grupo:${rel.grupo.id}`, kind: 'grupo', title: rel.grupo.nombre, subtitle: 'Grupo canónico', isCanonicalEntity: true }, srv);
        } else {
          pushBucket('grupo:__unassigned__', { key: 'grupo:__unassigned__', kind: 'grupo', title: 'Sin grupo canónico asignado', subtitle: 'No se inventan grupos inexistentes en SQL', isCanonicalEntity: false }, srv);
        }
      } else if (permissionsViewMode === 'corporativo') {
        if (rel.corporativo) {
          pushBucket(`corp:${rel.corporativo.id}`, { key: `corp:${rel.corporativo.id}`, kind: 'corporativo', title: rel.corporativo.nombre, subtitle: 'Corporativo canónico', isCanonicalEntity: true }, srv);
        } else {
          pushBucket('corp:__unassigned__', { key: 'corp:__unassigned__', kind: 'corporativo', title: 'Sin corporativo canónico asignado', subtitle: 'Entidad Corporativo independiente de Grupo; sin jerarquías sintéticas', isCanonicalEntity: false }, srv);
        }
      } else if (permissionsViewMode === 'empresa') {
        if (rel.empresas && rel.empresas.length > 0) {
          for (const emp of rel.empresas) {
            pushBucket(`emp:${emp.id}`, { key: `emp:${emp.id}`, kind: 'empresa', title: emp.nombre, subtitle: `Empresa · ${emp.codigo}`, isCanonicalEntity: true }, srv);
          }
        } else {
          pushBucket('emp:__unassigned__', { key: 'emp:__unassigned__', kind: 'empresa', title: 'Sin empresa asignada', subtitle: 'Servidores técnicos o compartidos sin EmpresaID directo', isCanonicalEntity: false }, srv);
        }
      }
    }
    return Array.from(bucketMap.values());
  }, [filteredPermissionServers, permissionsViewMode, serverHierarchyMap]);

  const isServerEligibleForBulk = useCallback((serverId) => {
    if (scopeCatalogMeta.status === 'unauthorized' || scopeCatalogMeta.status === 'error') return false;
    const sucSt = sucursalesCatalog[serverId]?.status;
    const almSt = almacenesCatalog[serverId]?.status;
    return sucSt !== 'unauthorized' && almSt !== 'unauthorized';
  }, [scopeCatalogMeta.status, sucursalesCatalog, almacenesCatalog]);

  const bulkSetScopeForServers = (targetServers, { selectServers, selectSucursales, selectAlmacenes }) => {
    setConfirmPermissionsSave(false);
    const eligible = targetServers.filter((srv) => isServerEligibleForBulk(srv.id));
    setPermissionsData((prev) => {
      const nextServers = [...prev.allowed_servers];
      const nextSuc = { ...prev.allowed_sucursales };
      const nextWh = { ...prev.allowed_warehouses };

      for (const srv of eligible) {
        const sid = srv.id;
        const already = isServerIdSelected(nextServers, sid);

        if (selectServers === true && !already) {
          nextServers.push(sid);
        } else if (selectServers === false && already) {
          const idx = nextServers.findIndex((id) => String(id).toLowerCase() === String(sid).toLowerCase());
          if (idx > -1) nextServers.splice(idx, 1);
          const sKey = getServerMapKey(nextSuc, sid);
          const wKey = getServerMapKey(nextWh, sid);
          if (sKey) delete nextSuc[sKey];
          if (wKey) delete nextWh[wKey];
          continue;
        }

        if (selectSucursales !== undefined) {
          const sucEntry = sucursalesCatalog[sid];
          if (sucEntry?.status === 'loaded') {
            const sKey = getServerMapKey(nextSuc, sid) || sid;
            if (selectSucursales) {
              if (!isServerIdSelected(nextServers, sid)) nextServers.push(sid);
              nextSuc[sKey] = sucEntry.items.map((x) => x.id);
            } else {
              nextSuc[sKey] = [];
            }
          }
        }

        if (selectAlmacenes !== undefined) {
          const almEntry = almacenesCatalog[sid];
          if (almEntry?.status === 'loaded') {
            const wKey = getServerMapKey(nextWh, sid) || sid;
            if (selectAlmacenes) {
              if (!isServerIdSelected(nextServers, sid)) nextServers.push(sid);
              nextWh[wKey] = almEntry.items.map((x) => x.codigo);
            } else {
              nextWh[wKey] = [];
            }
          }
        }
      }

      return {
        allowed_servers: nextServers,
        allowed_sucursales: nextSuc,
        allowed_warehouses: nextWh,
      };
    });
  };

  const permissionsCounts = useMemo(() => {
    const eligibleServers = servers.filter((srv) => isServerEligibleForBulk(srv.id));
    let eligibleSuc = 0;
    let eligibleAlm = 0;
    for (const srv of eligibleServers) {
      if (sucursalesCatalog[srv.id]?.status === 'loaded') eligibleSuc += sucursalesCatalog[srv.id].items.length;
      if (almacenesCatalog[srv.id]?.status === 'loaded') eligibleAlm += almacenesCatalog[srv.id].items.length;
    }
    const selectedServers = permissionsData.allowed_servers.length;
    const selectedSuc = Object.values(permissionsData.allowed_sucursales || {}).reduce((a, l) => a + (Array.isArray(l) ? l.length : 0), 0);
    const selectedAlm = Object.values(permissionsData.allowed_warehouses || {}).reduce((a, l) => a + (Array.isArray(l) ? l.length : 0), 0);
    return {
      selectedServers,
      eligibleServers: eligibleServers.length,
      selectedSuc,
      eligibleSuc,
      selectedAlm,
      eligibleAlm,
    };
  }, [servers, sucursalesCatalog, almacenesCatalog, permissionsData, isServerEligibleForBulk]);

  const resetForm = () => {
    setFormData({
      name: '',
      email: '',
      password: '',
      role: 'Usuario',
      sucursales: []
    });
    setEditMode(false);
    setEditUserId(null);
  };

  // P5-10B: Helper para normalizar comparaciones de rol (SQL usa SUPERADMIN, legacy usa SuperAdministrador)
  const isSuperAdmin = (role) => {
    const normalized = (role || '').toUpperCase().replace(/[^A-Z]/g, '');
    return normalized === 'SUPERADMIN' || normalized === 'SUPERADMINISTRADOR';
  };

  const isAdmin = (role) => {
    const normalized = (role || '').toUpperCase().replace(/[^A-Z]/g, '');
    return normalized === 'ADMIN' || normalized === 'ADMINISTRADOR' || isSuperAdmin(role);
  };

  const getRoleBadge = (role) => {
    const variants = {
      'SuperAdministrador': 'bg-purple-100 text-purple-700 border-purple-200',
      'SUPERADMIN': 'bg-purple-100 text-purple-700 border-purple-200',
      'Administrador': 'bg-red-100 text-red-700 border-red-200',
      'ADMIN': 'bg-red-100 text-red-700 border-red-200',
      'Supervisor': 'bg-blue-100 text-blue-700 border-blue-200',
      'SUPERVISOR': 'bg-blue-100 text-blue-700 border-blue-200',
      'Usuario': 'bg-green-100 text-green-700 border-green-200',
      'USUARIO': 'bg-green-100 text-green-700 border-green-200'
    };
    return variants[role] || 'bg-zinc-100 text-zinc-700';
  };

  const getRoleIcon = (role) => {
    if (isSuperAdmin(role)) return <Shield className="h-4 w-4 text-purple-600" />;
    if (isAdmin(role)) return <Shield className="h-4 w-4" />;
    if ((role || '').toUpperCase().includes('SUPERVISOR')) return <Eye className="h-4 w-4" />;
    return <User className="h-4 w-4" />;
  };

  const getEffectiveRoleLevel = () => {
    const levels = (effectivePermissions?.roles || [])
      .map((role) => Number(role?.nivel_jerarquia ?? role?.nivel ?? role?.NivelJerarquia ?? 0))
      .filter((level) => Number.isFinite(level));
    return levels.length ? Math.max(...levels) : 0;
  };

  const getRoleDefinitionLevel = (role) => {
    const explicit = Number(role?.nivel ?? role?.nivel_jerarquia ?? role?.NivelJerarquia ?? role?.role_level ?? 0);
    if (Number.isFinite(explicit) && explicit > 0) return explicit;
    const roleCode = normalizeRbacCode(role?.codigo || role?.role_code || role?.nombre || role?.name);
    const match = roles.find((item) => {
      const itemCodes = [item?.codigo, item?.role_code, item?.nombre, item?.name].map(normalizeRbacCode);
      return itemCodes.includes(roleCode);
    });
    return Number(match?.nivel ?? match?.nivel_jerarquia ?? match?.NivelJerarquia ?? 0) || 0;
  };

  const getTargetRoleLevel = (targetUser) => getRoleDefinitionLevel({
    nivel: targetUser?.role_level ?? targetUser?.nivel ?? targetUser?.nivel_jerarquia,
    codigo: targetUser?.role_code,
    nombre: targetUser?.role,
  });

  const isTargetSuperAdmin = (targetUser) => (
    getTargetRoleLevel(targetUser) >= 100 || isSuperAdmin(targetUser?.role || targetUser?.role_code)
  );

  const canCreateUsers = () => !effectivePermissionsLoading && (hasPermission('SISTEMA_USUARIOS_CREAR') || isEffectiveSuperAdmin());
  const canEditUsers = () => !effectivePermissionsLoading && (hasPermission('SISTEMA_USUARIOS_EDITAR') || isEffectiveSuperAdmin());
  const canDeleteUsers = () => !effectivePermissionsLoading && (hasPermission('SISTEMA_USUARIOS_ELIMINAR') || isEffectiveSuperAdmin());
  const canCreateRoles = () => !effectivePermissionsLoading && (hasPermission('SISTEMA_ROLES_CREAR') || isEffectiveSuperAdmin());
  const canEditRoles = () => !effectivePermissionsLoading && (hasPermission('SISTEMA_ROLES_EDITAR') || isEffectiveSuperAdmin());
  const canDeleteRoles = () => !effectivePermissionsLoading && (hasPermission('SISTEMA_ROLES_ELIMINAR') || isEffectiveSuperAdmin());

  const canManageByHierarchy = (targetUser) => {
    if (!isTargetSuperAdmin(targetUser)) return true;
    return getEffectiveRoleLevel() >= 100 || isEffectiveSuperAdmin();
  };

  const canEditUser = (targetUser) => canEditUsers() && canManageByHierarchy(targetUser);
  const canDeleteUser = (targetUser) => canDeleteUsers() && canManageByHierarchy(targetUser);
  const canManageUser = (targetUser) => canEditUser(targetUser) || canDeleteUser(targetUser);
  const canAssignSuperAdmin = () => getEffectiveRoleLevel() >= 100 || isEffectiveSuperAdmin();

  // ============= RBAC CANÓNICO: VISIBILIDAD DE TABS =============
  // Fuente primaria: /auth/me/effective-permissions.
  // No usar sec_permisos/sec_roles/role legacy como fuente primaria para tabs.
  const TAB_PERMISSIONS = {
    usuarios: ['USUARIOS_VER', 'SISTEMA_USUARIOS_VER'],
    roles: 'SISTEMA_ROLES_VER',
    permisosCatalogos: 'SISTEMA_PERMISOS_CATALOGOS_VER',
    estructura: 'SISTEMA_ESTRUCTURA_VER',
    bitacora: 'SISTEMA_RBAC_BITACORA_VER'
  };

  const getEffectivePermissionCodes = () => {
    const flat = effectivePermissions?.permissions_flat;
    if (Array.isArray(flat)) {
      return flat.filter(Boolean);
    }

    const permissions = effectivePermissions?.permissions;
    if (Array.isArray(permissions)) {
      return permissions
        .map((permission) => {
          if (typeof permission === 'string') return permission;
          return permission?.codigo || permission?.code || permission?.permission || permission?.name;
        })
        .filter(Boolean);
    }

    return [];
  };

  const getEffectiveRoleCodes = () => {
    const rolesEfectivos = effectivePermissions?.roles;
    if (!Array.isArray(rolesEfectivos)) {
      return [];
    }

    return rolesEfectivos
      .map((role) => {
        if (typeof role === 'string') return role;
        return role?.codigo || role?.code || role?.nombre || role?.name;
      })
      .filter(Boolean);
  };

  const normalizeRbacCode = (value) => (
    String(value || '')
      .toUpperCase()
      .replace(/[^A-Z0-9_]/g, '')
  );

  const hasPermission = (permissionCode) => {
    const expected = normalizeRbacCode(permissionCode);
    return getEffectivePermissionCodes()
      .map(normalizeRbacCode)
      .includes(expected);
  };

  const isEffectiveSuperAdmin = () => {
    const rolesEfectivos = getEffectiveRoleCodes().map(normalizeRbacCode);
    return rolesEfectivos.includes('SUPERADMIN') || rolesEfectivos.includes('SUPERADMINISTRADOR') || getEffectiveRoleLevel() >= 100;
  };

  const canViewTab = (tabKey) => {
    const permissionCode = TAB_PERMISSIONS[tabKey];

    if (Array.isArray(permissionCode)) {
      return permissionCode.some((code) => hasPermission(code)) || isEffectiveSuperAdmin();
    }

    return hasPermission(permissionCode) || isEffectiveSuperAdmin();
  };

  const canViewUsuarios = () => canViewTab('usuarios');
  const canViewRoles = () => canViewTab('roles');
  const canViewPermisosCatalogos = () => canViewTab('permisosCatalogos');
  const canViewEstructura = () => canViewTab('estructura');
  const canViewBitacora = () => canViewTab('bitacora');

  return (
    <div className="space-y-6" data-testid="usuarios-page">
      <div className="text-center">
        <h1 className="text-2xl font-bold text-zinc-800">Usuarios y Roles</h1>
        <p className="text-sm text-zinc-500">Gestiona los usuarios y roles del sistema</p>
      </div>

      <Tabs value={activeTab} onValueChange={handleTabChange} className="w-full">
        <TabsList className="flex flex-wrap gap-1 w-full max-w-4xl">
          {canViewUsuarios() && (
            <TabsTrigger value="usuarios" className="flex items-center gap-2">
              <User className="h-4 w-4" />
              Usuarios
            </TabsTrigger>
          )}
          {canViewRoles() && (
            <TabsTrigger value="roles" className="flex items-center gap-2">
              <Key className="h-4 w-4" />
              Roles
            </TabsTrigger>
          )}
          {canViewPermisosCatalogos() && (
            <TabsTrigger value="permisos-catalogos" className="flex items-center gap-2">
              <Layers className="h-4 w-4" />
              Permisos Catálogos
            </TabsTrigger>
          )}
          {canViewEstructura() && (
            <TabsTrigger value="estructura" className="flex items-center gap-2" data-testid="tab-estructura">
              <Building2 className="h-4 w-4" />
              Estructura
            </TabsTrigger>
          )}
          {canViewBitacora() && (
            <TabsTrigger value="bitacora" className="flex items-center gap-2" data-testid="tab-bitacora">
              <FileText className="h-4 w-4" />
              Bitácora RBAC
            </TabsTrigger>
          )}
        </TabsList>

        {/* ============= TAB USUARIOS ============= */}
        {canViewTab('usuarios') && (
        <TabsContent value="usuarios" className="mt-6">
          <div className="flex flex-col gap-3 mb-4">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-4">
                <p className="text-sm text-zinc-600">
                  {users.filter(u => u.active).length} activo(s)
                  {users.filter(u => !u.active).length > 0 && (
                    <span className="text-red-500"> · {users.filter(u => !u.active).length} inactivo(s)</span>
                  )}
                </p>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => setUsersExpanded(!usersExpanded)}
                  className="flex items-center gap-1"
                  data-testid="toggle-users-view"
                >
                  {usersExpanded ? <ChevronUp className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
                  {usersExpanded ? 'Contraer' : 'Expandir'}
                </Button>
              </div>
              {canCreateUsers() && (
                <Button onClick={openCreateUserDialog} className="bg-zinc-900 text-zinc-50 hover:bg-zinc-800" data-testid="add-user-button">
                  <Plus className="h-4 w-4 mr-2" />
                  Agregar Usuario
                </Button>
              )}
            </div>
            {/* Campo de búsqueda + filtro de inactivos */}
            <div className="flex items-center gap-4 flex-wrap">
              <div className="relative max-w-md flex-1 min-w-[240px]">
                <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-zinc-400" />
                <Input
                  placeholder="Buscar por nombre o email..."
                  value={searchUsers}
                  onChange={(e) => setSearchUsers(e.target.value)}
                  className="pl-9"
                  data-testid="search-users-input"
                />
                {searchUsers && (
                  <button
                    onClick={() => setSearchUsers('')}
                    className="absolute right-3 top-1/2 -translate-y-1/2 text-zinc-400 hover:text-zinc-600"
                  >
                    <X className="h-4 w-4" />
                  </button>
                )}
              </div>
              <label className="flex items-center gap-2 text-sm text-zinc-600 cursor-pointer select-none" data-testid="show-inactive-label">
                <Checkbox
                  checked={showInactive}
                  onCheckedChange={(v) => setShowInactive(!!v)}
                  data-testid="show-inactive-checkbox"
                />
                Mostrar inactivos
              </label>
            </div>
          </div>

          {loading ? (
            <div className="flex items-center justify-center h-64">
              <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-zinc-900"></div>
            </div>
          ) : usersExpanded ? (
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
              {users
                .filter(user => showInactive || user.active)
                .filter(user => {
                  if (!searchUsers.trim()) return true;
                  const search = searchUsers.toLowerCase();
                  return user.name?.toLowerCase().includes(search) || user.email?.toLowerCase().includes(search);
                })
                .map((user) => (
                <Card key={user.id} className="border border-zinc-200 shadow-sm" data-testid="user-card">
                  <CardHeader className="pb-3">
                    <div className="flex items-center gap-3">
                      <div className="bg-zinc-100 p-2 rounded-lg">
                        <User className="h-5 w-5 text-zinc-600" />
                      </div>
                      <div>
                        <CardTitle className="text-lg font-semibold">{user.name}</CardTitle>
                        <p className="text-xs text-zinc-500">{user.email}</p>
                      </div>
                    </div>
                  </CardHeader>
                  <CardContent>
                    <div className="space-y-2">
                      <div className="flex items-center gap-2">
                        <Badge className={`${getRoleBadge(user.role)} border`}>
                          {getRoleIcon(user.role)}
                          <span className="ml-1">{user.role}</span>
                        </Badge>
                      </div>
                      <div className="text-sm">
                        <span className="text-zinc-600">Estado: </span>
                        <span className={user.active ? 'text-green-600' : 'text-red-600'}>
                          {user.active ? 'Activo' : 'Inactivo'}
                        </span>
                      </div>
                      {user.allowed_servers && user.allowed_servers.length > 0 && (
                        <div className="text-sm text-blue-600">
                          {user.allowed_servers.length} servidor(es) asignado(s)
                        </div>
                      )}
                      {isSuperAdmin(user.role) && (
                        <div className="text-xs text-purple-600 bg-purple-50 px-2 py-1 rounded font-medium">
                          Rol máximo del sistema
                        </div>
                      )}
                    </div>
                    <div className="flex gap-2 mt-4">
                      {canManageUser(user) ? (
                        <>
                          {canEditUser(user) && (
                            <Button variant="outline" size="sm" className="flex-1" onClick={() => openEditDialog(user)} data-testid="edit-user-button">
                              <Edit className="h-4 w-4 mr-1" />
                              Editar
                            </Button>
                          )}
                          {canEditUser(user) && !isTargetSuperAdmin(user) && (
                            <Button
                              variant="outline"
                              size="sm"
                              className={`flex-1 ${user.active ? 'text-red-600 hover:text-red-700 hover:bg-red-50' : 'text-green-600 hover:text-green-700 hover:bg-green-50'}`}
                              onClick={() => handleToggleActivo(user)}
                              data-testid="toggle-activo-button"
                            >
                              {user.active ? <XCircle className="h-4 w-4 mr-1" /> : <CheckCircle2 className="h-4 w-4 mr-1" />}
                              {user.active ? 'Inactivar' : 'Activar'}
                            </Button>
                          )}
                          {canEditUser(user) && !isTargetSuperAdmin(user) && (
                            <Button variant="outline" size="sm" className="flex-1" onClick={() => openPermissionsDialog(user)} data-testid="permissions-button">
                              <Settings className="h-4 w-4 mr-1" />
                              Permisos
                            </Button>
                          )}
                          {canDeleteUser(user) && (
                            <Button variant="outline" size="sm" className="flex-1" onClick={() => handleDelete(user.id)}
                              disabled={(isAdmin(user.role) && !isSuperAdmin(user.role) && users.filter(u => isAdmin(u.role) && !isSuperAdmin(u.role)).length === 1) ||
                                        (isSuperAdmin(user.role) && users.filter(u => isSuperAdmin(u.role)).length === 1)}
                              data-testid="delete-user-button">
                              <Trash2 className="h-4 w-4 mr-1" />
                              Eliminar
                            </Button>
                          )}
                        </>
                      ) : (
                        <div className="text-xs text-zinc-500 italic w-full text-center py-2">
                          No tiene permisos para gestionar este usuario
                        </div>
                      )}
                    </div>

                  </CardContent>
                </Card>
              ))}
            </div>
          ) : (
            /* Vista de Lista (Contraída) */
            <div className="bg-white border rounded-lg overflow-hidden">
              <table className="w-full">
                <thead className="bg-zinc-50 border-b">
                  <tr>
                    <th className="text-left py-2 px-4 text-xs font-semibold text-zinc-600">Nombre</th>
                    <th className="text-left py-2 px-4 text-xs font-semibold text-zinc-600">Email</th>
                    <th className="text-left py-2 px-4 text-xs font-semibold text-zinc-600">Rol</th>
                    <th className="text-left py-2 px-4 text-xs font-semibold text-zinc-600">Estado</th>
                    <th className="text-right py-2 px-4 text-xs font-semibold text-zinc-600">Acciones</th>
                  </tr>
                </thead>
                <tbody>
                  {users
                    .filter(user => showInactive || user.active)
                    .filter(user => {
                      if (!searchUsers.trim()) return true;
                      const search = searchUsers.toLowerCase();
                      return user.name?.toLowerCase().includes(search) || user.email?.toLowerCase().includes(search);
                    })
                    .map((user) => (
                    <tr key={user.id} className="border-b hover:bg-zinc-50">
                      <td className="py-2 px-4 text-sm font-medium">{user.name}</td>
                      <td className="py-2 px-4 text-sm text-zinc-600">{user.email}</td>
                      <td className="py-2 px-4">
                        <Badge className={`${getRoleBadge(user.role)} border text-xs`}>
                          {user.role}
                        </Badge>
                      </td>
                      <td className="py-2 px-4">
                        <span className={`text-xs ${user.active ? 'text-green-600' : 'text-red-600'}`}>
                          {user.active ? 'Activo' : 'Inactivo'}
                        </span>
                      </td>
                      <td className="py-2 px-4 text-right">
                        <div className="flex items-center justify-end gap-1">
                          {canEditUser(user) && (
                            <Button variant="ghost" size="sm" onClick={() => openEditDialog(user)}>
                              <Edit className="h-3 w-3" />
                            </Button>
                          )}
                          {canEditUser(user) && !isTargetSuperAdmin(user) && (
                            <Button
                              variant="ghost"
                              size="sm"
                              className={user.active ? 'text-red-600 hover:text-red-700' : 'text-green-600 hover:text-green-700'}
                              title={user.active ? 'Inactivar usuario' : 'Activar usuario'}
                              onClick={() => handleToggleActivo(user)}
                              data-testid="toggle-activo-button-row"
                            >
                              {user.active ? <XCircle className="h-3 w-3" /> : <CheckCircle2 className="h-3 w-3" />}
                            </Button>
                          )}
                          {canEditUser(user) && !isTargetSuperAdmin(user) && (
                            <Button variant="ghost" size="sm" onClick={() => openPermissionsDialog(user)}>
                              <Settings className="h-3 w-3" />
                            </Button>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </TabsContent>
        )}

        {/* ============= TAB ROLES ============= */}
        {canViewTab('roles') && (
        <TabsContent value="roles" className="mt-6">
          <div className="flex flex-col gap-3 mb-4">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-4">
                <p className="text-sm text-zinc-600">{roles.length} rol(es) configurado(s)</p>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => setRolesExpanded(!rolesExpanded)}
                  className="flex items-center gap-1"
                  data-testid="toggle-roles-view"
                >
                  {rolesExpanded ? <ChevronUp className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
                  {rolesExpanded ? 'Contraer' : 'Expandir'}
                </Button>
              </div>
              {canCreateRoles() && (
                <Button onClick={() => openRoleDialog()} className="bg-zinc-900 text-zinc-50 hover:bg-zinc-800" data-testid="add-role-button">
                  <Plus className="h-4 w-4 mr-2" />
                  Nuevo Rol
                </Button>
              )}
            </div>
            {/* Campo de búsqueda */}
            <div className="relative max-w-md">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-zinc-400" />
              <Input
                placeholder="Buscar por nombre de rol..."
                value={searchRoles}
                onChange={(e) => setSearchRoles(e.target.value)}
                className="pl-9"
                data-testid="search-roles-input"
              />
              {searchRoles && (
                <button
                  onClick={() => setSearchRoles('')}
                  className="absolute right-3 top-1/2 -translate-y-1/2 text-zinc-400 hover:text-zinc-600"
                >
                  <X className="h-4 w-4" />
                </button>
              )}
            </div>
          </div>

          {rolesLoading ? (
            <div className="flex items-center justify-center h-64">
              <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-zinc-900"></div>
            </div>
          ) : rolesExpanded ? (
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
              {roles
                .filter(role => {
                  if (!searchRoles.trim()) return true;
                  const search = searchRoles.toLowerCase();
                  return role.nombre?.toLowerCase().includes(search) || role.descripcion?.toLowerCase().includes(search);
                })
                .map((role) => (
                <Card key={role.id} className="border border-zinc-200 shadow-sm" data-testid="role-card">
                  <CardHeader className="pb-3">
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-3">
                        <div className={`p-2 rounded-lg ${getRoleBgClass(role.nombre)}`}>
                          {role.nombre === 'Administrador' ? <Shield className="h-5 w-5 text-red-600" /> :
                           role.nombre === 'Supervisor' ? <Eye className="h-5 w-5 text-blue-600" /> :
                           <User className="h-5 w-5 text-green-600" />}
                        </div>
                        <div>
                          <CardTitle className="text-lg font-semibold">{role.nombre}</CardTitle>
                          {role.es_sistema && (
                            <Badge variant="outline" className="text-xs bg-amber-50 text-amber-700 border-amber-200">
                              <Lock className="h-3 w-3 mr-1" />
                              Sistema
                            </Badge>
                          )}
                        </div>
                      </div>
                    </div>
                  </CardHeader>
                  <CardContent>
                    <p className="text-sm text-zinc-600 mb-3">{role.descripcion || 'Sin descripción'}</p>

                      <div className="mb-3">
                        {(() => {
                          const permisos = (role.permisos || []).filter(
                            (permiso) =>
                              permiso &&
                              permiso.modulo_id != null &&
                              permiso.accion_id != null
                          );

                          const displayPermissions = permisos.map((permiso) => {
                            const modulo = modulos.find(
                              (item) =>
                                String(item.id) === String(permiso.modulo_id)
                            );

                            const accion = (modulo?.acciones || []).find(
                              (item) =>
                                Number(item.accion_id) ===
                                Number(permiso.accion_id)
                            );

                            return {
                              key: `${permiso.modulo_id}-${permiso.accion_id}`,
                              label:
                                `${modulo?.nombre || permiso.modulo_id}: ` +
                                `${accion?.accion_nombre ||
                                  permiso.accion_codigo ||
                                  permiso.accion_id}`
                            };
                          });

                          return (
                            <>
                              <p className="text-xs font-medium text-zinc-500 mb-1">
                                Permisos RBAC ({displayPermissions.length}):
                              </p>

                              <div className="flex flex-wrap gap-1">
                                {displayPermissions.slice(0, 5).map((permiso) => (
                                  <Badge
                                    key={permiso.key}
                                    variant="outline"
                                    className="text-xs"
                                  >
                                    {permiso.label}
                                  </Badge>
                                ))}

                                {displayPermissions.length > 5 && (
                                  <Badge
                                    variant="outline"
                                    className="text-xs bg-zinc-100"
                                  >
                                    +{displayPermissions.length - 5} más
                                  </Badge>
                                )}
                              </div>
                            </>
                          );
                        })()}
                      </div>

                    <div className="flex gap-2">
                      {canEditRoles() && (
                        <Button variant="outline" size="sm" className="flex-1" onClick={() => openRoleDialog(role)} data-testid="edit-role-button">
                          <Edit className="h-4 w-4 mr-1" />
                          Editar
                        </Button>
                      )}
                      {canDeleteRoles() && !role.es_sistema && (
                        <Button variant="outline" size="sm" className="flex-1 text-red-600 hover:text-red-700" onClick={() => handleDeleteRole(role.id)} data-testid="delete-role-button">
                          <Trash2 className="h-4 w-4 mr-1" />
                          Eliminar
                        </Button>
                      )}
                    </div>
                  </CardContent>
                </Card>
              ))}
            </div>
          ) : (
            /* Vista de Lista (Contraída) para Roles */
            <div className="bg-white border rounded-lg overflow-hidden">
              <table className="w-full">
                <thead className="bg-zinc-50 border-b">
                  <tr>
                    <th className="text-left py-2 px-4 text-xs font-semibold text-zinc-600">Rol</th>
                    <th className="text-left py-2 px-4 text-xs font-semibold text-zinc-600">Tipo</th>
                    <th className="text-left py-2 px-4 text-xs font-semibold text-zinc-600">Descripción</th>
                    <th className="text-left py-2 px-4 text-xs font-semibold text-zinc-600">Permisos</th>
                    <th className="text-right py-2 px-4 text-xs font-semibold text-zinc-600">Acciones</th>
                  </tr>
                </thead>
                <tbody>
                  {roles
                    .filter(role => {
                      if (!searchRoles.trim()) return true;
                      const search = searchRoles.toLowerCase();
                      return role.nombre?.toLowerCase().includes(search) || role.descripcion?.toLowerCase().includes(search);
                    })
                    .map((role) => (
                    <tr key={role.id} className="border-b hover:bg-zinc-50">
                      <td className="py-2 px-4 text-sm font-medium">{role.nombre}</td>
                      <td className="py-2 px-4">
                        {role.es_sistema ? (
                          <Badge variant="outline" className="text-xs bg-amber-50 text-amber-700 border-amber-200">
                            <Lock className="h-3 w-3 mr-1" />
                            Sistema
                          </Badge>
                        ) : (
                          <Badge variant="outline" className="text-xs">Personalizado</Badge>
                        )}
                      </td>
                      <td className="py-2 px-4 text-sm text-zinc-600 max-w-xs truncate">{role.descripcion || 'Sin descripción'}</td>
                      <td className="py-2 px-4">
                        <span className="text-xs text-zinc-500">{role.permisos?.length || 0} permiso(s)</span>
                      </td>
                      <td className="py-2 px-4 text-right">
                        <div className="flex items-center justify-end gap-1">
                          {canEditRoles() && (
                            <Button variant="ghost" size="sm" onClick={() => openRoleDialog(role)}>
                              <Edit className="h-3 w-3" />
                            </Button>
                          )}
                          {canDeleteRoles() && !role.es_sistema && (
                            <Button variant="ghost" size="sm" className="text-red-600" onClick={() => handleDeleteRole(role.id)}>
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
          )}
        </TabsContent>
        )}

        {/* ============= TAB PERMISOS CATÁLOGOS ============= */}
        {canViewTab('permisosCatalogos') && (
        <TabsContent value="permisos-catalogos" className="mt-6 space-y-6">
          {/* Sección: Configurar Permisos de Catálogos por Usuario */}
          <Card>
            <CardHeader className="py-4">
              <CardTitle className="text-base font-medium flex items-center gap-2">
                <Settings className="h-5 w-5 text-blue-500" />
                Configurar Permisos de Catálogos por Usuario
              </CardTitle>
            </CardHeader>
            <CardContent>
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="border-b">
                      <th className="text-left py-3 px-4 font-medium text-zinc-500">Usuario</th>
                      <th className="text-left py-3 px-4 font-medium text-zinc-500">Email</th>
                      <th className="text-left py-3 px-4 font-medium text-zinc-500">Rol</th>
                      <th className="text-left py-3 px-4 font-medium text-zinc-500">Puede Solicitar</th>
                      <th className="text-left py-3 px-4 font-medium text-zinc-500">Catálogos</th>
                      <th className="text-right py-3 px-4 font-medium text-zinc-500">Acciones</th>
                    </tr>
                  </thead>
                  <tbody>
                    {usuariosCatalogos.length === 0 ? (
                      <tr>
                        <td colSpan={6} className="py-8 text-center text-zinc-500">
                          No hay usuarios disponibles
                        </td>
                      </tr>
                    ) : (
                      usuariosCatalogos.map((usuario) => (
                        <tr key={usuario.id} className="border-b hover:bg-zinc-50">
                          <td className="py-3 px-4 font-medium">{usuario.name}</td>
                          <td className="py-3 px-4 text-zinc-500">{usuario.email}</td>
                          <td className="py-3 px-4">
                            <Badge className={getRoleBadge(usuario.role)}>
                              {getRoleIcon(usuario.role)}
                              <span className="ml-1">{usuario.role}</span>
                            </Badge>
                          </td>
                          <td className="py-3 px-4">
                            {usuario.puede_solicitar ? (
                              <span className="flex items-center gap-1 text-green-600">
                                <CheckCircle2 className="h-4 w-4" /> Sí
                              </span>
                            ) : (
                              <span className="flex items-center gap-1 text-zinc-400">
                                <XCircle className="h-4 w-4" /> No
                              </span>
                            )}
                          </td>
                          <td className="py-3 px-4">
                            {isSuperAdmin(usuario.role) ? (
                              <Badge className="bg-amber-100 text-amber-700">👑 Acceso Total</Badge>
                            ) : (
                              <span className="text-xs text-zinc-500">
                                {(usuario.permisos_catalogos || []).length} catálogo(s)
                              </span>
                            )}
                          </td>
                          <td className="py-3 px-4 text-right">
                            <Button
                              size="sm"
                              variant="outline"
                              onClick={() => handleAbrirPermisosCatalogos(usuario)}
                              data-testid={`btn-permisos-cat-${usuario.id}`}
                            >
                              <Settings className="h-4 w-4 mr-1" />
                              Configurar
                            </Button>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </CardContent>
          </Card>

          {/* Sección: Configurar Niveles de Aprobación por Catálogo */}
          <Card>
            <CardHeader className="py-4">
              <CardTitle className="text-base font-medium flex items-center gap-2">
                <Layers className="h-5 w-5 text-purple-500" />
                Configurar Niveles de Aprobación por Catálogo
              </CardTitle>
            </CardHeader>
            <CardContent>
              <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                {catalogosDisponibles.map((cat) => (
                  <div key={cat.id} className="border rounded-lg p-4 hover:bg-zinc-50">
                    <div className="flex items-center justify-between">
                      <div>
                        <p className="font-medium text-sm">{cat.nombre}</p>
                        <p className="text-xs text-zinc-500">{cat.modulo}</p>
                      </div>
                      <div className="flex items-center gap-2">
                        <select
                          value={cat.niveles_aprobacion || 1}
                          onChange={(e) => handleConfigurarNiveles(cat.id, parseInt(e.target.value))}
                          className="h-8 px-2 border rounded text-sm bg-white"
                        >
                          <option value={1}>1 Nivel</option>
                          <option value={2}>2 Niveles</option>
                          <option value={3}>3 Niveles</option>
                        </select>
                      </div>
                    </div>
                    <div className="flex items-center gap-1 mt-2">
                      {Array.from({length: cat.niveles_aprobacion || 1}).map((_, i) => (
                        <div key={`aprobacion-${cat.codigo}-${i}`} className={`flex-1 h-1 rounded ${getNivelAprobacionClass(i)}`} />
                      ))}
                    </div>
                    <p className="text-xs text-zinc-400 mt-1">
                      {getNivelAprobacionDesc(cat.niveles_aprobacion)}
                    </p>
                  </div>
                ))}
              </div>
            </CardContent>
          </Card>
        </TabsContent>
        )}

        {/* ============= TAB ESTRUCTURA ============= */}
        {canViewTab('estructura') && (
        <TabsContent value="estructura" className="mt-6" data-testid="estructura-content">
          <Card>
            <CardHeader className="py-4">
              <div className="flex items-center justify-between">
                <CardTitle className="text-base font-medium flex items-center gap-2">
                  <Building2 className="h-5 w-5 text-indigo-500" />
                  Estructura Organizacional
                  <Badge variant="outline" className="ml-2 text-xs bg-green-50 text-green-600 border-green-200">
                    RBAC Activo
                  </Badge>
                </CardTitle>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={loadEstructura}
                  disabled={estructuraLoading}
                  data-testid="btn-cargar-estructura"
                >
                  <RefreshCw className={`h-4 w-4 mr-1 ${estructuraLoading ? 'animate-spin' : ''}`} />
                  {estructuraLoading ? 'Cargando...' : 'Cargar Estructura'}
                </Button>
              </div>
              <p className="text-xs text-zinc-500 mt-1">
                Vista informativa de la jerarquía: Empresa → Unidad de Negocio → Sucursal
              </p>
            </CardHeader>
            <CardContent>
              {!estructuraData ? (
                <div className="text-center py-12 text-zinc-500">
                  <Building2 className="h-12 w-12 mx-auto mb-4 opacity-30" />
                  <p>Presione "Cargar Estructura" para visualizar la topología organizacional</p>
                  <p className="text-xs mt-2">Este módulo es de solo lectura y no afecta el sistema actual</p>
                </div>
              ) : (
                <div className="space-y-4">
                  {/* Resumen */}
                  <div className="grid grid-cols-3 gap-4 mb-6">
                    <div className="bg-indigo-50 p-4 rounded-lg text-center">
                      <p className="text-2xl font-bold text-indigo-700">{estructuraData.total_empresas || 0}</p>
                      <p className="text-xs text-indigo-600">Empresas</p>
                    </div>
                    <div className="bg-purple-50 p-4 rounded-lg text-center">
                      <p className="text-2xl font-bold text-purple-700">
                        {estructuraData.empresas?.reduce((acc, e) => acc + (e.unidades_negocio?.length || 0), 0) || 0}
                      </p>
                      <p className="text-xs text-purple-600">Unidades de Negocio</p>
                    </div>
                    <div className="bg-green-50 p-4 rounded-lg text-center">
                      <p className="text-2xl font-bold text-green-700">
                        {estructuraData.empresas?.reduce((acc, e) =>
                          acc + (e.unidades_negocio?.reduce((acc2, u) => acc2 + (u.sucursales?.length || 0), 0) || 0), 0) || 0}
                      </p>
                      <p className="text-xs text-green-600">Sucursales</p>
                    </div>
                  </div>

                  {/* Árbol de estructura */}
                  <div className="border rounded-lg divide-y">
                    {(estructuraData.empresas || []).map((empresa) => (
                      <div key={empresa.id} className="p-4">
                        <div className="flex items-center gap-2 mb-3">
                          <div className="bg-indigo-100 p-2 rounded">
                            <Building2 className="h-5 w-5 text-indigo-600" />
                          </div>
                          <div>
                            <p className="font-semibold text-zinc-800">{empresa.nombre}</p>
                            <p className="text-xs text-zinc-500">Código: {empresa.codigo}</p>
                          </div>
                          <Badge variant="outline" className="ml-auto text-xs">
                            {empresa.unidades_negocio?.length || 0} unidades
                          </Badge>
                        </div>

                        {/* Unidades de negocio */}
                        <div className="ml-8 space-y-3">
                          {(empresa.unidades_negocio || []).map((unidad) => (
                            <div key={unidad.id} className="bg-zinc-50 p-3 rounded-lg">
                              <div className="flex items-center gap-2 mb-2">
                                <div className="bg-purple-100 p-1.5 rounded">
                                  <Warehouse className="h-4 w-4 text-purple-600" />
                                </div>
                                <div>
                                  <p className="font-medium text-sm text-zinc-700">{unidad.nombre}</p>
                                  <p className="text-xs text-zinc-500">
                                    {unidad.codigo} • {unidad.tipo_unidad || 'N/A'}
                                  </p>
                                </div>
                                <Badge variant="outline" className="ml-auto text-xs bg-white">
                                  {unidad.sucursales?.length || 0} sucursales
                                </Badge>
                              </div>

                              {/* Sucursales */}
                              {(unidad.sucursales || []).length > 0 && (
                                <div className="ml-6 mt-2 flex flex-wrap gap-2">
                                  {(unidad.sucursales || []).map((sucursal) => (
                                    <span
                                      key={sucursal.id}
                                      className="inline-flex items-center gap-1 px-2 py-1 bg-green-50 text-green-700 rounded text-xs border border-green-200"
                                    >
                                      <Server className="h-3 w-3" />
                                      {sucursal.nombre}
                                    </span>
                                  ))}
                                </div>
                              )}
                            </div>
                          ))}
                        </div>
                      </div>
                    ))}
                  </div>

                  {/* Información de mapeo (si existe) */}
                  {mapeoData && mapeoData.mapeos?.length > 0 && (
                    <div className="mt-6 border-t pt-4">
                      <p className="text-sm font-medium text-zinc-700 mb-3 flex items-center gap-2">
                        <Server className="h-4 w-4" />
                        Mapeo Servidor ↔ Sucursal ({mapeoData.total} registros)
                      </p>
                      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2">
                        {mapeoData.mapeos.slice(0, 9).map((m) => (
                          <div key={`${m.server_id}-${m.sucursal_id}`} className="text-xs bg-zinc-50 p-2 rounded flex items-center gap-2">
                            <Server className="h-3 w-3 text-blue-500" />
                            <span className="font-medium">{m.server_name || m.server_id}</span>
                            <span className="text-zinc-400">→</span>
                            <span className="text-zinc-600">{m.sucursal_id}</span>
                          </div>
                        ))}
                      </div>
                      {mapeoData.total > 9 && (
                        <p className="text-xs text-zinc-400 mt-2">
                          +{mapeoData.total - 9} mapeos adicionales
                        </p>
                      )}
                    </div>
                  )}

                  {/* Nota de estado */}
                  <div className="bg-green-50 border border-green-200 rounded-lg p-3 mt-4">
                    <p className="text-xs text-green-700">
                      <strong>Estructura Organizacional:</strong> Esta información muestra la jerarquía de la empresa.
                      El filtrado de alcance RBAC ya está activo en los módulos piloto (Usuarios).
                    </p>
                  </div>
                </div>
              )}
            </CardContent>
          </Card>
        </TabsContent>
        )}

        {/* ============= TAB BITÁCORA RBAC (FASE 12) ============= */}
        {canViewTab('bitacora') && (
          <TabsContent value="bitacora" className="mt-6" data-testid="bitacora-content">
            <BitacoraRBAC />
          </TabsContent>
        )}

      </Tabs>


      {/* Modal Configurar Permisos Catálogos */}
      {modalPermisosCatalogos && usuarioSeleccionadoCat && (
        <div className="fixed inset-0 bg-black/60 flex items-center justify-center z-50 p-4">
          <div className="bg-white rounded-xl shadow-2xl w-full max-w-lg max-h-[90vh] overflow-hidden flex flex-col">
            <div className="bg-zinc-800 text-white px-6 py-4 flex items-center justify-between">
              <h2 className="text-lg font-semibold flex items-center gap-2">
                <Settings className="h-5 w-5" />
                Permisos de {usuarioSeleccionadoCat.name || usuarioSeleccionadoCat.email}
              </h2>
              <button onClick={() => setModalPermisosCatalogos(false)} className="p-1 hover:bg-white/20 rounded">
                <X className="h-5 w-5" />
              </button>
            </div>

            <div className="p-6 space-y-4 overflow-y-auto flex-1">
              {/* SuperAdministrador tiene acceso total automático */}
              {isSuperAdmin(usuarioSeleccionadoCat?.role) ? (
                <div className="bg-gradient-to-r from-amber-50 to-yellow-50 border border-amber-200 rounded-lg p-6 text-center">
                  <div className="text-4xl mb-3">👑</div>
                  <h3 className="font-bold text-amber-800 text-lg mb-2">Acceso Total</h3>
                  <p className="text-amber-700 text-sm">
                    El SuperAdministrador tiene acceso completo al 100% de la aplicación
                    sin restricción alguna. No requiere configuración de permisos.
                  </p>
                  <div className="mt-4 flex flex-wrap justify-center gap-2">
                    <Badge className="bg-green-100 text-green-700">✓ Todos los catálogos</Badge>
                    <Badge className="bg-green-100 text-green-700">✓ Solicitar</Badge>
                    <Badge className="bg-green-100 text-green-700">✓ Autorizar</Badge>
                    <Badge className="bg-green-100 text-green-700">✓ Liberar</Badge>
                  </div>
                </div>
              ) : (
              <>
              <div className="space-y-3">
                <p className="text-xs font-semibold text-zinc-600 uppercase tracking-wide">Permisos de Flujo</p>

                <div className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    id="puede-solicitar"
                    checked={formPermisosCat.puede_solicitar}
                    onChange={(e) => setFormPermisosCat({...formPermisosCat, puede_solicitar: e.target.checked})}
                    className="h-4 w-4"
                  />
                  <Label htmlFor="puede-solicitar" className="cursor-pointer">
                    Puede solicitar altas en catálogos
                  </Label>
                </div>

                <div className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    id="puede-autorizar"
                    checked={formPermisosCat.puede_autorizar}
                    onChange={(e) => setFormPermisosCat({...formPermisosCat, puede_autorizar: e.target.checked})}
                    className="h-4 w-4"
                  />
                  <Label htmlFor="puede-autorizar" className="cursor-pointer">
                    Puede autorizar altas (Nivel 1 - Aprobación)
                  </Label>
                </div>

                <div className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    id="puede-liberar"
                    checked={formPermisosCat.puede_liberar}
                    onChange={(e) => setFormPermisosCat({...formPermisosCat, puede_liberar: e.target.checked})}
                    className="h-4 w-4"
                  />
                  <Label htmlFor="puede-liberar" className="cursor-pointer">
                    Puede liberar/activar altas (Nivel 2 - Sistemas)
                  </Label>
                </div>
              </div>

              <div className="space-y-2">
                <Label>Catálogos Permitidos:</Label>
                <div className="grid grid-cols-2 gap-2 p-3 border rounded-lg max-h-[300px] overflow-y-auto">
                    {Object.entries(
                      catalogosDisponibles.reduce((acc, cat) => {
                        const modulo = cat.modulo || cat.TipoConfiguracion || cat.tipo_configuracion || 'Catálogos Workflow';
                        if (!acc[modulo]) {
                          acc[modulo] = [];
                        }
                        acc[modulo].push(cat);
                        return acc;
                      }, {})
                    ).map(([modulo, catalogos]) => (
                      <div key={modulo} className="col-span-2 rounded-lg border border-zinc-100 bg-zinc-50/60 p-2">
                        <p className="px-2 pb-2 text-sm font-semibold text-zinc-900">{modulo}</p>
                        <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                          {catalogos.map((cat) => (
                            <label key={cat.id} className="flex items-center gap-2 p-2 hover:bg-white rounded cursor-pointer">
                              <input
                                type="checkbox"
                                checked={(formPermisosCat.catalogos_permitidos || []).map(String).includes(String(cat.id))}
                                onChange={(e) => {
                                  if (e.target.checked) {
                                    setFormPermisosCat({...formPermisosCat, catalogos_permitidos: Array.from(new Set([...(formPermisosCat.catalogos_permitidos || []).map(String), String(cat.id)]))});
                                  } else {
                                    setFormPermisosCat({...formPermisosCat, catalogos_permitidos: (formPermisosCat.catalogos_permitidos || []).filter(c => String(c) !== String(cat.id))});
                                  }
                                }}
                                className="h-4 w-4"
                              />
                              <div>
                                <span className="text-sm font-medium">{cat.nombre}</span>
                                <span className="text-xs text-zinc-500 block">{cat.descripcion || cat.codigo || cat.modulo}</span>
                              </div>
                            </label>
                          ))}
                        </div>
                      </div>
                    ))}
                </div>
              </div>
              </>
              )}
            </div>

            <div className="border-t px-6 py-4 flex justify-end gap-2 bg-zinc-50">
              <Button variant="outline" onClick={() => setModalPermisosCatalogos(false)}>Cancelar</Button>
              <Button onClick={handleGuardarPermisosCatalogos} disabled={savingPermisosCat} data-testid="btn-guardar-permisos-cat">
                {savingPermisosCat ? <RefreshCw className="h-4 w-4 animate-spin mr-1" /> : <Check className="h-4 w-4 mr-1" />}
                Guardar Permisos
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* Dialog integrado SEC_RBAC Frente 2: Alta / Edición / Reactivación con configuración anidada */}
      <Dialog open={dialogOpen} onOpenChange={(open) => { setDialogOpen(open); if (!open) setActivationReadinessError(null); }}>
        <DialogContent className="max-w-2xl max-h-[90vh] overflow-y-auto" data-testid="user-integrated-dialog">
          <DialogHeader>
            <DialogTitle>
              {dialogIntent === 'reactivate'
                ? 'Configurar y Reactivar Usuario'
                : editMode
                  ? 'Editar Usuario'
                  : 'Nuevo Usuario (Alta Integrada)'}
            </DialogTitle>
            <DialogDescription>
              {dialogIntent === 'reactivate'
                ? 'Completa rol, empresas y alcance operativo canónico antes de activar la cuenta sin perder tus cambios.'
                : editMode
                  ? 'Actualiza los datos, rol y alcance corporativo del usuario. La contraseña solo cambia si capturas una nueva.'
                  : 'Crea un usuario como borrador INACTIVO o complétalo con rol, empresa y alcance operativo para activarlo de forma segura.'}
            </DialogDescription>
          </DialogHeader>

          {activationReadinessError && (
            <div
              className="rounded-md border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900 space-y-1.5"
              data-testid="user-activation-readiness-banner"
            >
              <div className="font-semibold flex items-center gap-1.5">
                <AlertTriangle className="h-4 w-4 text-amber-700 shrink-0" />
                <span>Activación bloqueada (fail-closed): faltan requisitos obligatorios</span>
              </div>
              <ul className="list-disc pl-5 space-y-0.5">
                {(activationReadinessError.missing_requirements || []).map((reqItem, idx) => (
                  <li key={`${reqItem.code || idx}`}>
                    <span className="font-medium">{reqItem.label || reqItem.code}:</span> {reqItem.message}
                  </li>
                ))}
              </ul>
            </div>
          )}

          <form onSubmit={handleSubmit} className="space-y-4">
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div className="space-y-2">
                <Label>Nombre</Label>
                <Input value={formData.name} onChange={(e) => setFormData({...formData, name: e.target.value})} required data-testid="user-name-input" />
              </div>
              <div className="space-y-2">
                <Label>Email</Label>
                <Input type="email" value={formData.email} onChange={(e) => setFormData({...formData, email: e.target.value})} required data-testid="user-email-input" />
              </div>
            </div>

            <div className="space-y-2">
              <Label>{editMode ? 'Nueva Contraseña (dejar vacío para no cambiar)' : 'Contraseña'}</Label>
              <PasswordInput
                value={formData.password}
                onChange={(e) => setFormData({...formData, password: e.target.value})}
                required={!editMode}
                maxLength={128}
                placeholder={editMode ? "Dejar vacío para mantener" : "••••••••"}
                data-testid="user-password-input"
              />
              {(!editMode || formData.password) && (
                <PasswordRules password={formData.password} compact />
              )}
            </div>

            <div className="space-y-2">
              <div className="flex items-center justify-between gap-2">
                <Label>Rol canónico</Label>
                {canCreateRoles() && (
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() => {
                      if (!loadedSecondaryTabs.roles) {
                        setLoadedSecondaryTabs((prev) => ({ ...prev, roles: true }));
                        loadModulos();
                      }
                      openRoleDialog(null);
                    }}
                    data-testid="nested-create-role-button"
                  >
                    <Plus className="h-3.5 w-3.5 mr-1" />
                    Nuevo rol
                  </Button>
                )}
              </div>
              <Select value={formData.role} onValueChange={(v) => setFormData({...formData, role: v})}>
                <SelectTrigger data-testid="user-role-select">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {roles.length > 0 ? (
                    roles
                      .filter(role => {
                        if (getRoleDefinitionLevel(role) >= 100 && !canAssignSuperAdmin()) {
                          return false;
                        }
                        return true;
                      })
                      .map((role) => (
                        <SelectItem key={role.id || role.nombre} value={role.nombre}>
                          {role.nombre}
                        </SelectItem>
                      ))
                  ) : (
                    <SelectItem value={formData.role || 'SIN_ROLES'} disabled>
                      No hay roles canónicos disponibles
                    </SelectItem>
                  )}
                </SelectContent>
              </Select>
            </div>

            {/* Selector integrado de Empresas Corporativas (dbo.Usuario_EmpresasAsignacion) */}
            <div className="rounded-md border border-zinc-200 p-3 space-y-2" data-testid="nested-companies-section">
              <div className="flex items-center justify-between">
                <Label className="text-xs font-semibold text-zinc-700">
                  Empresas corporativas asignadas ({selectedEmpresasIds.length})
                </Label>
                {scopeCatalogMeta.status === 'error' && (
                  <Button type="button" variant="ghost" size="sm" onClick={() => loadAdminScopeCatalog()}>
                    Reintentar catálogo
                  </Button>
                )}
              </div>
              {scopeCatalogMeta.status === 'loading' ? (
                <p className="text-xs text-zinc-500">Cargando catálogo canónico de empresas...</p>
              ) : (scopeCatalogMeta.empresas || []).length > 0 ? (
                <div className="flex flex-wrap gap-1.5 max-h-28 overflow-y-auto">
                  {(scopeCatalogMeta.empresas || []).map((emp) => {
                    const eid = Number(emp.id ?? emp.EmpresaID);
                    const checked = selectedEmpresasIds.includes(eid);
                    return (
                      <button
                        key={eid}
                        type="button"
                        onClick={() => toggleSelectedEmpresa(eid)}
                        className={`px-2 py-1 rounded text-xs border transition-colors ${
                          checked
                            ? 'bg-zinc-900 text-white border-zinc-900'
                            : 'bg-white text-zinc-700 border-zinc-300 hover:bg-zinc-50'
                        }`}
                        data-testid={`nested-company-chip-${eid}`}
                      >
                        {emp.nombre || emp.codigo || `Empresa ${eid}`}
                      </button>
                    );
                  })}
                </div>
              ) : (
                <p className="text-xs text-zinc-500">Sin empresas disponibles en catálogo de alcance.</p>
              )}
            </div>

            {/* Resumen y acceso anidado a Permisos / Servidores / Sucursales / Almacenes */}
            <div className="rounded-md border border-zinc-200 p-3 flex items-center justify-between gap-3" data-testid="nested-scope-summary">
              <div className="text-xs text-zinc-600 space-y-0.5">
                <div className="font-semibold text-zinc-800">Alcance operativo (Servidores / Sucursales / Almacenes)</div>
                <div>
                  {permissionsData.allowed_servers?.length || 0} servidor(es) ·{' '}
                  {Object.values(permissionsData.allowed_sucursales || {}).reduce((acc, arr) => acc + (arr?.length || 0), 0)} sucursal(es) ·{' '}
                  {Object.values(permissionsData.allowed_warehouses || {}).reduce((acc, arr) => acc + (arr?.length || 0), 0)} almacén(es)
                </div>
              </div>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => {
                  const currentTarget = selectedUser || {
                    id: editUserId || 'draft',
                    name: formData.name || 'Nuevo borrador',
                    email: formData.email || '',
                    allowed_servers: permissionsData.allowed_servers || [],
                    allowed_sucursales: permissionsData.allowed_sucursales || {},
                    allowed_warehouses: permissionsData.allowed_warehouses || {},
                  };
                  setSelectedUser(currentTarget);
                  setPermissionsSaveError('');
                  setConfirmPermissionsSave(false);
                  setPermissionsDialogOpen(true);
                  if (scopeCatalogMeta.status !== 'loaded') {
                    loadAdminScopeCatalog();
                  }
                }}
                data-testid="nested-configure-scope-button"
              >
                <Settings className="h-3.5 w-3.5 mr-1" />
                Configurar alcance
              </Button>
            </div>

            <DialogFooter className="flex flex-wrap gap-2 justify-end">
              <Button type="button" variant="outline" onClick={() => setDialogOpen(false)} disabled={savingUser}>
                Cancelar
              </Button>
              {!editMode ? (
                <>
                  <Button
                    type="button"
                    variant="outline"
                    disabled={savingUser}
                    onClick={() => submitUserIntegrated({ activateNow: false })}
                    data-testid="submit-user-draft-button"
                  >
                    Guardar borrador (Inactivo)
                  </Button>
                  <Button
                    type="button"
                    disabled={savingUser}
                    className="bg-zinc-900 text-zinc-50"
                    onClick={() => submitUserIntegrated({ activateNow: true })}
                    data-testid="submit-user-activate-button"
                  >
                    Crear y Activar
                  </Button>
                </>
              ) : dialogIntent === 'reactivate' ? (
                <>
                  <Button
                    type="button"
                    variant="outline"
                    disabled={savingUser}
                    onClick={() => submitUserIntegrated({ activateNow: false })}
                    data-testid="submit-user-draft-button"
                  >
                    Guardar sin activar
                  </Button>
                  <Button
                    type="submit"
                    disabled={savingUser}
                    className="bg-green-700 text-white hover:bg-green-800"
                    data-testid="submit-user-button"
                  >
                    Guardar y Activar
                  </Button>
                </>
              ) : (
                <Button
                  type="submit"
                  disabled={savingUser}
                  className="bg-zinc-900 text-zinc-50"
                  data-testid="submit-user-button"
                >
                  Guardar cambios
                </Button>
              )}
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      {/* Dialog para permisos de alcance operativo (P0) */}
      <Dialog
        open={permissionsDialogOpen}
        onOpenChange={(open) => {
          setPermissionsDialogOpen(open);
          if (!open) {
            setConfirmPermissionsSave(false);
            setPermissionsSaveError('');
          }
        }}
      >
        <DialogContent className="max-w-4xl max-h-[88vh] overflow-y-auto" data-testid="permissions-scope-dialog">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Shield className="h-5 w-5 text-zinc-700" />
              Alcance Operativo de {selectedUser?.name}
            </DialogTitle>
            <DialogDescription>
              Asigna servidores, sucursales y almacenes físicos de Inventarios dentro de tu alcance RBAC autorizado.
              <span className="block text-xs text-zinc-500 mt-1" data-testid="permissions-user-traceability">
                UsuarioID: {selectedUser?.usuario_id ?? selectedUser?.UsuarioID ?? selectedUser?.id ?? 'N/A'}
                {' · '}
                PublicUUID: {selectedUser?.public_uuid || selectedUser?.PublicUUID || 'No disponible'}
                {' · '}
                Rol: {selectedUser?.role || 'N/A'}
              </span>
            </DialogDescription>
          </DialogHeader>

          {/* Barra de conteos y aviso de Inventarios */}
          <div className="space-y-3 border-b pb-3">
            <div className="grid grid-cols-3 gap-2 text-xs" data-testid="permissions-counts-bar">
              <div className="bg-zinc-50 border rounded p-2">
                <span className="text-zinc-500 block">Servidores</span>
                <span className="font-semibold text-zinc-900">
                  {permissionsCounts.selectedServers} / {permissionsCounts.eligibleServers} elegibles
                </span>
              </div>
              <div className="bg-purple-50 border border-purple-100 rounded p-2">
                <span className="text-purple-600 block">Sucursales</span>
                <span className="font-semibold text-purple-900">
                  {permissionsCounts.selectedSuc} / {permissionsCounts.eligibleSuc} elegibles
                </span>
              </div>
              <div className="bg-blue-50 border border-blue-100 rounded p-2">
                <span className="text-blue-600 block">Almacenes (Inventarios)</span>
                <span className="font-semibold text-blue-900">
                  {permissionsCounts.selectedAlm} / {permissionsCounts.eligibleAlm} elegibles
                </span>
              </div>
            </div>

            <div className="flex items-start gap-2 bg-sky-50 border border-sky-200 rounded p-2 text-xs text-sky-800" data-testid="inventarios-scope-notice">
              <Info className="h-4 w-4 shrink-0 mt-0.5" />
              <span>
                Los almacenes asignados aplican al alcance de visibilidad en Inventarios (<code>Usuario_AlmacenesAsignacion</code>).
                Seleccionar un almacén no genera movimientos de inventario ni altera existencias.
              </span>
            </div>

            {/* 4 vistas independientes: Grupo != Corporativo != Empresa != Servidor */}
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap gap-1" role="tablist" aria-label="Vistas de alcance operativo">
                {[
                  { id: 'grupo', label: 'Ver por Grupo', icon: FolderTree },
                  { id: 'corporativo', label: 'Ver por Corporativo', icon: Briefcase },
                  { id: 'empresa', label: 'Ver por Empresa', icon: Building2 },
                  { id: 'servidor', label: 'Ver por Servidor', icon: Server },
                ].map(({ id, label, icon: ViewIcon }) => (
                  <Button
                    key={id}
                    type="button"
                    size="sm"
                    variant={permissionsViewMode === id ? 'default' : 'outline'}
                    onClick={() => setPermissionsViewMode(id)}
                    data-testid={`permissions-view-${id}`}
                    className="text-xs h-8"
                  >
                    <ViewIcon className="h-3.5 w-3.5 mr-1" />
                    {label}
                  </Button>
                ))}
              </div>
              <div className="relative min-w-[200px] flex-1 max-w-xs">
                <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-zinc-400" />
                <Input
                  value={permissionsSearch}
                  onChange={(e) => setPermissionsSearch(e.target.value)}
                  placeholder="Filtrar servidor, sucursal o almacén..."
                  className="pl-8 h-8 text-xs"
                  data-testid="permissions-search-input"
                />
              </div>
            </div>

            {/* Selección masiva respetando alcance RBAC */}
            <div className="flex flex-wrap items-center gap-1.5 bg-zinc-50 border rounded p-2" data-testid="permissions-bulk-toolbar">
              <span className="text-xs font-medium text-zinc-600 mr-1">Selección masiva (elegibles):</span>
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="h-7 text-xs"
                onClick={() => bulkSetScopeForServers(filteredPermissionServers, { selectServers: true, selectSucursales: true, selectAlmacenes: true })}
                data-testid="bulk-select-all"
              >
                Todo elegible
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="h-7 text-xs"
                onClick={() => bulkSetScopeForServers(filteredPermissionServers, { selectServers: false })}
                data-testid="bulk-deselect-all"
              >
                Limpiar todo
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="h-7 text-xs"
                onClick={() => bulkSetScopeForServers(filteredPermissionServers, { selectServers: true })}
                data-testid="bulk-select-servers"
              >
                Todos los servidores
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="h-7 text-xs"
                onClick={() => bulkSetScopeForServers(filteredPermissionServers, { selectSucursales: true })}
                data-testid="bulk-select-sucursales"
              >
                Todas las sucursales
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="h-7 text-xs"
                onClick={() => bulkSetScopeForServers(filteredPermissionServers, { selectAlmacenes: true })}
                data-testid="bulk-select-almacenes"
              >
                Todos los almacenes
              </Button>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                className="h-7 text-xs ml-auto"
                onClick={retryFailedCatalogs}
                data-testid="retry-all-catalogs-button"
              >
                <RotateCcw className="h-3.5 w-3.5 mr-1" />
                Reintentar catálogos
              </Button>
            </div>

            {/* Alerta explícita de error o falta de autorización del catálogo principal */}
            {scopeCatalogMeta.status === 'unauthorized' && (
              <div className="flex items-start gap-2 bg-red-50 border border-red-200 rounded p-3 text-xs text-red-800" data-testid="scope-catalog-unauthorized">
                <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5" />
                <div className="flex-1">
                  <p className="font-semibold">Sin autorización para consultar el catálogo de alcance</p>
                  <p>{scopeCatalogMeta.errorMessage}</p>
                </div>
              </div>
            )}

            {scopeCatalogMeta.status === 'error' && (
              <div className="flex items-start justify-between gap-2 bg-amber-50 border border-amber-200 rounded p-3 text-xs text-amber-900" data-testid="scope-catalog-error">
                <div className="flex items-start gap-2">
                  <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
                  <div>
                    <p className="font-semibold">Error HTTP al cargar el catálogo de alcance</p>
                    <p>{scopeCatalogMeta.errorMessage}</p>
                  </div>
                </div>
                <Button type="button" size="sm" variant="outline" className="h-7 text-xs" onClick={() => loadAdminScopeCatalog()}>
                  Reintentar
                </Button>
              </div>
            )}

            {permissionsSaveError && (
              <div className="flex items-start gap-2 bg-red-50 border border-red-200 rounded p-3 text-xs text-red-800" data-testid="permissions-save-error">
                <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
                <span>{permissionsSaveError}</span>
              </div>
            )}
          </div>

          <div className="space-y-4 py-2">
            {servers.length === 0 ? (
              <p className="text-zinc-500 text-sm">No hay servidores configurados en EDARSAHUB.</p>
            ) : permissionViewGroups.length === 0 ? (
              <p className="text-zinc-500 text-sm">Ningún servidor coincide con el filtro actual.</p>
            ) : (
              permissionViewGroups.map((group) => (
                <div key={group.key} className="border rounded-lg p-3 space-y-3 bg-white" data-testid={`permission-group-${group.kind}`}>
                  {permissionsViewMode !== 'servidor' && (
                    <div className="flex flex-wrap items-center justify-between gap-2 border-b pb-2">
                      <div>
                        <p className="text-sm font-semibold text-zinc-800 flex items-center gap-2">
                          {group.title}
                          <Badge variant="outline" className="text-[11px]">{group.servers.length} servidor(es)</Badge>
                        </p>
                        <p className="text-xs text-zinc-500">{group.subtitle}</p>
                      </div>
                      <div className="flex items-center gap-1.5">
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          className="h-7 text-xs"
                          onClick={() => bulkSetScopeForServers(group.servers, { selectServers: true, selectSucursales: true, selectAlmacenes: true })}
                          data-testid={`group-select-all-${group.key}`}
                        >
                          Seleccionar todo el bloque
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          className="h-7 text-xs"
                          onClick={() => bulkSetScopeForServers(group.servers, { selectServers: false })}
                          data-testid={`group-deselect-all-${group.key}`}
                        >
                          Deseleccionar bloque
                        </Button>
                      </div>
                    </div>
                  )}

                  <div className="space-y-3">
                    {group.servers.map((server) => {
                      const isServerSelected = isServerIdSelected(permissionsData.allowed_servers, server.id);
                      const selectedSucs = getSelectedCodesForServer(permissionsData.allowed_sucursales, server.id);
                      const selectedAlms = getSelectedCodesForServer(permissionsData.allowed_warehouses, server.id);
                      const sucEntry = sucursalesCatalog[server.id] || { status: 'idle', items: [], message: '' };
                      const almEntry = almacenesCatalog[server.id] || { status: 'idle', items: [], message: '' };
                      const depEntry = departamentosCatalog[server.id] || { status: 'idle', items: [], message: '' };
                      const rel = serverHierarchyMap[server.id] || { empresas: [] };

                      return (
                        <div key={`${group.key}-${server.id}`} className="border rounded-lg p-3 bg-zinc-50/40" data-testid={`server-scope-card-${server.id}`}>
                          <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
                            <div className="flex items-center gap-3">
                              <Checkbox
                                id={`srv-${group.key}-${server.id}`}
                                checked={isServerSelected}
                                onCheckedChange={() => toggleServer(server.id)}
                              />
                              <label htmlFor={`srv-${group.key}-${server.id}`} className="cursor-pointer flex flex-wrap items-center gap-2 font-medium text-sm">
                                <Server className="h-4 w-4 text-zinc-600" />
                                {server.name}
                                <Badge variant="outline" className="text-xs">{server.system_type}</Badge>
                                {(rel.empresas || []).map((emp) => (
                                  <Badge key={emp.id} variant="outline" className="text-[11px] bg-indigo-50 text-indigo-700 border-indigo-200">
                                    {emp.nombre}
                                  </Badge>
                                ))}
                              </label>
                            </div>
                            <div className="flex items-center gap-2 text-xs text-zinc-500">
                              <span>{selectedSucs.length} suc.</span>
                              <span>·</span>
                              <span>{selectedAlms.length} alm.</span>
                            </div>
                          </div>

                          {isServerSelected && (
                            <div className="ml-6 space-y-3 mt-2">
                              {/* Sucursales con estados explícitos */}
                              <div className="bg-purple-50/80 border border-purple-100 p-3 rounded" data-testid={`sucursales-panel-${server.id}`}>
                                <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
                                  <div className="flex items-center gap-2 text-xs font-semibold text-purple-800">
                                    <Building2 className="h-4 w-4" />
                                    Sucursales ({selectedSucs.length} / {sucEntry.items.length} seleccionadas)
                                  </div>
                                  <div className="flex items-center gap-1.5">
                                    {sucEntry.status === 'loaded' && (
                                      <>
                                        <Button
                                          type="button"
                                          size="sm"
                                          variant="ghost"
                                          className="h-6 px-2 text-[11px] text-purple-800"
                                          onClick={() => bulkSetScopeForServers([server], { selectSucursales: true })}
                                        >
                                          Todas
                                        </Button>
                                        <Button
                                          type="button"
                                          size="sm"
                                          variant="ghost"
                                          className="h-6 px-2 text-[11px] text-purple-800"
                                          onClick={() => bulkSetScopeForServers([server], { selectSucursales: false })}
                                        >
                                          Ninguna
                                        </Button>
                                      </>
                                    )}
                                    {(sucEntry.status === 'error' || sucEntry.status === 'unauthorized') && (
                                      <Button
                                        type="button"
                                        size="sm"
                                        variant="outline"
                                        className="h-6 px-2 text-[11px]"
                                        onClick={() => loadSucursalesForServer(server.id, { force: true })}
                                        data-testid={`retry-sucursales-${server.id}`}
                                      >
                                        <RotateCcw className="h-3 w-3 mr-1" />
                                        Reintentar
                                      </Button>
                                    )}
                                  </div>
                                </div>

                                {sucEntry.status === 'loading' && (
                                  <p className="text-xs text-purple-700 flex items-center gap-1.5" data-testid={`sucursales-loading-${server.id}`}>
                                    <RefreshCw className="h-3.5 w-3.5 animate-spin" />
                                    Cargando sucursales desde EDARSAHUB...
                                  </p>
                                )}
                                {sucEntry.status === 'unauthorized' && (
                                  <p className="text-xs text-red-700 flex items-center gap-1.5" data-testid={`sucursales-unauthorized-${server.id}`}>
                                    <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
                                    Sin autorización (HTTP {sucEntry.httpStatus || 403}): {sucEntry.message}
                                  </p>
                                )}
                                {sucEntry.status === 'error' && (
                                  <p className="text-xs text-amber-800 flex items-center gap-1.5" data-testid={`sucursales-error-${server.id}`}>
                                    <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                                    Error HTTP ({sucEntry.httpStatus || 'red'}): {sucEntry.message}
                                  </p>
                                )}
                                {sucEntry.status === 'empty' && (
                                  <p className="text-xs text-zinc-600" data-testid={`sucursales-empty-${server.id}`}>
                                    Catálogo vacío: {sucEntry.message}
                                  </p>
                                )}
                                {sucEntry.status === 'loaded' && (
                                  <div className="grid grid-cols-2 md:grid-cols-3 gap-2 max-h-36 overflow-y-auto">
                                    {sucEntry.items.map((suc) => (
                                      <div key={suc.id} className="flex items-center gap-2">
                                        <Checkbox
                                          id={`suc-${group.key}-${server.id}-${suc.id}`}
                                          checked={selectedSucs.includes(suc.id)}
                                          onCheckedChange={() => toggleSucursal(server.id, suc.id)}
                                        />
                                        <label htmlFor={`suc-${group.key}-${server.id}-${suc.id}`} className="text-xs cursor-pointer">
                                          {suc.nombre || suc.id}
                                        </label>
                                      </div>
                                    ))}
                                  </div>
                                )}
                              </div>

                              {/* Almacenes Físicos (Inventarios) — entidad separada de Departamentos */}
                              <div className="bg-blue-50/80 border border-blue-100 p-3 rounded" data-testid={`almacenes-panel-${server.id}`}>
                                <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
                                  <div className="flex items-center gap-2 text-xs font-semibold text-blue-800">
                                    <Warehouse className="h-4 w-4" />
                                    Almacenes Físicos · Inventarios ({selectedAlms.length} / {almEntry.items.length} seleccionados)
                                  </div>
                                  <div className="flex items-center gap-1.5">
                                    {almEntry.status === 'loaded' && (
                                      <>
                                        <Button
                                          type="button"
                                          size="sm"
                                          variant="ghost"
                                          className="h-6 px-2 text-[11px] text-blue-800"
                                          onClick={() => bulkSetScopeForServers([server], { selectAlmacenes: true })}
                                        >
                                          Todos
                                        </Button>
                                        <Button
                                          type="button"
                                          size="sm"
                                          variant="ghost"
                                          className="h-6 px-2 text-[11px] text-blue-800"
                                          onClick={() => bulkSetScopeForServers([server], { selectAlmacenes: false })}
                                        >
                                          Ninguno
                                        </Button>
                                      </>
                                    )}
                                    {(almEntry.status === 'error' || almEntry.status === 'unauthorized') && (
                                      <Button
                                        type="button"
                                        size="sm"
                                        variant="outline"
                                        className="h-6 px-2 text-[11px]"
                                        onClick={() => loadAlmacenesForServer(server.id, { force: true })}
                                        data-testid={`retry-almacenes-${server.id}`}
                                      >
                                        <RotateCcw className="h-3 w-3 mr-1" />
                                        Reintentar
                                      </Button>
                                    )}
                                  </div>
                                </div>

                                {almEntry.status === 'loading' && (
                                  <p className="text-xs text-blue-700 flex items-center gap-1.5" data-testid={`almacenes-loading-${server.id}`}>
                                    <RefreshCw className="h-3.5 w-3.5 animate-spin" />
                                    Cargando almacenes físicos desde EDARSAHUB...
                                  </p>
                                )}
                                {almEntry.status === 'unauthorized' && (
                                  <p className="text-xs text-red-700 flex items-center gap-1.5" data-testid={`almacenes-unauthorized-${server.id}`}>
                                    <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
                                    Sin autorización (HTTP {almEntry.httpStatus || 403}): {almEntry.message}
                                  </p>
                                )}
                                {almEntry.status === 'error' && (
                                  <p className="text-xs text-amber-800 flex items-center gap-1.5" data-testid={`almacenes-error-${server.id}`}>
                                    <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                                    Error HTTP ({almEntry.httpStatus || 'red'}): {almEntry.message}
                                  </p>
                                )}
                                {almEntry.status === 'empty' && (
                                  <p className="text-xs text-zinc-600" data-testid={`almacenes-empty-${server.id}`}>
                                    Catálogo vacío: {almEntry.message}
                                  </p>
                                )}
                                {almEntry.status === 'loaded' && (
                                  <div className="grid grid-cols-2 md:grid-cols-3 gap-2 max-h-36 overflow-y-auto">
                                    {almEntry.items.map((alm) => (
                                      <div key={alm.codigo} className="flex items-center gap-2">
                                        <Checkbox
                                          id={`alm-${group.key}-${server.id}-${alm.codigo}`}
                                          checked={selectedAlms.includes(alm.codigo)}
                                          onCheckedChange={() => toggleAlmacen(server.id, alm.codigo)}
                                        />
                                        <label htmlFor={`alm-${group.key}-${server.id}-${alm.codigo}`} className="text-xs cursor-pointer">
                                          {alm.nombre} <span className="text-zinc-400">({alm.codigo})</span>
                                        </label>
                                      </div>
                                    ))}
                                  </div>
                                )}

                                {depEntry.status === 'loaded' && depEntry.items.length > 0 && (
                                  <p className="text-[11px] text-zinc-500 mt-2 border-t border-blue-100 pt-1">
                                    Departamentos informativos ({depEntry.items.length}): entidad separada de almacenes físicos.
                                  </p>
                                )}
                              </div>
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                </div>
              ))
            )}
          </div>

          {/* Confirmación explícita de cambios antes de persistir en SQL */}
          {confirmPermissionsSave && (() => {
            const diff = computePermissionsDiff();
            return (
              <div className="bg-amber-50 border border-amber-300 rounded-lg p-3 text-xs space-y-2" data-testid="permissions-save-confirmation">
                <p className="font-semibold text-amber-900">
                  Confirmar actualización de alcance operativo para {selectedUser?.name}
                </p>
                <p className="text-amber-800">
                  Servidores: +{diff.serversAdded} / -{diff.serversRemoved} ·
                  Sucursales: +{diff.sucursalesAdded} / -{diff.sucursalesRemoved} ·
                  Almacenes: +{diff.almacenesAdded} / -{diff.almacenesRemoved}
                  {!diff.hasChanges && ' (sin cambios respecto al estado cargado)'}
                </p>
                <div className="flex justify-end gap-2">
                  <Button type="button" size="sm" variant="outline" onClick={() => setConfirmPermissionsSave(false)} disabled={savingPermissions}>
                    Revisar
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    onClick={savePermissions}
                    disabled={savingPermissions}
                    className="bg-zinc-900 text-zinc-50"
                    data-testid="confirm-save-permissions-button"
                  >
                    {savingPermissions ? 'Guardando...' : 'Confirmar y Guardar en SQL'}
                  </Button>
                </div>
              </div>
            );
          })()}

          <DialogFooter>
            <Button variant="outline" onClick={() => setPermissionsDialogOpen(false)} disabled={savingPermissions}>Cancelar</Button>
            <Button
              onClick={requestSavePermissions}
              disabled={savingPermissions}
              className="bg-zinc-900 text-zinc-50"
              data-testid="save-permissions-button"
            >
              {savingPermissions ? 'Guardando...' : 'Guardar Permisos'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Dialog para crear/editar rol */}
      <Dialog open={roleDialogOpen} onOpenChange={setRoleDialogOpen}>
        <DialogContent className="max-w-2xl max-h-[80vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>{editingRole ? 'Editar Rol' : 'Nuevo Rol'}</DialogTitle>
            <DialogDescription>
              {editingRole?.es_sistema
                ? 'Este es un rol de sistema. Solo puedes modificar la descripción y permisos.'
                : 'Define el nombre, descripción y permisos del rol'}
            </DialogDescription>
          </DialogHeader>
          <form onSubmit={handleRoleSubmit} className="space-y-4">
            <div className="grid grid-cols-2 gap-4">
              <div className="space-y-2">
                <Label>Nombre del Rol</Label>
                <Input
                  value={roleFormData.nombre}
                  onChange={(e) => setRoleFormData({...roleFormData, nombre: e.target.value})}
                  required
                  disabled={editingRole?.es_sistema}
                  placeholder="Ej: Auditor, Gerente, etc."
                  data-testid="role-name-input"
                />
              </div>
              <div className="space-y-2">
                <Label>Descripción</Label>
                <Input
                  value={roleFormData.descripcion}
                  onChange={(e) => setRoleFormData({...roleFormData, descripcion: e.target.value})}
                  placeholder="Breve descripción del rol"
                  data-testid="role-desc-input"
                />
              </div>
            </div>

            <div className="space-y-2">
              <Label>Permisos RBAC por Módulo y Acción</Label>
              <p className="text-xs text-zinc-500 mb-2">
                Selecciona las acciones efectivas permitidas para cada módulo.
              </p>

              {(() => {
                // Recorrer exclusivamente la jerarquía de Usuario_Modulos devuelta por SQL.
                const nodes = modulos.filter(m => m && m.id != null);
                const byId = new Map(nodes.map(m => [String(m.id), m]));
                const kids = new Map();
                const roots = [];
                nodes.forEach(node => {
                  const parent = node.modulo_padre_id ?? node.padre_id;
                  if (parent != null && byId.has(String(parent)) && String(parent) !== String(node.id)) {
                    if (!kids.has(String(parent))) kids.set(String(parent), []);
                    kids.get(String(parent)).push(node);
                  } else roots.push(node);
                });
                const collect = (node, seen = new Set()) => {
                  const id = String(node.id);
                  if (seen.has(id)) return [];
                  seen.add(id);
                  return [
                    ...(node.acciones || []).map(a => ({
                      modulo_id: id, accion_id: Number(a.accion_id), accion_codigo: a.accion_codigo || ''
                    })),
                    ...(kids.get(id) || []).flatMap(child => collect(child, seen))
                  ].filter(p => Number.isInteger(p.accion_id));
                };
                const token = p => `${String(p.modulo_id)}:${Number(p.accion_id)}`;
                const current = new Set((roleFormData.permisos || []).map(token));
                const initial = new Set((editingRole?.permisos || []).map(token));
                const bulk = (node, enable) => {
                  const pairs = collect(node);
                  const target = new Set(pairs.map(token));
                  setRoleFormData(previous => {
                    const retained = (previous.permisos || []).filter(p => !target.has(token(p)));
                    return {...previous, permisos: enable ? [...retained, ...pairs] : retained};
                  });
                };
                const search = searchRoles.trim().toLocaleLowerCase();
                const matches = (node, seen = new Set()) => {
                  if (seen.has(String(node.id))) return false;
                  seen.add(String(node.id));
                  return !search ||
                    [node.nombre, node.codigo, ...(node.acciones || []).map(a => a.accion_nombre || a.accion_codigo)]
                      .some(x => String(x || '').toLocaleLowerCase().includes(search)) ||
                    (kids.get(String(node.id)) || []).some(child => matches(child, seen));
                };
                const branch = (node, seen = new Set()) => {
                  if (seen.has(String(node.id)) || !matches(node)) return null;
                  const visited = new Set(seen); visited.add(String(node.id));
                  const entries = collect(node);
                  const n = entries.filter(p => current.has(token(p))).length;
                  const summary = !entries.length ? 'Sin acciones' : n === 0 ? 'Ninguno' :
                    n === entries.length ? 'Todos' : 'Parcial';
                  return (
                    <details key={String(node.id)} open={Boolean(search)} className="border-b p-3">
                      <summary className="cursor-pointer flex justify-between gap-2">
                        <span>{node.nombre || node.codigo} <span className="text-xs text-zinc-500">{node.codigo}</span></span>
                        <span className="text-xs">{summary}: {n}/{entries.length}</span>
                      </summary>
                      <div className="ml-3 mt-2 space-y-2 border-l pl-3">
                        {entries.length > 0 && <div className="flex gap-2" data-testid="rbac-tree-bulk-actions">
                          <Button type="button" size="sm" variant="outline" onClick={() => bulk(node, true)}>Conceder rama</Button>
                          <Button type="button" size="sm" variant="outline" onClick={() => bulk(node, false)}>Quitar rama</Button>
                        </div>}
                        {(node.acciones || []).map(a => <label key={`${node.id}:${a.accion_id}`} className="flex items-center gap-2 text-xs">
                          <Checkbox checked={hasRolePermission(node.id, a.accion_id)} onCheckedChange={() => togglePermiso(node, a)}/>
                          {a.accion_nombre || a.accion_codigo}
                        </label>)}
                        {(kids.get(String(node.id)) || []).map(child => branch(child, visited))}
                      </div>
                    </details>
                  );
                };
                return <div data-testid="rbac-permission-tree">
                  <Label htmlFor="rbac-tree-search">Buscar módulo o acción (compartido con filtro de roles)</Label>
                  <Input id="rbac-tree-search" value={searchRoles} onChange={e => setSearchRoles(e.target.value)}
                    placeholder="Buscar por módulo, pantalla o acción" className="mb-2"/>
                  <div role="tree" aria-label="Árbol de permisos por menú" className="max-h-[420px] overflow-auto rounded-lg border">
                    {(roots.length ? roots : nodes).filter(matches).map(node => branch(node))}
                  </div>
                  <p data-testid="rbac-permission-diff" className="mt-2 text-xs text-zinc-600">
                    Vista previa: {[...current].filter(x => !initial.has(x)).length} por conceder y
                    {' '}{[...initial].filter(x => !current.has(x)).length} por retirar.
                    Confirmar guardado del rol para aplicar los cambios.
                  </p>
                </div>;
              })()}

              <p className="text-xs text-zinc-400 mt-1">
                                {modulo.padre_nombre}
                              </p>
                            )}
                          </td>

                          <td className="px-3 py-3">
                            <div className="flex flex-wrap gap-x-4 gap-y-2">
                              {(modulo.acciones || []).map((accion) => {
                                const checkboxId =
                                  `rbac-${modulo.id}-${accion.accion_id}`;

                                return (
                                  <div
                                    key={checkboxId}
                                    className="flex items-center gap-2"
                                  >
                                    <Checkbox
                                      id={checkboxId}
                                      checked={hasRolePermission(
                                        modulo.id,
                                        accion.accion_id
                                      )}
                                      onCheckedChange={() =>
                                        togglePermiso(modulo, accion)
                                      }
                                    />

                                    <label
                                      htmlFor={checkboxId}
                                      className="cursor-pointer text-xs"
                                    >
                                      {accion.accion_nombre ||
                                        accion.accion_codigo}
                                    </label>
                                  </div>
                                );
                              })}
                            </div>
                          </td>
                        </tr>
                      ))}
                  </tbody>
                </table>
              </div>

              <p className="text-xs text-zinc-400 mt-1">
                {roleFormData.permisos.length} permiso(s) módulo/acción seleccionado(s)
              </p>
            </div>

            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setRoleDialogOpen(false)}>Cancelar</Button>
              <Button type="submit" className="bg-zinc-900 text-zinc-50" data-testid="submit-role-button">
                {editingRole ? 'Guardar Cambios' : 'Crear Rol'}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  );
};

export default Usuarios;
