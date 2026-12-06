"""Decision-grade standards gate tests."""

from __future__ import annotations

import copy
from pathlib import Path

from fin433_valuator.engine import run_valuation
from fin433_valuator.ingest import load_upload_pack
from fin433_valuator.standards import evaluate_standards
from fin433_valuator.us_workflow import build_us_fixture
from fin433_valuator.validate import validate_pack


ROOT = Path(__file__).resolve().parents[1]
SQUARE = ROOT / "fixtures" / "square"
US_AAPL = ROOT / "fixtures" / "us_aapl"
US_DEMO = ROOT / "fixtures" / "us_demo"


def test_square_decision_grade_medium_not_high():
    pack = load_upload_pack(SQUARE)
    v = validate_pack(pack)
    assert v.ok, v.errors
    snap = run_valuation(pack, warnings=v.warnings)
    assert snap["standards"]["decision_grade"] is True
    assert snap["standards"]["confidence_label"] == "medium"
    assert snap["standards"]["confidence_label"] != "high"
    failed_errors = [
        c["name"]
        for c in snap["standards"]["checks"]
        if (not c["passed"] and c["severity"] == "error")
    ]
    assert failed_errors == []


def test_us_aapl_decision_grade_medium():
    pack = load_upload_pack(US_AAPL)
    v = validate_pack(pack)
    assert v.ok, v.errors
    snap = run_valuation(pack, warnings=v.warnings)
    assert snap["standards"]["decision_grade"] is True
    assert snap["standards"]["confidence_label"] == "medium"


def test_square_not_ranked_above_us_aapl():
    rank = {"high": 3, "medium": 2, "low": 1}
    square = run_valuation(load_upload_pack(SQUARE))["standards"]["confidence_label"]
    aapl = run_valuation(load_upload_pack(US_AAPL))["standards"]["confidence_label"]
    assert rank[square] <= rank[aapl]


def test_market_audit_only_cannot_earn_high():
    """Tagging only exchange + audited statements must not yield high confidence."""
    pack = load_upload_pack(SQUARE)
    pack.manifest = copy.deepcopy(pack.manifest)
    pack.manifest["standards"] = {
        "required_fields": pack.manifest["standards"]["required_fields"],
        "source_notes": [
            {
                "source_type": "exchange",
                "name": "DSE price lock",
                "detail": "market only",
                "covers": ["market"],
            },
            {
                "source_type": "company_audited_report",
                "name": "Statements",
                "detail": "income and balance only",
                "covers": ["income_statement", "balance_sheet"],
            },
        ],
    }
    pack.extra_metadata = dict(pack.extra_metadata)
    pack.extra_metadata.pop("provenance_file", None)
    snap = run_valuation(pack)
    result = evaluate_standards(pack, snap)
    assert result.confidence_label == "medium"
    assert result.decision_grade is True
    assert any("Forward/IV-driver" in n or "capped at medium" in n for n in result.notes)


def test_us_demo_remains_not_decision_grade():
    pack = load_upload_pack(US_DEMO)
    snap = run_valuation(pack)
    assert snap["standards"]["decision_grade"] is False
    assert snap["standards"]["confidence_label"] == "low"


def test_missing_required_field_fail_closed():
    pack = load_upload_pack(SQUARE)
    snap = run_valuation(pack)
    pack.market = dict(pack.market)
    pack.market["price"] = None
    result = evaluate_standards(pack, snap)
    assert result.decision_grade is False
    assert "required_fields_complete" in result.unresolved_blockers


def test_undeclared_sources_fail_closed_confidence():
    pack = load_upload_pack(SQUARE)
    pack.manifest = copy.deepcopy(pack.manifest)
    pack.manifest["standards"] = {
        "required_fields": pack.manifest["standards"]["required_fields"],
        "source_notes": [],
    }
    pack.extra_metadata = dict(pack.extra_metadata)
    pack.extra_metadata.pop("provenance_file", None)
    snap = run_valuation(pack)
    result = evaluate_standards(pack, snap)
    assert result.confidence_label == "low"
    assert result.decision_grade is False


def test_demo_build_soft_fail_stays_not_decision_grade(tmp_path: Path, monkeypatch):
    def _boom(*_a, **_k):
        raise ValueError("HTTP 401 for query1.finance.yahoo.com")

    monkeypatch.setattr("fin433_valuator.us_workflow._yahoo_chart", _boom)
    monkeypatch.setattr("fin433_valuator.us_workflow._yahoo_quote", _boom)
    monkeypatch.setattr("fin433_valuator.us_workflow._sec_cik_lookup", _boom)

    res = build_us_fixture("AAPL", tmp_path / "demo", use_demo_on_error=True)
    assert res.used_live_data is False
    pack = load_upload_pack(res.fixture_dir)
    snap = run_valuation(pack)
    assert snap["standards"]["decision_grade"] is False
    assert snap["standards"]["confidence_label"] == "low"
