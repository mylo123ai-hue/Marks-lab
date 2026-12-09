#!/usr/bin/env python3
"""Stateless, loopback-only JSON bridge for the private Lab dashboards."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import socket
import stat
import subprocess
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from usage_jobs import usage_jobs_data


SYNC_ROOT = Path("/opt/lab/.openclaw/state/hal-project-sync")
RESEARCH_BUREAU_DB = Path("/opt/lab/.openclaw/workspace/projects/autonomous-research-bureau-v0/data/bureau.sqlite3")
CODE3_JOBS_ROOT = Path("/opt/lab/.openclaw/code3/jobs")
CHANGE_TRACKER_EXCLUDED_TASKS = {
    "d5f6905d-6514-4ed8-a869-8d632fb46582",
    "7dd7ed16-512a-4627-8975-0ea6d02d0d2f",
}
CHANGE_COMPONENTS = {"Home", "Bridge", "Wiki", "VPS", "CODE3", "Project Sync", "Lab"}
CHANGE_RESULTS = {"SUCCESS", "PARTIAL", "FAILED", "UNKNOWN"}
CHANGE_TASK_TERMINAL = {"DONE", "FINISHED", "COMPLETED", "FAILED", "BLOCKED", "ACTION_REQUIRED", "CANCELLED"}
CHANGE_JOB_TERMINAL = {"PASS", "PASS_WITH_WARNINGS", "FAIL", "BLOCKED", "NOT_VERIFIED"}
SCORECARD_SCAN_LIMIT = 50
SCORECARD_FILE_LIMIT = 262144
SCORECARD_TASK_STATUSES = {
    "DONE": "DONE", "COMPLETED": "DONE", "BLOCKED": "BLOCKED",
    "ACTION_REQUIRED": "ACTION_REQUIRED", "RUNNING": "RUNNING",
    "FINISHED": "LEGACY_FINISHED", "FAILED": "FAILED", "QUEUED": "QUEUED",
    "CANCELLED": "CANCELLED",
}
SCORECARD_JOB_STATUSES = {
    "PASS": "DONE", "PASS_WITH_WARNINGS": "DONE_WITH_WARNINGS",
    "FAIL": "FAILED", "BLOCKED": "BLOCKED", "NOT_VERIFIED": "UNKNOWN",
    "RUNNING": "RUNNING", "QUEUED": "QUEUED", "ACTION_REQUIRED": "ACTION_REQUIRED",
    "FINISHED": "LEGACY_FINISHED",
}
SCORECARD_TASK_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
SCORECARD_JOB_ID = re.compile(r"^\d{12}-[0-9a-f]{8}$")
HOST = "127.0.0.1"
PORT = 8765
ALLOWED_ORIGIN = "https://labhost.tailnet-example.ts.net:8443"
TASK_FILE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.json$")
TASK_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z$")
STATUS_VALUES = {"QUEUED", "RUNNING", "DONE", "COMPLETED", "FAILED", "ACTION_REQUIRED", "CANCELLED", "BLOCKED"}
PHASE_VALUES = {"LGM", "PLAN", "EXEC", "VERIFY", "HANDOFF"}
NOTIFICATION_VALUES = {"SENT", "UNCONFIRMED", "NOT_ATTEMPTED", "FAILED", "CONFIRMED"}
PROCESS_NAMES = {"systemd", "codex", "MainThread", "llama-server", "python3", "openclaw"}
SYSTEM_UNITS = (
    "tailscaled.service",
    "code3-dashboard.service",
    "code3-worker.service",
    "code3-worker.socket",
    "daily-current-state-snapshot.service",
    "daily-current-state-snapshot.timer",
    "hub-monitor.service",
    "openclaw-system-health.service",
    "openclaw-system-health.timer",
)
PACKET_FIELDS = ("objective", "requested_action", "scope", "acceptance_criteria")
SYSTEM_HEALTH_FILE = Path("/opt/lab/.openclaw/workspace-ai-lab/labv2/state/monitoring/system-health.json")
ISSUES_FILE = Path("/opt/lab/.openclaw/workspace-ai-lab/labv2/state/issues/issues.json")
SYSTEM_FILE_LIMIT = 1024 * 1024
SYSTEM_PROBE_IDS = {"disk-free", "memory-available", "scheduler-inventory", "scheduler-failures", "automation-reconciliation"}
SYSTEM_PROBE_STATUSES = {"HEALTHY", "WARNING", "CRITICAL", "UNKNOWN"}
SYSTEM_OVERALL_STATUSES = {"HEALTHY", "WARNING", "CRITICAL", "UNKNOWN"}
ISSUE_PRIORITIES = {"Critical", "Warning", "Info"}
ISSUE_STATUSES = {"Open", "Investigating", "Resolved", "Ignored"}


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def safe_text(value, limit=480):
    if not isinstance(value, str):
        return None
    value = " ".join("".join(ch if ch >= " " and ch != "\x7f" else " " for ch in value).split())
    if not value:
        return None
    value = re.sub(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.+?-----END [A-Z ]*PRIVATE KEY-----", "[redacted]", value, flags=re.I)
    value = re.sub(r"(?i)\b(authorization|proxy-authorization)\s*[:=]\s*(?:Bearer|Basic)\s+[^\s,;]+", r"\1=[redacted]", value)
    value = re.sub(r"(?i)\b(authorization|proxy-authorization|x-api-key|bearer|token|access[_ -]?token|refresh[_ -]?token|api[_ -]?key|password|secret|credential|client[_ -]?secret|secret[_ -]?access[_ -]?key|private[_ -]?key)\s*[:=]\s*(?:Bearer\s+)?[^\s,;]+", r"\1=[redacted]", value)
    value = re.sub(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}", "Bearer [redacted]", value)
    value = re.sub(r"(?i)\b(https?://)[^/@:\s]+:[^/@\s]+@", r"\1[redacted]@", value)
    value = re.sub(r"\b(?:sk|rk)-[A-Za-z0-9_-]{16,}\b|\bgh[pousr]_[A-Za-z0-9]{20,}\b|\bAKIA[0-9A-Z]{16}\b|\btskey-[A-Za-z0-9-]{16,}\b|\b(?:xox[baprs]-|glpat-|AIza)[A-Za-z0-9_-]{16,}\b", "[redacted]", value)
    value = re.sub(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b", "[redacted]", value)
    return value[:limit]


def safe_time(value):
    return value if isinstance(value, str) and TIMESTAMP.fullmatch(value) else None


def safe_enum(value, allowed):
    return value if isinstance(value, str) and value in allowed else "OTHER"


def _bounded_json_file(path: Path):
    """Read one fixed record without following a final symlink; enforce size and shape bounds."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > SYSTEM_FILE_LIMIT:
            raise ValueError("record unavailable")
        chunks = bytearray()
        while len(chunks) <= SYSTEM_FILE_LIMIT:
            block = os.read(fd, min(65536, SYSTEM_FILE_LIMIT + 1 - len(chunks)))
            if not block:
                break
            chunks.extend(block)
        if len(chunks) > SYSTEM_FILE_LIMIT:
            raise ValueError("record too large")
        value = json.loads(chunks)
        nodes = 0
        def inspect(item, depth=0):
            nonlocal nodes
            nodes += 1
            if nodes > 50000 or depth > 24:
                raise ValueError("record shape exceeds bound")
            if isinstance(item, dict):
                if len(item) > 2000:
                    raise ValueError("record shape exceeds bound")
                for key, child in item.items():
                    if not isinstance(key, str) or len(key) > 160:
                        raise ValueError("record shape exceeds bound")
                    inspect(child, depth + 1)
            elif isinstance(item, list):
                if len(item) > 5000:
                    raise ValueError("record shape exceeds bound")
                for child in item:
                    inspect(child, depth + 1)
            elif isinstance(item, str) and len(item) > 20000:
                raise ValueError("record string exceeds bound")
        inspect(value)
        if not isinstance(value, dict):
            raise ValueError("record is not an object")
        return value
    finally:
        os.close(fd)


