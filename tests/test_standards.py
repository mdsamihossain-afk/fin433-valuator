"""Decision-grade standards gate tests (method-first confidence)."""

from __future__ import annotations

import copy
from pathlib import Path

from fin433_valuator.engine import run_valuation
from fin433_valuator.ingest import load_upload_pack
from fin433_valuator.standards import evaluate_standards, score_method_quality
from fin433_valuator.us_workflow import build_us_fixture
from fin433_valuator.validate import validate_pack


ROOT = Path(__file__).resolve().parents[1]
SQUARE = ROOT / "fixtures" / "square"
US_AAPL = ROOT / "fixtures" / "us_aapl"
US_DEMO = ROOT / "fixtures" / "us_demo"


def test_square_decision_grade_medium_method_driven():
    pack = load_upload_pack(SQUARE)
    v = validate_pack(pack)
    assert v.ok, v.errors
    snap = run_valuation(pack, warnings=v.warnings)
    assert snap["standards"]["decision_grade"] is True
    assert snap["standards"]["confidence_label"] == "medium"
    mq = snap["standards"]["method_quality"]
    assert mq["score"] >= 55
    # Square underweights FCFF family (0.05+0.05) → not high via methods
    assert mq["family_weights"]["fcff"] < 0.15
    assert mq["eligible_for_high"] is False


def test_us_aapl_decision_grade_and_method_score():
    pack = load_upload_pack(US_AAPL)
    v = validate_pack(pack)
    assert v.ok, v.errors
    snap = run_valuation(pack, warnings=v.warnings)
    assert snap["standards"]["decision_grade"] is True
    assert snap["standards"]["confidence_label"] in {"high", "medium"}
    mq = snap["standards"]["method_quality"]
    assert mq["families_balanced"] is True
    assert mq["full_method_coverage"] is True


def test_methods_rank_aapl_at_least_square():
    """Method quality — not provenance labels — drives relative ranking."""
    square = run_valuation(load_upload_pack(SQUARE))
    aapl = run_valuation(load_upload_pack(US_AAPL))
    rank = {"high": 3, "medium": 2, "low": 1}
    assert rank[square["standards"]["confidence_label"]] <= rank[aapl["standards"]["confidence_label"]]
    assert aapl["standards"]["method_quality"]["score"] >= square["standards"]["method_quality"]["score"]


def test_provenance_labels_alone_do_not_set_high():
    """Exchange/audit-only tags must not outrank method quality."""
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
            {
                "source_type": "exchange",
                "name": "Peers",
                "detail": "peer snapshot",
                "covers": ["peers"],
            },
        ],
    }
    pack.extra_metadata = dict(pack.extra_metadata)
    pack.extra_metadata.pop("provenance_file", None)
    snap = run_valuation(pack)
    result = evaluate_standards(pack, snap)
    # Still method-capped (FCFF underweight / dispersion) — not high from provenance
    assert result.confidence_label == "medium"
    assert result.decision_grade is True
    assert result.method_quality["eligible_for_high"] is False


def test_missing_method_family_weight_penalizes_score():
    pack = load_upload_pack(US_AAPL)
    snap = run_valuation(pack)
    snap = copy.deepcopy(snap)
    snap["weights"] = {
        **snap["weights"],
        "fcff_gordon": 0.0,
        "fcff_pe": 0.0,
        "ddm_gordon": 0.4,
        "ddm_pe": 0.4,
        "relative": 0.2,
    }
    mq = score_method_quality(pack, snap)
    assert mq["family_weights"]["fcff"] == 0.0
    assert mq["eligible_for_high"] is False
    assert mq["score"] < score_method_quality(pack, run_valuation(pack))["score"]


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


def test_undeclared_sources_fail_closed():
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
    assert "source_notes_declared" in result.unresolved_blockers
    assert result.decision_grade is False
    assert result.confidence_label == "low"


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
