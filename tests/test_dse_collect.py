"""Parser and resume tests for the DSE collector. No network."""

from __future__ import annotations

import json
from pathlib import Path

from fin433_valuator.cli import build_parser
from fin433_valuator.dse_collect import collect_dse
from fin433_valuator.dse_backfill import backfill_amarstock
from fin433_valuator.dse_parse import (
    code_filename,
    incremental_start,
    merge_price_rows,
    normalize_company,
    parse_amarstock_eod,
    parse_company_html,
    parse_day_end_payload,
    read_price_csv,
    shares_outstanding,
    wants_fundamentals,
    write_price_csv,
)


def _flight(payload: str) -> str:
    body = json.dumps(payload)[1:-1]
    return f'<html><script>self.__next_f.push([1,"{body}"])</script></html>'


def test_day_end_rows_merge_and_roundtrip():
    payload = {
        "rows": [
            {
                "date": "2026-12-06",
                "tradingCode": "GP",
                "ltp": 233,
                "high": 234.2,
                "low": 228,
                "openp": 232,
                "closep": 233,
                "ycp": 231.9,
                "trade": 412,
                "value": 7.178,
                "volume": 30794,
            },
            {
                "date": "2024-12-08",
                "tradingCode": "GP",
                "ltp": 200,
                "high": 201,
                "low": 199,
                "openp": 200,
                "closep": 200.5,
                "ycp": 199,
                "trade": 10,
                "value": 1.5,
                "volume": 100,
            },
        ],
        "total": 2,
        "page": 1,
        "pageSize": 500,
    }
    parsed = parse_day_end_payload(payload)
    newer = parse_day_end_payload(
        {
            "rows": [
                {
                    "date": "2026-12-06",
                    "openp": 232,
                    "high": 235,
                    "low": 228,
                    "closep": 234,
                    "ltp": 234,
                    "ycp": 231.9,
                    "trade": 500,
                    "value": 8,
                    "volume": 40000,
                }
            ]
        }
    )
    merged = merge_price_rows(parsed, newer)
    assert [row["date"] for row in merged] == ["2024-12-08", "2026-12-06"]
    assert merged[-1]["close"] == 234
    assert merged[-1]["volume"] == 40000
    text = write_price_csv(merged)
    assert text.splitlines()[0] == "date,open,high,low,close,ltp,ycp,trades,value_mn,volume,source"
    again = read_price_csv(text)
    assert again[-1]["source"] == "dse"
    assert again[0]["value_mn"] == 1.5
    assert again[-1]["trades"] == 500
    assert incremental_start(again[-1]["date"]) == "2026-12-06"
    assert incremental_start(None) == "1990-01-01"


def test_company_page_flight_data_and_normalizer():
    html = _flight(
        '0:{"code":"GP","authorizedCapital":"$1","name":"Grameenphone Ltd."}\n1:40000\n'
    )
    raw = parse_company_html(html, "gp")
    assert raw["authorizedCapital"] == 40000
    assert raw["name"] == "Grameenphone Ltd."

    document = normalize_company(
        {
            "code": "GP",
            "name": "Grameenphone Ltd.",
            "sector": "Telecom",
            "category": "A",
            "board": "PUBLIC",
            "instrumentType": "Equity",
            "listingYear": 2009,
            "faceValue": 10,
            "paidUpCapital": 13503000220,
            "authorizedCapital": 40000,
            "price": 233,
            "prevClose": 231.9,
            "asOfDate": "2026-12-06",
            "weekLow52": 221.9,
            "weekHigh52": 279.3,
            "pe": 10.64,
            "eps": 21.9,
            "nav": 41.49,
            "dividendYield": 8.34,
            "multiYearFinancials": [
                {"year": 2025, "epsBasic": 21.9, "nav": 41.49, "profit": 30000, "pe": 10.6},
                {"year": 2018, "epsBasic": 26.04, "nav": 31.38, "profit": 35159.88, "pe": 14.11},
            ],
            "dividendHistory": [
                {"year": 2025, "cash": 215, "stock": 0, "yieldPct": 8.34, "rights": ""},
                {"year": 2024, "cash": 330, "stock": "0", "yieldPct": 10.21, "rights": ""},
            ],
            "loanStatus": {"longTerm": "$undefined"},
        },
        fetched_at="2026-12-07T15:30:00+06:00",
        source_url="https://dse.com.bd/company/GP",
    )
    assert document["shares_outstanding"] == 1_350_300_022
    assert shares_outstanding(922_234_350, 10) == 92_223_435
    assert shares_outstanding(40000, 10) is None  # authorized-capital scale, not taka
    assert [row["year"] for row in document["annual_financials"]] == [2018, 2025]
    assert document["dividends"][0]["cash_pct"] == 330
    assert document["dividends"][0]["year"] == 2024
    hints = document["valuator_hints"]["market"]
    assert hints["price"] == 233
    assert hints["as_of_date"] == "2026-12-06"
    assert hints["shares_outstanding"] == 1_350_300_022
    assert document["valuator_hints"]["annual_eps"][0] == {"year": 2018, "eps": 26.04}
    assert document["source"]["url"] == "https://dse.com.bd/company/GP"
    assert "million" in document["units"]["profit_reserve_oci_comprehensive"]


