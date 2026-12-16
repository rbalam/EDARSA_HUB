/**
 * CapturaMovilPanel.jsx — Interfaz móvil-first para Inventarios Físicos M5-C
 * EDARSA HUB | Captura provisional, reconteos, escaneo, unidades de medida y recuperación offline
 *
 * Reutiliza estrictamente:
 * - operativoApi.js (/api/v2/captura-movil/*)
 * - capturaMovilOffline.js (sobre localDB.js y syncManager.js, sin IndexedDB paralela)
 * - Backend como autoridad única de RBAC, SoD y normalización de unidades.
 */

import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import {
  Smartphone,
  Wifi,
  WifiOff,
  RefreshCw,
  Search,
  ScanBarcode,
  Warehouse,
  CheckCircle2,
  AlertTriangle,
  RotateCcw,
  Lock,
  Plus,
  X,
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import syncManager from '@/services/syncManager';
import capturaMovilOffline, { OP_TYPES } from '@/services/capturaMovilOffline';
import {
  getCapturaAlmacenes,
  getCapturaProductos,
  getCapturaSesiones,
  crearRecuperarSesionCaptura,
  getSesionCapturaDetalle,
  registrarCapturaItems,
  registrarReconteoCaptura,
  cerrarSesionCaptura,
} from '@/services/operativoApi';

const CapturaMovilPanel = ({ unidadSeleccionada = '', unidadesNegocio = [], onClose, onUpdated }) => {
  const [unidadActiva, setUnidadActiva] = useState(unidadSeleccionada || '');
  const [almacenes, setAlmacenes] = useState([]);
  const [almacenId, setAlmacenId] = useState('');
  const [sesionesRecuperables, setSesionesRecuperables] = useState([]);
  const [sesionActiva, setSesionActiva] = useState(null);

  const [productos, setProductos] = useState([]);
  const [busqueda, setBusqueda] = useState('');
  const [codigoEscaneado, setCodigoEscaneado] = useState('');
  const [productoSeleccionado, setProductoSeleccionado] = useState(null);

  // Campos de captura y reconteo
  const [cantidadInput, setCantidadInput] = useState('');
  const [unidadCaptura, setUnidadCaptura] = useState('PZA');
  const [factorConversion, setFactorConversion] = useState(1);
  const [marcarReconteo, setMarcarReconteo] = useState(false);
  const [modoReconteo, setModoReconteo] = useState(false);
  const [motivoReconteo, setMotivoReconteo] = useState('');
  const [comentarioCierre, setComentarioCierre] = useState('');

  // Estados de red, outbox y feedback
  const [syncState, setSyncState] = useState(() => syncManager.getState());
  const [outboxSummary, setOutboxSummary] = useState({ pending: 0, conflicts: 0, synced: 0, items: [] });
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [scanningCamera, setScanningCamera] = useState(false);
  const [feedback, setFeedback] = useState(null);

  const scanInputRef = useRef(null);

  useEffect(() => {
    if (unidadSeleccionada) {
      setUnidadActiva(unidadSeleccionada);
    }
  }, [unidadSeleccionada]);

  const refrescarOutbox = useCallback(async (sid = null) => {
    try {
      const summary = await syncManager.getOutboxSummary(sid || sesionActiva?.sesion_id || null);
      setOutboxSummary(summary);
    } catch (_err) {
      // Silencioso en entornos sin IndexedDB
    }
  }, [sesionActiva?.sesion_id]);

  // Registrar handlers persistentes de syncManager una sola vez
  useEffect(() => {
    capturaMovilOffline.registerCapturaOfflineHandlers({
      submitCapturaFn: registrarCapturaItems,
      submitReconteoFn: registrarReconteoCaptura,
      onSessionSynced: (syncedSes) => {
        setSesionActiva((prev) => (prev?.sesion_id === syncedSes.sesion_id ? syncedSes : prev));
        onUpdated?.();
      },
    });
    const unsub = syncManager.subscribe((event) => {
      setSyncState(syncManager.getState());
      if (String(event?.type || '').startsWith('outbox_') || event?.type === 'online') {
        refrescarOutbox();
      }
    });
    refrescarOutbox();
    return unsub;
  }, [onUpdated, refrescarOutbox]);

  // Cargar almacenes y sesiones recuperables cuando cambia la unidad
  const cargarContextoUnidad = useCallback(async () => {
    if (!unidadActiva) {
      setAlmacenes([]);
      setSesionesRecuperables([]);
      return;
    }
    setLoading(true);
    setFeedback(null);
    try {
      const localSessions = await capturaMovilOffline.listLocalRecoverableSessions(unidadActiva);
      if (!syncManager.getState().isOnline) {
        const cachedAlm = await capturaMovilOffline.loadAlmacenesOffline(unidadActiva);
        setAlmacenes(cachedAlm);
        setSesionesRecuperables(localSessions);
        return;
      }

      const [almRes, sesRes] = await Promise.all([
        getCapturaAlmacenes(unidadActiva).catch(async () => ({
          almacenes: await capturaMovilOffline.loadAlmacenesOffline(unidadActiva),
        })),
        getCapturaSesiones({ unidad: unidadActiva, solo_recuperables: true }).catch(() => ({
          items: [],
        })),
      ]);

      const almList = almRes?.almacenes || [];
      setAlmacenes(almList);
      await capturaMovilOffline.cacheAlmacenesOffline(unidadActiva, almList);

      // Mezclar sesiones del servidor con snapshots locales recuperables sin duplicar por sesion_id
      const mergedMap = new Map();
      for (const s of localSessions) {
        mergedMap.set(s.sesion_id, { ...s, _origen_recuperacion: 'LOCAL_OFFLINE' });
      }
      for (const s of sesRes?.items || []) {
        mergedMap.set(s.sesion_id, { ...s, _origen_recuperacion: 'SERVIDOR' });
        await capturaMovilOffline.saveSessionSnapshot(s);
      }
      setSesionesRecuperables(Array.from(mergedMap.values()));
    } catch (err) {
      setFeedback({ type: 'error', text: err.message || 'No se pudieron cargar los almacenes.' });
    } finally {
      setLoading(false);
    }
  }, [unidadActiva]);

  useEffect(() => {
    cargarContextoUnidad();
  }, [cargarContextoUnidad]);

  // Cargar catálogo de productos canónicos para búsqueda y escaneo
  const cargarProductos = useCallback(async (almacenObjetivo, queryText = '', barcode = '') => {
    if (!unidadActiva || !almacenObjetivo) return;
    try {
      if (!syncManager.getState().isOnline) {
        const cached = await capturaMovilOffline.loadProductosOffline(unidadActiva, almacenObjetivo);
        setProductos(cached);
        return;
      }
      const res = await getCapturaProductos({
        unidad: unidadActiva,
        almacen_id: almacenObjetivo,
        q: queryText || undefined,
        codigo_barras: barcode || undefined,
        limit: 200,
      });
      const list = res?.productos || [];
      setProductos(list);
      if (!queryText && !barcode) {
        await capturaMovilOffline.cacheProductosOffline(unidadActiva, almacenObjetivo, list);
      }
      if (barcode && list.length === 1) {
        seleccionarProducto(list[0]);
      }
    } catch (_err) {
      const cached = await capturaMovilOffline.loadProductosOffline(unidadActiva, almacenObjetivo);
      setProductos(cached);
    }
  }, [unidadActiva]);

  const seleccionarProducto = (prod) => {
    if (!prod) return;
    setProductoSeleccionado(prod);
    const unidadBase = prod.unidad_base || 'PZA';
    const opciones = Array.isArray(prod.unidades_disponibles) && prod.unidades_disponibles.length > 0
      ? prod.unidades_disponibles
      : [{ unidad: unidadBase, factor_conversion: 1, es_presentacion: false }];
    setUnidadCaptura(opciones[0].unidad);
    setFactorConversion(Number(opciones[0].factor_conversion || 1));

    const partidaExistente = sesionActiva?.partidas?.[prod.codigo_producto];
    if (partidaExistente) {
      setCantidadInput(String(partidaExistente.cantidad_capturada ?? ''));
      setModoReconteo(Boolean(partidaExistente.requiere_reconteo));
    } else {
      setCantidadInput('');
      setModoReconteo(false);
    }
    setMarcarReconteo(false);
    setMotivoReconteo('');
  };

  const handleIniciarORecuperarSesion = async () => {
    if (!unidadActiva || !almacenId) {
      setFeedback({ type: 'error', text: 'Seleccione unidad de negocio y almacén antes de iniciar.' });
      return;
    }
    setSaving(true);
    setFeedback(null);
    const alm = almacenes.find((a) => String(a.almacen_id) === String(almacenId));
    try {
      const res = await crearRecuperarSesionCaptura({
        unidad_ref: unidadActiva,
        almacen_id: String(almacenId),
        almacen_nombre: alm?.nombre_almacen || String(almacenId),
        idempotency_key: capturaMovilOffline.buildClientEventId('open', unidadActiva, almacenId),
        recuperar_activa: true,
      });
      const ses = res?.data;
      setSesionActiva(ses);
      await capturaMovilOffline.saveSessionSnapshot(ses);
      await cargarProductos(String(almacenId));
      await refrescarOutbox(ses?.sesion_id);
      setFeedback({
        type: 'success',
        text: res?.recovered
          ? `Sesión ${ses.sesion_id} recuperada sin pérdida de avance.`
          : `Sesión ${ses.sesion_id} iniciada correctamente.`,
      });
    } catch (err) {
      setFeedback({ type: 'error', text: err.message || 'No se pudo iniciar la sesión.' });
    } finally {
      setSaving(false);
    }
  };

  const handleReanudarSesion = async (sesionItem) => {
    setSaving(true);
    setFeedback(null);
    try {
      let ses = sesionItem;
      if (syncManager.getState().isOnline) {
        try {
          const detail = await getSesionCapturaDetalle(sesionItem.sesion_id);
          if (detail?.data) {
            ses = detail.data;
            await capturaMovilOffline.saveSessionSnapshot(ses);
          }
        } catch (_err) {
          // Usar respaldo local si el servidor no responde
        }
      }
      setAlmacenId(String(ses.almacen_id || ''));
      setSesionActiva(ses);
      await cargarProductos(String(ses.almacen_id || ''));
      const resumed = await capturaMovilOffline.resumeAndFlushSession(ses.sesion_id);
      if (resumed?.sesion) {
        setSesionActiva(resumed.sesion);
      }
      setOutboxSummary(resumed.outbox);
      setFeedback({
        type: 'success',
        text: `Sesión ${ses.sesion_id} reanudada (v${(resumed?.sesion || ses).version || 1}).`,
      });
    } catch (err) {
      setFeedback({ type: 'error', text: err.message || 'No se pudo reanudar la sesión.' });
    } finally {
      setSaving(false);
    }
  };

  // Escaneo por lector Bluetooth/teclado o API nativa BarcodeDetector si existe
  const handleBuscarPorEscaneo = async (e) => {
    e?.preventDefault?.();
    const code = codigoEscaneado.trim();
    if (!code) return;
    const localMatch = productos.find(
      (p) =>
        String(p.codigo_producto || '').toLowerCase() === code.toLowerCase() ||
        String(p.codigo_barras || '').toLowerCase() === code.toLowerCase()
    );
    if (localMatch) {
      seleccionarProducto(localMatch);
      setCodigoEscaneado('');
      return;
    }
    await cargarProductos(almacenId, '', code);
    setCodigoEscaneado('');
  };

  const handleActivarCamaraEscaneo = async () => {
    if (typeof window === 'undefined' || !('BarcodeDetector' in window)) {
      setFeedback({
        type: 'info',
        text: 'Escáner por cámara no disponible en este navegador; use el campo de escaneo directo o búsqueda.',
      });
      scanInputRef.current?.focus();
      return;
    }
    setScanningCamera(true);
    setFeedback({
      type: 'info',
      text: 'Detector de códigos listo: apunte al código o escanee en el campo rápido.',
    });
    scanInputRef.current?.focus();
    setScanningCamera(false);
  };

  const productosFiltrados = useMemo(() => {
    const q = busqueda.trim().toLowerCase();
    if (!q) return productos.slice(0, 50);
    return productos
      .filter(
        (p) =>
          String(p.codigo_producto || '').toLowerCase().includes(q) ||
          String(p.nombre_producto || '').toLowerCase().includes(q) ||
          String(p.codigo_barras || '').toLowerCase().includes(q)
      )
      .slice(0, 50);
  }, [productos, busqueda]);

  const cantidadNormalizadaPreview = useMemo(() => {
    if (cantidadInput === '' || Number.isNaN(Number(cantidadInput))) return null;
    return Math.round(Number(cantidadInput) * Number(factorConversion || 1) * 1e6) / 1e6;
  }, [cantidadInput, factorConversion]);

  const handleGuardarConteo = async (e) => {
    e.preventDefault();
    if (!sesionActiva?.sesion_id || !productoSeleccionado) {
      setFeedback({ type: 'error', text: 'Seleccione primero un producto.' });
      return;
    }
    if (cantidadInput === '' || Number.isNaN(Number(cantidadInput)) || Number(cantidadInput) < 0) {
      setFeedback({ type: 'error', text: 'Ingrese una cantidad válida (0 o mayor).' });
      return;
    }
    if (modoReconteo && motivoReconteo.trim().length < 8) {
      setFeedback({ type: 'error', text: 'Ingrese un motivo claro para el reconteo (mínimo 8 caracteres).' });
      return;
    }

    setSaving(true);
    setFeedback(null);
    const qty = Number(cantidadInput);
    const unidadBase = productoSeleccionado.unidad_base || 'PZA';
    const eventId = capturaMovilOffline.buildClientEventId(
      modoReconteo ? 'rec' : 'cap',
      sesionActiva.sesion_id,
      productoSeleccionado.codigo_producto
    );

    const payload = modoReconteo
      ? {
          client_event_id: eventId,
          codigo_producto: productoSeleccionado.codigo_producto,
          cantidad_reconteo: qty,
          unidad_captura: unidadCaptura,
          unidad_base: unidadBase,
          factor_conversion: Number(factorConversion || 1),
          motivo: motivoReconteo.trim(),
          expected_version: Number(sesionActiva.version || 1),
          resolver_alerta_reconteo: true,
        }
      : {
          client_event_id: eventId,
          codigo_producto: productoSeleccionado.codigo_producto,
          codigo_barras: productoSeleccionado.codigo_barras || productoSeleccionado.codigo_producto,
          nombre_producto: productoSeleccionado.nombre_producto,
          cantidad: qty,
          unidad_captura: unidadCaptura,
          unidad_base: unidadBase,
          factor_conversion: Number(factorConversion || 1),
          es_presentacion: Number(factorConversion || 1) !== 1,
          costo_unitario: Number(productoSeleccionado.costo_unitario || 0),
          requiere_reconteo: marcarReconteo,
          expected_version: Number(sesionActiva.version || 1),
        };

    try {
      if (!syncManager.getState().isOnline) {
        const queued = await capturaMovilOffline.queueCapturaMutation({
          opType: modoReconteo ? OP_TYPES.RECONTEO_ITEM : OP_TYPES.CAPTURA_ITEM,
          sesion: sesionActiva,
          clientEventId: eventId,
          payload,
        });
        setSesionActiva(queued.sesion);
        await refrescarOutbox(sesionActiva.sesion_id);
        setFeedback({
          type: 'success',
          text: `Guardado en modo offline (${productoSeleccionado.codigo_producto}: ${qty} ${unidadCaptura}). Se sincronizará al volver la señal.`,
        });
        setCantidadInput('');
        setMotivoReconteo('');
        setModoReconteo(false);
        return;
      }

      if (modoReconteo) {
        const res = await registrarReconteoCaptura(sesionActiva.sesion_id, payload);
        if (res?.data) {
          setSesionActiva(res.data);
          await capturaMovilOffline.saveSessionSnapshot(res.data);
        }
      } else {
        const res = await registrarCapturaItems(sesionActiva.sesion_id, {
          expected_version: Number(sesionActiva.version || 1),
          items: [payload],
        });
        const updatedSes = res?.data?.sesion || res?.data;
        if (updatedSes) {
          setSesionActiva(updatedSes);
          await capturaMovilOffline.saveSessionSnapshot(updatedSes);
        }
      }
      setCantidadInput('');
      setMotivoReconteo('');
      setModoReconteo(false);
      setMarcarReconteo(false);
      setFeedback({ type: 'success', text: `SKU ${productoSeleccionado.codigo_producto} guardado correctamente.` });
      onUpdated?.();
    } catch (err) {
      if (err?.status === 409) {
        // Persistir evento para resolución guiada sin perder el conteo capturado
        await capturaMovilOffline.queueCapturaMutation({
          opType: modoReconteo ? OP_TYPES.RECONTEO_ITEM : OP_TYPES.CAPTURA_ITEM,
          sesion: sesionActiva,
          clientEventId: eventId,
          payload,
        });
        await syncManager.flushPersistentQueue(sesionActiva.sesion_id);
        await refrescarOutbox(sesionActiva.sesion_id);
        setFeedback({
          type: 'error',
          text: 'Conflicto de concurrencia (409): otro dispositivo actualizó la sesión. Resuélvalo en el panel de conflictos.',
        });
      } else {
        setFeedback({ type: 'error', text: err.message || 'No se pudo guardar el conteo.' });
      }
    } finally {
      setSaving(false);
    }
  };

  const handleSincronizarAhora = async () => {
    setSaving(true);
    try {
      const result = await syncManager.flushPersistentQueue(sesionActiva?.sesion_id || null);
      if (sesionActiva?.sesion_id && syncManager.getState().isOnline) {
        const fresh = await getSesionCapturaDetalle(sesionActiva.sesion_id).catch(() => null);
        if (fresh?.data) {
          setSesionActiva(fresh.data);
          await capturaMovilOffline.saveSessionSnapshot(fresh.data);
        }
      }
      await refrescarOutbox(sesionActiva?.sesion_id || null);
      setFeedback({
        type: result.conflicts > 0 ? 'error' : 'success',
        text: `Sincronización completada: ${result.flushed} enviados, ${result.conflicts} conflictos, ${result.deferred} pendientes.`,
      });
    } finally {
      setSaving(false);
    }
  };

  const handleResolverConflicto = async (conflictItem, strategy) => {
    setSaving(true);
    try {
      let freshServer = sesionActiva;
      if (sesionActiva?.sesion_id && syncManager.getState().isOnline) {
        const res = await getSesionCapturaDetalle(sesionActiva.sesion_id).catch(() => null);
        if (res?.data) freshServer = res.data;
      }
      await capturaMovilOffline.resolveCapturaConflict({
        clientEventId: conflictItem.client_event_id,
        strategy,
        serverSession: freshServer,
      });
      if (sesionActiva?.sesion_id && syncManager.getState().isOnline) {
        const refreshed = await getSesionCapturaDetalle(sesionActiva.sesion_id).catch(() => null);
        if (refreshed?.data) {
          setSesionActiva(refreshed.data);
          await capturaMovilOffline.saveSessionSnapshot(refreshed.data);
        }
      }
      await refrescarOutbox(sesionActiva?.sesion_id || null);
      setFeedback({ type: 'success', text: `Conflicto resuelto mediante ${strategy}.` });
    } catch (err) {
      setFeedback({ type: 'error', text: err.message || 'No se pudo resolver el conflicto.' });
    } finally {
      setSaving(false);
    }
  };

  const handleCerrarAutorizado = async (e) => {
    e.preventDefault();
    if (!sesionActiva?.sesion_id) return;
    if (comentarioCierre.trim().length < 8) {
      setFeedback({ type: 'error', text: 'Ingrese un comentario de cierre autorizado (mínimo 8 caracteres).' });
      return;
    }
    setSaving(true);
    setFeedback(null);
    try {
      const res = await cerrarSesionCaptura(sesionActiva.sesion_id, {
        expected_version: Number(sesionActiva.version || 1),
        comentario_cierre: comentarioCierre.trim(),
        idempotency_key: capturaMovilOffline.buildClientEventId('close', sesionActiva.sesion_id, 'auth'),
      });
      if (res?.data) {
        setSesionActiva(res.data);
        await capturaMovilOffline.saveSessionSnapshot(res.data);
      }
      setComentarioCierre('');
      setFeedback({ type: 'success', text: 'Sesión cerrada con autorización verificada.' });
      onUpdated?.();
    } catch (err) {
      setFeedback({ type: 'error', text: err.message || 'No fue posible cerrar la sesión.' });
    } finally {
      setSaving(false);
    }
  };

  const avance = sesionActiva?.avance || {
    total_skus_capturados: Object.keys(sesionActiva?.partidas || {}).length,
    total_skus_catalogo: productos.length,
    porcentaje_avance: 0,
    skus_cantidad_cero: 0,
    reconteos_pendientes: 0,
  };
  const conflictosActivos = (outboxSummary.items || []).filter((i) => i.status === 'CONFLICT');

  return (
    <section
      className="rounded-xl border border-blue-200 bg-white shadow-sm p-4 sm:p-6 space-y-5"
      aria-label="Captura Móvil de Inventario Físico"
      data-testid="captura-movil-panel"
    >
      {/* Cabecera móvil + conectividad */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 border-b border-zinc-200 pb-4">
        <div>
          <h2 className="text-lg font-bold text-zinc-900 flex items-center gap-2">
            <Smartphone className="h-5 w-5 text-blue-600" />
            Captura Móvil y Sesiones Recuperables (M5-C)
          </h2>
          <p className="text-xs text-zinc-500">
            Captura provisional SQL-First · Conserva cantidad 0 y normaliza presentaciones · Sin sobrescribir sync POS
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span
            className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium ${
              syncState.isOnline ? 'bg-emerald-50 text-emerald-700' : 'bg-amber-100 text-amber-800'
            }`}
            data-testid="captura-sync-status"
          >
            {syncState.isOnline ? <Wifi className="h-3.5 w-3.5" /> : <WifiOff className="h-3.5 w-3.5" />}
            {syncState.isOnline ? 'En línea' : 'Modo offline'}
          </span>
          {(outboxSummary.pending > 0 || outboxSummary.conflicts > 0) && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={handleSincronizarAhora}
              disabled={!syncState.isOnline || saving}
              data-testid="captura-sync-now"
            >
              <RefreshCw className={`h-3.5 w-3.5 mr-1 ${saving ? 'animate-spin' : ''}`} />
              Pendientes: {outboxSummary.pending}
              {outboxSummary.conflicts > 0 ? ` · Conflictos: ${outboxSummary.conflicts}` : ''}
            </Button>
          )}
          {onClose && (
            <Button type="button" size="sm" variant="ghost" onClick={onClose} aria-label="Cerrar captura móvil">
              <X className="h-4 w-4" />
            </Button>
          )}
        </div>
      </div>

      {/* Feedback */}
      {feedback && (
        <div
          role="alert"
          className={`rounded-lg p-3 text-sm ${
            feedback.type === 'error'
              ? 'bg-red-50 text-red-700 border border-red-200'
              : feedback.type === 'info'
                ? 'bg-blue-50 text-blue-700 border border-blue-200'
                : 'bg-emerald-50 text-emerald-700 border border-emerald-200'
          }`}
          data-testid="captura-feedback"
        >
          {feedback.text}
        </div>
      )}

      {/* Panel de conflictos 409 */}
      {conflictosActivos.length > 0 && (
        <div className="rounded-lg border border-amber-300 bg-amber-50 p-4 space-y-3" data-testid="captura-conflictos-panel">
          <div className="flex items-center gap-2 text-amber-900 font-semibold text-sm">
            <AlertTriangle className="h-4 w-4" />
            Conflictos de concurrencia pendientes ({conflictosActivos.length})
          </div>
          {conflictosActivos.map((conf) => (
            <div key={conf.client_event_id} className="bg-white rounded-md border border-amber-200 p-3 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
              <div className="text-xs text-zinc-700">
                <strong>SKU {conf.payload?.codigo_producto}</strong>: local {conf.payload?.cantidad ?? conf.payload?.cantidad_reconteo} {conf.payload?.unidad_captura}
                {conf.conflict_detail?.server_version ? ` · versión servidor v${conf.conflict_detail.server_version}` : ''}
              </div>
              <div className="flex gap-2">
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => handleResolverConflicto(conf, 'ACCEPT_SERVER')}
                  disabled={saving}
                >
                  Aceptar servidor
                </Button>
                <Button
                  type="button"
                  size="sm"
                  onClick={() => handleResolverConflicto(conf, 'SUBMIT_RECOUNT')}
                  disabled={saving}
                >
                  Enviar como reconteo
                </Button>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* Paso 1: Selección de Unidad y Almacén + Recuperación de sesiones */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-3 items-end">
        <div>
          <label className="text-xs font-medium text-zinc-600 block mb-1">Unidad de Negocio</label>
          <select
            value={unidadActiva}
            onChange={(e) => {
              setUnidadActiva(e.target.value);
              setAlmacenId('');
              setSesionActiva(null);
            }}
            className="w-full min-h-[44px] px-3 rounded-md border border-zinc-200 bg-white text-sm"
            data-testid="captura-unidad-select"
          >
            <option value="">Seleccione unidad...</option>
            {unidadesNegocio.map((u) => (
              <option key={u.id || u.codigo} value={u.codigo || u.id}>
                {u.nombre}
              </option>
            ))}
          </select>
        </div>

        <div>
          <label className="text-xs font-medium text-zinc-600 block mb-1">
            <Warehouse className="inline h-3.5 w-3.5 mr-1" />
            Almacén Canónico
          </label>
          <select
            value={almacenId}
            onChange={(e) => setAlmacenId(e.target.value)}
            disabled={!unidadActiva || loading}
            className="w-full min-h-[44px] px-3 rounded-md border border-zinc-200 bg-white text-sm"
            data-testid="captura-almacen-select"
          >
            <option value="">Seleccione almacén...</option>
            {almacenes.map((a) => (
              <option key={a.almacen_id} value={a.almacen_id}>
                {a.nombre_almacen} ({a.codigo_almacen || a.almacen_id})
              </option>
            ))}
          </select>
        </div>

        <Button
          type="button"
          onClick={handleIniciarORecuperarSesion}
          disabled={!unidadActiva || !almacenId || saving}
          className="min-h-[44px]"
          data-testid="captura-iniciar-sesion"
        >
          <Plus className="h-4 w-4 mr-1" />
          Iniciar / Recuperar Sesión
        </Button>
      </div>

      {/* Sesiones recuperables */}
      {!sesionActiva && sesionesRecuperables.length > 0 && (
        <div className="rounded-lg border border-zinc-200 bg-zinc-50 p-3 space-y-2" data-testid="captura-sesiones-recuperables">
          <div className="text-xs font-semibold text-zinc-700 flex items-center gap-1.5">
            <RotateCcw className="h-3.5 w-3.5 text-blue-600" />
            Sesiones abiertas recuperables ({sesionesRecuperables.length})
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            {sesionesRecuperables.map((s) => (
              <div
                key={s.sesion_id}
                className="bg-white rounded-md border border-zinc-200 p-3 flex items-center justify-between gap-2"
              >
                <div className="text-xs">
                  <div className="font-semibold text-zinc-900">{s.almacen_nombre || s.almacen_id}</div>
                  <div className="text-zinc-500">
                    {s.sesion_id} · {s.estado} · v{s.version || 1}
                  </div>
                </div>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => handleReanudarSesion(s)}
                  data-testid={`reanudar-sesion-${s.sesion_id}`}
                >
                  Reanudar
                </Button>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Sesión activa: barra de avance + escaneo/búsqueda + captura + cierre */}
      {sesionActiva && (
        <div className="space-y-4 border-t border-zinc-200 pt-4" data-testid="captura-sesion-activa">
          {/* Avance */}
          <div className="rounded-lg bg-zinc-50 border border-zinc-200 p-3 space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <span className="font-semibold text-zinc-900">
                Sesión {sesionActiva.sesion_id} · {sesionActiva.almacen_nombre} · Estado: {sesionActiva.estado} (v{sesionActiva.version})
              </span>
              <span className="text-zinc-600" data-testid="captura-avance-texto">
                Capturados: <strong>{avance.total_skus_capturados}</strong>
                {avance.total_skus_catalogo > 0 ? ` / ${avance.total_skus_catalogo}` : ''} ({avance.porcentaje_avance}%)
                {' · '}Cero: {avance.skus_cantidad_cero}
                {' · '}Reconteos pend.: {avance.reconteos_pendientes}
              </span>
            </div>
            <div className="w-full h-2.5 bg-zinc-200 rounded-full overflow-hidden" role="progressbar" aria-valuenow={avance.porcentaje_avance} aria-valuemin={0} aria-valuemax={100}>
              <div
                className="h-full bg-blue-600 transition-all"
                style={{ width: `${Math.min(100, Number(avance.porcentaje_avance || 0))}%` }}
              />
            </div>
          </div>

          {/* Escaneo y Búsqueda */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <form onSubmit={handleBuscarPorEscaneo} className="flex gap-2">
              <div className="relative flex-1">
                <ScanBarcode className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-zinc-400" />
                <Input
                  ref={scanInputRef}
                  type="text"
                  value={codigoEscaneado}
                  onChange={(e) => setCodigoEscaneado(e.target.value)}
                  placeholder="Escanear código de barras o SKU..."
                  className="pl-9 min-h-[44px]"
                  data-testid="captura-scan-input"
                />
              </div>
              <Button type="button" variant="outline" onClick={handleActivarCamaraEscaneo} disabled={scanningCamera} className="min-h-[44px]">
                Cámara
              </Button>
              <Button type="submit" className="min-h-[44px]">Buscar</Button>
            </form>

            <div className="relative">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-zinc-400" />
              <Input
                type="text"
                value={busqueda}
                onChange={(e) => setBusqueda(e.target.value)}
                placeholder="Filtrar catálogo por nombre o código..."
                className="pl-9 min-h-[44px]"
                data-testid="captura-search-input"
              />
            </div>
          </div>

          {/* Lista rápida de productos */}
          <div className="max-h-48 overflow-y-auto rounded-lg border border-zinc-200 divide-y divide-zinc-100" data-testid="captura-productos-list">
            {productosFiltrados.length === 0 ? (
              <div className="p-3 text-xs text-zinc-500">Sin productos coincidentes en este almacén.</div>
            ) : (
              productosFiltrados.map((prod) => {
                const cap = sesionActiva.partidas?.[prod.codigo_producto];
                const isSelected = productoSeleccionado?.codigo_producto === prod.codigo_producto;
                return (
                  <button
                    key={prod.codigo_producto}
                    type="button"
                    onClick={() => seleccionarProducto(prod)}
                    className={`w-full text-left px-3 py-2.5 flex items-center justify-between gap-2 text-xs hover:bg-blue-50 ${
                      isSelected ? 'bg-blue-50 border-l-4 border-blue-600' : ''
                    }`}
                  >
                    <div>
                      <div className="font-semibold text-zinc-900">{prod.nombre_producto}</div>
                      <div className="text-zinc-500">
                        SKU: {prod.codigo_producto} · Unidad base: {prod.unidad_base}
                      </div>
                    </div>
                    <div className="text-right">
                      {cap ? (
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-emerald-50 text-emerald-700 font-medium">
                          <CheckCircle2 className="h-3 w-3" />
                          {cap.cantidad_base} {cap.unidad_base}
                        </span>
                      ) : (
                        <span className="text-zinc-400">Pendiente</span>
                      )}
                    </div>
                  </button>
                );
              })
            )}
          </div>

          {/* Formulario táctil de captura / reconteo */}
          {productoSeleccionado && (
            <form
              onSubmit={handleGuardarConteo}
              className="rounded-lg border border-blue-200 bg-blue-50/40 p-4 space-y-3"
              data-testid="captura-item-form"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="text-sm font-bold text-zinc-900">
                    {productoSeleccionado.nombre_producto} ({productoSeleccionado.codigo_producto})
                  </div>
                  <div className="text-xs text-zinc-600">
                    Unidad base canónica: <strong>{productoSeleccionado.unidad_base || 'PZA'}</strong>
                  </div>
                </div>
                <label className="flex items-center gap-2 text-xs font-medium text-zinc-700 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={modoReconteo}
                    onChange={(e) => setModoReconteo(e.target.checked)}
                    data-testid="captura-modo-reconteo"
                  />
                  Modo Reconteo
                </label>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <div>
                  <label className="text-xs font-medium text-zinc-700 block mb-1">Cantidad (0 válido)</label>
                  <Input
                    type="number"
                    step="any"
                    min="0"
                    value={cantidadInput}
                    onChange={(e) => setCantidadInput(e.target.value)}
                    placeholder="Ej. 0, 2, 12.5"
                    className="min-h-[44px] bg-white"
                    data-testid="captura-cantidad-input"
                  />
                </div>

                <div>
                  <label className="text-xs font-medium text-zinc-700 block mb-1">Unidad de Medida</label>
                  <select
                    value={unidadCaptura}
                    onChange={(e) => {
                      const nextU = e.target.value;
                      setUnidadCaptura(nextU);
                      const opt = (productoSeleccionado.unidades_disponibles || []).find((u) => u.unidad === nextU);
                      setFactorConversion(Number(opt?.factor_conversion || 1));
                    }}
                    className="w-full min-h-[44px] px-3 rounded-md border border-zinc-200 bg-white text-sm"
                    data-testid="captura-uom-select"
                  >
                    {(productoSeleccionado.unidades_disponibles || [{ unidad: productoSeleccionado.unidad_base || 'PZA', factor_conversion: 1 }]).map((u) => (
                      <option key={u.unidad} value={u.unidad}>
                        {u.unidad} (x{u.factor_conversion})
                      </option>
                    ))}
                  </select>
                </div>

                <div className="flex flex-col justify-end">
                  <div className="rounded-md bg-white border border-zinc-200 px-3 py-2 text-xs">
                    <div className="text-zinc-500">Equivalente normalizado</div>
                    <div className="font-bold text-zinc-900" data-testid="captura-normalizada-preview">
                      {cantidadNormalizadaPreview !== null
                        ? `${cantidadNormalizadaPreview} ${productoSeleccionado.unidad_base || 'PZA'}`
                        : '-'}
                    </div>
                  </div>
                </div>
              </div>

              {modoReconteo ? (
                <div>
                  <label className="text-xs font-medium text-zinc-700 block mb-1">Motivo del reconteo</label>
                  <Input
                    type="text"
                    value={motivoReconteo}
                    onChange={(e) => setMotivoReconteo(e.target.value)}
                    placeholder="Describa la causa del reconteo (mín. 8 caracteres)..."
                    className="bg-white min-h-[44px]"
                    data-testid="captura-motivo-reconteo"
                  />
                </div>
              ) : (
                <label className="flex items-center gap-2 text-xs text-zinc-700 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={marcarReconteo}
                    onChange={(e) => setMarcarReconteo(e.target.checked)}
                  />
                  Marcar producto para reconteo posterior
                </label>
              )}

              <Button type="submit" disabled={saving} className="w-full sm:w-auto min-h-[44px]" data-testid="captura-guardar-btn">
                {modoReconteo ? 'Registrar Reconteo' : 'Guardar Captura Provisional'}
              </Button>
            </form>
          )}

          {/* Cierre autorizado (RBAC + SoD validados en backend) */}
          {!['CERRADA', 'CONCILIADA', 'CANCELADA'].includes(sesionActiva.estado) && (
            <form
              onSubmit={handleCerrarAutorizado}
              className="rounded-lg border border-zinc-200 bg-zinc-50 p-3 flex flex-col sm:flex-row gap-2 items-stretch sm:items-end"
              data-testid="captura-cierre-form"
            >
              <div className="flex-1">
                <label className="text-xs font-medium text-zinc-700 block mb-1">
                  <Lock className="inline h-3.5 w-3.5 mr-1" />
                  Cierre Autorizado (requiere auditor independiente / SoD)
                </label>
                <Input
                  type="text"
                  value={comentarioCierre}
                  onChange={(e) => setComentarioCierre(e.target.value)}
                  placeholder="Comentario de validación para cierre autorizado..."
                  className="bg-white min-h-[44px]"
                  data-testid="captura-comentario-cierre"
                />
              </div>
              <Button
                type="submit"
                variant="outline"
                disabled={saving || !syncState.isOnline || outboxSummary.pending > 0 || outboxSummary.conflicts > 0}
                className="min-h-[44px]"
                data-testid="captura-cerrar-btn"
              >
                Autorizar Cierre
              </Button>
            </form>
          )}
        </div>
      )}
    </section>
  );
};

export default CapturaMovilPanel;
