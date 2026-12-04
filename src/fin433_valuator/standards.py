"""Decision-grade standards and quality gate evaluation."""

from __future__ import annotations

from dataclasses import dataclass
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


@dataclass
class StandardsResult:
    decision_grade: bool
    confidence_label: str
    checks: list[dict[str, Any]]
    unresolved_blockers: list[str]
    notes: list[str]


def _check(name: str, passed: bool, severity: str = "error", detail: str = "") -> dict[str, Any]:
    return {"name": name, "passed": passed, "severity": severity, "detail": detail}


def evaluate_standards(pack: UploadPack, snapshot: dict[str, Any]) -> StandardsResult:
    checks: list[dict[str, Any]] = []
    blockers: list[str] = []
    notes: list[str] = []
    meta = pack.manifest.get("standards", {})
    required = meta.get("required_fields", {})
    source_notes = meta.get("source_notes", [])
    warnings = snapshot.get("meta", {}).get("warnings", [])

    # 1) Source hierarchy / provenance presence
    checks.append(
        _check(
            "provenance_present",
            bool(pack.provenance or source_notes),
            "error",
            "At least one provenance/source note must be attached.",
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

    # 4) Required-field gates
    missing_required = []
    for section, fields in required.items():
        data = getattr(pack, section, None)
        if isinstance(data, dict):
            for field in fields:
                val = data.get(field)
                if val in (None, "", []):
                    missing_required.append(f"{section}.{field}")
    checks.append(
        _check(
            "required_fields_complete",
            not missing_required,
            "error",
            f"Missing required fields: {', '.join(missing_required)}" if missing_required else "",
        )
    )

    # 5) Source confidence approximation
    source_types: list[str] = []
    for item in source_notes:
        st = item.get("source_type")
        if isinstance(st, str):
            source_types.append(st)
    if not source_types:
        source_types = ["manual_estimate"] if warnings else ["secondary_data_vendor"]

    avg_rank = sum(SOURCE_RANK.get(s, 4) for s in source_types) / max(len(source_types), 1)
    has_imputation_note = any("imput" in str(w).lower() for w in warnings)
    if avg_rank <= 1.8 and not has_imputation_note:
        confidence = "high"
    elif avg_rank <= 2.8:
        confidence = "medium"
    else:
        confidence = "low"

    checks.append(
        _check(
            "confidence_not_low",
            confidence != "low",
            "warning",
            f"Estimated confidence = {confidence}",
        )
    )

    for c in checks:
        if not c["passed"] and c["severity"] == "error":
            blockers.append(c["name"])

    if has_imputation_note:
        notes.append("Imputation detected in warnings; disclose sensitivity before recommendation.")
    if missing_required:
        notes.append("Required field gate failed; decision-grade status must be NO.")

    decision_grade = len(blockers) == 0 and confidence in {"high", "medium"}
    return StandardsResult(
        decision_grade=decision_grade,
        confidence_label=confidence,
        checks=checks,
        unresolved_blockers=blockers,
        notes=notes,
    )

