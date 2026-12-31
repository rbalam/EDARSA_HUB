"""Hermetic Cavas zero and missing level guard."""
from unittest.mock import Mock
import pytest
from modules.cava_socios.service import CavaSociosService

@pytest.mark.parametrize("level, expected", [(0, "No hay suficiente contenido"), (None, "Nivel actual de botella no disponible")])
def test_consumption_zero_and_missing_level_do_not_write(level, expected):
    conn=Mock()
    cur=Mock()
    conn.cursor.return_value=cur
    cur.fetchone.return_value={"EstatusBotella":"EN_CAVA","NivelActual":level}
    service=CavaSociosService()
    service._get_connection=lambda:conn
    with pytest.raises(ValueError, match=expected):
        service.registrar_consumo("bottle","unit",{"porcentaje_consumido":1},"actor")
    assert cur.execute.call_count==1
    conn.commit.assert_not_called()
    conn.rollback.assert_called_once()
    conn.close.assert_called_once()
