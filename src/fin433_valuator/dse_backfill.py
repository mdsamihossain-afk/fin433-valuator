"""Backfill DSE prices from Amarstock's public per-session EOD file.

The official dse.com.bd archive starts on 2024-12-08. Amarstock publishes an
unadjusted end-of-day CSV for any session from 1999-01-03, one file for the
whole market. Those bars are merged under the existing per-symbol price files.
Official DSE rows are kept when both sources have the same session.
"""

from __future__ import annotations

import csv
import json
import ssl
import time
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

from fin433_valuator.dse_parse import (
    COMPANY_COLUMNS,
    code_filename,
    merge_price_rows,
    parse_amarstock_eod,
    price_bounds,
    read_price_csv,
    write_companies_csv,
    write_price_csv,
)

USER_AGENT = "fin433-valuator/0.1 (FIN433 academic research; public DSE EOD)"
AMARSTOCK_PAGE = "https://www.amarstock.com/csv-data-download"
AMARSTOCK_POST = "https://www.amarstock.com/data/download/CSV"
# First session the public file actually contains. Earlier dates return a header only.
AMARSTOCK_FIRST = "1999-01-03"
# Day before the official dse.com.bd archive floor.
AMARSTOCK_LAST = "2024-12-07"

Log = Callable[[str], None]
FetchDay = Callable[[str], str]


class AmarstockClient:
    """POST the public EOD form. The page's antiforgery token is refreshed as needed."""

    def __init__(self, sleep_s: float = 0.45, timeout: float = 45.0) -> None:
        self.sleep_s = sleep_s
        self.timeout = timeout
        self._ssl = ssl.create_default_context()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(),
            urllib.request.HTTPSHandler(context=self._ssl),
        )
        self._token = ""
        self._uses = 0
        self._next = 0.0

    def fetch_day(self, day: str) -> str:
        last_error: Exception | None = None
        for attempt in range(4):
            self._wait()
            if not self._token or self._uses >= 120:
                self._refresh_token()
            try:
                body = self._post(day)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = exc
                self._token = ""
                time.sleep(min(8.0, 1.5 ** attempt))
                continue
            if body.lstrip("\ufeff").startswith("Date,"):
                self._uses += 1
                return body
            last_error = RuntimeError("Amarstock did not return a CSV")
            self._token = ""
            time.sleep(min(8.0, 1.5 ** attempt))
        raise RuntimeError(f"Amarstock EOD failed for {day}: {last_error}")

    def _wait(self) -> None:
        now = time.monotonic()
        delay = self._next - now
        if delay > 0:
            time.sleep(delay)
        self._next = time.monotonic() + self.sleep_s

    def _refresh_token(self) -> None:
        request = urllib.request.Request(AMARSTOCK_PAGE, headers={"User-Agent": USER_AGENT})
        with self._opener.open(request, timeout=self.timeout) as response:
            html = response.read().decode("utf-8", "replace")
        marker = 'name="__RequestVerificationToken" type="hidden" value="'
        start = html.find(marker)
        if start < 0:
            raise RuntimeError("Amarstock download page did not include a form token")
        start += len(marker)
        end = html.find('"', start)
        self._token = html[start:end]
        self._uses = 0

    def _post(self, day: str) -> str:
        payload = urllib.parse.urlencode(
            {
                "__RequestVerificationToken": self._token,
                "QuotesType": "0",  # unadjusted, so closes match the exchange print
                "date": day,
            }
        ).encode()
        request = urllib.request.Request(
            AMARSTOCK_POST,
            data=payload,
            headers={
                "User-Agent": USER_AGENT,
                "Content-Type": "application/x-www-form-urlencoded",
                "Referer": AMARSTOCK_PAGE,
                "Accept": "text/csv,*/*",
            },
        )
        with self._opener.open(request, timeout=self.timeout) as response:
            return response.read().decode("utf-8", "replace")


def _sessions(start: str, end: str):
    day = date.fromisoformat(start)
    last = date.fromisoformat(end)
    while day <= last:
        if day.weekday() not in (4, 5):  # DSE is closed Friday and Saturday
            yield day.isoformat()
        day += timedelta(days=1)


def _state_path(out_dir: Path) -> Path:
    return out_dir / "amarstock_backfill.json"


def _load_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"completed": [], "failed": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"completed": [], "failed": []}
    if not isinstance(data, dict):
        return {"completed": [], "failed": []}
    data.setdefault("completed", [])
    data.setdefault("failed", [])
    return data


def _price_path(out_dir: Path, code: str) -> Path:
    return out_dir / "prices" / f"{code_filename(code)}.csv"


