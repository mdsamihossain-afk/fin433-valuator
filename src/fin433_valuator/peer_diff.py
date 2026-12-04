"""Peer decision difference — subject vs top peers on free/public metrics."""

from __future__ import annotations

import ssl
import urllib.error
import urllib.parse
import urllib.request
import json
from typing import Any


USER_AGENT = "fin433-valuator/0.2 (peer-diff research)"
METRIC_KEYS = ("pe", "pb", "roa", "roe")

# Lower PE/PB preferred for relative cheapness; higher ROA/ROE preferred for quality.
LOWER_IS_BETTER = {"pe", "pb"}
HIGHER_IS_BETTER = {"roa", "roe"}


def _safe_float(x: Any) -> float | None:
    if x is None:
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _yahoo_key_stats(symbol: str, timeout: float = 20.0) -> dict[str, float | None]:
    """Fetch free Yahoo quoteSummary metrics for a ticker (best-effort)."""
    q = urllib.parse.quote(symbol)
    url = (
        "https://query1.finance.yahoo.com/v10/finance/quoteSummary/"
        f"{q}?modules=defaultKeyStatistics,summaryDetail,financialData"
    )
    req = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
    )
    context = ssl.create_default_context()
    with urllib.request.urlopen(req, context=context, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    result = (data.get("quoteSummary") or {}).get("result") or []
    if not result:
        raise ValueError(f"Yahoo returned no quote for {symbol}")
    block = result[0]
    stats = block.get("defaultKeyStatistics") or {}
    detail = block.get("summaryDetail") or {}
    fdata = block.get("financialData") or {}

    def raw(obj: Any, *keys: str) -> float | None:
        cur = obj
        for k in keys:
            if not isinstance(cur, dict):
                return None
            cur = cur.get(k)
        if isinstance(cur, dict) and "raw" in cur:
            return _safe_float(cur.get("raw"))
        return _safe_float(cur)

    pe = raw(stats, "trailingPE") or raw(detail, "trailingPE")
    pb = raw(stats, "priceToBook")
    roa = raw(fdata, "returnOnAssets")
    roe = raw(fdata, "returnOnEquity")
    # Yahoo returns ROA/ROE as decimals; peer packs often use percent.
    if roa is not None and abs(roa) <= 1.5:
        roa = roa * 100.0
    if roe is not None and abs(roe) <= 2.5:
        roe = roe * 100.0
    return {"pe": pe, "pb": pb, "roa": roa, "roe": roe}


def enrich_peers_from_yahoo(
    peers: list[dict[str, Any]],
    *,
    max_peers: int = 8,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Optionally overlay Yahoo metrics onto peer rows. Failures become notes."""
    notes: list[str] = []
    out: list[dict[str, Any]] = []
    for i, row in enumerate(peers):
        enriched = dict(row)
        if i >= max_peers:
            out.append(enriched)
            continue
        ticker = str(row.get("ticker") or "").strip()
        if not ticker:
            out.append(enriched)
            continue
        try:
            y = _yahoo_key_stats(ticker)
            sources = dict(enriched.get("metric_sources") or {})
            for key in METRIC_KEYS:
                if y.get(key) is not None:
                    enriched[key] = y[key]
                    sources[key] = "yahoo_public"
            enriched["metric_sources"] = sources
            enriched["yahoo_enriched"] = True
        except urllib.error.HTTPError as exc:
            # Soft-fail: keep upload peer metrics; never invent Yahoo multiples.
            notes.append(f"Yahoo enrich soft-fail for {ticker}: HTTP {exc.code}")
            enriched["yahoo_enriched"] = False
        except (urllib.error.URLError, TimeoutError, ValueError, OSError, json.JSONDecodeError) as exc:
            notes.append(f"Yahoo enrich soft-fail for {ticker}: {exc}")
            enriched["yahoo_enriched"] = False
        out.append(enriched)
    return out, notes


def _peer_rows_excluding_flags(
    peers_block: dict[str, Any],
    subject_ticker: str,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    subject = str(subject_ticker).upper()
    rows = list(peers_block.get("peers") or [])
    subject_row: dict[str, Any] | None = None
    peers: list[dict[str, Any]] = []
    for p in rows:
        tick = str(p.get("ticker", "")).upper()
        is_subj = bool(p.get("is_subject")) or tick == subject
        if is_subj:
            subject_row = p
        else:
            peers.append(p)
    return subject_row, peers


def _rank_score(subject_val: float, peer_vals: list[float], *, lower_better: bool) -> float:
    """Return 0..1 where 1 = best relative standing among subject+peers."""
    universe = peer_vals + [subject_val]
    if lower_better:
        # Rank by ascending value; best (lowest) → 1
        ordered = sorted(universe)
        # Average rank if ties
        idxs = [i for i, v in enumerate(ordered) if v == subject_val]
        avg_idx = sum(idxs) / len(idxs)
        return 1.0 - (avg_idx / max(len(ordered) - 1, 1))
    ordered = sorted(universe, reverse=True)
    idxs = [i for i, v in enumerate(ordered) if v == subject_val]
    avg_idx = sum(idxs) / len(idxs)
    return 1.0 - (avg_idx / max(len(ordered) - 1, 1))


def _relative_reco(composite: float) -> str:
    """BUY/HOLD/SELL-style relative positioning vs peers (not absolute IV upside)."""
    if composite >= 0.62:
        return "BUY"
    if composite >= 0.38:
        return "HOLD"
    return "SELL"


def compute_peer_decision_diff(
    peers_block: dict[str, Any],
    subject_ticker: str,
    *,
    top_n: int = 5,
    source_label: str = "upload_peers",
) -> dict[str, Any]:
    """
    Compare subject vs top peers on PE/PB/ROA/ROE and emit relative positioning.

    Relative BUY = subject looks attractive vs peers on blended metrics.
    Does not mutate decision_grade / WACC / IV.
    """
    subject_row, peer_rows = _peer_rows_excluding_flags(peers_block, subject_ticker)
    # Prefer peers with more complete metrics; take top_n
    def completeness(p: dict[str, Any]) -> int:
        return sum(1 for k in METRIC_KEYS if _safe_float(p.get(k)) is not None)

    ranked_peers = sorted(peer_rows, key=completeness, reverse=True)[: max(1, top_n)]
    subject = subject_row or {"ticker": subject_ticker, "is_subject": True}

    metric_blocks: dict[str, Any] = {}
    scores: list[float] = []
    score_weights: list[float] = []

    for key in METRIC_KEYS:
        subj_v = _safe_float(subject.get(key))
        peer_vals = [_safe_float(p.get(key)) for p in ranked_peers]
        peer_vals_f = [v for v in peer_vals if v is not None]
        peer_mean = sum(peer_vals_f) / len(peer_vals_f) if peer_vals_f else None
        lower_better = key in LOWER_IS_BETTER
        delta = None
        delta_pct = None
        standing = None
        if subj_v is not None and peer_mean is not None and peer_mean != 0:
            delta = subj_v - peer_mean
            delta_pct = delta / abs(peer_mean)
        if subj_v is not None and peer_vals_f:
            standing = _rank_score(subj_v, peer_vals_f, lower_better=lower_better)
            scores.append(standing)
            score_weights.append(1.0)
            # Directional note for valuation multiples vs quality
            if lower_better:
                vs = "cheaper" if delta is not None and delta < 0 else "richer"
            else:
                vs = "stronger" if delta is not None and delta > 0 else "weaker"
        else:
            vs = "n/a"

        metric_blocks[key] = {
            "subject": subj_v,
            "peer_mean": peer_mean,
            "delta": delta,
            "delta_pct": delta_pct,
            "standing_0_to_1": standing,
            "direction_vs_peers": vs,
            "lower_is_better": lower_better,
        }

    if scores:
        composite = sum(s * w for s, w in zip(scores, score_weights)) / sum(score_weights)
    else:
        composite = 0.5

    relative_positioning = _relative_reco(composite)

    comparisons = []
    for p in ranked_peers:
        row = {
            "ticker": p.get("ticker"),
            "name": p.get("name"),
            "pe": _safe_float(p.get("pe")),
            "pb": _safe_float(p.get("pb")),
            "roa": _safe_float(p.get("roa")),
            "roe": _safe_float(p.get("roe")),
            "yahoo_enriched": bool(p.get("yahoo_enriched")),
        }
        # Per-peer crude relative tip vs subject on PE (if both present)
        spe = _safe_float(subject.get("pe"))
        ppe = row["pe"]
        if spe is not None and ppe is not None:
            row["subject_vs_peer_pe"] = "cheaper" if spe < ppe else ("richer" if spe > ppe else "inline")
        comparisons.append(row)

    return {
        "schema_version": "1.0",
        "subject_ticker": str(subject_ticker).upper(),
        "source": source_label,
        "top_n": len(ranked_peers),
        "subject_metrics": {k: _safe_float(subject.get(k)) for k in METRIC_KEYS},
        "metrics": metric_blocks,
        "composite_standing_0_to_1": round(composite, 6),
        "relative_positioning": relative_positioning,
        "relative_positioning_note": (
            "BUY/HOLD/SELL here is relative attractiveness vs peers on PE/PB/ROA/ROE — "
            "not the absolute IV upside recommendation and never overrides decision_grade."
        ),
        "peers_compared": comparisons,
        "disclaimer": (
            "Peer decision diff uses free/public peer metrics (upload and/or Yahoo). "
            "Qualitative only for relative context; engine IV/WACC/gates remain authoritative."
        ),
    }
