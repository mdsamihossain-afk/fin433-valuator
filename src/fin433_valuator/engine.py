"""Pure valuation engine — WACC, DDM, FCFF, relative, weighted IV."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from fin433_valuator.ingest import UploadPack
from fin433_valuator.peer_diff import compute_peer_decision_diff
from fin433_valuator.standards import evaluate_standards


SCHEMA_VERSION = "1.0.0"


def _round_iv(x: float) -> float:
    return round(x, 8)


def peer_averages(peers_block: dict[str, Any], subject_ticker: str) -> dict[str, float]:
    """Peer means with subject excluded (consistency guard)."""
    subject = str(subject_ticker).upper()
    peers = peers_block.get("peers") or []
    included = []
    for p in peers:
        tick = str(p.get("ticker", "")).upper()
        if p.get("is_subject"):
            continue
        if tick == subject:
            continue
        included.append(p)
    if not included:
        raise ValueError("No peers remain after excluding subject")

    def mean(key: str) -> float:
        vals = [float(p[key]) for p in included if p.get(key) is not None]
        if not vals:
            raise ValueError(f"No peer values for '{key}'")
        return sum(vals) / len(vals)

    return {
        "pe": mean("pe"),
        "pb": mean("pb"),
        "roa": mean("roa"),
        "roe": mean("roe"),
        "n": float(len(included)),
    }


def compute_wacc(market: dict[str, Any], assumptions: dict[str, Any]) -> dict[str, float]:
    price = float(market["price"])
    shares = float(market["shares_outstanding"])
    beta = float(assumptions["beta"])
    rf = float(assumptions["rf"])
    rm = float(assumptions["rm"])
    rd = float(assumptions["rd"])
    tax = float(assumptions["tax_wacc"])
    debt = float(assumptions["gross_debt"])

    equity = price * shares
    re = rf + beta * (rm - rf)
    total = equity + debt
    we = equity / total
    wd = debt / total
    wacc = re * we + rd * wd * (1.0 - tax)

    # Guard: WACC must look like a discount rate, not a multiple
    if wacc > 1.0 or wacc < 0:
        raise ValueError(f"Computed WACC {wacc} is not a plausible discount rate")
    if abs(wacc - float(assumptions.get("industry_pe", -1))) < 1e-6:
        raise ValueError("WACC equals industry_pe — P/E-as-WACC abuse detected")

    return {
        "cost_of_equity": re,
        "wacc": wacc,
        "equity_value": equity,
        "debt_value": debt,
        "weight_equity": we,
        "weight_debt": wd,
    }


def compute_fcff_series(forecast: dict[str, Any], tax_fcff: float) -> list[float]:
    """Assemble FCFF for projection years (skip base year 0) using Square signing."""
    n = len(forecast["fcff_years"])
    pat = [float(x) for x in forecast["fcff_pat"]]
    dep = [float(x) for x in forecast["depreciation"]]
    ca = [float(x) for x in forecast["current_assets"]]
    cl = [float(x) for x in forecast["current_liabilities"]]
    ebo = [float(x) for x in forecast["employee_benefit_obligations"]]
    fa = [float(x) for x in forecast["fixed_assets_at_cost"]]
    fin = [float(x) for x in forecast["finance_cost"]]
    oth = [float(x) for x in forecast["other_income"]]

    tcl = [cl[i] + ebo[i] for i in range(n)]
    # signed ΔCA / ΔFA cells = -(Δ); FCFF formula subtracts those cells → net +Δ effect inverted as in model
    d_ca_signed = [0.0] + [-(ca[i] - ca[i - 1]) for i in range(1, n)]
    d_tcl = [0.0] + [tcl[i] - tcl[i - 1] for i in range(1, n)]
    d_fa_signed = [0.0] + [-(fa[i] - fa[i - 1]) for i in range(1, n)]
    at_fin = [fin[i] * (1.0 - tax_fcff) for i in range(n)]
    at_oth = [oth[i] * (1.0 - tax_fcff) for i in range(n)]

    fcff: list[float] = []
    for i in range(1, n):
        # = PAT + Dep - dCA_signed + dTCL - dFA_signed + AT_fin - AT_oth
        val = pat[i] + dep[i] - d_ca_signed[i] + d_tcl[i] - d_fa_signed[i] + at_fin[i] - at_oth[i]
        fcff.append(val)
    return fcff


def compute_ddm(
    forecast: dict[str, Any],
    shares: float,
    re: float,
    g: float,
    industry_pe: float,
) -> dict[str, float]:
    pat = [float(x) for x in forecast["ddm_pat"]]
    div = [float(x) for x in forecast["ddm_dividends"]]
    eps = [p / shares for p in pat]
    dps = [d / shares for d in div]
    if re <= g:
        raise ValueError(f"Gordon DDM requires rE > g (got rE={re}, g={g})")

    tv_gordon = dps[-1] * (1.0 + g) / (re - g)
    tv_pe = eps[-1] * industry_pe

    pv_g = 0.0
    pv_pe = 0.0
    for t, (d, e) in enumerate(zip(dps, eps), start=1):
        cf_g = d + (tv_gordon if t == 5 else 0.0)
        cf_pe = d + (tv_pe if t == 5 else 0.0)
        disc = (1.0 + re) ** t
        pv_g += cf_g / disc
        pv_pe += cf_pe / disc

    return {
        "ddm_gordon": _round_iv(pv_g),
        "ddm_pe": _round_iv(pv_pe),
        "eps": eps,
        "dps": dps,
        "tv_gordon": tv_gordon,
        "tv_pe": tv_pe,
    }


def compute_fcff_iv(
    fcff: list[float],
    forecast: dict[str, Any],
    wacc: float,
    g: float,
    industry_pe: float,
    shares: float,
    net_debt: float,
) -> dict[str, float]:
    if wacc <= g:
        raise ValueError(f"Gordon FCFF requires WACC > g (got WACC={wacc}, g={g})")
    if len(fcff) != 5:
        raise ValueError(f"Expected 5 FCFF projection years, got {len(fcff)}")

    pv_cf = sum(fcff[t] / ((1.0 + wacc) ** (t + 1)) for t in range(5))
    tv_g = fcff[-1] * (1.0 + g) / (wacc - g)
    pv_tv_g = tv_g / ((1.0 + wacc) ** 5)
    ev_g = pv_cf + pv_tv_g
    eq_g = ev_g - net_debt

    ni_t5 = float(forecast["fcff_pat"][-1])
    tv_pe = ni_t5 * industry_pe
    pv_tv_pe = tv_pe / ((1.0 + wacc) ** 5)
    ev_pe = pv_cf + pv_tv_pe
    eq_pe = ev_pe - net_debt

    return {
        "fcff_series": fcff,
        "fcff_gordon": _round_iv(eq_g / shares),
        "fcff_pe": _round_iv(eq_pe / shares),
        "tv_gordon": tv_g,
        "tv_pe": tv_pe,
        "ev_gordon": ev_g,
        "ev_pe": ev_pe,
    }


def compute_relative(
    relative: dict[str, Any],
    industry_pe: float,
) -> dict[str, float]:
    q1 = float(relative["q1_eps"])
    q2 = float(relative["q2_eps"])
    q3 = float(relative["q3_eps"])
    fy = float(relative["fy_eps"])
    q4 = fy / 4.0
    ttm = q1 + q2 + q3 + q4
    iv = industry_pe * ttm
    return {
        "q4_eps": q4,
        "ttm_eps": ttm,
        "relative": _round_iv(iv),
    }


def weighted_iv(methods: dict[str, float], weights: dict[str, float]) -> dict[str, Any]:
    keys = ("ddm_gordon", "ddm_pe", "fcff_gordon", "fcff_pe", "relative")
    total_w = sum(float(weights[k]) for k in keys)
    if abs(total_w - 1.0) > 1e-6:
        raise ValueError(f"Weights must sum to 1.0 (got {total_w})")
    contrib = {k: float(weights[k]) * float(methods[k]) for k in keys}
    iv = sum(contrib.values())
    return {"weighted_iv": _round_iv(iv), "contributions": contrib}


def recommendation(upside: float) -> str:
    if upside > 0.15:
        return "BUY"
    if upside > -0.15:
        return "HOLD"
    return "SELL"


def _assumptions_hash(assumptions: dict[str, Any]) -> str:
    blob = json.dumps(assumptions, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def run_valuation(pack: UploadPack, warnings: list[str] | None = None) -> dict[str, Any]:
    """Build canonical valuation snapshot from an upload pack."""
    warnings = list(warnings or [])
    market = pack.market
    assumptions = pack.assumptions
    weights = assumptions["weights"]

    subject = (
        pack.peers.get("subject_ticker")
        or pack.company.get("ticker_short")
        or pack.company.get("ticker")
    )

    # Prefer locked Cover industry_pe when provided; still compute peer avg for audit
    peer_avgs = peer_averages(pack.peers, str(subject))
    industry_pe = float(assumptions.get("industry_pe", peer_avgs["pe"]))
    if abs(industry_pe - peer_avgs["pe"]) > 0.05:
        warnings.append(
            f"assumptions.industry_pe={industry_pe} differs from live peer mean excl subject "
            f"{peer_avgs['pe']:.4f}"
        )

    wacc = compute_wacc(market, assumptions)
    ddm = compute_ddm(
        pack.forecast,
        float(market["shares_outstanding"]),
        wacc["cost_of_equity"],
        float(assumptions["g"]),
        industry_pe,
    )
    fcff_series = compute_fcff_series(pack.forecast, float(assumptions["tax_fcff"]))
    fcff = compute_fcff_iv(
        fcff_series,
        pack.forecast,
        wacc["wacc"],
        float(assumptions["g"]),
        industry_pe,
        float(market["shares_outstanding"]),
        float(assumptions["net_debt_fcff"]),
    )
    rel = compute_relative(pack.relative, industry_pe)

    methods = {
        "ddm_gordon": ddm["ddm_gordon"],
        "ddm_pe": ddm["ddm_pe"],
        "fcff_gordon": fcff["fcff_gordon"],
        "fcff_pe": fcff["fcff_pe"],
        "relative": rel["relative"],
    }
    blend = weighted_iv(methods, weights)
    price = float(market["price"])
    upside = blend["weighted_iv"] / price - 1.0
    ahash = _assumptions_hash(assumptions)
    job_id = (
        f"{pack.manifest.get('exchange','DSE')}|"
        f"{pack.manifest.get('ticker')}|"
        f"{market['as_of_date']}|"
        f"{ahash}|{pack.upload_hash}"
    )

    snapshot: dict[str, Any] = {
        "meta": {
            "schema_version": SCHEMA_VERSION,
            "as_of_date": market["as_of_date"],
            "exchange": pack.manifest.get("exchange", "DSE"),
            "ticker": pack.manifest.get("ticker"),
            "job_identity": job_id,
            "upload_snapshot_hash": pack.upload_hash,
            "assumptions_hash": ahash,
            "provenance": pack.provenance,
            "warnings": warnings,
        },
        "company": pack.company,
        "market": {
            "price": price,
            "as_of_date": market["as_of_date"],
            "shares_outstanding": float(market["shares_outstanding"]),
            "week52_low": market.get("week52_low"),
            "week52_high": market.get("week52_high"),
        },
        "assumptions": assumptions,
        "wacc": wacc,
        "methods": methods,
        "weights": {
            "ddm_gordon": float(weights["ddm_gordon"]),
            "ddm_pe": float(weights["ddm_pe"]),
            "fcff_gordon": float(weights["fcff_gordon"]),
            "fcff_pe": float(weights["fcff_pe"]),
            "relative": float(weights["relative"]),
            "source_of_truth": "Weights_Football",
        },
        "outputs": {
            "weighted_iv": blend["weighted_iv"],
            "market_price": price,
            "upside": upside,
            "recommendation": recommendation(upside),
            "contributions": blend["contributions"],
        },
        "peers": {
            "subject_ticker": subject,
            "rows": pack.peers.get("peers", []),
            "averages_excl_subject": peer_avgs,
            "industry_pe_used": industry_pe,
        },
        "peer_decision_diff": compute_peer_decision_diff(
            pack.peers,
            str(subject),
            top_n=5,
            source_label="upload_peers",
        ),
        "forecast": pack.forecast,
        "relative_inputs": {
            **pack.relative,
            "q4_eps": rel["q4_eps"],
            "ttm_eps": rel["ttm_eps"],
        },
        "detail": {
            "ddm": {k: v for k, v in ddm.items() if k not in methods},
            "fcff": {k: v for k, v in fcff.items() if k not in ("fcff_gordon", "fcff_pe")},
        },
        "statements": {
            "income_statement": pack.income_statement,
            "balance_sheet": pack.balance_sheet,
        },
        "ratios": pack.ratios,
        "football_ranges": pack.football_ranges,
    }
    standards = evaluate_standards(pack, snapshot)
    snapshot["standards"] = {
        "decision_grade": standards.decision_grade,
        "confidence_label": standards.confidence_label,
        "checks": standards.checks,
        "unresolved_blockers": standards.unresolved_blockers,
        "notes": standards.notes,
        "method_quality": standards.method_quality,
        "source_hierarchy": pack.manifest.get("standards", {}).get("source_hierarchy", []),
        "source_notes": pack.manifest.get("standards", {}).get("source_notes", []),
    }
    if isinstance(pack.extra_metadata.get("provenance_file"), dict):
        snapshot["standards"]["provenance_file"] = pack.extra_metadata["provenance_file"]
    if isinstance(pack.extra_metadata.get("reconciliation"), dict):
        snapshot["standards"]["reconciliation"] = pack.extra_metadata["reconciliation"]
    return snapshot
