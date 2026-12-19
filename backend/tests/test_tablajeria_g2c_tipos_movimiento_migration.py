"""Tablajeria Gate2C: inert SQL catalog migration contract (no DB access).

These tests verify scope and safeguards, not execution or E2E certification.
"""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "backend/database/migrations/20261205_001_inventarios_tablajeria_transformacion_tipos.sql"
ROLLBACK = ROOT / "backend/database/migrations/20261205_001_inventarios_tablajeria_transformacion_tipos_rollback.sql"

def load():
    return MIGRATION.read_text(encoding="utf-8"), ROLLBACK.read_text(encoding="utf-8")

def test_both_files_exist_and_are_sql_only():
    assert MIGRATION.is_file() and ROLLBACK.is_file()
    up, down = load()
    assert up.count("BEGIN TRANSACTION") == down.count("BEGIN TRANSACTION") == 1
    assert "SET XACT_ABORT ON" in up and "SET XACT_ABORT ON" in down
    assert "SET TRANSACTION ISOLATION LEVEL SERIALIZABLE" in up
    assert "SET TRANSACTION ISOLATION LEVEL SERIALIZABLE" in down
    for text in (up, down):
        assert "DB_NAME() <> N'EDARSAHUB'" in text
        assert "IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;" in text
        assert "THROW;" in text
        assert "CREATE TABLE" not in text.upper()
        assert "ALTER TABLE" not in text.upper()
        assert "TRUNCATE" not in text.upper()
        assert "UPDATE dbo.Inventario_TipoMovimiento" not in text
        assert "SQL_MIGRATION_DEVELOPMENT" in text

def test_two_codes_and_exact_nature_and_cost_flags():
    up, down = load()
    for text in (up, down):
        assert "'ENTRADA_PRODUCCION'" in text
        assert "'SALIDA_PRODUCCION'" in text
        assert "'E' AND AfectaCostoPromedio = 1" in text
        assert "'S' AND AfectaCostoPromedio = 0" in text
    assert re.search(r"ENTRADA_PRODUCCION'.*entrada de derivados.*'E', 1, 1", up)
    assert re.search(r"SALIDA_PRODUCCION'.*salida de insumo base.*'S', 0, 1", up)

def test_idempotency_and_no_hardcoded_movement_ids():
    up, _ = load()
    assert "@presentes NOT IN (0, 2)" in up
    assert "@isIdentity" in up and "COLUMNPROPERTY" in up
    assert "MAX(CONVERT(int, TipoMovimientoID))" in up
    assert "TABLOCKX, HOLDLOCK" in up
    assert "@maxId > 253" in up
    assert "TABLAJERIA_G2C_POSTCONDITION_FAILED" in up
    assert "TipoMovimientoID, Codigo, Descripcion" in up
    assert "CONVERT(tinyint, @maxId + 1)" in up

def test_rollback_only_own_types_without_live_references():
    _, down = load()
    assert "TABLAJERIA_G2C_ROLLBACK_OWNERSHIP_MISMATCH" in down
    assert "TABLAJERIA_G2C_ROLLBACK_MOVEMENTS_EXIST" in down
    assert "TABLAJERIA_G2C_ROLLBACK_SOURCE_MAPPINGS_EXIST" in down
    assert "IF @@ROWCOUNT <> 2" in down
    assert "DELETE FROM dbo.Inventario_TipoMovimiento" in down
    assert "DELETE FROM dbo.Inventario_Movimientos" not in down
    assert "DELETE FROM dbo.Inventario_Existencias" not in down

def test_worker_and_registry_ownership_reused():
    from modules.worker_ingress import semantic_capabilities as caps
    files = frozenset({
        MIGRATION.relative_to(ROOT).as_posix(),
        ROLLBACK.relative_to(ROOT).as_posix(),
    })
    assert caps._DEV_CONTEXT_PATH_OWNERSHIP["INVENTARIOS"] == files
    assert caps._dev_validate_path(next(iter(files)), context="INVENTARIOS")
