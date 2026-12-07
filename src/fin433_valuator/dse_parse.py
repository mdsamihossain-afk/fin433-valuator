"""Pure parsers for Dhaka Stock Exchange JSON and company-page payloads.

The current DSE site (dse.com.bd) publishes day-end prices as JSON and company
fundamentals inside the company page's Next.js flight data. These helpers turn
those payloads into stable records. They do not touch the network.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any


DHAKA = timezone(timedelta(hours=6))

# Official day-end archive on dse.com.bd starts with the session of this date.
# Earlier requests come back empty. Kept here so tests and the collector agree.
ARCHIVE_FLOOR = "2024-12-08"
ARCHIVE_PROBE_START = "1990-01-01"

PRICE_COLUMNS = (
    "date",
    "open",
    "high",
    "low",
    "close",
    "ltp",
    "ycp",
    "trades",
    "value_mn",
    "volume",
    "source",
)

# Fields the official day-end feed has and the Amarstock EOD file does not.
_DSE_ONLY_FIELDS = ("ltp", "ycp", "trades", "value_mn")

COMPANY_COLUMNS = (
    "code",
    "name",
    "sector",
    "category",
    "board",
    "asset_type",
    "instrument_type",
    "listing_year",
    "isin",
    "scrip_code",
    "face_value",
    "market_lot",
    "paid_up_capital",
    "authorized_capital",
    "shares_outstanding",
    "market_cap",
    "free_float_pct",
    "price",
    "prev_close",
    "week52_low",
    "week52_high",
    "pe",
    "eps",
    "nav",
    "dividend_yield",
    "year_end",
    "on_live_board",
    "price_first",
    "price_last",
    "price_rows",
    "fundamentals",
)

# Equities, mutual funds, and corporate/debt instruments have company pages.
# Government yield-debt (T-bills) does not carry valuation fundamentals.
FUNDAMENTAL_ASSET_TYPES = frozenset({"EQ", "MF", "CB", "DB"})

UNITS = {
    "price_eps_nav_face": "BDT per share, as published",
    "paid_up_capital": "BDT absolute, as published (divide by face value for share count)",
    "authorized_capital": "millions of BDT, as published on the company page",
    "profit_reserve_oci_comprehensive": "millions of BDT, as published on the company page",
    "cash_dividend": "percent of face value (215 means 215 percent)",
    "stock_dividend": "percent, as published",
    "traded_value_mn": "millions of BDT",
    "pe": "price / earnings, as published",
}

_RSC_CHUNK = re.compile(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', re.S)
_RSC_REF = re.compile(r"\$([0-9a-f]+)((?::[^:]+)*)")
_RSC_SPECIAL = {
    "$undefined": None,
    "$NaN": None,
    "$Infinity": None,
    "$-Infinity": None,
    "$-0": 0,
}
_RSC_ELEMENT_SLOTS = {"type": 1, "key": 2, "props": 3}
_SAFE_CODE = re.compile(r"^[A-Za-z0-9.&()-]+$")


def dhaka_today(now: datetime | None = None) -> str:
    current = now or datetime.now(DHAKA)
    if current.tzinfo is None:
        current = current.replace(tzinfo=DHAKA)
    return current.astimezone(DHAKA).date().isoformat()


def dhaka_now_iso(now: datetime | None = None) -> str:
    current = now or datetime.now(DHAKA)
    if current.tzinfo is None:
        current = current.replace(tzinfo=DHAKA)
    return current.astimezone(DHAKA).isoformat(timespec="seconds")


def code_filename(code: str) -> str:
    """Trading code used as a single path segment. Rejects empty and traversal names."""
    text = (code or "").strip().upper()
    if not text or text in {".", ".."} or not _SAFE_CODE.fullmatch(text):
        raise ValueError(f"Unsafe trading code for a filename: {code!r}")
    return text


def parse_number(value: Any) -> int | float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if text in {"", "-", "--", "n/a", "N/A", "$undefined"}:
            return None
        try:
            if re.fullmatch(r"[+-]?\d+", text):
                return int(text)
            return float(text)
        except ValueError:
            return None
    return None


def shares_outstanding(paid_up_capital: Any, face_value: Any) -> int | None:
    """Share count from absolute paid-up capital and face value.

    DSE publishes paid-up capital in taka and authorized capital in millions on
    the same page. Only the absolute paid-up figure (large enough to be taka,
    not a millions shorthand) is turned into a share count.
    """
    paid = parse_number(paid_up_capital)
    face = parse_number(face_value)
    if paid is None or face is None or face <= 0 or paid < 1_000_000:
        return None
    shares = paid / face
    if shares < 1_000:
        return None
    return int(round(shares))


def format_cell(value: Any) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if not math.isfinite(value):
            return ""
        if value.is_integer() and abs(value) < 10**15:
            return str(int(round(value)))
        # json.dumps picks the shortest round-trip, so large market caps do not
        # pick up binary dust such as 313134575101.799988.
        return json.dumps(value)
    if isinstance(value, int):
        return str(value)
    return str(value)


def parse_day_end_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Map one day-end archive page onto price rows. Newest-or-oldest input is fine."""
    rows: list[dict[str, Any]] = []
    for raw in payload.get("rows") or []:
        if not isinstance(raw, dict):
            continue
        day = str(raw.get("date") or "")[:10]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            continue
        rows.append(
            {
                "date": day,
                "open": parse_number(raw.get("openp")),
                "high": parse_number(raw.get("high")),
                "low": parse_number(raw.get("low")),
                "close": parse_number(raw.get("closep")),
                "ltp": parse_number(raw.get("ltp")),
                "ycp": parse_number(raw.get("ycp")),
                "trades": parse_number(raw.get("trade")),
                "value_mn": parse_number(raw.get("value")),
                "volume": parse_number(raw.get("volume")),
                "source": "dse",
            }
        )
    return rows


