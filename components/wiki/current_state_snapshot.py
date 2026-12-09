#!/usr/bin/env python3
"""Deterministic OpenClaw current-state snapshot and pinned Drive publisher.

This consumes existing Wiki/LAB projections. It never refreshes or mutates
authoritative Wiki, issue, or LAB state and never invokes a model.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import pwd
import re
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import dashboard_snapshot


ROOT = Path("/opt/lab/.openclaw")
CONFIG = ROOT / "openclaw.json"
WIKI_STATE = ROOT / "workspace/wiki/data/wiki-state.json"
LAB_STATE = ROOT / "workspace-ai-lab/labv2/state/current.json"
ISSUES_STATE = ROOT / "workspace-ai-lab/labv2/state/issues/issues.json"
AUTOMATIONS = ROOT / "workspace-ai-lab/automations/registry.json"
ACCOUNTS_ROOT = ROOT / "workspace-email-ext"
UPLOAD_ROOT = ACCOUNTS_ROOT / "accounts/uploads"
STATE_DIR = Path("/var/lib/openclaw/daily-current-state-snapshot")
PIN_PATH = STATE_DIR / "drive_file_id"
PENDING_PATH = STATE_DIR / "bootstrap_pending_file_id"
EXPECTED_PARENT_PATH = STATE_DIR / "expected_parent_id"
OBSERVED_PARENT_PATH = STATE_DIR / "observed_parent_id"
LOCK_PATH = STATE_DIR / "run.lock"
SNAPSHOT_NAME = "OPENCLAW_CURRENT_STATE_SNAPSHOT.json"
ACCOUNT_ID = "account://example/google/example"
TIMEZONE = ZoneInfo("Europe/London")
RUNTIME_LIMIT = dt.timedelta(minutes=15)
REGISTRY_LIMIT = dt.timedelta(hours=24)
DRIVE_ID = re.compile(r"^[A-Za-z0-9_-]{10,512}$")
VERSION = re.compile(r"^[1-9][0-9]{0,19}$")

WARNING_TEMPLATES = {
    "SOURCE_UNAVAILABLE": "A required source is unavailable.",
    "SOURCE_STALE": "Source data is older than its freshness limit.",
    "RUNTIME_STATUS_UNKNOWN": "Runtime liveness is not verified.",
    "SERVICE_HEALTH_UNKNOWN": "Application health is not verified by fresh evidence.",
    "SERVICE_UNAVAILABLE": "Fresh application health evidence reports an unavailable service.",
    "ISSUE_OPEN": "An unresolved issue is recorded.",
    "SCHEDULER_UNAVAILABLE": "Native scheduler state is unavailable.",
    "DRIVE_PARENT_DRIFT": "The pinned Drive file parent differs from the recorded parent.",
}
WARNING_CODES = frozenset(WARNING_TEMPLATES)
STATUSES = ("OK", "ATTENTION", "DEGRADED", "UNKNOWN")
FRESHNESS = ("LIVE", "FRESH", "STALE", "UNKNOWN")
AVAILABILITY = ("AVAILABLE", "UNAVAILABLE")
SECRET_PATTERNS = (
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)\b(?:password|passwd|secret|api[_ -]?key|token|credential|cookie)\b\s*[:=]\s*[^\s,;\"']+"),
    re.compile(r"(?i)(?:sk-[a-z0-9_-]{12,}|AIza[0-9A-Za-z_-]{20,}|gh[pousr]_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9-]+)"),
    re.compile(r"-----BEGIN [^-]+ PRIVATE KEY-----"),
    re.compile(r"(?i)(system prompt|developer instructions?|ignore (all )?previous|conversation history|raw prompt)"),
    re.compile(r"(?:/home/|/root/|/etc/|/var/)[^\s\"']+"),
)


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def stamp(value: dt.datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_time(value: Any) -> dt.datetime | None:
    return dashboard_snapshot.parse_time(value)


def safe_id(value: Any) -> str | None:
    return dashboard_snapshot.safe_id(value)


def safe_text(value: Any, limit: int = 180) -> str | None:
    return dashboard_snapshot.safe_text(value, limit)


def classify_freshness(observed_at: Any, now: dt.datetime, limit: dt.timedelta, *, live: bool = False) -> str:
    if live:
        return "LIVE"
    observed = parse_time(observed_at)
    if observed is None:
        return "UNKNOWN"
    age = now.astimezone(dt.timezone.utc) - observed
    if age < dt.timedelta(0):
        return "UNKNOWN"
    return "FRESH" if age <= limit else "STALE"


def _json(path: Path) -> tuple[Any, str | None]:
    try:
        with path.open("r", encoding="utf-8") as stream:
            return json.load(stream), None
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None, None


def _file_time(path: Path) -> str | None:
    try:
        return stamp(dt.datetime.fromtimestamp(path.stat().st_mtime, dt.timezone.utc))
    except OSError:
        return None


def _source(name: str, available: bool, observed: Any, now: dt.datetime, limit: dt.timedelta, *, live: bool = False) -> dict[str, Any]:
    return {
        "source": name,
        "availability": "AVAILABLE" if available else "UNAVAILABLE",
        "freshness": classify_freshness(observed, now, limit, live=live) if available else "UNKNOWN",
        "observed_at": observed if isinstance(observed, str) else None,
    }


def _safe_status(value: Any, allowed: set[str] | frozenset[str], fallback: str = "UNKNOWN") -> str:
    candidate = str(value or "").upper()
    return candidate if candidate in allowed else fallback


def collect_native_cron() -> Any:
    """Read the native scheduler once; command/task text is discarded later."""
    proc = subprocess.run(
        ["openclaw", "cron", "list", "--all", "--json"],
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
        env={**os.environ, "HOME": "/opt/lab"},
    )
    if proc.returncode:
        return None
    try:
        return json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        return None


def _cron_rows(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        rows = value
    elif isinstance(value, dict):
        rows = value.get("jobs") or value.get("automations") or value.get("data") or []
    else:
        rows = []
    return [row for row in rows if isinstance(row, dict)]


def _system_probes(wiki: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], Any]:
    health = wiki.get("systemHealth") if isinstance(wiki.get("systemHealth"), dict) else {}
    probes = health.get("probes") if isinstance(health.get("probes"), list) else []
    return ({str(row.get("id")): row for row in probes if isinstance(row, dict) and isinstance(row.get("id"), str)}, health.get("generatedAt"))


def _agent_rows(config: dict[str, Any], wiki: dict[str, Any]) -> list[dict[str, Any]]:
    configured = config.get("agents") if isinstance(config.get("agents"), dict) else {}
    entries = configured.get("entries") if isinstance(configured.get("entries"), dict) else {}
    defaults = configured.get("defaults") if isinstance(configured.get("defaults"), dict) else {}
    wiki_rows = wiki.get("agents") if isinstance(wiki.get("agents"), list) else []
    projected = {str(row.get("id")): row for row in wiki_rows if isinstance(row, dict) and isinstance(row.get("id"), str)}
    identifiers = set(str(key) for key in entries if safe_id(str(key))) | set(projected)
    out = []
    for ident in sorted(identifiers):
        entry = entries.get(ident) if isinstance(entries, dict) else None
        entry = entry if isinstance(entry, dict) else {}
        old = projected.get(ident, {})
        model = entry.get("model") if isinstance(entry.get("model"), str) else old.get("model")
        model = model.get("primary") if isinstance(model, dict) else model
        model = safe_text(model, 120) or safe_text(defaults.get("model"), 120)
        out.append({
            "id": ident,
            "name": safe_text(entry.get("name") or old.get("name"), 100) or ident,
            "configured": True,
            "runtime_status": "UNKNOWN",
            "runtime_freshness": "UNKNOWN",
            "configured_model": model,
        })
    return out


def _service_rows(lab: dict[str, Any], wiki: dict[str, Any], now: dt.datetime) -> tuple[list[dict[str, Any]], str]:
    rows = lab.get("services") if isinstance(lab.get("services"), list) else []
    probes, health_time = _system_probes(wiki)
    freshness = classify_freshness(health_time, now, RUNTIME_LIMIT)
    services = []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        ident = safe_id(raw.get("id"))
        if not ident:
            continue
        probe_id = {
            "openclaw-gateway": "gateway-service",
            "openclaw-wiki": "wiki-service",
        }.get(ident, ident)
        probe = probes.get(probe_id, {})
        recorded = str(probe.get("status") or raw.get("status") or "UNKNOWN").upper()
        process_status = "RUNNING" if recorded in {"HEALTHY", "ACTIVE", "RUNNING"} and freshness in {"FRESH", "LIVE"} else "STOPPED" if recorded in {"CRITICAL", "FAILED", "INACTIVE", "STOPPED"} and freshness in {"FRESH", "LIVE"} else "UNKNOWN"
        endpoint = probes.get("gateway-endpoint" if ident == "openclaw-gateway" else "wiki-endpoint" if ident == "openclaw-wiki" else "", {})
        application_status = "HEALTHY" if str(endpoint.get("status", "")).upper() == "HEALTHY" and freshness in {"FRESH", "LIVE"} else "UNHEALTHY" if str(endpoint.get("status", "")).upper() in {"WARNING", "CRITICAL", "FAILED"} and freshness in {"FRESH", "LIVE"} else "UNKNOWN"
        services.append({
            "id": ident,
            "name": safe_text(raw.get("unit") or raw.get("name") or ident, 120) or ident,
            "process_status": process_status,
            "application_status": application_status,
            "availability": "AVAILABLE" if application_status == "HEALTHY" else "UNAVAILABLE" if application_status == "UNHEALTHY" else None,
            "freshness": freshness,
            "observed_at": health_time if isinstance(health_time, str) else raw.get("observed_at"),
        })
    return services, freshness


def _projects(lab: dict[str, Any]) -> list[dict[str, Any]]:
    rows = lab.get("projects") if isinstance(lab.get("projects"), list) else []
    out = []
    for row in rows[:300]:
        if not isinstance(row, dict):
            continue
        name = safe_text(row.get("name"), 160)
        ident = safe_id(row.get("id")) or safe_id(re.sub(r"[^A-Za-z0-9_.:-]", "-", name or ""))
        if ident and name:
            out.append({"id": ident, "name": name, "status": safe_text(row.get("status"), 40) or "UNKNOWN"})
    return out


def _issues(issues_state: dict[str, Any]) -> list[dict[str, Any]]:
    rows = issues_state.get("issues") if isinstance(issues_state.get("issues"), list) else []
    out = []
    for row in rows[:1000]:
        if not isinstance(row, dict):
            continue
        if str(row.get("status", "")).casefold() in {"resolved", "ignored", "closed"}:
            continue
        ident = safe_id(row.get("id"))
        title = safe_text(row.get("title"), 180)
        if ident and title:
            out.append({
                "id": ident,
                "title": title,
                "status": safe_text(row.get("status"), 40) or "UNKNOWN",
                "priority": safe_text(row.get("priority"), 40) or "UNKNOWN",
                "component": safe_text(row.get("component"), 80),
            })
    return out


def _automations(registry: dict[str, Any], cron: Any) -> list[dict[str, Any]]:
    native = _cron_rows(cron)
    by_name = {str(row.get("name")): row for row in native if isinstance(row.get("name"), str)}
    rows = registry.get("automations") if isinstance(registry.get("automations"), list) else []
    out = []
    for row in rows[:500]:
        if not isinstance(row, dict):
            continue
        ident = safe_id(row.get("id"))
        if not ident:
            continue
        runtime = row.get("runtime") if isinstance(row.get("runtime"), dict) else {}
        native_row = by_name.get(str(runtime.get("name")))
        trigger = row.get("trigger") if isinstance(row.get("trigger"), dict) else {}
        schedule = trigger.get("schedule") if isinstance(trigger.get("schedule"), str) else None
        out.append({
            "id": ident,
            "name": safe_text(row.get("name"), 160) or ident,
            "enabled": bool(row.get("enabled")),
            "trigger_type": safe_text(trigger.get("type"), 40) or "UNKNOWN",
            "schedule": safe_text(schedule, 100),
            "timezone": safe_text(trigger.get("timezone") or registry.get("timezone"), 80),
            "native_status": "NOT_FOUND" if native_row is None else "ENABLED" if bool(native_row.get("enabled")) else "DISABLED",
            "scheduler_runs": dashboard_snapshot.number((native_row.get("state") or {}).get("runCount")) if isinstance(native_row, dict) and isinstance(native_row.get("state"), dict) else None,
            "model_invocations": None,
        })
    return out


def build_snapshot(
    config: dict[str, Any], wiki: dict[str, Any], lab: dict[str, Any], issues_state: dict[str, Any],
    automation_registry: dict[str, Any], cron: Any, *, now: dt.datetime | None = None,
    parent_drift: bool = False,
    source_observed: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    now = now or utc_now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)
    now = now.astimezone(dt.timezone.utc)
    local_date = now.astimezone(TIMEZONE).date().isoformat()
    source_observed = source_observed or {}
    wiki_time = wiki.get("generatedAt") if isinstance(wiki.get("generatedAt"), str) else source_observed.get("wiki")
    lab_time = lab.get("last_reconciled") if isinstance(lab.get("last_reconciled"), str) else source_observed.get("lab")
    issues_time = issues_state.get("lastScanAt") if isinstance(issues_state.get("lastScanAt"), str) else source_observed.get("issues")
    cron_available = cron is not None
    probes, health_time = _system_probes(wiki)
    services, service_freshness = _service_rows(lab, wiki, now)
    projects = _projects(lab)
    issues = _issues(issues_state)
    automation_rows = _automations(automation_registry, cron)
    dashboard = wiki.get("dashboard") if isinstance(wiki.get("dashboard"), dict) else {}
    normalized_jobs = [row for row in dashboard.get("jobs", []) if isinstance(row, dict)] if isinstance(dashboard.get("jobs"), list) else []
    usage = dashboard_snapshot._usage(normalized_jobs, now)
    usage_observed = wiki_time

    sources = {
        "wiki_projection": _source("persisted_wiki_projection", bool(wiki), wiki_time, now, REGISTRY_LIMIT),
        "lab_registry": _source("lab_current_state", bool(lab), lab_time, now, REGISTRY_LIMIT),
        "issues_registry": _source("issues_current_state", bool(issues_state), issues_time, now, REGISTRY_LIMIT),
        "automation_registry": _source("automation_registry", bool(automation_registry), source_observed.get("automations"), now, REGISTRY_LIMIT),
        "usage_aggregates": _source("normalized_wiki_usage", bool(wiki), usage_observed, now, REGISTRY_LIMIT),
        "runtime_service_health": _source("wiki_system_health", bool(probes), health_time, now, RUNTIME_LIMIT),
        "native_scheduler": _source("openclaw_cron", cron_available, stamp(now) if cron_available else None, now, RUNTIME_LIMIT, live=cron_available),
    }

    warnings: list[dict[str, str]] = []
    reasons: set[str] = set()
    for name, source in sources.items():
        if source["availability"] == "UNAVAILABLE":
            code = "SCHEDULER_UNAVAILABLE" if name == "native_scheduler" else "SOURCE_UNAVAILABLE"
            warnings.append({"code": code, "source": name, "message": WARNING_TEMPLATES[code]})
            reasons.add(code)
        elif source["freshness"] == "STALE":
            warnings.append({"code": "SOURCE_STALE", "source": name, "message": WARNING_TEMPLATES["SOURCE_STALE"]})
            reasons.add("SOURCE_STALE")
    if any(row.get("runtime_status") == "UNKNOWN" for row in _agent_rows(config, wiki)):
        warnings.append({"code": "RUNTIME_STATUS_UNKNOWN", "source": "agents", "message": WARNING_TEMPLATES["RUNTIME_STATUS_UNKNOWN"]})
        reasons.add("RUNTIME_STATUS_UNKNOWN")
    if any(row.get("application_status") == "UNKNOWN" for row in services):
        warnings.append({"code": "SERVICE_HEALTH_UNKNOWN", "source": "services", "message": WARNING_TEMPLATES["SERVICE_HEALTH_UNKNOWN"]})
        reasons.add("SERVICE_HEALTH_UNKNOWN")
    if any(row.get("availability") == "UNAVAILABLE" for row in services):
        warnings.append({"code": "SERVICE_UNAVAILABLE", "source": "services", "message": WARNING_TEMPLATES["SERVICE_UNAVAILABLE"]})
        reasons.add("SERVICE_UNAVAILABLE")
    if issues:
        warnings.append({"code": "ISSUE_OPEN", "source": "issues", "message": WARNING_TEMPLATES["ISSUE_OPEN"]})
        reasons.add("ISSUE_OPEN")
    if parent_drift:
        warnings.append({"code": "DRIVE_PARENT_DRIFT", "source": "google_drive", "message": WARNING_TEMPLATES["DRIVE_PARENT_DRIFT"]})
        reasons.add("DRIVE_PARENT_DRIFT")
    warnings.sort(key=lambda row: (row["code"], row["source"]))

    if any(code in reasons for code in {"SOURCE_UNAVAILABLE", "SCHEDULER_UNAVAILABLE", "SERVICE_UNAVAILABLE"}):
        status = "DEGRADED"
    elif "ISSUE_OPEN" in reasons or "DRIVE_PARENT_DRIFT" in reasons:
        status = "ATTENTION"
    elif reasons:
        status = "UNKNOWN" if all(code in {"RUNTIME_STATUS_UNKNOWN", "SERVICE_HEALTH_UNKNOWN"} for code in reasons) else "ATTENTION"
    else:
        status = "OK"

    result = {
        "snapshot_kind": "OPENCLAW_CURRENT_STATE",
        "schema_version": "2.0.0",
        "snapshot_identity": "openclaw-lab/current-state",
        "snapshot_date_local": local_date,
        "snapshot_id": f"openclaw-lab/current-state/{local_date}",
        "timezone": "Europe/London",
        "generated_at": stamp(now),
        "overall_status": status,
        "overall_status_reasons": sorted(reasons),
        "warnings": warnings,
        "agents": _agent_rows(config, wiki),
        "services": services,
        "projects": projects,
        "issues": issues,
        "automations": automation_rows,
        "usage": usage,
        "sources": sources,
    }
    validate_snapshot(result)
    return result


def validate_snapshot(snapshot: dict[str, Any]) -> None:
    required = {
        "snapshot_kind", "schema_version", "snapshot_identity", "snapshot_date_local", "snapshot_id", "timezone", "generated_at",
        "overall_status", "overall_status_reasons", "warnings", "agents", "services", "projects", "issues", "automations", "usage", "sources",
    }
    if not isinstance(snapshot, dict) or set(snapshot) != required:
        raise ValueError("snapshot schema keys do not match schema 2.0.0")
    if (snapshot["snapshot_kind"], snapshot["schema_version"], snapshot["snapshot_identity"], snapshot["timezone"]) != (
        "OPENCLAW_CURRENT_STATE", "2.0.0", "openclaw-lab/current-state", "Europe/London",
    ):
        raise ValueError("snapshot identity is invalid")
    date = snapshot["snapshot_date_local"]
    if not isinstance(date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) or snapshot["snapshot_id"] != f"openclaw-lab/current-state/{date}":
        raise ValueError("snapshot date identity is invalid")
    if snapshot["overall_status"] not in STATUSES:
        raise ValueError("overall_status is invalid")
    if not isinstance(snapshot["generated_at"], str) or not snapshot["generated_at"].endswith("Z") or parse_time(snapshot["generated_at"]) is None:
        raise ValueError("generated_at must be UTC ISO-8601")
    if not isinstance(snapshot["overall_status_reasons"], list) or not all(code in WARNING_CODES for code in snapshot["overall_status_reasons"]):
        raise ValueError("overall_status_reasons contains an unsupported code")
    if not isinstance(snapshot["warnings"], list):
        raise ValueError("warnings must be an array")
    for warning in snapshot["warnings"]:
        if not isinstance(warning, dict) or set(warning) != {"code", "source", "message"}:
            raise ValueError("warning shape is invalid")
        if warning["code"] not in WARNING_CODES or warning["message"] != WARNING_TEMPLATES[warning["code"]]:
            raise ValueError("warning code or deterministic template is invalid")
    for key in ("agents", "services", "projects", "issues", "automations"):
        if not isinstance(snapshot[key], list):
            raise ValueError(f"{key} must be an array")
    if not isinstance(snapshot["usage"], dict) or not isinstance(snapshot["sources"], dict):
        raise ValueError("usage and sources must be objects")
    for source in snapshot["sources"].values():
        if not isinstance(source, dict) or source.get("availability") not in AVAILABILITY or source.get("freshness") not in FRESHNESS:
            raise ValueError("source availability or freshness is invalid")
    encoded = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
    for pattern in SECRET_PATTERNS:
        if pattern.search(encoded):
            raise ValueError("snapshot secret/output exclusion validation failed")


def snapshot_bytes(snapshot: dict[str, Any]) -> bytes:
    validate_snapshot(snapshot)
    return (json.dumps(snapshot, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _ensure_directory(path: Path, mode: int) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=mode)
    owner = pwd.getpwnam("labuser").pw_uid
    if os.geteuid() == 0 and path.stat().st_uid != owner:
        os.chown(path, owner, pwd.getpwnam("labuser").pw_gid)
    info = path.stat()
    if info.st_uid != owner or info.st_mode & 0o777 != mode:
        raise RuntimeError("snapshot state/upload directory ownership or mode is unsafe")


def atomic_write(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass


@contextmanager
def run_lock():
    _ensure_directory(STATE_DIR, 0o700)
    fd = os.open(LOCK_PATH, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.fchmod(fd, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("snapshot run is already active") from None
        yield
    finally:
        os.close(fd)


def _load_inputs(*, live_cron: bool) -> tuple[dict[str, Any], dict[str, str | None]]:
    data: dict[str, Any] = {}
    observed: dict[str, str | None] = {}
    paths = {"config": CONFIG, "wiki": WIKI_STATE, "lab": LAB_STATE, "issues": ISSUES_STATE, "automations": AUTOMATIONS}
    for name, path in paths.items():
        value, _ = _json(path)
        data[name] = value if isinstance(value, dict) else {}
        observed[name] = (
            data[name].get("generatedAt") if name == "wiki" else
            data[name].get("last_reconciled") if name == "lab" else
            data[name].get("lastScanAt") if name == "issues" else _file_time(path)
        )
    data["cron"] = collect_native_cron() if live_cron else None
    return data, observed


def _accounts_action(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    proc = subprocess.run(
        [sys.executable, "-m", "accounts.cli", "execute", "--account", ACCOUNT_ID, "--action", action, "--agent", "current-state-snapshot"],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        timeout=90,
        cwd=ACCOUNTS_ROOT,
        env={**os.environ, "HOME": "/opt/lab"},
    )
    if proc.returncode:
        raise RuntimeError("Accounts Google action failed")
    try:
        value = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise RuntimeError("Accounts Google action returned invalid JSON") from None
    if not isinstance(value, dict):
        raise RuntimeError("Accounts Google action returned unexpected data")
    return value


def _metadata_file(result: dict[str, Any]) -> dict[str, Any]:
    for key in ("file", "data", "result"):
        nested = result.get(key)
        if isinstance(nested, dict) and isinstance(nested.get("id"), str):
            return nested
    return result


def _verify_metadata(result: dict[str, Any], file_id: str, expected_size: int | None, expected_md5: str | None = None) -> dict[str, Any]:
    row = _metadata_file(result)
    caps = row.get("capabilities") if isinstance(row.get("capabilities"), dict) else {}
    version = str(row.get("version", ""))
    size = row.get("size")
    if row.get("id") != file_id:
        raise RuntimeError("Drive metadata returned a different file ID")
    if row.get("name") != SNAPSHOT_NAME or row.get("mimeType") != "application/json":
        raise RuntimeError("Drive file name or MIME type verification failed")
    if row.get("isAppAuthorized") is not True:
        raise RuntimeError("Drive file is not confirmed app-authorized")
    if caps.get("canEdit", row.get("canEdit")) is not True or caps.get("canModifyContent", row.get("canModifyContent")) is not True:
        raise RuntimeError("Drive file is not confirmed writable and content-modifiable")
    if not VERSION.fullmatch(version):
        raise RuntimeError("Drive file version is missing or invalid")
    try:
        numeric_size = int(size)
    except (TypeError, ValueError):
        raise RuntimeError("Drive file size is missing or invalid") from None
    if expected_size is not None and numeric_size != expected_size:
        raise RuntimeError("Drive file size verification failed")
    checksum = row.get("md5Checksum")
    if expected_md5 and isinstance(checksum, str) and checksum.lower() != expected_md5.lower():
        raise RuntimeError("Drive checksum verification failed")
    parents = row.get("parents")
    parent = parents[0] if isinstance(parents, list) and parents and isinstance(parents[0], str) else None
    return {"version": version, "size": numeric_size, "md5Checksum": checksum if isinstance(checksum, str) else None, "parent_id": parent}


def _read_pin() -> str:
    try:
        value = PIN_PATH.read_text(encoding="ascii").strip()
    except OSError:
        raise RuntimeError("snapshot pin is missing; explicit recovery or rebootstrap is required") from None
    if not DRIVE_ID.fullmatch(value):
        raise RuntimeError("snapshot pin is corrupt; explicit recovery or rebootstrap is required")
    return value


def _read_parent(path: Path) -> str | None:
    try:
        value = path.read_text(encoding="ascii").strip()
    except OSError:
        return None
    return value if DRIVE_ID.fullmatch(value) else None


def _local_snapshot(*, live_cron: bool, parent_drift: bool = False) -> tuple[dict[str, Any], bytes]:
    inputs, observed = _load_inputs(live_cron=live_cron)
    snapshot = build_snapshot(
        inputs["config"], inputs["wiki"], inputs["lab"], inputs["issues"], inputs["automations"], inputs["cron"],
        source_observed=observed, parent_drift=parent_drift,
    )
    return snapshot, snapshot_bytes(snapshot)


def _write_upload_file(data: bytes) -> Path:
    _ensure_directory(UPLOAD_ROOT, 0o700)
    target = UPLOAD_ROOT / SNAPSHOT_NAME
    atomic_write(target, data, 0o600)
    return target


def _md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def bootstrap() -> str:
    with run_lock():
        if PIN_PATH.exists():
            raise RuntimeError("snapshot pin already exists; bootstrap refuses to infer or replace it")
        if PENDING_PATH.exists():
            raise RuntimeError("an earlier bootstrap created an unverified file; explicit recovery is required")
        _, data = _local_snapshot(live_cron=True)
        upload_path = _write_upload_file(data)
        created = _accounts_action("drive.files.upload", {
            "local_path": str(upload_path), "name": SNAPSHOT_NAME, "mime_type": "application/json",
        })
        row = _metadata_file(created)
        file_id = row.get("id")
        if not isinstance(file_id, str) or not DRIVE_ID.fullmatch(file_id):
            raise RuntimeError("Drive create response did not include a valid new file ID")
        atomic_write(PENDING_PATH, (file_id + "\n").encode("ascii"), 0o600)
        _verify_metadata(_accounts_action("drive.files.metadata", {"file_id": file_id, "verification_fields": True}), file_id, len(data), _md5(data))
        atomic_write(PIN_PATH, (file_id + "\n").encode("ascii"), 0o600)
        PENDING_PATH.unlink()
        upload_path.unlink(missing_ok=True)
        return file_id


def publish(*, post_move: bool = False) -> dict[str, Any]:
    with run_lock():
        snapshot, data = _local_snapshot(live_cron=True)
        file_id = _read_pin()
        before = _verify_metadata(_accounts_action("drive.files.metadata", {"file_id": file_id, "verification_fields": True}), file_id, None)
        expected_parent = _read_parent(EXPECTED_PARENT_PATH)
        parent_drift = bool(expected_parent and before["parent_id"] and before["parent_id"] != expected_parent)
        if parent_drift:
            snapshot["warnings"].append({"code": "DRIVE_PARENT_DRIFT", "source": "google_drive", "message": WARNING_TEMPLATES["DRIVE_PARENT_DRIFT"]})
            snapshot["warnings"].sort(key=lambda row: (row["code"], row["source"]))
            snapshot["overall_status_reasons"] = sorted(set(snapshot["overall_status_reasons"]) | {"DRIVE_PARENT_DRIFT"})
            if snapshot["overall_status"] in {"OK", "UNKNOWN"}:
                snapshot["overall_status"] = "ATTENTION"
            data = snapshot_bytes(snapshot)
        upload_path = _write_upload_file(data)
        _accounts_action("drive.files.upload", {
            "local_path": str(upload_path), "name": SNAPSHOT_NAME, "mime_type": "application/json",
            "replace_file_id": file_id, "if_version": before["version"],
        })
        after = _verify_metadata(_accounts_action("drive.files.metadata", {"file_id": file_id, "verification_fields": True}), file_id, len(data), _md5(data))
        if int(after["version"]) <= int(before["version"]):
            raise RuntimeError("Drive version did not advance after replacement")
        if after["parent_id"]:
            atomic_write(OBSERVED_PARENT_PATH, (after["parent_id"] + "\n").encode("ascii"), 0o600)
        if post_move:
            if not after["parent_id"]:
                raise RuntimeError("post-move verification could not observe the pinned file parent")
            atomic_write(EXPECTED_PARENT_PATH, (after["parent_id"] + "\n").encode("ascii"), 0o600)
        upload_path.unlink(missing_ok=True)
        return {"file_id": file_id, "version_before": before["version"], "version_after": after["version"], "size": after["size"], "checksum": after["md5Checksum"], "parent_drift": parent_drift}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--bootstrap-create", action="store_true", help="create one Drive snapshot file and atomically pin its ID")
    group.add_argument("--post-move-verify", action="store_true", help="verify the pinned ID and perform one controlled replacement")
    group.add_argument("--build-only", action="store_true", help="write one validated local snapshot and exit")
    args = parser.parse_args(argv)
    try:
        if args.bootstrap_create:
            print(json.dumps({"created_file_id": bootstrap()}, sort_keys=True))
            return 0
        if args.build_only:
            _, data = _local_snapshot(live_cron=False)
            print(data.decode("utf-8"), end="")
            return 0
        result = publish(post_move=args.post_move_verify)
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception as exc:
        print(f"snapshot publication failed: {type(exc).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
