# fin433-valuator

CLI-first valuation scaffold that turns a structured upload pack into:
- a locked valuation snapshot (JSON),
- a 10-sheet Excel workbook with live formulas,
- and a standards block for decision-grade gating.

Supported workflows:
- **DSE upload-first** (original FIN433 path)
- **US workflow mode** using **Yahoo Finance + SEC CompanyFacts** bootstrap (`fetch-us`)

## DSE locked v1 decisions

| Decision | Choice |
| --- | --- |
| **Primary market** | **DSE-first** (Dhaka Stock Exchange / Bangladesh); Square is the golden path |
| **Data** | **Upload-only** — no vendor fundamentals/price API in v1 |
| **Surface** | **CLI + Excel export first**; web app and Excel add-in deferred |

Consistency guards (product invariants):

1. **Single locked price and as-of date** for Cover, relative, upside, and exports.
2. **One WACC** object feeds FCFF (never substitute a P/E multiple for WACC).
3. **Live formulas** in Excel for IV / WACC / method results where practical.
4. **Weights_Football is source of truth** for method weights and weighted IV.
5. **Peer P/E (and other multiples) exclude the subject ticker.**
6. Provenance stamps on uploads; missing required files fail validation.

## Install

```bash
cd "E:/Financial forecasting/fin433-valuator"
python -m pip install -e ".[dev]"
```

## CLI

```bash
# sample upload schema (Square fixture copy)
python -m fin433_valuator init --dir uploads

# sample upload schema (US demo)
python -m fin433_valuator init --mode us --dir uploads-us

# validate uploads
python -m fin433_valuator validate --uploads fixtures/square

# run → JSON snapshot + Excel
python -m fin433_valuator run --uploads fixtures/square --out out --check-targets

# US workflow bootstrap from Yahoo + SEC (with demo fallback if fetch fails)
python -m fin433_valuator fetch-us --ticker AAPL --dir fixtures/us_aapl
python -m fin433_valuator validate --uploads fixtures/us_aapl
python -m fin433_valuator run --uploads fixtures/us_aapl --out out
```

Equivalent entrypoint after install: `fin433-valuator …`.

## Upload pack format

Directory with `manifest.json` plus role files:

| Role | Typical file | Required |
| --- | --- | --- |
| company | `company.json` | yes |
| market | `market.json` (price, as_of_date, shares) | yes |
| assumptions | `assumptions.json` (beta, rf, rm, taxes, g, weights, …) | yes |
| peers | `peers.json` (subject flagged / excluded from avgs) | yes |
| relative | `relative.json` (Q1–Q3 + FY EPS for TTM) | yes |
| forecast | `forecast.json` (DDM PAT/div + FCFF bridge levels) | yes |
| income_statement | `income_statement.csv` or `.xlsx` | yes |
| balance_sheet | `balance_sheet.csv` or `.xlsx` | yes |
| ratios | `ratios.json` | optional |
| football_ranges | `football_ranges.json` | optional |
| provenance | `provenance.json` | optional but strongly recommended |

See `fixtures/square/` for a complete exemplar and `schemas/` for JSON shapes.

### `manifest.json` (minimal)

```json
{
  "exchange": "DSE",
  "ticker": "SQURPHARMA",
  "as_of_date": "2025-09-06",
  "files": {
    "company": "company.json",
    "market": "market.json",
    "assumptions": "assumptions.json",
    "peers": "peers.json",
    "relative": "relative.json",
    "forecast": "forecast.json",
    "income_statement": "income_statement.csv",
    "balance_sheet": "balance_sheet.csv"
  }
}
```

### Standards metadata in `manifest.json` (recommended)

```json
{
  "standards": {
    "source_hierarchy": ["exchange", "sec_filing", "company_audited_report", "secondary_data_vendor", "manual_estimate"],
    "required_fields": {
      "market": ["price", "as_of_date", "shares_outstanding"],
      "assumptions": ["beta", "rf", "rm", "rd", "tax_wacc", "g"],
      "relative": ["q1_eps", "q2_eps", "q3_eps", "fy_eps"]
    },
    "source_notes": [
      { "source_type": "sec_filing", "name": "SEC CompanyFacts", "detail": "Historical fundamentals" }
    ]
  }
}
```

The run snapshot now includes:
- `standards.decision_grade` (true/false)
- `standards.confidence_label` (high/medium/low)
- `standards.checks[]`
- `standards.unresolved_blockers[]`
- `standards.source_notes[]`

## Excel sheet contract

1. `Cover_Assumptions`
2. `Income_Statement`
3. `Balance_Sheet`
4. `Forecast_Inputs`
5. `WACC`
6. `DDM`
7. `FCFF`
8. `Relative`
9. `Weights_Football`
10. `Ratios`
11. `Peer_Diff` — subject vs top peers; relative BUY/HOLD/SELL (does not override IV recommendation or decision-grade)

Orange cells = locked inputs; green cells = formulas.

## Peer decision-diff & optional Reddit context

```bash
# Peer relative positioning is always computed into the snapshot + Peer_Diff sheet
python -m fin433_valuator run --uploads fixtures/square --out out

# Optional: enrich peer PE/PB/ROA/ROE from Yahoo public quoteSummary
python -m fin433_valuator run --uploads fixtures/us_aapl --out out --refresh-peers

# Optional: qualitative Reddit context via builtin agent hook (never flips decision_grade)
python -m fin433_valuator run --uploads fixtures/square --out out --reddit-context
python -m fin433_valuator agent invoke --agent builtin-reddit-public --capability reddit_context --out out --job out --query "AAPL stock"
```

User AI agents (stdio / OpenAI-compatible HTTP) register via `agent register --manifest …` (HTTP requires a non-empty egress allowlist). See `examples/adapters/`.

## Tests

```bash
python -m pytest -q
```

Square golden asserts weighted IV within **0.05** of **459.06** and WACC within **0.0005** of **12.4626%**.
US smoke fixture test asserts command flow and standards metadata presence.

## US decision-grade checklist template

Template path:

`docs/us-decision-grade-checklist-template.md`

Use this to enforce source hierarchy, timestamp lock, contradiction checks, confidence labels, and publication gate.

## Limitations

- `fetch-us` is a bootstrap path; it can still include estimates when upstream fields are unavailable.
- Decision-grade output requires all hard blockers closed (see checklist + standards block in snapshot).
- Web UI / Excel add-in / report-slide automation are out of scope here.

## Reference originals

Human-held Square pack under `E:/Financial forecasting/` (`FIN433-SQUARE-new.xlsx`, `fin433-reconciliation.md`, `fin433-new-excel-notes.md`). This repo regenerates from uploads; it does not overwrite those originals.
