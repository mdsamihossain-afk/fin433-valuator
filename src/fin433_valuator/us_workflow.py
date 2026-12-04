"""US workflow bootstrap: Yahoo market data + SEC filing fundamentals."""

from __future__ import annotations

import csv
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any


USER_AGENT = "fin433-valuator/0.2 (research workflow)"


@dataclass
class USBuildResult:
    fixture_dir: Path
    used_live_data: bool
    notes: list[str]


def _http_json(url: str) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    # SEC and Yahoo both require modern TLS and user agent.
    context = ssl.create_default_context()
    with urllib.request.urlopen(req, context=context, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Expected JSON object")
    return data


def _safe_num(x: Any, default: float = 0.0) -> float:
    try:
        return float(x)
    except Exception:
        return float(default)


def _pick_latest_fact(companyfacts: dict[str, Any], taxonomy: str, tag: str) -> float | None:
    try:
        units = companyfacts["facts"][taxonomy][tag]["units"]
    except Exception:
        return None
    # Prefer USD when available
    series = units.get("USD") or next(iter(units.values()), [])
    if not isinstance(series, list) or not series:
        return None
    # Pick latest by fiscal end date
    valid = [x for x in series if isinstance(x, dict) and "val" in x and x.get("fy")]
    if not valid:
        valid = [x for x in series if isinstance(x, dict) and "val" in x]
    if not valid:
        return None
    valid.sort(key=lambda x: (str(x.get("fy", "")), str(x.get("fp", ""))), reverse=True)
    return _safe_num(valid[0].get("val"))


def _sec_cik_lookup(ticker: str) -> str:
    data = _http_json("https://www.sec.gov/files/company_tickers.json")
    for row in data.values():
        if isinstance(row, dict) and str(row.get("ticker", "")).upper() == ticker.upper():
            cik = str(row.get("cik_str", "")).strip()
            return cik.zfill(10)
    raise ValueError(f"Ticker {ticker} not found in SEC ticker map")


def _yahoo_quote(symbol: str) -> dict[str, Any]:
    q = urllib.parse.quote(symbol)
    url = (
        "https://query1.finance.yahoo.com/v10/finance/quoteSummary/"
        f"{q}?modules=price,summaryDetail,defaultKeyStatistics,financialData"
    )
    data = _http_json(url)
    result = data.get("quoteSummary", {}).get("result")
    if not result:
        raise ValueError("Yahoo quoteSummary returned no result")
    return result[0]


def build_us_fixture(
    ticker: str,
    out_dir: Path,
    as_of_date: str | None = None,
    use_demo_on_error: bool = True,
) -> USBuildResult:
    out_dir.mkdir(parents=True, exist_ok=True)
    notes: list[str] = []
    used_live = True

    try:
        yq = _yahoo_quote(ticker)
        cik = _sec_cik_lookup(ticker)
        sec = _http_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json")
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        if not use_demo_on_error:
            raise
        used_live = False
        notes.append(f"Live fetch failed ({exc}); generated demo US fixture.")
        return _build_demo_fixture(ticker, out_dir, as_of_date, notes)

    price = yq.get("price", {})
    stats = yq.get("defaultKeyStatistics", {})
    fdata = yq.get("financialData", {})
    sdetail = yq.get("summaryDetail", {})

    market_price = _safe_num((price.get("regularMarketPrice") or {}).get("raw"))
    shares = _safe_num((price.get("sharesOutstanding") or {}).get("raw"))
    beta = _safe_num((stats.get("beta") or {}).get("raw"), 1.0)
    week_low = _safe_num((sdetail.get("fiftyTwoWeekLow") or {}).get("raw"), market_price * 0.8)
    week_high = _safe_num((sdetail.get("fiftyTwoWeekHigh") or {}).get("raw"), market_price * 1.2)

    # SEC filing anchors
    revenue = _pick_latest_fact(sec, "us-gaap", "Revenues")
    if revenue is None:
        revenue = _pick_latest_fact(sec, "us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax")
    net_income = _pick_latest_fact(sec, "us-gaap", "NetIncomeLoss")
    assets = _pick_latest_fact(sec, "us-gaap", "Assets")
    liabilities = _pick_latest_fact(sec, "us-gaap", "Liabilities")
    eps = _pick_latest_fact(sec, "us-gaap", "EarningsPerShareDiluted")

    if revenue is None or net_income is None or assets is None or liabilities is None:
        notes.append("Some SEC fundamentals missing; fallback estimates used in forecast.")
    revenue = _safe_num(revenue, 100_000_000_000.0)
    net_income = _safe_num(net_income, 10_000_000_000.0)
    assets = _safe_num(assets, 300_000_000_000.0)
    liabilities = _safe_num(liabilities, 200_000_000_000.0)
    eps = _safe_num(eps, 1.0)

    as_of = as_of_date or "2026-12-03"
    company = {
        "name": price.get("longName") or ticker.upper(),
        "ticker": ticker.upper(),
        "ticker_short": ticker.upper(),
        "exchange": "US",
        "currency": "USD",
        "course": "FIN433",
    }
    market = {
        "price": market_price,
        "as_of_date": as_of,
        "shares_outstanding": shares,
        "week52_low": week_low,
        "week52_high": week_high,
    }

    # Keep assumptions explicit and traceable
    rd = max(_safe_num((fdata.get("interestExpense") or {}).get("raw"), 0) / max(liabilities, 1.0), 0.02)
    rf = 0.045
    rm = 0.095
    assumptions = {
        "beta": beta,
        "rf": rf,
        "rm": rm,
        "tax_wacc": 0.21,
        "tax_fcff": 0.21,
        "rd": rd,
        "gross_debt": liabilities * 0.35,
        "net_debt_fcff": liabilities * 0.32,
        "g": 0.03,
        "industry_pe": max(_safe_num((stats.get("forwardPE") or {}).get("raw"), 18.0), 5.0),
        "peer_pb": 4.0,
        "peer_roa": 9.0,
        "peer_roe": 18.0,
        "payout": 0.2,
        "weights": {
            "ddm_gordon": 0.2,
            "ddm_pe": 0.2,
            "fcff_gordon": 0.25,
            "fcff_pe": 0.15,
            "relative": 0.2,
        },
    }

    # Minimal peer set from mega-cap tech for demo flow; user should override for production.
    peers = {
        "subject_ticker": ticker.upper(),
        "peers": [
            {"ticker": ticker.upper(), "name": ticker.upper(), "pe": assumptions["industry_pe"], "pb": 5.0, "roa": 10.0, "roe": 20.0, "is_subject": True},
            {"ticker": "MSFT", "name": "Microsoft", "pe": 32.0, "pb": 11.0, "roa": 15.0, "roe": 31.0, "is_subject": False},
            {"ticker": "GOOGL", "name": "Alphabet", "pe": 24.0, "pb": 6.0, "roa": 14.0, "roe": 26.0, "is_subject": False},
            {"ticker": "AMZN", "name": "Amazon", "pe": 42.0, "pb": 8.0, "roa": 6.0, "roe": 18.0, "is_subject": False},
            {"ticker": "META", "name": "Meta", "pe": 28.0, "pb": 9.0, "roa": 19.0, "roe": 34.0, "is_subject": False},
        ],
    }

    eps_val = max(eps, 0.01)
    relative = {
        "q1_eps": eps_val / 4,
        "q2_eps": eps_val / 4,
        "q3_eps": eps_val / 4,
        "fy_eps": eps_val,
    }

    # Build simplistic but reproducible forecast scaffolding
    pat_base = net_income
    growth = [0.08, 0.07, 0.06, 0.05, 0.05]
    ddm_pat = []
    cur = pat_base
    for g in growth:
        cur *= 1 + g
        ddm_pat.append(cur)
    ddm_div = [x * assumptions["payout"] for x in ddm_pat]

    fcff_pat = [pat_base] + ddm_pat
    depreciation = [assets * 0.03 * (1 + 0.02 * i) for i in range(6)]
    current_assets = [assets * (0.35 + 0.01 * i) for i in range(6)]
    current_liabilities = [liabilities * (0.25 + 0.01 * i) for i in range(6)]
    ebo = [liabilities * 0.01 * (1 + 0.03 * i) for i in range(6)]
    fixed_assets = [assets * (0.45 + 0.02 * i) for i in range(6)]
    finance_cost = [liabilities * rd for _ in range(6)]
    other_income = [net_income * 0.1 * (1 + 0.02 * i) for i in range(6)]
    forecast = {
        "ddm_years": [2027, 2028, 2029, 2030, 2031],
        "ddm_pat": [round(x, 2) for x in ddm_pat],
        "ddm_dividends": [round(x, 2) for x in ddm_div],
        "fcff_years": [2026, 2027, 2028, 2029, 2030, 2031],
        "fcff_pat": [round(x, 2) for x in fcff_pat],
        "depreciation": [round(x, 2) for x in depreciation],
        "current_assets": [round(x, 2) for x in current_assets],
        "current_liabilities": [round(x, 2) for x in current_liabilities],
        "employee_benefit_obligations": [round(x, 2) for x in ebo],
        "fixed_assets_at_cost": [round(x, 2) for x in fixed_assets],
        "finance_cost": [round(x, 2) for x in finance_cost],
        "other_income": [round(x, 2) for x in other_income],
    }

    income_rows = [
        ["Particulars", "FY-2", "FY-1", "FY0"],
        ["Revenue", round(revenue * 0.85, 2), round(revenue * 0.93, 2), round(revenue, 2)],
        ["Net Profit after tax", round(net_income * 0.82, 2), round(net_income * 0.92, 2), round(net_income, 2)],
        ["EPS (USD)", round(eps_val * 0.8, 2), round(eps_val * 0.92, 2), round(eps_val, 2)],
    ]
    equity = max(assets - liabilities, 1.0)
    balance_rows = [
        ["Particulars", "FY-2", "FY-1", "FY0"],
        ["TOTAL ASSETS", round(assets * 0.9, 2), round(assets * 0.96, 2), round(assets, 2)],
        ["TOTAL EQUITY", round(equity * 0.9, 2), round(equity * 0.96, 2), round(equity, 2)],
        ["TOTAL LIABILITIES", round(liabilities * 0.9, 2), round(liabilities * 0.96, 2), round(liabilities, 2)],
        ["TOTAL EQUITY & LIABILITIES", round(assets * 0.9, 2), round(assets * 0.96, 2), round(assets, 2)],
    ]

    ratios = {
        "current_ratio": {"years": [2024, 2025, 2026], "values": [1.1, 1.2, 1.25]},
        "debt_to_asset": {"years": [2024, 2025, 2026], "values": [0.62, 0.60, 0.58]},
        "debt_to_equity": {"years": [2024, 2025, 2026], "values": [1.62, 1.50, 1.40]},
        "gpm": {"years": [2024, 2025, 2026], "values": [0.45, 0.46, 0.47]},
        "npm": {"years": [2024, 2025, 2026], "values": [0.22, 0.23, 0.24]},
        "roe": {"years": [2024, 2025, 2026], "values": [0.26, 0.28, 0.29]},
        "roa": {"years": [2024, 2025, 2026], "values": [0.10, 0.11, 0.12]},
        "eps": {"years": [2024, 2025, 2026], "values": [round(eps_val * 0.8, 2), round(eps_val * 0.92, 2), round(eps_val, 2)]},
        "dps": {"years": [2024, 2025, 2026], "values": [round((eps_val * 0.8) * assumptions["payout"], 2), round((eps_val * 0.92) * assumptions["payout"], 2), round(eps_val * assumptions["payout"], 2)]},
        "navps": {"years": [2024, 2025, 2026], "values": [round((equity * 0.9) / shares, 2), round((equity * 0.96) / shares, 2), round(equity / shares, 2)]},
        "subject_pe": assumptions["industry_pe"],
        "subject_pb": 5.0,
        "subject_roe_pct": 20.0,
        "subject_roa_pct": 10.0,
    }

    football_ranges = {
        "ddm_gordon": {"low": market_price * 0.7, "high": market_price * 1.4},
        "ddm_pe": {"low": market_price * 0.9, "high": market_price * 1.9},
        "fcff_gordon": {"low": market_price * 1.1, "high": market_price * 2.5},
        "fcff_pe": {"low": market_price * 1.0, "high": market_price * 2.2},
        "relative": {"low": market_price * 0.95, "high": market_price * 2.1},
    }

    standards = {
        "source_hierarchy": [
            "exchange",
            "sec_filing",
            "company_audited_report",
            "secondary_data_vendor",
            "manual_estimate",
        ],
        "required_fields": {
            "market": ["price", "as_of_date", "shares_outstanding"],
            "assumptions": ["beta", "rf", "rm", "rd", "tax_wacc", "g"],
            "relative": ["q1_eps", "q2_eps", "q3_eps", "fy_eps"],
        },
        "source_notes": [
            {"source_type": "secondary_data_vendor", "name": "Yahoo Finance", "detail": "Market price, beta-like fields"},
            {"source_type": "sec_filing", "name": "SEC CompanyFacts", "detail": "Revenue, net income, assets, liabilities"},
            {"source_type": "manual_estimate", "name": "Model extrapolation", "detail": "Forward forecast scaffolding for CLI run"},
        ],
    }

    provenance = {
        "source_notes": standards["source_notes"],
        "fetch_context": {"used_live_data": True, "ticker": ticker.upper(), "cik": cik},
        "notes": notes,
    }

    manifest = {
        "exchange": "US",
        "ticker": ticker.upper(),
        "as_of_date": as_of,
        "files": {
            "company": "company.json",
            "market": "market.json",
            "assumptions": "assumptions.json",
            "peers": "peers.json",
            "relative": "relative.json",
            "forecast": "forecast.json",
            "income_statement": "income_statement.csv",
            "balance_sheet": "balance_sheet.csv",
            "ratios": "ratios.json",
            "football_ranges": "football_ranges.json",
        },
        "standards": standards,
    }

    _write_fixture(
        out_dir,
        manifest,
        company,
        market,
        assumptions,
        peers,
        relative,
        forecast,
        income_rows,
        balance_rows,
        ratios,
        football_ranges,
        provenance,
    )
    return USBuildResult(fixture_dir=out_dir, used_live_data=used_live, notes=notes)


def _write_fixture(
    out_dir: Path,
    manifest: dict[str, Any],
    company: dict[str, Any],
    market: dict[str, Any],
    assumptions: dict[str, Any],
    peers: dict[str, Any],
    relative: dict[str, Any],
    forecast: dict[str, Any],
    income_rows: list[list[Any]],
    balance_rows: list[list[Any]],
    ratios: dict[str, Any],
    football_ranges: dict[str, Any],
    provenance: dict[str, Any],
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (out_dir / "company.json").write_text(json.dumps(company, indent=2), encoding="utf-8")
    (out_dir / "market.json").write_text(json.dumps(market, indent=2), encoding="utf-8")
    (out_dir / "assumptions.json").write_text(json.dumps(assumptions, indent=2), encoding="utf-8")
    (out_dir / "peers.json").write_text(json.dumps(peers, indent=2), encoding="utf-8")
    (out_dir / "relative.json").write_text(json.dumps(relative, indent=2), encoding="utf-8")
    (out_dir / "forecast.json").write_text(json.dumps(forecast, indent=2), encoding="utf-8")
    (out_dir / "ratios.json").write_text(json.dumps(ratios, indent=2), encoding="utf-8")
    (out_dir / "football_ranges.json").write_text(json.dumps(football_ranges, indent=2), encoding="utf-8")
    (out_dir / "provenance.json").write_text(json.dumps(provenance, indent=2), encoding="utf-8")
    with (out_dir / "income_statement.csv").open("w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows(income_rows)
    with (out_dir / "balance_sheet.csv").open("w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows(balance_rows)


def _build_demo_fixture(ticker: str, out_dir: Path, as_of_date: str | None, notes: list[str]) -> USBuildResult:
    as_of = as_of_date or "2026-12-03"
    # Deterministic demo fixture using public-style values.
    manifest = {
        "exchange": "US",
        "ticker": ticker.upper(),
        "as_of_date": as_of,
        "files": {
            "company": "company.json",
            "market": "market.json",
            "assumptions": "assumptions.json",
            "peers": "peers.json",
            "relative": "relative.json",
            "forecast": "forecast.json",
            "income_statement": "income_statement.csv",
            "balance_sheet": "balance_sheet.csv",
            "ratios": "ratios.json",
            "football_ranges": "football_ranges.json",
        },
        "standards": {
            "source_hierarchy": ["exchange", "sec_filing", "secondary_data_vendor", "manual_estimate"],
            "required_fields": {
                "market": ["price", "as_of_date", "shares_outstanding"],
                "assumptions": ["beta", "rf", "rm", "rd", "tax_wacc", "g"],
                "relative": ["q1_eps", "q2_eps", "q3_eps", "fy_eps"],
            },
            "source_notes": [
                {"source_type": "manual_estimate", "name": "demo_fixture", "detail": "Used when network unavailable"}
            ],
        },
    }
    company = {"name": f"{ticker.upper()} Demo Corp", "ticker": ticker.upper(), "ticker_short": ticker.upper(), "exchange": "US", "currency": "USD", "course": "FIN433"}
    market = {"price": 150.0, "as_of_date": as_of, "shares_outstanding": 5_000_000_000, "week52_low": 120.0, "week52_high": 200.0}
    assumptions = {
        "beta": 1.0,
        "rf": 0.045,
        "rm": 0.095,
        "tax_wacc": 0.21,
        "tax_fcff": 0.21,
        "rd": 0.04,
        "gross_debt": 80_000_000_000,
        "net_debt_fcff": 70_000_000_000,
        "g": 0.03,
        "industry_pe": 20.0,
        "peer_pb": 4.0,
        "peer_roa": 10.0,
        "peer_roe": 20.0,
        "payout": 0.2,
        "weights": {"ddm_gordon": 0.2, "ddm_pe": 0.2, "fcff_gordon": 0.25, "fcff_pe": 0.15, "relative": 0.2},
    }
    peers = {
        "subject_ticker": ticker.upper(),
        "peers": [
            {"ticker": ticker.upper(), "name": ticker.upper(), "pe": 20.0, "pb": 5.0, "roa": 10.0, "roe": 20.0, "is_subject": True},
            {"ticker": "MSFT", "name": "Microsoft", "pe": 32.0, "pb": 11.0, "roa": 15.0, "roe": 31.0, "is_subject": False},
            {"ticker": "GOOGL", "name": "Alphabet", "pe": 24.0, "pb": 6.0, "roa": 14.0, "roe": 26.0, "is_subject": False},
        ],
    }
    relative = {"q1_eps": 1.5, "q2_eps": 1.6, "q3_eps": 1.7, "fy_eps": 6.5}
    forecast = {
        "ddm_years": [2027, 2028, 2029, 2030, 2031],
        "ddm_pat": [35e9, 37e9, 39e9, 41e9, 43e9],
        "ddm_dividends": [7e9, 7.4e9, 7.8e9, 8.2e9, 8.6e9],
        "fcff_years": [2026, 2027, 2028, 2029, 2030, 2031],
        "fcff_pat": [32e9, 35e9, 37e9, 39e9, 41e9, 43e9],
        "depreciation": [10e9, 10.5e9, 11e9, 11.5e9, 12e9, 12.5e9],
        "current_assets": [120e9, 126e9, 132e9, 138e9, 145e9, 152e9],
        "current_liabilities": [90e9, 94e9, 98e9, 102e9, 106e9, 111e9],
        "employee_benefit_obligations": [4e9, 4.1e9, 4.2e9, 4.3e9, 4.4e9, 4.5e9],
        "fixed_assets_at_cost": [220e9, 230e9, 240e9, 250e9, 260e9, 270e9],
        "finance_cost": [3.2e9, 3.2e9, 3.3e9, 3.4e9, 3.4e9, 3.5e9],
        "other_income": [4e9, 4.1e9, 4.2e9, 4.3e9, 4.4e9, 4.5e9],
    }
    income_rows = [["Particulars", "FY-2", "FY-1", "FY0"], ["Revenue", 320e9, 350e9, 380e9], ["Net Profit after tax", 28e9, 31e9, 34e9], ["EPS (USD)", 5.4, 6.0, 6.5]]
    balance_rows = [["Particulars", "FY-2", "FY-1", "FY0"], ["TOTAL ASSETS", 340e9, 360e9, 380e9], ["TOTAL EQUITY", 180e9, 195e9, 210e9], ["TOTAL LIABILITIES", 160e9, 165e9, 170e9], ["TOTAL EQUITY & LIABILITIES", 340e9, 360e9, 380e9]]
    ratios = {"current_ratio": {"years": [2024, 2025, 2026], "values": [1.33, 1.34, 1.37]}, "debt_to_asset": {"years": [2024, 2025, 2026], "values": [0.47, 0.46, 0.45]}, "debt_to_equity": {"years": [2024, 2025, 2026], "values": [0.88, 0.84, 0.81]}, "gpm": {"years": [2024, 2025, 2026], "values": [0.44, 0.45, 0.46]}, "npm": {"years": [2024, 2025, 2026], "values": [0.17, 0.18, 0.19]}, "roe": {"years": [2024, 2025, 2026], "values": [0.16, 0.17, 0.18]}, "roa": {"years": [2024, 2025, 2026], "values": [0.08, 0.09, 0.09]}, "eps": {"years": [2024, 2025, 2026], "values": [5.4, 6.0, 6.5]}, "dps": {"years": [2024, 2025, 2026], "values": [1.1, 1.2, 1.3]}, "navps": {"years": [2024, 2025, 2026], "values": [36.0, 39.0, 42.0]}, "subject_pe": 20.0, "subject_pb": 5.0, "subject_roe_pct": 20.0, "subject_roa_pct": 10.0}
    football_ranges = {"ddm_gordon": {"low": 90.0, "high": 170.0}, "ddm_pe": {"low": 120.0, "high": 240.0}, "fcff_gordon": {"low": 140.0, "high": 290.0}, "fcff_pe": {"low": 130.0, "high": 260.0}, "relative": {"low": 115.0, "high": 250.0}}
    provenance = {"source_notes": manifest["standards"]["source_notes"], "fetch_context": {"used_live_data": False}, "notes": notes}
    _write_fixture(out_dir, manifest, company, market, assumptions, peers, relative, forecast, income_rows, balance_rows, ratios, football_ranges, provenance)
    return USBuildResult(fixture_dir=out_dir, used_live_data=False, notes=notes)

