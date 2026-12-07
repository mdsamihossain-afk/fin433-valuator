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

# DSE listed-universe collector (prices + fundamentals; does not run a valuation)
python -m fin433_valuator fetch-dse --out data/dse

# daily-style price refresh; leaves company-page files as they are
python -m fin433_valuator fetch-dse --out data/dse --prices-only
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

Orange cells = locked inputs; green cells = formulas.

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

## DSE market dataset

`fetch-dse` downloads the current Dhaka Stock Exchange universe into `data/dse/`. Valuation stays upload-only: this command does not build an upload pack and does not run the engine. The files are there so a later step can pick a company and turn the figures into an upload pack.

### Sources

| Data | Source | What it covers |
| --- | --- | --- |
| Instrument codes | `https://dse.com.bd/api/live/data-archive/instruments` | Archive dropdown, including codes that are not on today's live board |
| Listed names, sector, category, board | `https://dse.com.bd/api/live/companies` | Current live board |
| Asset type and latest quote | `https://dse.com.bd/api/live/prices` | Same live board (`EQ`, `MF`, `CB`, `DB`, `GOVDBT`) |
| Day-end OHLCV from 2024-12-08 | `https://dse.com.bd/api/live/data-archive/day-end` | Official session, including trades and value |
| Older day-end OHLCV | `https://www.amarstock.com/csv-data-download` | Unadjusted whole-market file, from 1999-01-03 |
| Capital, EPS, NAV, P/E, dividends, annual profit | `https://dse.com.bd/company/<CODE>` | Company page flight data |

The official day-end archive was asked for history back to 1990 and returns nothing before **2024-12-08**. `old.dsebd.org` is the same window. Yahoo Finance has no `.DH` series. StockNow and DsePlex keep older files behind a login or a bot check. Amarstock's public EOD download does not: a POST to `/data/download/CSV` with `QuotesType=0` (unadjusted) returns every scrip for that session. The first file with rows is **1999-01-03**. Sessions in 1996–1998 come back as a header only, so names listed before 1999 still start on that date rather than on their listing day. Where both sources have a session, the DSE row is kept because it also has last trade, previous close, trades, and value. Amarstock rows leave those columns blank and set `source` to `amarstock`.

Requests identify as `fin433-valuator`, wait at least 0.4s between calls, and retry with backoff. Re-runs are incremental: a price file is extended from its last stored session (that session is fetched again so a partial close is replaced), and a company page is skipped for 7 days unless `--refresh-fundamentals` is set. Government treasury codes (`TB…`, asset type `GOVDBT`) get prices only.

### Layout

| Path | Contents |
| --- | --- |
| `data/dse/companies.csv` | One row per instrument |
| `data/dse/prices/<CODE>.csv` | Session history, oldest first |
| `data/dse/fundamentals/<CODE>.json` | Company-page extract plus `valuator_hints` |
| `data/dse/collection.json` | Coverage counts, failures, and the clock time of the last run |
| `data/dse/amarstock_backfill.json` | Sessions already merged from Amarstock, so a re-run skips them |

`companies.csv` columns: `code`, `name`, `sector`, `category`, `board`, `asset_type`, `instrument_type`, `listing_year`, `isin`, `scrip_code`, `face_value`, `market_lot`, `paid_up_capital`, `authorized_capital`, `shares_outstanding`, `market_cap`, `free_float_pct`, `price`, `prev_close`, `week52_low`, `week52_high`, `pe`, `eps`, `nav`, `dividend_yield`, `year_end`, `on_live_board`, `price_first`, `price_last`, `price_rows`, `fundamentals`.

Price columns: `date`, `open`, `high`, `low`, `close`, `ltp`, `ycp`, `trades`, `value_mn`, `volume`, `source`. `value_mn` is traded value in millions of BDT. `close` is the day-end close; `ltp` is the last trade. `source` is `dse` or `amarstock`.

### Units

Published DSE figures are stored as printed. They are not all in the same scale:

