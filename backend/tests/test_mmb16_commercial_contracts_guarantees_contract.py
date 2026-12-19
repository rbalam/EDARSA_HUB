"""MMB16 contract tests — Commercial Contracts & Guarantees."""
from __future__ import annotations

from modules.comercial_benchmark.commercial_contracts_guarantees import (
    MANDATORY_CONTRACT_CLAUSES,
    CommercialContractDraft,
    evaluate_commercial_contract_draft,
)


def test_mmb16_requires_all_clauses_neutrality_and_legal_fiscal_signoff():
    draft = CommercialContractDraft(
        contract_id="CTR-ADAPTIVE-BOS-V1",
        clauses_present=MANDATORY_CONTRACT_CLAUSES,
    )
    res = evaluate_commercial_contract_draft(draft)
    assert res["draft_structurally_valid"] is True
    assert res["legal_and_fiscal_review_required"] is True
    assert res["ready_for_commercial_launch"] is False
    assert res["tariffs_approved"] is False
    assert res["production_touched"] is False

    bad = CommercialContractDraft(
        contract_id="CTR-BAD",
        clauses_present=MANDATORY_CONTRACT_CLAUSES[:3],
        sells_raw_client_data=True,
    )
    res_bad = evaluate_commercial_contract_draft(bad)
    assert res_bad["draft_structurally_valid"] is False
    assert "RAW_CLIENT_DATA_SALE_FORBIDDEN" in res_bad["violations"]
