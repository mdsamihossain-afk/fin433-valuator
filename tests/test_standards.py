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
US_DEMO = ROOT / "fixtures" / "us_demo"


def test_square_decision_grade_true():
    pack = load_upload_pack(SQUARE)
    v = validate_pack(pack)
    assert v.ok, v.errors
    snap = run_valuation(pack, warnings=v.warnings)
    assert snap["standards"]["decision_grade"] is True
    assert snap["standards"]["confidence_label"] == "high"
    failed = [c["name"] for c in snap["standards"]["checks"] if not c["passed"]]
    assert failed == []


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
