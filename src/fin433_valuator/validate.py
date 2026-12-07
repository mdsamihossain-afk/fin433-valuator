"""Validate upload packs against FIN433 consistency rules."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from fin433_valuator.ingest import REQUIRED_FILES, UploadPack


@dataclass
class ValidationResult:
    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def raise_if_invalid(self) -> None:
        if not self.ok:
            msg = "; ".join(self.errors)
            raise ValueError(f"Validation failed: {msg}")


def _require_number(obj: dict[str, Any], key: str, label: str, errors: list[str]) -> None:
    if key not in obj:
        errors.append(f"{label}: missing '{key}'")
        return
    val = obj[key]
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        errors.append(f"{label}: '{key}' must be a number")


def _require_str(obj: dict[str, Any], key: str, label: str, errors: list[str]) -> None:
    if key not in obj or not isinstance(obj[key], str) or not obj[key].strip():
        errors.append(f"{label}: missing/empty '{key}'")


def validate_pack(pack: UploadPack) -> ValidationResult:
    errors: list[str] = []
    warnings: list[str] = []

    exchange = str(pack.manifest.get("exchange", "")).upper()
    if exchange not in {"DSE", "US"}:
        errors.append(f"exchange must be one of 'DSE' or 'US' (got {exchange!r})")

    _require_str(pack.manifest, "ticker", "manifest", errors)
    _require_str(pack.manifest, "as_of_date", "manifest", errors)

    for role in REQUIRED_FILES:
        if role not in pack.manifest.get("files", {}):
            errors.append(f"manifest.files missing '{role}'")

    # Company
    _require_str(pack.company, "name", "company", errors)
    _require_str(pack.company, "ticker", "company", errors)
    company_ex = str(pack.company.get("exchange", "")).upper() if pack.company.get("exchange") else ""
    if company_ex and company_ex != exchange:
        warnings.append(f"company.exchange ({company_ex}) differs from manifest.exchange ({exchange})")

    # Market — single locked price/date
    _require_number(pack.market, "price", "market", errors)
    _require_str(pack.market, "as_of_date", "market", errors)
    _require_number(pack.market, "shares_outstanding", "market", errors)
    if pack.market.get("price", 0) <= 0:
        errors.append("market.price must be > 0")
    if pack.market.get("shares_outstanding", 0) <= 0:
        errors.append("market.shares_outstanding must be > 0")

    manifest_date = pack.manifest.get("as_of_date")
    market_date = pack.market.get("as_of_date")
    if manifest_date and market_date and manifest_date != market_date:
        errors.append(
            f"as_of_date mismatch: manifest={manifest_date} vs market={market_date} "
            "(single locked price/date rule)"
        )

    # Assumptions
    for key in (
        "beta",
        "rf",
        "rm",
        "tax_wacc",
        "tax_fcff",
        "rd",
        "gross_debt",
        "net_debt_fcff",
        "g",
        "industry_pe",
        "payout",
    ):
        _require_number(pack.assumptions, key, "assumptions", errors)

    weights = pack.assumptions.get("weights")
    if not isinstance(weights, dict):
        errors.append("assumptions.weights must be an object")
    else:
        for key in ("ddm_gordon", "ddm_pe", "fcff_gordon", "fcff_pe", "relative"):
            _require_number(weights, key, "assumptions.weights", errors)
        if all(k in weights for k in ("ddm_gordon", "ddm_pe", "fcff_gordon", "fcff_pe", "relative")):
            total = sum(float(weights[k]) for k in ("ddm_gordon", "ddm_pe", "fcff_gordon", "fcff_pe", "relative"))
            if abs(total - 1.0) > 1e-6:
                errors.append(f"weights must sum to 1.0 (got {total})")

    # Guard: WACC inputs must look like rates, not multiples
    rf = pack.assumptions.get("rf")
    rm = pack.assumptions.get("rm")
    rd = pack.assumptions.get("rd")
    pe = pack.assumptions.get("industry_pe")
    if isinstance(rf, (int, float)) and not (0 < rf < 0.5):
        errors.append(f"assumptions.rf looks invalid as a rate: {rf} (reject P/E-as-WACC class bugs)")
    if isinstance(rm, (int, float)) and not (0 < rm < 0.5):
        errors.append(f"assumptions.rm looks invalid as a rate: {rm}")
    if isinstance(rd, (int, float)) and not (0 <= rd < 0.5):
        errors.append(f"assumptions.rd looks invalid as a rate: {rd}")
    if isinstance(pe, (int, float)) and isinstance(rf, (int, float)) and abs(pe - rf) < 1e-9:
        errors.append("industry_pe equals rf — possible P/E / discount-rate confusion")
    if isinstance(pe, (int, float)) and pe < 1:
        warnings.append("industry_pe < 1 looks unusual for a P/E multiple")

    # Peers — subject must be excluded from averages
    peers_block = pack.peers
    subject = peers_block.get("subject_ticker") or pack.company.get("ticker_short") or pack.company.get("ticker")
    peer_list = peers_block.get("peers")
    if not isinstance(peer_list, list) or not peer_list:
        errors.append("peers.peers must be a non-empty list")
    else:
        included = [p for p in peer_list if not p.get("is_subject")]
        subjects = [p for p in peer_list if p.get("is_subject") or (
            subject and str(p.get("ticker", "")).upper() == str(subject).upper()
        )]
        if len(included) < 2:
            warnings.append(f"thin peer set: only {len(included)} peers after excluding subject")
        for p in peer_list:
            if p.get("is_subject") and p.get("include_in_avg"):
                errors.append("subject peer marked include_in_avg=true — peer P/E must exclude subject")
        # If subject appears without is_subject flag among peers used for avg
        for p in peer_list:
            tick = str(p.get("ticker", "")).upper()
            if subject and tick == str(subject).upper() and not p.get("is_subject"):
                warnings.append(
                    f"peer {tick} matches subject ticker but is_subject is false — "
                    "engine will still exclude it from averages"
                )
        if not subjects:
            warnings.append("no peer row marked is_subject; engine excludes by subject_ticker match")

    # Relative EPS build-up
    for key in ("q1_eps", "q2_eps", "q3_eps", "fy_eps"):
        _require_number(pack.relative, key, "relative", errors)

    # Forecast
    for key in ("ddm_years", "ddm_pat", "ddm_dividends", "fcff_years", "fcff_pat", "depreciation",
                "current_assets", "current_liabilities", "employee_benefit_obligations",
                "fixed_assets_at_cost", "finance_cost", "other_income"):
        if key not in pack.forecast:
            errors.append(f"forecast: missing '{key}'")
    if "ddm_pat" in pack.forecast and "ddm_years" in pack.forecast:
        if len(pack.forecast["ddm_pat"]) != len(pack.forecast["ddm_years"]):
            errors.append("forecast: ddm_pat length must match ddm_years")
        if len(pack.forecast["ddm_pat"]) != 5:
            warnings.append("forecast: expected 5 DDM projection years")
    if "fcff_pat" in pack.forecast and "fcff_years" in pack.forecast:
        if len(pack.forecast["fcff_pat"]) != len(pack.forecast["fcff_years"]):
            errors.append("forecast: fcff_pat length must match fcff_years")
        if len(pack.forecast["fcff_pat"]) != 6:
            warnings.append("forecast: expected 6 FCFF years (base + 5)")

    if not pack.income_statement:
        errors.append("income_statement is empty")
    if not pack.balance_sheet:
        errors.append("balance_sheet is empty")

    g = pack.assumptions.get("g")
    rf_v = pack.assumptions.get("rf")
    if isinstance(g, (int, float)) and isinstance(rf_v, (int, float)) and g >= rf_v:
        warnings.append("long-term g >= rf; Gordon models may be unstable vs CAPM rE")

    # Standards-driven required field gate (if provided in manifest.standards)
    standards = pack.manifest.get("standards")
    if isinstance(standards, dict):
        required = standards.get("required_fields")
        if isinstance(required, dict):
            for section, fields in required.items():
                obj = getattr(pack, section, None)
                if isinstance(fields, list) and isinstance(obj, dict):
                    for field in fields:
                        if obj.get(field) in (None, "", []):
                            errors.append(f"required-field gate: missing {section}.{field}")
        source_notes = standards.get("source_notes")
        if not source_notes:
            warnings.append("standards.source_notes missing; confidence likely reduced")

    return ValidationResult(ok=not errors, errors=errors, warnings=warnings)
