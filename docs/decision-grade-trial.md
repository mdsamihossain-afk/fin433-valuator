# Decision-grade trial command

Offline CLI trial that prints decision-grade outcomes for the known fixture packs
without inventing market data and without relaxing fail-closed standards gates.

## Usage

```bash
python -m pip install -e ".[dev]"

# Default: square, ACMELAB (if present), us_aapl
python -m fin433_valuator trial

# Also evaluate the demo fail-closed pack
python -m fin433_valuator trial --include-demo

# Point at an alternate fixtures root
python -m fin433_valuator trial --fixtures-dir fixtures

# Restrict to named packs (missing names exit non-zero)
python -m fin433_valuator trial --only square,us_aapl
```

Equivalent after install: `fin433-valuator trial …`.

## Output columns

| Column | Meaning |
| --- | --- |
| fixture | Pack name under `fixtures/` |
| decision_grade | Standards fail-closed gate result |
| confidence | Method-first confidence label |
| method_score | `standards.method_quality.score` when present |
| failing_checks | Check names with `passed=false` |
| blockers | `unresolved_blockers` (error-severity gates) |

Missing ACMELAB (or any optional pack) is reported as `skipped` with
`fixture not present (not invented)` — the command never fabricates uploads.

## Related

See the project store note `docs/decision-grade-fix.md` for method-first
confidence design and historical fixture outcomes after the gate fix.
