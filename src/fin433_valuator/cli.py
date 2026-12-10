"""CLI: init / validate / run / agent for FIN433 valuation packs."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from fin433_valuator import __version__
from fin433_valuator.agents.host import (
    accept_proposals,
    invoke_agent,
    list_agents,
    register_agent,
    reject_proposals,
)
from fin433_valuator.bd_news import (
    attach_news_to_snapshot,
    build_news_context,
    codes_from_universe,
    collect_news_batch,
    write_news_sidecars,
)
from fin433_valuator.engine import run_valuation
from fin433_valuator.excel_export import export_workbook
from fin433_valuator.ingest import load_upload_pack
from fin433_valuator.dse_backfill import backfill_amarstock
from fin433_valuator.dse_collect import DseClient, collect_dse, parse_code_list
from fin433_valuator.peer_diff import compute_peer_decision_diff, enrich_peers_from_yahoo
from fin433_valuator.us_workflow import build_us_fixture
from fin433_valuator.validate import validate_pack


def _package_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _fixtures_square() -> Path:
    return _package_root() / "fixtures" / "square"


def _fixtures_us_demo() -> Path:
    return _package_root() / "fixtures" / "us_demo"


def cmd_init(args: argparse.Namespace) -> int:
    dest = Path(args.dir)
    dest.mkdir(parents=True, exist_ok=True)
    if args.mode == "us":
        src = _fixtures_us_demo()
    else:
        src = _fixtures_square()
    if not src.is_dir():
        print(f"error: sample fixtures not found at {src}", file=sys.stderr)
        return 1

    copied = []
    for path in src.iterdir():
        if path.is_file():
            target = dest / path.name
            if target.exists() and not args.force:
                print(f"skip (exists): {target}")
                continue
            shutil.copy2(path, target)
            copied.append(target.name)

    print(f"Initialized upload pack in {dest}")
    print(f"Copied {len(copied)} file(s) from {'US demo' if args.mode == 'us' else 'Square'} sample schema.")
    print("Edit the JSON/CSV files, then: fin433-valuator validate --uploads", dest)
    return 0


def cmd_fetch_us(args: argparse.Namespace) -> int:
    dest = Path(args.dir)
    try:
        result = build_us_fixture(
            ticker=args.ticker,
            out_dir=dest,
            as_of_date=args.as_of,
            use_demo_on_error=not args.no_demo_fallback,
        )
    except Exception as exc:
        print(f"error: failed to build US fixture: {exc}", file=sys.stderr)
        return 1

    print("US FIXTURE READY")
    print(f"  ticker={args.ticker.upper()}")
    print(f"  dir={result.fixture_dir}")
    print(f"  used_live_data={result.used_live_data}")
    for note in result.notes:
        print(f"  note={note}")
    print(f"  next: fin433-valuator validate --uploads {result.fixture_dir}")
    return 0


def cmd_fetch_dse_news(args: argparse.Namespace) -> int:
    """Batch/offline BD news collector over data/dse symbols."""
    universe = Path(args.universe)
    try:
        sleep_s = float(args.sleep)
        timeout = float(args.timeout)
        limit = int(args.limit or 0)
    except ValueError:
        print("error: --sleep, --timeout, and --limit must be numeric", file=sys.stderr)
        return 1
    codes = parse_code_list(args.codes)
    if not codes:
        try:
            codes = codes_from_universe(universe, limit=limit)
        except FileNotFoundError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    elif limit and limit > 0:
        codes = codes[:limit]
    if not codes:
        print("error: no trading codes to fetch", file=sys.stderr)
        return 1

    def _log(msg: str) -> None:
        print(msg)

    try:
        summary = collect_news_batch(
            codes,
            out_dir=Path(args.out),
            universe_dir=universe if universe.is_dir() else None,
            timeout=timeout,
            sleep_s=sleep_s,
            log=_log,
        )
    except Exception as exc:
        print(f"error: BD news collect failed: {exc}", file=sys.stderr)
        return 1

    print("DSE NEWS DATASET")
    print(f"  dir={args.out}")
    print(f"  requested={summary.get('requested')}")
    print(f"  with_articles={summary.get('with_articles')}")
    print(f"  empty_or_blocked={summary.get('empty_or_blocked')}")
    print(f"  collection={summary.get('collection_path')}")
    print(
        "  note=Bangladeshi sources only; soft-fails recorded per code; "
        "does not affect decision_grade"
    )
    return 0


def cmd_fetch_dse(args: argparse.Namespace) -> int:
    if args.prices_only and args.fundamentals_only:
        print("error: choose at most one of --prices-only and --fundamentals-only", file=sys.stderr)
        return 1
    try:
        sleep_s = float(args.sleep)
        max_age = int(args.fundamentals_max_age_days)
        workers = int(args.workers)
    except ValueError:
        print("error: --sleep, --workers, and --fundamentals-max-age-days must be numeric", file=sys.stderr)
        return 1
    if sleep_s < 0 or workers < 1 or max_age < 0:
        print("error: --sleep must be >= 0, --workers >= 1, and max age >= 0", file=sys.stderr)
        return 1

    if args.backfill_amarstock:
        try:
            stats = backfill_amarstock(
                Path(args.out),
                start=args.backfill_from,
                end=args.backfill_to,
                sleep_s=sleep_s,
                codes=parse_code_list(args.codes),
            )
        except Exception as exc:
            print(f"error: Amarstock backfill failed: {exc}", file=sys.stderr)
            return 1
        print("AMARSTOCK BACKFILL")
        print(f"  earliest={stats.get('earliest')} rows={stats.get('rows')} added={stats.get('added_rows')}")
        print(f"  sessions={stats.get('sessions')} failed_days={len(stats.get('failed_days') or [])}")
        return 0

    client = DseClient(sleep_s=sleep_s, timeout=float(args.timeout))
    try:
        result = collect_dse(
            Path(args.out),
            client=client,
            codes=parse_code_list(args.codes),
            include_prices=not args.fundamentals_only,
            include_fundamentals=not args.prices_only,
            refresh_fundamentals=args.refresh_fundamentals,
            fundamentals_max_age_days=max_age,
            limit=int(args.limit or 0),
            workers=workers,
        )
    except Exception as exc:
        print(f"error: DSE collect failed: {exc}", file=sys.stderr)
        return 1

    prices = result.summary.get("prices", {})
    fundamentals = result.summary.get("fundamentals", {})
    print("DSE DATASET")
    print(f"  dir={result.out_dir}")
    print(f"  companies={result.summary.get('companies_listed')}")
    print(f"  price_rows={prices.get('rows')} earliest={prices.get('earliest')} latest={prices.get('latest')}")
    print(f"  median_symbol_start={prices.get('median_symbol_start')}")
    print(f"  fundamentals={fundamentals.get('symbols')}")
    print(f"  failures={len(result.failures)}")
    if result.failures:
        for item in result.failures[:15]:
            print(f"  fail {item['stage']} {item['code']}: {item['error']}")
        if len(result.failures) > 15:
            print(f"  ... {len(result.failures) - 15} more in collection.json")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    try:
        pack = load_upload_pack(args.uploads)
    except (OSError, ValueError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    result = validate_pack(pack)
    for w in result.warnings:
        print(f"warning: {w}")
    if result.errors:
        for e in result.errors:
            print(f"error: {e}", file=sys.stderr)
        print("INVALID", file=sys.stderr)
        return 1

    print("VALID")
    print(f"  exchange={pack.manifest.get('exchange')} ticker={pack.manifest.get('ticker')}")
    print(f"  as_of={pack.market.get('as_of_date')} price={pack.market.get('price')}")
    print(f"  upload_hash={pack.upload_hash}")
    if result.warnings:
        print(f"  warnings={len(result.warnings)}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    try:
        pack = load_upload_pack(args.uploads)
    except (OSError, ValueError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    result = validate_pack(pack)
    for w in result.warnings:
        print(f"warning: {w}")
    if result.errors:
        for e in result.errors:
            print(f"error: {e}", file=sys.stderr)
        return 1

    peer_source = "upload_peers"
    if getattr(args, "refresh_peers", False):
        rows = list(pack.peers.get("peers") or [])
        enriched, notes = enrich_peers_from_yahoo(rows)
        pack.peers = {**pack.peers, "peers": enriched}
        peer_source = "upload_peers+yahoo_public"
        for n in notes:
            result.warnings.append(n)
            print(f"warning: {n}")

    snapshot = run_valuation(pack, warnings=result.warnings)
    # Recompute peer diff with accurate source label after optional Yahoo enrich
    subject = (
        pack.peers.get("subject_ticker")
        or pack.company.get("ticker_short")
        or pack.company.get("ticker")
    )
    snapshot["peer_decision_diff"] = compute_peer_decision_diff(
        pack.peers,
        str(subject),
        top_n=int(getattr(args, "peer_top_n", 5) or 5),
        source_label=peer_source,
    )

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    ticker = pack.manifest.get("ticker", "TICKER")
    as_of = pack.market.get("as_of_date", "asof")
    json_path = out_dir / f"FIN433-{ticker}-{as_of}-snapshot.json"
    xlsx_path = out_dir / f"FIN433-{ticker}-{as_of}.xlsx"

    news_paths: dict[str, Path] | None = None
    if getattr(args, "news_context", False):
        news_ticker = (
            getattr(args, "news_ticker", None)
            or pack.manifest.get("ticker")
            or pack.company.get("ticker")
            or ticker
        )
        universe = getattr(args, "news_universe", None) or "data/dse"
        try:
            grade_before = (snapshot.get("standards") or {}).get("decision_grade")
            artifact = build_news_context(
                str(news_ticker),
                company_name=pack.company.get("name"),
                universe_dir=Path(universe) if universe else None,
                timeout=float(getattr(args, "news_timeout", 30) or 30),
                max_articles=int(getattr(args, "news_limit", 40) or 40),
            )
            attach_news_to_snapshot(snapshot, artifact)
            news_paths = write_news_sidecars(out_dir, artifact)
            grade_after = (snapshot.get("standards") or {}).get("decision_grade")
            if grade_before != grade_after:
                print(
                    "warning: decision_grade changed after news attach (unexpected)",
                    file=sys.stderr,
                )
        except Exception as exc:
            print(f"warning: BD news context skipped: {exc}")

    json_path.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
    export_workbook(snapshot, xlsx_path)

    outs = snapshot["outputs"]
    wacc = snapshot["wacc"]["wacc"]
    standards = snapshot.get("standards", {})
    pdiff = snapshot.get("peer_decision_diff") or {}
    news = snapshot.get("news_context") or {}
    print("OK")
    print(f"  WACC={wacc * 100:.4f}%")
    print(f"  methods={ {k: round(v, 2) for k, v in snapshot['methods'].items()} }")
    print(f"  weighted_iv={outs['weighted_iv']:.4f}")
    print(f"  market={outs['market_price']:.2f}")
    print(f"  upside={outs['upside'] * 100:.2f}%")
    print(f"  recommendation={outs['recommendation']}")
    print(f"  peer_relative={pdiff.get('relative_positioning')}")
    if standards:
        print(f"  decision_grade={standards.get('decision_grade')}")
        print(f"  confidence={standards.get('confidence_label')}")
        mq = standards.get("method_quality") or {}
        if mq:
            print(
                f"  method_quality_score={mq.get('score')} "
                f"families={mq.get('family_weights')} "
                f"iv_max_min={mq.get('iv_max_min_ratio')}"
            )
        if standards.get("unresolved_blockers"):
            print(f"  blockers={standards.get('unresolved_blockers')}")
    if news:
        print(
            f"  news_context articles={news.get('article_count')} "
            f"sources={news.get('source_count')} "
            f"sentiment={(news.get('sentiment') or {}).get('label')} "
            f"as_of={news.get('as_of')}"
        )
        themes = news.get("themes") or []
        if themes:
            top = ", ".join(
                f"{t.get('label')}({t.get('article_count')})" for t in themes[:4]
            )
            print(f"  news_themes={top}")
        if news.get("soft_fail_notes"):
            print(f"  news_soft_fail={len(news['soft_fail_notes'])} note(s)")
        if news_paths:
            print(f"  news_sidecar={news_paths['json']}")
        print("  note=BD news is qualitative only; decision_grade unchanged")
    print(f"  snapshot={json_path}")
    print(f"  workbook={xlsx_path}")

    if getattr(args, "reddit_context", False):
        query = args.reddit_query or f"{ticker} stock"
        try:
            inv = invoke_agent(
                agent_id="builtin-reddit-public",
                capability="reddit_context",
                out_dir=out_dir,
                snapshot=snapshot,
                use_builtin_reddit=True,
                extra={"query": query, "limit": int(args.reddit_limit)},
            )
            print(f"  reddit_context={out_dir / 'qualitative' / 'reddit_context.json'}")
            print(f"  agent_run={inv['run_dir']}")
            print("  note=Reddit context is qualitative only; decision_grade unchanged")
        except Exception as exc:
            print(f"warning: reddit context skipped: {exc}")

    if args.check_targets and pack.manifest.get("targets"):
        targets = pack.manifest["targets"]
        tol_iv = float(args.iv_tolerance)
        tol_wacc = float(args.wacc_tolerance)
        ok = True
        if "weighted_iv" in targets:
            delta = abs(outs["weighted_iv"] - float(targets["weighted_iv"]))
            print(f"  target IV {targets['weighted_iv']} delta={delta:.6f} (tol {tol_iv})")
            if delta > tol_iv:
                ok = False
        if "wacc" in targets:
            delta = abs(wacc - float(targets["wacc"]))
            print(f"  target WACC {targets['wacc']} delta={delta:.8f} (tol {tol_wacc})")
            if delta > tol_wacc:
                ok = False
        if not ok:
            print("TARGET MISS", file=sys.stderr)
            return 2
        print("TARGETS OK")
    return 0


def cmd_agent_register(args: argparse.Namespace) -> int:
    try:
        dest = register_agent(args.manifest, project_root=_package_root())
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"REGISTERED {dest}")
    return 0


def cmd_agent_list(args: argparse.Namespace) -> int:
    agents = list_agents(project_root=_package_root())
    if not agents:
        print("No agents registered (also available: builtin-reddit-public)")
        return 0
    for a in agents:
        print(f"{a['id']}\t{a.get('transport')}\t{','.join(a.get('capabilities') or [])}\t{a.get('path')}")
    print("builtin-reddit-public\tbuiltin\treddit_context,qualitative\t(built-in free Reddit search)")
    return 0


def cmd_agent_invoke(args: argparse.Namespace) -> int:
    snapshot = None
    if args.snapshot:
        snapshot = json.loads(Path(args.snapshot).read_text(encoding="utf-8"))
    elif args.job:
        snap_candidates = list(Path(args.job).glob("*-snapshot.json"))
        if snap_candidates:
            snapshot = json.loads(snap_candidates[0].read_text(encoding="utf-8"))
    out_dir = Path(args.out)
    extra = {}
    if args.query:
        extra["query"] = args.query
    if args.limit:
        extra["limit"] = args.limit
    use_builtin = args.agent in {"builtin-reddit-public", "reddit-public"}
    try:
        result = invoke_agent(
            agent_id=args.agent,
            capability=args.capability,
            out_dir=out_dir,
            snapshot=snapshot,
            project_root=_package_root(),
            extra=extra or None,
            use_builtin_reddit=use_builtin,
        )
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print("INVOKED")
    print(f"  invoke_id={result['invoke_id']}")
    print(f"  run_dir={result['run_dir']}")
    print(f"  status={result['response'].get('status')}")
    print("  note=Proposals pending accept; cannot mutate decision_grade")
    return 0


def cmd_agent_review(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir) if args.run_dir else None
    if args.run_id and args.out:
        run_dir = Path(args.out) / "agent" / "runs" / args.run_id
    if run_dir is None:
        print("error: provide --run-dir or --run-id with --out", file=sys.stderr)
        return 1
    review_path = run_dir / "review.json"
    if not review_path.is_file():
        print(f"error: missing {review_path}", file=sys.stderr)
        return 1
    print(review_path.read_text(encoding="utf-8"))
    return 0


def cmd_agent_accept(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir) if args.run_dir else Path(args.out) / "agent" / "runs" / args.run_id
    items = None if args.items == "all" else [x.strip() for x in args.items.split(",") if x.strip()]
    try:
        review = accept_proposals(run_dir, items)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print("ACCEPTED (qualitative sidecar scope only)")
    print(json.dumps(review, indent=2))
    return 0


def cmd_agent_reject(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir) if args.run_dir else Path(args.out) / "agent" / "runs" / args.run_id
    items = None if args.items == "all" else [x.strip() for x in args.items.split(",") if x.strip()]
    try:
        review = reject_proposals(run_dir, items, reason=args.reason or "")
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print("REJECTED")
    print(json.dumps(review, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fin433-valuator",
        description="DSE-first FIN433 valuation CLI, Excel exporter, and DSE market-data collector",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Create a sample upload pack (Square or US demo schema)")
    p_init.add_argument(
        "--dir",
        default="uploads",
        help="Destination directory for sample upload files (default: uploads)",
    )
    p_init.add_argument(
        "--mode",
        choices=["dse", "us"],
        default="dse",
        help="Sample pack mode: dse (Square) or us (Yahoo+SEC-ready demo)",
    )
    p_init.add_argument("--force", action="store_true", help="Overwrite existing files")
    p_init.set_defaults(func=cmd_init)

    p_fetch = sub.add_parser("fetch-us", help="Build a US fixture using Yahoo Finance + SEC CompanyFacts")
    p_fetch.add_argument("--ticker", required=True, help="US ticker symbol, e.g., AAPL")
    p_fetch.add_argument(
        "--dir",
        required=True,
        help="Output fixture directory (manifest + files will be written here)",
    )
    p_fetch.add_argument(
        "--as-of",
        default=None,
        help="Locked valuation date YYYY-MM-DD (optional; defaults in builder)",
    )
    p_fetch.add_argument(
        "--no-demo-fallback",
        action="store_true",
        help="Fail instead of writing demo fixture when network/data fetch fails",
    )
    p_fetch.set_defaults(func=cmd_fetch_us)

    p_dse = sub.add_parser(
        "fetch-dse",
        help="Collect DSE listed-universe prices and fundamentals (no valuation)",
    )
    p_dse.add_argument(
        "--out",
        default="data/dse",
        help="Output directory (default: data/dse)",
    )
    p_dse.add_argument(
        "--codes",
        default="",
        help="Comma-separated trading codes (default: every listed instrument)",
    )
    p_dse.add_argument(
        "--prices-only",
        action="store_true",
        help="Update day-end prices only; keep existing fundamentals",
    )
    p_dse.add_argument(
        "--fundamentals-only",
        action="store_true",
        help="Update company fundamentals only; keep existing price files",
    )
    p_dse.add_argument(
        "--refresh-fundamentals",
        action="store_true",
        help="Re-download company pages even if they are still inside the freshness window",
    )
    p_dse.add_argument(
        "--fundamentals-max-age-days",
        default="7",
        help="Reuse company-page files newer than this many days (default: 7)",
    )
    p_dse.add_argument(
        "--sleep",
        default="0.4",
        help="Minimum seconds between HTTP requests (default: 0.4)",
    )
    p_dse.add_argument(
        "--workers",
        default="2",
        help="Concurrent requests sharing the rate limit (default: 2)",
    )
    p_dse.add_argument(
        "--timeout",
        default="40",
        help="Per-request timeout in seconds (default: 40)",
    )
    p_dse.add_argument(
        "--limit",
        default="0",
        help="Fetch at most N symbols after sorting (0 = all). For smoke tests.",
    )
    p_dse.add_argument(
        "--backfill-amarstock",
        action="store_true",
        help="Merge unadjusted Amarstock EOD sessions from 1999-01-03 through 2024-12-07",
    )
    p_dse.add_argument(
        "--backfill-from",
        default="1999-01-03",
        help="First Amarstock session to request (default: 1999-01-03, the archive start)",
    )
    p_dse.add_argument(
        "--backfill-to",
        default="2024-12-07",
        help="Last Amarstock session to request (default: 2024-12-07, the day before the DSE archive)",
    )
    p_dse.set_defaults(func=cmd_fetch_dse)

    p_news = sub.add_parser(
        "fetch-dse-news",
        help=(
            "Collect 12-month Bangladeshi news/filings for DSE symbols "
            "(offline/batch; does not run valuation)"
        ),
    )
    p_news.add_argument(
        "--universe",
        default="data/dse",
        help="DSE universe dir with companies.csv (default: data/dse)",
    )
    p_news.add_argument(
        "--out",
        default="data/dse/news",
        help="Output directory for per-code JSON (default: data/dse/news)",
    )
    p_news.add_argument(
        "--codes",
        default="",
        help="Comma-separated trading codes (default: every code in companies.csv)",
    )
    p_news.add_argument(
        "--limit",
        default="0",
        help="Fetch at most N symbols after sorting (0 = all). For smoke tests.",
    )
    p_news.add_argument(
        "--sleep",
        default="0.4",
        help="Seconds between symbols (default: 0.4)",
    )
    p_news.add_argument(
        "--timeout",
        default="30",
        help="Per-request timeout in seconds (default: 30)",
    )
    p_news.set_defaults(func=cmd_fetch_dse_news)

    p_val = sub.add_parser("validate", help="Validate an upload pack")
    p_val.add_argument(
        "--uploads",
        required=True,
        help="Directory containing manifest.json + upload files",
    )
    p_val.set_defaults(func=cmd_validate)

    p_run = sub.add_parser("run", help="Run valuation and export Excel + JSON snapshot")
    p_run.add_argument("--uploads", required=True, help="Upload pack directory")
    p_run.add_argument(
        "--out",
        default="out",
        help="Output directory for xlsx + snapshot JSON (default: out)",
    )
    p_run.add_argument(
        "--check-targets",
        action="store_true",
        help="If manifest.targets present, assert IV/WACC within tolerance",
    )
    p_run.add_argument("--iv-tolerance", default="0.05", help="IV absolute tolerance (default 0.05)")
    p_run.add_argument(
        "--wacc-tolerance",
        default="0.0005",
        help="WACC absolute tolerance (default 0.0005)",
    )
    p_run.add_argument(
        "--refresh-peers",
        action="store_true",
        help="Best-effort Yahoo public enrich of peer PE/PB/ROA/ROE before peer-diff",
    )
    p_run.add_argument(
        "--peer-top-n",
        default="5",
        help="Top N peers for decision-diff comparison (default 5)",
    )
    p_run.add_argument(
        "--reddit-context",
        action="store_true",
        help="Optional: fetch public Reddit search context via builtin agent hook (qualitative only)",
    )
    p_run.add_argument(
        "--reddit-query",
        default=None,
        help="Override Reddit search query (default: <ticker> stock)",
    )
    p_run.add_argument(
        "--reddit-limit",
        default="8",
        help="Max Reddit hits to store (default 8)",
    )
    p_run.add_argument(
        "--news-context",
        action="store_true",
        help=(
            "Optional: attach 12-month Bangladeshi news/filings sidecar "
            "(themes/sentiment; never flips decision_grade)"
        ),
    )
    p_run.add_argument(
        "--news-ticker",
        default=None,
        help="Override DSE trading code for news (default: pack ticker)",
    )
    p_run.add_argument(
        "--news-universe",
        default="data/dse",
        help="DSE universe dir for company name lookup (default: data/dse)",
    )
    p_run.add_argument(
        "--news-limit",
        default="40",
        help="Max news articles to store in sidecar (default 40)",
    )
    p_run.add_argument(
        "--news-timeout",
        default="30",
        help="HTTP timeout seconds for BD news fetches (default 30)",
    )
    p_run.set_defaults(func=cmd_run)

    p_agent = sub.add_parser("agent", help="Optional user AI agent hooks (stdio / OpenAI HTTP)")
    agent_sub = p_agent.add_subparsers(dest="agent_command", required=True)

    p_reg = agent_sub.add_parser("register", help="Register agent.manifest.json (HTTP requires allowlist)")
    p_reg.add_argument("--manifest", required=True, help="Path to agent.manifest.json")
    p_reg.set_defaults(func=cmd_agent_register)

    p_list = agent_sub.add_parser("list", help="List registered agents")
    p_list.set_defaults(func=cmd_agent_list)

    p_inv = agent_sub.add_parser("invoke", help="Invoke an agent capability against a job/snapshot")
    p_inv.add_argument("--agent", required=True, help="Agent id (or builtin-reddit-public)")
    p_inv.add_argument(
        "--capability",
        required=True,
        choices=["qualitative", "missing_inputs", "citation_check", "reddit_context"],
    )
    p_inv.add_argument("--out", required=True, help="Job/output directory for agent/runs artifacts")
    p_inv.add_argument("--snapshot", default=None, help="Path to valuation snapshot JSON")
    p_inv.add_argument("--job", default=None, help="Job/out dir containing *-snapshot.json")
    p_inv.add_argument("--query", default=None, help="Optional query (reddit_context)")
    p_inv.add_argument("--limit", default=None, type=int, help="Optional hit limit (reddit_context)")
    p_inv.set_defaults(func=cmd_agent_invoke)

    p_rev = agent_sub.add_parser("review", help="Show pending proposals for an invoke")
    p_rev.add_argument("--run-dir", default=None, help="Path to agent/runs/<invoke_id>")
    p_rev.add_argument("--run-id", default=None, help="Invoke id (use with --out)")
    p_rev.add_argument("--out", default=None, help="Job out dir when using --run-id")
    p_rev.set_defaults(func=cmd_agent_review)

    p_acc = agent_sub.add_parser("accept", help="Accept qualitative proposals into sidecar only")
    p_acc.add_argument("--run-dir", default=None)
    p_acc.add_argument("--run-id", default=None)
    p_acc.add_argument("--out", default=None)
    p_acc.add_argument("--items", default="all", help="Comma ids or 'all'")
    p_acc.set_defaults(func=cmd_agent_accept)

    p_rej = agent_sub.add_parser("reject", help="Reject proposals")
    p_rej.add_argument("--run-dir", default=None)
    p_rej.add_argument("--run-id", default=None)
    p_rej.add_argument("--out", default=None)
    p_rej.add_argument("--items", default="all")
    p_rej.add_argument("--reason", default="")
    p_rej.set_defaults(func=cmd_agent_reject)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