def test_amarstock_backfill_keeps_dse_rows(tmp_path: Path):
    official = parse_day_end_payload(
        {
            "rows": [
                {
                    "date": "2024-12-08",
                    "openp": 319.6,
                    "high": 319.6,
                    "low": 316,
                    "closep": 318.2,
                    "ltp": 318.2,
                    "ycp": 317.6,
                    "trade": 843,
                    "value": 32.418,
                    "volume": 102040,
                }
            ]
        }
    )
    (tmp_path / "prices").mkdir()
    (tmp_path / "prices" / "GP.csv").write_text(write_price_csv(official), encoding="utf-8")
    (tmp_path / "companies.csv").write_text(
        "code,name\nGP,Grameenphone Ltd.\n",
        encoding="utf-8",
    )
    calls: list[str] = []

    def fetch(day: str) -> str:
        calls.append(day)
        if day == "1999-01-03":
            return "Date,Scrip,Open,High,Low,Close,Volume\n19990103,GP,10,11,9,10.5,1000\n19990103,00DSEX,500,510,490,505,1\n"
        return "Date,Scrip,Open,High,Low,Close,Volume\n20241208,GP,1,1,1,1,1\n"

    stats = backfill_amarstock(
        tmp_path,
        start="1999-01-03",
        end="1999-01-04",
        fetch=fetch,
        log=lambda _message: None,
    )
    rows = read_price_csv((tmp_path / "prices" / "GP.csv").read_text(encoding="utf-8"))
    assert [row["date"] for row in rows] == ["1999-01-03", "2024-12-08"]
    assert rows[0]["source"] == "amarstock"
    assert rows[0]["close"] == 10.5
    assert rows[0]["trades"] is None
    assert rows[1]["close"] == 318.2
    assert rows[1]["trades"] == 843
    assert calls == ["1999-01-03", "1999-01-04"]
    parsed = parse_amarstock_eod(
        "Date,Scrip,Open,High,Low,Close,Volume\n19990103,00DSEX,1,1,1,1,1\n19990103,ACI,2,3,1,2.5,9\n"
    )
    assert [row["code"] for row in parsed] == ["ACI"]
    assert stats["added_rows"] == 1

    backfill_amarstock(
        tmp_path,
        start="1999-01-03",
        end="1999-01-04",
        fetch=fetch,
        log=lambda _message: None,
    )
    assert calls == ["1999-01-03", "1999-01-04"]  # completed sessions are not downloaded again


def test_filename_and_fundamental_eligibility():
    assert code_filename("kay&que") == "KAY&QUE"
    assert code_filename("AMCL(PRAN)") == "AMCL(PRAN)"
    assert wants_fundamentals("EQ", "GP")
    assert wants_fundamentals("MF", "1JANATAMF")
    assert not wants_fundamentals("GOVDBT", "TB15Y1224")
    assert not wants_fundamentals("", "TB2Y0126")
    assert wants_fundamentals("", "PAPERPROC")


