"""Golden parity: Square fixtures regenerate IV ~459.06 / WACC ~12.46%."""

from __future__ import annotations

from pathlib import Path

import pytest

from fin433_valuator.engine import run_valuation
from fin433_valuator.excel_export import export_workbook
from fin433_valuator.ingest import load_upload_pack
from fin433_valuator.validate import validate_pack


ROOT = Path(__file__).resolve().parents[1]
SQUARE = ROOT / "fixtures" / "square"


@pytest.fixture(scope="module")
def square_pack():
    return load_upload_pack(SQUARE)


def test_square_validate(square_pack):
    result = validate_pack(square_pack)
    assert result.ok, result.errors


def test_square_iv_and_wacc(square_pack):
    result = validate_pack(square_pack)
    snap = run_valuation(square_pack, warnings=result.warnings)
    assert abs(snap["outputs"]["weighted_iv"] - 459.06) < 0.05
    assert abs(snap["wacc"]["wacc"] - 0.124626) < 0.0005
    assert abs(snap["outputs"]["market_price"] - 221.70) < 0.01
    assert snap["outputs"]["recommendation"] == "BUY"

    # Component ballpark (reconciled targets)
    m = snap["methods"]
    assert abs(m["ddm_gordon"] - 172.45) < 0.5
    assert abs(m["ddm_pe"] - 532.26) < 0.5
    assert abs(m["fcff_gordon"] - 1003.08) < 1.0
    assert abs(m["fcff_pe"] - 664.24) < 1.0
    assert abs(m["relative"] - 543.76) < 0.1


def test_peer_excludes_subject(square_pack):
    result = validate_pack(square_pack)
    snap = run_valuation(square_pack, warnings=result.warnings)
    avgs = snap["peers"]["averages_excl_subject"]
    assert abs(avgs["pe"] - 20.1) < 0.05
    # Subject P/E 8.3 must not be in the mean
    assert avgs["n"] == 5


def test_excel_sheet_contract(square_pack, tmp_path):
    from openpyxl import load_workbook

    result = validate_pack(square_pack)
    snap = run_valuation(square_pack, warnings=result.warnings)
    path = export_workbook(snap, tmp_path / "out.xlsx")
    wb = load_workbook(path)
    expected = [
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
    assert wb.sheetnames == expected
    # Live formulas on key cells
    assert str(wb["WACC"]["B18"].value).startswith("=")
    assert str(wb["Weights_Football"]["B10"].value).startswith("=")
    assert str(wb["DDM"]["B28"].value).startswith("=")
    assert str(wb["FCFF"]["B36"].value).startswith("=")
    assert str(wb["Relative"]["B33"].value).startswith("=")
    # Single locked price on cover
    assert wb["Cover_Assumptions"]["B15"].value == pytest.approx(221.7)
    assert wb["Cover_Assumptions"]["B16"].value == "2025-09-06"
