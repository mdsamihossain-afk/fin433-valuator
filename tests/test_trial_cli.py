"""Focused tests for the decision-grade trial CLI command."""

from __future__ import annotations

import io
from contextlib import redirect_stdout
from pathlib import Path

from fin433_valuator.cli import (
    build_parser,
    collect_trial_rows,
    format_trial_table,
    main,
    resolve_fixture_dir,
    trial_fixture_names,
)


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"


def test_trial_subparser_registered():
    parser = build_parser()
    args = parser.parse_args(["trial", "--include-demo"])
    assert args.command == "trial"
    assert args.include_demo is True
    assert callable(args.func)


def test_trial_fixture_names_default_and_demo():
    assert trial_fixture_names() == ["square", "ACMELAB", "us_aapl"]
    assert trial_fixture_names(include_demo=True) == [
        "square",
        "ACMELAB",
        "us_aapl",
        "us_demo",
    ]


def test_resolve_fixture_dir_case_insensitive(tmp_path: Path):
    pack = tmp_path / "AcMeLaB"
    pack.mkdir()
    (pack / "manifest.json").write_text("{}", encoding="utf-8")
    assert resolve_fixture_dir(tmp_path, "ACMELAB") == pack
    assert resolve_fixture_dir(tmp_path, "missing") is None


def test_collect_trial_rows_skips_missing_acmelab_and_runs_offline():
    rows = collect_trial_rows(FIXTURES, ["square", "ACMELAB", "us_aapl"])
    by_name = {r["fixture"]: r for r in rows}

    assert by_name["ACMELAB"]["status"] == "skipped"
    assert "not invented" in (by_name["ACMELAB"].get("error") or "")

    for name in ("square", "us_aapl"):
        assert by_name[name]["status"] == "ok", by_name[name]
        assert by_name[name]["decision_grade"] is True
        assert by_name[name]["confidence"] in {"high", "medium"}
        assert by_name[name]["method_score"] is not None
        assert by_name[name]["method_score"] >= 55


def test_collect_trial_rows_us_demo_fail_closed():
    rows = collect_trial_rows(FIXTURES, ["us_demo"])
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "ok"
    assert row["decision_grade"] is False
    assert row["confidence"] == "low"


def test_format_trial_table_headers():
    table = format_trial_table(
        [
            {
                "fixture": "square",
                "status": "ok",
                "decision_grade": True,
                "confidence": "medium",
                "method_score": 87.0,
                "failing_checks": [],
                "blockers": [],
            },
            {
                "fixture": "ACMELAB",
                "status": "skipped",
                "error": "fixture not present (not invented)",
            },
        ]
    )
    assert "fixture" in table
    assert "decision_grade" in table
    assert "method_score" in table
    assert "failing_checks" in table
    assert "blockers" in table
    assert "square" in table
    assert "ACMELAB" in table
    assert "(skipped)" in table


def test_main_trial_command_runs_against_fixtures():
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = main(["trial", "--fixtures-dir", str(FIXTURES)])
    out = buf.getvalue()
    assert code == 0
    assert "DECISION-GRADE TRIAL" in out
    assert "square" in out
    assert "us_aapl" in out
    assert "ACMELAB" in out
    assert "decision_grade" in out
    assert "SUMMARY" in out


def test_main_trial_only_missing_returns_error():
    code = main(["trial", "--fixtures-dir", str(FIXTURES), "--only", "ACMELAB"])
    assert code == 1
