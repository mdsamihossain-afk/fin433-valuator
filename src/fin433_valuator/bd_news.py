"""Bangladeshi news context for DSE decision-grade runs.

Collects company-relevant news from Bangladesh-only sources over the last
12 months, summarizes themes/sentiment, and returns a qualitative sidecar.

Never invents articles. Soft-fails when a BD source blocks (Reddit-style).
Does not mutate WACC / IV / standards.decision_grade.
"""

from __future__ import annotations

import csv
import json
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from pathlib import Path
from typing import Any, Callable


USER_AGENT = "fin433-valuator/0.2 (BD news context; FIN433 academic research)"
DSE_NEWS_URL = "https://www.dse.com.bd/api/live/news"
WINDOW_DAYS = 365

# Strict allowlist — never pull content from foreign wires/Yahoo/global aggregators.
BD_SOURCE_HOSTS = frozenset(
    {
        "dse.com.bd",
        "www.dse.com.bd",
        "tbsnews.net",
        "www.tbsnews.net",
        "thedailystar.net",
        "www.thedailystar.net",
        "bdnews24.com",
        "www.bdnews24.com",
        "sharebazarnews.com",
        "www.sharebazarnews.com",
        "today.thefinancialexpress.com.bd",
        "thefinancialexpress.com.bd",
        "www.thefinancialexpress.com.bd",
        "dhakatribune.com",
        "www.dhakatribune.com",
    }
)

TBS_RSS = (
    "https://www.tbsnews.net/economy/stocks/rss.xml",
    "https://www.tbsnews.net/rss.xml",
)
DAILY_STAR_RSS = (
    "https://www.thedailystar.net/taxonomy/term/283281/rss.xml",  # stocks
    "https://www.thedailystar.net/taxonomy/term/2/rss.xml",  # business
)

POSITIVE_WORDS = frozenset(
    {
        "profit",
        "growth",
        "rally",
        "surge",
        "gain",
        "gains",
        "rise",
        "rises",
        "rising",
        "boost",
        "expand",
        "expansion",
        "dividend",
        "buy",
        "upgrade",
        "record",
        "strong",
        "improve",
        "improved",
        "improvement",
        "approval",
        "approved",
        "award",
        "partnership",
        "resumption",
        "bullish",
        "outperform",
        "beat",
        "higher",
    }
)
NEGATIVE_WORDS = frozenset(
    {
        "loss",
        "losses",
        "fall",
        "falls",
        "falling",
        "drop",
        "drops",
        "decline",
        "declines",
        "slump",
        "crash",
        "fire",
        "probe",
        "fraud",
        "scam",
        "penalty",
        "fine",
        "suspend",
        "suspension",
        "halt",
        "default",
        "weak",
        "cut",
        "downgrade",
        "lawsuit",
        "litigation",
        "warning",
        "risk",
        "risks",
        "concern",
        "concerns",
        "bearish",
        "lower",
        "shortage",
    }
)

THEME_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("dividends_corporate_actions", ("dividend", "record date", "agm", "egm", "bonus", "rights")),
    ("insider_sponsor_trades", ("director", "sponsor", "buy confirmation", "sale confirmation", "insider")),
    ("credit_rating", ("credit rating", "rating")),
    ("earnings_results", ("eps", "profit", "q1", "q2", "q3", "q4", "half-yearly", "annual", "earnings")),
    ("regulatory_exchange", ("bsec", "dse news", "suspension", "resumption", "spot news", "board meeting")),
    ("operations_incidents", ("fire", "factory", "plant", "shutdown", "accident")),
    ("market_trading", ("turnover", "index", "rally", "slump", "shares", "trading")),
]