def _price_richness(row: dict[str, Any]) -> int:
    return sum(row.get(key) is not None for key in _DSE_ONLY_FIELDS)


def merge_price_rows(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per date, oldest first.

    A later row replaces the same date when it is at least as detailed. An
    Amarstock bar (open/high/low/close/volume only) does not overwrite an
    official DSE bar that also has trades, value, and the previous close.
    """
    by_date: dict[str, dict[str, Any]] = {}
    for group in groups:
        for row in group:
            previous = by_date.get(row["date"])
            if previous is None or _price_richness(row) >= _price_richness(previous):
                by_date[row["date"]] = row
    return [by_date[day] for day in sorted(by_date)]


def parse_amarstock_eod(text: str) -> list[dict[str, Any]]:
    """Parse one Amarstock unadjusted EOD file (every scrip for a single session).

    Columns are ``Date,Scrip,Open,High,Low,Close,Volume`` with ``Date`` as
    ``YYYYMMDD``. Index rows (``00DSEX`` and the other ``00`` codes) are dropped.
    """
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    rows: list[dict[str, Any]] = []
    for raw in reader:
        if not raw:
            continue
        code = str(raw.get("Scrip") or raw.get("scrip") or "").strip().upper()
        if not code or code.startswith("00"):
            continue
        stamp = str(raw.get("Date") or raw.get("date") or "").strip()
        if re.fullmatch(r"\d{8}", stamp):
            day = f"{stamp[0:4]}-{stamp[4:6]}-{stamp[6:8]}"
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", stamp):
            day = stamp
        else:
            continue
        rows.append(
            {
                "code": code,
                "date": day,
                "open": parse_number(raw.get("Open") or raw.get("open")),
                "high": parse_number(raw.get("High") or raw.get("high")),
                "low": parse_number(raw.get("Low") or raw.get("low")),
                "close": parse_number(raw.get("Close") or raw.get("close")),
                "ltp": None,
                "ycp": None,
                "trades": None,
                "value_mn": None,
                "volume": parse_number(raw.get("Volume") or raw.get("volume")),
                "source": "amarstock",
            }
        )
    return rows


def price_bounds(rows: list[dict[str, Any]]) -> tuple[str | None, str | None]:
    if not rows:
        return None, None
    return rows[0]["date"], rows[-1]["date"]


def incremental_start(last_date: str | None, *, refresh_from: str | None = None) -> str:
    """Next request start. Re-fetch the last stored session so a partial close is replaced."""
    if refresh_from:
        return refresh_from
    if not last_date:
        return ARCHIVE_PROBE_START
    try:
        day = date.fromisoformat(last_date)
    except ValueError:
        return ARCHIVE_PROBE_START
    return day.isoformat()


def read_price_csv(text: str) -> list[dict[str, Any]]:
    reader = csv.DictReader(io.StringIO(text))
    rows: list[dict[str, Any]] = []
    for raw in reader:
        day = (raw.get("date") or "").strip()
        if not day:
            continue
        rows.append(
            {
                "date": day,
                "open": parse_number(raw.get("open")),
                "high": parse_number(raw.get("high")),
                "low": parse_number(raw.get("low")),
                "close": parse_number(raw.get("close")),
                "ltp": parse_number(raw.get("ltp")),
                "ycp": parse_number(raw.get("ycp")),
                "trades": parse_number(raw.get("trades")),
                "value_mn": parse_number(raw.get("value_mn")),
                "volume": parse_number(raw.get("volume")),
                "source": (raw.get("source") or "dse").strip() or "dse",
            }
        )
    return merge_price_rows(rows)


def write_price_csv(rows: list[dict[str, Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(PRICE_COLUMNS), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: format_cell(row.get(key)) for key in PRICE_COLUMNS})
    return buffer.getvalue()


def write_companies_csv(rows: list[dict[str, Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(COMPANY_COLUMNS), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: format_cell(row.get(key)) for key in COMPANY_COLUMNS})
    return buffer.getvalue()


def _rsc_rows(html: str) -> dict[str, Any]:
    chunks = _RSC_CHUNK.findall(html)
    if not chunks:
        raise ValueError("Company page has no Next.js flight data")
    data = "".join(json.loads(f'"{chunk}"') for chunk in chunks).encode("utf-8")
    rows: dict[str, Any] = {}
    index = 0
    while index < len(data):
        colon = data.find(b":", index)
        if colon < 0:
            break
        row_id = data[index:colon].decode()
        cursor = colon + 1
        if cursor >= len(data):
            break
        if data[cursor : cursor + 1] == b"T":
            comma = data.index(b",", cursor)
            end = comma + 1 + int(data[cursor + 1 : comma], 16)
            rows[row_id] = data[comma + 1 : end].decode("utf-8", "replace")
            index = end
            continue
        newline = data.find(b"\n", cursor)
        end = len(data) if newline < 0 else newline
        raw = data[cursor:end].decode("utf-8", "replace")
        try:
            rows[row_id] = json.loads(raw)
        except ValueError:
            rows[row_id] = raw
        index = end + 1
    return rows


def _rsc_step(target: Any, key: str) -> Any:
    if isinstance(target, list):
        if target[:1] == ["$"] and key in _RSC_ELEMENT_SLOTS:
            return target[_RSC_ELEMENT_SLOTS[key]]
        return target[int(key)]
    if isinstance(target, dict):
        return target[key]
    raise KeyError(key)


def _rsc_follow(value: Any, rows: dict[str, Any], hops: int) -> Any:
    while isinstance(value, str):
        match = _RSC_REF.fullmatch(value)
        if match is None or match.group(1) not in rows:
            return value
        if hops > 50:
            raise ValueError("Company page flight data contains a reference cycle")
        hops += 1
        target = rows[match.group(1)]
        for key in filter(None, match.group(2).split(":")):
            target = _rsc_follow(target, rows, hops)
            target = _rsc_step(target, key)
        value = target
    return value


def _rsc_resolve(value: Any, rows: dict[str, Any], hops: int = 0) -> Any:
    if isinstance(value, dict):
        return {key: _rsc_resolve(item, rows, hops) for key, item in value.items()}
    if isinstance(value, list):
        return [_rsc_resolve(item, rows, hops) for item in value]
    if not isinstance(value, str) or not value.startswith("$"):
        return value
    if value in _RSC_SPECIAL:
        return _RSC_SPECIAL[value]
    if value.startswith("$$"):
        return value[1:]
    if value.startswith("$D"):
        return value[2:]
    if value.startswith("$n"):
        try:
            return int(value[2:])
        except ValueError:
            return value
    target = _rsc_follow(value, rows, hops)
    if target is value:
        return value
    return _rsc_resolve(target, rows, hops + 1)


def _find_company_dict(value: Any, code: str, found: list[dict[str, Any]]) -> None:
    if isinstance(value, dict):
        if str(value.get("code", "")).upper() == code.upper() and (
            "authorizedCapital" in value or "multiYearFinancials" in value
        ):
            found.append(value)
        for item in value.values():
            _find_company_dict(item, code, found)
    elif isinstance(value, list):
        for item in value:
            _find_company_dict(item, code, found)


def parse_company_html(html: str, code: str) -> dict[str, Any]:
    """Extract the company record embedded in a dse.com.bd company page."""
    rows = _rsc_rows(html)
    found: list[dict[str, Any]] = []
    for value in rows.values():
        _find_company_dict(value, code, found)
    if not found:
        raise ValueError(f"Company record not found in page for {code}")
    found.sort(key=lambda item: ("multiYearFinancials" in item, len(item)), reverse=True)
    resolved = _rsc_resolve(found[0], rows)
    if not isinstance(resolved, dict):
        raise ValueError(f"Company record for {code} did not resolve to an object")
    return resolved


def _clean(value: Any) -> Any:
    if isinstance(value, str) and value in {"$undefined", "$NaN", "$Infinity", "$-Infinity"}:
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_clean(item) for item in value]
    return value


def _annual_rows(raw_rows: Any) -> list[dict[str, Any]]:
    annual: list[dict[str, Any]] = []
    if not isinstance(raw_rows, list):
        return annual
    for row in raw_rows:
        if not isinstance(row, dict) or row.get("year") is None:
            continue
        cleaned = {key: value for key, value in _clean(row).items() if value is not None and value != ""}
        annual.append(cleaned)
    annual.sort(key=lambda row: int(row["year"]))
    return annual


def _dividend_rows(raw_rows: Any) -> list[dict[str, Any]]:
    dividends: list[dict[str, Any]] = []
    if not isinstance(raw_rows, list):
        return dividends
    for row in raw_rows:
        if not isinstance(row, dict) or row.get("year") is None:
            continue
        dividends.append(
            {
                "year": parse_number(row.get("year")),
                "cash_pct": parse_number(row.get("cash")),
                "stock_pct": parse_number(row.get("stock")),
                "yield_pct": parse_number(row.get("yieldPct")),
                "rights": row.get("rights") or "",
            }
        )
    dividends.sort(key=lambda row: int(row["year"] or 0))
    return dividends


def normalize_company(
    raw: dict[str, Any],
    *,
    fetched_at: str,
    source_url: str,
) -> dict[str, Any]:
    """Shape a company-page record for later valuation, keeping published figures."""
    raw = _clean(raw)
    code = str(raw.get("code") or "").strip().upper()
    face = parse_number(raw.get("faceValue"))
    paid = parse_number(raw.get("paidUpCapital"))
    shares = shares_outstanding(paid, face)
    price = parse_number(raw.get("price"))
    annual = _annual_rows(raw.get("multiYearFinancials"))
    dividends = _dividend_rows(raw.get("dividendHistory"))
    as_of = str(raw.get("asOfDate") or "")[:10] or None
    if not as_of:
        stamp = str(raw.get("lastPriceUpdate") or "")
        as_of = stamp[:10] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", stamp[:10]) else None

    shareholding = raw.get("sharePattern") if isinstance(raw.get("sharePattern"), list) else []

    return {
        "code": code,
        "name": raw.get("name") or "",
        "sector": raw.get("sector") or "",
        "category": raw.get("category") or "",
        "board": raw.get("board") or "",
        "instrument_type": raw.get("instrumentType") or "",
        "listing_year": parse_number(raw.get("listingYear")),
        "isin": raw.get("isin") or "",
        "scrip_code": parse_number(raw.get("scripCode")),
        "face_value": face,
        "market_lot": parse_number(raw.get("marketLot")),
        "paid_up_capital": paid,
        "authorized_capital": parse_number(raw.get("authorizedCapital")),
        "shares_outstanding": shares,
        "market_cap": parse_number(raw.get("marketCap")),
        "free_float_pct": parse_number(raw.get("freeFloat")),
        "year_end": raw.get("yearEnd") or "",
        "agm_date": raw.get("agmDate") or "",
        "website": raw.get("website") or "",
        "financial_statements_url": raw.get("financialStatementsUrl") or "",
        "market_snapshot": {
            "price": price,
            "prev_close": parse_number(raw.get("prevClose")),
            "open": parse_number(raw.get("open")),
            "high": parse_number(raw.get("high")),
            "low": parse_number(raw.get("low")),
            "as_of_date": as_of,
            "week52_low": parse_number(raw.get("weekLow52")),
            "week52_high": parse_number(raw.get("weekHigh52")),
            "pe": parse_number(raw.get("pe")),
            "eps": parse_number(raw.get("eps")),
            "nav": parse_number(raw.get("nav")),
            "dividend_yield": parse_number(raw.get("dividendYield")),
            "volume": parse_number(raw.get("volume")),
            "trades": parse_number(raw.get("trades")),
        },
        "annual_financials": annual,
        "dividends": dividends,
        "shareholding": shareholding,
        "valuator_hints": {
            "note": (
                "Extracted published figures for a later upload pack. "
                "This is not a valuation and not a full financial statement."
            ),
            "market": {
                "price": price,
                "as_of_date": as_of,
                "shares_outstanding": shares,
                "week52_low": parse_number(raw.get("weekLow52")),
                "week52_high": parse_number(raw.get("weekHigh52")),
            },
            "annual_eps": [
                {"year": row.get("year"), "eps": parse_number(row.get("epsBasic"))}
                for row in annual
                if parse_number(row.get("epsBasic")) is not None
            ],
            "annual_nav": [
                {"year": row.get("year"), "nav": parse_number(row.get("nav"))}
                for row in annual
                if parse_number(row.get("nav")) is not None
            ],
            "annual_profit_mn": [
                {"year": row.get("year"), "profit_mn": parse_number(row.get("profit"))}
                for row in annual
                if parse_number(row.get("profit")) is not None
            ],
            "dividends": dividends,
        },
        "units": UNITS,
        "source": {
            "provider": "Dhaka Stock Exchange",
            "url": source_url,
            "fetched_at": fetched_at,
        },
    }


def wants_fundamentals(asset_type: str | None, code: str) -> bool:
    if re.fullmatch(r"TB\d.*", code or ""):
        return False
    if not asset_type:
        return True
    return asset_type in FUNDAMENTAL_ASSET_TYPES


def company_row(
    *,
    code: str,
    live: dict[str, Any] | None = None,
    quote: dict[str, Any] | None = None,
    fundamentals: dict[str, Any] | None = None,
    price_first: str | None = None,
    price_last: str | None = None,
    price_rows: int = 0,
) -> dict[str, Any]:
    """One master-list row. Company-page fields override the live board when present."""
    live = live or {}
    quote = quote or {}
    market = (fundamentals or {}).get("market_snapshot") or {}
    profile = fundamentals or {}

    def pick(*values: Any) -> Any:
        for value in values:
            if value is None:
                continue
            if isinstance(value, str) and not value.strip():
                continue
            return value
        return None

    face = pick(profile.get("face_value"), None)
    paid = pick(profile.get("paid_up_capital"), None)
    shares = profile.get("shares_outstanding")
    if shares is None:
        shares = shares_outstanding(paid, face)

    return {
        "code": code,
        "name": pick(profile.get("name"), live.get("name")),
        "sector": pick(profile.get("sector"), live.get("sector"), quote.get("sector")),
        "category": pick(profile.get("category"), live.get("category"), quote.get("category")),
        "board": pick(profile.get("board"), live.get("board"), quote.get("board")),
        "asset_type": quote.get("assetType") or "",
        "instrument_type": pick(profile.get("instrument_type"), quote.get("assetType")),
        "listing_year": profile.get("listing_year"),
        "isin": profile.get("isin") or "",
        "scrip_code": profile.get("scrip_code"),
        "face_value": face,
        "market_lot": profile.get("market_lot"),
        "paid_up_capital": paid,
        "authorized_capital": profile.get("authorized_capital"),
        "shares_outstanding": shares,
        "market_cap": pick(profile.get("market_cap"), live.get("marketCap")),
        "free_float_pct": profile.get("free_float_pct"),
        "price": pick(market.get("price"), live.get("price"), quote.get("ltp"), quote.get("close")),
        "prev_close": pick(market.get("prev_close"), quote.get("ycp")),
        "week52_low": market.get("week52_low"),
        "week52_high": market.get("week52_high"),
        "pe": pick(market.get("pe"), live.get("pe")),
        "eps": market.get("eps"),
        "nav": market.get("nav"),
        "dividend_yield": pick(market.get("dividend_yield"), live.get("dividendYield")),
        "year_end": profile.get("year_end") or "",
        "on_live_board": "yes" if live else "no",
        "price_first": price_first or "",
        "price_last": price_last or "",
        "price_rows": price_rows,
        "fundamentals": "yes" if fundamentals else "no",
    }


def median_date(values: list[str]) -> str | None:
    days = sorted(value for value in values if value)
    if not days:
        return None
    return days[(len(days) - 1) // 2]
