# Peer decision-diff + Reddit qualitative context

## Test verdict (before feature coding)

| Check | Result |
| --- | --- |
| `python -m pytest -q` (pre-change on US standards branch) | **PASS** — 5 passed |
| CLI `validate` + `run --check-targets` on `fixtures/square` | **PASS** — TARGETS OK (IV≈459.06, WACC≈12.4626%) |
| CLI `validate` + `run` on `fixtures/us_aapl` | **PASS** — was HOLD / `decision_grade=False` (demo after Yahoo 401) |

## Post-change verification

| Check | Result |
| --- | --- |
| `python -m pytest -q` | **PASS** — 15 passed |
| CLI square run with peer-diff | **PASS** — `peer_relative=BUY`, `decision_grade=True`, confidence=medium (method score; FCFF underweighted) |
| CLI `us_aapl` after chart+SEC soft-fail fix | **PASS** — live pack, `decision_grade=True`, confidence=medium (higher method_quality_score than Square) |
| Builtin Reddit invoke (CI/cloud host) | Soft-fail OK when Reddit returns HTTP 403 — empty qualitative artifact; gates untouched |

Decision-grade gate write-up: project store `docs/decision-grade-fix.md`.

## Commands

```bash
cd "E:/Financial forecasting/fin433-valuator"
python -m pip install -e ".[dev]"
python -m pytest -q

python -m fin433_valuator run --uploads fixtures/square --out out --check-targets
python -m fin433_valuator run --uploads fixtures/us_aapl --out out --refresh-peers
python -m fin433_valuator run --uploads fixtures/square --out out --reddit-context
python -m fin433_valuator agent invoke --agent builtin-reddit-public --capability reddit_context \
  --out out --job out --query "AAPL stock" --limit 8
python -m fin433_valuator agent register --manifest examples/adapters/stdio_echo/agent.manifest.json
python -m fin433_valuator agent register --manifest examples/adapters/openai_http/agent.manifest.json
```

## Limitations

1. Reddit public search may HTTP 403 from some hosts; empty blocked artifact is stored.
2. Yahoo peer enrich is best-effort; DSE tickers often unavailable on Yahoo.
3. Peer relative BUY/HOLD/SELL never overrides absolute IV recommendation or `decision_grade`.
4. Agent hook MVP: stdio echo + HTTP allowlist contract + builtin Reddit; deeper Ollama/Cursor adapters remain plan roadmap.
5. This branch is based on `cursor/us-yahoo-standards-f5f6` (US Yahoo/SEC + standards) until that lands on `master`.

## PR

https://github.com/mdsamihossain-afk/fin433-valuator/pull/2