Log = Callable[[str], None]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _host_allowed(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:
        return False
    if host in BD_SOURCE_HOSTS:
        return True
    # Allow bare subdomain matches under known BD roots
    return any(host.endswith("." + h) for h in ("dse.com.bd", "tbsnews.net", "thedailystar.net", "bdnews24.com"))


def _fetch_bytes(url: str, *, timeout: float, accept: str) -> bytes:
    if not _host_allowed(url):
        raise ValueError(f"Refusing non-Bangladeshi news host: {url}")
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": accept,
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    context = ssl.create_default_context()
    with urllib.request.urlopen(req, context=context, timeout=timeout) as resp:
        return resp.read()


def _fetch_json(url: str, *, timeout: float) -> Any:
    raw = _fetch_bytes(url, timeout=timeout, accept="application/json")
    return json.loads(raw.decode("utf-8"))


def _fetch_text(url: str, *, timeout: float) -> str:
    raw = _fetch_bytes(
        url,
        timeout=timeout,
        accept="application/rss+xml,application/xml,text/xml,text/html;q=0.9,*/*;q=0.8",
    )
    return raw.decode("utf-8", errors="replace")


def _parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            if fmt.endswith("%z") or fmt.endswith("Z"):
                return datetime.strptime(text.replace("Z", "+0000"), fmt.replace("Z", "%z")).date()
            return datetime.strptime(text[:10], "%Y-%m-%d").date()
        except ValueError:
            continue
    try:
        return parsedate_to_datetime(text).date()
    except (TypeError, ValueError, IndexError, OverflowError):
        pass
    # e.g. "09 Dec 2026"
    for fmt in ("%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def clean_text(text: str | None) -> str:
    cleaned = re.sub(r"<[^>]+>", " ", unescape(text or ""))
    return re.sub(r"\s+", " ", cleaned).strip()


def company_aliases(ticker: str, company_name: str | None = None) -> list[str]:
    """Build case-insensitive match tokens for a DSE issuer."""
    code = (ticker or "").strip().upper()
    aliases: list[str] = []
    if code:
        aliases.append(code)
        if code.endswith("PHARMA") and len(code) > 6:
            aliases.append(code.replace("PHARMA", ""))
    name = (company_name or "").strip()
    if name:
        aliases.append(name)
        # Drop common legal suffixes
        short = re.sub(
            r"\b(PLC\.?|Limited|Ltd\.?|Company|Co\.?)\b",
            "",
            name,
            flags=re.I,
        )
        short = re.sub(r"\s+", " ", short).strip(" .")
        if short and short.lower() not in {a.lower() for a in aliases}:
            aliases.append(short)
        # First two significant words often enough ("Square Pharmaceuticals")
        words = [w for w in re.split(r"\s+", short) if w]
        if len(words) >= 2:
            two = " ".join(words[:2])
            if two.lower() not in {a.lower() for a in aliases}:
                aliases.append(two)
    # Known short codes from fixtures
    if code == "SQURPHARMA":
        for extra in ("Square Pharma", "SQPH", "Square Pharmaceuticals"):
            if extra.lower() not in {a.lower() for a in aliases}:
                aliases.append(extra)
    if code == "ACMELAB":
        for extra in ("ACME Laboratories", "ACME Lab", "The ACME Laboratories"):
            if extra.lower() not in {a.lower() for a in aliases}:
                aliases.append(extra)
    # Dedupe preserving order
    out: list[str] = []
    seen: set[str] = set()
    for a in aliases:
        key = a.lower()
        if key and key not in seen:
            seen.add(key)
            out.append(a)
    return out


def load_dse_company_name(universe_dir: Path | None, ticker: str) -> str | None:
    if universe_dir is None:
        return None
    path = Path(universe_dir) / "companies.csv"
    if not path.is_file():
        return None
    code = ticker.strip().upper()
    with path.open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            if (row.get("code") or "").strip().upper() == code:
                return (row.get("name") or "").strip() or None
    return None


def _article_matches(text: str, aliases: list[str]) -> bool:
    hay = text.lower()
    for alias in aliases:
        token = alias.lower().strip()
        if not token:
            continue
        if " " in token or len(token) >= 5:
            if token in hay:
                return True
        else:
            # Short tickers: word-boundary-ish match
            if re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", hay):
                return True
    return False


def _normalize_article(
    *,
    source_id: str,
    source_name: str,
    title: str,
    url: str | None,
    published: date | None,
    summary: str | None,
    raw_type: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "source_id": source_id,
        "source_name": source_name,
        "title": title,
        "url": url,
        "published": published.isoformat() if published else None,
        "summary": (summary or "")[:500] or None,
        "type": raw_type,
        "extra": extra or {},
    }


def collect_dse_filings(
    ticker: str,
    *,
    window_start: date,
    window_end: date,
    timeout: float = 40.0,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Pull issuer filings/news from dse.com.bd (Bangladesh exchange)."""
    code = ticker.strip().upper()
    url = f"{DSE_NEWS_URL}?{urllib.parse.urlencode({'code': code})}"
    notes: list[str] = []
    try:
        payload = _fetch_json(url, timeout=timeout)
    except urllib.error.HTTPError as exc:
        return [], [f"dse_news soft-fail: HTTP {exc.code}"]
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError) as exc:
        return [], [f"dse_news soft-fail: {exc}"]

    rows = payload.get("rows") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return [], ["dse_news soft-fail: unexpected JSON shape"]

    articles: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        # Keep only this issuer (ignore EXCH / other codes if the API ignores ?code=).
        if (row.get("code") or "").strip().upper() != code:
            continue
        published = _parse_iso_date(row.get("filedAt")) or _parse_iso_date(row.get("date"))
        if published is None or published < window_start or published > window_end:
            continue
        title = clean_text(row.get("summary") or row.get("title") or "")
        body = clean_text(row.get("body") or "")
        if not title and not body:
            continue
        art_id = row.get("id")
        art_url = f"https://www.dse.com.bd/news" + (f"#{art_id}" if art_id else "")
        articles.append(
            _normalize_article(
                source_id="dse_news",
                source_name="Dhaka Stock Exchange (live news)",
                title=title or (body[:120] + ("…" if len(body) > 120 else "")),
                url=art_url,
                published=published,
                summary=body or title,
                raw_type=row.get("type"),
                extra={"id": art_id, "filedAt": row.get("filedAt")},
            )
        )
    if payload.get("truncated"):
        notes.append("dse_news: upstream marked truncated=true")
    return articles, notes


def _parse_rss_items(xml_text: str) -> list[dict[str, Any]]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    items: list[dict[str, Any]] = []
    for node in root.findall(".//item"):
        title = clean_text(node.findtext("title") or "")
        link = (node.findtext("link") or "").strip() or None
        pub = _parse_iso_date(node.findtext("pubDate"))
        desc = clean_text(node.findtext("description") or "")
        items.append({"title": title, "link": link, "published": pub, "summary": desc})
    return items


def collect_rss_filtered(
    *,
    source_id: str,
    source_name: str,
    feed_urls: tuple[str, ...],
    aliases: list[str],
    window_start: date,
    window_end: date,
    timeout: float = 25.0,
) -> tuple[list[dict[str, Any]], list[str], bool]:
    """Fetch BD RSS feeds and keep items matching company aliases in-window."""
    articles: list[dict[str, Any]] = []
    notes: list[str] = []
    any_ok = False
    errors: list[str] = []
    for feed in feed_urls:
        try:
            text = _fetch_text(feed, timeout=timeout)
            # HTML error pages are not RSS
            if "<rss" not in text[:500].lower() and "<rdf" not in text[:500].lower():
                errors.append(f"{source_id}: non-RSS response from {feed}")
                continue
            any_ok = True
            for item in _parse_rss_items(text):
                published = item.get("published")
                if not isinstance(published, date):
                    continue
                if published < window_start or published > window_end:
                    continue
                blob = f"{item.get('title') or ''} {item.get('summary') or ''}"
                if not _article_matches(blob, aliases):
                    continue
                link = item.get("link")
                if link and not _host_allowed(str(link)):
                    notes.append(f"{source_id}: skipped non-BD article link")
                    continue
                title = item.get("title") or ""
                if not title and link:
                    # Daily Star sometimes ships empty <title>; use URL slug, never invent prose
                    title = str(link).rstrip("/").split("/")[-1].replace("-", " ")
                if not title:
                    continue
                articles.append(
                    _normalize_article(
                        source_id=source_id,
                        source_name=source_name,
                        title=title,
                        url=link,
                        published=published,
                        summary=item.get("summary"),
                        raw_type="press",
                    )
                )
        except urllib.error.HTTPError as exc:
            errors.append(f"{source_id} soft-fail: {feed} HTTP {exc.code}")
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            errors.append(f"{source_id} soft-fail: {feed} {exc}")
    notes.extend(errors)
    return articles, notes, any_ok


def _dedupe_articles(articles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for art in articles:
        key = (art.get("url") or "").strip().lower()
        if not key:
            key = f"{art.get('source_id')}|{art.get('published')}|{(art.get('title') or '').lower()}"
        if key in seen:
            continue
        seen.add(key)
        out.append(art)
    out.sort(key=lambda a: a.get("published") or "", reverse=True)
    return out


def summarize_themes_and_sentiment(articles: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Heuristic themes + lexicon sentiment from real article text only."""
    theme_hits: dict[str, list[str]] = {name: [] for name, _ in THEME_RULES}
    pos = neg = 0
    for art in articles:
        blob = f"{art.get('title') or ''} {art.get('summary') or ''}".lower()
        raw_type = (art.get("type") or "").lower()
        title = art.get("title") or "(untitled)"
        for theme, needles in THEME_RULES:
            if any(n in blob for n in needles) or (theme == "dividends_corporate_actions" and "dividend" in raw_type):
                if title not in theme_hits[theme]:
                    theme_hits[theme].append(title)
        # Filing type hints
        if "dividend" in raw_type:
            if title not in theme_hits["dividends_corporate_actions"]:
                theme_hits["dividends_corporate_actions"].append(title)
        if "price sensitive" in raw_type and ("buy" in blob or "sale" in blob or "director" in blob):
            if title not in theme_hits["insider_sponsor_trades"]:
                theme_hits["insider_sponsor_trades"].append(title)

        tokens = re.findall(r"[a-z][a-z\-']+", blob)
        for tok in tokens:
            if tok in POSITIVE_WORDS:
                pos += 1
            if tok in NEGATIVE_WORDS:
                neg += 1

    themes: list[dict[str, Any]] = []
    for name, _ in THEME_RULES:
        examples = theme_hits[name][:5]
        if examples:
            themes.append(
                {
                    "id": name,
                    "label": name.replace("_", " "),
                    "article_count": len(theme_hits[name]),
                    "example_titles": examples,
                }
            )
    themes.sort(key=lambda t: t["article_count"], reverse=True)

    total = pos + neg
    if total == 0:
        label = "neutral"
        score = 0.0
    else:
        score = (pos - neg) / total
        if score >= 0.25:
            label = "positive"
        elif score <= -0.25:
            label = "negative"
        else:
            label = "mixed"
    sentiment = {
        "label": label,
        "score": round(score, 4),
        "positive_hits": pos,
        "negative_hits": neg,
        "method": "heuristic_lexicon_on_bd_headlines",
    }
    return themes, sentiment


def build_news_context(
    ticker: str,
    *,
    company_name: str | None = None,
    as_of: date | None = None,
    universe_dir: Path | None = None,
    timeout: float = 30.0,
    max_articles: int = 40,
    include_press_rss: bool = True,
) -> dict[str, Any]:
    """
    Gather BD-only news for one DSE ticker over the trailing 12 months.

    Soft-fails per source; never fabricates articles; never flips decision_grade.
    """
    code = (ticker or "").strip().upper()
    if not code:
        raise ValueError("ticker is required")

    resolved_name = company_name or load_dse_company_name(universe_dir, code)
    aliases = company_aliases(code, resolved_name)
    end = as_of or date.today()
    start = end - timedelta(days=WINDOW_DAYS)
    as_of_utc = _utc_now_iso()

    soft_fail_notes: list[str] = []
    sources_attempted: list[str] = ["dse_news"]
    sources_ok: list[str] = []
    all_articles: list[dict[str, Any]] = []

    dse_arts, dse_notes = collect_dse_filings(
        code, window_start=start, window_end=end, timeout=timeout
    )
    soft_fail_notes.extend(dse_notes)
    dse_failed = any(n.startswith("dse_news soft-fail") for n in dse_notes)
    if not dse_failed:
        sources_ok.append("dse_news")
        all_articles.extend(dse_arts)

    if include_press_rss:
        for source_id, source_name, feeds in (
            ("tbs_rss", "The Business Standard (RSS)", TBS_RSS),
            ("daily_star_rss", "The Daily Star (RSS)", DAILY_STAR_RSS),
        ):
            sources_attempted.append(source_id)
            arts, notes, ok = collect_rss_filtered(
                source_id=source_id,
                source_name=source_name,
                feed_urls=feeds,
                aliases=aliases,
                window_start=start,
                window_end=end,
                timeout=timeout,
            )
            soft_fail_notes.extend(notes)
            if ok:
                sources_ok.append(source_id)
                all_articles.extend(arts)
            elif not notes:
                soft_fail_notes.append(f"{source_id} soft-fail: blocked/empty")

        # Explicit soft-fail probes for known BD portals that often 403 here —
        # document coverage gaps; do NOT fall back to foreign aggregators.
        for source_id, probe_url in (
            (
                "financial_express",
                "https://today.thefinancialexpress.com.bd/",
            ),
            (
                "dhaka_tribune",
                "https://www.dhakatribune.com/",
            ),
        ):
            sources_attempted.append(source_id)
            try:
                _fetch_text(probe_url, timeout=min(timeout, 15.0))
                sources_ok.append(source_id)
                soft_fail_notes.append(
                    f"{source_id}: reachable but no company search adapter; not used for articles"
                )
            except urllib.error.HTTPError as exc:
                soft_fail_notes.append(f"{source_id} soft-fail: HTTP {exc.code}")
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                soft_fail_notes.append(f"{source_id} soft-fail: {exc}")

    deduped = _dedupe_articles(all_articles)
    full_count = len(deduped)
    cap = max(0, int(max_articles))
    articles = deduped[:cap] if cap else deduped
    themes, sentiment = summarize_themes_and_sentiment(articles)

    blocked = len(sources_ok) == 0
    disclaimer = (
        "Bangladeshi news/filings context only. Qualitative sidecar — "
        "must not bypass decision-grade gates or alter WACC/IV."
    )
    coverage = (
        f"Window {start.isoformat()} → {end.isoformat()} (≈12 months). "
        f"Primary source: DSE live news by trading code. "
        f"Press RSS (TBS, Daily Star) keyword-filtered to issuer aliases. "
        f"Foreign wires/Yahoo/global aggregators are never used."
    )

    return {
        "schema_version": "1.0",
        "artifact_type": "bd_news_context",
        "ai_assisted": False,
        "decision_grade_safe": True,
        "may_mutate_decision_grade": False,
        "ticker": code,
        "company_name": resolved_name,
        "aliases": aliases,
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "as_of": end.isoformat(),
        "as_of_utc": as_of_utc,
        "source_count": len(sources_ok),
        "sources_attempted": sources_attempted,
        "sources_ok": sources_ok,
        "article_count": full_count,
        "articles_returned": len(articles),
        "articles": articles,
        "themes": themes,
        "sentiment": sentiment,
        "soft_fail_notes": soft_fail_notes,
        "blocked": blocked,
        "coverage_note": coverage,
        "disclaimer": disclaimer,
    }


def news_context_markdown(artifact: dict[str, Any]) -> str:
    lines = [
        f"# BD news context — `{artifact.get('ticker')}`",
        "",
        f"_As of {artifact.get('as_of_utc')} (UTC). Window "
        f"{artifact.get('window_start')} → {artifact.get('window_end')}. "
        f"Qualitative only; does not affect decision_grade._",
        "",
        f"- Company: {artifact.get('company_name') or '—'}",
        f"- Sources OK: {artifact.get('source_count')} "
        f"({', '.join(artifact.get('sources_ok') or []) or 'none'})",
        f"- Articles (in window): {artifact.get('article_count')}",
        f"- Sentiment: {(artifact.get('sentiment') or {}).get('label')} "
        f"(score={(artifact.get('sentiment') or {}).get('score')})",
        "",
        "## Themes",
        "",
    ]
    themes = artifact.get("themes") or []
    if not themes:
        lines.append("_No themes extracted (no matching BD articles)._")
    else:
        for theme in themes:
            lines.append(
                f"- **{theme.get('label')}** (n={theme.get('article_count')}): "
                + "; ".join(theme.get("example_titles") or [])
            )
    lines.extend(["", "## Articles", ""])
    arts = artifact.get("articles") or []
    if not arts:
        lines.append("_No articles stored._")
    else:
        for art in arts[:25]:
            title = art.get("title") or "(untitled)"
            src = art.get("source_name") or art.get("source_id")
            pub = art.get("published") or "?"
            link = art.get("url") or ""
            if link:
                lines.append(f"- {pub} — [{title}]({link}) _{src}_")
            else:
                lines.append(f"- {pub} — {title} _{src}_")
    notes = artifact.get("soft_fail_notes") or []
    if notes:
        lines.extend(["", "## Soft-fail notes", ""])
        for note in notes:
            lines.append(f"- {note}")
    lines.extend(["", f"> {artifact.get('disclaimer')}", ""])
    return "\n".join(lines)


def attach_news_to_snapshot(snapshot: dict[str, Any], artifact: dict[str, Any]) -> dict[str, Any]:
    """Attach news sidecar fields without mutating decision_grade / WACC / IV."""
    snapshot["news_context"] = artifact
    standards = snapshot.get("standards")
    if isinstance(standards, dict):
        # Additive pointer only — gate formula untouched.
        standards["news_context_sidecar"] = {
            "present": True,
            "decision_grade_impact": False,
            "ticker": artifact.get("ticker"),
            "as_of": artifact.get("as_of"),
            "as_of_utc": artifact.get("as_of_utc"),
            "source_count": artifact.get("source_count"),
            "article_count": artifact.get("article_count"),
            "sentiment": (artifact.get("sentiment") or {}).get("label"),
            "theme_count": len(artifact.get("themes") or []),
            "soft_fail_notes": artifact.get("soft_fail_notes") or [],
            "blocked": artifact.get("blocked"),
        }
    return snapshot


def write_news_sidecars(out_dir: Path, artifact: dict[str, Any]) -> dict[str, Path]:
    qual = Path(out_dir) / "qualitative"
    qual.mkdir(parents=True, exist_ok=True)
    payload = {
        "ai_assisted": False,
        "decision_grade_impact": False,
        "bd_news_context": artifact,
    }
    json_path = qual / "bd_news_context.json"
    md_path = qual / "bd_news_context.md"
    json_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(news_context_markdown(artifact), encoding="utf-8")
    return {"json": json_path, "md": md_path}


def collect_news_batch(
    codes: list[str],
    *,
    out_dir: Path,
    universe_dir: Path | None = None,
    as_of: date | None = None,
    timeout: float = 30.0,
    sleep_s: float = 0.4,
    log: Log | None = None,
) -> dict[str, Any]:
    """Offline/batch collector across DSE symbols; writes one JSON per code."""
    import time

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "as_of_utc": _utc_now_iso(),
        "window_days": WINDOW_DAYS,
        "requested": len(codes),
        "with_articles": 0,
        "empty_or_blocked": 0,
        "codes": {},
    }
    for i, code in enumerate(codes):
        if log:
            log(f"news {code} ({i + 1}/{len(codes)})")
        artifact = build_news_context(
            code,
            universe_dir=universe_dir,
            as_of=as_of,
            timeout=timeout,
        )
        path = out / f"{code}.json"
        path.write_text(json.dumps(artifact, indent=2) + "\n", encoding="utf-8")
        entry = {
            "article_count": artifact.get("article_count"),
            "source_count": artifact.get("source_count"),
            "sentiment": (artifact.get("sentiment") or {}).get("label"),
            "blocked": artifact.get("blocked"),
            "path": str(path),
        }
        summary["codes"][code] = entry
        if artifact.get("article_count"):
            summary["with_articles"] += 1
        else:
            summary["empty_or_blocked"] += 1
        if sleep_s > 0 and i + 1 < len(codes):
            time.sleep(sleep_s)
    summary_path = out / "collection.json"
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    summary["collection_path"] = str(summary_path)
    return summary


def codes_from_universe(universe_dir: Path, *, limit: int = 0) -> list[str]:
    path = Path(universe_dir) / "companies.csv"
    if not path.is_file():
        raise FileNotFoundError(f"Missing companies.csv under {universe_dir}")
    codes: list[str] = []
    with path.open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            code = (row.get("code") or "").strip().upper()
            if code:
                codes.append(code)
    codes = sorted(set(codes))
    if limit and limit > 0:
        return codes[:limit]
    return codes
