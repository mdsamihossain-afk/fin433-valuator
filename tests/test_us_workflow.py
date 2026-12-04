from __future__ import annotations

import json
from pathlib import Path

from openpyxl import load_workbook

from fin433_valuator.engine import run_valuation
from fin433_valuator.excel_export import export_workbook
from fin433_valuator.ingest import load_upload_pack
from fin433_valuator.us_workflow import build_us_fixture
from fin433_valuator.validate import validate_pack


def test_us_demo_fixture_and_standards(tmp_path: Path):
    fixture = tmp_path / "us_demo"
    # Keep this deterministic and network-independent.
    res = build_us_fixture("AAPL", fixture, as_of_date="2026-12-03", use_demo_on_error=True)
    assert fixture.exists()
    assert (fixture / "manifest.json").exists()
    # Live or demo are both valid for smoke; command flow should work.
    assert isinstance(res.used_live_data, bool)

    pack = load_upload_pack(fixture)
    v = validate_pack(pack)
    assert v.ok, v.errors

    snap = run_valuation(pack, warnings=v.warnings)
    assert "standards" in snap
    assert "decision_grade" in snap["standards"]
    assert "confidence_label" in snap["standards"]
    assert isinstance(snap["standards"]["checks"], list)

    out = tmp_path / "us_out.xlsx"
    export_workbook(snap, out)
    wb = load_workbook(out)
    assert wb.sheetnames == [
        "Cover_Assumptions",
        "Income_Statement",
        "Balance_Sheet",
        "Forecast_Inputs",
        "WACC",
        "DDM",
        "FCFF",
        "Relative",
        "Weights_Football",
        "Ratios",
        "Peer_Diff",
    ]
    # Ensure standards metadata survives JSON serialization path
    snap_path = tmp_path / "snap.json"
    snap_path.write_text(json.dumps(snap, indent=2), encoding="utf-8")
    loaded = json.loads(snap_path.read_text(encoding="utf-8"))
    assert loaded["standards"]["confidence_label"] in {"high", "medium", "low"}
