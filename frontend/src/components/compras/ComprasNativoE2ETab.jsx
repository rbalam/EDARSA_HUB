import React, { useState, useEffect, useMemo, useCallback } from 'react';
import api from '../../lib/api';
import { Card, CardHeader, CardTitle, CardContent } from '../ui/card';
import { Button } from '../ui/button';
import { Input } from '../ui/input';
import { Label } from '../ui/label';
import { toast } from 'sonner';
import {
  ShoppingCart,
  ShieldCheck,
  CheckCircle2,
  XCircle,
  FileText,
  PackageCheck,
  History,
  Loader2,
  RotateCcw,
  RefreshCw,
  Plus,
  Trash2,
  Send,
  FolderOpen,
} from 'lucide-react';

const IDEMP_STORAGE_PREFIX = 'compras_nativo_r2_idemp_';

const getOrCreateIdempotencyKey = (scopeKey, prefix) => {
  const fullKey = `${IDEMP_STORAGE_PREFIX}${scopeKey}`;
  try {
    const existing = window.sessionStorage.getItem(fullKey);
    if (existing && existing.length >= 8) return existing;
    const created = `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 10).toUpperCase()}`;
    window.sessionStorage.setItem(fullKey, created);
    return created;
  } catch {
    return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 10).toUpperCase()}`;
  }
};

const clearIdempotencyKey = (scopeKey) => {
  try {
    window.sessionStorage.removeItem(`${IDEMP_STORAGE_PREFIX}${scopeKey}`);
  } catch {
    // Ignorar si sessionStorage no esta disponible
  }
};

const BANDEJA_TABS = [
  { key: 'solicitudes', label: 'Solicitudes' },
  { key: 'auditoria', label: 'Auditoria' },
  { key: 'autorizacion', label: 'Autorizacion' },
  { key: 'ordenes_compra', label: 'Ordenes de Compra' },
  { key: 'recepciones', label: 'Recepciones' },
  { key: 'incidencias', label: 'Incidencias' },
  { key: 'expedientes', label: 'Expedientes' },
];

export default function ComprasNativoE2ETab({ selectedUnidad, unidadesNegocio = [] }) {
  const [loading, setLoading] = useState(false);
  const [loadingContexto, setLoadingContexto] = useState(false);
  const [bandejaActiva, setBandejaActiva] = useState('expedientes');

  // Catalogos canonicos y bandejas persistentes cargados desde backend (cero IDs hardcodeados)
  const [catalogos, setCatalogos] = useState(null);
  const [bandejasData, setBandejasData] = useState(null);
  const [expedienteActivo, setExpedienteActivo] = useState(null);

  // Formulario multi-linea de Pedido del Solicitante
  const [almacenId, setAlmacenId] = useState('');
  const [proveedorId, setProveedorId] = useState('');
  const [monedaId, setMonedaId] = useState('');
  const [categoriaPresupuesto, setCategoriaPresupuesto] = useState('');
  const [motivoCompra, setMotivoCompra] = useState('');
  const [lineasDraft, setLineasDraft] = useState([
    { producto_id: '', presentacion_producto_id: '', unidad_medida: '', cantidad: '', precio_estimado: '', descuento_porcentaje: '0', tasa_impuesto: '0' },
  ]);

  // Acciones por rol sobre el expediente seleccionado
  const [comentarioAutorizacion, setComentarioAutorizacion] = useState('');
  const [acusePortalRef, setAcusePortalRef] = useState('');
  const [destinoPortal, setDestinoPortal] = useState('');
  const [documentoProveedor, setDocumentoProveedor] = useState('');
  const [cantidadesRecepcion, setCantidadesRecepcion] = useState({});
  const [motivoCancelacion, setMotivoCancelacion] = useState('');

  const unidadActual = useMemo(() => {
    if (!selectedUnidad) return null;
    return unidadesNegocio.find((u) => String(u.id) === String(selectedUnidad)) || null;
  }, [selectedUnidad, unidadesNegocio]);

  const empresaActualId = useMemo(() => {
    const raw = unidadActual?.empresa_id ?? unidadActual?.EmpresaID ?? null;
    const n = Number(raw);
    return Number.isFinite(n) && n > 0 ? n : null;
  }, [unidadActual]);

  const extractErr = (err) => {
    const d = err?.response?.data?.detail;
    if (typeof d === 'object' && d !== null) return `${d.codigo || 'ERROR'}: ${d.mensaje || ''}`;
    return d || err?.message || 'Error en operacion de compras';
  };

  const cargarCatalogosYBandejas = useCallback(async () => {
    if (!selectedUnidad || !empresaActualId) return;
    setLoadingContexto(true);
    try {
      const qs = `?empresa_id=${encodeURIComponent(empresaActualId)}&unidad_negocio_pk=${encodeURIComponent(selectedUnidad)}`;
      const [catRes, banRes] = await Promise.all([
        api.get(`/v2/compras-nativas/catalogos${qs}`),
        api.get(`/v2/compras-nativas/bandejas${qs}`),
      ]);
      setCatalogos(catRes.data);
      setBandejasData(banRes.data);
    } catch (err) {
      toast.error(extractErr(err));
    } finally {
      setLoadingContexto(false);
    }
  }, [selectedUnidad, empresaActualId]);

  useEffect(() => {
    setExpedienteActivo(null);
    setAlmacenId('');
    setProveedorId('');
    setMonedaId('');
    setCategoriaPresupuesto('');
    cargarCatalogosYBandejas();
  }, [cargarCatalogosYBandejas]);

  const cargarExpediente = useCallback(async (pedidoId, ordenId = null) => {
    if (!pedidoId) return;
    setLoading(true);
    try {
      const qs = ordenId ? `?orden_compra_id=${encodeURIComponent(ordenId)}` : '';
      const res = await api.get(`/v2/compras-nativas/expedientes/${pedidoId}${qs}`);
      setExpedienteActivo(res.data);
      if (res.data?.orden_compra?.lineas) {
        const initCant = {};
        res.data.orden_compra.lineas.forEach((ln) => {
          initCant[ln.detalle_orden_compra_id] = String(ln.cantidad_pendiente);
        });
        setCantidadesRecepcion(initCant);
      }
    } catch (err) {
      toast.error(extractErr(err));
    } finally {
      setLoading(false);
    }
  }, []);

  const permisos = bandejasData?.permisos_efectivos || catalogos?.permisos_efectivos || {};
  const accionesExpediente = expedienteActivo?.acciones_permitidas || [];
  const almacenes = catalogos?.almacenes || [];
  const proveedores = catalogos?.proveedores || [];
  const productos = catalogos?.productos || [];
  const presentaciones = catalogos?.presentaciones || [];
  const monedas = catalogos?.monedas || [];
  const categoriasPres = catalogos?.categorias_presupuesto || [];

  const almacenSeleccionado = useMemo(
    () => almacenes.find((a) => String(a.AlmacenID) === String(almacenId)) || null,
    [almacenes, almacenId]
  );

  const presentacionesPorProducto = useMemo(() => {
    const map = {};
    presentaciones.forEach((pr) => {
      const pid = String(pr.ProductoID);
      if (!map[pid]) map[pid] = [];
      map[pid].push(pr);
    });
    return map;
  }, [presentaciones]);

  const importeDraft = useMemo(() => {
    return lineasDraft
      .reduce((acc, ln) => {
        const q = parseFloat(ln.cantidad) || 0;
        const p = parseFloat(ln.precio_estimado) || 0;
        const d = parseFloat(ln.descuento_porcentaje) || 0;
        const t = parseFloat(ln.tasa_impuesto) || 0;
        const sub = q * p * (1 - d / 100);
        return acc + sub * (1 + t / 100);
      }, 0)
      .toFixed(2);
  }, [lineasDraft]);

  const updateLineaDraft = (index, patch) => {
    setLineasDraft((prev) =>
      prev.map((item, idx) => (idx === index ? { ...item, ...patch } : item))
    );
  };

  const handleProductoChange = (index, newProductoId) => {
    const prod = productos.find((p) => String(p.ProductoID) === String(newProductoId));
    const presList = presentacionesPorProducto[String(newProductoId)] || [];
    const firstPres = presList[0] || null;
    updateLineaDraft(index, {
      producto_id: newProductoId,
      presentacion_producto_id: firstPres ? String(firstPres.PresentacionProductoID) : '',
      unidad_medida: firstPres
        ? String(firstPres.UnidadPresentacion || '').toUpperCase()
        : String(prod?.UnidadCompra || prod?.UnidadInventario || '').toUpperCase(),
    });
  };

  const handlePresentacionChange = (index, newPresId) => {
    const pres = presentaciones.find((p) => String(p.PresentacionProductoID) === String(newPresId));
    updateLineaDraft(index, {
      presentacion_producto_id: newPresId,
      unidad_medida: pres ? String(pres.UnidadPresentacion || '').toUpperCase() : '',
    });
  };

  const handleCrearPedido = async () => {
    if (!selectedUnidad || !empresaActualId || !almacenSeleccionado || !proveedorId || !monedaId || !categoriaPresupuesto) {
      toast.error('Selecciona Almacen, Proveedor, Moneda y Categoria Presupuestal del catalogo.');
      return;
    }
    if (!motivoCompra.trim() || motivoCompra.trim().length < 5) {
      toast.error('Ingresa el motivo de compra (minimo 5 caracteres).');
      return;
    }
    const lineasPayload = [];
    for (const ln of lineasDraft) {
      if (!ln.producto_id || !ln.unidad_medida || !(Number(ln.cantidad) > 0)) {
        toast.error('Completa producto, unidad y cantidad valida en todas las lineas.');
        return;
      }
      lineasPayload.push({
        producto_id: Number(ln.producto_id),
        presentacion_producto_id: ln.presentacion_producto_id ? Number(ln.presentacion_producto_id) : null,
        unidad_medida: ln.unidad_medida,
        cantidad: Number(ln.cantidad),
        precio_estimado: Number(ln.precio_estimado || 0),
        descuento_porcentaje: Number(ln.descuento_porcentaje || 0),
        tasa_impuesto: Number(ln.tasa_impuesto || 0),
      });
    }

    const draftScope = `pedido_${selectedUnidad}`;
    const idempotencyKey = getOrCreateIdempotencyKey(draftScope, 'PED');
    setLoading(true);
    try {
      const res = await api.post('/v2/compras-nativas/pedidos', {
        empresa_id: empresaActualId,
        unidad_negocio_pk: String(selectedUnidad),
        sucursal_id: Number(almacenSeleccionado.SucursalID),
        almacen_id: Number(almacenSeleccionado.AlmacenID),
        proveedor_sugerido_id: Number(proveedorId),
        motivo_compra: motivoCompra.trim(),
        prioridad: 'MEDIA',
        categoria_presupuesto: categoriaPresupuesto,
        moneda_id: Number(monedaId),
        idempotency_key: idempotencyKey,
        lineas: lineasPayload,
      });
      clearIdempotencyKey(draftScope);
      toast.success(`Pedido ${res.data.folio_pedido} creado por $${res.data.total} ${res.data.moneda_codigo || ''}`);
      await cargarCatalogosYBandejas();
      await cargarExpediente(res.data.pedido_compra_id);
    } catch (err) {
      // Conservar la misma idempotency_key para reintento seguro ante falla transitoria
      toast.error(extractErr(err));
    } finally {
      setLoading(false);
    }
  };

  const handleAuditarPresupuesto = async () => {
    const ped = expedienteActivo?.pedido;
    if (!ped) return;
    setLoading(true);
    try {
      const res = await api.post(`/v2/compras-nativas/pedidos/${ped.pedido_compra_id}/auditar-presupuesto`, {
        row_ver_esperado: ped.row_ver,
        dias_cobertura_objetivo: catalogos?.politica_cobertura_max_dias || 10,
        lead_time_dias: 2,
        enviar_a_autorizacion: true,
      });
      toast.success(`Auditoria y presupuesto jerarquico aprobados (#${res.data.autorizacion_id})`);
      await cargarCatalogosYBandejas();
      await cargarExpediente(ped.pedido_compra_id);
    } catch (err) {
      toast.error(extractErr(err));
    } finally {
      setLoading(false);
    }
  };

  const handleResolverAutorizacion = async (aprobar) => {
    const ped = expedienteActivo?.pedido;
    if (!ped) return;
    if (!aprobar && !comentarioAutorizacion.trim()) {
      toast.error('Ingresa el motivo del rechazo.');
      return;
    }
    setLoading(true);
    try {
      await api.post(`/v2/compras-nativas/pedidos/${ped.pedido_compra_id}/autorizacion`, {
        row_ver_esperado: ped.row_ver,
        aprobar,
        comentario: comentarioAutorizacion.trim() || (aprobar ? 'Autorizado conforme a politica' : ''),
      });
      toast.success(aprobar ? 'Pedido autorizado correctamente' : 'Pedido rechazado');
      setComentarioAutorizacion('');
      await cargarCatalogosYBandejas();
      await cargarExpediente(ped.pedido_compra_id);
    } catch (err) {
      toast.error(extractErr(err));
    } finally {
      setLoading(false);
    }
  };

  const handleEmitirOrden = async () => {
    const ped = expedienteActivo?.pedido;
    if (!ped) return;
    const ocScope = `oc_${ped.pedido_compra_id}`;
    const idempotencyKey = getOrCreateIdempotencyKey(ocScope, 'OC');
    setLoading(true);
    try {
      const res = await api.post('/v2/compras-nativas/ordenes', {
        pedido_compra_id: ped.pedido_compra_id,
        row_ver_pedido_esperado: ped.row_ver,
        idempotency_key: idempotencyKey,
      });
      clearIdempotencyKey(ocScope);
      toast.success(`Orden ${res.data.folio_orden} emitida en estado AUTORIZADA (pendiente de envio a Portal de Proveedores)`);
      await cargarCatalogosYBandejas();
      await cargarExpediente(ped.pedido_compra_id, res.data.orden_compra_id);
    } catch (err) {
      toast.error(extractErr(err));
    } finally {
      setLoading(false);
    }
  };

  const handleConfirmarEnvioPortal = async () => {
    const oc = expedienteActivo?.orden_compra;
    const ped = expedienteActivo?.pedido;
    if (!oc) return;
    if (acusePortalRef.trim().length < 6 || destinoPortal.trim().length < 3) {
      toast.error('Ingresa el acuse/referencia del Portal de Proveedores y el destino notificado.');
      return;
    }
    setLoading(true);
    try {
      await api.post(`/v2/compras-nativas/ordenes/${oc.orden_compra_id}/enviar-portal`, {
        row_ver_esperado: oc.row_ver,
        canal_envio: 'PORTAL_PROVEEDORES',
        acuse_portal_referencia: acusePortalRef.trim(),
        destino_notificacion: destinoPortal.trim(),
      });
      toast.success(`Orden ${oc.folio_orden} marcada ENVIADA con evidencia del Portal de Proveedores`);
      setAcusePortalRef('');
      setDestinoPortal('');
      await cargarCatalogosYBandejas();
      await cargarExpediente(ped.pedido_compra_id, oc.orden_compra_id);
    } catch (err) {
      toast.error(extractErr(err));
    } finally {
      setLoading(false);
    }
  };

  const handleRegistrarRecepcion = async () => {
    const oc = expedienteActivo?.orden_compra;
    const ped = expedienteActivo?.pedido;
    if (!oc || !oc.lineas?.length) return;
    const lineasRec = oc.lineas
      .map((ln) => ({
        orden_detalle_id: ln.detalle_orden_compra_id,
        cantidad_recibida: Number(cantidadesRecepcion[ln.detalle_orden_compra_id] || 0),
        cantidad_rechazada: 0,
      }))
      .filter((item) => item.cantidad_recibida > 0);
    if (!lineasRec.length) {
      toast.error('Indica al menos una cantidad mayor a cero para recibir.');
      return;
    }
    const recScope = `rec_${oc.orden_compra_id}_${oc.row_ver}`;
    const idempotencyKey = getOrCreateIdempotencyKey(recScope, 'REC');
    setLoading(true);
    try {
      const res = await api.post('/v2/compras-nativas/recepciones', {
        orden_compra_id: oc.orden_compra_id,
        row_ver_orden_esperado: oc.row_ver,
        documento_proveedor: documentoProveedor.trim() || null,
        idempotency_key: idempotencyKey,
        lineas: lineasRec,
      });
      clearIdempotencyKey(recScope);
      toast.success(
        `Recepcion ${res.data.folio_recepcion} registrada ($${res.data.valor_recibido}) | Movimiento #${res.data.movimiento_inventario_id}`
      );
      await cargarCatalogosYBandejas();
      await cargarExpediente(ped.pedido_compra_id, oc.orden_compra_id);
    } catch (err) {
      toast.error(extractErr(err));
    } finally {
      setLoading(false);
    }
  };

  const handleCancelarSaldoOC = async () => {
    const oc = expedienteActivo?.orden_compra;
    const ped = expedienteActivo?.pedido;
    if (!oc || motivoCancelacion.trim().length < 5) {
      toast.error('Ingresa el motivo de cancelacion del saldo pendiente (minimo 5 caracteres).');
      return;
    }
    setLoading(true);
    try {
      await api.post(`/v2/compras-nativas/ordenes/${oc.orden_compra_id}/cancelar-pendiente`, {
        row_ver_esperado: oc.row_ver,
        motivo: motivoCancelacion.trim(),
      });
      toast.success('Saldo pendiente de la Orden cancelado sin afectar el inventario ya recibido');
      setMotivoCancelacion('');
      await cargarCatalogosYBandejas();
      await cargarExpediente(ped.pedido_compra_id, oc.orden_compra_id);
    } catch (err) {
      toast.error(extractErr(err));
    } finally {
      setLoading(false);
    }
  };

  const itemsBandeja = bandejasData?.bandejas?.[bandejaActiva] || [];

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader className="flex flex-row items-center justify-between gap-2">
          <div>
            <CardTitle className="flex items-center gap-2 text-lg">
              <ShoppingCart className="h-5 w-5 text-emerald-700" />
              Operacion Nativa de Compras (Bandejas Multiusuario y Expediente Persistente)
            </CardTitle>
            <p className="text-sm text-zinc-500 mt-1">
              Unidad de Negocio: <strong>{unidadActual ? unidadActual.nombre : selectedUnidad || 'Sin seleccionar'}</strong>.
              Catalogos y bandejas provienen del backend conforme a tus permisos vigentes.
            </p>
          </div>
          <Button variant="outline" size="sm" onClick={cargarCatalogosYBandejas} disabled={loadingContexto || !selectedUnidad}>
            <RefreshCw className={`h-4 w-4 mr-1 ${loadingContexto ? 'animate-spin' : ''}`} />
            Actualizar
          </Button>
        </CardHeader>
      </Card>

      {/* Bandejas persistentes por rol (permiten reanudar desde otra sesion sin recapturas) */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            <FolderOpen className="h-4 w-4 text-zinc-700" />
            Bandejas Operativas Persistentes
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="flex flex-wrap gap-2">
            {BANDEJA_TABS.map((tab) => {
              const count = bandejasData?.bandejas?.[tab.key]?.length || 0;
              return (
                <Button
                  key={tab.key}
                  size="sm"
                  variant={bandejaActiva === tab.key ? 'default' : 'outline'}
                  onClick={() => setBandejaActiva(tab.key)}
                >
                  {tab.label} ({count})
                </Button>
              );
            })}
          </div>
          {itemsBandeja.length === 0 ? (
            <p className="text-sm text-zinc-500 py-2">No hay expedientes en esta bandeja para la unidad seleccionada.</p>
          ) : (
            <div className="divide-y border rounded-md">
              {itemsBandeja.map((item) => (
                <div key={item.pedido_compra_id} className="p-3 flex flex-wrap items-center justify-between gap-2 text-sm">
                  <div>
                    <strong>{item.folio_pedido}</strong> ({item.estatus_pedido})
                    {item.folio_orden ? ` -> ${item.folio_orden} (${item.estatus_orden})` : ''}
                    <div className="text-xs text-zinc-500">
                      {item.proveedor_nombre} | {item.almacen_nombre} | Total: ${item.total} {item.moneda_codigo}
                      {item.compromiso_pendiente ? ` | Pendiente: $${item.compromiso_pendiente}` : ''}
                    </div>
                  </div>
                  <Button size="sm" variant="outline" onClick={() => cargarExpediente(item.pedido_compra_id, item.orden_compra_id)}>
                    Abrir Expediente
                  </Button>
                </div>
              ))}
            </div>
          )}
        </CardContent>
      </Card>

      {/* Paso 1: Captura de Pedido Multi-Linea (visible solo para Solicitante autorizado) */}
      {permisos.solicitante && (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">1. Solicitante — Nueva Solicitud de Compra (Multi-producto)</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid grid-cols-1 md:grid-cols-4 gap-3">
              <div>
                <Label>Almacen Destino</Label>
                <select className="w-full h-10 rounded-md border px-2 text-sm" value={almacenId} onChange={(e) => setAlmacenId(e.target.value)}>
                  <option value="">Seleccionar almacen...</option>
                  {almacenes.map((a) => (
                    <option key={a.AlmacenID} value={a.AlmacenID}>
                      {a.CodigoAlmacen} — {a.NombreAlmacen}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <Label>Proveedor Autorizado</Label>
                <select className="w-full h-10 rounded-md border px-2 text-sm" value={proveedorId} onChange={(e) => setProveedorId(e.target.value)}>
                  <option value="">Seleccionar proveedor...</option>
                  {proveedores.map((p) => (
                    <option key={p.ProveedorID} value={p.ProveedorID}>
                      {p.RazonSocial} ({p.RFC})
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <Label>Moneda</Label>
                <select className="w-full h-10 rounded-md border px-2 text-sm" value={monedaId} onChange={(e) => setMonedaId(e.target.value)}>
                  <option value="">Seleccionar moneda...</option>
                  {monedas.map((m) => (
                    <option key={m.MonedaID} value={m.MonedaID}>
                      {m.Codigo} — {m.Descripcion}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <Label>Categoria Presupuestal</Label>
                <select className="w-full h-10 rounded-md border px-2 text-sm" value={categoriaPresupuesto} onChange={(e) => setCategoriaPresupuesto(e.target.value)}>
                  <option value="">Seleccionar categoria...</option>
                  {categoriasPres.map((c, i) => (
                    <option key={`${c.Categoria}-${c.SubCategoria || i}`} value={c.Categoria}>
                      {c.Categoria}{c.SubCategoria ? ` / ${c.SubCategoria}` : ''}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div>
              <Label>Motivo de Compra</Label>
              <Input value={motivoCompra} onChange={(e) => setMotivoCompra(e.target.value)} placeholder="Describe la necesidad operativa" />
            </div>

            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <Label>Lineas del Pedido</Label>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() =>
                    setLineasDraft((prev) => [
                      ...prev,
                      { producto_id: '', presentacion_producto_id: '', unidad_medida: '', cantidad: '', precio_estimado: '', descuento_porcentaje: '0', tasa_impuesto: '0' },
                    ])
                  }
                >
                  <Plus className="h-4 w-4 mr-1" /> Agregar Producto
                </Button>
              </div>
              {lineasDraft.map((ln, idx) => {
                const presOpts = presentacionesPorProducto[String(ln.producto_id)] || [];
                return (
                  <div key={idx} className="grid grid-cols-1 md:grid-cols-7 gap-2 items-end border p-2 rounded-md">
                    <div className="md:col-span-2">
                      <Label className="text-xs">Producto</Label>
                      <select
                        className="w-full h-9 rounded-md border px-2 text-xs"
                        value={ln.producto_id}
                        onChange={(e) => handleProductoChange(idx, e.target.value)}
                      >
                        <option value="">Seleccionar producto...</option>
                        {productos.map((pr) => (
                          <option key={pr.ProductoID} value={pr.ProductoID}>
                            {pr.CodigoProducto} — {pr.NombreProducto}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <Label className="text-xs">Presentacion / Unidad</Label>
                      <select
                        className="w-full h-9 rounded-md border px-2 text-xs"
                        value={ln.presentacion_producto_id}
                        onChange={(e) => handlePresentacionChange(idx, e.target.value)}
                        disabled={!presOpts.length}
                      >
                        <option value="">{ln.unidad_medida || 'Unidad base'}</option>
                        {presOpts.map((pp) => (
                          <option key={pp.PresentacionProductoID} value={pp.PresentacionProductoID}>
                            {pp.NombrePresentacion} ({pp.UnidadPresentacion} x{pp.FactorConversionInventario})
                          </option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <Label className="text-xs">Cantidad</Label>
                      <Input type="number" value={ln.cantidad} onChange={(e) => updateLineaDraft(idx, { cantidad: e.target.value })} />
                    </div>
                    <div>
                      <Label className="text-xs">Precio Unit.</Label>
                      <Input type="number" value={ln.precio_estimado} onChange={(e) => updateLineaDraft(idx, { precio_estimado: e.target.value })} />
                    </div>
                    <div>
                      <Label className="text-xs">Desc % / IVA %</Label>
                      <div className="flex gap-1">
                        <Input type="number" value={ln.descuento_porcentaje} onChange={(e) => updateLineaDraft(idx, { descuento_porcentaje: e.target.value })} />
                        <Input type="number" value={ln.tasa_impuesto} onChange={(e) => updateLineaDraft(idx, { tasa_impuesto: e.target.value })} />
                      </div>
                    </div>
                    <div className="flex justify-end">
                      <Button
                        type="button"
                        size="sm"
                        variant="ghost"
                        disabled={lineasDraft.length <= 1}
                        onClick={() => setLineasDraft((prev) => prev.filter((_, i) => i !== idx))}
                      >
                        <Trash2 className="h-4 w-4" />
                      </Button>
                    </div>
                  </div>
                );
              })}
            </div>

            <div className="flex items-center justify-between pt-2 border-t">
              <div className="text-sm font-medium">Total estimado del pedido: ${importeDraft}</div>
              <Button onClick={handleCrearPedido} disabled={loading}>
                {loading && <Loader2 className="h-4 w-4 mr-1 animate-spin" />}
                Registrar Pedido
              </Button>
            </div>
          </CardContent>
        </Card>
      )}

      {/* Expediente Compartido Activo (cero recapturas entre roles) */}
      {expedienteActivo?.pedido && (
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <ShieldCheck className="h-4 w-4 text-blue-700" />
              Expediente {expedienteActivo.pedido.folio_pedido} — {expedienteActivo.pedido.estatus}
            </CardTitle>
            <p className="text-xs text-zinc-500">
              Proveedor: <strong>{expedienteActivo.pedido.proveedor_nombre}</strong> | Almacen:{' '}
              <strong>{expedienteActivo.pedido.almacen_nombre}</strong> | Total:{' '}
              <strong>${expedienteActivo.pedido.total} {expedienteActivo.pedido.moneda_codigo}</strong>
            </p>
          </CardHeader>
          <CardContent className="space-y-4">
            {/* Auditoria y Autorizacion (solo acciones permitidas al usuario actual) */}
            <div className="flex flex-wrap gap-2 items-center">
              {accionesExpediente.includes('AUDITAR_PRESUPUESTO') && (
                <Button variant="outline" onClick={handleAuditarPresupuesto} disabled={loading}>
                  Ejecutar Auditoria y Validar Presupuesto Jerarquico
                </Button>
              )}
              {(accionesExpediente.includes('AUTORIZAR_PEDIDO') || accionesExpediente.includes('RECHAZAR_PEDIDO')) && (
                <>
                  <Input
                    className="max-w-xs"
                    placeholder="Comentario de autorizacion o motivo de rechazo"
                    value={comentarioAutorizacion}
                    onChange={(e) => setComentarioAutorizacion(e.target.value)}
                  />
                  {accionesExpediente.includes('AUTORIZAR_PEDIDO') && (
                    <Button onClick={() => handleResolverAutorizacion(true)} disabled={loading}>
                      <CheckCircle2 className="h-4 w-4 mr-1" /> Autorizar
                    </Button>
                  )}
                  {accionesExpediente.includes('RECHAZAR_PEDIDO') && (
                    <Button variant="destructive" onClick={() => handleResolverAutorizacion(false)} disabled={loading}>
                      <XCircle className="h-4 w-4 mr-1" /> Rechazar
                    </Button>
                  )}
                </>
              )}
              {accionesExpediente.includes('EMITIR_ORDEN_COMPRA') && (
                <Button onClick={handleEmitirOrden} disabled={loading}>
                  <FileText className="h-4 w-4 mr-1" /> Emitir Orden de Compra
                </Button>
              )}
            </div>

            {/* Orden de Compra + Evidencia de Envio a Portal + Recepciones Multi-Linea */}
            {expedienteActivo.orden_compra && (
              <div className="space-y-3 border-t pt-3">
                <div className="flex flex-wrap gap-4 text-sm">
                  <span>OC: <strong>{expedienteActivo.orden_compra.folio_orden}</strong> ({expedienteActivo.orden_compra.estatus})</span>
                  <span>Total: <strong>${expedienteActivo.orden_compra.total} {expedienteActivo.orden_compra.moneda_codigo}</strong></span>
                  <span>Recibido: <strong>${expedienteActivo.orden_compra.valor_recibido}</strong></span>
                  <span>Compromiso pendiente: <strong>${expedienteActivo.orden_compra.compromiso_pendiente}</strong></span>
                </div>

                {accionesExpediente.includes('CONFIRMAR_ENVIO_PORTAL') && (
                  <div className="grid grid-cols-1 md:grid-cols-3 gap-2 p-3 bg-zinc-50 rounded-md border">
                    <Input
                      placeholder="Acuse / Referencia Portal de Proveedores"
                      value={acusePortalRef}
                      onChange={(e) => setAcusePortalRef(e.target.value)}
                    />
                    <Input
                      placeholder="Correo / buzón notificado en Portal"
                      value={destinoPortal}
                      onChange={(e) => setDestinoPortal(e.target.value)}
                    />
                    <Button onClick={handleConfirmarEnvioPortal} disabled={loading}>
                      <Send className="h-4 w-4 mr-1" /> Confirmar Envio a Portal
                    </Button>
                  </div>
                )}

                {accionesExpediente.includes('REGISTRAR_RECEPCION') && (
                  <div className="space-y-2 p-3 border rounded-md">
                    <div className="font-medium text-sm flex items-center gap-2">
                      <PackageCheck className="h-4 w-4 text-emerald-700" />
                      Registrar Recepcion Parcial / Total (Entrada a Inventario)
                    </div>
                    {expedienteActivo.orden_compra.lineas.map((ln) => (
                      <div key={ln.detalle_orden_compra_id} className="grid grid-cols-1 md:grid-cols-4 gap-2 items-center text-xs">
                        <div className="md:col-span-2">
                          <strong>{ln.codigo_producto}</strong> — {ln.nombre_producto} ({ln.unidad_medida})
                          <div className="text-zinc-500">Pendiente: {ln.cantidad_pendiente} | Recibido: {ln.cantidad_recibida}</div>
                        </div>
                        <Input
                          type="number"
                          value={cantidadesRecepcion[ln.detalle_orden_compra_id] ?? ''}
                          onChange={(e) =>
                            setCantidadesRecepcion((prev) => ({ ...prev, [ln.detalle_orden_compra_id]: e.target.value }))
                          }
                        />
                        <span className="text-zinc-500">Compromiso: ${ln.compromiso_pendiente}</span>
                      </div>
                    ))}
                    <div className="flex flex-wrap gap-2 pt-2">
                      <Input
                        className="max-w-xs"
                        placeholder="Documento / Remision del proveedor"
                        value={documentoProveedor}
                        onChange={(e) => setDocumentoProveedor(e.target.value)}
                      />
                      <Button onClick={handleRegistrarRecepcion} disabled={loading}>
                        Registrar Recepcion e Inventario
                      </Button>
                    </div>
                  </div>
                )}

                {accionesExpediente.includes('CANCELAR_SALDO_PENDIENTE_OC') && (
                  <div className="flex flex-wrap gap-2 items-center">
                    <Input
                      className="max-w-sm"
                      placeholder="Motivo para cancelar saldo pendiente"
                      value={motivoCancelacion}
                      onChange={(e) => setMotivoCancelacion(e.target.value)}
                    />
                    <Button variant="outline" onClick={handleCancelarSaldoOC} disabled={loading}>
                      <RotateCcw className="h-4 w-4 mr-1" /> Cancelar Saldo Pendiente
                    </Button>
                  </div>
                )}
              </div>
            )}

            {/* Trazabilidad SQL persistente */}
            <div className="border-t pt-3 space-y-1">
              <div className="flex items-center gap-2 text-sm font-medium">
                <History className="h-4 w-4 text-zinc-700" />
                Bitacora Persistente SQL ({expedienteActivo.eventos?.length || 0} eventos — {expedienteActivo.fuente_bitacora})
              </div>
              <div className="text-xs space-y-1">
                {(expedienteActivo.eventos || []).map((ev, idx) => (
                  <div key={ev.evento_id || idx} className="flex justify-between border-b py-1">
                    <span>
                      <strong>[{ev.etapa}]</strong> {ev.accion} — {ev.folio} (Usuario #{ev.actor_usuario_id})
                    </span>
                    <span className="text-zinc-500">{ev.timestamp_utc}</span>
                  </div>
                ))}
              </div>
            </div>
          </CardContent>
        </Card>
      )}
    </div>
  );
}
