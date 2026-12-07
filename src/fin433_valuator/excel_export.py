"""Export FIN433 10-sheet workbook with live formulas."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter


ORANGE = PatternFill("solid", fgColor="FCE4D6")
GREEN = PatternFill("solid", fgColor="C6EFCE")
HEADER = Font(bold=True, size=14)
BOLD = Font(bold=True)
THIN = Border(
    left=Side(style="thin"),
    right=Side(style="thin"),
    top=Side(style="thin"),
    bottom=Side(style="thin"),
)


def _autosize(ws, min_width: int = 12, max_width: int = 48) -> None:
    for col in ws.columns:
        letter = get_column_letter(col[0].column)
        length = 0
        for cell in col:
            if cell.value is not None:
                length = max(length, min(max_width, len(str(cell.value))))
        ws.column_dimensions[letter].width = max(min_width, length + 2)


def _input(cell, value) -> None:
    cell.value = value
    cell.fill = ORANGE


def _formula(cell, value) -> None:
    cell.value = value
    cell.fill = GREEN


def export_workbook(snapshot: dict[str, Any], path: Path | str) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)

    company = snapshot["company"]
    market = snapshot["market"]
    assumptions = snapshot["assumptions"]
    weights = assumptions["weights"]
    forecast = snapshot["forecast"]
    relative = snapshot["relative_inputs"]
    peers = snapshot["peers"]
    ratios = snapshot.get("ratios") or {}
    football = snapshot.get("football_ranges") or {}
    income = snapshot["statements"]["income_statement"]
    balance = snapshot["statements"]["balance_sheet"]
    name = company.get("name", "Company")
    ticker_short = company.get("ticker_short") or company.get("ticker", "")
    course = company.get("course", "FIN433")
    currency = company.get("currency", "BDT")

    wb = Workbook()

    # --- Cover_Assumptions ---
    ws = wb.active
    ws.title = "Cover_Assumptions"
    ws["A1"] = f"{course} — {name} ({ticker_short})"
    ws["A1"].font = HEADER
    ws["A2"] = "Clean valuation workbook (upload-only DSE MVP)"
    ws["A3"] = f"Course: {course} | Ticker: {ticker_short} (DSE) | Currency: {currency}"

    ws["A5"] = "SOURCES"
    ws["A5"].font = BOLD
    ws["A6"] = "Item"
    ws["B6"] = "Path"
    ws["A7"] = "Job identity"
    ws["B7"] = snapshot["meta"]["job_identity"]
    ws["A8"] = "Upload hash"
    ws["B8"] = snapshot["meta"]["upload_snapshot_hash"]
    ws["A9"] = "Schema version"
    ws["B9"] = snapshot["meta"]["schema_version"]

    ws["A13"] = "LOCKED ASSUMPTIONS (do not change without re-reconciling)"
    ws["A13"].font = BOLD
    ws["A14"] = "Parameter"
    ws["B14"] = "Value"
    ws["C14"] = "Unit / note"
    ws["D14"] = "Named ref"

    rows = [
        (15, "Market price", market["price"], f"{currency} as of {market['as_of_date']} (DSE)", "Price"),
        (16, "Price date", market["as_of_date"], "Locked valuation date", "PriceDate"),
        (17, "Shares outstanding", market["shares_outstanding"], "shares", "Shares"),
        (18, "Beta (OLS vs DSEX)", assumptions["beta"], "locked beta", "Beta"),
        (19, "Risk-free rate (rf)", assumptions["rf"], "decimal", "Rf"),
        (20, "Expected market return (Rm)", assumptions["rm"], "decimal", "Rm"),
        (21, "Tax rate (WACC)", assumptions["tax_wacc"], "WACC tax", "TaxWACC"),
        (22, "Tax rate (FCFF interest shield)", assumptions["tax_fcff"], "FCFF after-tax adj", "TaxFCFF"),
        (23, "Cost of debt (rD)", assumptions["rd"], "decimal", "Rd"),
        (24, "Gross financial debt", assumptions["gross_debt"], f"{currency} — weights only", "GrossDebt"),
        (25, "Year-0 net debt (FCFF bridge)", assumptions["net_debt_fcff"], f"{currency} EV→equity", "NetDebtFCFF"),
        (26, "Long-term growth (g)", assumptions["g"], "terminal g", "g"),
        (27, "Industry P/E (peers excl subject)", assumptions["industry_pe"], "excl subject", "IndPE"),
        (28, "Avg peer P/B (excl subject)", assumptions.get("peer_pb", peers["averages_excl_subject"]["pb"]), "", "PeerPB"),
        (29, "Avg peer ROA (excl subject)", assumptions.get("peer_roa", peers["averages_excl_subject"]["roa"]), "%", "PeerROA"),
        (30, "Avg peer ROE (excl subject)", assumptions.get("peer_roe", peers["averages_excl_subject"]["roe"]), "%", "PeerROE"),
        (31, "Avg dividend payout", assumptions["payout"], "decimal", "Payout"),
        (32, "Weight: DDM Gordon", weights["ddm_gordon"], "", "w_DDM_G"),
        (33, "Weight: DDM P/E", weights["ddm_pe"], "", "w_DDM_PE"),
        (34, "Weight: FCFF Gordon", weights["fcff_gordon"], "", "w_FCFF_G"),
        (35, "Weight: FCFF P/E", weights["fcff_pe"], "", "w_FCFF_PE"),
        (36, "Weight: Relative", weights["relative"], "", "w_Rel"),
    ]
    for r, label, val, note, named in rows:
        ws[f"A{r}"] = label
        _input(ws[f"B{r}"], val)
        ws[f"C{r}"] = note
        ws[f"D{r}"] = named

    ws["A38"] = "DERIVED (live formulas)"
    ws["A38"].font = BOLD
    ws["A39"] = "Metric"
    ws["B39"] = "Formula / value"
    ws["C39"] = "Note"
    ws["A40"] = "Cost of equity (CAPM) rE"
    _formula(ws["B40"], "=B19+B18*(B20-B19)")
    ws["C40"] = "rf + β(Rm − rf)"
    ws["A41"] = "WACC (gross-debt CAPM)"
    _formula(ws["B41"], "='WACC'!B18")
    ws["C41"] = "Linked to WACC sheet"
    ws["A42"] = "Equity market cap E"
    _formula(ws["B42"], "=B15*B17")
    ws["C42"] = "Price × Shares"

    ws["A44"] = "KEY OUTPUTS (linked)"
    ws["A44"].font = BOLD
    ws["A45"] = "Output"
    ws["B45"] = "Value"
    ws["C45"] = "Source sheet"
    outs = [
        (46, "DDM Gordon IV", "='DDM'!B28", "DDM"),
        (47, "DDM P/E IV", "='DDM'!B29", "DDM"),
        (48, "FCFF Gordon IV", "='FCFF'!B36", "FCFF"),
        (49, "FCFF P/E IV", "='FCFF'!B37", "FCFF"),
        (50, "Relative IV", "='Relative'!B33", "Relative"),
        (51, "Weighted intrinsic value", "='Weights_Football'!B10", "Weights_Football"),
        (52, "Market price", "=B15", "Cover_Assumptions"),
        (53, "Upside", "='Weights_Football'!B12", "Weights_Football"),
        (54, "Recommendation", "='Weights_Football'!B13", "Weights_Football"),
    ]
    for r, label, formula, src in outs:
        ws[f"A{r}"] = label
        _formula(ws[f"B{r}"], formula)
        ws[f"C{r}"] = src

    ws["A56"] = "SHEET GUIDE"
    ws["A56"].font = BOLD
    for i, line in enumerate(
        [
            "Cover_Assumptions — locked parameters, sources, headline outputs",
            "Income_Statement — historical statements from upload",
            "Balance_Sheet — historical statements from upload",
            "Forecast_Inputs — pro forma drivers feeding DDM & FCFF",
            "WACC — CAPM cost of equity and gross-debt WACC (live)",
            "DDM — Gordon + industry-P/E dividend discount (live)",
            "FCFF — free-cash-flow valuation Gordon + P/E terminal (live)",
            "Relative — peer multiples excl subject; PE × TTM EPS (live)",
            "Weights_Football — method weights SoT + football ranges",
            "Ratios — liquidity, margins, returns, leverage",
            "Peer_Diff — subject vs top peers; relative BUY/HOLD/SELL positioning",
        ],
        start=57,
    ):
        ws[f"A{i}"] = line
    ws["A69"] = (
        "INSTRUCTION: Orange cells = locked inputs. Green cells = live outputs. "
        "Single locked price/date; one WACC; weights SoT on Weights_Football; peer P/E excl subject."
    )
    _autosize(ws)

    # --- Income_Statement ---
    ws = wb.create_sheet("Income_Statement")
    ws["A1"] = f"{name} — Consolidated Income Statement ({currency})"
    ws["A1"].font = HEADER
    for r_idx, row in enumerate(income, start=2):
        for c_idx, val in enumerate(row, start=1):
            cell = ws.cell(r_idx, c_idx, val)
            if r_idx == 2:
                cell.font = BOLD
            else:
                cell.fill = ORANGE
    ws.cell(len(income) + 3, 1, "Source: user upload (upload-only MVP).")
    _autosize(ws)

    # --- Balance_Sheet ---
    ws = wb.create_sheet("Balance_Sheet")
    ws["A1"] = f"{name} — Consolidated Balance Sheet ({currency})"
    ws["A1"].font = HEADER
    for r_idx, row in enumerate(balance, start=2):
        for c_idx, val in enumerate(row, start=1):
            cell = ws.cell(r_idx, c_idx, val)
            if r_idx == 2:
                cell.font = BOLD
            elif val is not None:
                cell.fill = ORANGE
    _autosize(ws)

    # --- Forecast_Inputs ---
    ws = wb.create_sheet("Forecast_Inputs")
    ws["A1"] = "Pro Forma Drivers for DDM & FCFF"
    ws["A1"].font = HEADER
    ws["A2"] = "Orange = inputs from upload; green = computed."
    ws["A4"] = "DDM / Income bridge"
    ws["A4"].font = BOLD
    ws["A5"] = "Item"
    ddm_years = forecast["ddm_years"]
    for i, y in enumerate(ddm_years):
        ws.cell(5, 2 + i, y)
    ws["A6"] = "Profit After Tax (DDM path)"
    ws["A7"] = "Dividends"
    ws["A8"] = "EPS"
    ws["A9"] = "DPS"
    for i, (pat, div) in enumerate(zip(forecast["ddm_pat"], forecast["ddm_dividends"])):
        col = 2 + i
        letter = get_column_letter(col)
        _input(ws.cell(6, col), pat)
        _input(ws.cell(7, col), div)
        _formula(ws.cell(8, col), f"={letter}6/Cover_Assumptions!$B$17")
        _formula(ws.cell(9, col), f"={letter}7/Cover_Assumptions!$B$17")

    ws["A11"] = "FCFF bridge inputs"
    ws["A11"].font = BOLD
    ws["A12"] = "Item"
    fcff_years = forecast["fcff_years"]
    for i, y in enumerate(fcff_years):
        ws.cell(12, 2 + i, y)

    fcff_rows = [
        (13, "Profit after tax", "fcff_pat"),
        (14, "Depreciation", "depreciation"),
        (15, "Current Assets", "current_assets"),
        (16, "Current liabilities", "current_liabilities"),
        (17, "Employee Benefit Obligations", "employee_benefit_obligations"),
        (18, "Fixed assets at cost", "fixed_assets_at_cost"),
        (19, "Finance cost", "finance_cost"),
        (20, "Other income", "other_income"),
    ]
    for r, label, key in fcff_rows:
        ws[f"A{r}"] = label
        for i, val in enumerate(forecast[key]):
            _input(ws.cell(r, 2 + i), val)

    ws["A22"] = "Computed FCFF components (live)"
    ws["A22"].font = BOLD
    ws["A23"] = "Item"
    for i, y in enumerate(fcff_years):
        ws.cell(23, 2 + i, y)
    ws["A24"] = "Δ Current Assets signed (−ΔCA)"
    ws["A25"] = "Total Current Liab (CL+EBO)"
    ws["A26"] = "Δ Total Current Liab"
    ws["A27"] = "Δ Fixed assets signed (−ΔFA)"
    ws["A28"] = "After-tax finance cost"
    ws["A29"] = "After-tax other income"
    ws["A30"] = "Free Cash Flow"

    _input(ws["B24"], 0)
    _formula(ws["B25"], "=B16+B17")
    _input(ws["B26"], 0)
    _input(ws["B27"], 0)
    _formula(ws["B28"], "=B19*(1-Cover_Assumptions!$B$22)")
    _formula(ws["B29"], "=B20*(1-Cover_Assumptions!$B$22)")

    for i in range(1, len(fcff_years)):
        col = 2 + i
        prev = get_column_letter(col - 1)
        cur = get_column_letter(col)
        _formula(ws.cell(24, col), f"=-({cur}15-{prev}15)")
        _formula(ws.cell(25, col), f"={cur}16+{cur}17")
        _formula(ws.cell(26, col), f"={cur}25-{prev}25")
        _formula(ws.cell(27, col), f"=-({cur}18-{prev}18)")
        _formula(ws.cell(28, col), f"={cur}19*(1-Cover_Assumptions!$B$22)")
        _formula(ws.cell(29, col), f"={cur}20*(1-Cover_Assumptions!$B$22)")
        _formula(
            ws.cell(30, col),
            f"={cur}13+{cur}14-{cur}24+{cur}26-{cur}27+{cur}28-{cur}29",
        )
    ws["A32"] = "Note: FCFF signing matches FIN433 Square reconciled model construction."
    _autosize(ws)

    # --- WACC ---
    ws = wb.create_sheet("WACC")
    ws["A1"] = f"WACC — {name} (gross-debt CAPM)"
    ws["A1"].font = HEADER
    ws["A2"] = "All key inputs linked to Cover_Assumptions"
    ws["A4"] = "Capital structure inputs"
    ws["A4"].font = BOLD
    links = [
        (5, "Shares outstanding", "=Cover_Assumptions!B17"),
        (6, "Share price", "=Cover_Assumptions!B15"),
        (7, "Equity value E", "=B6*B5"),
        (8, "Gross financial debt D", "=Cover_Assumptions!B24"),
        (9, "Tax rate Tc", "=Cover_Assumptions!B21"),
        (10, "Cost of debt rD", "=Cover_Assumptions!B23"),
        (11, "Expected Rm", "=Cover_Assumptions!B20"),
        (12, "Risk-free rf", "=Cover_Assumptions!B19"),
        (13, "Equity beta β", "=Cover_Assumptions!B18"),
    ]
    for r, label, formula in links:
        ws[f"A{r}"] = label
        _formula(ws[f"B{r}"], formula)
    ws["A15"] = "CAPM cost of equity"
    ws["A15"].font = BOLD
    ws["A16"] = "rE = rf + β(Rm − rf)"
    _formula(ws["B16"], "=B12+B13*(B11-B12)")
    ws["A17"] = "Weights"
    ws["A18"] = "WACC (classic CAPM, gross debt)"
    _formula(ws["B18"], "=B16*B7/(B7+B8)+B10*B8/(B7+B8)*(1-B9)")
    ws["C18"] = "USED IN FCFF"
    ws["A19"] = "E / (E+D)"
    _formula(ws["B19"], "=B7/(B7+B8)")
    ws["A20"] = "D / (E+D)"
    _formula(ws["B20"], "=B8/(B7+B8)")
    ws["A26"] = "NOTES"
    ws["A26"].font = BOLD
    ws["A27"] = "1. Capital-structure weights use GROSS financial debt (not net debt)."
    ws["A28"] = "2. One WACC object feeds FCFF — never substitute a P/E multiple for WACC."
    ws["A29"] = "3. Consistency guard: discount rate ≠ relative multiple."
    _autosize(ws)

    # --- DDM ---
    ws = wb.create_sheet("DDM")
    ws["A1"] = "Dividend Discount Model (DDM)"
    ws["A1"].font = HEADER
    ws["A2"] = "Gordon growth terminal + Industry P/E terminal; required return from locked CAPM"
    ws["A4"] = "Inputs"
    ws["A4"].font = BOLD
    for r, label, formula in [
        (5, "Shares", "=Cover_Assumptions!B17"),
        (6, "Required return rE", "='WACC'!B16"),
        (7, "Long-term g", "=Cover_Assumptions!B26"),
        (8, "Industry P/E", "=Cover_Assumptions!B27"),
        (9, "Market price", "=Cover_Assumptions!B15"),
    ]:
        ws[f"A{r}"] = label
        _formula(ws[f"B{r}"], formula)

    ws["A11"] = "Forecast DPS / EPS (from Forecast_Inputs)"
    ws["A11"].font = BOLD
    ws["A12"] = "Year"
    ws["A13"] = "DPS"
    ws["A14"] = "EPS"
    ws["A15"] = "t (discount year)"
    for i, y in enumerate(ddm_years):
        col = 2 + i
        letter = get_column_letter(col)
        src = get_column_letter(col)  # Forecast cols B..F
        ws.cell(12, col, y)
        _formula(ws.cell(13, col), f"=Forecast_Inputs!{letter}9")
        _formula(ws.cell(14, col), f"=Forecast_Inputs!{letter}8")
        ws.cell(15, col, i + 1)

    ws["A17"] = "Terminal values at t=5"
    ws["A17"].font = BOLD
    ws["A18"] = "TV Gordon = DPS5(1+g)/(r−g)"
    _formula(ws["B18"], "=F13*(1+B7)/(B6-B7)")
    ws["A19"] = "TV P/E = EPS5 × Industry PE"
    _formula(ws["B19"], "=F14*B8")

    ws["A21"] = "Gordon path — cash flows & PV"
    ws["A21"].font = BOLD
    ws["A22"] = "CF"
    ws["A23"] = "PV"
    for i in range(5):
        col = 2 + i
        letter = get_column_letter(col)
        tcell = f"{letter}15"
        if i < 4:
            _formula(ws.cell(22, col), f"={letter}13")
        else:
            _formula(ws.cell(22, col), f"={letter}13+$B$18")
        _formula(ws.cell(23, col), f"={letter}22/(1+$B$6)^{tcell}")

    ws["A25"] = "P/E path — cash flows & PV"
    ws["A25"].font = BOLD
    ws["A26"] = "CF"
    ws["A27"] = "PV"
    for i in range(5):
        col = 2 + i
        letter = get_column_letter(col)
        tcell = f"{letter}15"
        if i < 4:
            _formula(ws.cell(26, col), f"={letter}13")
        else:
            _formula(ws.cell(26, col), f"={letter}13+$B$19")
        _formula(ws.cell(27, col), f"={letter}26/(1+$B$6)^{tcell}")

    ws["A28"] = "Intrinsic Value — Gordon"
    _formula(ws["B28"], "=SUM(B23:F23)")
    ws["A29"] = "Intrinsic Value — P/E"
    _formula(ws["B29"], "=SUM(B27:F27)")
    ws["A31"] = "vs Market"
    ws["A31"].font = BOLD
    ws["A32"] = "Gordon vs price"
    _formula(ws["B32"], "=B28/B9-1")
    ws["A33"] = "P/E vs price"
    _formula(ws["B33"], "=B29/B9-1")
    _autosize(ws)

    # --- FCFF ---
    ws = wb.create_sheet("FCFF")
    ws["A1"] = "FCFF Valuation"
    ws["A1"].font = HEADER
    ws["A2"] = "Discount at reconciled WACC; Gordon and Industry P/E terminals"
    ws["A4"] = "Inputs"
    ws["A4"].font = BOLD
    for r, label, formula in [
        (5, "WACC", "='WACC'!B18"),
        (6, "Long-term g", "=Cover_Assumptions!B26"),
        (7, "Industry P/E", "=Cover_Assumptions!B27"),
        (8, "Shares", "=Cover_Assumptions!B17"),
        (9, "Debt (EV→Equity bridge)", "=Cover_Assumptions!B25"),
        (10, "Market price", "=Cover_Assumptions!B15"),
    ]:
        ws[f"A{r}"] = label
        _formula(ws[f"B{r}"], formula)

    ws["A12"] = "Projected FCFF"
    ws["A12"].font = BOLD
    ws["A13"] = "Year"
    ws["A14"] = "t"
    ws["A15"] = "FCFF"
    ws["A16"] = "PV(FCFF)"
    # Forecast FCFF lives in C30:G30 (skip base year B)
    for i, y in enumerate(ddm_years):
        col = 2 + i
        letter = get_column_letter(col)
        src = get_column_letter(3 + i)  # C..G on Forecast_Inputs
        ws.cell(13, col, y)
        ws.cell(14, col, i + 1)
        _formula(ws.cell(15, col), f"=Forecast_Inputs!{src}30")
        _formula(ws.cell(16, col), f"={letter}15/(1+$B$5)^{letter}14")

    ws["A18"] = "Terminal — Gordon"
    ws["A18"].font = BOLD
    ws["A19"] = "TV Gordon"
    _formula(ws["B19"], "=F15*(1+B6)/(B5-B6)")
    ws["A20"] = "PV of TV"
    _formula(ws["B20"], "=B19/(1+B5)^5")
    ws["A21"] = "Enterprise Value"
    _formula(ws["B21"], "=SUM(B16:F16)+B20")
    ws["A22"] = "Equity Value"
    _formula(ws["B22"], "=B21-B9")

    ws["A24"] = "Terminal — Industry P/E"
    ws["A24"].font = BOLD
    ws["A25"] = "2029 Net Income"
    _formula(ws["B25"], "=Forecast_Inputs!G13")
    ws["A26"] = "TV P/E = NI × PE"
    _formula(ws["B26"], "=B25*B7")
    ws["A27"] = "PV of TV"
    _formula(ws["B27"], "=B26/(1+B5)^5")
    ws["A28"] = "Enterprise Value"
    _formula(ws["B28"], "=SUM(B16:F16)+B27")
    ws["A29"] = "Equity Value"
    _formula(ws["B29"], "=B28-B9")

    ws["A31"] = "INTRINSIC VALUES"
    ws["A31"].font = BOLD
    ws["A36"] = "FCFF Gordon IV / share"
    _formula(ws["B36"], "=B22/B8")
    ws["A37"] = "FCFF P/E IV / share"
    _formula(ws["B37"], "=B29/B8")
    ws["A39"] = "vs Market"
    ws["A40"] = "Gordon upside"
    _formula(ws["B40"], "=B36/B10-1")
    _autosize(ws)

    # --- Relative ---
    ws = wb.create_sheet("Relative")
    ws["A1"] = "Relative Valuation"
    ws["A1"].font = HEADER
    ws["A2"] = "Peer averages EXCLUDE subject; Relative IV = Industry PE × TTM EPS"
    ws["A4"] = "EPS build-up"
    ws["A4"].font = BOLD
    _input_rows = [
        (5, "Q1 EPS", relative["q1_eps"]),
        (6, "Q2 EPS", relative["q2_eps"]),
        (7, "Q3 EPS", relative["q3_eps"]),
        (8, "Annual FY EPS", relative["fy_eps"]),
    ]
    for r, label, val in _input_rows:
        ws[f"A{r}"] = label
        _input(ws[f"B{r}"], val)
    ws["A9"] = "Q4 EPS (Annual/4)"
    _formula(ws["B9"], "=B8/4")
    ws["A10"] = "TTM EPS"
    _formula(ws["B10"], "=B5+B6+B7+B9")

    ws["A12"] = "Market"
    ws["A12"].font = BOLD
    ws["A13"] = "Price"
    _formula(ws["B13"], "=Cover_Assumptions!B15")
    ws["A14"] = "Trailing P/E (price / FY EPS)"
    _formula(ws["B14"], "=B13/B8")
    ws["A15"] = "TTM P/E"
    _formula(ws["B15"], "=B13/B10")

    ws["A17"] = "Peer set"
    ws["A17"].font = BOLD
    headers = ["Company", "P/E", "P/B", "ROA %", "ROE %", "In peer avg?"]
    for c, h in enumerate(headers, start=1):
        ws.cell(18, c, h).font = BOLD

    subject = str(peers.get("subject_ticker", "")).upper()
    peer_rows = peers.get("rows") or []
    start_r = 19
    first_peer_r = None
    last_peer_r = None
    for i, p in enumerate(peer_rows):
        r = start_r + i
        tick = str(p.get("name") or p.get("ticker") or "")
        is_subj = bool(p.get("is_subject")) or str(p.get("ticker", "")).upper() == subject
        ws.cell(r, 1, tick)
        _input(ws.cell(r, 2), p.get("pe"))
        _input(ws.cell(r, 3), p.get("pb"))
        _input(ws.cell(r, 4), p.get("roa"))
        _input(ws.cell(r, 5), p.get("roe"))
        ws.cell(r, 6, "NO — subject" if is_subj else "YES")
        if not is_subj:
            if first_peer_r is None:
                first_peer_r = r
            last_peer_r = r

    avg_row = start_r + len(peer_rows) + 1
    ws[f"A{avg_row}"] = "Industry averages (excl subject)"
    ws[f"A{avg_row}"].font = BOLD
    ws[f"A{avg_row + 1}"] = "Industry P/E"
    _formula(ws[f"B{avg_row + 1}"], "=Cover_Assumptions!B27")
    if first_peer_r and last_peer_r:
        _formula(ws[f"C{avg_row + 1}"], f"=AVERAGE(B{first_peer_r}:B{last_peer_r})")
        ws[f"D{avg_row + 1}"] = "live avg of peers (excl subject)"
    ws[f"A{avg_row + 2}"] = "Avg P/B"
    _formula(ws[f"B{avg_row + 2}"], "=Cover_Assumptions!B28")
    ws[f"A{avg_row + 3}"] = "Avg ROA %"
    _formula(ws[f"B{avg_row + 3}"], "=Cover_Assumptions!B29")
    ws[f"A{avg_row + 4}"] = "Avg ROE %"
    _formula(ws[f"B{avg_row + 4}"], "=Cover_Assumptions!B30")

    # Keep Relative IV at fixed B33 for Weights_Football links (Square contract)
    # If peer block is longer, still write IV block at rows 32-34.
    ws["A32"] = "RELATIVE INTRINSIC VALUE"
    ws["A32"].font = BOLD
    ws["A33"] = "Relative IV = Industry PE × TTM EPS"
    _formula(ws["B33"], f"=B{avg_row + 1}*B10")
    ws["A34"] = "Upside vs market"
    _formula(ws["B34"], "=B33/B13-1")
    ws["A40"] = "Note: peer averages EXCLUDE the subject ticker (consistency guard)."
    _autosize(ws)

    # --- Weights_Football ---
    ws = wb.create_sheet("Weights_Football")
    ws["A1"] = "Weighted Intrinsic Value & Football Field"
    ws["A1"].font = HEADER
    ws["A2"] = "Weights are source of truth for method blend"
    ws["A4"] = "MODEL"
    ws["B4"] = "WEIGHT"
    ws["C4"] = "INTRINSIC VALUE"
    ws["D4"] = "WEIGHTED VALUE"
    for c in range(1, 5):
        ws.cell(4, c).font = BOLD

    models = [
        (5, "DDM (Gordon)", "=Cover_Assumptions!B32", "='DDM'!B28"),
        (6, "DDM (P/E)", "=Cover_Assumptions!B33", "='DDM'!B29"),
        (7, "FCFF (Gordon)", "=Cover_Assumptions!B34", "='FCFF'!B36"),
        (8, "FCFF (P/E)", "=Cover_Assumptions!B35", "='FCFF'!B37"),
        (9, "Relative", "=Cover_Assumptions!B36", "='Relative'!B33"),
    ]
    for r, label, w_f, iv_f in models:
        ws[f"A{r}"] = label
        _formula(ws[f"B{r}"], w_f)
        _formula(ws[f"C{r}"], iv_f)
        _formula(ws[f"D{r}"], f"=B{r}*C{r}")

    ws["A10"] = "WEIGHTED INTRINSIC VALUE"
    ws["A10"].font = BOLD
    _formula(ws["B10"], "=SUM(D5:D9)")
    ws["A11"] = "Market price"
    _formula(ws["B11"], "=Cover_Assumptions!B15")
    ws["A12"] = "Upside"
    _formula(ws["B12"], "=B10/B11-1")
    ws["A13"] = "Recommendation"
    _formula(ws["B13"], '=IF(B12>0.15,"BUY",IF(B12>-0.15,"HOLD","SELL"))')
    ws["A14"] = "Weight check (must = 100%)"
    _formula(ws["B14"], "=SUM(B5:B9)")

    ws["A26"] = "FOOTBALL FIELD RANGES"
    ws["A26"].font = BOLD
    ws["A27"] = "Model"
    ws["B27"] = "Low"
    ws["C27"] = "High"
    ws["D27"] = "Mid (base IV)"
    ws["E27"] = "Width"

    def _range(key: str, default_low: float, default_high: float) -> tuple[float, float]:
        block = football.get(key) or {}
        return float(block.get("low", default_low)), float(block.get("high", default_high))

    ranges = [
        (28, "DDM Gordon", "ddm_gordon", "='DDM'!B28", 125.08, 248.13),
        (29, "DDM P/E", "ddm_pe", "='DDM'!B29", 453.56, 632.47),
        (30, "FCFF Gordon", "fcff_gordon", "='FCFF'!B36", 831.37, 1274.17),
        (31, "FCFF P/E", "fcff_pe", "='FCFF'!B37", 629.8, 700.48),
        (32, "Relative", "relative", "='Relative'!B33", 440.69, 657.65),
    ]
    for r, label, key, mid_f, dlow, dhigh in ranges:
        low, high = _range(key, dlow, dhigh)
        ws[f"A{r}"] = label
        _input(ws[f"B{r}"], low)
        _input(ws[f"C{r}"], high)
        _formula(ws[f"D{r}"], mid_f)
        _formula(ws[f"E{r}"], f"=C{r}-B{r}")

    ws["A33"] = "52-week H/L"
    _input(ws["B33"], market.get("week52_low") or "")
    _input(ws["C33"], market.get("week52_high") or "")
    _formula(ws["D33"], "=Cover_Assumptions!B15")
    _formula(ws["E33"], "=C33-B33")

    ws["A35"] = "Headline"
    ws["A35"].font = BOLD
    ws["A36"] = "Weighted IV"
    _formula(ws["B36"], "=B10")
    ws["A37"] = "Market"
    _formula(ws["B37"], "=B11")
    ws["A38"] = "Implied upside"
    _formula(ws["B38"], "=B12")
    _autosize(ws)

    # --- Ratios ---
    ws = wb.create_sheet("Ratios")
    ws["A1"] = f"Financial Ratios — {name}"
    ws["A1"].font = HEADER
    ws["A2"] = "Historical actuals from upload (+ peer anchors from Cover)"

    def _write_series(start_row: int, title: str, series: dict[str, Any] | None) -> int:
        ws[f"A{start_row}"] = title
        ws[f"A{start_row}"].font = BOLD
        if not series:
            ws[f"A{start_row + 1}"] = "(no ratios upload — optional)"
            return start_row + 3
        years = series.get("years") or []
        values = series.get("values") or []
        ws[f"A{start_row + 1}"] = "Year"
        for i, y in enumerate(years):
            ws.cell(start_row + 1, 2 + i, y)
        ws[f"A{start_row + 2}"] = "Value"
        for i, v in enumerate(values):
            _input(ws.cell(start_row + 2, 2 + i), v)
        return start_row + 4

    r = 4
    r = _write_series(r, "Current Ratio", ratios.get("current_ratio"))
    r = _write_series(r, "Gross Profit Margin", ratios.get("gpm"))
    r = _write_series(r, "Net Profit Margin", ratios.get("npm"))
    r = _write_series(r, "ROE", ratios.get("roe"))
    r = _write_series(r, "EPS", ratios.get("eps"))

    ws[f"A{r}"] = "Peer comparison (excl subject averages from Cover)"
    ws[f"A{r}"].font = BOLD
    ws[f"A{r + 1}"] = "Metric"
    ws[f"B{r + 1}"] = "Subject"
    ws[f"C{r + 1}"] = "Peer avg (excl subject)"
    ws[f"A{r + 2}"] = "P/E"
    _input(ws[f"B{r + 2}"], ratios.get("subject_pe", ""))
    _formula(ws[f"C{r + 2}"], "=Cover_Assumptions!B27")
    ws[f"A{r + 3}"] = "P/B"
    _input(ws[f"B{r + 3}"], ratios.get("subject_pb", ""))
    _formula(ws[f"C{r + 3}"], "=Cover_Assumptions!B28")
    ws[f"A{r + 4}"] = "ROE %"
    _input(ws[f"B{r + 4}"], ratios.get("subject_roe_pct", ""))
    _formula(ws[f"C{r + 4}"], "=Cover_Assumptions!B30")
    ws[f"A{r + 5}"] = "ROA %"
    _input(ws[f"B{r + 5}"], ratios.get("subject_roa_pct", ""))
    _formula(ws[f"C{r + 5}"], "=Cover_Assumptions!B29")
    _autosize(ws)

    # --- Peer_Diff ---
    ws = wb.create_sheet("Peer_Diff")
    pdiff = snapshot.get("peer_decision_diff") or {}
    ws["A1"] = f"Peer Decision Difference — {name}"
    ws["A1"].font = HEADER
    ws["A2"] = (
        "Relative BUY/HOLD/SELL vs top peers on free/public metrics "
        "(not absolute IV recommendation; does not affect decision_grade)."
    )
    ws["A4"] = "Subject ticker"
    _input(ws["B4"], pdiff.get("subject_ticker") or peers.get("subject_ticker"))
    ws["A5"] = "Source"
    _input(ws["B5"], pdiff.get("source") or "upload_peers")
    ws["A6"] = "Composite standing (0–1)"
    _input(ws["B6"], pdiff.get("composite_standing_0_to_1"))
    ws["A7"] = "Relative positioning"
    _input(ws["B7"], pdiff.get("relative_positioning"))
    ws["C7"] = pdiff.get("relative_positioning_note") or ""

    ws["A9"] = "Metric"
    ws["B9"] = "Subject"
    ws["C9"] = "Peer mean"
    ws["D9"] = "Delta"
    ws["E9"] = "Delta %"
    ws["F9"] = "Standing 0–1"
    ws["G9"] = "vs peers"
    for c in range(1, 8):
        ws.cell(9, c).font = BOLD
    metrics = pdiff.get("metrics") or {}
    metric_order = ["pe", "pb", "roa", "roe"]
    for i, key in enumerate(metric_order):
        block = metrics.get(key) or {}
        row = 10 + i
        ws[f"A{row}"] = key.upper()
        _input(ws[f"B{row}"], block.get("subject"))
        _input(ws[f"C{row}"], block.get("peer_mean"))
        _input(ws[f"D{row}"], block.get("delta"))
        _input(ws[f"E{row}"], block.get("delta_pct"))
        _input(ws[f"F{row}"], block.get("standing_0_to_1"))
        _input(ws[f"G{row}"], block.get("direction_vs_peers"))

    ws["A15"] = "Peers compared (top N)"
    ws["A15"].font = BOLD
    headers = ["Ticker", "Name", "P/E", "P/B", "ROA", "ROE", "Subject vs peer PE", "Yahoo enriched"]
    for c, h in enumerate(headers, start=1):
        ws.cell(16, c, h).font = BOLD
    for i, prow in enumerate(pdiff.get("peers_compared") or []):
        r = 17 + i
        ws.cell(r, 1, prow.get("ticker"))
        ws.cell(r, 2, prow.get("name"))
        _input(ws.cell(r, 3), prow.get("pe"))
        _input(ws.cell(r, 4), prow.get("pb"))
        _input(ws.cell(r, 5), prow.get("roa"))
        _input(ws.cell(r, 6), prow.get("roe"))
        ws.cell(r, 7, prow.get("subject_vs_peer_pe"))
        ws.cell(r, 8, "YES" if prow.get("yahoo_enriched") else "NO")

    note_row = 17 + len(pdiff.get("peers_compared") or []) + 2
    ws[f"A{note_row}"] = pdiff.get("disclaimer") or (
        "Peer decision diff is contextual only; engine IV/WACC/gates remain authoritative."
    )
    _autosize(ws)

    # Freeze panes / print niceties
    for sheet in wb.worksheets:
        sheet.freeze_panes = "A2"

    wb.save(out)
    return out
