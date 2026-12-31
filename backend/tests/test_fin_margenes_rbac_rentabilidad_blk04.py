import asyncio
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from modules.rentabilidad import routes


@pytest.mark.parametrize("fn", [routes.rentabilidad_resumen, routes.rentabilidad_productos])
@pytest.mark.parametrize("requested, grants, expected", [
    ("A", {"1"}, ("A",)), ("", {"1", "2"}, ("A",)),
    ("B", {"2"}, None), ("B", {"2", "3"}, ("B",)),
    ("C", {"4"}, None), ("unknown", {"1"}, None), ("", set(), None),
])
def test_server_scope(monkeypatch, fn, requested, grants, expected):
    units = [dict(server_id=s, unidad_negocio_pk=str(i))
             for i, s in enumerate("ABBC", 1)]
    monkeypatch.setattr(routes.UnidadesService, "get_all", lambda: units)

    async def resolve(user, permission, pk):
        assert permission == routes.COSTOS_MARGENES_VER
        return SimpleNamespace(access_denied=pk not in grants, unidad_pk=pk,
                               server_id=units[int(pk)-1]["server_id"],
                               active_units_on_server=1 if pk == "1" else 2)

    calls = []
    def query(sql, params):
        assert "CAST(p.ServerID AS NVARCHAR(100)) IN (%s)" in sql
        calls.append(params)
        return []

    monkeypatch.setattr(routes, "resolve_authorized_unidad_scope", resolve)
    monkeypatch.setattr(routes, "q", query)
    kw = {"limite": 10} if fn is routes.rentabilidad_productos else {}
    call = fn(server_id=requested, current_user={"UsuarioID": 1}, **kw)
    if expected is None:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(call)
        assert exc.value.status_code == 403 and not calls
    else:
        asyncio.run(call)
        assert calls == [expected]
