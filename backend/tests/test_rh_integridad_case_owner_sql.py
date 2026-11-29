"""Offline-only RH SQL trusted case owner tests; no real SQL connections."""
from uuid import UUID
import pytest
from modules.rh.integridad_case_owner_sql import SqlIntegrityCaseOwner, _CASE_ACCESS_SQL, _ACTOR_ACTIVE_SQL

CASE_ID=UUID("11111111-1111-4111-8111-111111111111")
UNIT_ID=UUID("22222222-2222-4222-8222-222222222222")

def sample():
    return {"CasePublicUUID":CASE_ID,"EmpresaID":3,"UnidadNegocioID":UNIT_ID,
            "CaseActive":True,"CaseConfidential":True,"AssignedActorID":7,
            "AssignmentActive":True,"AssignmentEndedAt":None,"ConflictChecked":True,
            "HasConflict":False,"ConflictReviewerID":8,"AccessRevoked":False}

@pytest.fixture
def mock_sql(monkeypatch):
    from core.sql_first import db
    calls=[]
    row=sample()
    def fetch(sql,params,profile="default"):
        calls.append((sql,params,profile))
        if sql==_CASE_ACCESS_SQL: return dict(row)
        if sql==_ACTOR_ACTIVE_SQL: return {"ActorActive":True}
        raise AssertionError("unrecognized query")
    monkeypatch.setattr(db,"fetch_one_dict_readonly",fetch)
    return row,calls

def test_canonical_uuid_assignment_and_active_actor(mock_sql):
    row,calls=mock_sql
    facts=SqlIntegrityCaseOwner().load_case_access_facts(CASE_ID,7)
    assert facts and facts.case_id==CASE_ID and facts.empresa_id==3
    assert facts.unidad_id==UNIT_ID and facts.assignment_active
    assert facts.conflict_checked and not facts.has_conflict and not facts.access_revoked
    assert SqlIntegrityCaseOwner().actor_is_active(7)
    assert calls[0][1]==[str(CASE_ID),7]
    assert calls[1][1]==[7]

@pytest.mark.parametrize("change",[
    {"ConflictReviewerID":7},{"ConflictReviewerID":None},
    {"ConflictChecked":False},{"HasConflict":True},{"HasConflict":None},
    {"AccessRevoked":True},{"AccessRevoked":None},{"AssignmentActive":False},
    {"AssignmentEndedAt":"2026-01-01"},{"CaseActive":False},{"CaseConfidential":False},
])
def test_safety_flags_fail_closed(mock_sql,change):
    row,_=mock_sql
    row.update(change)
    facts=SqlIntegrityCaseOwner().load_case_access_facts(CASE_ID,7)
    assert facts is not None
    from modules.rh.integridad_access_policy import CaseAction, CaseAccessContext, authorize_integrity_case
    ctx=CaseAccessContext(actor_id=7,case_id=CASE_ID,empresa_id=3,unidad_id=UNIT_ID,
        identity_verified=True,actor_active=True,case_active=facts.case_active,
        case_confidential=facts.case_confidential,empresa_scope_verified=True,
        unidad_scope_verified=True,assignment_verified=True,
        assignment_active=facts.assignment_active,conflict_check_verified=facts.conflict_checked,
        has_conflict=facts.has_conflict,access_revoked=facts.access_revoked,
        sql_permissions_verified=True,explicit_permissions=frozenset({CaseAction.VIEW.value}))
    assert not authorize_integrity_case(ctx,CaseAction.VIEW).allowed

@pytest.mark.parametrize("change",[
    {"CasePublicUUID":UUID("33333333-3333-4333-8333-333333333333")},
    {"AssignedActorID":8},{"EmpresaID":None},{"EmpresaID":"3"},
    {"UnidadNegocioID":"invalid"},
])
def test_bad_identity_scope_denied(mock_sql,change):
    row,_=mock_sql
    row.update(change)
    assert SqlIntegrityCaseOwner().load_case_access_facts(CASE_ID,7) is None

def test_invalid_inputs_never_query(mock_sql):
    _,calls=mock_sql
    obj=SqlIntegrityCaseOwner()
    assert obj.load_case_access_facts(CASE_ID,True) is None
    assert obj.load_case_access_facts(UUID(int=0),7) is None
    assert not obj.actor_is_active(False)
    assert calls==[]

def test_sql_errors_fail_closed(monkeypatch):
    from core.sql_first import db
    def broken(*args,**kwargs): raise RuntimeError("secret")
    monkeypatch.setattr(db,"fetch_one_dict_readonly",broken)
    obj=SqlIntegrityCaseOwner()
    assert obj.load_case_access_facts(CASE_ID,7) is None
    assert obj.actor_is_active(7) is False

def test_sql_parameterized_readonly_and_no_narratives():
    assert _CASE_ACCESS_SQL.count("%s")==2
    assert _ACTOR_ACTIVE_SQL.count("%s")==1
    for statement in (_CASE_ACCESS_SQL,_ACTOR_ACTIVE_SQL):
        up=statement.upper()
        assert up.lstrip().startswith("SELECT") and up.lstrip()[6].isspace()
        assert "INSERT " not in up and "UPDATE " not in up and "DELETE " not in up
        assert "EVIDENCIA" not in up and "TESTIMONIO" not in up
    assert "e.PublicUUID" in _CASE_ACCESS_SQL
    assert "RH_Integridad_CasoRevocaciones" in _CASE_ACCESS_SQL
    assert "a.UsuarioID = %s" in _CASE_ACCESS_SQL
