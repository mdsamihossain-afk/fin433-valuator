"""Upload-only ingest for DSE valuation packs."""

from __future__ import annotations

import csv
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


REQUIRED_FILES = (
    "company",
    "market",
    "assumptions",
    "peers",
    "relative",
    "forecast",
    "income_statement",
    "balance_sheet",
)


@dataclass
class UploadPack:
    root: Path
    manifest: dict[str, Any]
    company: dict[str, Any]
    market: dict[str, Any]
    assumptions: dict[str, Any]
    peers: dict[str, Any]
    relative: dict[str, Any]
    forecast: dict[str, Any]
    income_statement: list[list[Any]]
    balance_sheet: list[list[Any]]
    ratios: dict[str, Any] = field(default_factory=dict)
    football_ranges: dict[str, Any] = field(default_factory=dict)
    extra_metadata: dict[str, Any] = field(default_factory=dict)
    provenance: list[dict[str, Any]] = field(default_factory=list)
    upload_hash: str = ""


def _read_json(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError(f"{path.name}: expected JSON object")
    return data


def _read_table(path: Path) -> list[list[Any]]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        with path.open(encoding="utf-8", newline="") as f:
            return [list(row) for row in csv.reader(f)]
    if suffix in {".xlsx", ".xlsm"}:
        from openpyxl import load_workbook

        wb = load_workbook(path, data_only=True, read_only=True)
        ws = wb.active
        rows: list[list[Any]] = []
        for row in ws.iter_rows(values_only=True):
            rows.append(list(row))
        wb.close()
        return rows
    if suffix == ".json":
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return raw
        raise ValueError(f"{path.name}: JSON table must be an array of rows")
    raise ValueError(f"Unsupported table format: {path.suffix}")


def _file_digest(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def load_upload_pack(uploads_dir: Path | str) -> UploadPack:
    root = Path(uploads_dir)
    if not root.is_dir():
        raise FileNotFoundError(f"Uploads directory not found: {root}")

    manifest_path = root / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(
            f"Missing manifest.json in {root}. Run `fin433-valuator init` for a sample pack."
        )

    manifest = _read_json(manifest_path)
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise ValueError("manifest.files must be an object mapping roles → filenames")

    missing = [k for k in REQUIRED_FILES if k not in files]
    if missing:
        raise ValueError(f"manifest.files missing required keys: {', '.join(missing)}")

    provenance: list[dict[str, Any]] = []
    digest = hashlib.sha256()
    resolved: dict[str, Path] = {}

    for role, rel in files.items():
        path = root / str(rel)
        if not path.exists():
            raise FileNotFoundError(f"Missing upload file for '{role}': {path}")
        resolved[role] = path
        file_hash = _file_digest(path)
        digest.update(role.encode())
        digest.update(file_hash.encode())
        provenance.append(
            {
                "role": role,
                "filename": path.name,
                "sha256": file_hash,
                "ingested_at": datetime.now(timezone.utc).isoformat(),
            }
        )

    optional_ratios = resolved.get("ratios")
    optional_football = resolved.get("football_ranges")
    optional_provenance = resolved.get("provenance")
    optional_reconciliation = resolved.get("reconciliation")
    optional_standards = manifest.get("standards") if isinstance(manifest.get("standards"), dict) else {}

    extra_metadata: dict[str, Any] = {"standards": optional_standards}
    if optional_provenance:
        extra_metadata["provenance_file"] = _read_json(optional_provenance)
    if optional_reconciliation:
        extra_metadata["reconciliation"] = _read_json(optional_reconciliation)

    pack = UploadPack(
        root=root,
        manifest=manifest,
        company=_read_json(resolved["company"]),
        market=_read_json(resolved["market"]),
        assumptions=_read_json(resolved["assumptions"]),
        peers=_read_json(resolved["peers"]),
        relative=_read_json(resolved["relative"]),
        forecast=_read_json(resolved["forecast"]),
        income_statement=_read_table(resolved["income_statement"]),
        balance_sheet=_read_table(resolved["balance_sheet"]),
        ratios=_read_json(optional_ratios) if optional_ratios else {},
        football_ranges=_read_json(optional_football) if optional_football else {},
        extra_metadata=extra_metadata,
        provenance=provenance,
        upload_hash=digest.hexdigest()[:16],
    )
    return pack