def test_collect_is_resumable(tmp_path: Path):
    html = {
        "GP": _company_html("GP", 13_503_000_220, "Grameenphone Ltd."),
        "ACI": _company_html("ACI", 922_234_350, "Advanced Chemical Industries PLC"),
    }

    class FakeClient:
        def __init__(self) -> None:
            self.json_calls: list[tuple[str, dict | None]] = []
            self.text_calls: list[str] = []

        def get_json(self, path: str, params: dict | None = None):
            self.json_calls.append((path, params))
            if path.endswith("instruments"):
                return {"instruments": ["GP", "ACI", "TB15Y1224"]}
            if path.endswith("companies"):
                return {
                    "rows": [
                        {
                            "code": "GP",
                            "name": "Grameenphone Ltd.",
                            "sector": "Telecom",
                            "category": "A",
                            "board": "PUBLIC",
                            "price": 233,
                            "pe": 10.6,
                            "dividendYield": 8.3,
                            "marketCap": 100,
                        },
                        {
                            "code": "ACI",
                            "name": "Advanced Chemical Industries PLC",
                            "sector": "PharmaChem",
                            "category": "A",
                            "board": "PUBLIC",
                            "price": 167,
                            "pe": 9,
                            "dividendYield": 2,
                            "marketCap": 50,
                        },
                    ]
                }
            if path.endswith("prices"):
                cols = [
                    "code",
                    "ltp",
                    "ycp",
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume",
                    "value",
                    "trades",
                    "percent",
                    "category",
                    "board",
                    "sector",
                    "assetType",
                ]
                return {
                    "cols": cols,
                    "rows": [
                        ["GP", 233, 232, 232, 234, 228, 233, 10, 1, 2, 0.4, "A", "PUBLIC", "Telecom", "EQ"],
                        ["ACI", 167, 166, 166, 169, 166, 167, 5, 1, 2, 0.1, "A", "PUBLIC", "PharmaChem", "EQ"],
                        ["TB15Y1224", 100, 100, 100, 100, 100, 100, 1, 0.1, 1, 0, "A", "YIELDDBT", "G-Sec", "GOVDBT"],
                    ],
                }
            code = (params or {}).get("inst")
            start = (params or {}).get("from")
            if code == "TB15Y1224":
                return {"rows": [], "total": 0, "page": 1, "pageSize": 500}
            if start and start > "2026-01-01":
                return {
                    "rows": [
                        _bar(code, "2026-12-06", close=11),
                    ],
                    "total": 1,
                    "page": 1,
                    "pageSize": 500,
                }
            return {
                "rows": [
                    _bar(code, "2026-12-06", close=10),
                    _bar(code, "2024-12-08", close=9),
                ],
                "total": 2,
                "page": 1,
                "pageSize": 500,
            }

        def get_text(self, path: str) -> str:
            self.text_calls.append(path)
            code = path.rsplit("/", 1)[-1]
            return html[code]

    client = FakeClient()
    first = collect_dse(
        tmp_path,
        client=client,
        include_prices=True,
        include_fundamentals=True,
        workers=1,
        today="2026-12-07",
        log=lambda _message: None,
    )
    assert first.summary["prices"]["rows"] == 4  # GP and ACI, two sessions each; T-bill empty
    assert first.summary["prices"]["earliest"] == "2024-12-08"
    assert first.summary["fundamentals"]["symbols"] == 2
    assert first.summary["fundamentals"]["with_eps"] == 2
    assert (tmp_path / "prices" / "GP.csv").is_file()
    assert (tmp_path / "fundamentals" / "ACI.json").is_file()
    assert not (tmp_path / "fundamentals" / "TB15Y1224.json").exists()
    master = (tmp_path / "companies.csv").read_text(encoding="utf-8")
    assert "Grameenphone Ltd." in master
    assert ",1350300022," in master

    text_calls = len(client.text_calls)
    second = collect_dse(
        tmp_path,
        client=client,
        include_prices=True,
        include_fundamentals=True,
        workers=1,
        today="2026-12-07",
        log=lambda _message: None,
    )
    assert len(client.text_calls) == text_calls  # fresh fundamentals are not downloaded again
    gp_rows = read_price_csv((tmp_path / "prices" / "GP.csv").read_text(encoding="utf-8"))
    assert [row["date"] for row in gp_rows] == ["2024-12-08", "2026-12-06"]
    assert gp_rows[-1]["close"] == 11  # same-day refresh replaced the close
    assert second.summary["prices"]["rows"] == 4
    assert second.failures == []


def test_fetch_dse_parser_flags():
    parser = build_parser()
    args = parser.parse_args(
        ["fetch-dse", "--out", "data/dse", "--prices-only", "--codes", "GP,ACI", "--sleep", "0.5"]
    )
    assert args.prices_only is True
    assert args.fundamentals_only is False
    assert args.codes == "GP,ACI"
    assert args.out == "data/dse"
    assert args.sleep == "0.5"


def _bar(code: str, day: str, close: float) -> dict:
    return {
        "date": day,
        "tradingCode": code,
        "ltp": close,
        "high": close,
        "low": close,
        "openp": close,
        "closep": close,
        "ycp": close,
        "trade": 1,
        "value": 0.2,
        "volume": 3,
    }


def _company_html(code: str, paid_up: int, name: str | None = None) -> str:
    record = {
        "code": code,
        "name": name or f"{code} Ltd",
        "sector": "Telecom",
        "category": "A",
        "board": "PUBLIC",
        "instrumentType": "Equity",
        "listingYear": 2009,
        "faceValue": 10,
        "paidUpCapital": paid_up,
        "authorizedCapital": 40000,
        "price": 233,
        "asOfDate": "2026-12-06",
        "eps": 21.9,
        "nav": 41.49,
        "pe": 10.6,
        "weekLow52": 200,
        "weekHigh52": 280,
        "multiYearFinancials": [{"year": 2024, "epsBasic": 20, "nav": 40, "profit": 1000, "pe": 11}],
        "dividendHistory": [{"year": 2024, "cash": 100, "stock": 0, "yieldPct": 5, "rights": ""}],
    }
    return _flight("0:" + json.dumps(record) + "\n")
