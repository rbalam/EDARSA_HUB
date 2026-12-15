import React, { useCallback, useEffect, useState } from 'react';
import {
  AlertCircle,
  Bell,
  BookOpen,
  Briefcase,
  Building2,
  CheckCircle2,
  Download,
  FileClock,
  FilePlus2,
  Link2,
  Loader2,
  Pencil,
  RefreshCw,
  Settings,
  ShieldCheck,
  Trash2,
  Upload,
  UserPlus,
  Users,
  XCircle,
} from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import catalogoAmpliadoApi from '@/services/catalogoAmpliadoApi';

const emptyPersona = {
  nombre: '',
  apellido_paterno: '',
  apellido_materno: '',
  rfc: '',
  curp: '',
  fecha_nacimiento: '',
  nacionalidad: '',
  activo: true,
};
const emptyVinculo = { persona_id: '', tipo: 'usuario_id', valor: '', es_principal: true };
const emptyRelacion = {
  persona_id: '',
  rol_corporativo_id: '',
  cargo_detalle: '',
  participacion_pct: '',
  facultades: '',
  vigente_desde: '',
  vigente_hasta: '',
  activo: true,
};
const emptyDocumento = {
  tipo_documento_id: '',
  propietario_tipo: 'EMPRESA',
  persona_id: '',
  persona_empresa_rol_id: '',
  titulo: '',
  estado: 'VIGENTE',
  activo: true,
};
const emptyVersion = {
  documento_id: '',
  nombre_archivo: '',
  storage_key: '',
  mime_type: 'application/pdf',
  tamanio_bytes: '',
  sha256: '',
  fecha_emision: '',
  fecha_vencimiento: '',
  fecha_vencimiento_fuente: 'CAPTURA',
};
const emptyAlerta = { tipo_documento_id: '', usuario_objetivo_id: '', dias_antes: '30', canal: 'TAREA', activo: true };
const emptyRolCatalogo = { codigo: '', nombre: '', requiere_participacion: false, requiere_facultades: false, activo: true };
const emptyTipoDoc = {
  codigo: '',
  nombre: '',
  propietario_permitido: 'CUALQUIERA',
  requiere_vigencia: true,
  sensibilidad: 'CONFIDENCIAL',
  activo: true,
};

const VINCULO_LABELS = {
  usuario_id: 'Usuario del sistema',
  cliente_id: 'Cliente',
  proveedor_id: 'Proveedor',
  contacto_cliente_id: 'Contacto de cliente',
  contacto_proveedor_id: 'Contacto de proveedor',
};

const KARDEX_LABELS = {
  CREACION: 'Expediente creado',
  ACTUALIZACION: 'Expediente actualizado',
  NUEVA_VERSION: 'Nueva version cargada',
  VALIDACION: 'Version validada',
  RECHAZO: 'Version rechazada',
};

function message(error, fallback = 'No se pudo completar la operacion.') {
  const status = error?.response?.status;
  const detail = error?.response?.data?.detail;
  if (typeof detail === 'string' && detail) return detail;
  if (status === 401) return 'Tu sesion no es valida o expiro.';
  if (status === 403) return 'No tienes permisos para esta operacion o empresa.';
  if (status === 404) return 'No se encontro el registro solicitado.';
  if (status === 409) return 'El Catalogo Ampliado no esta activo o existe un conflicto de integridad.';
  if (status === 422) return 'Revisa los datos capturados antes de guardar.';
  return fallback;
}

const clean = value => (value === '' || value === undefined ? null : value);
const intOrNull = value => (value === '' || value === null || value === undefined ? null : Number(value));
const floatOrNull = value => (value === '' || value === null || value === undefined ? null : Number(value));

function semaforoClass(semaforo) {
  if (semaforo === 'VENCIDO') return 'bg-red-100 text-red-800 border-red-200';
  if (semaforo === 'CRITICO') return 'bg-orange-100 text-orange-800 border-orange-200';
  if (semaforo === 'PROXIMO') return 'bg-amber-100 text-amber-800 border-amber-200';
  return 'bg-emerald-100 text-emerald-800 border-emerald-200';
}

function revisionBadgeVariant(estado) {
  if (estado === 'VALIDADO') return 'default';
  if (estado === 'RECHAZADO') return 'destructive';
  return 'secondary';
}

function formatKardexDetail(detalleJson) {
  if (!detalleJson) return null;
  try {
    const parsed = typeof detalleJson === 'string' ? JSON.parse(detalleJson) : detalleJson;
    if (!parsed || typeof parsed !== 'object') return String(detalleJson);
    const parts = [];
    if (parsed.estado_anterior || parsed.estado_nuevo) {
      parts.push(`Revision: ${parsed.estado_anterior || '-'} -> ${parsed.estado_nuevo || '-'}`);
    }
    if (parsed.motivo) parts.push(`Motivo: ${parsed.motivo}`);
    if (parsed.titulo) parts.push(`Titulo: ${parsed.titulo}`);
    if (parsed.estado) parts.push(`Estado: ${parsed.estado}`);
    if (parsed.activo !== undefined) parts.push(parsed.activo ? 'Expediente activo' : 'Expediente inactivo');
    return parts.length > 0 ? parts.join(' · ') : null;
  } catch {
    return String(detalleJson);
  }
}