- Price, EPS, NAV, and face value are BDT per share.
- Paid-up capital is absolute BDT. `shares_outstanding` is `paid_up_capital / face_value` when paid-up is large enough to be taka rather than a millions shorthand.
- Authorized capital, annual profit, reserves, OCI, and comprehensive income on the company page are in **millions of BDT**.
- Cash and stock dividends are percents of face value (`215` means 215%).
- The company page's annual table is a performance summary (EPS, NAV, profit, P/E), not a full income statement or balance sheet. Revenue, assets, and equity line items are not on that page.

`fundamentals/<CODE>.json` repeats this under `units` and copies the fields a later upload pack needs into `valuator_hints.market` (`price`, `as_of_date`, `shares_outstanding`, 52-week range) plus annual EPS, NAV, profit, and dividends.

### Refresh

```bash
python -m fin433_valuator fetch-dse --out data/dse
python -m fin433_valuator fetch-dse --out data/dse --prices-only
python -m fin433_valuator fetch-dse --out data/dse --codes GP,SQURPHARMA --refresh-fundamentals

# sessions from 1999-01-03 through the day before the official archive
python -m fin433_valuator fetch-dse --out data/dse --backfill-amarstock
```

`.github/workflows/dse-daily-prices.yml` runs `--prices-only` at 15:30 Asia/Dhaka on Sunday–Thursday (09:30 UTC) and commits `data/dse` when something changed. GitHub schedules that workflow only on the default branch, so it starts after this file is merged there. Company pages are left to the 7-day freshness window; run a full `fetch-dse` (or `--refresh-fundamentals`) when those should be pulled again.

### Coverage in this commit

Collected at 06:20 Asia/Dhaka on 7 December 2026, before that day's open. Machine-readable copy: `data/dse/collection.json`. About 18 MB across 1,106 files (plain CSV and JSON; nothing needed compression).

| | Count |
| --- | --- |
| Instruments in the master list | 685 |
| On the live board that morning | 629 |
| Archive-only codes (not on the live board) | 56 |
| Price files with at least one session | 685 (309,986 rows) |
| Company-page fundamentals | 419 |
| Of those, with an annual EPS/NAV/profit table | 397 |
| With a dividend history | 397 |
| With at least one EPS figure | 387 |
| With at least one NAV figure | 389 |

Price history: every file has rows. The earliest session in the archive is **2024-12-08**. That is also the first date for 657 of the 685 symbols, and it is the median start. The other 28 start later. The latest session in this snapshot is **2026-12-06** for all 629 live-board names. The archive was asked for history back to 1990; it does not return anything older than 8 December 2024.

Fundamentals: equities (360), mutual funds (35), corporate bonds (16), and debentures (8). Government treasury bills (210 live, plus archive-only `TB…` codes) are prices only. The 22 fundamentals files without an annual table are debt issues. Annual years on the pages run from 2008 to 2026, but the early tail is four names (`MAGURAPLEX` and `TAMIJTEX` from 2008, `JUTESPINN` from 2009, `DELTASPINN` from 2010). A typical page has 8 years and is concentrated in 2018–2025. These are performance rows (EPS, NAV, profit, P/E), not revenue, assets, or equity line items.

Price fetches all succeeded. Six archive-only codes have prices but no company record on `dse.com.bd/company/<CODE>`: `ATCSLGF`, `BNICL`, `PAPERPROC`, `SALVOCHEM`, `SEMLLECMF`, `SLIPLC`. They are not on the live board, so the master list has no name or sector for them.

## Limitations

- `fetch-us` is a bootstrap path; it can still include estimates when upstream fields are unavailable.
- Decision-grade output requires all hard blockers closed (see checklist + standards block in snapshot).
- Web UI / Excel add-in / report-slide automation are out of scope here.

## Reference originals

Human-held Square pack under `E:/Financial forecasting/` (`FIN433-SQUARE-new.xlsx`, `fin433-reconciliation.md`, `fin433-new-excel-notes.md`). This repo regenerates from uploads; it does not overwrite those originals.
