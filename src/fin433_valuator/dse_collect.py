"""Collect the DSE listed universe: master list, day-end prices, and fundamentals.

Valuation is intentionally not run. The command only writes files under the
output directory and is safe to re-run: existing price files are extended, and
company pages are skipped until they are older than the freshness window.
"""

from __future__ import annotations

import json
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from fin433_valuator.dse_parse import (
    ARCHIVE_PROBE_START,
    COMPANY_COLUMNS,
    DHAKA,
    code_filename,
    company_row,
    dhaka_now_iso,
    dhaka_today,
    incremental_start,
    median_date,
    merge_price_rows,
    normalize_company,
    parse_company_html,
    parse_day_end_payload,
    parse_number,
    price_bounds,
    read_price_csv,
    wants_fundamentals,
    write_companies_csv,
    write_price_csv,
)


USER_AGENT = "fin433-valuator/0.1 (FIN433 academic research; public DSE pages)"
BASE_URL = "https://dse.com.bd/"
DAY_END_PATH = "api/live/data-archive/day-end"
INSTRUMENTS_PATH = "api/live/data-archive/instruments"
COMPANIES_PATH = "api/live/companies"
PRICES_PATH = "api/live/prices"

Log = Callable[[str], None]


class DseHttpError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class RateLimiter:
    def __init__(self, interval_s: float) -> None:
        self.interval_s = max(0.0, interval_s)
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            delay = max(0.0, self._next - now)
            self._next = max(now, self._next) + self.interval_s
        if delay:
            time.sleep(delay)


class DseClient:
    """Polite JSON/HTML client for dse.com.bd. One shared rate limit, with retries."""

    def __init__(
        self,
        *,
        sleep_s: float = 0.4,
        retries: int = 4,
        timeout: float = 40.0,
        base_url: str = BASE_URL,
    ) -> None:
        self.retries = retries
        self.timeout = timeout
        self.base_url = base_url if base_url.endswith("/") else base_url + "/"
        self._limiter = RateLimiter(sleep_s)
        self._ssl = ssl.create_default_context()

    def get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        body = self._get(path, params, accept="application/json")
        try:
            return json.loads(body.decode("utf-8"))
        except ValueError as exc:
            raise DseHttpError(f"Invalid JSON from {path}") from exc

    def get_text(self, path: str) -> str:
        return self._get(path, None, accept="text/html").decode("utf-8", "replace")

    def _get(self, path: str, params: dict[str, Any] | None, *, accept: str) -> bytes:
        url = urllib.parse.urljoin(self.base_url, path)
        if params:
            query = urllib.parse.urlencode({key: value for key, value in params.items() if value is not None})
            url = f"{url}?{query}"
        last_error: Exception | None = None
        for attempt in range(self.retries):
            self._limiter.wait()
            request = urllib.request.Request(
                url,
                headers={"User-Agent": USER_AGENT, "Accept": accept},
            )
            try:
                with urllib.request.urlopen(request, context=self._ssl, timeout=self.timeout) as response:
                    return response.read()
            except urllib.error.HTTPError as exc:
                last_error = exc
                try:
                    exc.read()
                except Exception:
                    pass
                finally:
                    exc.close()
                if exc.code == 404 or 400 <= exc.code < 500 and exc.code != 429:
                    raise DseHttpError(f"HTTP {exc.code} for {url}", status=exc.code) from exc
                time.sleep(min(8.0, 1.5 ** attempt))
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = exc
                time.sleep(min(8.0, 1.5 ** attempt))
        raise DseHttpError(f"Failed to fetch {url}: {last_error}")


@dataclass
class CollectResult:
    out_dir: Path
    summary: dict[str, Any]
    failures: list[dict[str, str]] = field(default_factory=list)


def _log_default(message: str) -> None:
    print(message)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _fundamentals_fresh(path: Path, max_age_days: int, today: str) -> bool:
    document = _read_json(path)
    if not document:
        return False
    fetched = ((document.get("source") or {}).get("fetched_at")) or ""
    try:
        stamp = datetime.fromisoformat(fetched)
    except ValueError:
        return False
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=DHAKA)
    age = datetime.fromisoformat(today).replace(tzinfo=DHAKA) - stamp.astimezone(DHAKA)
    return age <= timedelta(days=max_age_days)


