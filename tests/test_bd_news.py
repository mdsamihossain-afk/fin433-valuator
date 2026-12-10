"""BD news sidecar tests — offline mocks; never flips decision_grade."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from unittest import mock

from fin433_valuator.bd_news import (
    attach_news_to_snapshot,
    build_news_context,
    company_aliases,
    summarize_themes_and_sentiment,
    write_news_sidecars,
)
from fin433_valuator.engine import run_valuation
from fin433_valuator.ingest import load_upload_pack


ROOT = Path(__file__).resolve().parents[1]
SQUARE = ROOT / "fixtures" / "square"


def test_company_aliases_square():
    aliases = company_aliases("SQURPHARMA", "Square Pharmaceuticals PLC")
    lower = {a.lower() for a in aliases}
    assert "squrpharma" in lower
    assert "square pharmaceuticals" in lower or "square pharmaceuticals plc" in lower
    assert "square pharma" in lower


def test_summarize_themes_sentiment_from_real_titles():
    articles = [
        {
            "title": "SQURPHARMA: Dividend Disbursement",
            "summary": "Dividend payment completed",
            "type": "Dividend",
            "published": "2026-01-28",
        },
        {
            "title": "SQURPHARMA: Buy Confirmation of a Director",
            "summary": "Director buy confirmation",
            "type": "Price sensitive",
            "published": "2026-12-07",
        },
        {
            "title": "Square Pharma factory catches fire in Gazipur",
            "summary": "Fire incident at plant",
            "type": "press",
            "published": "2025-06-01",
        },
    ]
    themes, sentiment = summarize_themes_and_sentiment(articles)
    ids = {t["id"] for t in themes}
    assert "dividends_corporate_actions" in ids
    assert "insider_sponsor_trades" in ids
    assert "operations_incidents" in ids
    assert sentiment["label"] in {"positive", "negative", "mixed", "neutral"}
    assert sentiment["method"] == "heuristic_lexicon_on_bd_headlines"


def test_build_news_context_mocked_dse_and_soft_fail_press(tmp_path: Path):
    dse_payload = {
        "rows": [
            {
                "id": "psi-1",
                "code": "SQURPHARMA",
                "name": "Square Pharmaceuticals PLC.",
                "type": "Dividend",
                "date": "28 Jan 2026",
                "filedAt": "2026-01-28",
                "summary": "SQURPHARMA: Dividend Disbursement",
                "body": "Dividend disbursement notice.",
            },
            {
                "id": "psi-2",
                "code": "SQURPHARMA",
                "name": "Square Pharmaceuticals PLC.",
                "type": "Price sensitive",
                "date": "07 Dec 2026",
                "filedAt": "2026-12-07",
                "summary": "SQURPHARMA: Buy Confirmation of a Director",
                "body": "Director buy confirmation.",
            },
            {
                "id": "psi-old",
                "code": "SQURPHARMA",
                "type": "Price sensitive",
                "filedAt": "2020-01-01",
                "summary": "SQURPHARMA: Too old",
                "body": "Outside window",
            },
        ],
        "truncated": False,
    }

    def fake_json(url: str, *, timeout: float = 30.0):
        assert "dse.com.bd" in url
        assert "code=SQURPHARMA" in url
        return dse_payload

    import urllib.error

    def fake_text_block(url: str, *, timeout: float = 30.0):
        raise urllib.error.HTTPError(url, 403, "Forbidden", hdrs=None, fp=None)

    with mock.patch("fin433_valuator.bd_news._fetch_json", side_effect=fake_json), mock.patch(
        "fin433_valuator.bd_news._fetch_text", side_effect=fake_text_block
    ):
        artifact = build_news_context(
            "SQURPHARMA",
            company_name="Square Pharmaceuticals PLC",
            as_of=date(2026, 12, 10),
            include_press_rss=True,
        )

    assert artifact["artifact_type"] == "bd_news_context"
    assert artifact["may_mutate_decision_grade"] is False
    assert artifact["article_count"] == 2
    assert artifact["source_count"] >= 1
    assert "dse_news" in artifact["sources_ok"]
    assert artifact["themes"]
    assert artifact["sentiment"]["label"] in {"positive", "negative", "mixed", "neutral"}
    assert any("soft-fail" in n for n in artifact["soft_fail_notes"])
    # Never invent foreign articles
    for art in artifact["articles"]:
        assert art["source_id"] == "dse_news"


def test_news_attach_does_not_flip_decision_grade(tmp_path: Path):
    pack = load_upload_pack(SQUARE)
    snap = run_valuation(pack)
    before = snap["standards"]["decision_grade"]
    artifact = {
        "schema_version": "1.0",
        "artifact_type": "bd_news_context",
        "may_mutate_decision_grade": False,
        "ticker": "SQURPHARMA",
        "as_of": "2026-12-10",
        "as_of_utc": "2026-12-10T00:00:00Z",
        "source_count": 1,
        "article_count": 1,
        "themes": [{"id": "dividends_corporate_actions", "label": "dividends", "article_count": 1}],
        "sentiment": {"label": "positive", "score": 0.5},
        "soft_fail_notes": [],
        "blocked": False,
        "articles": [],
    }
    attach_news_to_snapshot(snap, artifact)
    paths = write_news_sidecars(tmp_path, artifact)
    assert snap["standards"]["decision_grade"] is before
    assert snap["standards"]["news_context_sidecar"]["decision_grade_impact"] is False
    assert paths["json"].is_file()
    loaded = json.loads(paths["json"].read_text(encoding="utf-8"))
    assert loaded["decision_grade_impact"] is False
