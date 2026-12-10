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
11. `Peer_Diff` — subject vs top peers; relative BUY/HOLD/SELL (does not override IV recommendation or decision-grade)

Orange cells = locked inputs; green cells = formulas.

## Peer decision-diff, BD news, & optional Reddit context

```bash
# Peer relative positioning is always computed into the snapshot + Peer_Diff sheet
python -m fin433_valuator run --uploads fixtures/square --out out

# Optional: enrich peer PE/PB/ROA/ROE from Yahoo public quoteSummary
python -m fin433_valuator run --uploads fixtures/us_aapl --out out --refresh-peers

# Optional: 12-month Bangladeshi news/filings sidecar (never flips decision_grade)
python -m fin433_valuator run --uploads fixtures/square --out out --news-context

# Batch/offline BD news across data/dse symbols (rate-limit with --sleep / --limit)
python -m fin433_valuator fetch-dse-news --universe data/dse --codes SQURPHARMA,ACMELAB --out data/dse/news
python -m fin433_valuator fetch-dse-news --universe data/dse --limit 20 --out data/dse/news

# Optional: qualitative Reddit context via builtin agent hook (never flips decision_grade)
python -m fin433_valuator run --uploads fixtures/square --out out --reddit-context
python -m fin433_valuator agent invoke --agent builtin-reddit-public --capability reddit_context --out out --job out --query "AAPL stock"
```

`--news-context` attaches `news_context` on the snapshot plus `standards.news_context_sidecar` (themes, sentiment, source_count, as_of, soft-fail notes). Content is **Bangladeshi sources only** (DSE live news + BD press RSS). Blocked portals soft-fail; foreign wires/Yahoo/global aggregators are never used. See qualitative files under `out/qualitative/bd_news_context.*`.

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

Official quotes were collected at 06:20 Asia/Dhaka on 7 December 2026. Older sessions were then filled from Amarstock. Machine-readable copy: `data/dse/collection.json`. About 86 MB. Plain CSV and JSON; the largest price file is under 400 KB.

| | Count |
| --- | --- |
| Instruments in the master list | 685 |
| On the live board that morning | 629 |
| Price files with at least one session | 685 (1,632,823 rows) |
| Sessions taken from Amarstock (before 2024-12-08) | 6,765 requested, 0 failed |
| Symbols with any session before the official archive | 424 |
| Company-page fundamentals | 419 |
| With an annual EPS/NAV/profit table | 397 |
| With a dividend history | 397 |
| With at least one EPS / NAV figure | 387 / 389 |

**Prices.** The earliest session anywhere is **1999-01-03**. That is the first Amarstock file that contains rows; every sampled session from 1996 through 1998 is a header only, so a name listed in the 1970s or 1980s cannot be carried back to its listing day from a public file. Thirty-six names are in that first file. The latest session is **2026-12-06**. From **2024-12-08** forward the row is the official DSE archive (trades, value, previous close). Before that, the row is Amarstock unadjusted open/high/low/close/volume, and the other columns are blank.

Among all 685 instruments the median start is 2019-01-17, because most treasury bills are recent. Among the 360 equities the median start is **2007-09-24**, and 358 of them have history before the official archive. The public file is thin in the early years (a few dozen names per day) and widens around 2007: 44 names with a pre-1999 listing year are present in 1999, and about 50 others with an earlier listing year first appear in 2007. Nineteen equities listed in 1999 or later first show up more than a year after the listing year on the company page; those codes are simply not in the earlier files. Two equities still start inside the official window: `BDSERVICE` (listing year 1984, first session 2024-12-08) and `BNIPLC` (listing year 2016, first session 2026-10-12). The EOD file does not contain those codes any earlier.

**Fundamentals.** Still the company page, not a reconstructed statement from the listing year. No public source found had full financial statements back to listing. Equities (360), mutual funds (35), corporate bonds (16), and debentures (8) have a page. Annual years run from 2008 to 2026, with a typical page covering about eight years in 2018–2025. Government treasury bills are prices only. Six archive-only codes have prices but no company record: `ATCSLGF`, `BNICL`, `PAPERPROC`, `SALVOCHEM`, `SEMLLECMF`, `SLIPLC`.

## Limitations

- `fetch-us` is a bootstrap path; it can still include estimates when upstream fields are unavailable.
- Decision-grade output requires all hard blockers closed (see checklist + standards block in snapshot).
- Web UI / Excel add-in / report-slide automation are out of scope here.

## Reference originals

Human-held Square pack under `E:/Financial forecasting/` (`FIN433-SQUARE-new.xlsx`, `fin433-reconciliation.md`, `fin433-new-excel-notes.md`). This repo regenerates from uploads; it does not overwrite those originals.
