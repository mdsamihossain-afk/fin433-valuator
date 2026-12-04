"""Peer decision-diff + optional agent/reddit hook tests (offline)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import pytest
from openpyxl import load_workbook

from fin433_valuator.agents.host import (
    accept_proposals,
    invoke_agent,
    load_manifest,
    register_agent,
)
from fin433_valuator.agents.reddit import search_reddit_public
from fin433_valuator.engine import run_valuation
from fin433_valuator.excel_export import export_workbook
from fin433_valuator.ingest import load_upload_pack
from fin433_valuator.peer_diff import compute_peer_decision_diff
from fin433_valuator.validate import validate_pack


ROOT = Path(__file__).resolve().parents[1]
SQUARE = ROOT / "fixtures" / "square"


def test_peer_decision_diff_square():
    pack = load_upload_pack(SQUARE)
    diff = compute_peer_decision_diff(pack.peers, "SQPH", top_n=5)
    assert diff["subject_ticker"] == "SQPH"
    assert diff["relative_positioning"] in {"BUY", "HOLD", "SELL"}
    assert 0.0 <= diff["composite_standing_0_to_1"] <= 1.0
    assert "pe" in diff["metrics"]
    assert diff["metrics"]["pe"]["subject"] == pytest.approx(8.3)
    assert len(diff["peers_compared"]) == 5
    # Cheap PE vs peers → contribution toward BUY-ish standing
    assert diff["metrics"]["pe"]["direction_vs_peers"] == "cheaper"


def test_snapshot_and_excel_include_peer_diff(tmp_path: Path):
    pack = load_upload_pack(SQUARE)
    v = validate_pack(pack)
    snap = run_valuation(pack, warnings=v.warnings)
    assert "peer_decision_diff" in snap
    assert snap["peer_decision_diff"]["relative_positioning"] in {"BUY", "HOLD", "SELL"}
    # Absolute IV recommendation unchanged by peer-diff presence
    assert snap["outputs"]["recommendation"] == "BUY"
    assert snap["standards"]["decision_grade"] is True
    assert snap["standards"]["confidence_label"] in {"high", "medium"}

    path = export_workbook(snap, tmp_path / "out.xlsx")
    wb = load_workbook(path)
    assert "Peer_Diff" in wb.sheetnames
    assert wb["Peer_Diff"]["B7"].value in {"BUY", "HOLD", "SELL"}
    assert wb.sheetnames[-1] == "Peer_Diff"


def test_http_register_requires_allowlist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FIN433_AGENTS_DIR", str(tmp_path / "agents"))
    bad = {
        "schema_version": "1.0",
        "id": "bad-http",
        "transport": "http",
        "http": {"base_url_env": "FIN433_AGENT_URL", "path": "/v1/fin433/invoke"},
        "capabilities": ["qualitative"],
        "egress": {"mode": "allowlist", "allowlist": []},
    }
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError, match="allowlist"):
        load_manifest(path)


def test_stdio_agent_invoke_and_forbidden_strip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FIN433_AGENTS_DIR", str(tmp_path / "agents"))
    manifest = ROOT / "examples" / "adapters" / "stdio_echo" / "agent.manifest.json"
    # Point command at installed module; ensure cwd is repo root for imports
    data = json.loads(manifest.read_text(encoding="utf-8"))
    import sys

    data["command"] = [sys.executable, "-m", "fin433_valuator.agents.stdio_echo"]
    local = tmp_path / "echo.manifest.json"
    local.write_text(json.dumps(data), encoding="utf-8")
    register_agent(local, project_root=tmp_path)

    pack = load_upload_pack(SQUARE)
    snap = run_valuation(pack)
    before_grade = snap["standards"]["decision_grade"]
    out = tmp_path / "job"
    result = invoke_agent(
        agent_id="stdio-echo-qual",
        capability="qualitative",
        out_dir=out,
        snapshot=snap,
        project_root=tmp_path,
    )
    assert result["response"]["status"] == "ok"
    assert (Path(result["run_dir"]) / "request.json").is_file()
    assert (Path(result["run_dir"]) / "review.json").is_file()
    # Accept must not flip gates
    accept_proposals(Path(result["run_dir"]))
    assert snap["standards"]["decision_grade"] is before_grade


def test_builtin_reddit_context_mocked(tmp_path: Path):
    fake = {
        "data": {
            "children": [
                {
                    "data": {
                        "id": "abc",
                        "subreddit": "investing",
                        "title": "AAPL discussion",
                        "permalink": "/r/investing/comments/abc/aapl/",
                        "url": "https://www.reddit.com/r/investing/comments/abc/aapl/",
                        "score": 10,
                        "num_comments": 2,
                        "created_utc": 1700000000,
                        "selftext": "hello",
                    }
                }
            ]
        }
    }

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps(fake).encode("utf-8")

    with mock.patch("urllib.request.urlopen", return_value=_Resp()):
        artifact = search_reddit_public("AAPL stock", limit=5)

    assert artifact["artifact_type"] == "reddit_search_context"
    assert artifact["may_mutate_decision_grade"] is False
    assert artifact["hit_count"] == 1

    pack = load_upload_pack(SQUARE)
    snap = run_valuation(pack)
    grade_before = snap["standards"]["decision_grade"]
    with mock.patch(
        "fin433_valuator.agents.host.search_reddit_public",
        return_value=artifact,
    ):
        inv = invoke_agent(
            agent_id="builtin-reddit-public",
            capability="reddit_context",
            out_dir=tmp_path / "out",
            snapshot=snap,
            use_builtin_reddit=True,
            extra={"query": "AAPL stock"},
        )
    side = tmp_path / "out" / "qualitative" / "reddit_context.json"
    assert side.is_file()
    loaded = json.loads(side.read_text(encoding="utf-8"))
    assert loaded["decision_grade_impact"] is False
    assert snap["standards"]["decision_grade"] is grade_before
    assert inv["review"]["items"][0]["disposition"] == "pending"