def _fetch_day_end(client: DseClient, code: str, start: str, end: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    page = 1
    while page <= 40:
        payload = client.get_json(
            DAY_END_PATH,
            {"from": start, "to": end, "inst": code, "page": page},
        )
        if not isinstance(payload, dict):
            raise DseHttpError(f"Unexpected day-end payload for {code}")
        batch = parse_day_end_payload(payload)
        rows.extend(batch)
        total = payload.get("total")
        size = payload.get("pageSize") or 500
        if not batch:
            break
        if isinstance(total, int) and len(rows) >= total:
            break
        if len(batch) < int(size):
            break
        page += 1
    return merge_price_rows(rows)


def _load_universe(client: DseClient) -> tuple[list[str], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    instruments_payload = client.get_json(INSTRUMENTS_PATH)
    companies_payload = client.get_json(COMPANIES_PATH)
    prices_payload = client.get_json(PRICES_PATH)
    instruments = list((instruments_payload or {}).get("instruments") or [])
    live_rows = (companies_payload or {}).get("rows") or []
    live = {str(row["code"]).upper(): row for row in live_rows if isinstance(row, dict) and row.get("code")}
    columns = (prices_payload or {}).get("cols") or []
    quotes: dict[str, dict[str, Any]] = {}
    for values in (prices_payload or {}).get("rows") or []:
        if not isinstance(values, list) or len(values) != len(columns):
            continue
        row = dict(zip(columns, values))
        code = str(row.get("code") or "").upper()
        if code:
            quotes[code] = row
    codes = sorted(set(instruments) | set(live) | set(quotes))
    return codes, live, quotes


def _price_path(out_dir: Path, code: str) -> Path:
    return out_dir / "prices" / f"{code_filename(code)}.csv"


def _fund_path(out_dir: Path, code: str) -> Path:
    return out_dir / "fundamentals" / f"{code_filename(code)}.json"


def _write_price_file(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(write_price_csv(rows), encoding="utf-8")


def _write_fund_file(path: Path, document: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _update_prices(
    client: DseClient,
    out_dir: Path,
    code: str,
    today: str,
) -> tuple[list[dict[str, Any]], str | None]:
    path = _price_path(out_dir, code)
    existing: list[dict[str, Any]] = []
    if path.is_file():
        existing = read_price_csv(path.read_text(encoding="utf-8"))
    _first, last = price_bounds(existing)
    # Header-only files are retried over a short recent window, not the full archive.
    if path.is_file() and not existing:
        start = (datetime.fromisoformat(today) - timedelta(days=14)).date().isoformat()
    else:
        start = incremental_start(last)
    if start > today:
        return existing, None
    fetched = _fetch_day_end(client, code, start, today)
    merged = merge_price_rows(existing, fetched)
    _write_price_file(path, merged)
    return merged, None


def _update_fundamentals(
    client: DseClient,
    out_dir: Path,
    code: str,
    *,
    today: str,
    fetched_at: str,
    refresh: bool,
    max_age_days: int,
) -> tuple[dict[str, Any] | None, str | None]:
    path = _fund_path(out_dir, code)
    if path.is_file() and not refresh and _fundamentals_fresh(path, max_age_days, today):
        return _read_json(path), None
    page_path = "company/" + urllib.parse.quote(code, safe="")
    try:
        html = client.get_text(page_path)
        raw = parse_company_html(html, code)
    except DseHttpError as exc:
        if exc.status == 404 and path.is_file():
            return _read_json(path), None
        raise
    document = normalize_company(
        raw,
        fetched_at=fetched_at,
        source_url=urllib.parse.urljoin(BASE_URL, page_path),
    )
    _write_fund_file(path, document)
    return document, None


def collect_dse(
    out_dir: Path,
    *,
    client: DseClient | Any,
    codes: list[str] | None = None,
    include_prices: bool = True,
    include_fundamentals: bool = True,
    refresh_fundamentals: bool = False,
    fundamentals_max_age_days: int = 7,
    limit: int = 0,
    workers: int = 2,
    log: Log | None = None,
    today: str | None = None,
) -> CollectResult:
    """Fetch the universe and write ``companies.csv``, ``prices/``, and ``fundamentals/``."""
    logger = log or _log_default
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    session_day = today or dhaka_today()
    fetched_at = dhaka_now_iso()

    all_codes, live, quotes = _load_universe(client)
    selected = [code.strip().upper() for code in codes if code.strip()] if codes else list(all_codes)
    # Keep unknown explicit codes so a typo is reported instead of silently dropped.
    if codes:
        known = set(all_codes)
        selected = [code for code in selected if code in known] + [code for code in selected if code not in known]
    if limit and limit > 0:
        selected = selected[:limit]

    logger(
        f"Universe: archive/live union {len(all_codes)} codes; "
        f"this run {len(selected)} (live board {len(live)}, quotes {len(quotes)})"
    )

    failures: list[dict[str, str]] = []
    failure_lock = threading.Lock()
    fundamentals_by_code: dict[str, dict[str, Any]] = {}
    prices_by_code: dict[str, list[dict[str, Any]]] = {}

    def record_failure(code: str, stage: str, exc: Exception) -> None:
        message = str(exc).replace("\n", " ")[:300]
        with failure_lock:
            failures.append({"code": code, "stage": stage, "error": message})
        logger(f"  fail {stage} {code}: {message}")

    def work(code: str) -> None:
        if include_prices:
            try:
                rows, _error = _update_prices(client, out_dir, code, session_day)
                prices_by_code[code] = rows
            except Exception as exc:
                record_failure(code, "prices", exc)
                path = _price_path(out_dir, code)
                if path.is_file():
                    prices_by_code[code] = read_price_csv(path.read_text(encoding="utf-8"))
        elif _price_path(out_dir, code).is_file():
            prices_by_code[code] = read_price_csv(_price_path(out_dir, code).read_text(encoding="utf-8"))

        asset = (quotes.get(code) or {}).get("assetType") or ""
        if include_fundamentals and wants_fundamentals(asset, code):
            try:
                document, _error = _update_fundamentals(
                    client,
                    out_dir,
                    code,
                    today=session_day,
                    fetched_at=fetched_at,
                    refresh=refresh_fundamentals,
                    max_age_days=fundamentals_max_age_days,
                )
                if document:
                    fundamentals_by_code[code] = document
            except Exception as exc:
                record_failure(code, "fundamentals", exc)
                existing = _read_json(_fund_path(out_dir, code))
                if existing:
                    fundamentals_by_code[code] = existing
        else:
            existing = _read_json(_fund_path(out_dir, code))
            if existing:
                fundamentals_by_code[code] = existing

    worker_count = max(1, workers)
    if worker_count == 1 or len(selected) <= 1:
        for index, code in enumerate(selected, start=1):
            work(code)
            if index % 25 == 0 or index == len(selected):
                logger(f"  progress {index}/{len(selected)}")
    else:
        done = 0
        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            futures = [pool.submit(work, code) for code in selected]
            for future in as_completed(futures):
                future.result()
                done += 1
                if done % 25 == 0 or done == len(selected):
                    logger(f"  progress {done}/{len(selected)}")

    # Master list covers the full universe when this run is unfiltered, so a
    # one-code refresh does not replace companies.csv with a single row.
    master_codes = selected if codes else all_codes
    if codes and (out_dir / "companies.csv").is_file():
        # Preserve rows for codes this invocation did not touch.
        previous = _read_companies(out_dir / "companies.csv")
    else:
        previous = {}

    rows_out: list[dict[str, Any]] = []
    for code in master_codes:
        price_rows = prices_by_code.get(code)
        if price_rows is None and _price_path(out_dir, code).is_file():
            price_rows = read_price_csv(_price_path(out_dir, code).read_text(encoding="utf-8"))
        price_rows = price_rows or []
        first, last = price_bounds(price_rows)
        fundamentals = fundamentals_by_code.get(code)
        if fundamentals is None:
            fundamentals = _read_json(_fund_path(out_dir, code))
        built = company_row(
            code=code,
            live=live.get(code),
            quote=quotes.get(code),
            fundamentals=fundamentals,
            price_first=first,
            price_last=last,
            price_rows=len(price_rows),
        )
        if codes and code not in selected and code in previous:
            built = previous[code]
        rows_out.append(built)

    if codes:
        seen = {row["code"] for row in rows_out}
        for code, row in previous.items():
            if code not in seen:
                rows_out.append(row)
    rows_out.sort(key=lambda row: row["code"])
    (out_dir / "companies.csv").write_text(write_companies_csv(rows_out), encoding="utf-8")

    summary = _summarize(
        rows_out,
        failures=failures,
        fetched_at=fetched_at,
        session_day=session_day,
        universe_codes=len(all_codes),
        live_companies=len(live),
        selected=len(selected),
        fundamental_stats=_scan_fundamentals(out_dir, [row["code"] for row in rows_out]),
    )
    (out_dir / "collection.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    logger(
        "Done: "
        f"companies={summary['companies_listed']} "
        f"price_files={summary['prices']['symbols_with_rows']} "
        f"earliest={summary['prices']['earliest']} "
        f"latest={summary['prices']['latest']} "
        f"fundamentals={summary['fundamentals']['symbols']} "
        f"failures={len(failures)}"
    )
    return CollectResult(out_dir=out_dir, summary=summary, failures=failures)


def _read_companies(path: Path) -> dict[str, dict[str, Any]]:
    import csv

    rows: dict[str, dict[str, Any]] = {}
    with path.open(encoding="utf-8", newline="") as handle:
        for raw in csv.DictReader(handle):
            code = (raw.get("code") or "").strip().upper()
            if not code:
                continue
            row = {column: raw.get(column, "") for column in COMPANY_COLUMNS}
            row["code"] = code
            rows[code] = row
    return rows


def _scan_fundamentals(out_dir: Path, codes: list[str]) -> dict[str, Any]:
    with_annual = 0
    with_dividends = 0
    with_eps = 0
    with_nav = 0
    years: list[int] = []
    annual_counts: list[int] = []
    for code in codes:
        document = _read_json(_fund_path(out_dir, code))
        if not document:
            continue
        annual = document.get("annual_financials") or []
        dividends = document.get("dividends") or []
        if annual:
            with_annual += 1
            annual_counts.append(len(annual))
            for row in annual:
                year = parse_number((row or {}).get("year"))
                if year is not None:
                    years.append(int(year))
        if dividends:
            with_dividends += 1
        if any(parse_number((row or {}).get("epsBasic")) is not None for row in annual):
            with_eps += 1
        if any(parse_number((row or {}).get("nav")) is not None for row in annual):
            with_nav += 1
    annual_counts.sort()
    median_rows = annual_counts[(len(annual_counts) - 1) // 2] if annual_counts else None
    return {
        "with_annual_financials": with_annual,
        "with_dividends": with_dividends,
        "with_eps": with_eps,
        "with_nav": with_nav,
        "annual_year_min": min(years) if years else None,
        "annual_year_max": max(years) if years else None,
        "median_annual_rows": median_rows,
    }


def _summarize(
    rows: list[dict[str, Any]],
    *,
    failures: list[dict[str, str]],
    fetched_at: str,
    session_day: str,
    universe_codes: int,
    live_companies: int,
    selected: int,
    fundamental_stats: dict[str, Any],
) -> dict[str, Any]:
    with_rows = [row for row in rows if int(row.get("price_rows") or 0) > 0]
    firsts = [str(row.get("price_first") or "") for row in with_rows]
    lasts = [str(row.get("price_last") or "") for row in with_rows]
    fundamental_rows = [row for row in rows if row.get("fundamentals") == "yes"]
    by_asset: dict[str, int] = {}
    by_sector: dict[str, int] = {}
    for row in rows:
        asset = row.get("asset_type") or "unknown"
        sector = row.get("sector") or "unknown"
        by_asset[asset] = by_asset.get(asset, 0) + 1
        by_sector[sector] = by_sector.get(sector, 0) + 1
    price_failures = [item for item in failures if item["stage"] == "prices"]
    fund_failures = [item for item in failures if item["stage"] == "fundamentals"]
    earliest = min(firsts) if firsts else None
    return {
        "fetched_at": fetched_at,
        "session_day": session_day,
        "source": BASE_URL,
        "price_probe_start": ARCHIVE_PROBE_START,
        "companies_listed": len(rows),
        "universe_codes": universe_codes,
        "live_board": live_companies,
        "selected_this_run": selected,
        "on_live_board": sum(1 for row in rows if row.get("on_live_board") == "yes"),
        "asset_types": dict(sorted(by_asset.items())),
        "sectors": dict(sorted(by_sector.items())),
        "prices": {
            "symbols_with_rows": len(with_rows),
            "symbols_empty": sum(1 for row in rows if int(row.get("price_rows") or 0) == 0),
            "rows": sum(int(row.get("price_rows") or 0) for row in rows),
            "earliest": earliest,
            "latest": max(lasts) if lasts else None,
            "median_symbol_start": median_date(firsts),
            "symbols_starting_on_earliest": sum(1 for day in firsts if day == earliest),
            "failed": len(price_failures),
        },
        "fundamentals": {
            "symbols": len(fundamental_rows),
            "failed": len(fund_failures),
            **fundamental_stats,
        },
        "failures": failures,
        "notes": [
            "Prices come from the dse.com.bd day-end archive. A wide lookback is requested; the archive itself currently starts on 2024-12-08.",
            "old.dsebd.org exposes the same archive window (date picker minimum 2024-12-07) and was not used as a second source.",
            "Fundamentals are the company-page figures (capital, EPS, NAV, P/E, dividends, annual profit). They are not full financial statements.",
            "This dataset does not run a valuation.",
        ],
    }


def parse_code_list(text: str | None) -> list[str] | None:
    if not text or not text.strip():
        return None
    return [part.strip().upper() for part in text.split(",") if part.strip()]