def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    return value if value == value and abs(value) != float("inf") else None


def _schema_version(value):
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 1000:
        return str(value)
    return safe_text(value, 40)


def _safe_incident_summary(value):
    text = _scorecard_safe_text(value, 180)
    if not text:
        return None
    # Probe summaries are owner text; suppress rather than partially redact sensitive details.
    if re.search(r"(?i)(?:/home/|/root/|/etc/|https?://|\b(?:token|secret|password|credential|api[_ -]?key)\b|\b(?:\d{1,3}\.){3}\d{1,3}\b)", text):
        return None
    return text


def system_health_data(health_path: Path = SYSTEM_HEALTH_FILE, issues_path: Path = ISSUES_FILE):
    """Allowlisted read-only projection of persisted System Health and Issues V1 state."""
    observed = now_utc()
    out = {"observed_at": observed, "status": "UNAVAILABLE", "schema_version": None,
           "generated_at": None, "last_scan_at": None, "freshness": "UNAVAILABLE",
           "overall": "UNKNOWN", "counts": {"UNKNOWN": None, "WARNING": None, "CRITICAL": None, "HEALTHY": None},
           "probes": [], "alerts": [], "scheduler": {"source_at": None, "inventory_total": None,
           "repeated_failures": None, "reconciliation_mismatches": None, "summaries": []},
           "issues": {"schema_version": None, "status": "UNAVAILABLE", "freshness": "UNAVAILABLE", "unresolved_total": None,
           "by_priority": {"Critical": None, "Warning": None, "Info": None},
           "by_status": {"Open": None, "Investigating": None}, "summaries": []},
           "coverage": "Two fixed Lab V2 JSON owner files only; bounded allowlisted fields, no probe execution or full issue history."}
    try:
        health = _bounded_json_file(Path(health_path))
        schema_raw = health.get("schemaVersion")
        schema_version = _schema_version(schema_raw)
        generated = utc_time(health.get("generatedAt"))
        cycle_ms = _finite_number(health.get("cycleDurationMs"))
        next_cycle = utc_time(health.get("nextCycleAt"))
        counts_raw = health.get("counts")
        count_keys = ("UNKNOWN", "WARNING", "CRITICAL", "HEALTHY")
        probe_count = health.get("probeCount")
        probes = health.get("probes")
        valid_counts = isinstance(counts_raw, dict) and all(
            not isinstance(counts_raw.get(key), bool) and (v := _finite_number(counts_raw.get(key))) is not None and
            v.is_integer() and 0 <= v <= 1_000_000_000 for key in count_keys)
        valid_probe_count = not isinstance(probe_count, bool) and (probe_value := _finite_number(probe_count)) is not None and probe_value.is_integer() and 0 <= probe_value <= 1_000_000
        if (not isinstance(schema_raw, int) or isinstance(schema_raw, bool) or not 1 <= schema_raw <= 1000 or
                not generated or not next_cycle or cycle_ms is None or cycle_ms < 0 or
                not valid_counts or not valid_probe_count or not isinstance(probes, list)):
            raise ValueError("required System Health V1 fields are missing or invalid")
        counts = {key: int(_finite_number(counts_raw[key])) for key in count_keys}
        raw_status = health.get("status")
        if not isinstance(raw_status, str) or raw_status not in SYSTEM_OVERALL_STATUSES:
            raise ValueError("invalid System Health V1 status")
        status = raw_status
        age = None
        if generated:
            age = max(0, (datetime.now(timezone.utc) - datetime.fromisoformat(generated.replace("Z", "+00:00"))).total_seconds())
        grace = max(60.0, min(3600.0, cycle_ms / 1000 * 2))
        next_dt = datetime.fromisoformat(next_cycle.replace("Z", "+00:00"))
        freshness = "FRESH" if datetime.now(timezone.utc) <= next_dt + __import__("datetime").timedelta(seconds=grace) else "STALE"
        if freshness != "FRESH":
            status = "UNKNOWN"
        out.update({"status": "available" if freshness == "FRESH" else "UNKNOWN", "schema_version": schema_version,
                    "generated_at": generated, "freshness": freshness, "overall": status, "counts": counts})
        selected = []
        alerts = []
        scheduler_rows = []
        for probe in probes[:100]:
            if not isinstance(probe, dict):
                continue
            probe_id = probe.get("id")
            if not isinstance(probe_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", probe_id):
                continue
            raw_probe_status = probe.get("status")
            probe_status = raw_probe_status if isinstance(raw_probe_status, str) and raw_probe_status in SYSTEM_PROBE_STATUSES else "UNKNOWN"
            checked = utc_time(probe.get("checkedAt"))
            summary = _safe_incident_summary(probe.get("summary"))
            row = {"id": probe_id, "name": _safe_incident_summary(probe.get("name")),
                   "tier": safe_enum(probe.get("tier"), {"heartbeat", "integrity", "daily", "weekly"}),
                   "status": probe_status, "checked_at": checked, "summary": summary}
            if probe_id in {"disk-free", "memory-available"}:
                row["value"] = _finite_number(probe.get("value"))
                row["threshold"] = safe_text(probe.get("threshold"), 40) if probe.get("threshold") in {">=10% free", ">=10% available"} else None
                selected.append(row)
            elif probe_id in SYSTEM_PROBE_IDS:
                row["value"] = _finite_number(probe.get("value"))
                row["threshold"] = None
                scheduler_rows.append(row)
            if row["status"] in {"WARNING", "CRITICAL", "UNKNOWN"}:
                alerts.append({"id": row["id"], "name": row["name"], "tier": row["tier"],
                               "status": row["status"], "checked_at": row["checked_at"],
                               "summary": row["summary"]})
        out["probes"] = selected[:2]
        out["alerts"] = alerts[:8]
        inventory = next((p for p in scheduler_rows if p["id"] == "scheduler-inventory"), None)
        failures = next((p for p in scheduler_rows if p["id"] == "scheduler-failures"), None)
        reconcile = next((p for p in scheduler_rows if p["id"] == "automation-reconciliation"), None)
        scheduler_time = max((p["checked_at"] for p in scheduler_rows if p["checked_at"]), default=None)
        out["scheduler"] = {"source_at": scheduler_time,
            "inventory_total": int(inventory["value"]) if inventory and inventory["value"] is not None and inventory["value"].is_integer() and 0 <= inventory["value"] <= 1_000_000_000 else None,
            "repeated_failures": int(failures["value"]) if failures and failures["value"] is not None and failures["value"].is_integer() and 0 <= failures["value"] <= 1_000_000_000 else None,
            "reconciliation_mismatches": int(reconcile["value"]) if reconcile and reconcile["value"] is not None and reconcile["value"].is_integer() and 0 <= reconcile["value"] <= 1_000_000_000 else None,
            "summaries": [{"id": p["id"], "status": p["status"], "checked_at": p["checked_at"], "summary": p["summary"]} for p in scheduler_rows if p["status"] in {"WARNING", "CRITICAL", "UNKNOWN"}][:5]}
    except (OSError, ValueError, TypeError, RecursionError, UnicodeError):
        out["status"] = "UNAVAILABLE"
        out["freshness"] = "UNAVAILABLE"
        out["overall"] = "UNKNOWN"
        out["counts"] = {"UNKNOWN": None, "WARNING": None, "CRITICAL": None, "HEALTHY": None}
    try:
        issues = _bounded_json_file(Path(issues_path))
        issue_schema_raw = issues.get("schemaVersion")
        issue_schema = _schema_version(issue_schema_raw)
        scan_at = utc_time(issues.get("lastScanAt"))
        cadence = _finite_number(issues.get("discoveryCadenceSeconds"))
        rows = issues.get("issues")
        if (not isinstance(issue_schema_raw, int) or isinstance(issue_schema_raw, bool) or not 1 <= issue_schema_raw <= 1000 or
                not scan_at or cadence is None or cadence < 0 or cadence > 86400 or not isinstance(rows, list)):
            raise ValueError("required Issues V1 fields are missing or invalid")
        priority_counts = {key: 0 for key in ISSUE_PRIORITIES}
        status_counts = {key: 0 for key in ("Open", "Investigating")}
        summaries = []
        unresolved = 0
        invalid_unresolved = False
        if len(rows) > 1000:
            invalid_unresolved = True
        for item in rows[:1000]:
            if not isinstance(item, dict):
                invalid_unresolved = True
                continue
            if item.get("status") not in {"Open", "Investigating"}:
                continue
            priority = item.get("priority") if item.get("priority") in ISSUE_PRIORITIES else None
            current_status = item["status"]
            if not priority:
                invalid_unresolved = True
                continue
            unresolved += 1
            priority_counts[priority] += 1
            status_counts[current_status] += 1
            title = _safe_incident_summary(item.get("title"))
            if title and len(summaries) < 8:
                summaries.append({"title": title, "priority": priority, "status": current_status,
                                  "first_seen": utc_time(item.get("firstSeen")), "last_seen": utc_time(item.get("lastSeen"))})
        out["last_scan_at"] = scan_at
        scan_at = out["last_scan_at"]
        scan_age = max(0, (datetime.now(timezone.utc) - datetime.fromisoformat(scan_at.replace("Z", "+00:00"))).total_seconds()) if scan_at else None
        issue_freshness = "UNKNOWN" if invalid_unresolved else "FRESH" if scan_age is not None and scan_age <= cadence + 60 else "STALE" if scan_age is not None else "UNKNOWN"
        issue_status = "available" if issue_freshness == "FRESH" else issue_freshness
        out["issues"] = {"schema_version": issue_schema, "status": issue_status, "freshness": issue_freshness, "unresolved_total": unresolved if issue_freshness == "FRESH" else None,
                          "by_priority": priority_counts, "by_status": status_counts, "summaries": summaries if issue_freshness == "FRESH" else []}
        if issue_freshness != "FRESH" and out["status"] == "available":
            out["status"] = "partial"
    except (OSError, ValueError, TypeError, RecursionError, UnicodeError):
        out["issues"] = {"schema_version": None, "status": "UNAVAILABLE", "freshness": "UNAVAILABLE", "unresolved_total": None,
                         "by_priority": {"Critical": None, "Warning": None, "Info": None},
                         "by_status": {"Open": None, "Investigating": None}, "summaries": []}
        if out["status"] == "available":
            out["status"] = "partial"
    return out


def utc_time(value):
    """Accept a real UTC ISO timestamp and normalize it for the public projection."""
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|\+00:00)", value):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo != timezone.utc:
        return None
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _latest_json_files(root: Path, kind: str, limit=50):
    """Select a small fixed set by directory-entry mtime; never recurse or open other files."""
    candidates = []
    with os.scandir(root) as entries:
        for entry in entries:
            try:
                if kind == "project-sync":
                    match = re.fullmatch(r"([0-9a-f-]{36})\.json", entry.name)
                    if not match or match.group(1) in CHANGE_TRACKER_EXCLUDED_TASKS or not entry.is_file(follow_symlinks=False):
                        continue
                    stat = entry.stat(follow_symlinks=False)
                    candidates.append((stat.st_mtime_ns, Path(entry.path)))
                else:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    job_path = Path(entry.path) / "job.json"
                    if job_path.is_symlink():
                        continue
                    stat = job_path.stat(follow_symlinks=False)
                    if job_path.is_file():
                        candidates.append((stat.st_mtime_ns, job_path))
            except OSError:
                continue
    candidates.sort(reverse=True, key=lambda pair: pair[0])
    return [path for _, path in candidates[:limit]]


