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

# Forward / IV-driver categories that must be provenance-covered for "high".
_FORWARD_COVER_KEYS = (
    "assumption",
    "assumptions",
    "forecast",
    "relative",
    "wacc",
    "beta",
    "terminal",
    "eps",
    "model",
)


@dataclass
class StandardsResult:
    decision_grade: bool
    confidence_label: str
    checks: list[dict[str, Any]]
    unresolved_blockers: list[str]
    notes: list[str]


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
    for item in list(meta.get("source_notes") or []) + list(
        (pack.extra_metadata.get("provenance_file") or {}).get("source_notes") or []
        if isinstance(pack.extra_metadata.get("provenance_file"), dict)
        else []
    ):
        if not isinstance(item, dict):
            continue
        key = _note_key(item)
        if key in seen:
            continue
        seen.add(key)
        notes.append(item)
    return notes


def _covers_forward_inputs(source_note_rows: list[dict[str, Any]]) -> bool:
    """True when provenance explicitly addresses assumptions/forecast/relative IV drivers."""
    for item in source_note_rows:
        covers = item.get("covers") or []
        cover_blob = " ".join(str(c).lower() for c in covers) if isinstance(covers, list) else str(covers).lower()
        blob = f"{item.get('name', '')} {item.get('detail', '')} {cover_blob}".lower()
        if any(k in blob for k in _FORWARD_COVER_KEYS):
            return True
    return False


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

    # 1) Source hierarchy / provenance presence
    checks.append(
        _check(
            "provenance_present",
            bool(pack.provenance or source_note_rows),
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

    # 4) Required-field gates (fail-closed for incomplete packs)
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
    # Fail-closed: undeclared sources default to manual_estimate (low), not an optimistic vendor label.
    source_types: list[str] = []
    for item in source_note_rows:
        st = item.get("source_type")
        if isinstance(st, str) and st.strip():
            source_types.append(st.strip())
    if not source_types:
        source_types = ["manual_estimate"]
        notes.append("No source_notes declared; confidence treated as low until provenance is attached.")

    avg_rank = sum(SOURCE_RANK.get(s, 4) for s in source_types) / max(len(source_types), 1)
    warning_blob = " ".join(str(w).lower() for w in warnings)
    # Soft-fail transport notes (yahoo/sec/reddit HTTP errors) are not imputation.
    has_imputation_note = any(
        token in warning_blob
        for token in ("imput", "fabricat", "placeholder market", "demo market")
    )
    has_manual = "manual_estimate" in source_types
    forward_covered = _covers_forward_inputs(source_note_rows)

    # High requires primary-leaning ranks, no imputation, no manual_estimate tags, and
    # explicit provenance for forward/IV drivers — market+audit filings alone cannot earn high.
    eligible_for_high = (
        avg_rank <= 1.8
        and not has_imputation_note
        and not has_manual
        and forward_covered
    )
    if eligible_for_high:
        confidence = "high"
    elif avg_rank <= 3.0:
        confidence = "medium"
        if has_manual:
            notes.append(
                "manual_estimate present in source_notes; confidence capped at medium (not high)."
            )
        elif not forward_covered:
            notes.append(
                "Forward/IV-driver provenance (assumptions/forecast/relative) not declared; "
                "confidence capped at medium — market/statements alone cannot earn high."
            )
    else:
        confidence = "low"

    if has_imputation_note:
        notes.append("Imputation detected in warnings; disclose sensitivity before recommendation.")

    checks.append(
        _check(
            "confidence_not_low",
            confidence != "low",
            "warning",
            f"Estimated confidence = {confidence} (avg_source_rank={avg_rank:.2f})",
        )
    )

    for c in checks:
        if not c["passed"] and c["severity"] == "error":
            blockers.append(c["name"])

    if missing_required:
        notes.append("Required field gate failed; decision-grade status must be NO.")

    # Low confidence blocks decision-grade even when error blockers are empty.
    decision_grade = len(blockers) == 0 and confidence in {"high", "medium"}
    return StandardsResult(
        decision_grade=decision_grade,
        confidence_label=confidence,
        checks=checks,
        unresolved_blockers=blockers,
        notes=notes,
    )
