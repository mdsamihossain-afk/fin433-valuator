"""Free public Reddit search — qualitative context only."""

from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any


USER_AGENT = "fin433-valuator/0.2 (qualitative reddit context; research)"


def _fetch_reddit_json(url: str, timeout: float) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    context = ssl.create_default_context()
    with urllib.request.urlopen(req, context=context, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Expected JSON object from Reddit")
    return payload


def search_reddit_public(
    query: str,
    *,
    limit: int = 8,
    timeout: float = 20.0,
    allow_empty_on_block: bool = True,
) -> dict[str, Any]:
    """
    Search Reddit via the public JSON search endpoint (no API key).

    Returns a qualitative context artifact. Never decision-grade; callers must
    not feed this into WACC/IV/gates. Some hosts get HTTP 403 from Reddit;
    by default that yields an empty artifact with a warning instead of raising.
    """
    q = (query or "").strip()
    if not q:
        raise ValueError("Reddit search query is empty")
    lim = max(1, min(int(limit), 25))
    params = urllib.parse.urlencode({"q": q, "sort": "relevance", "limit": str(lim), "type": "link"})
    endpoints = [
        f"https://www.reddit.com/search.json?{params}",
        f"https://old.reddit.com/search.json?{params}",
    ]
    payload: dict[str, Any] | None = None
    errors: list[str] = []
    for url in endpoints:
        try:
            payload = _fetch_reddit_json(url, timeout)
            break
        except urllib.error.HTTPError as exc:
            errors.append(f"{urlparse_host(url)} HTTP {exc.code}")
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError) as exc:
            errors.append(f"{urlparse_host(url)} {exc}")

    as_of = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    disclaimer = (
        "Public Reddit search results are qualitative chatter only. "
        "They must not bypass decision-grade gates or alter WACC/IV/uploads."
    )

    if payload is None:
        if not allow_empty_on_block:
            raise ValueError(f"Reddit search failed: {'; '.join(errors)}")
        # Soft-fail: empty qualitative artifact; never fabricate posts or touch gates.
        return {
            "schema_version": "1.0",
            "artifact_type": "reddit_search_context",
            "ai_assisted": False,
            "decision_grade_safe": True,
            "may_mutate_decision_grade": False,
            "query": q,
            "as_of_utc": as_of,
            "source": "reddit_public_search_json",
            "hit_count": 0,
            "hits": [],
            "warnings": [f"Reddit soft-fail: {e}" for e in errors] or ["Reddit soft-fail: blocked/empty"],
            "blocked": True,
            "disclaimer": disclaimer,
        }

    children = (((payload.get("data") or {}).get("children")) or [])
    hits: list[dict[str, Any]] = []
    for child in children:
        data = child.get("data") if isinstance(child, dict) else None
        if not isinstance(data, dict):
            continue
        hits.append(
            {
                "id": data.get("id"),
                "subreddit": data.get("subreddit"),
                "title": data.get("title"),
                "permalink": (
                    f"https://www.reddit.com{data['permalink']}"
                    if data.get("permalink")
                    else None
                ),
                "url": data.get("url"),
                "score": data.get("score"),
                "num_comments": data.get("num_comments"),
                "created_utc": data.get("created_utc"),
                "selftext_preview": (data.get("selftext") or "")[:280] or None,
            }
        )

    return {
        "schema_version": "1.0",
        "artifact_type": "reddit_search_context",
        "ai_assisted": False,
        "decision_grade_safe": True,
        "may_mutate_decision_grade": False,
        "query": q,
        "as_of_utc": as_of,
        "source": "reddit_public_search_json",
        "hit_count": len(hits),
        "hits": hits,
        "warnings": errors,
        "blocked": False,
        "disclaimer": disclaimer,
    }


def urlparse_host(url: str) -> str:
    try:
        return urllib.parse.urlparse(url).netloc or url
    except Exception:
        return url