def _load_prices(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return read_price_csv(path.read_text(encoding="utf-8"))


def _write_prices(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(write_price_csv(rows), encoding="utf-8")


def _universe(out_dir: Path, codes: list[str] | None) -> set[str]:
    master = out_dir / "companies.csv"
    if codes:
        return {code.strip().upper() for code in codes if code.strip()}
    if not master.is_file():
        raise FileNotFoundError(f"No company list at {master}. Run fetch-dse first.")
    found: set[str] = set()
    with master.open(encoding="utf-8", newline="") as handle:
        for raw in csv.DictReader(handle):
            code = (raw.get("code") or "").strip().upper()
            if code:
                found.add(code)
    return found


def _read_company_rows(out_dir: Path) -> dict[str, dict[str, Any]]:
    master = out_dir / "companies.csv"
    rows: dict[str, dict[str, Any]] = {}
    if not master.is_file():
        return rows
    with master.open(encoding="utf-8", newline="") as handle:
        for raw in csv.DictReader(handle):
            code = (raw.get("code") or "").strip().upper()
            if not code:
                continue
            rows[code] = {column: raw.get(column, "") for column in COMPANY_COLUMNS}
            rows[code]["code"] = code
    return rows


def _refresh_company_bounds(out_dir: Path, universe: set[str]) -> dict[str, Any]:
    """Rewrite price_first, price_last, and price_rows from the files on disk."""
    master = out_dir / "companies.csv"
    rows: list[dict[str, Any]] = []
    if master.is_file():
        with master.open(encoding="utf-8", newline="") as handle:
            for raw in csv.DictReader(handle):
                rows.append({column: raw.get(column, "") for column in COMPANY_COLUMNS})
    known = {row["code"] for row in rows}
    firsts: list[str] = []
    total = 0
    with_rows = 0
    for code in sorted(universe):
        series = _load_prices(_price_path(out_dir, code))
        first, last = price_bounds(series)
        if code not in known:
            rows.append({column: "" for column in COMPANY_COLUMNS})
            rows[-1]["code"] = code
        row = next(item for item in rows if item["code"] == code)
        row["price_first"] = first or ""
        row["price_last"] = last or ""
        row["price_rows"] = str(len(series))
        if series:
            with_rows += 1
            total += len(series)
            if first:
                firsts.append(first)
    rows.sort(key=lambda item: item["code"])
    master.write_text(write_companies_csv(rows), encoding="utf-8")
    firsts_sorted = sorted(firsts)
    return {
        "symbols_with_rows": with_rows,
        "rows": total,
        "earliest": firsts_sorted[0] if firsts_sorted else None,
        "median_symbol_start": firsts_sorted[(len(firsts_sorted) - 1) // 2] if firsts_sorted else None,
        "symbols_starting_on_1999_01_03": sum(1 for day in firsts if day == AMARSTOCK_FIRST),
    }


def backfill_amarstock(
    out_dir: Path,
    *,
    start: str = AMARSTOCK_FIRST,
    end: str = AMARSTOCK_LAST,
    sleep_s: float = 0.45,
    codes: list[str] | None = None,
    fetch: FetchDay | None = None,
    log: Log | None = None,
) -> dict[str, Any]:
    """Download Amarstock sessions in ``[start, end]`` and merge them into ``prices/``."""
    logger = log or print
    out_dir = Path(out_dir)
    universe = _universe(out_dir, codes)
    state_path = _state_path(out_dir)
    state = _load_state(state_path)
    # A one-code run must not mark a session done for the whole universe.
    record_complete = codes is None
    completed = set(state.get("completed") or []) if record_complete else set()
    failed: list[dict[str, str]] = []
    client_fetch = fetch or AmarstockClient(sleep_s=sleep_s).fetch_day

    pending = [day for day in _sessions(start, end) if day not in completed]
    logger(f"Amarstock backfill {start}..{end}: {len(pending)} sessions left, {len(universe)} symbols")

    cache: dict[str, list[dict[str, Any]]] = {}
    dirty: set[str] = set()
    added = 0
    month = ""
    master_rows = _read_company_rows(out_dir)

    def flush(through: str | None) -> None:
        for code in sorted(dirty):
            series = cache[code]
            _write_prices(_price_path(out_dir, code), series)
            first, last = price_bounds(series)
            row = master_rows.get(code)
            if row is None:
                row = {column: "" for column in COMPANY_COLUMNS}
                row["code"] = code
                master_rows[code] = row
            row["price_first"] = first or ""
            row["price_last"] = last or ""
            row["price_rows"] = str(len(series))
        dirty.clear()
        if master_rows:
            ordered = [master_rows[code] for code in sorted(master_rows)]
            (out_dir / "companies.csv").write_text(write_companies_csv(ordered), encoding="utf-8")
        state["source"] = AMARSTOCK_PAGE
        state["adjusted"] = False
        state["archive_first"] = AMARSTOCK_FIRST
        if record_complete:
            state["completed"] = sorted(completed)
        state["failed"] = failed
        state["last_flushed"] = through
        state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        cache.clear()

    for index, day in enumerate(pending, start=1):
        try:
            text = client_fetch(day)
            parsed = parse_amarstock_eod(text)
        except Exception as exc:
            failed.append({"date": day, "error": str(exc).replace("\n", " ")[:200]})
            logger(f"  fail {day}: {exc}")
            continue
        for row in parsed:
            code = row.pop("code")
            if code not in universe:
                continue
            if code not in cache:
                cache[code] = _load_prices(_price_path(out_dir, code))
            before = len(cache[code])
            cache[code] = merge_price_rows(cache[code], [row])
            if len(cache[code]) != before:
                added += 1
                dirty.add(code)
        if record_complete:
            completed.add(day)
        current_month = day[:7]
        if month and current_month != month:
            flush(day)
            logger(f"  checkpoint {month} added_rows={added} done={len(completed)}")
        month = current_month
        if index % 100 == 0:
            logger(f"  progress {index}/{len(pending)} {day} added_rows={added}")

    flush(pending[-1] if pending else end)
    stats = _refresh_company_bounds(out_dir, universe)
    logger(
        "Amarstock backfill done: "
        f"added_rows={added} sessions={len(completed)} failed_days={len(failed)} "
        f"earliest={stats.get('earliest')} rows={stats.get('rows')}"
    )
    stats["added_rows"] = added
    stats["sessions"] = len(completed)
    stats["failed_days"] = failed
    return stats
