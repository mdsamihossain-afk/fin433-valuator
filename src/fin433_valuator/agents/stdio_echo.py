"""Reference stdio agent: echoes a safe qualitative response (no network)."""

from __future__ import annotations

import json
import sys


def main() -> int:
    raw = sys.stdin.read()
    req = json.loads(raw) if raw.strip() else {}
    capability = req.get("capability") or "qualitative"
    invoke_id = req.get("invoke_id")
    job = req.get("job") or {}
    ticker = job.get("ticker") or "TICKER"
    resp = {
        "schema_version": "1.0",
        "invoke_id": invoke_id,
        "agent_id": "stdio-echo-qual",
        "model": "echo-fixture",
        "prompt_version": "qual-v1.0",
        "status": "ok",
        "proposals": [],
        "artifacts": {
            "qualitative_section_md": (
                f"# Qualitative notes for {ticker}\n\n"
                f"Capability={capability}. Fixture agent — no live model call.\n"
            ),
            "claims": [],
            "citations": [],
        },
        "warnings": [],
        "error": None,
    }
    # Demonstrate forbidden fields are ignored by host stripper if present
    if capability == "citation_check":
        resp["artifacts"]["citations"] = [{"claim_id": "c1", "url": "https://example.com", "risk": "low"}]
    sys.stdout.write(json.dumps(resp))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
