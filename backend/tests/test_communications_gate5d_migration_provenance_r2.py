from pathlib import Path

ROOT = Path(__file__).parents[1]
FORWARD = ROOT / "database/migrations/20260909_002_communications_queue_rbac.sql"
ROLLBACK = ROOT / "database/migrations/20260909_002_communications_queue_rbac_rollback.sql"


def test_forward_records_only_gate5d_created_rbac_ids():
    sql = FORWARD.read_text(encoding="utf-8")
    assert "EDARSAHUB_G5D_RBAC_PERMISSION_IDS" in sql
    assert "EDARSAHUB_G5D_RBAC_ROLE_LINK_IDS" in sql
    assert "OUTPUT inserted.permiso_id" in sql
    assert "OUTPUT inserted.rol_permiso_id" in sql
    assert "sp_addextendedproperty" in sql
    assert "UPDATE x SET" not in sql
    assert "GATE5D_EXISTING_PERMISSION_REQUIRES_MANUAL_REVIEW" in sql
    assert "OBJECT_ID('dbo.Operativo_Notificaciones_Queue','U') IS NULL" in sql


def test_rollback_removes_only_exact_recorded_rbac_ids():
    sql = ROLLBACK.read_text(encoding="utf-8")
    assert "OPENJSON(@LinkIds)" in sql
    assert "OPENJSON(@PermissionIds)" in sql
    assert "recorded.rol_permiso_id=rp.rol_permiso_id" in sql
    assert "recorded.permiso_id=p.permiso_id" in sql
    assert "recorded.nombre=p.nombre" in sql
    assert "recorded.descripcion=p.descripcion" in sql
    assert "GATE5D_ROLLBACK_PROVENANCE_REQUIRED" in sql
    assert "GATE5D_ROLLBACK_QUEUE_HAS_DATA" in sql


def test_rollback_has_valid_extended_property_update_and_no_physical_drop():
    sql = ROLLBACK.read_text(encoding="utf-8").upper()
    assert "DROP TABLE" not in sql
    assert "@LEVEL1TYPE=N'TABLE',@LEVEL1NAME=N'SISTEMA_RBAC_ROLESPERMISOS'" in sql
    assert "@LEVEL1TYPE=N'TABLE',@LEVEL1TYPE=" not in sql
    assert "KEEP THE QUEUE TABLE" in sql
