"""RH Gate3A POST: pruebas unitarias de permisos y alcance; no SQL real."""
import ast
import asyncio
from pathlib import Path
from typing import Optional, Dict, List, Any
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
ROOT = Path(__file__).resolve().parents[1] / "modules" / "rh"
def node(file, name, typ):
    tree = ast.parse((ROOT / file).read_text(encoding="utf-8"))
    return next(n for n in ast.walk(tree) if isinstance(n, typ) and n.name == name)
def repository():
    calls=[]
    def stub(_s, sql, args):
        calls.append((sql,args))
        return [{"CheckID": 7}]
    ns={"Optional":Optional,"Dict":Dict,"List":List,"Any":Any,"execute_hub_query_params":stub}
    exec(compile(ast.Module(body=[node("repository.py","query_registrar_asistencia",ast.FunctionDef)],type_ignores=[]),"repo","exec"),ns)
    return ns["query_registrar_asistencia"], calls
def test_scoped_insert_active_colaborador_atomic():
    query,calls=repository()
    assert query({},8,"Entrada","gps",allowed_sucursal_ids=[2,6])["check_id"]==7
    sql,params=calls[-1]
    assert "FROM RH_Colaboradores_Expediente AS c" in sql
    assert "c.Colaborador_Activo = 1" in sql
    assert "c.SucursalID IN (%s,%s)" in sql
    assert params==("Entrada","gps",8,2,6)
def test_denies_empty_invalid_scope():
    query,calls=repository()
    assert query({},8,"Salida",allowed_sucursal_ids=[])["error_code"]=="COLABORADOR_NO_AUTORIZADO"
    assert query({},8,"Salida",allowed_sucursal_ids=["bad"])["error_code"]=="COLABORADOR_NO_AUTORIZADO"
    assert calls==[]
def test_route_scope_forwarding():
    src=(ROOT/"routes.py").read_text(encoding="utf-8")
    fn=node("routes.py","rrhh_registrar_asistencia",ast.AsyncFunctionDef)
    body=ast.get_source_segment(src,fn)
    assert "await resolve_rh_allowed_sucursal_ids(current_user)" in body
    assert "allowed_sucursal_ids=allowed_sucursal_ids" in body
def test_service_rejects_empty_scope_before_sql():
    ns={"Optional":Optional,"Dict":Dict,"List":List,"Any":Any,"AsistenciaCreate":object,"HTTPException":HTTPException}
    exec(compile(ast.Module(body=[node("service.py","RHAsistenciaService",ast.ClassDef)],type_ignores=[]),"svc","exec"),ns)
    with pytest.raises(HTTPException) as err:
        asyncio.run(ns["RHAsistenciaService"]().registrar_asistencia(SimpleNamespace(colaborador_id=8,tipo_registro="Entrada",geolocalizacion=None),allowed_sucursal_ids=[]))
    assert err.value.status_code==403