export default function CatalogoAmpliadoDashboard() {
  const [activeTab, setActiveTab] = useState('personas-relaciones');
  const [empresas, setEmpresas] = useState([]);
  const [empresaId, setEmpresaId] = useState('');
  const [dias, setDias] = useState('30');
  const [diasAlertaConfig, setDiasAlertaConfig] = useState('30');
  const [incluirVencidos, setIncluirVencidos] = useState(true);
  const [incluirVigentes, setIncluirVigentes] = useState(true);
  const [incluirPersonasInactivas, setIncluirPersonasInactivas] = useState(false);
  const [incluirRelacionesInactivas, setIncluirRelacionesInactivas] = useState(false);
  const [docFilters, setDocFilters] = useState({ propietario_tipo: '', tipo_documento_id: '', estado_revision: '', incluir_inactivos: false });
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const [config, setConfig] = useState(null);
  const [resumen, setResumen] = useState(null);
  const [personas, setPersonas] = useState([]);
  const [personasCatalogo, setPersonasCatalogo] = useState([]);
  const [personaSearch, setPersonaSearch] = useState('');
  const [selectedPersonaId, setSelectedPersonaId] = useState('');
  const [vinculos, setVinculos] = useState([]);
  const [vinculoDestinos, setVinculoDestinos] = useState([]);
  const [usuariosCatalogo, setUsuariosCatalogo] = useState([]);

  const [rolesCatalogo, setRolesCatalogo] = useState([]);
  const [relaciones, setRelaciones] = useState([]);
  const [tipos, setTipos] = useState([]);
  const [documentos, setDocumentos] = useState([]);
  const [selectedDocId, setSelectedDocId] = useState(null);
  const [versiones, setVersiones] = useState([]);
  const [kardex, setKardex] = useState([]);
  const [vencimientos, setVencimientos] = useState([]);
  const [alertas, setAlertas] = useState([]);
  const [alertaEventos, setAlertaEventos] = useState([]);

  const [persona, setPersona] = useState(emptyPersona);
  const [editingPersonaId, setEditingPersonaId] = useState(null);
  const [vinculo, setVinculo] = useState(emptyVinculo);
  const [relacion, setRelacion] = useState(emptyRelacion);
  const [editingRelacionId, setEditingRelacionId] = useState(null);
  const [documento, setDocumento] = useState(emptyDocumento);
  const [editingDocId, setEditingDocId] = useState(null);
  const [version, setVersion] = useState(emptyVersion);
  const [uploadFile, setUploadFile] = useState(null);
  const [uploadMeta, setUploadMeta] = useState({ documento_id: '', fecha_emision: '', fecha_vencimiento: '', fecha_vencimiento_fuente: 'CAPTURA' });
  const [reviewMotivo, setReviewMotivo] = useState('');
  const [alerta, setAlerta] = useState(emptyAlerta);
  const [editingAlertaId, setEditingAlertaId] = useState(null);
  const [rolForm, setRolForm] = useState(emptyRolCatalogo);
  const [editingRolId, setEditingRolId] = useState(null);
  const [tipoDocForm, setTipoDocForm] = useState(emptyTipoDoc);
  const [editingTipoDocId, setEditingTipoDocId] = useState(null);

  const empresa = Number(empresaId);
  const validEmpresa = Number.isInteger(empresa) && empresa > 0;

  const run = async (fn, success) => {
    setLoading(true);
    setError('');
    setNotice('');
    try {
      const result = await fn();
      if (success) setNotice(success);
      return result;
    } catch (e) {
      setError(message(e));
      throw e;
    } finally {
      setLoading(false);
    }
  };

  const loadBootstrap = useCallback(async () => {
    try {
      const [empRows, rolRows, tipoRows, persRows, usrRows] = await Promise.all([
        catalogoAmpliadoApi.listEmpresas(),
        catalogoAmpliadoApi.listRoles(true),
        catalogoAmpliadoApi.listTiposDocumento(true),
        catalogoAmpliadoApi.listPersonas(null, { incluir_inactivos: incluirPersonasInactivas }),
        catalogoAmpliadoApi.listVinculoDestinos('usuario_id'),
      ]);
      const list = empRows || [];
      setEmpresas(list);
      setRolesCatalogo(rolRows || []);
      setTipos(tipoRows || []);
      setPersonasCatalogo(persRows || []);
      setUsuariosCatalogo(usrRows || []);
      if (!empresaId && list.length > 0) {
        const preferred = list.find(item => item.CatalogoLegalAmpliadoActivo) || list[0];
        setEmpresaId(String(preferred.EmpresaID));
      }
    } catch (e) {
      setError(message(e));
    }
  }, [empresaId, incluirPersonasInactivas]);

  useEffect(() => {
    loadBootstrap();
  }, [loadBootstrap]);

  const loadDestinos = useCallback(async tipo => {
    try {
      const rows = await catalogoAmpliadoApi.listVinculoDestinos(tipo);
      setVinculoDestinos(rows || []);
    } catch (e) {
      setVinculoDestinos([]);
    }
  }, []);

  useEffect(() => {
    loadDestinos(vinculo.tipo);
  }, [vinculo.tipo, loadDestinos]);

  const refresh = useCallback(async () => {
    if (!validEmpresa) return;
    setLoading(true);
    setError('');
    try {
      const personaParams = {
        ...(personaSearch ? { q: personaSearch } : {}),
        ...(incluirPersonasInactivas ? { incluir_inactivos: true } : {}),
      };
      const [cfg, empRows, rolRows, tipoRows, allPersonas] = await Promise.all([
        catalogoAmpliadoApi.getConfiguracion(empresa),
        catalogoAmpliadoApi.listEmpresas(),
        catalogoAmpliadoApi.listRoles(true),
        catalogoAmpliadoApi.listTiposDocumento(true),
        catalogoAmpliadoApi.listPersonas(null, personaParams),
      ]);
      setConfig(cfg || null);
      if (cfg?.DiasAlertaDefault !== undefined && cfg?.DiasAlertaDefault !== null) {
        setDiasAlertaConfig(String(cfg.DiasAlertaDefault));
      }
      setEmpresas(empRows || []);
      setRolesCatalogo(rolRows || []);
      setTipos(tipoRows || []);
      setPersonasCatalogo(allPersonas || []);

      if (cfg?.CatalogoLegalAmpliadoActivo) {
        const docQuery = {
          ...(docFilters.propietario_tipo ? { propietario_tipo: docFilters.propietario_tipo } : {}),
          ...(docFilters.tipo_documento_id ? { tipo_documento_id: Number(docFilters.tipo_documento_id) } : {}),
          ...(docFilters.estado_revision ? { estado_revision: docFilters.estado_revision } : {}),
          ...(docFilters.incluir_inactivos ? { incluir_inactivos: true } : {}),
        };
        const [p, rels, d, v, resCumpl, a, ev] = await Promise.all([
          catalogoAmpliadoApi.listPersonas(empresa, personaParams),
          catalogoAmpliadoApi.listEmpresaRoles(empresa, incluirRelacionesInactivas ? { incluir_inactivos: true } : {}),
          catalogoAmpliadoApi.listDocumentos(empresa, docQuery),
          catalogoAmpliadoApi.listVencimientos(empresa, Number(dias) || 30, incluirVencidos, incluirVigentes),
          catalogoAmpliadoApi.getCumplimientoResumen(empresa, Number(dias) || 30),
          catalogoAmpliadoApi.listAlertas(empresa, true),
          catalogoAmpliadoApi.listAlertaEventos(empresa),
        ]);
        setPersonas(p || []);
        setRelaciones(rels || []);
        setDocumentos(d || []);
        setVencimientos(v || []);
        setResumen(resCumpl || null);
        setAlertas(a || []);
        setAlertaEventos(ev || []);
      } else {
        setPersonas([]);
        setRelaciones([]);
        setDocumentos([]);
        setVencimientos([]);
        setResumen(null);
        setAlertas([]);
        setAlertaEventos([]);
      }
    } catch (e) {
      setError(message(e));
    } finally {
      setLoading(false);
    }
  }, [
    empresa,
    validEmpresa,
    dias,
    incluirVencidos,
    incluirVigentes,
    personaSearch,
    incluirPersonasInactivas,
    incluirRelacionesInactivas,
    docFilters,
  ]);

  useEffect(() => {
    setKardex([]);
    setVersiones([]);
    setSelectedDocId(null);
    if (validEmpresa) {
      refresh();
    }
  }, [empresaId, validEmpresa, refresh]);

  const loadVinculosPersona = async personaId => {
    if (!personaId) return;
    setSelectedPersonaId(String(personaId));
    try {
      const rows = await run(() => catalogoAmpliadoApi.listVinculos(Number(personaId)));
      setVinculos(rows || []);
    } catch (e) {
      setVinculos([]);
    }
  };

  const loadDocumentoDetalle = async docId => {
    setSelectedDocId(docId);
    try {
      const [vers, kx] = await run(() =>
        Promise.all([catalogoAmpliadoApi.listVersiones(docId, empresa), catalogoAmpliadoApi.getKardex(docId, empresa)])
      );
      setVersiones(vers || []);
      setKardex(kx || []);
    } catch (e) {
      setVersiones([]);
      setKardex([]);
    }
  };

  const saveConfig = async (targetEmpresaId, active, customDias) => {
    const empTarget = Number(targetEmpresaId || empresa);
    if (!Number.isInteger(empTarget) || empTarget <= 0) {
      setError('Selecciona una empresa valida.');
      return;
    }
    const diasDefault = customDias !== undefined ? Number(customDias) : Number(diasAlertaConfig) || 30;
    try {
      const result = await run(
        () =>
          catalogoAmpliadoApi.updateConfiguracion(empTarget, {
            catalogo_legal_ampliado_activo: active,
            dias_alerta_default: diasDefault,
          }),
        active ? 'Catalogo Ampliado activado para la empresa.' : 'Catalogo Ampliado desactivado para la empresa.'
      );
      if (empTarget === empresa) setConfig(result);
      await refresh();
    } catch (e) {}
  };

  const submitPersona = async e => {
    e.preventDefault();
    const payload = Object.fromEntries(Object.entries(persona).map(([k, v]) => [k, k === 'activo' ? Boolean(v) : clean(v)]));
    try {
      if (editingPersonaId) {
        await run(() => catalogoAmpliadoApi.updatePersona(editingPersonaId, payload), 'Persona actualizada.');
        setEditingPersonaId(null);
      } else {
        const { activo, ...createPayload } = payload;
        await run(() => catalogoAmpliadoApi.createPersona(createPayload), 'Persona creada.');
      }
      setPersona(emptyPersona);
      await refresh();
    } catch (e) {}
  };

  const editPersona = p => {
    setEditingPersonaId(p.PersonaID);
    setPersona({
      nombre: p.Nombre || '',
      apellido_paterno: p.ApellidoPaterno || '',
      apellido_materno: p.ApellidoMaterno || '',
      rfc: p.RFC || '',
      curp: p.CURP || '',
      fecha_nacimiento: p.FechaNacimiento ? String(p.FechaNacimiento).slice(0, 10) : '',
      nacionalidad: p.Nacionalidad || '',
      activo: Boolean(p.Activo),
    });
  };

  const togglePersonaActivo = async p => {
    try {
      await run(
        () =>
          catalogoAmpliadoApi.updatePersona(p.PersonaID, {
            nombre: p.Nombre,
            apellido_paterno: p.ApellidoPaterno || null,
            apellido_materno: p.ApellidoMaterno || null,
            rfc: p.RFC || null,
            curp: p.CURP || null,
            fecha_nacimiento: p.FechaNacimiento ? String(p.FechaNacimiento).slice(0, 10) : null,
            nacionalidad: p.Nacionalidad || null,
            activo: !p.Activo,
          }),
        p.Activo ? 'Persona desactivada.' : 'Persona reactivada.'
      );
      await refresh();
    } catch (e) {}
  };

  const createVinculo = async e => {
    e.preventDefault();
    const payload = {
      usuario_id: null,
      cliente_id: null,
      proveedor_id: null,
      contacto_cliente_id: null,
      contacto_proveedor_id: null,
      es_principal: Boolean(vinculo.es_principal),
    };
    payload[vinculo.tipo] = Number(vinculo.valor);
    try {
      await run(() => catalogoAmpliadoApi.createVinculo(Number(vinculo.persona_id), payload), 'Vinculo canonico creado.');
      const pid = Number(vinculo.persona_id);
      setVinculo(emptyVinculo);
      await loadVinculosPersona(pid);
      await refresh();
    } catch (e) {}
  };

  const removeVinculo = async (personaId, vinculoId) => {
    try {
      await run(() => catalogoAmpliadoApi.deactivateVinculo(personaId, vinculoId), 'Vinculo desactivado.');
      await loadVinculosPersona(personaId);
      await refresh();
    } catch (e) {}
  };

  const submitRelacion = async e => {
    e.preventDefault();
    const basePayload = {
      rol_corporativo_id: Number(relacion.rol_corporativo_id),
      cargo_detalle: clean(relacion.cargo_detalle),
      participacion_pct: floatOrNull(relacion.participacion_pct),
      facultades: clean(relacion.facultades),
      vigente_desde: clean(relacion.vigente_desde),
      vigente_hasta: clean(relacion.vigente_hasta),
    };
    try {
      if (editingRelacionId) {
        await run(
          () => catalogoAmpliadoApi.updateEmpresaRole(empresa, editingRelacionId, { ...basePayload, activo: Boolean(relacion.activo) }),
          'Relacion corporativa actualizada.'
        );
        setEditingRelacionId(null);
      } else {
        await run(
          () => catalogoAmpliadoApi.assignRole(empresa, { persona_id: Number(relacion.persona_id), ...basePayload }),
          'Rol corporativo asignado.'
        );
      }
      setRelacion(emptyRelacion);
      await refresh();
    } catch (e) {}
  };

  const editRelacion = rel => {
    setEditingRelacionId(rel.PersonaEmpresaRolID);
    setRelacion({
      persona_id: String(rel.PersonaID),
      rol_corporativo_id: String(rel.RolCorporativoID),
      cargo_detalle: rel.CargoDetalle || '',
      participacion_pct: rel.ParticipacionPct ?? '',
      facultades: rel.Facultades || '',
      vigente_desde: rel.VigenteDesde ? String(rel.VigenteDesde).slice(0, 10) : '',
      vigente_hasta: rel.VigenteHasta ? String(rel.VigenteHasta).slice(0, 10) : '',
      activo: Boolean(rel.Activo),
    });
  };

  const toggleRelacionActivo = async rel => {
    try {
      await run(
        () =>
          catalogoAmpliadoApi.updateEmpresaRole(empresa, rel.PersonaEmpresaRolID, {
            rol_corporativo_id: rel.RolCorporativoID,
            cargo_detalle: rel.CargoDetalle || null,
            participacion_pct: rel.ParticipacionPct ?? null,
            facultades: rel.Facultades || null,
            vigente_desde: rel.VigenteDesde ? String(rel.VigenteDesde).slice(0, 10) : null,
            vigente_hasta: rel.VigenteHasta ? String(rel.VigenteHasta).slice(0, 10) : null,
            activo: !rel.Activo,
          }),
        rel.Activo ? 'Relacion corporativa desactivada.' : 'Relacion corporativa reactivada.'
      );
      await refresh();
    } catch (e) {}
  };

  const submitDocumento = async e => {
    e.preventDefault();
    try {
      if (editingDocId) {
        await run(
          () =>
            catalogoAmpliadoApi.updateDocumento(
              editingDocId,
              { titulo: documento.titulo, estado: documento.estado, activo: Boolean(documento.activo) },
              empresa
            ),
          'Documento actualizado.'
        );
        setEditingDocId(null);
      } else {
        const payload = {
          tipo_documento_id: Number(documento.tipo_documento_id),
          propietario_tipo: documento.propietario_tipo,
          persona_id: documento.propietario_tipo === 'PERSONA' ? intOrNull(documento.persona_id) : null,
          persona_empresa_rol_id: documento.propietario_tipo === 'RELACION' ? intOrNull(documento.persona_empresa_rol_id) : null,
          titulo: documento.titulo,
        };
        await run(() => catalogoAmpliadoApi.createDocumento(empresa, payload), 'Documento creado.');
      }
      setDocumento(emptyDocumento);
      await refresh();
    } catch (e) {}
  };

  const editDocumento = d => {
    setEditingDocId(d.DocumentoID);
    setDocumento({
      tipo_documento_id: String(d.TipoDocumentoID || ''),
      propietario_tipo: d.PropietarioTipo || 'EMPRESA',
      persona_id: d.PersonaID ? String(d.PersonaID) : '',
      persona_empresa_rol_id: d.PersonaEmpresaRolID ? String(d.PersonaEmpresaRolID) : '',
      titulo: d.Titulo || '',
      estado: d.Estado || 'VIGENTE',
      activo: Boolean(d.Activo),
    });
  };

  const toggleDocumentoActivo = async d => {
    try {
      await run(
        () =>
          catalogoAmpliadoApi.updateDocumento(
            d.DocumentoID,
            { titulo: d.Titulo, estado: d.Activo ? 'INACTIVO' : 'VIGENTE', activo: !d.Activo },
            empresa
          ),
        d.Activo ? 'Documento desactivado.' : 'Documento reactivado.'
      );
      await refresh();
    } catch (e) {}
  };

  const createVersion = async e => {
    e.preventDefault();
    const payload = {
      nombre_archivo: version.nombre_archivo,
      storage_key: version.storage_key,
      mime_type: clean(version.mime_type),
      tamanio_bytes: intOrNull(version.tamanio_bytes),
      sha256: version.sha256,
      fecha_emision: clean(version.fecha_emision),
      fecha_vencimiento: clean(version.fecha_vencimiento),
      fecha_vencimiento_fuente: clean(version.fecha_vencimiento_fuente),
      ocr_texto: null,
      ocr_metadata_json: null,
      ocr_confianza: null,
    };
    try {
      const docId = Number(version.documento_id);
      await run(() => catalogoAmpliadoApi.createVersion(docId, payload, empresa), 'Version agregada.');
      setVersion(emptyVersion);
      await refresh();
      if (selectedDocId === docId) await loadDocumentoDetalle(docId);
    } catch (e) {}
  };

  const submitUploadVersion = async e => {
    e.preventDefault();
    if (!uploadFile || !uploadMeta.documento_id) {
      setError('Selecciona un documento y un archivo.');
      return;
    }
    const formData = new FormData();
    formData.append('archivo', uploadFile);
    if (uploadMeta.fecha_emision) formData.append('fecha_emision', uploadMeta.fecha_emision);
    if (uploadMeta.fecha_vencimiento) formData.append('fecha_vencimiento', uploadMeta.fecha_vencimiento);
    if (uploadMeta.fecha_vencimiento_fuente) formData.append('fecha_vencimiento_fuente', uploadMeta.fecha_vencimiento_fuente);
    try {
      const docId = Number(uploadMeta.documento_id);
      await run(() => catalogoAmpliadoApi.uploadVersion(docId, formData, empresa), 'Archivo cargado y huella SHA-256 registrada.');
      setUploadFile(null);
      setUploadMeta({ documento_id: '', fecha_emision: '', fecha_vencimiento: '', fecha_vencimiento_fuente: 'CAPTURA' });
      await refresh();
      await loadDocumentoDetalle(docId);
    } catch (e) {}
  };

  const handleDownloadVersion = async (docId, ver) => {
    try {
      const resp = await run(() => catalogoAmpliadoApi.downloadVersionFile(docId, ver.DocumentoVersionID, empresa), 'Integridad SHA-256 verificada. Descarga iniciada.');
      const url = window.URL.createObjectURL(new Blob([resp.data]));
      const link = document.createElement('a');
      link.href = url;
      link.setAttribute('download', ver.NombreArchivo || `version-${ver.NumeroVersion}.bin`);
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.URL.revokeObjectURL(url);
    } catch (e) {}
  };

  const handleReviewVersion = async (docId, versionId, estadoRevision) => {
    try {
      await run(
        () =>
          catalogoAmpliadoApi.reviewVersion(
            docId,
            versionId,
            { estado_revision: estadoRevision, motivo: clean(reviewMotivo) },
            empresa
          ),
        estadoRevision === 'VALIDADO' ? 'Version validada y registrada en kardex.' : 'Version rechazada y registrada en kardex.'
      );
      setReviewMotivo('');
      await refresh();
      await loadDocumentoDetalle(docId);
    } catch (e) {}
  };

  const submitAlerta = async e => {
    e.preventDefault();
    const payload = {
      tipo_documento_id: intOrNull(alerta.tipo_documento_id),
      usuario_objetivo_id: intOrNull(alerta.usuario_objetivo_id),
      dias_antes: Number(alerta.dias_antes),
      canal: alerta.canal,
    };
    try {
      if (editingAlertaId) {
        await run(
          () => catalogoAmpliadoApi.updateAlerta(empresa, editingAlertaId, { ...payload, activo: Boolean(alerta.activo) }),
          'Regla de alerta actualizada.'
        );
        setEditingAlertaId(null);
      } else {
        await run(() => catalogoAmpliadoApi.createAlerta(empresa, payload), 'Regla de alerta creada.');
      }
      setAlerta(emptyAlerta);
      await refresh();
    } catch (e) {}
  };

  const editAlerta = a => {
    setEditingAlertaId(a.AlertaReglaID);
    setAlerta({
      tipo_documento_id: a.TipoDocumentoID ? String(a.TipoDocumentoID) : '',
      usuario_objetivo_id: a.UsuarioObjetivoID ? String(a.UsuarioObjetivoID) : '',
      dias_antes: String(a.DiasAntes ?? 30),
      canal: a.Canal || 'TAREA',
      activo: Boolean(a.Activo),
    });
  };

  const toggleAlertaActivo = async regla => {
    try {
      await run(
        () =>
          catalogoAmpliadoApi.updateAlerta(empresa, regla.AlertaReglaID, {
            tipo_documento_id: regla.TipoDocumentoID ?? null,
            usuario_objetivo_id: regla.UsuarioObjetivoID ?? null,
            dias_antes: regla.DiasAntes,
            canal: regla.Canal,
            activo: !regla.Activo,
          }),
        regla.Activo ? 'Regla de alerta desactivada.' : 'Regla de alerta reactivada.'
      );
      await refresh();
    } catch (e) {}
  };

  const submitRolCatalogo = async e => {
    e.preventDefault();
    try {
      if (editingRolId) {
        await run(
          () =>
            catalogoAmpliadoApi.updateRolCorporativo(editingRolId, {
              nombre: rolForm.nombre,
              requiere_participacion: Boolean(rolForm.requiere_participacion),
              requiere_facultades: Boolean(rolForm.requiere_facultades),
              activo: Boolean(rolForm.activo),
            }),
          'Rol corporativo actualizado.'
        );
        setEditingRolId(null);
      } else {
        await run(
          () =>
            catalogoAmpliadoApi.createRolCorporativo({
              codigo: rolForm.codigo,
              nombre: rolForm.nombre,
              requiere_participacion: Boolean(rolForm.requiere_participacion),
              requiere_facultades: Boolean(rolForm.requiere_facultades),
            }),
          'Rol corporativo registrado.'
        );
      }
      setRolForm(emptyRolCatalogo);
      await refresh();
    } catch (e) {}
  };

  const editRolCatalogo = rol => {
    setEditingRolId(rol.RolCorporativoID);
    setRolForm({
      codigo: rol.Codigo || '',
      nombre: rol.Nombre || '',
      requiere_participacion: Boolean(rol.RequiereParticipacion),
      requiere_facultades: Boolean(rol.RequiereFacultades),
      activo: Boolean(rol.Activo),
    });
  };

  const toggleRolCatalogo = async rol => {
    try {
      await run(
        () =>
          catalogoAmpliadoApi.updateRolCorporativo(rol.RolCorporativoID, {
            nombre: rol.Nombre,
            requiere_participacion: Boolean(rol.RequiereParticipacion),
            requiere_facultades: Boolean(rol.RequiereFacultades),
            activo: !rol.Activo,
          }),
        'Catalogo de roles actualizado.'
      );
      await refresh();
    } catch (e) {}
  };

  const submitTipoDoc = async e => {
    e.preventDefault();
    try {
      if (editingTipoDocId) {
        await run(
          () =>
            catalogoAmpliadoApi.updateTipoDocumento(editingTipoDocId, {
              nombre: tipoDocForm.nombre,
              propietario_permitido: tipoDocForm.propietario_permitido,
              requiere_vigencia: Boolean(tipoDocForm.requiere_vigencia),
              sensibilidad: tipoDocForm.sensibilidad,
              activo: Boolean(tipoDocForm.activo),
            }),
          'Tipo de documento actualizado.'
        );
        setEditingTipoDocId(null);
      } else {
        await run(
          () =>
            catalogoAmpliadoApi.createTipoDocumento({
              codigo: tipoDocForm.codigo,
              nombre: tipoDocForm.nombre,
              propietario_permitido: tipoDocForm.propietario_permitido,
              requiere_vigencia: Boolean(tipoDocForm.requiere_vigencia),
              sensibilidad: tipoDocForm.sensibilidad,
            }),
          'Tipo de documento registrado.'
        );
      }
      setTipoDocForm(emptyTipoDoc);
      await refresh();
    } catch (e) {}
  };

  const editTipoDoc = td => {
    setEditingTipoDocId(td.TipoDocumentoID);
    setTipoDocForm({
      codigo: td.Codigo || '',
      nombre: td.Nombre || '',
      propietario_permitido: td.PropietarioPermitido || 'CUALQUIERA',
      requiere_vigencia: Boolean(td.RequiereVigencia),
      sensibilidad: td.Sensibilidad || 'CONFIDENCIAL',
      activo: Boolean(td.Activo),
    });
  };

  const toggleTipoDoc = async td => {
    try {
      await run(
        () =>
          catalogoAmpliadoApi.updateTipoDocumento(td.TipoDocumentoID, {
            nombre: td.Nombre,
            propietario_permitido: td.PropietarioPermitido,
            requiere_vigencia: Boolean(td.RequiereVigencia),
            sensibilidad: td.Sensibilidad,
            activo: !td.Activo,
          }),
        'Catalogo de tipos de documento actualizado.'
      );
      await refresh();
    } catch (e) {}
  };

  const activeRoles = rolesCatalogo.filter(r => r.Activo);
  const activeTipos = tipos.filter(t => t.Activo);
  const activePersonas = personasCatalogo.filter(p => p.Activo);

  return (
    <div className="p-6 space-y-6" data-testid="catalogo-ampliado-dashboard">
      <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-4">
        <div className="flex items-center gap-3">
          <div className="rounded-xl bg-slate-900 p-2.5 text-white">
            <ShieldCheck className="h-6 w-6" />
          </div>
          <div>
            <h1 className="text-2xl font-semibold">Gobierno Corporativo — Catalogo Ampliado</h1>
            <p className="text-sm text-muted-foreground">
              Administra personas, socios y representantes, expedientes legales, vigencias y reglas empresariales.
            </p>
          </div>
        </div>
        <div className="flex flex-wrap gap-3 items-end">
          <div>
            <Label>Empresa</Label>
            <select
              className="block border rounded-md h-10 px-3 min-w-[220px] bg-background"
              value={empresaId}
              onChange={e => setEmpresaId(e.target.value)}
            >
              <option value="">Selecciona empresa</option>
              {empresas.map(emp => (
                <option key={emp.EmpresaID} value={emp.EmpresaID}>
                  #{emp.EmpresaID} {emp.NombreEmpresa} {emp.CatalogoLegalAmpliadoActivo ? '(ACTIVA)' : '(INACTIVA)'}
                </option>
              ))}
            </select>
          </div>
          <div>
            <Label>Horizonte (dias)</Label>
            <Input className="w-28" type="number" min="0" max="3650" value={dias} onChange={e => setDias(e.target.value)} />
          </div>
          <Button onClick={refresh} disabled={!validEmpresa || loading} title="Actualizar informacion">
            {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}
          </Button>
        </div>
      </div>

      {error && (
        <div className="rounded-lg bg-red-50 text-red-700 p-4 flex gap-2 border border-red-200">
          <AlertCircle className="h-5 w-5 shrink-0" />
          <span>{error}</span>
        </div>
      )}
      {notice && (
        <div className="rounded-lg bg-emerald-50 text-emerald-700 p-4 border border-emerald-200">{notice}</div>
      )}

      {resumen && (
        <div className="grid grid-cols-2 lg:grid-cols-5 gap-4">
          <Card>
            <CardContent className="pt-5">
              <div className="text-xs uppercase text-muted-foreground">Vigentes</div>
              <div className="text-2xl font-bold text-emerald-600 mt-1">{resumen.Vigentes ?? 0}</div>
              <div className="text-xs text-muted-foreground mt-1">
                {resumen.Validados} validados de {resumen.TotalDocumentos} activos
              </div>
            </CardContent>
          </Card>
          <Card>
            <CardContent className="pt-5">
              <div className="text-xs uppercase text-muted-foreground">Proximos ({resumen.HorizonteDias} d)</div>
              <div className="text-2xl font-bold text-amber-600 mt-1">{resumen.ProximosVencer}</div>
              <div className="text-xs text-muted-foreground mt-1">Requieren renovacion pronta</div>
            </CardContent>
          </Card>
          <Card>
            <CardContent className="pt-5">
              <div className="text-xs uppercase text-muted-foreground">Vencidos</div>
              <div className="text-2xl font-bold text-red-600 mt-1">{resumen.Vencidos}</div>
              <div className="text-xs text-muted-foreground mt-1">{resumen.Rechazados} rechazados</div>
            </CardContent>
          </Card>
          <Card>
            <CardContent className="pt-5">
              <div className="text-xs uppercase text-muted-foreground">Pendientes</div>
              <div className="text-2xl font-bold mt-1">{resumen.PendientesRevision}</div>
              <div className="text-xs text-muted-foreground mt-1">{resumen.SinVersion} expedientes sin archivo</div>
            </CardContent>
          </Card>
          <Card>
            <CardContent className="pt-5">
              <div className="text-xs uppercase text-muted-foreground">Alertas y Reglas</div>
              <div className="text-2xl font-bold mt-1">{resumen.ReglasActivas}</div>
              <div className="text-xs text-muted-foreground mt-1">
                {resumen.AlertasPendientes} pend · {resumen.AlertasGeneradas} gen · {resumen.AlertasError} err
              </div>
            </CardContent>
          </Card>
        </div>
      )}

      <Tabs value={activeTab} onValueChange={setActiveTab} className="space-y-4">
        <TabsList className="grid w-full grid-cols-2 lg:grid-cols-4 h-auto gap-1">
          <TabsTrigger value="personas-relaciones" data-enterprise-tab-id="gobierno.catalogo_ampliado.personas-relaciones">
            <Users className="h-4 w-4 mr-1.5" /> Personas y Relaciones
          </TabsTrigger>
          <TabsTrigger value="gestion-documental" data-enterprise-tab-id="gobierno.catalogo_ampliado.gestion-documental">
            <BookOpen className="h-4 w-4 mr-1.5" /> Gestion Documental
          </TabsTrigger>
          <TabsTrigger value="vigencias-cumplimiento" data-enterprise-tab-id="gobierno.catalogo_ampliado.vigencias-cumplimiento">
            <FileClock className="h-4 w-4 mr-1.5" /> Vigencias y Cumplimiento
          </TabsTrigger>
          <TabsTrigger value="administracion-empresarial" data-enterprise-tab-id="gobierno.catalogo_ampliado.administracion-empresarial">
            <Settings className="h-4 w-4 mr-1.5" /> Administracion Empresarial
          </TabsTrigger>
        </TabsList>

        <TabsContent value="personas-relaciones" className="space-y-6">
          <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
            <Card>
              <CardHeader>
                <div className="flex items-center justify-between gap-2">
                  <div>
                    <CardTitle className="flex gap-2 items-center">
                      <Users className="h-5 w-5" /> Personas
                    </CardTitle>
                    <CardDescription>
                      {personasCatalogo.length} registradas ({personas.length} vinculadas a la empresa actual).
                    </CardDescription>
                  </div>
                  <label className="flex items-center gap-2 text-xs">
                    <input
                      type="checkbox"
                      checked={incluirPersonasInactivas}
                      onChange={e => setIncluirPersonasInactivas(e.target.checked)}
                    />
                    Mostrar inactivos
                  </label>
                </div>
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="flex gap-2">
                  <Input
                    placeholder="Buscar por nombre, RFC o CURP..."
                    value={personaSearch}
                    onChange={e => setPersonaSearch(e.target.value)}
                  />
                  <Button variant="outline" onClick={refresh} disabled={loading}>
                    Buscar
                  </Button>
                </div>
                <div className="max-h-56 overflow-auto divide-y border rounded-md px-3">
                  {personasCatalogo.map(p => (
                    <div key={p.PersonaID} className="py-2 text-sm flex items-center justify-between gap-2">
                      <div>
                        <b>#{p.PersonaID}</b> {p.Nombre} {p.ApellidoPaterno || ''} {p.ApellidoMaterno || ''}{' '}
                        <Badge variant={p.Activo ? 'default' : 'secondary'}>{p.Activo ? 'ACTIVO' : 'INACTIVO'}</Badge>
                        <div className="text-xs text-muted-foreground">
                          RFC: {p.RFC || '-'} · CURP: {p.CURP || '-'} · Vinculos: {p.TotalVinculos || 0}
                        </div>
                      </div>
                      <div className="flex gap-1">
                        <Button size="sm" variant="ghost" onClick={() => loadVinculosPersona(p.PersonaID)}>
                          Vinculos
                        </Button>
                        <Button size="sm" variant="outline" onClick={() => editPersona(p)}>
                          Editar
                        </Button>
                        <Button size="sm" variant="ghost" onClick={() => togglePersonaActivo(p)}>
                          {p.Activo ? 'Desactivar' : 'Reactivar'}
                        </Button>
                      </div>
                    </div>
                  ))}
                  {personasCatalogo.length === 0 && (
                    <div className="py-4 text-sm text-muted-foreground">Sin personas registradas.</div>
                  )}
                </div>
                <form onSubmit={submitPersona} className="grid grid-cols-2 gap-2">
                  <Input placeholder="Nombre" required value={persona.nombre} onChange={e => setPersona({ ...persona, nombre: e.target.value })} />
                  <Input placeholder="Apellido paterno" value={persona.apellido_paterno} onChange={e => setPersona({ ...persona, apellido_paterno: e.target.value })} />
                  <Input placeholder="Apellido materno" value={persona.apellido_materno} onChange={e => setPersona({ ...persona, apellido_materno: e.target.value })} />
                  <Input placeholder="Nacionalidad" value={persona.nacionalidad} onChange={e => setPersona({ ...persona, nacionalidad: e.target.value })} />
                  <Input placeholder="RFC" value={persona.rfc} onChange={e => setPersona({ ...persona, rfc: e.target.value })} />
                  <Input placeholder="CURP" value={persona.curp} onChange={e => setPersona({ ...persona, curp: e.target.value })} />
                  <Input type="date" value={persona.fecha_nacimiento} onChange={e => setPersona({ ...persona, fecha_nacimiento: e.target.value })} />
                  <div className="flex gap-2">
                    <Button className="flex-1" disabled={loading}>
                      <UserPlus className="h-4 w-4 mr-2" />
                      {editingPersonaId ? 'Guardar cambios' : 'Crear persona'}
                    </Button>
                    {editingPersonaId && (
                      <Button
                        type="button"
                        variant="outline"
                        onClick={() => {
                          setEditingPersonaId(null);
                          setPersona(emptyPersona);
                        }}
                      >
                        Cancelar
                      </Button>
                    )}
                  </div>
                </form>
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle className="flex gap-2 items-center">
                  <Link2 className="h-5 w-5" /> Vinculo canonico
                </CardTitle>
                <CardDescription>
                  Enlaza una persona con exactamente un registro existente de EDARSAHUB sin duplicar datos.
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-4">
                <form onSubmit={createVinculo} className="space-y-3">
                  <select
                    className="w-full border rounded-md h-10 px-3 bg-background"
                    required
                    value={vinculo.persona_id}
                    onChange={e => setVinculo({ ...vinculo, persona_id: e.target.value })}
                  >
                    <option value="">Selecciona persona</option>
                    {activePersonas.map(p => (
                      <option key={p.PersonaID} value={p.PersonaID}>
                        #{p.PersonaID} {p.Nombre} {p.ApellidoPaterno || ''}
                      </option>
                    ))}
                  </select>
                  <select
                    className="w-full border rounded-md h-10 px-3 bg-background"
                    value={vinculo.tipo}
                    onChange={e => setVinculo({ ...vinculo, tipo: e.target.value, valor: '' })}
                  >
                    {Object.entries(VINCULO_LABELS).map(([k, lbl]) => (
                      <option key={k} value={k}>
                        {lbl}
                      </option>
                    ))}
                  </select>
                  <select
                    className="w-full border rounded-md h-10 px-3 bg-background"
                    required
                    value={vinculo.valor}
                    onChange={e => setVinculo({ ...vinculo, valor: e.target.value })}
                  >
                    <option value="">Selecciona registro existente</option>
                    {vinculoDestinos.map(dest => (
                      <option key={dest.id} value={dest.id}>
                        #{dest.id} {dest.label} {dest.detail ? `(${dest.detail})` : ''}
                      </option>
                    ))}
                  </select>
                  <Button disabled={loading}>Crear vinculo</Button>
                </form>

                {selectedPersonaId && (
                  <div className="border-t pt-3 space-y-2">
                    <div className="text-sm font-medium">Vinculos activos de persona #{selectedPersonaId}</div>
                    <div className="max-h-40 overflow-auto divide-y">
                      {vinculos.map(v => (
                        <div key={v.VinculoID} className="py-2 text-sm flex items-center justify-between gap-2">
                          <div>
                            <Badge variant="outline" className="mr-2">
                              {VINCULO_LABELS[v.DestinoTipo] || v.DestinoTipo}
                            </Badge>
                            <b>{v.DestinoEtiqueta || '-'}</b>
                            <span className="text-xs text-muted-foreground ml-2">{v.DestinoDetalle || ''}</span>
                          </div>
                          <Button size="sm" variant="ghost" onClick={() => removeVinculo(Number(selectedPersonaId), v.VinculoID)}>
                            <Trash2 className="h-4 w-4 text-red-600" />
                          </Button>
                        </div>
                      ))}
                      {vinculos.length === 0 && (
                        <div className="py-2 text-xs text-muted-foreground">Sin vinculos activos.</div>
                      )}
                    </div>
                  </div>
                )}
              </CardContent>
            </Card>

            <Card className="xl:col-span-2">
              <CardHeader>
                <div className="flex items-center justify-between gap-2">
                  <div>
                    <CardTitle className="flex gap-2 items-center">
                      <Briefcase className="h-5 w-5" /> Roles Corporativos y Relaciones por Empresa
                    </CardTitle>
                    <CardDescription>
                      Socios, representantes legales, consejo y responsables con vigencia e historial controlado.
                    </CardDescription>
                  </div>
                  <label className="flex items-center gap-2 text-xs">
                    <input
                      type="checkbox"
                      checked={incluirRelacionesInactivas}
                      onChange={e => setIncluirRelacionesInactivas(e.target.checked)}
                    />
                    Mostrar historial (inactivas)
                  </label>
                </div>
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="overflow-auto">
                  <table className="w-full text-sm">
                    <thead>
                      <tr className="text-left border-b">
                        <th className="py-2">ID</th>
                        <th>Persona</th>
                        <th>Rol Corporativo</th>
                        <th>Cargo</th>
                        <th>Participacion %</th>
                        <th>Vigencia</th>
                        <th>Estado</th>
                        <th>Acciones</th>
                      </tr>
                    </thead>
                    <tbody>
                      {relaciones.map(rel => (
                        <tr key={rel.PersonaEmpresaRolID} className="border-b">
                          <td className="py-2">#{rel.PersonaEmpresaRolID}</td>
                          <td>
                            {rel.PersonaNombre} {rel.PersonaApellidoPaterno || ''}
                          </td>
                          <td>
                            <Badge variant="outline">{rel.RolNombre}</Badge>
                          </td>
                          <td>{rel.CargoDetalle || '-'}</td>
                          <td>{rel.ParticipacionPct !== null && rel.ParticipacionPct !== undefined ? `${rel.ParticipacionPct}%` : '-'}</td>
                          <td>
                            {rel.VigenteDesde || '-'} / {rel.VigenteHasta || 'Indefinida'}
                          </td>
                          <td>
                            <Badge variant={rel.Activo ? 'default' : 'secondary'}>{rel.Activo ? 'ACTIVO' : 'INACTIVO'}</Badge>
                          </td>
                          <td className="flex gap-1 py-1">
                            <Button size="sm" variant="outline" onClick={() => editRelacion(rel)}>
                              <Pencil className="h-3.5 w-3.5 mr-1" /> Editar
                            </Button>
                            <Button size="sm" variant="ghost" onClick={() => toggleRelacionActivo(rel)}>
                              {rel.Activo ? 'Desactivar' : 'Reactivar'}
                            </Button>
                          </td>
                        </tr>
                      ))}
                      {relaciones.length === 0 && (
                        <tr>
                          <td colSpan="8" className="py-4 text-center text-muted-foreground">
                            Sin relaciones corporativas registradas para esta empresa.
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>

                <form onSubmit={submitRelacion} className="grid md:grid-cols-3 gap-2 border-t pt-4">
                  <select
                    className="border rounded-md h-10 px-3 bg-background"
                    required
                    disabled={Boolean(editingRelacionId)}
                    value={relacion.persona_id}
                    onChange={e => setRelacion({ ...relacion, persona_id: e.target.value })}
                  >
                    <option value="">Persona</option>
                    {activePersonas.map(p => (
                      <option key={p.PersonaID} value={p.PersonaID}>
                        #{p.PersonaID} {p.Nombre} {p.ApellidoPaterno || ''}
                      </option>
                    ))}
                  </select>
                  <select
                    className="border rounded-md h-10 px-3 bg-background"
                    required
                    value={relacion.rol_corporativo_id}
                    onChange={e => setRelacion({ ...relacion, rol_corporativo_id: e.target.value })}
                  >
                    <option value="">Rol corporativo</option>
                    {activeRoles.map(r => (
                      <option key={r.RolCorporativoID} value={r.RolCorporativoID}>
                        {r.Nombre} ({r.Codigo})
                      </option>
                    ))}
                  </select>
                  <Input placeholder="Cargo o detalle" value={relacion.cargo_detalle} onChange={e => setRelacion({ ...relacion, cargo_detalle: e.target.value })} />
                  <Input
                    type="number"
                    step="0.01"
                    min="0"
                    max="100"
                    placeholder="Participacion %"
                    value={relacion.participacion_pct}
                    onChange={e => setRelacion({ ...relacion, participacion_pct: e.target.value })}
                  />
                  <Input type="date" value={relacion.vigente_desde} onChange={e => setRelacion({ ...relacion, vigente_desde: e.target.value })} />
                  <Input type="date" value={relacion.vigente_hasta} onChange={e => setRelacion({ ...relacion, vigente_hasta: e.target.value })} />
                  <Input
                    className="md:col-span-2"
                    placeholder="Facultades / Poderes otorgados"
                    value={relacion.facultades}
                    onChange={e => setRelacion({ ...relacion, facultades: e.target.value })}
                  />
                  <div className="flex gap-2">
                    <Button className="flex-1" disabled={!config?.CatalogoLegalAmpliadoActivo || loading}>
                      {editingRelacionId ? 'Guardar relacion' : 'Asignar rol corporativo'}
                    </Button>
                    {editingRelacionId && (
                      <Button
                        type="button"
                        variant="outline"
                        onClick={() => {
                          setEditingRelacionId(null);
                          setRelacion(emptyRelacion);
                        }}
                      >
                        Cancelar
                      </Button>
                    )}
                  </div>
                </form>
              </CardContent>
            </Card>
          </div>
        </TabsContent>

        <TabsContent value="gestion-documental" className="space-y-6">
          <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
            <Card className="xl:col-span-2">
              <CardHeader>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <CardTitle className="flex gap-2 items-center">
                      <BookOpen className="h-5 w-5" /> Documentos
                    </CardTitle>
                    <CardDescription>Expedientes empresariales, personales y de relaciones con su ultima version y revision.</CardDescription>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <select
                      className="border rounded-md h-9 px-2 text-xs bg-background"
                      value={docFilters.propietario_tipo}
                      onChange={e => setDocFilters({ ...docFilters, propietario_tipo: e.target.value })}
                    >
                      <option value="">Todos los propietarios</option>
                      <option value="EMPRESA">EMPRESA</option>
                      <option value="PERSONA">PERSONA</option>
                      <option value="RELACION">RELACION</option>
                    </select>
                    <select
                      className="border rounded-md h-9 px-2 text-xs bg-background"
                      value={docFilters.tipo_documento_id}
                      onChange={e => setDocFilters({ ...docFilters, tipo_documento_id: e.target.value })}
                    >
                      <option value="">Todos los tipos</option>
                      {tipos.map(t => (
                        <option key={t.TipoDocumentoID} value={t.TipoDocumentoID}>
                          {t.Nombre}
                        </option>
                      ))}
                    </select>
                    <select
                      className="border rounded-md h-9 px-2 text-xs bg-background"
                      value={docFilters.estado_revision}
                      onChange={e => setDocFilters({ ...docFilters, estado_revision: e.target.value })}
                    >
                      <option value="">Cualquier revision</option>
                      <option value="PENDIENTE">PENDIENTE</option>
                      <option value="VALIDADO">VALIDADO</option>
                      <option value="RECHAZADO">RECHAZADO</option>
                    </select>
                    <label className="flex items-center gap-1.5 text-xs">
                      <input
                        type="checkbox"
                        checked={docFilters.incluir_inactivos}
                        onChange={e => setDocFilters({ ...docFilters, incluir_inactivos: e.target.checked })}
                      />
                      Incluir inactivos
                    </label>
                  </div>
                </div>
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="overflow-auto">
                  <table className="w-full text-sm">
                    <thead>
                      <tr className="text-left border-b">
                        <th className="py-2">ID</th>
                        <th>Titulo</th>
                        <th>Propietario</th>
                        <th>Tipo</th>
                        <th>Estado</th>
                        <th>Version</th>
                        <th>Revision</th>
                        <th>Vence</th>
                        <th>Acciones</th>
                      </tr>
                    </thead>
                    <tbody>
                      {documentos.map(d => (
                        <tr key={d.DocumentoID} className="border-b">
                          <td className="py-2">#{d.DocumentoID}</td>
                          <td className="font-medium">{d.Titulo}</td>
                          <td>
                            <Badge variant="outline">{d.PropietarioTipo}</Badge>
                            {d.PropietarioPersonaNombre ? (
                              <span className="ml-1 text-xs text-muted-foreground">{d.PropietarioPersonaNombre}</span>
                            ) : null}
                          </td>
                          <td>{d.TipoDocumentoNombre}</td>
                          <td>
                            <Badge variant={d.Activo ? 'outline' : 'secondary'}>{d.Activo ? d.Estado : 'INACTIVO'}</Badge>
                          </td>
                          <td>{d.NumeroVersion ? `v${d.NumeroVersion}` : '-'}</td>
                          <td>
                            {d.EstadoRevision ? <Badge variant={revisionBadgeVariant(d.EstadoRevision)}>{d.EstadoRevision}</Badge> : '-'}
                          </td>
                          <td>{d.FechaVencimiento || '-'}</td>
                          <td className="flex gap-1 py-1">
                            <Button size="sm" variant="ghost" onClick={() => loadDocumentoDetalle(d.DocumentoID)}>
                              Versiones / Kardex
                            </Button>
                            <Button size="sm" variant="outline" onClick={() => editDocumento(d)}>
                              Editar
                            </Button>
                            <Button size="sm" variant="ghost" onClick={() => toggleDocumentoActivo(d)}>
                              {d.Activo ? 'Desactivar' : 'Reactivar'}
                            </Button>
                          </td>
                        </tr>
                      ))}
                      {documentos.length === 0 && (
                        <tr>
                          <td colSpan="9" className="py-4 text-center text-muted-foreground">
                            Sin documentos registrados con los filtros actuales.
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>

                <form onSubmit={submitDocumento} className="grid md:grid-cols-4 gap-2 border-t pt-4">
                  <select
                    className="border rounded-md h-10 px-3 bg-background"
                    required
                    disabled={Boolean(editingDocId)}
                    value={documento.tipo_documento_id}
                    onChange={e => setDocumento({ ...documento, tipo_documento_id: e.target.value })}
                  >
                    <option value="">Tipo documento</option>
                    {activeTipos.map(t => (
                      <option key={t.TipoDocumentoID} value={t.TipoDocumentoID}>
                        {t.Nombre} ({t.PropietarioPermitido})
                      </option>
                    ))}
                  </select>
                  <select
                    className="border rounded-md h-10 px-3 bg-background"
                    disabled={Boolean(editingDocId)}
                    value={documento.propietario_tipo}
                    onChange={e =>
                      setDocumento({
                        ...documento,
                        propietario_tipo: e.target.value,
                        persona_id: '',
                        persona_empresa_rol_id: '',
                      })
                    }
                  >
                    <option value="EMPRESA">EMPRESA</option>
                    <option value="PERSONA">PERSONA</option>
                    <option value="RELACION">RELACION</option>
                  </select>
                  {editingDocId ? (
                    <select
                      className="border rounded-md h-10 px-3 bg-background"
                      value={documento.estado}
                      onChange={e => setDocumento({ ...documento, estado: e.target.value })}
                    >
                      <option value="VIGENTE">VIGENTE</option>
                      <option value="POR_REVISAR">POR_REVISAR</option>
                      <option value="SUSTITUIDO">SUSTITUIDO</option>
                      <option value="VENCIDO">VENCIDO</option>
                      <option value="INACTIVO">INACTIVO</option>
                    </select>
                  ) : documento.propietario_tipo === 'EMPRESA' ? (
                    <Input disabled value={`Empresa #${empresaId || '-'}`} />
                  ) : documento.propietario_tipo === 'PERSONA' ? (
                    <select
                      className="border rounded-md h-10 px-3 bg-background"
                      required
                      value={documento.persona_id}
                      onChange={e => setDocumento({ ...documento, persona_id: e.target.value })}
                    >
                      <option value="">Selecciona persona de la empresa</option>
                      {personas.map(p => (
                        <option key={p.PersonaID} value={p.PersonaID}>
                          #{p.PersonaID} {p.Nombre} {p.ApellidoPaterno || ''}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <select
                      className="border rounded-md h-10 px-3 bg-background"
                      required
                      value={documento.persona_empresa_rol_id}
                      onChange={e => setDocumento({ ...documento, persona_empresa_rol_id: e.target.value })}
                    >
                      <option value="">Selecciona relacion activa</option>
                      {relaciones
                        .filter(r => r.Activo)
                        .map(r => (
                          <option key={r.PersonaEmpresaRolID} value={r.PersonaEmpresaRolID}>
                            #{r.PersonaEmpresaRolID} {r.PersonaNombre} - {r.RolNombre}
                          </option>
                        ))}
                    </select>
                  )}
                  <Input placeholder="Titulo del documento" required value={documento.titulo} onChange={e => setDocumento({ ...documento, titulo: e.target.value })} />
                  <div className="md:col-span-4 flex gap-2">
                    <Button className="flex-1" disabled={!config?.CatalogoLegalAmpliadoActivo || loading}>
                      <FilePlus2 className="h-4 w-4 mr-2" /> {editingDocId ? 'Guardar cambios del documento' : 'Crear documento'}
                    </Button>
                    {editingDocId && (
                      <Button
                        type="button"
                        variant="outline"
                        onClick={() => {
                          setEditingDocId(null);
                          setDocumento(emptyDocumento);
                        }}
                      >
                        Cancelar
                      </Button>
                    )}
                  </div>
                </form>
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle className="flex gap-2 items-center">
                  <Upload className="h-5 w-5" /> Nueva version (Carga de archivo)
                </CardTitle>
                <CardDescription>
                  Sube el archivo oficial; el sistema calcula automaticamente la huella SHA-256, el numero de version y el Kardex.
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-4">
                <form onSubmit={submitUploadVersion} className="space-y-3">
                  <select
                    className="w-full border rounded-md h-10 px-3 bg-background"
                    required
                    value={uploadMeta.documento_id}
                    onChange={e => setUploadMeta({ ...uploadMeta, documento_id: e.target.value })}
                  >
                    <option value="">Selecciona documento activo</option>
                    {documentos
                      .filter(d => d.Activo)
                      .map(d => (
                        <option key={d.DocumentoID} value={d.DocumentoID}>
                          #{d.DocumentoID} {d.Titulo}
                        </option>
                      ))}
                  </select>
                  <Input
                    type="file"
                    accept=".pdf,.png,.jpg,.jpeg,.webp,.doc,.docx,.xls,.xlsx,.xml,.txt"
                    onChange={e => setUploadFile(e.target.files?.[0] || null)}
                  />
                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <Label className="text-xs">Fecha de emision</Label>
                      <Input type="date" value={uploadMeta.fecha_emision} onChange={e => setUploadMeta({ ...uploadMeta, fecha_emision: e.target.value })} />
                    </div>
                    <div>
                      <Label className="text-xs">Fecha de vencimiento</Label>
                      <Input type="date" value={uploadMeta.fecha_vencimiento} onChange={e => setUploadMeta({ ...uploadMeta, fecha_vencimiento: e.target.value })} />
                    </div>
                  </div>
                  <Button disabled={loading}>
                    <Upload className="h-4 w-4 mr-2" /> Subir archivo y versionar
                  </Button>
                </form>

                <details className="border-t pt-3">
                  <summary className="text-xs text-muted-foreground cursor-pointer">
                    Registro avanzado por metadata (storage key y SHA-256)
                  </summary>
                  <form onSubmit={createVersion} className="space-y-2 mt-3">
                    <Input type="number" min="1" placeholder="DocumentoID" required value={version.documento_id} onChange={e => setVersion({ ...version, documento_id: e.target.value })} />
                    <Input placeholder="Nombre archivo" required value={version.nombre_archivo} onChange={e => setVersion({ ...version, nombre_archivo: e.target.value })} />
                    <Input placeholder="Storage key" required value={version.storage_key} onChange={e => setVersion({ ...version, storage_key: e.target.value })} />
                    <Input placeholder="SHA256 (64 caracteres hex)" required value={version.sha256} onChange={e => setVersion({ ...version, sha256: e.target.value })} />
                    <div className="grid grid-cols-2 gap-2">
                      <Input type="date" value={version.fecha_emision} onChange={e => setVersion({ ...version, fecha_emision: e.target.value })} />
                      <Input type="date" value={version.fecha_vencimiento} onChange={e => setVersion({ ...version, fecha_vencimiento: e.target.value })} />
                    </div>
                    <Button variant="outline" disabled={loading}>
                      Agregar version
                    </Button>
                  </form>
                </details>
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle>Versiones, Integridad SHA-256 y Kardex</CardTitle>
                <CardDescription>
                  {selectedDocId
                    ? `Historial inmutable, verificacion de integridad y revision del documento #${selectedDocId}.`
                    : 'Selecciona un documento para ver sus versiones, huella SHA-256 y el Kardex.'}
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-4">
                {selectedDocId && (
                  <>
                    <div className="space-y-2">
                      <Input placeholder="Motivo de validacion o rechazo (opcional)" value={reviewMotivo} onChange={e => setReviewMotivo(e.target.value)} />
                      <div className="max-h-52 overflow-auto divide-y border rounded-md px-3">
                        {versiones.map(ver => (
                          <div key={ver.DocumentoVersionID} className="py-2 text-sm space-y-1">
                            <div className="flex items-center justify-between gap-2">
                              <div>
                                <b>v{ver.NumeroVersion}</b> · {ver.NombreArchivo}{' '}
                                <Badge variant={revisionBadgeVariant(ver.EstadoRevision)}>{ver.EstadoRevision}</Badge>
                              </div>
                              <div className="flex gap-1">
                                <Button size="sm" variant="ghost" onClick={() => handleDownloadVersion(selectedDocId, ver)} title="Descargar verificando SHA-256">
                                  <Download className="h-4 w-4" />
                                </Button>
                                <Button size="sm" variant="outline" onClick={() => handleReviewVersion(selectedDocId, ver.DocumentoVersionID, 'VALIDADO')}>
                                  <CheckCircle2 className="h-4 w-4 text-emerald-600 mr-1" /> Validar
                                </Button>
                                <Button size="sm" variant="outline" onClick={() => handleReviewVersion(selectedDocId, ver.DocumentoVersionID, 'RECHAZADO')}>
                                  <XCircle className="h-4 w-4 text-red-600 mr-1" /> Rechazar
                                </Button>
                              </div>
                            </div>
                            <div className="text-xs text-muted-foreground">
                              Emision: {ver.FechaEmision || '-'} · Vence: {ver.FechaVencimiento || 'Sin vencimiento'} · Revisor: {ver.RevisadoPorNombre || '-'}
                            </div>
                            {ver.SHA256 && (
                              <div className="text-[11px] font-mono text-muted-foreground break-all">
                                Integridad SHA-256: {ver.SHA256}
                              </div>
                            )}
                          </div>
                        ))}
                        {versiones.length === 0 && (
                          <div className="py-3 text-xs text-muted-foreground">Sin versiones cargadas.</div>
                        )}
                      </div>
                    </div>

                    <div className="border-t pt-3">
                      <div className="text-sm font-medium mb-2">Kardex documental (trazabilidad)</div>
                      <div className="max-h-48 overflow-auto divide-y">
                        {kardex.map(k => {
                          const detailText = formatKardexDetail(k.DetalleJSON);
                          return (
                            <div key={k.MovimientoID} className="py-2 text-sm">
                              <b>{KARDEX_LABELS[k.TipoMovimiento] || k.TipoMovimiento}</b>
                              {k.NumeroVersion ? <span className="ml-1 text-xs">v{k.NumeroVersion}</span> : null}
                              <div className="text-xs text-muted-foreground">
                                {String(k.FechaUTC || '')} · {k.UsuarioNombre || `Usuario #${k.UsuarioID || '-'}`}
                              </div>
                              {detailText && <div className="text-xs text-slate-700 mt-0.5">{detailText}</div>}
                            </div>
                          );
                        })}
                        {kardex.length === 0 && (
                          <div className="py-2 text-xs text-muted-foreground">Sin movimientos registrados.</div>
                        )}
                      </div>
                    </div>
                  </>
                )}
              </CardContent>
            </Card>
          </div>
        </TabsContent>

        <TabsContent value="vigencias-cumplimiento" className="space-y-6">
          <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
            <Card>
              <CardHeader>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <CardTitle className="flex gap-2 items-center">
                      <FileClock className="h-5 w-5" /> Vencimientos
                    </CardTitle>
                    <CardDescription>
                      Semaforo calculado en SQL Server para documentos vigentes, proximos a vencer ({dias} dias) y vencidos.
                    </CardDescription>
                  </div>
                  <div className="flex gap-3 text-xs">
                    <label className="flex items-center gap-1.5">
                      <input type="checkbox" checked={incluirVencidos} onChange={e => setIncluirVencidos(e.target.checked)} />
                      Vencidos
                    </label>
                    <label className="flex items-center gap-1.5">
                      <input type="checkbox" checked={incluirVigentes} onChange={e => setIncluirVigentes(e.target.checked)} />
                      Vigentes
                    </label>
                  </div>
                </div>
              </CardHeader>
              <CardContent>
                <div className="divide-y max-h-96 overflow-auto">
                  {vencimientos.map(v => (
                    <div key={v.DocumentoVersionID} className="py-3 text-sm flex items-center justify-between gap-2">
                      <div>
                        <b>{v.Titulo}</b>{' '}
                        <Badge variant="outline" className="text-[11px]">
                          {v.PropietarioTipo}
                        </Badge>
                        <div className="text-xs text-muted-foreground">
                          {v.TipoDocumento}
                          {v.PropietarioPersonaNombre ? ` · ${v.PropietarioPersonaNombre}` : ''} · Vence: {v.FechaVencimiento} · {v.DiasRestantes} dias
                        </div>
                      </div>
                      <span className={`text-xs px-2 py-0.5 rounded border font-medium ${semaforoClass(v.Semaforo)}`}>
                        {v.Semaforo || 'VIGENTE'}
                      </span>
                    </div>
                  ))}
                  {vencimientos.length === 0 && (
                    <div className="py-6 text-sm text-muted-foreground text-center">
                      Sin documentos validados con fecha de vencimiento en este filtro.
                    </div>
                  )}
                </div>
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle className="flex gap-2 items-center">
                  <Bell className="h-5 w-5" /> Alertas
                </CardTitle>
                <CardDescription>
                  Reglas configurables para empresa, relaciones y documentos personales; programacion idempotente via Scheduler canonico.
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="divide-y max-h-48 overflow-auto border rounded-md px-3">
                  {alertas.map(a => (
                    <div key={a.AlertaReglaID} className="py-2 text-sm flex items-center justify-between gap-2">
                      <div>
                        <b>{a.DiasAntes} dias antes</b> · <Badge variant="outline">{a.Canal}</Badge>{' '}
                        <Badge variant={a.Activo ? 'default' : 'secondary'}>{a.Activo ? 'ACTIVA' : 'INACTIVA'}</Badge>
                        <div className="text-xs text-muted-foreground">
                          Tipo: {a.TipoDocumentoNombre || 'Todos'} · Destinatario: {a.UsuarioObjetivoNombre || 'General'}
                        </div>
                      </div>
                      {a.EmpresaID === empresa && (
                        <div className="flex gap-1">
                          <Button size="sm" variant="outline" onClick={() => editAlerta(a)}>
                            Editar
                          </Button>
                          <Button size="sm" variant="ghost" onClick={() => toggleAlertaActivo(a)}>
                            {a.Activo ? 'Desactivar' : 'Activar'}
                          </Button>
                        </div>
                      )}
                    </div>
                  ))}
                  {alertas.length === 0 && (
                    <div className="py-4 text-xs text-muted-foreground">Sin reglas configuradas.</div>
                  )}
                </div>

                <form onSubmit={submitAlerta} className="grid grid-cols-2 gap-2">
                  <select
                    className="border rounded-md h-10 px-3 bg-background"
                    value={alerta.tipo_documento_id}
                    onChange={e => setAlerta({ ...alerta, tipo_documento_id: e.target.value })}
                  >
                    <option value="">Todos los tipos de documento</option>
                    {activeTipos.map(t => (
                      <option key={t.TipoDocumentoID} value={t.TipoDocumentoID}>
                        {t.Nombre}
                      </option>
                    ))}
                  </select>
                  <select
                    className="border rounded-md h-10 px-3 bg-background"
                    value={alerta.usuario_objetivo_id}
                    onChange={e => setAlerta({ ...alerta, usuario_objetivo_id: e.target.value })}
                  >
                    <option value="">Usuario destinatario (opcional)</option>
                    {usuariosCatalogo.map(u => (
                      <option key={u.id} value={u.id}>
                        #{u.id} {u.label}
                      </option>
                    ))}
                  </select>
                  <Input
                    type="number"
                    min="0"
                    max="3650"
                    required
                    placeholder="Dias antes"
                    value={alerta.dias_antes}
                    onChange={e => setAlerta({ ...alerta, dias_antes: e.target.value })}
                  />
                  <select
                    className="border rounded-md h-10 px-3 bg-background"
                    value={alerta.canal}
                    onChange={e => setAlerta({ ...alerta, canal: e.target.value })}
                  >
                    <option value="TAREA">TAREA (Sistema de Tareas)</option>
                    <option value="EMAIL">EMAIL</option>
                    <option value="WHATSAPP">WHATSAPP</option>
                    <option value="APP">APP</option>
                  </select>
                  <div className="col-span-2 flex gap-2">
                    <Button className="flex-1" disabled={!config?.CatalogoLegalAmpliadoActivo || loading}>
                      {editingAlertaId ? 'Guardar regla' : 'Crear regla'}
                    </Button>
                    {editingAlertaId && (
                      <Button
                        type="button"
                        variant="outline"
                        onClick={() => {
                          setEditingAlertaId(null);
                          setAlerta(emptyAlerta);
                        }}
                      >
                        Cancelar
                      </Button>
                    )}
                  </div>
                </form>
              </CardContent>
            </Card>

            <Card className="xl:col-span-2">
              <CardHeader>
                <CardTitle>Historial de Eventos de Alerta</CardTitle>
                <CardDescription>Bitacora canonica sin duplicados para expedientes empresariales, personales y de relaciones.</CardDescription>
              </CardHeader>
              <CardContent>
                <div className="overflow-auto">
                  <table className="w-full text-sm">
                    <thead>
                      <tr className="text-left border-b">
                        <th className="py-2">Evento</th>
                        <th>Documento</th>
                        <th>Propietario</th>
                        <th>Canal</th>
                        <th>Destinatario</th>
                        <th>Fecha Programada</th>
                        <th>Fecha Objetivo</th>
                        <th>Estado</th>
                        <th>Referencia</th>
                      </tr>
                    </thead>
                    <tbody>
                      {alertaEventos.map(ev => (
                        <tr key={ev.AlertaEventoID} className="border-b">
                          <td className="py-2">#{ev.AlertaEventoID}</td>
                          <td>{ev.Titulo}</td>
                          <td>
                            <Badge variant="outline">{ev.PropietarioTipo || '-'}</Badge>
                          </td>
                          <td>{ev.Canal}</td>
                          <td>{ev.UsuarioObjetivoNombre || '-'}</td>
                          <td>{ev.FechaProgramada}</td>
                          <td>{ev.FechaObjetivo}</td>
                          <td>
                            <Badge variant={ev.Estado === 'ERROR' ? 'destructive' : 'outline'}>{ev.Estado}</Badge>
                          </td>
                          <td className="text-xs text-muted-foreground">
                            {ev.TareaReferencia || ev.NotificacionReferencia || ev.ErrorMensaje || '-'}
                          </td>
                        </tr>
                      ))}
                      {alertaEventos.length === 0 && (
                        <tr>
                          <td colSpan="9" className="py-4 text-center text-muted-foreground">
                            Sin eventos de alerta registrados para esta empresa.
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </CardContent>
            </Card>
          </div>
        </TabsContent>

        <TabsContent value="administracion-empresarial" className="space-y-6">
          <Card>
            <CardHeader>
              <CardTitle className="flex gap-2 items-center">
                <Building2 className="h-5 w-5" /> Activacion por empresa
              </CardTitle>
              <CardDescription>
                Configura que empresas canonicas del grupo operan con Gobierno Corporativo y sus dias de alerta por defecto.
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="flex flex-wrap gap-3 items-end pb-3 border-b">
                <div className="text-sm pb-2">
                  Empresa seleccionada (#{empresaId || '-'}):{' '}
                  <b>{config?.CatalogoLegalAmpliadoActivo ? 'ACTIVO' : 'INACTIVO'}</b>
                </div>
                <div>
                  <Label className="text-xs">Dias alerta por defecto</Label>
                  <Input
                    className="w-28"
                    type="number"
                    min="0"
                    max="3650"
                    value={diasAlertaConfig}
                    onChange={e => setDiasAlertaConfig(e.target.value)}
                  />
                </div>
                <Button onClick={() => saveConfig(empresa, true, diasAlertaConfig)} disabled={!validEmpresa || loading}>
                  Activar / Guardar dias
                </Button>
                <Button variant="outline" onClick={() => saveConfig(empresa, false, diasAlertaConfig)} disabled={!validEmpresa || loading}>
                  Desactivar
                </Button>
              </div>
              <div className="overflow-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="text-left border-b">
                      <th className="py-2">ID</th>
                      <th>Empresa</th>
                      <th>RFC</th>
                      <th>Estado</th>
                      <th>Dias Alerta</th>
                      <th>Personas</th>
                      <th>Documentos</th>
                      <th>Accion</th>
                    </tr>
                  </thead>
                  <tbody>
                    {empresas.map(emp => (
                      <tr key={emp.EmpresaID} className="border-b">
                        <td className="py-2">#{emp.EmpresaID}</td>
                        <td className="font-medium">{emp.NombreEmpresa}</td>
                        <td>{emp.RFC || '-'}</td>
                        <td>
                          <Badge variant={emp.CatalogoLegalAmpliadoActivo ? 'default' : 'secondary'}>
                            {emp.CatalogoLegalAmpliadoActivo ? 'ACTIVO' : 'INACTIVO'}
                          </Badge>
                        </td>
                        <td>{emp.DiasAlertaDefault ?? '-'}</td>
                        <td>{emp.TotalPersonas || 0}</td>
                        <td>{emp.TotalDocumentos || 0}</td>
                        <td>
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => saveConfig(emp.EmpresaID, !emp.CatalogoLegalAmpliadoActivo, emp.DiasAlertaDefault ?? 30)}
                            disabled={loading}
                          >
                            {emp.CatalogoLegalAmpliadoActivo ? 'Desactivar' : 'Activar'}
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </CardContent>
          </Card>

          <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
            <Card>
              <CardHeader>
                <CardTitle>Catalogo de Roles Corporativos</CardTitle>
                <CardDescription>Define roles societarios independientes de RBAC (Socios, Consejo, Representantes, Apoderados).</CardDescription>
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="divide-y max-h-52 overflow-auto border rounded-md px-3">
                  {rolesCatalogo.map(rol => (
                    <div key={rol.RolCorporativoID} className="py-2 text-sm flex items-center justify-between gap-2">
                      <div>
                        <b>{rol.Nombre}</b> <span className="text-xs text-muted-foreground">({rol.Codigo})</span>{' '}
                        <Badge variant={rol.Activo ? 'default' : 'secondary'}>{rol.Activo ? 'ACTIVO' : 'INACTIVO'}</Badge>
                        <div className="text-xs text-muted-foreground">
                          {rol.RequiereParticipacion ? 'Con participacion % · ' : ''}
                          {rol.RequiereFacultades ? 'Con facultades' : 'Sin facultades'}
                        </div>
                      </div>
                      <div className="flex gap-1">
                        <Button size="sm" variant="outline" onClick={() => editRolCatalogo(rol)}>
                          Editar
                        </Button>
                        <Button size="sm" variant="ghost" onClick={() => toggleRolCatalogo(rol)}>
                          {rol.Activo ? 'Desactivar' : 'Activar'}
                        </Button>
                      </div>
                    </div>
                  ))}
                  {rolesCatalogo.length === 0 && (
                    <div className="py-4 text-xs text-muted-foreground">Sin roles corporativos registrados.</div>
                  )}
                </div>
                <form onSubmit={submitRolCatalogo} className="grid grid-cols-2 gap-2">
                  <Input
                    placeholder="Codigo (ej. SOCIO)"
                    required
                    disabled={Boolean(editingRolId)}
                    value={rolForm.codigo}
                    onChange={e => setRolForm({ ...rolForm, codigo: e.target.value })}
                  />
                  <Input placeholder="Nombre del rol" required value={rolForm.nombre} onChange={e => setRolForm({ ...rolForm, nombre: e.target.value })} />
                  <label className="flex items-center gap-2 text-xs">
                    <input
                      type="checkbox"
                      checked={rolForm.requiere_participacion}
                      onChange={e => setRolForm({ ...rolForm, requiere_participacion: e.target.checked })}
                    />
                    Requiere participacion %
                  </label>
                  <label className="flex items-center gap-2 text-xs">
                    <input
                      type="checkbox"
                      checked={rolForm.requiere_facultades}
                      onChange={e => setRolForm({ ...rolForm, requiere_facultades: e.target.checked })}
                    />
                    Requiere facultades
                  </label>
                  <div className="col-span-2 flex gap-2">
                    <Button className="flex-1" disabled={loading}>
                      {editingRolId ? 'Guardar rol corporativo' : 'Crear rol corporativo'}
                    </Button>
                    {editingRolId && (
                      <Button
                        type="button"
                        variant="outline"
                        onClick={() => {
                          setEditingRolId(null);
                          setRolForm(emptyRolCatalogo);
                        }}
                      >
                        Cancelar
                      </Button>
                    )}
                  </div>
                </form>
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle>Catalogo de Tipos de Documento</CardTitle>
                <CardDescription>Actas, poderes, identificaciones, contratos y polizas con regla de propietario permitido.</CardDescription>
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="divide-y max-h-52 overflow-auto border rounded-md px-3">
                  {tipos.map(td => (
                    <div key={td.TipoDocumentoID} className="py-2 text-sm flex items-center justify-between gap-2">
                      <div>
                        <b>{td.Nombre}</b> <span className="text-xs text-muted-foreground">({td.Codigo})</span>{' '}
                        <Badge variant={td.Activo ? 'default' : 'secondary'}>{td.Activo ? 'ACTIVO' : 'INACTIVO'}</Badge>
                        <div className="text-xs text-muted-foreground">
                          Propietario: {td.PropietarioPermitido} · {td.Sensibilidad} · {td.RequiereVigencia ? 'Con vigencia' : 'Sin vigencia'}
                        </div>
                      </div>
                      <div className="flex gap-1">
                        <Button size="sm" variant="outline" onClick={() => editTipoDoc(td)}>
                          Editar
                        </Button>
                        <Button size="sm" variant="ghost" onClick={() => toggleTipoDoc(td)}>
                          {td.Activo ? 'Desactivar' : 'Activar'}
                        </Button>
                      </div>
                    </div>
                  ))}
                  {tipos.length === 0 && (
                    <div className="py-4 text-xs text-muted-foreground">Sin tipos de documento registrados.</div>
                  )}
                </div>
                <form onSubmit={submitTipoDoc} className="grid grid-cols-2 gap-2">
                  <Input
                    placeholder="Codigo (ej. ACTA_CONST)"
                    required
                    disabled={Boolean(editingTipoDocId)}
                    value={tipoDocForm.codigo}
                    onChange={e => setTipoDocForm({ ...tipoDocForm, codigo: e.target.value })}
                  />
                  <Input placeholder="Nombre del tipo" required value={tipoDocForm.nombre} onChange={e => setTipoDocForm({ ...tipoDocForm, nombre: e.target.value })} />
                  <select
                    className="border rounded-md h-10 px-3 bg-background"
                    value={tipoDocForm.propietario_permitido}
                    onChange={e => setTipoDocForm({ ...tipoDocForm, propietario_permitido: e.target.value })}
                  >
                    <option value="CUALQUIERA">CUALQUIERA</option>
                    <option value="EMPRESA">EMPRESA</option>
                    <option value="PERSONA">PERSONA</option>
                    <option value="RELACION">RELACION</option>
                  </select>
                  <select
                    className="border rounded-md h-10 px-3 bg-background"
                    value={tipoDocForm.sensibilidad}
                    onChange={e => setTipoDocForm({ ...tipoDocForm, sensibilidad: e.target.value })}
                  >
                    <option value="CONFIDENCIAL">CONFIDENCIAL</option>
                    <option value="RESTRINGIDO">RESTRINGIDO</option>
                    <option value="INTERNO">INTERNO</option>
                  </select>
                  <label className="flex items-center gap-2 text-xs col-span-2">
                    <input
                      type="checkbox"
                      checked={tipoDocForm.requiere_vigencia}
                      onChange={e => setTipoDocForm({ ...tipoDocForm, requiere_vigencia: e.target.checked })}
                    />
                    Requiere fecha de vigencia
                  </label>
                  <div className="col-span-2 flex gap-2">
                    <Button className="flex-1" disabled={loading}>
                      {editingTipoDocId ? 'Guardar tipo de documento' : 'Crear tipo de documento'}
                    </Button>
                    {editingTipoDocId && (
                      <Button
                        type="button"
                        variant="outline"
                        onClick={() => {
                          setEditingTipoDocId(null);
                          setTipoDocForm(emptyTipoDoc);
                        }}
                      >
                        Cancelar
                      </Button>
                    )}
                  </div>
                </form>
              </CardContent>
            </Card>
          </div>
        </TabsContent>
      </Tabs>
    </div>
  );
}
