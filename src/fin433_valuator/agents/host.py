"""Agent host: register / invoke / review for optional AI plugins."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fin433_valuator.agents.reddit import search_reddit_public


ALLOWED_CAPABILITIES = frozenset({"qualitative", "missing_inputs", "citation_check", "reddit_context"})
FORBIDDEN_SNAPSHOT_PATHS = frozenset(
    {
        "standards.decision_grade",
        "wacc",
        "methods",
        "outputs.weighted_iv",
        "outputs.recommendation",
        "market.price",
    }
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _agents_dir(project_root: Path | None = None) -> Path:
    env = os.environ.get("FIN433_AGENTS_DIR")
    if env:
        return Path(env)
    if project_root is not None:
        local = project_root / ".fin433" / "agents"
        if local.exists() or project_root:
            return local
    return Path.home() / ".fin433" / "agents"


def _redact(obj: Any, secret_keys: set[str] | None = None) -> Any:
    secret_keys = secret_keys or {
        "OPENAI_API_KEY",
        "API_KEY",
        "AUTHORIZATION",
        "TOKEN",
        "SECRET",
        "PASSWORD",
    }
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            ku = str(k).upper()
            if any(s in ku for s in secret_keys):
                out[k] = "***"
            else:
                out[k] = _redact(v, secret_keys)
        return out
    if isinstance(obj, list):
        return [_redact(x, secret_keys) for x in obj]
    if isinstance(obj, str) and obj.startswith("sk-") and len(obj) > 16:
        return "***"
    return obj


def load_manifest(path: Path | str) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Manifest must be a JSON object")
    if not data.get("id"):
        raise ValueError("Manifest requires id")
    transport = data.get("transport")
    if transport not in {"stdio", "http"}:
        raise ValueError("Manifest transport must be stdio or http")
    caps = data.get("capabilities") or []
    if not caps or not set(caps).issubset(ALLOWED_CAPABILITIES):
        raise ValueError(f"capabilities must be non-empty subset of {sorted(ALLOWED_CAPABILITIES)}")
    if transport == "http":
        egress = data.get("egress") or {}
        if egress.get("mode") != "allowlist":
            raise ValueError("HTTP agents require egress.mode=allowlist (fail-closed)")
        allow = egress.get("allowlist") or []
        if not allow:
            raise ValueError("HTTP agents require non-empty egress.allowlist")
        if egress.get("mode") == "inherit":
            raise ValueError("egress.mode=inherit is not allowed")
    return data


def register_agent(manifest_path: Path | str, project_root: Path | None = None) -> Path:
    manifest = load_manifest(manifest_path)
    dest_dir = _agents_dir(project_root)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{manifest['id']}.manifest.json"
    dest.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return dest


def list_agents(project_root: Path | None = None) -> list[dict[str, Any]]:
    d = _agents_dir(project_root)
    if not d.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(d.glob("*.manifest.json")):
        try:
            m = json.loads(path.read_text(encoding="utf-8"))
            out.append(
                {
                    "id": m.get("id"),
                    "display_name": m.get("display_name"),
                    "transport": m.get("transport"),
                    "capabilities": m.get("capabilities"),
                    "path": str(path),
                }
            )
        except (OSError, json.JSONDecodeError, ValueError):
            continue
    return out


def _load_registered(agent_id: str, project_root: Path | None = None) -> dict[str, Any]:
    path = _agents_dir(project_root) / f"{agent_id}.manifest.json"
    if not path.is_file():
        raise FileNotFoundError(f"Agent '{agent_id}' not registered at {path}")
    return load_manifest(path)


def _host_enabled() -> bool:
    return os.environ.get("FIN433_AGENTS", "1") not in {"0", "false", "False", "no"}


def _build_request(
    *,
    capability: str,
    snapshot: dict[str, Any] | None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    job: dict[str, Any] = {}
    if snapshot:
        meta = snapshot.get("meta") or {}
        standards = snapshot.get("standards") or {}
        job = {
            "exchange": meta.get("exchange"),
            "ticker": meta.get("ticker"),
            "as_of_date": meta.get("as_of_date"),
            "uploads_manifest_digest": meta.get("upload_snapshot_hash"),
            "standards": {
                "decision_grade": standards.get("decision_grade"),
                "unresolved_blockers": standards.get("unresolved_blockers") or [],
            },
        }
    req = {
        "schema_version": "1.0",
        "invoke_id": str(uuid.uuid4()),
        "capability": capability,
        "job": job,
        "constraints": {
            "must_cite": True,
            "may_mutate_decision_grade": False,
            "may_write_uploads": False,
            "auto_accept_low_risk_citations": False,
            "max_output_bytes": 1048576,
            "forbidden_paths": sorted(FORBIDDEN_SNAPSHOT_PATHS),
        },
        "prompt_bundle": {
            "prompt_version": "qual-v1.0",
            "rubric_version": "core-v1",
            "extra_instructions": None,
        },
    }
    if extra:
        req["extra"] = extra
    return req


def _strip_forbidden(response: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    arts = response.get("artifacts")
    if isinstance(arts, dict):
        for bad in ("decision_grade", "wacc", "weighted_iv", "methods"):
            if bad in arts:
                arts.pop(bad, None)
                warnings.append(f"Stripped forbidden artifact key: {bad}")
        # Never allow agent to claim decision_grade true
        if arts.get("standards_override"):
            arts.pop("standards_override", None)
            warnings.append("Stripped forbidden standards_override")
    proposals = response.get("proposals")
    if isinstance(proposals, list):
        cleaned = []
        for p in proposals:
            if not isinstance(p, dict):
                continue
            path = str(p.get("path") or "")
            if path in FORBIDDEN_SNAPSHOT_PATHS or path.startswith("standards.decision_grade"):
                warnings.append(f"Rejected forbidden proposal path: {path}")
                continue
            cleaned.append(p)
        response["proposals"] = cleaned
    return response, warnings


def _invoke_stdio(manifest: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
    cmd = manifest.get("command")
    if not isinstance(cmd, list) or not cmd:
        raise ValueError("stdio manifest requires command argv list")
    timeout = float(manifest.get("timeout_sec") or 120)
    env = os.environ.copy()
    for key in manifest.get("env_passthrough") or []:
        if key in os.environ:
            env[key] = os.environ[key]
    env["FIN433_AGENT_CAPABILITY"] = str(request.get("capability"))
    proc = subprocess.run(
        [str(x) for x in cmd],
        input=json.dumps(request).encode("utf-8"),
        capture_output=True,
        timeout=timeout,
        env=env,
        cwd=manifest.get("cwd") or None,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace")[:2000]
        raise RuntimeError(f"stdio agent exited {proc.returncode}: {err}")
    raw = proc.stdout.decode("utf-8", errors="replace")
    if len(raw.encode("utf-8")) > int(manifest.get("max_output_bytes") or 1048576):
        raise ValueError("Agent output exceeds max_output_bytes")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Agent response must be a JSON object")
    return data


def _host_in_allowlist(url: str, allowlist: list[str]) -> bool:
    parsed = urlparse(url)
    host = parsed.hostname or ""
    port = parsed.port
    candidates = [host]
    if port:
        candidates.append(f"{host}:{port}")
    if parsed.scheme == "https" and port is None:
        candidates.append(f"{host}:443")
    if parsed.scheme == "http" and port is None:
        candidates.append(f"{host}:80")
    return any(c in allowlist for c in candidates)


def _invoke_http(manifest: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
    http = manifest.get("http") or {}
    base_env = http.get("base_url_env") or "FIN433_AGENT_URL"
    base = os.environ.get(str(base_env))
    if not base:
        raise ValueError(f"HTTP agent requires env {base_env}")
    path = http.get("path") or "/v1/fin433/invoke"
    url = base.rstrip("/") + path
    allowlist = (manifest.get("egress") or {}).get("allowlist") or []
    if not _host_in_allowlist(url, list(allowlist)):
        raise PermissionError(f"HTTP egress denied for {urlparse(url).netloc}; not in allowlist")
    headers = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "fin433-valuator-agent-host"}
    auth_env = http.get("auth_env") or "OPENAI_API_KEY"
    token = os.environ.get(str(auth_env))
    if token:
        headers["Authorization"] = f"Bearer {token}"
    timeout = float(manifest.get("timeout_sec") or 120)
    body = json.dumps(request).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP agent status {exc.code}") from exc
    if len(raw) > int(manifest.get("max_output_bytes") or 1048576):
        raise ValueError("Agent output exceeds max_output_bytes")
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Agent response must be a JSON object")
    return data


def _builtin_reddit_context(request: dict[str, Any]) -> dict[str, Any]:
    """Built-in free Reddit search path used when no external agent is needed."""
    extra = request.get("extra") or {}
    query = extra.get("query") or ""
    if not query:
        job = request.get("job") or {}
        ticker = job.get("ticker") or "stock"
        query = f"{ticker} stock valuation"
    limit = int(extra.get("limit") or 8)
    artifact = search_reddit_public(query, limit=limit)
    return {
        "schema_version": "1.0",
        "invoke_id": request["invoke_id"],
        "agent_id": "builtin-reddit-public",
        "model": "reddit_public_search_json",
        "prompt_version": "reddit-v1",
        "status": "ok",
        "proposals": [],
        "artifacts": {
            "reddit_context": artifact,
            "qualitative_section_md": _reddit_md(artifact),
        },
        "warnings": [],
        "error": None,
    }


def _reddit_md(artifact: dict[str, Any]) -> str:
    lines = [
        f"# Reddit search context — `{artifact.get('query')}`",
        "",
        f"_As of {artifact.get('as_of_utc')} (UTC). Qualitative only; not decision-grade._",
        "",
    ]
    for hit in artifact.get("hits") or []:
        title = hit.get("title") or "(untitled)"
        sub = hit.get("subreddit") or "?"
        link = hit.get("permalink") or hit.get("url") or ""
        lines.append(f"- **r/{sub}**: [{title}]({link}) (score={hit.get('score')})")
    if not artifact.get("hits"):
        lines.append("_No public hits returned._")
    lines.extend(["", f"> {artifact.get('disclaimer')}"])
    return "\n".join(lines) + "\n"


def invoke_agent(
    *,
    agent_id: str,
    capability: str,
    out_dir: Path,
    snapshot: dict[str, Any] | None = None,
    project_root: Path | None = None,
    extra: dict[str, Any] | None = None,
    use_builtin_reddit: bool = False,
) -> dict[str, Any]:
    if not _host_enabled():
        raise RuntimeError("Agent hooks disabled (FIN433_AGENTS=0)")
    if capability not in ALLOWED_CAPABILITIES:
        raise ValueError(f"Unsupported capability: {capability}")

    request = _build_request(capability=capability, snapshot=snapshot, extra=extra)

    if use_builtin_reddit or agent_id in {"builtin-reddit-public", "reddit-public"}:
        if capability not in {"reddit_context", "qualitative"}:
            raise ValueError("builtin reddit agent only supports reddit_context/qualitative")
        response = _builtin_reddit_context(request)
        manifest = {
            "id": "builtin-reddit-public",
            "transport": "builtin",
            "capabilities": ["reddit_context", "qualitative"],
        }
    else:
        manifest = _load_registered(agent_id, project_root)
        if capability not in (manifest.get("capabilities") or []):
            raise ValueError(f"Agent {agent_id} does not advertise capability {capability}")
        transport = manifest["transport"]
        if transport == "stdio":
            response = _invoke_stdio(manifest, request)
        elif transport == "http":
            response = _invoke_http(manifest, request)
        else:
            raise ValueError(f"Unsupported transport {transport}")

    response, strip_warnings = _strip_forbidden(response)
    response.setdefault("warnings", [])
    response["warnings"] = list(response.get("warnings") or []) + strip_warnings
    response["agent_id"] = response.get("agent_id") or manifest.get("id")
    response["invoke_id"] = request["invoke_id"]

    run_dir = Path(out_dir) / "agent" / "runs" / request["invoke_id"]
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "request.json").write_text(
        json.dumps(_redact(request), indent=2) + "\n", encoding="utf-8"
    )
    (run_dir / "response.json").write_text(
        json.dumps(_redact(response), indent=2) + "\n", encoding="utf-8"
    )
    (run_dir / "model.txt").write_text(str(response.get("model") or ""), encoding="utf-8")
    (run_dir / "prompt_version.txt").write_text(
        str(response.get("prompt_version") or ""), encoding="utf-8"
    )

    review = {
        "invoke_id": request["invoke_id"],
        "status": "pending",
        "items": [],
        "note": "Qualitative/reddit artifacts stay pending until agent accept; never auto-apply to gates.",
    }
    arts = response.get("artifacts") or {}
    if isinstance(arts, dict) and arts.get("reddit_context"):
        rc = arts["reddit_context"]
        rc_path = run_dir / "reddit_context.json"
        rc_path.write_text(json.dumps(rc, indent=2) + "\n", encoding="utf-8")
        review["items"].append(
            {
                "id": "reddit_context",
                "disposition": "pending",
                "artifact": "reddit_context.json",
                "risk": "low_qualitative",
            }
        )
        # Sidecar under out/qualitative for easy discovery
        qual_dir = Path(out_dir) / "qualitative"
        qual_dir.mkdir(parents=True, exist_ok=True)
        sidecar = {
            "ai_assisted": True if response.get("agent_id") != "builtin-reddit-public" else False,
            "decision_grade_impact": False,
            "invoke_id": request["invoke_id"],
            "reddit_context": rc,
            "qualitative_section_md": arts.get("qualitative_section_md"),
        }
        (qual_dir / "reddit_context.json").write_text(
            json.dumps(sidecar, indent=2) + "\n", encoding="utf-8"
        )
        if arts.get("qualitative_section_md"):
            (qual_dir / "reddit_context.md").write_text(
                str(arts["qualitative_section_md"]), encoding="utf-8"
            )

    (run_dir / "review.json").write_text(json.dumps(review, indent=2) + "\n", encoding="utf-8")
    audit_line = {
        "ts": _utc_now(),
        "event": "invoke",
        "agent_id": response.get("agent_id"),
        "capability": capability,
        "invoke_id": request["invoke_id"],
        "status": response.get("status"),
        "request_sha256": hashlib.sha256(
            json.dumps(request, sort_keys=True).encode()
        ).hexdigest()[:16],
    }
    with (run_dir / "audit.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(audit_line) + "\n")

    return {
        "invoke_id": request["invoke_id"],
        "run_dir": str(run_dir),
        "response": response,
        "review": review,
    }


def accept_proposals(run_dir: Path, items: list[str] | None = None) -> dict[str, Any]:
    """Mark qualitative artifacts accepted into sidecar only — never flips gates."""
    review_path = Path(run_dir) / "review.json"
    review = json.loads(review_path.read_text(encoding="utf-8"))
    wanted = set(items) if items else None
    for item in review.get("items") or []:
        if wanted is not None and item.get("id") not in wanted:
            continue
        # Still cannot touch decision_grade
        if item.get("id") in FORBIDDEN_SNAPSHOT_PATHS:
            item["disposition"] = "rejected"
            item["reason"] = "forbidden path"
            continue
        item["disposition"] = "accepted"
        item["accepted_at"] = _utc_now()
        item["accepted_scope"] = "qualitative_sidecar_only"
    review["status"] = "accepted"
    review_path.write_text(json.dumps(review, indent=2) + "\n", encoding="utf-8")
    with (Path(run_dir) / "audit.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": _utc_now(), "event": "accept", "items": items}) + "\n")
    return review


def reject_proposals(run_dir: Path, items: list[str] | None = None, reason: str = "") -> dict[str, Any]:
    review_path = Path(run_dir) / "review.json"
    review = json.loads(review_path.read_text(encoding="utf-8"))
    wanted = set(items) if items else None
    for item in review.get("items") or []:
        if wanted is not None and item.get("id") not in wanted:
            continue
        item["disposition"] = "rejected"
        item["reason"] = reason or "rejected"
    review["status"] = "rejected"
    review_path.write_text(json.dumps(review, indent=2) + "\n", encoding="utf-8")
    with (Path(run_dir) / "audit.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(
            json.dumps({"ts": _utc_now(), "event": "reject", "items": items, "reason": reason})
            + "\n"
        )
    return review
