import React, { useState, useEffect } from 'react';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import { 
  Layers, Search, RefreshCw, Eye, CheckCircle, 
  AlertTriangle, Clock, Filter, ChevronLeft, ChevronRight
} from 'lucide-react';
import api from '@/lib/api';
import { toast } from 'sonner';


function PlantillaNueva({ done, cancel }) {
  const [empresas, setEmpresas] = useState([]);
  const [unidades, setUnidades] = useState([]);
  const [busy, setBusy] = useState(false);
  const [v, setV] = useState({empresa_id:'',unidad_negocio_pk:'',codigo_plantilla:'',nombre_plantilla:'',insumo_base_codigo:'',insumo_base_nombre:'',cantidad_base_estandar:''});
  const fresh = () => ({producto_derivado_codigo:'',producto_derivado_nombre:'',tipo_derivado:'PRINCIPAL',cantidad_esperada:'',modo_costo:'PROPORCIONAL',costo_fijo_unitario:''});
  const [rows, setRows] = useState([fresh()]);
  useEffect(() => {
    let active = true;
    Promise.all([api.get('/empresas'),api.get('/unidades-negocio')]).then(([e,u]) => {
      if (!active) return;
      const companies = e.data?.empresas || e.data;
      const units = u.data?.unidades || u.data;
      setEmpresas(Array.isArray(companies)?companies:[]);
      setUnidades(Array.isArray(units)?units:[]);
    }).catch(() => toast.error('No se pudo cargar el contexto de empresas y unidades'));
    return () => { active = false; };
  }, []);
  const update = (name,val) => setV(old => ({...old,[name]:val}));
  const updateRow = (idx,name,val) => setRows(old => old.map((x,i) => i===idx?{...x,[name]:val}:x));
  const kg = x => Math.round(Number(x)*1000);
  const base = kg(v.cantidad_base_estandar);
  const total = rows.reduce((sum,x) => sum+(Number.isFinite(kg(x.cantidad_esperada))?kg(x.cantidad_esperada):0),0);
  const balanced = Number.isFinite(base)&&base>0&&total===base;
  const input = (label,key,more={}) => <label className="block text-sm font-medium" key={key}>{label}<Input required aria-label={label} value={v[key]} onChange={e=>update(key,e.target.value)} {...more}/></label>;
  const save = async e => {
    e.preventDefault();
    if (!v.empresa_id || !balanced) { toast.error('Seleccione empresa y cuadre kilos'); return; }
    const used=new Set(),baseCode=v.insumo_base_codigo.trim().toUpperCase();
    for (const r of rows) {
      const code=r.producto_derivado_codigo.trim().toUpperCase();
      if (!code || !r.producto_derivado_nombre.trim() || !Number.isFinite(Number(r.cantidad_esperada)) || Number(r.cantidad_esperada)<=0
          || code===baseCode || used.has(code)) {toast.error('Revise códigos únicos y cantidades positivas');return;}
      used.add(code);
      if (r.modo_costo==='FIJO' && (r.costo_fijo_unitario==='' || Number(r.costo_fijo_unitario)<0 || !Number.isFinite(Number(r.costo_fijo_unitario)))) {
        toast.error('El costo fijo requiere importe unitario válido');return;
      }
      if (r.tipo_derivado==='MERMA' && r.modo_costo!=='CERO') {toast.error('Merma debe usar costo cero');return;}
    }
    setBusy(true);
    try {
      const detalles=rows.map((r,i)=>({
        producto_derivado_codigo:r.producto_derivado_codigo.trim(),
        producto_derivado_nombre:r.producto_derivado_nombre.trim(),
        cantidad_esperada:Number(r.cantidad_esperada),
        tipo_derivado:r.tipo_derivado,unidad_derivado_codigo:'KG',orden_visual:i,
        costo_fijo:r.modo_costo==='FIJO',
        costo_fijo_unitario:r.modo_costo==='FIJO'?Number(r.costo_fijo_unitario):null,
        prorratea_costo:r.modo_costo==='PROPORCIONAL',
        es_merma:r.tipo_derivado==='MERMA',es_inventariable:r.tipo_derivado!=='MERMA'
      }));
      await api.post('/tablajeria/plantillas',{...v,unidad_negocio_pk:v.unidad_negocio_pk||null,
        unidad_base_codigo:'KG',cantidad_base_estandar:Number(v.cantidad_base_estandar),regla_costeo:'PROPORCIONAL',detalles});
      toast.success('Plantilla guardada en borrador');
      done();
    } catch(error) {toast.error(error.response?.data?.detail||'Error al guardar plantilla');}
    finally {setBusy(false);}
  };
  return <Card data-testid="tablajeria-plantilla-editor"><CardHeader><CardTitle>Capturar plantilla base → derivados</CardTitle></CardHeader><CardContent>
    <form className="space-y-4" onSubmit={save}>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        <label className="text-sm font-medium">Empresa
          <select required className="w-full border rounded p-2" value={v.empresa_id} onChange={e=>update('empresa_id',e.target.value)}>
            <option value="">Seleccionar empresa</option>
            {empresas.map(e=><option key={e.EmpresaID||e.id} value={e.EmpresaID||e.id}>{e.NombreComercial||e.nombre||e.Nombre}</option>)}
          </select>
        </label>
        <label className="text-sm font-medium">Unidad de negocio
          <select className="w-full border rounded p-2" value={v.unidad_negocio_pk} onChange={e=>update('unidad_negocio_pk',e.target.value)}>
            <option value="">Seleccionar unidad</option>
            {unidades.map(u=><option key={u.unidad_negocio_pk||u.id} value={u.unidad_negocio_pk||u.id}>{u.unidad_negocio_nombre||u.nombre||u.codigo}</option>)}
          </select>
        </label>
        {input('Código de plantilla','codigo_plantilla')}
        {input('Nombre de plantilla','nombre_plantilla')}
        {input('Código de insumo base','insumo_base_codigo')}
        {input('Nombre de insumo base','insumo_base_nombre')}
        {input('Insumo base (kg)','cantidad_base_estandar',{type:'number',min:'0.001',step:'0.001'})}
      </div>
      <h3 className="font-semibold">Derivados, merma y costo</h3>
      {rows.map((r,i)=><fieldset className="border rounded p-3 space-y-2" key={i}>
        <legend className="font-medium">Derivado {i+1}</legend>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
          <label className="text-sm">Código<Input required value={r.producto_derivado_codigo} onChange={e=>updateRow(i,'producto_derivado_codigo',e.target.value)}/></label>
          <label className="text-sm">Nombre<Input required value={r.producto_derivado_nombre} onChange={e=>updateRow(i,'producto_derivado_nombre',e.target.value)}/></label>
          <label className="text-sm">Peso (kg)<Input required type="number" min="0.001" step="0.001" value={r.cantidad_esperada} onChange={e=>updateRow(i,'cantidad_esperada',e.target.value)}/></label>
          <label className="text-sm">Tipo
            <select className="w-full border rounded p-2" value={r.tipo_derivado} onChange={e=>setRows(old=>old.map((x,n)=>n===i?{...x,tipo_derivado:e.target.value,modo_costo:e.target.value==='MERMA'?'CERO':x.modo_costo}:x))}>
              <option value="PRINCIPAL">Principal</option><option value="SUBPRODUCTO">Subproducto</option><option value="MERMA">Merma</option>
            </select>
          </label>
          <label className="text-sm">Regla de costo
            <select className="w-full border rounded p-2" value={r.modo_costo} onChange={e=>updateRow(i,'modo_costo',e.target.value)}>
              <option value="PROPORCIONAL">Proporcional por kg</option><option value="FIJO">Fijo por kg, sin prorrateo</option><option value="CERO">Cero, sin prorrateo</option>
            </select>
          </label>
          {r.modo_costo==='FIJO'&&<label className="text-sm">Costo fijo unitario
            <Input type="number" required min="0" step="0.01" value={r.costo_fijo_unitario} onChange={e=>updateRow(i,'costo_fijo_unitario',e.target.value)}/>
          </label>}
        </div>
        {rows.length>1&&<Button type="button" variant="outline" onClick={()=>setRows(old=>old.filter((_,n)=>n!==i))}>Quitar derivado</Button>}
      </fieldset>)}
      <Button type="button" variant="outline" onClick={()=>setRows(old=>[...old,fresh()])}>Agregar derivado / merma</Button>
      <p role="status" className={balanced?'text-green-700':'text-amber-700'}>Balance: {Number(v.cantidad_base_estandar||0).toFixed(3)} kg de origen; {(total/1000).toFixed(3)} kg de derivados y merma; diferencia {((Number.isFinite(base)?base:0)-total)/1000} kg.</p>
      <div className="flex gap-2"><Button type="submit" disabled={busy||!balanced}>{busy?'Guardando...':'Guardar plantilla'}</Button><Button type="button" variant="outline" onClick={cancel}>Cancelar</Button></div>
    </form>
  </CardContent></Card>;
}
export default function TablajeriaPlantillasRoot() {
  const [editing,setEditing]=useState(false);
  const [version,setVersion]=useState(0);
  return <div className="space-y-3">
    <div className="flex justify-end p-2"><Button onClick={()=>setEditing(b=>!b)}>{editing?'Cerrar captura':'Nueva plantilla'}</Button></div>
    {editing&&<PlantillaNueva done={()=>{setEditing(false);setVersion(v=>v+1);}} cancel={()=>setEditing(false)}/>}
    <PlantillasPage key={version}/>
  </div>;
}
function PlantillasPage() {
  const [plantillas, setPlantillas] = useState([]);
  const [loading, setLoading] = useState(true);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(0);
  const [limit] = useState(20);
  const [searchTerm, setSearchTerm] = useState('');
  const [estatusFilter, setEstatusFilter] = useState('');
  const [selectedPlantilla, setSelectedPlantilla] = useState(null);

  const fetchPlantillas = async () => {
    setLoading(true);
    try {
      const params = new URLSearchParams({
        limit: limit.toString(),
        offset: (page * limit).toString()
      });
      if (estatusFilter) params.append('estatus', estatusFilter);
      
      const response = await api.get(`/tablajeria/plantillas?${params}`);
      setPlantillas(response.data.plantillas || []);
      setTotal(response.data.total || 0);
    } catch (err) {
      console.error('Error fetching plantillas:', err);
      toast.error('Error cargando plantillas');
    } finally {
      setLoading(false);
    }
  };

  const fetchPlantillaDetalle = async (plantillaId) => {
    try {
      const response = await api.get(`/tablajeria/plantillas/${plantillaId}`);
      setSelectedPlantilla(response.data);
    } catch (err) {
      toast.error('Error cargando detalle');
    }
  };

  const publicarPlantilla = async (plantillaId) => {
    try {
      await api.put(`/tablajeria/plantillas/${plantillaId}/publicar`);
      toast.success('Plantilla publicada');
      fetchPlantillas();
      if (selectedPlantilla?.PlantillaID === plantillaId) {
        fetchPlantillaDetalle(plantillaId);
      }
    } catch (err) {
      toast.error(err.response?.data?.detail || 'Error publicando');
    }
  };

  useEffect(() => {
    fetchPlantillas();
  }, [page, estatusFilter]);

  const getEstatusStyle = (estatus) => {
    const styles = {
      'BORRADOR': 'bg-gray-100 text-gray-700',
      'SINCRONIZADA': 'bg-blue-100 text-blue-700',
      'VALIDADA': 'bg-cyan-100 text-cyan-700',
      'PUBLICADA': 'bg-green-100 text-green-700',
      'OBSERVADA': 'bg-yellow-100 text-yellow-700',
      'INACTIVA': 'bg-red-100 text-red-700',
      'REEMPLAZADA': 'bg-purple-100 text-purple-700'
    };
    return styles[estatus] || 'bg-gray-100 text-gray-700';
  };

  const filteredPlantillas = plantillas.filter(p => 
    !searchTerm || 
    p.NombrePlantilla?.toLowerCase().includes(searchTerm.toLowerCase()) ||
    p.CodigoPlantilla?.toLowerCase().includes(searchTerm.toLowerCase())
  );

  return (
    <div className="p-6 space-y-6" data-testid="plantillas-page">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-zinc-800 flex items-center gap-2">
            <Layers className="h-7 w-7 text-blue-600" />
            Plantillas de Tablajería
          </h1>
          <p className="text-zinc-500">Gestión de plantillas de transformación</p>
        </div>
        <Button onClick={fetchPlantillas} variant="outline" size="sm">
          <RefreshCw className="h-4 w-4 mr-2" />
          Actualizar
        </Button>
      </div>

      {/* Filtros */}
      <Card>
        <CardContent className="pt-4">
          <div className="flex flex-wrap gap-4">
            <div className="flex-1 min-w-[200px]">
              <div className="relative">
                <Search className="absolute left-3 top-1/2 transform -translate-y-1/2 h-4 w-4 text-zinc-400" />
                <Input
                  placeholder="Buscar por nombre o código..."
                  value={searchTerm}
                  onChange={(e) => setSearchTerm(e.target.value)}
                  className="pl-10"
                />
              </div>
            </div>
            <select
              value={estatusFilter}
              onChange={(e) => { setEstatusFilter(e.target.value); setPage(0); }}
              className="px-3 py-2 border rounded-md text-sm"
            >
              <option value="">Todos los estatus</option>
              <option value="SINCRONIZADA">Sincronizada</option>
              <option value="PUBLICADA">Publicada</option>
              <option value="VALIDADA">Validada</option>
              <option value="BORRADOR">Borrador</option>
              <option value="OBSERVADA">Observada</option>
            </select>
          </div>
        </CardContent>
      </Card>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        {/* Lista de plantillas */}
        <div className="lg:col-span-2">
          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="text-base flex items-center justify-between">
                <span>Plantillas ({total})</span>
                <span className="text-sm font-normal text-zinc-500">
                  Página {page + 1} de {Math.ceil(total / limit) || 1}
                </span>
              </CardTitle>
            </CardHeader>
            <CardContent>
              {loading ? (
                <div className="flex items-center justify-center py-8">
                  <RefreshCw className="h-6 w-6 animate-spin text-zinc-400" />
                </div>
              ) : (
                <>
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>Código</TableHead>
                        <TableHead>Nombre</TableHead>
                        <TableHead>Insumo Base</TableHead>
                        <TableHead>Estatus</TableHead>
                        <TableHead className="text-right">Acciones</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {filteredPlantillas.map((p) => (
                        <TableRow 
                          key={p.PlantillaID}
                          className={`cursor-pointer hover:bg-zinc-50 ${
                            selectedPlantilla?.PlantillaID === p.PlantillaID ? 'bg-blue-50' : ''
                          }`}
                          onClick={() => fetchPlantillaDetalle(p.PlantillaID)}
                        >
                          <TableCell className="font-mono text-xs">{p.CodigoPlantilla}</TableCell>
                          <TableCell className="font-medium">{p.NombrePlantilla}</TableCell>
                          <TableCell className="text-sm text-zinc-500">{p.InsumoBaseNombre || '-'}</TableCell>
                          <TableCell>
                            <span className={`px-2 py-1 text-xs rounded ${getEstatusStyle(p.Estatus)}`}>
                              {p.Estatus}
                            </span>
                          </TableCell>
                          <TableCell className="text-right">
                            <Button 
                              variant="ghost" 
                              size="sm"
                              onClick={(e) => { e.stopPropagation(); fetchPlantillaDetalle(p.PlantillaID); }}
                            >
                              <Eye className="h-4 w-4" />
                            </Button>
                          </TableCell>
                        </TableRow>
                      ))}
                      {filteredPlantillas.length === 0 && (
                        <TableRow>
                          <TableCell colSpan={5} className="text-center py-8 text-zinc-500">
                            No se encontraron plantillas
                          </TableCell>
                        </TableRow>
                      )}
                    </TableBody>
                  </Table>

                  {/* Paginación */}
                  <div className="flex items-center justify-between mt-4">
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={page === 0}
                      onClick={() => setPage(p => p - 1)}
                    >
                      <ChevronLeft className="h-4 w-4 mr-1" /> Anterior
                    </Button>
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={(page + 1) * limit >= total}
                      onClick={() => setPage(p => p + 1)}
                    >
                      Siguiente <ChevronRight className="h-4 w-4 ml-1" />
                    </Button>
                  </div>
                </>
              )}
            </CardContent>
          </Card>
        </div>

        {/* Detalle de plantilla */}
        <div>
          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="text-base">Detalle de Plantilla</CardTitle>
            </CardHeader>
            <CardContent>
              {selectedPlantilla ? (
                <div className="space-y-4">
                  <div>
                    <p className="text-xs text-zinc-500">Código</p>
                    <p className="font-mono">{selectedPlantilla.CodigoPlantilla}</p>
                  </div>
                  <div>
                    <p className="text-xs text-zinc-500">Nombre</p>
                    <p className="font-medium">{selectedPlantilla.NombrePlantilla}</p>
                  </div>
                  <div>
                    <p className="text-xs text-zinc-500">Insumo Base</p>
                    <p>{selectedPlantilla.InsumoBaseNombre || '-'}</p>
                  </div>
                  <div className="grid grid-cols-2 gap-4">
                    <div>
                      <p className="text-xs text-zinc-500">Rendimiento Esperado</p>
                      <p className="font-medium">
                        {selectedPlantilla.RendimientoEsperadoPorcentaje?.toFixed(2) || '-'}%
                      </p>
                    </div>
                    <div>
                      <p className="text-xs text-zinc-500">Merma Esperada</p>
                      <p className="font-medium">
                        {selectedPlantilla.MermaEsperadaPorcentaje?.toFixed(2) || '-'}%
                      </p>
                    </div>
                  </div>
                  <div>
                    <p className="text-xs text-zinc-500">Estatus</p>
                    <span className={`px-2 py-1 text-xs rounded ${getEstatusStyle(selectedPlantilla.Estatus)}`}>
                      {selectedPlantilla.Estatus}
                    </span>
                  </div>
                  <div>
                    <p className="text-xs text-zinc-500">Origen</p>
                    <p className="text-sm">{selectedPlantilla.OrigenPlantilla}</p>
                  </div>

                  {/* Derivados */}
                  {selectedPlantilla.detalles?.length > 0 && (
                    <div>
                      <p className="text-xs text-zinc-500 mb-2">Derivados ({selectedPlantilla.detalles.length})</p>
                      <div className="space-y-2 max-h-[200px] overflow-y-auto">
                        {selectedPlantilla.detalles.map((d, idx) => (
                          <div key={idx} className="p-2 bg-zinc-50 rounded text-sm">
                            <div className="flex justify-between">
                              <span className="font-medium">{d.ProductoDerivadoNombre}</span>
                              <span className={`text-xs px-1.5 py-0.5 rounded ${
                                d.TipoDerivado === 'MERMA' ? 'bg-red-100 text-red-700' :
                                d.TipoDerivado === 'PRINCIPAL' ? 'bg-green-100 text-green-700' :
                                'bg-blue-100 text-blue-700'
                              }`}>
                                {d.TipoDerivado}
                              </span>
                            </div>
                            {d.PorcentajeRendimientoEsperado && (
                              <p className="text-xs text-zinc-500">
                                {d.PorcentajeRendimientoEsperado.toFixed(2)}%
                              </p>
                            )}
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Acciones */}
                  {['SINCRONIZADA', 'VALIDADA', 'BORRADOR'].includes(selectedPlantilla.Estatus) && (
                    <Button 
                      className="w-full"
                      onClick={() => publicarPlantilla(selectedPlantilla.PlantillaID)}
                    >
                      <CheckCircle className="h-4 w-4 mr-2" />
                      Publicar Plantilla
                    </Button>
                  )}
                </div>
              ) : (
                <div className="text-center py-8 text-zinc-400">
                  <Layers className="h-12 w-12 mx-auto mb-2 opacity-50" />
                  <p>Selecciona una plantilla para ver su detalle</p>
                </div>
              )}
            </CardContent>
          </Card>
        </div>
      </div>
    </div>
  );
}
