"""Decision-grade standards and quality gate evaluation.

Confidence / score ranking is driven primarily by valuation **methods used**
(DDM, FCFF, relative): coverage, disclosed weights, forecast completeness for
those methods, and inter-method IV contradiction. Provenance remains a
fail-closed CFA gate for decision_grade and must not alone rank one complete
pack above another.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from fin433_valuator.ingest import UploadPack


SOURCE_RANK = {
    "exchange": 1,
    "sec_filing": 1,
    "company_audited_report": 1,
    "company_interim_report": 2,
    "regulator": 2,
    "secondary_data_vendor": 3,
    "manual_estimate": 4,
}

METHOD_KEYS = ("ddm_gordon", "ddm_pe", "fcff_gordon", "fcff_pe", "relative")
FCFF_FORECAST_KEYS = (
    "fcff_pat",
    "depreciation",
    "current_assets",
    "current_liabilities",
    "employee_benefit_obligations",
    "fixed_assets_at_cost",
    "finance_cost",
    "other_income",
)


@dataclass
class StandardsResult:
    decision_grade: bool
    confidence_label: str
    checks: list[dict[str, Any]]
    unresolved_blockers: list[str]
    notes: list[str]
    method_quality: dict[str, Any] = field(default_factory=dict)


def _check(name: str, passed: bool, severity: str = "error", detail: str = "") -> dict[str, Any]:
    return {"name": name, "passed": passed, "severity": severity, "detail": detail}


def _note_key(item: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(item.get("source_type") or "").strip(),
        str(item.get("name") or "").strip(),
        str(item.get("detail") or "").strip(),
    )


def _iter_source_notes(pack: UploadPack, meta: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect unique source notes from manifest standards and provenance file."""
    notes: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    prov = pack.extra_metadata.get("provenance_file")
    extra_notes = prov.get("source_notes") or [] if isinstance(prov, dict) else []
    for item in list(meta.get("source_notes") or []) + list(extra_notes):
        if not isinstance(item, dict):
            continue
        key = _note_key(item)
        if key in seen:
            continue
        seen.add(key)
        notes.append(item)
    return notes


def _is_demo_or_manual_only(source_note_rows: list[dict[str, Any]], pack: UploadPack) -> bool:
    """Fail-closed demo packs: only manual_estimate and/or explicit demo markers."""
    types = [
        str(item.get("source_type") or "").strip()
        for item in source_note_rows
        if isinstance(item.get("source_type"), str) and str(item.get("source_type")).strip()
    ]
    if not types:
        return True
    only_manual = all(t == "manual_estimate" for t in types)
    blob = " ".join(
        f"{item.get('name', '')} {item.get('detail', '')}".lower() for item in source_note_rows
    )
    demo_named = "demo" in blob
    prov = pack.extra_metadata.get("provenance_file")
    used_live = None
    if isinstance(prov, dict):
        used_live = (prov.get("fetch_context") or {}).get("used_live_data")
    return only_manual and (demo_named or used_live is False or used_live is None)