def _change_event(record, *, source, timestamp, status):
    """Project only an explicit, structured change record; generic task text is never an event."""
    if status not in CHANGE_TASK_TERMINAL | CHANGE_JOB_TERMINAL:
        return None
    at = utc_time(timestamp)
    if not at or not isinstance(record, dict):
        return None
    component = record.get("component")
    result = record.get("result")
    summary = safe_text(record.get("summary"), 220)
    if summary:
        summary = re.sub(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", "[identifier withheld]", summary, flags=re.I)
        summary = re.sub(r"\b\d{12}-[0-9a-f]{8}\b", "[identifier withheld]", summary, flags=re.I)
        summary = re.sub(r"\blabhost(?:\.tailnet000000\.ts\.net)?(?::\d{1,5})?\b", "[address withheld]", summary, flags=re.I)
        summary = re.sub(r"\b[a-z0-9-]+\.tail[a-z0-9-]+\.ts\.net\b", "[address withheld]", summary, flags=re.I)
        summary = re.sub(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?(?![\w.])", "[address withheld]", summary)
        summary = re.sub(r"\b(?:[0-9a-f]{1,4}:){2,7}[0-9a-f]{0,4}\b", "[address withheld]", summary, flags=re.I)
        summary = re.sub(r"(?<!\w)/(?:home|root|etc|var|tmp|opt)/[^\s,;]+", "[path withheld]", summary)
        summary = summary[:220]
    if component not in CHANGE_COMPONENTS or result not in CHANGE_RESULTS or not summary:
        return None
    actor = record.get("actor")
    if actor not in {"owner", "system"}:
        actor = "not recorded"
    return {
        "timestamp_utc": at,
        "component": component,
        "source": source,
        "result": result,
        "summary": summary,
        "actor": actor,
        "origin": "not recorded",
        "rollback": "not recorded",
        "evidence": ("Project Sync terminal result.change_event; identifier withheld" if source == "Project Sync"
                     else "CODE3 terminal verification.change_event; identifier withheld"),
    }


def change_tracker_data(sync_root: Path = SYNC_ROOT, jobs_root: Path = CODE3_JOBS_ROOT):
    """Stateless bounded projection of explicit change evidence in two fixed owner sources."""
    observed = now_utc()
    sources = []
    events = []
    source_specs = (
        ("Project Sync", sync_root, "project-sync"),
        ("CODE3", jobs_root, "code3"),
    )
    for label, root, kind in source_specs:
        source_status = "available"
        try:
            paths = _latest_json_files(root, kind, 50)
            for path in paths:
                try:
                    with path.open("r", encoding="utf-8") as handle:
                        raw = json.load(handle)
                except (OSError, ValueError, UnicodeError):
                    continue
                if not isinstance(raw, dict):
                    continue
                if kind == "project-sync":
                    status = raw.get("status")
                    event_record = raw.get("result", {}).get("change_event") if isinstance(raw.get("result"), dict) else None
                    timestamp = raw.get("finished_at")
                    if status not in CHANGE_TASK_TERMINAL:
                        continue
                else:
                    status = raw.get("state")
                    verification = raw.get("verification")
                    event_record = verification.get("change_event") if isinstance(verification, dict) else None
                    timestamp = raw.get("finished_at")
                    if status not in CHANGE_JOB_TERMINAL:
                        continue
                event = _change_event(event_record, source=label, timestamp=timestamp, status=status)
                if event:
                    events.append(event)
        except OSError:
            source_status = "unavailable"
        sources.append({
            "source": label,
            "status": source_status,
            "coverage": "Up to 50 newest owner records checked for explicit structured change evidence; unrelated task text and identifiers are omitted.",
        })
    events.sort(key=lambda event: event["timestamp_utc"], reverse=True)
    return {
        "observed_at_utc": observed,
        "status": ("unavailable" if all(item["status"] == "unavailable" for item in sources)
                   else ("partial" if any(item["status"] == "unavailable" for item in sources) else "verified")),
        "sources": sources,
        "events": events[:100],
        "coverage_note": "Event-level coverage only. Generic task/job outcomes, older records beyond the bounded source window, and system changes without explicit owner change evidence are not represented. No complete history is claimed.",
    }


def _scorecard_candidates(root: Path, kind: str):
    """Find fixed-shape owner records; return candidate count and the newest bounded paths."""
    found = []
    with os.scandir(root) as entries:
        for entry in entries:
            try:
                if kind == "project-sync":
                    if not TASK_FILE.fullmatch(entry.name) or not entry.is_file(follow_symlinks=False):
                        continue
                    path = Path(entry.path)
                else:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    path = Path(entry.path) / "job.json"
                    if path.is_symlink() or not path.is_file():
                        continue
                stat = path.stat(follow_symlinks=False)
                found.append((stat.st_mtime_ns, path))
            except OSError:
                continue
    found.sort(reverse=True, key=lambda item: item[0])
    return len(found), [path for _, path in found[:SCORECARD_SCAN_LIMIT]]


def _json_ws(data: bytes, pos: int):
    while pos < len(data) and data[pos] in b" \t\r\n":
        pos += 1
    return pos


def _json_string_end(data: bytes, pos: int):
    if pos >= len(data) or data[pos] != 34:
        raise ValueError("Expected JSON string")
    pos += 1
    while pos < len(data):
        char = data[pos]
        if char == 34:
            return pos + 1
        if char == 92:
            pos += 2
            continue
        if char < 32:
            raise ValueError("Invalid JSON string")
        pos += 1
    raise ValueError("Unterminated JSON string")


def _json_skip_value(data: bytes, pos: int, depth=0):
    """Skip one JSON value without decoding or retaining any contained strings."""
    if depth > 64:
        raise ValueError("JSON nesting limit exceeded")
    pos = _json_ws(data, pos)
    if pos >= len(data):
        raise ValueError("Missing JSON value")
    char = data[pos]
    if char == 34:
        return _json_string_end(data, pos)
    if char == 123:
        pos = _json_ws(data, pos + 1)
        if pos < len(data) and data[pos] == 125:
            return pos + 1
        while True:
            pos = _json_ws(data, pos)
            pos = _json_string_end(data, pos)
            pos = _json_ws(data, pos)
            if pos >= len(data) or data[pos] != 58:
                raise ValueError("Invalid JSON object")
            pos = _json_skip_value(data, pos + 1, depth + 1)
            pos = _json_ws(data, pos)
            if pos < len(data) and data[pos] == 125:
                return pos + 1
            if pos >= len(data) or data[pos] != 44:
                raise ValueError("Invalid JSON object")
            pos += 1
    if char == 91:
        pos = _json_ws(data, pos + 1)
        if pos < len(data) and data[pos] == 93:
            return pos + 1
        while True:
            pos = _json_skip_value(data, pos, depth + 1)
            pos = _json_ws(data, pos)
            if pos < len(data) and data[pos] == 93:
                return pos + 1
            if pos >= len(data) or data[pos] != 44:
                raise ValueError("Invalid JSON array")
            pos += 1
    end = pos
    while end < len(data) and data[end] not in b" \t\r\n,]}:":
        end += 1
    if end == pos:
        raise ValueError("Invalid JSON value")
    json.loads(data[pos:end])
    return end


def _json_scalar(data: bytes, pos: int):
    pos = _json_ws(data, pos)
    if pos < len(data) and data[pos] in (34, 45, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 116, 102, 110):
        end = _json_skip_value(data, pos)
        if end < len(data) and data[end - 1:end] not in (b'"',):
            return json.loads(data[pos:end]), end
        if data[pos] == 34:
            return json.loads(data[pos:end]), end
    end = _json_skip_value(data, pos)
    return None, end


def _json_array_count(data: bytes, pos: int):
    pos = _json_ws(data, pos)
    if pos >= len(data) or data[pos] != 91:
        return None, _json_skip_value(data, pos)
    count = 0
    pos = _json_ws(data, pos + 1)
    if pos < len(data) and data[pos] == 93:
        return 0, pos + 1
    while True:
        pos = _json_skip_value(data, pos)
        count += 1
        pos = _json_ws(data, pos)
        if pos < len(data) and data[pos] == 93:
            return count, pos + 1
        if pos >= len(data) or data[pos] != 44:
            raise ValueError("Invalid JSON array")
        pos += 1


def _json_pick_object(data: bytes, pos: int, simple_fields=(), array_fields=(), nested_fields=None):
    pos = _json_ws(data, pos)
    if pos >= len(data) or data[pos] != 123:
        return None, _json_skip_value(data, pos)
    simple_fields = set(simple_fields)
    array_fields = set(array_fields)
    nested_fields = nested_fields or {}
    picked = {}
    pos = _json_ws(data, pos + 1)
    if pos < len(data) and data[pos] == 125:
        return picked, pos + 1
    while True:
        pos = _json_ws(data, pos)
        key_start = pos
        key_end = _json_string_end(data, pos)
        key_raw = data[key_start:key_end]
        known_keys = simple_fields | array_fields | set(nested_fields)
        key = next((field for field in known_keys if key_raw == b'"' + field.encode("ascii") + b'"'), None)
        pos = _json_ws(data, key_end)
        if pos >= len(data) or data[pos] != 58:
            raise ValueError("Invalid JSON object")
        pos = _json_ws(data, pos + 1)
        if key in simple_fields:
            value, pos = _json_scalar(data, pos)
            picked[key] = value
        elif key in array_fields:
            count, pos = _json_array_count(data, pos)
            picked[key] = count
        elif key in nested_fields:
            picked[key], pos = _json_pick_object(data, pos, **nested_fields[key])
        else:
            pos = _json_skip_value(data, pos)
        pos = _json_ws(data, pos)
        if pos < len(data) and data[pos] == 125:
            return picked, pos + 1
        if pos >= len(data) or data[pos] != 44:
            raise ValueError("Invalid JSON object")
        pos += 1


def _scorecard_read(path: Path, kind: str):
    """Read only approved scalar fields; non-allowlisted JSON strings are structurally skipped."""
    try:
        if path.stat(follow_symlinks=False).st_size > SCORECARD_FILE_LIMIT:
            return None
        with path.open("rb") as handle:
            payload = handle.read(SCORECARD_FILE_LIMIT + 1)
        if len(payload) > SCORECARD_FILE_LIMIT:
            return None
        common = ("phase", "created_at", "started_at", "finished_at")
        if kind == "project-sync":
            fields = {"simple_fields": common + ("status",), "nested_fields": {
                "result": {"simple_fields": ("summary",), "array_fields": ("verified", "unknown")}}}
            raw, end = _json_pick_object(payload, 0, **fields)
            if raw is None:
                return None
            if _json_ws(payload, end) != len(payload):
                return None
            result = raw.get("result")
            return {"phase": raw.get("phase"), "status": raw.get("status"),
                    "created_at": raw.get("created_at"), "started_at": raw.get("started_at"),
                    "finished_at": raw.get("finished_at"), "result_recorded": result is not None,
                    "summary": (result or {}).get("summary"),
                    "verified_items": (result or {}).get("verified"),
                    "unknown_items": (result or {}).get("unknown")}
        fields = {"simple_fields": common + ("state",), "nested_fields": {
            "engineering": {"simple_fields": ("exit_code",)},}}
        fields["simple_fields"] = common + ("state", "title")
        raw, end = _json_pick_object(payload, 0, **fields)
        if raw is None or _json_ws(payload, end) != len(payload):
            return None
        engineering = raw.get("engineering") or {}
        exit_code = engineering.get("exit_code") if isinstance(engineering, dict) else None
        return {"phase": raw.get("phase"), "state": raw.get("state"),
                "title": raw.get("title"),
                "created_at": raw.get("created_at"), "started_at": raw.get("started_at"),
                "finished_at": raw.get("finished_at"),
                "result_recorded": raw.get("state") not in {None, "RUNNING", "QUEUED"},
                "exit_code_recorded": isinstance(exit_code, int) and not isinstance(exit_code, bool)}
    except (OSError, ValueError, UnicodeError, RecursionError):
        return None


def _scorecard_timestamp(value):
    """Return a validated UTC timestamp and datetime; malformed or non-UTC values are absent."""
    if not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)", value):
        return None, None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None, None
    if parsed.tzinfo != timezone.utc:
        return None, None
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"), parsed


def _scorecard_phase(value):
    return value if isinstance(value, str) and value in {"GO", "LGM"} else "UNKNOWN"


def _scorecard_status(value, kind):
    if not isinstance(value, str):
        return "UNKNOWN"
    return (SCORECARD_TASK_STATUSES if kind == "project-sync" else SCORECARD_JOB_STATUSES).get(value, "UNKNOWN")


def _scorecard_safe_text(value, limit=180):
    """Keep only concise allowlisted text without private identifiers or machine details."""
    text = safe_text(value, limit)
    if not text:
        return None
    private_patterns = (
        r"https?://", r"(?<!\w)/(?:home|root|etc|var|tmp|opt)/", r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?\b",
        r"\b[a-z0-9-]+\.tail[a-z0-9-]+\.ts\.net\b", r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
        r"\b\d{12}-[0-9a-f]{8}\b", r"\b(?:session[_ -]?id|prompt|password|credential|secret|api[_ -]?key|token)\b",
        r"\b(?:bearer|authorization)\b",
    )
    if any(re.search(pattern, text, flags=re.I) for pattern in private_patterns):
        return None
    return text


def _scorecard_packet_objective(path: Path):
    """Read only the sibling request packet's objective scalar; skip all other values."""
    packet = path.with_name(path.stem + ".request.json")
    try:
        if packet.is_symlink() or not packet.is_file() or packet.stat(follow_symlinks=False).st_size > SCORECARD_FILE_LIMIT:
            return None
        with packet.open("rb") as handle:
            payload = handle.read(SCORECARD_FILE_LIMIT + 1)
        if len(payload) > SCORECARD_FILE_LIMIT:
            return None
        raw, end = _json_pick_object(payload, 0, nested_fields={
            "packet": {"simple_fields": ("objective",)}})
        if raw is None or _json_ws(payload, end) != len(payload):
            return None
        objective = (raw.get("packet") or {}).get("objective")
        if not isinstance(objective, str) or len(objective) > 180:
            return None
        return _scorecard_safe_text(objective)
    except (OSError, ValueError, UnicodeError, RecursionError):
        return None


def _scorecard_outcome(raw, status, kind):
    if kind == "project-sync":
        labels = []
        if status == "BLOCKED":
            labels.append("Blocked")
        verified, unknown = raw.get("verified_items"), raw.get("unknown_items")
        if isinstance(verified, int) and not isinstance(verified, bool):
            labels.append(f"Verified {verified}")
        if isinstance(unknown, int) and not isinstance(unknown, bool):
            labels.append(f"Unknown {unknown}")
        summary = _scorecard_safe_text(raw.get("summary"))
        if summary:
            labels.append(summary)
        elif labels:
            labels.append("Outcome not recorded")
        return " · ".join(labels) if labels else "Outcome not recorded"
    # job.json has generic final_output text but no explicit verified-summary schema here.
    # Do not expose that arbitrary text or infer product success from an exit code/state.
    return "Outcome not recorded"


def hal_scorecard_data(sync_root: Path = SYNC_ROOT, jobs_root: Path = CODE3_JOBS_ROOT):
    """Bounded read-only HAL task and CODE3 job scorecard projection. Never returns free text."""
    observed = now_utc()
    sources = []
    records = []
    specs = (("Project Sync", sync_root, "project-sync"), ("CODE3", jobs_root, "code3"))
    for label, root, kind in specs:
        available = True
        unreadable = 0
        scanned = 0
        try:
            candidate_count, paths = _scorecard_candidates(root, kind)
        except OSError:
            available = False
            candidate_count, paths = 0, []
        for path in paths:
            raw = _scorecard_read(path, kind)
            if raw is None:
                unreadable += 1
                continue
            scanned += 1
            if kind == "project-sync":
                task_id = path.stem
                if not SCORECARD_TASK_ID.fullmatch(task_id):
                    continue
                phase = _scorecard_phase(raw.get("phase"))
                status = _scorecard_status(raw.get("status"), kind)
                summary = raw.get("summary")
                summary_name = _scorecard_safe_text(summary) if isinstance(summary, str) else None
                display_name = (_scorecard_safe_text(_scorecard_packet_objective(path))
                                or summary_name or "Unnamed task")
                verified, unknown = raw.get("verified_items"), raw.get("unknown_items")
                evidence = {"result_recorded": raw.get("result_recorded") is True,
                            "verified_list_recorded": isinstance(verified, int) and not isinstance(verified, bool),
                            "verified_items": verified if isinstance(verified, int) and not isinstance(verified, bool) else None,
                            "unknown_list_recorded": isinstance(unknown, int) and not isinstance(unknown, bool),
                            "unknown_items": unknown if isinstance(unknown, int) and not isinstance(unknown, bool) else None}
            else:
                task_id = path.parent.name
                if not SCORECARD_JOB_ID.fullmatch(task_id):
                    continue
                # CODE3 phase values do not have a proven GO/LGM mapping in job.json.
                phase = "UNKNOWN"
                status = _scorecard_status(raw.get("state"), kind)
                display_name = _scorecard_safe_text(raw.get("title")) or "Unnamed task"
                evidence = {"result_recorded": raw.get("result_recorded") is True,
                            "exit_code_recorded": raw.get("exit_code_recorded") is True}
            created, created_dt = _scorecard_timestamp(raw.get("created_at"))
            started, started_dt = _scorecard_timestamp(raw.get("started_at"))
            finished, finished_dt = _scorecard_timestamp(raw.get("finished_at"))
            elapsed = None
            if created_dt and finished_dt and finished_dt >= created_dt:
                elapsed = int((finished_dt - created_dt).total_seconds())
            outcome = _scorecard_outcome(raw, status, kind)
            records.append({"task_id": task_id, "label": display_name, "outcome": outcome,
                            "source": label,
                            "phase": phase, "status": status,
                            "created_at": created, "started_at": started, "finished_at": finished,
                            "turnaround_seconds": elapsed, "evidence": evidence})
        source_records = [row for row in records if row["source"] == label]
        sources.append({
            "source": label, "status": "available" if available else "unavailable",
            "candidate_count": candidate_count, "scan_limit": SCORECARD_SCAN_LIMIT,
            "scanned_count": scanned, "returned_count": len(source_records),
            "omitted_count": max(0, candidate_count - len(paths)), "unreadable_count": unreadable,
            "created_timestamp_count": sum(row["created_at"] is not None for row in source_records),
            "started_timestamp_count": sum(row["started_at"] is not None for row in source_records),
            "finished_timestamp_count": sum(row["finished_at"] is not None for row in source_records),
            "turnaround_count": sum(row["turnaround_seconds"] is not None for row in source_records),
            "result_recorded_count": sum(row["evidence"]["result_recorded"] for row in source_records),
            "verified_list_records": sum(row["evidence"].get("verified_list_recorded", False) for row in source_records),
            "verified_item_total": sum(row["evidence"].get("verified_items", 0) or 0 for row in source_records),
            "unknown_list_records": sum(row["evidence"].get("unknown_list_recorded", False) for row in source_records),
            "unknown_item_total": sum(row["evidence"].get("unknown_items", 0) or 0 for row in source_records),
            "exit_code_recorded_count": sum(row["evidence"].get("exit_code_recorded", False) for row in source_records),
            "coverage": "Newest records by file modification time; no older history is read."})
    records.sort(key=lambda row: row["created_at"] or "", reverse=True)
    return {"observed_at": observed, "time_basis": "UTC", "status": "available" if any(
        source["status"] == "available" for source in sources) else "unavailable",
        "sources": sources, "records": records[:SCORECARD_SCAN_LIMIT * len(specs)],
        "coverage_note": "On-demand read-only projection. Periods use created_at and a rolling UTC cutoff; turnaround is created_at to finished_at for valid nonnegative UTC pairs. Legacy FINISHED is separate from DONE. No intervention, recovery, root-cause, hands-off, or quality rate is inferred from missing fields."}


def safe_result(result):
    if not isinstance(result, dict):
        return None
    out = {}
    for field in ("summary", "recommendation", "next_action"):
        text = safe_text(result.get(field))
        if text:
            out[field] = text
    for field in ("verified", "unknown"):
        items = result.get(field)
        if isinstance(items, list):
            out[field] = [text for item in items[:8] if (text := safe_text(item, 320))]
    return out or None


def project_request(root: Path, task_id: str):
    request_path = root / f"{task_id}.request.json"
    base = {"available": False, "fields": {field: None for field in PACKET_FIELDS}}
    try:
        with request_path.open("r", encoding="utf-8") as handle:
            request = json.load(handle)
    except (OSError, ValueError, UnicodeError):
        return base
    packet = request.get("packet") if isinstance(request, dict) else None
    if not isinstance(packet, dict):
        return base
    fields = {field: safe_text(packet.get(field), 600) for field in PACKET_FIELDS}
    return {"available": True, "fields": fields}


def project_task(root: Path, path: Path):
    task_id = path.name[:-5]
    if not TASK_ID.fullmatch(task_id):
        return None
    try:
        with path.open("r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, ValueError, UnicodeError):
        return None
    if not isinstance(raw, dict):
        return None
    status = safe_enum(raw.get("status"), STATUS_VALUES)
    out = {
        "task_id": task_id,
        "created_at": safe_time(raw.get("created_at")),
        "started_at": safe_time(raw.get("started_at")),
        "finished_at": safe_time(raw.get("finished_at")),
        "status": status,
        "phase": safe_enum(raw.get("phase"), PHASE_VALUES),
        "notification_status": safe_enum(raw.get("notification_status"), NOTIFICATION_VALUES),
        "result": safe_result(raw.get("result")),
        "request": project_request(root, task_id),
    }
    return out


def project_sync_data(root: Path = SYNC_ROOT):
    observed = now_utc()
    records = []
    try:
        paths = []
        with os.scandir(root) as entries:
            for entry in entries:
                if TASK_FILE.fullmatch(entry.name) and entry.is_file(follow_symlinks=False):
                    try:
                        paths.append((entry.stat(follow_symlinks=False).st_mtime_ns, Path(entry.path)))
                    except OSError:
                        continue
        paths.sort(reverse=True, key=lambda item: item[0])
        for _, path in paths[:16]:
            row = project_task(root, path)
            if row:
                records.append(row)
        return {"source": "PROJECT SYNC owner task and request files (latest 16 readable records)",
                "observed_at": observed, "status": "partial", "tasks": records}
    except OSError:
        return {"source": "PROJECT SYNC owner task and request files", "observed_at": observed,
                "status": "error", "tasks": [], "error": "Owner files are unavailable."}


def research_bureau_data():
    """Fixed, bounded read-only dashboard projection of the Bureau database."""
    observed = now_utc()
    source = "Autonomous Research Bureau SQLite dossier projections"
    uri = f"file:{RESEARCH_BUREAU_DB}?mode=ro"
    try:
        with sqlite3.connect(uri, uri=True, timeout=2) as connection:
            connection.row_factory = sqlite3.Row
            assets = connection.execute("""
                SELECT i.id AS instrument_id, i.label, i.asset_class, i.canonical_symbol,
                       i.display_name, d.id AS dossier_id, d.title, d.question, d.scope,
                       d.status AS dossier_status, d.updated_at
                FROM instrument i JOIN dossier d ON d.instrument_id=i.id
                ORDER BY i.label LIMIT 10
            """).fetchall()
            dossiers = []
            for asset in assets:
                did = asset["dossier_id"]
                latest = connection.execute("""
                    SELECT id, pass_no, status, completed_at, parent_pass_id, delta_json
                    FROM research_pass WHERE dossier_id=? ORDER BY pass_no DESC LIMIT 1
                """, (did,)).fetchone()
                passes = connection.execute("""
                    SELECT id, pass_no, status, completed_at, parent_pass_id, delta_json
                    FROM research_pass WHERE dossier_id=? ORDER BY pass_no DESC LIMIT 25
                """, (did,)).fetchall()
                claims = connection.execute("""
                    SELECT c.id, c.claim_key, r.id AS revision_id, r.revision_no,
                           r.proposition, r.scope, r.confidence, r.confidence_rationale,
                           r.status, r.unverified, r.valid_as_of, r.recorded_at,
                           r.change_reason, r.pass_id
                    FROM claim c JOIN claim_revision r ON r.claim_id=c.id
                    WHERE c.dossier_id=? AND r.revision_no=(
                        SELECT max(r2.revision_no) FROM claim_revision r2 WHERE r2.claim_id=c.id
                    ) ORDER BY c.claim_key LIMIT 100
                """, (did,)).fetchall()
                evidence = connection.execute("""
                    SELECT e.id, e.evidence_key, e.kind, e.locator, e.captured_at,
                           e.observed_at, e.excerpt, e.researcher_note, e.status,
                           s.title AS source_title, s.publisher, s.canonical_url,
                           s.published_at, s.retrieved_at, s.access_class
                    FROM evidence e LEFT JOIN source s ON s.id=e.source_id
                    WHERE e.dossier_id=? ORDER BY e.captured_at DESC, e.evidence_key LIMIT 100
                """, (did,)).fetchall()
                claim_evidence = connection.execute("""
                    SELECT ce.claim_revision_id, e.id AS evidence_id, e.evidence_key,
                           ce.relation, ce.note
                    FROM claim c JOIN claim_revision r ON r.claim_id=c.id
                    JOIN claim_evidence ce ON ce.claim_revision_id=r.id
                    JOIN evidence e ON e.id=ce.evidence_id
                    WHERE c.dossier_id=? ORDER BY c.claim_key, r.revision_no DESC LIMIT 200
                """, (did,)).fetchall()
                sources = connection.execute("""
                    SELECT id, source_key, title, publisher, canonical_url, published_at,
                           retrieved_at, locator, access_class, status
                    FROM source WHERE dossier_id=? ORDER BY retrieved_at DESC, source_key LIMIT 100
                """, (did,)).fetchall()
                catalysts = connection.execute("""
                    SELECT title, details, status, expected_at FROM catalyst
                    WHERE dossier_id=? ORDER BY expected_at, title LIMIT 50
                """, (did,)).fetchall()
                risks = connection.execute("""
                    SELECT title, details, status FROM risk
                    WHERE dossier_id=? ORDER BY title LIMIT 50
                """, (did,)).fetchall()
                contradictions = connection.execute("""
                    SELECT id, description, status, resolution_note, opened_at, closed_at
                    FROM contradiction WHERE dossier_id=? ORDER BY opened_at DESC LIMIT 50
                """, (did,)).fetchall()
                questions = connection.execute("""
                    SELECT id, question, priority, status, created_at, resolved_at
                    FROM open_question WHERE dossier_id=? ORDER BY created_at DESC LIMIT 100
                """, (did,)).fetchall()
                events = connection.execute("""
                    SELECT timestamp, event_type, entity_type, reason, pass_id
                    FROM event WHERE dossier_id=? ORDER BY timestamp DESC LIMIT 50
                """, (did,)).fetchall()
                verified_count = connection.execute("""
                    SELECT count(*) FROM claim c JOIN claim_revision r ON r.claim_id=c.id
                    WHERE c.dossier_id=? AND r.revision_no=(
                        SELECT max(r2.revision_no) FROM claim_revision r2 WHERE r2.claim_id=c.id
                    ) AND r.status='current' AND r.unverified=0
                """, (did,)).fetchone()[0]
                dossiers.append({
                    "asset": {key: asset[key] for key in ("label", "asset_class", "canonical_symbol", "display_name")},
                    "dossier": {key: asset[key] for key in ("dossier_id", "title", "question", "scope", "dossier_status", "updated_at")},
                    "latest_pass": dict(latest) if latest else None,
                    "verified_current_claim_count": verified_count,
                    "verified_current_claim_preview": [dict(row) for row in claims if row["status"] == "current" and not row["unverified"]][:3],
                    "claims": [dict(row) for row in claims],
                    "claim_evidence": [dict(row) for row in claim_evidence],
                    "sources": [dict(row) for row in sources],
                    "evidence": [dict(row) for row in evidence],
                    "catalysts": [dict(row) for row in catalysts],
                    "risks": [dict(row) for row in risks],
                    "contradictions": [dict(row) for row in contradictions],
                    "open_questions": [dict(row) for row in questions],
                    "passes": [dict(row) for row in passes],
                    "events": [dict(row) for row in events],
                })
            if len(assets) != 10:
                return {"source": source, "observed_at": observed, "status": "partial",
                        "assets": dossiers, "error": "The fixed Bureau projection did not return all ten assets."}
            return {"source": source, "observed_at": observed, "status": "verified", "assets": dossiers}
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return {"source": source, "observed_at": observed, "status": "error", "assets": [],
                "error": "Research Bureau data is unavailable."}


def proc_host():
    def cpu_sample():
        fields = Path("/proc/stat").read_text(encoding="ascii").splitlines()[0].split()[1:]
        values = [int(value) for value in fields]
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        return sum(values), idle

    source = "Linux /proc/stat, /proc/meminfo, /proc/loadavg, /proc/uptime, and root statvfs"
    started = now_utc()
    try:
        before = cpu_sample()
        time.sleep(0.15)
        after = cpu_sample()
        total = max(0, after[0] - before[0])
        idle = max(0, after[1] - before[1])
        cpu = round(100 * (total - idle) / total, 2) if total else None
        mem = {}
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            key, _, rest = line.partition(":")
            if key in {"MemTotal", "MemAvailable"}:
                mem[key] = int(rest.strip().split()[0]) * 1024
        total_bytes = mem["MemTotal"]
        available = mem["MemAvailable"]
        stat = os.statvfs("/")
        disk_total = stat.f_blocks * stat.f_frsize
        disk_free = stat.f_bavail * stat.f_frsize
        loads = os.getloadavg()
        uptime = float(Path("/proc/uptime").read_text(encoding="ascii").split()[0])
        return {"source": source, "observed_at": now_utc(), "status": "verified",
                "cpu_busy_percent": cpu, "load_1_5_15": [round(v, 2) for v in loads],
                "memory_total_bytes": total_bytes, "memory_available_bytes": available,
                "memory_used_bytes": max(0, total_bytes - available),
                "root_total_bytes": disk_total, "root_free_bytes": disk_free,
                "root_used_bytes": max(0, disk_total - disk_free), "uptime_seconds": int(uptime)}
    except (OSError, ValueError, IndexError, KeyError):
        return {"source": source, "observed_at": started, "status": "error",
                "error": "Host evidence is unavailable."}


def proc_network():
    source = "/proc/net/dev and selected /proc/net/tcp* and udp* listener rows"
    observed = now_utc()
    try:
        interfaces = []
        for line in Path("/proc/net/dev").read_text(encoding="ascii").splitlines()[2:]:
            name, counters = line.split(":", 1)
            values = [int(value) for value in counters.split()]
            interface_name = name.strip()
            if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,32}", interface_name):
                continue
            interfaces.append({"name": interface_name, "rx_bytes": values[0], "rx_packets": values[1],
                               "tx_bytes": values[8], "tx_packets": values[9]})
        listeners = []
        wanted = {22, 8443, 18789}
        for protocol, file_name, states in (("TCP", "tcp", {"0A"}), ("UDP", "udp", {"07"})):
            for suffix in ("", "6"):
                for line in Path(f"/proc/net/{file_name}{suffix}").read_text(encoding="ascii").splitlines()[1:]:
                    cols = line.split()
                    if len(cols) < 4 or cols[3] not in states:
                        continue
                    raw_addr, raw_port = cols[1].split(":")
                    port = int(raw_port, 16)
                    if port not in wanted:
                        continue
                    if suffix == "6":
                        addr = "::" if set(raw_addr) <= {"0"} else "IPv6"
                    else:
                        addr = ".".join(str(int(raw_addr[i:i + 2], 16)) for i in (6, 4, 2, 0))
                    listeners.append({"protocol": protocol, "address": f"{addr}:{port}", "port": port})
        listeners.sort(key=lambda row: (row["port"], row["protocol"], row["address"]))
        return {"source": source, "observed_at": now_utc(), "status": "verified",
                "interfaces": interfaces[:32], "listeners": listeners[:32]}
    except (OSError, ValueError, IndexError):
        return {"source": source, "observed_at": observed, "status": "error",
                "interfaces": [], "listeners": [], "error": "Network evidence is unavailable."}


def proc_processes():
    source = "numeric /proc entries and process comm files; arguments and environments excluded"
    observed = now_utc()
    try:
        count = 0
        samples = []
        for entry in os.scandir("/proc"):
            if not entry.name.isdecimal() or not entry.is_dir(follow_symlinks=False):
                continue
            count += 1
            if len(samples) < 20:
                try:
                    name = Path(entry.path, "comm").read_text(encoding="utf-8").strip()
                    if name in PROCESS_NAMES:
                        samples.append({"name": name, "pid": int(entry.name)})
                except (OSError, ValueError, UnicodeError):
                    continue
        samples.sort(key=lambda row: (row["name"], row["pid"]))
        return {"source": source, "observed_at": now_utc(), "status": "partial",
                "process_count": count, "truncated": True, "samples": samples[:12]}
    except OSError:
        return {"source": source, "observed_at": observed, "status": "error",
                "process_count": None, "truncated": True, "samples": [],
                "error": "Process evidence is unavailable."}


def unit_rows(command, units):
    props = "Id,LoadState,ActiveState,SubState"
    result = subprocess.run(command + ["show", "--no-pager", f"--property={props}", *units],
                            capture_output=True, text=True, timeout=3, check=False)
    if result.returncode != 0:
        raise RuntimeError
    blocks = [block for block in result.stdout.strip().split("\n\n") if block.strip()]
    rows = []
    for index, name in enumerate(units):
        fields = {}
        if index < len(blocks):
            for line in blocks[index].splitlines():
                key, sep, value = line.partition("=")
                if sep and key in {"LoadState", "ActiveState", "SubState"}:
                    fields[key] = value[:32]
        load = fields.get("LoadState", "not-found")
        active = fields.get("ActiveState", "unknown")
        sub = fields.get("SubState", "unknown")
        if load not in {"loaded", "not-found", "masked", "error", "unknown", "stub", "bad-setting"}:
            load = "unknown"
        if active not in {"active", "inactive", "failed", "activating", "deactivating", "reloading", "maintenance", "unknown"}:
            active = "unknown"
        if not re.fullmatch(r"[a-z0-9-]{1,24}", sub):
            sub = "unknown"
        rows.append({"name": name, "load": load, "active": active, "sub": sub})
    return rows


def proc_units():
    source = "fixed systemd unit allowlist and fixed loopback gateway TCP probe"
    observed = now_utc()
    try:
        system = unit_rows(["systemctl"], list(SYSTEM_UNITS))
    except (OSError, subprocess.TimeoutExpired, RuntimeError):
        system = [{"name": name, "load": "unknown", "active": "unknown", "sub": "unknown"}
                  for name in SYSTEM_UNITS]
    try:
        user = unit_rows(["systemctl", "--user"], ["openclaw-gateway.service"])
    except (OSError, subprocess.TimeoutExpired, RuntimeError):
        user = [{"name": "openclaw-gateway.service", "load": "unknown", "active": "unknown", "sub": "unknown"}]
    try:
        with socket.create_connection(("127.0.0.1", 18789), timeout=0.25):
            gateway_listener = True
    except OSError:
        gateway_listener = False
    return {"source": source, "observed_at": now_utc(),
            "status": "partial", "units": system + user,
            "gateway_tcp_18789": gateway_listener}


def neural_data():
    sections = {"host": proc_host(), "network": proc_network(),
                "processes": proc_processes(), "units": proc_units()}
    statuses = [section["status"] for section in sections.values()]
    return {"observed_at": now_utc(), "status": "error" if all(v == "error" for v in statuses)
            else ("partial" if "partial" in statuses or "error" in statuses else "verified"),
            "sections": sections,
            "coverage_note": "Live host evidence only. No LLM, token, cost, prompt, or CODE3 analytics are represented."}


class Handler(BaseHTTPRequestHandler):
    server_version = "LabReadOnlyBridge/1"
    sys_version = ""

    def log_message(self, _format, *_args):
        return

    def reply(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if self.headers.get("Origin") == ALLOWED_ORIGIN:
            self.send_header("Access-Control-Allow-Origin", ALLOWED_ORIGIN)
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/api/lab/neural":
            if self.headers.get("Origin") not in (None, ALLOWED_ORIGIN):
                return self.reply(403, {"error": "Origin not allowed."})
            self.reply(200, neural_data())
        elif path == "/api/lab/project-sync":
            if self.headers.get("Origin") not in (None, ALLOWED_ORIGIN):
                return self.reply(403, {"error": "Origin not allowed."})
            self.reply(200, project_sync_data())
        elif path == "/api/lab/research-bureau":
            if self.headers.get("Origin") not in (None, ALLOWED_ORIGIN):
                return self.reply(403, {"error": "Origin not allowed."})
            self.reply(200, research_bureau_data())
        elif path == "/api/lab/change-tracker":
            if self.headers.get("Origin") not in (None, ALLOWED_ORIGIN):
                return self.reply(403, {"error": "Origin not allowed."})
            self.reply(200, change_tracker_data())
        elif path == "/api/lab/hal-scorecard":
            if self.headers.get("Origin") not in (None, ALLOWED_ORIGIN):
                return self.reply(403, {"error": "Origin not allowed."})
            self.reply(200, hal_scorecard_data())
        elif path == "/api/lab/usage-jobs":
            if self.headers.get("Origin") not in (None, ALLOWED_ORIGIN):
                return self.reply(403, {"error": "Origin not allowed."})
            self.reply(200, usage_jobs_data())
        elif path == "/api/lab/system-health":
            if self.headers.get("Origin") not in (None, ALLOWED_ORIGIN):
                return self.reply(403, {"error": "Origin not allowed."})
            self.reply(200, system_health_data())
        else:
            self.reply(404, {"error": "Not found."})

    def reject_method(self):
        self.reply(405, {"error": "Read-only GET endpoint."})

    do_HEAD = reject_method
    do_POST = reject_method
    do_PUT = reject_method
    do_PATCH = reject_method
    do_DELETE = reject_method
    do_OPTIONS = reject_method
    do_CONNECT = reject_method
    do_TRACE = reject_method


class LoopbackServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


if __name__ == "__main__":
    server = LoopbackServer((HOST, PORT), Handler)
    server.serve_forever(poll_interval=0.5)