def score_method_quality(pack: UploadPack, snapshot: dict[str, Any]) -> dict[str, Any]:
    """
    Primary confidence driver: methods used and how defensible the blend is.

    Score components (max 100):
      - coverage of weighted methods with positive IVs (40)
      - DDM / FCFF / relative family weight balance (25)
      - weights sum to 1.0 (10)
      - forecast/relative inputs complete for weighted families (15)
      - low inter-method IV contradiction (10)
    """
    methods = snapshot.get("methods") or {}
    weights = snapshot.get("weights") or {}
    forecast = pack.forecast or {}
    relative = pack.relative or {}
    notes: list[str] = []
    score = 0.0

    active: list[str] = []
    unused_computed: list[str] = []
    weighted_missing: list[str] = []
    for key in METHOD_KEYS:
        try:
            iv = float(methods.get(key) or 0)
        except (TypeError, ValueError):
            iv = 0.0
        try:
            w = float(weights.get(key) or 0)
        except (TypeError, ValueError):
            w = 0.0
        if iv > 0 and w > 0:
            active.append(key)
            score += 8.0
        elif w > 0:
            weighted_missing.append(key)
            notes.append(f"Method {key} is weighted but IV is missing/nonpositive.")
        elif iv > 0:
            unused_computed.append(key)
            notes.append(f"Method {key} is computed but weight is zero (unused in blend).")

    w_ddm = float(weights.get("ddm_gordon") or 0) + float(weights.get("ddm_pe") or 0)
    w_fcff = float(weights.get("fcff_gordon") or 0) + float(weights.get("fcff_pe") or 0)
    w_rel = float(weights.get("relative") or 0)
    family_weights = {"ddm": w_ddm, "fcff": w_fcff, "relative": w_rel}
    families_ok: list[str] = []
    for name, w in family_weights.items():
        if w >= 0.15:
            score += 25.0 / 3.0
            families_ok.append(name)
        elif w >= 0.05:
            score += 10.0 / 3.0
            notes.append(f"Method family '{name}' underweighted in blend (w={w:.2f} < 0.15).")
        else:
            notes.append(f"Method family '{name}' missing/near-zero in blend (w={w:.2f}).")

    try:
        total_w = sum(float(weights.get(k) or 0) for k in METHOD_KEYS)
    except (TypeError, ValueError):
        total_w = 0.0
    if abs(total_w - 1.0) <= 1e-6:
        score += 10.0
    else:
        notes.append(f"Weights must sum to 1.0 for a defensible blend (got {total_w:.4f}).")

    # Forecast / input completeness for families that actually receive weight.
    if w_ddm > 0:
        if (
            len(forecast.get("ddm_years") or []) >= 5
            and len(forecast.get("ddm_pat") or []) >= 5
            and len(forecast.get("ddm_dividends") or []) >= 5
        ):
            score += 5.0
        else:
            notes.append("DDM forecast arrays incomplete for weighted DDM methods.")
    if w_fcff > 0:
        years_ok = len(forecast.get("fcff_years") or []) >= 6
        arrays_ok = all(len(forecast.get(k) or []) >= 6 for k in FCFF_FORECAST_KEYS)
        if years_ok and arrays_ok:
            score += 5.0
        else:
            notes.append("FCFF bridge arrays incomplete for weighted FCFF methods.")
    if w_rel > 0:
        if all(relative.get(k) not in (None, "", []) for k in ("q1_eps", "q2_eps", "q3_eps", "fy_eps")):
            score += 5.0
        else:
            notes.append("Relative EPS inputs incomplete for weighted relative method.")

    ivs = []
    for key in active:
        try:
            ivs.append(float(methods[key]))
        except (TypeError, ValueError, KeyError):
            continue
    iv_ratio = None
    if len(ivs) >= 2 and min(ivs) > 0:
        iv_ratio = max(ivs) / min(ivs)
        if iv_ratio <= 3.0:
            score += 10.0
        elif iv_ratio <= 5.0:
            score += 6.0
            notes.append(f"Material method IV dispersion (max/min={iv_ratio:.2f}).")
        elif iv_ratio <= 8.0:
            score += 2.0
            notes.append(f"High method IV contradiction (max/min={iv_ratio:.2f}).")
        else:
            notes.append(f"Severe method IV contradiction (max/min={iv_ratio:.2f}).")

    # High eligibility: all three method families meaningfully used + not severely contradictory.
    balanced_families = all(family_weights[f] >= 0.15 for f in ("ddm", "fcff", "relative"))
    low_contradiction = iv_ratio is not None and iv_ratio <= 5.0
    full_coverage = len(active) == len(METHOD_KEYS)

    return {
        "score": round(score, 2),
        "active_methods": active,
        "unused_computed_methods": unused_computed,
        "weighted_missing_methods": weighted_missing,
        "family_weights": family_weights,
        "families_balanced": balanced_families,
        "full_method_coverage": full_coverage,
        "iv_max_min_ratio": None if iv_ratio is None else round(iv_ratio, 4),
        "low_contradiction": low_contradiction,
        "eligible_for_high": bool(
            score >= 80 and full_coverage and balanced_families and low_contradiction
        ),
        "notes": notes,
    }


def evaluate_standards(pack: UploadPack, snapshot: dict[str, Any]) -> StandardsResult:
    checks: list[dict[str, Any]] = []
    blockers: list[str] = []
    notes: list[str] = []
    meta = pack.manifest.get("standards", {})
    if not isinstance(meta, dict):
        meta = {}
    required = meta.get("required_fields", {})
    if not isinstance(required, dict):
        required = {}
    source_note_rows = _iter_source_notes(pack, meta)
    warnings = snapshot.get("meta", {}).get("warnings", [])

    # 1) Provenance presence (ingest hashes and/or declared notes)
    checks.append(
        _check(
            "provenance_present",
            bool(pack.provenance or source_note_rows),
            "error",
            "At least one provenance/source note must be attached.",
        )
    )

    # Declared source notes are required for decision-grade (fail-closed).
    checks.append(
        _check(
            "source_notes_declared",
            bool(source_note_rows),
            "error",
            "Declared source_notes required for decision-grade; file hashes alone are insufficient.",
        )
    )

    # 2) Timestamp locking
    market_date = pack.market.get("as_of_date")
    manifest_date = pack.manifest.get("as_of_date")
    checks.append(
        _check(
            "timestamp_locked",
            bool(market_date and manifest_date and market_date == manifest_date),
            "error",
            "market.as_of_date must match manifest.as_of_date.",
        )
    )

    # 3) Contradiction checks
    peer_rows = pack.peers.get("peers", [])
    subject = str(pack.peers.get("subject_ticker") or pack.company.get("ticker", "")).upper()
    subject_in_avg = any(
        (str(p.get("ticker", "")).upper() == subject and not p.get("is_subject")) for p in peer_rows
    )
    checks.append(
        _check(
            "peer_excludes_subject",
            not subject_in_avg,
            "error",
            "Subject ticker must be excluded from peer averages.",
        )
    )

    price = float(pack.market.get("price", 0) or 0)
    low = pack.market.get("week52_low")
    high = pack.market.get("week52_high")
    in_range = True
    if isinstance(low, (int, float)) and isinstance(high, (int, float)):
        in_range = low <= price <= high
    checks.append(
        _check(
            "price_in_52w_range",
            in_range,
            "warning",
            "Locked market price should lie within 52-week range when provided.",
        )
    )

    wacc = float(snapshot.get("wacc", {}).get("wacc", 0) or 0)
    checks.append(
        _check(
            "wacc_reasonable_range",
            0.06 <= wacc <= 0.20,
            "warning",
            "WACC outside 6%-20% requires explicit defense.",
        )
    )

    # 4) Required-field gates (fail-closed for incomplete packs)
    missing_required = []
    for section, fields in required.items():
        data = getattr(pack, section, None)
        if isinstance(data, dict):
            for field_name in fields:
                val = data.get(field_name)
                if val in (None, "", []):
                    missing_required.append(f"{section}.{field_name}")
    checks.append(
        _check(
            "required_fields_complete",
            not missing_required,
            "error",
            f"Missing required fields: {', '.join(missing_required)}" if missing_required else "",
        )
    )

    # 5) Method-first confidence (primary ranking signal)
    method_quality = score_method_quality(pack, snapshot)
    notes.extend(method_quality.get("notes") or [])

    warning_blob = " ".join(str(w).lower() for w in warnings)
    has_imputation_note = any(
        token in warning_blob
        for token in ("imput", "fabricat", "placeholder market", "demo market")
    )
    demo_fail_closed = _is_demo_or_manual_only(source_note_rows, pack)

    method_score = float(method_quality.get("score") or 0)
    if demo_fail_closed:
        confidence = "low"
        notes.append(
            "Demo/manual-only provenance fail-closed for publication confidence; "
            "method score retained for diagnostics only."
        )
    elif has_imputation_note and method_score >= 80 and method_quality.get("eligible_for_high"):
        confidence = "medium"
        notes.append("Imputation warnings present; method confidence capped at medium.")
    elif method_quality.get("eligible_for_high"):
        confidence = "high"
    elif method_score >= 55:
        confidence = "medium"
        if not method_quality.get("families_balanced"):
            notes.append(
                "Confidence medium: method blend underweights a core family "
                "(DDM/FCFF/relative); methods used drive ranking over provenance labels."
            )
        elif not method_quality.get("low_contradiction"):
            notes.append(
                "Confidence medium: method IV contradiction keeps score below high."
            )
    else:
        confidence = "low"
        notes.append("Method coverage/weights/forecast completeness too weak for medium confidence.")

    if has_imputation_note and "Imputation" not in ";".join(notes):
        notes.append("Imputation detected in warnings; disclose sensitivity before recommendation.")

    checks.append(
        _check(
            "method_blend_defensible",
            method_score >= 55 and not demo_fail_closed,
            "warning",
            (
                f"method_quality_score={method_score:.1f}; "
                f"families={method_quality.get('family_weights')}; "
                f"iv_max_min={method_quality.get('iv_max_min_ratio')}"
            ),
        )
    )
    checks.append(
        _check(
            "confidence_not_low",
            confidence != "low",
            "warning",
            f"Estimated confidence = {confidence} (method_quality_score={method_score:.1f})",
        )
    )

    for c in checks:
        if not c["passed"] and c["severity"] == "error":
            blockers.append(c["name"])

    if missing_required:
        notes.append("Required field gate failed; decision-grade status must be NO.")
    if demo_fail_closed and "source_notes_declared" not in blockers:
        # Keep decision_grade false for demo-only packs even when notes exist.
        notes.append("Demo/manual-only pack cannot be decision-grade.")

    decision_grade = (
        len(blockers) == 0
        and confidence in {"high", "medium"}
        and not demo_fail_closed
    )
    return StandardsResult(
        decision_grade=decision_grade,
        confidence_label=confidence,
        checks=checks,
        unresolved_blockers=blockers,
        notes=notes,
        method_quality=method_quality,
    )
