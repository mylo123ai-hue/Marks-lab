"""Read-only, bounded projection of Lab usage and job records.

No data is written. The only cache is process memory and expires after 60 seconds.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import json
import math
import os
import re
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

AGENTS_ROOT = Path("/opt/lab/.openclaw/agents")
SYNC_ROOT = Path("/opt/lab/.openclaw/state/hal-project-sync")
CODE3_ROOT = Path("/opt/lab/.openclaw/code3/jobs")
OPENCLAW_DB = Path("/opt/lab/.openclaw/state/openclaw.sqlite")
COST_BALANCES = Path("/opt/lab/.openclaw/workspace/cost-tracker/balances.jsonl")
AGENTS = {
    "main": "HAL",
    "neural": "Neural",
    "email-agent": "Accounts",
    "security-agent": "Security",
    "research-analysis-agent": "Research",
}
AGENT_DB = {key: AGENTS_ROOT / key / "agent" / "openclaw-agent.sqlite" for key in AGENTS}
CACHE_TTL_SECONDS = 60
MAX_SYNC_FILES = 2000
MAX_CODE3_FILES = 5000
MAX_NATIVE_ROWS = 5000
MAX_RECENT = 20

_zstd = None
_cache = None
_cache_at = 0.0
_building = False
_cache_lock = threading.Lock()


def _zstd_lib():
    global _zstd
    if _zstd is None:
        name = ctypes.util.find_library("zstd")
        if not name:
            raise RuntimeError("zstd decoder unavailable")
        lib = ctypes.CDLL(name)
        lib.ZSTD_decompress.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t]
        lib.ZSTD_decompress.restype = ctypes.c_size_t
        lib.ZSTD_getFrameContentSize.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        lib.ZSTD_getFrameContentSize.restype = ctypes.c_ulonglong
        lib.ZSTD_decompressBound.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        lib.ZSTD_decompressBound.restype = ctypes.c_ulonglong
        lib.ZSTD_isError.argtypes = [ctypes.c_size_t]
        lib.ZSTD_isError.restype = ctypes.c_uint
        _zstd = lib
    return _zstd


def _decompress(blob: bytes, expected_size: int | None = None) -> bytes:
    lib = _zstd_lib()
    src = ctypes.create_string_buffer(blob)
    size = expected_size
    if not size:
        frame_size = lib.ZSTD_getFrameContentSize(src, len(blob))
        size = int(frame_size) if frame_size < (1 << 64) - 2 else int(lib.ZSTD_decompressBound(src, len(blob)))
    if size < 0 or size > 16 * 1024 * 1024:
        raise ValueError("transcript event exceeds decode bound")
    dst = ctypes.create_string_buffer(size)
    got = lib.ZSTD_decompress(dst, size, src, len(blob))
    if lib.ZSTD_isError(got) or got <= 0 or (expected_size and got != expected_size):
        raise ValueError("invalid zstd transcript data")
    return dst.raw[:got]


def _json_event(event_json, event_zstd, utf8_bytes):
    if event_json:
        return json.loads(event_json)
    if event_zstd:
        return json.loads(_decompress(event_zstd, utf8_bytes))
    return None


def _timestamp(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        try:
            return datetime.fromtimestamp(value / 1000, timezone.utc)
        except (ValueError, OverflowError, OSError):
            return None
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return None
        return dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z") if dt else None


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return int(value)


def _safe_model(value, default="Unknown"):
    if not isinstance(value, str):
        return default
    value = re.sub(r"[^A-Za-z0-9._:/+@-]", "", value)[:100]
    return value or default


def _metric_bucket():
    return {"events": 0, "input": 0, "output": 0, "cache_read": 0, "cache_write": 0,
            "runtime_cost": 0.0, "runtime_cost_events": 0, "runtime_cost_zero_events": 0}


def _add_usage(target, usage):
    """Add one recorded inference event. Missing fields remain missing, never become zero."""
    target["events"] += 1
    fields = (("input", "input"), ("output", "output"), ("cache_read", "cacheRead"), ("cache_write", "cacheWrite"))
    for dest, source in fields:
        value = _num(usage.get(source))
        if value is None:
            target.setdefault("missing_" + dest, 0)
            target["missing_" + dest] += 1
        else:
            target[dest] += value
    cost = usage.get("cost") if isinstance(usage.get("cost"), dict) else {}
    value = cost.get("total")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
        target["runtime_cost"] += float(value)
        target["runtime_cost_events"] += 1
        if value == 0:
            target["runtime_cost_zero_events"] += 1
        target.setdefault("runtime_cost_origins", Counter())[str(cost.get("totalOrigin", "not recorded"))[:50]] += 1
    else:
        target["missing_runtime_cost"] = target.get("missing_runtime_cost", 0) + 1


def _public_metric(bucket):
    out = {}
    for key, value in bucket.items():
        if isinstance(value, Counter): out[key] = dict(value)
        elif isinstance(value, dict): out[key] = _public_metric(value)
        elif key == "runtime_cost": out[key] = round(value, 8)
        else: out[key] = value
    return out


def _combine_metrics(first, second):
    """Combine token buckets while preserving missing-field counts."""
    combined = _metric_bucket()
    for key in ("runtime_cost", "runtime_cost_events", "runtime_cost_zero_events"):
        combined.pop(key, None)
    keys = set(first or {}) | set(second or {})
    for key in keys:
        if key in {"runtime_cost", "runtime_cost_events", "runtime_cost_zero_events", "runtime_cost_origins", "missing_runtime_cost"}:
            continue
        left = (first or {}).get(key, 0)
        right = (second or {}).get(key, 0)
        if isinstance(left, (int, float)) and not isinstance(left, bool) and isinstance(right, (int, float)) and not isinstance(right, bool):
            combined[key] = left + right
    return combined


def scan_agent_usage(agent_id: str, db_path: Path, now: datetime | None = None):
    """Scan current active transcript events and compressed reset/delete archives once."""
    now = now or datetime.now(timezone.utc)
    source = {"agent": agent_id, "label": AGENTS[agent_id], "status": "unavailable", "events_scanned": 0,
              "assistant_messages": 0, "missing_usage_events": 0, "unreadable_events": 0,
              "missing_event_identity": 0,
              "archived_transcripts": 0, "coverage": "Canonical transcript source unavailable."}
    by_window = {name: _metric_bucket() for name in ("today", "7d", "30d")}
    by_model = defaultdict(_metric_bucket)
    session_metrics = defaultdict(_metric_bucket)
    daily_metrics = defaultdict(_metric_bucket)
    cutoff = {"today": now.replace(hour=0, minute=0, second=0, microsecond=0),
              "7d": now - timedelta(days=7), "30d": now - timedelta(days=30)}
    cutoff_ms = int(cutoff["30d"].timestamp() * 1000)
    seen = set()

    def consume(event, session_id):
        if not isinstance(event, dict) or event.get("type") != "message":
            return
        event_id = event.get("id")
        if isinstance(event_id, str):
            key = (session_id, event_id)
            if key in seen:
                return
            seen.add(key)
        msg = event.get("message")
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            return
        dt = _timestamp(msg.get("timestamp") or event.get("timestamp"))
        if dt is not None and dt < cutoff["30d"]:
            return
        source["assistant_messages"] += 1
        if not isinstance(event_id, str) or not event_id:
            source["missing_event_identity"] += 1
            source["missing_usage_events"] += 1
            return
        usage = msg.get("usage")
        if not isinstance(usage, dict):
            source["missing_usage_events"] += 1
            return
        if dt is None:
            source["missing_usage_events"] += 1
            return
        provider = _safe_model(msg.get("provider"))
        model = _safe_model(msg.get("model"))
        group = by_model[(provider, model)]
        group["last_event_at"] = max(group.get("last_event_at", ""), _iso(dt))
        _add_usage(group, usage)
        group.setdefault("windows", {name: _metric_bucket() for name in ("today", "7d", "30d")})
        _add_usage(session_metrics[session_id], usage)
        for window, start in cutoff.items():
            if dt >= start:
                _add_usage(by_window[window], usage)
                _add_usage(group["windows"][window], usage)
        if dt >= cutoff["30d"]:
            _add_usage(daily_metrics[dt.date().isoformat()], usage)

    try:
        uri = f"file:{db_path}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=1.5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA busy_timeout=1500")
        source["running_sessions"] = conn.execute("SELECT COUNT(*) FROM session_nodes WHERE status='running'").fetchone()[0]
        # Active event ordering excludes transcript events removed by rewind/rewrite.
        for row in conn.execute("""SELECT a.session_id, t.event_json, t.event_zstd, t.event_utf8_bytes
                                   FROM session_transcript_active_events a
                                   JOIN session_windows w ON w.session_id=a.session_id
                                   JOIN transcript_events t ON t.session_id=a.session_id AND t.seq=a.event_seq
                                   WHERE w.updated_at >= ?""", (cutoff_ms,)):
            # The indexed session-window timestamp limits this scan to sessions with
            # activity in the requested maximum 30-day window.
            source["events_scanned"] += 1
            try:
                consume(_json_event(row["event_json"], row["event_zstd"], row["event_utf8_bytes"]), row["session_id"])
            except (ValueError, TypeError, json.JSONDecodeError, RuntimeError):
                source["unreadable_events"] += 1
        # Reset and deleted sessions are retained as zstd JSONL archives. Include them once
        # by stable event id so archive/current overlap cannot double-count an inference.
        for session_id, blob, encoding in conn.execute("SELECT session_id, archive_blob, encoding FROM session_transcript_archives WHERE created_at >= ?", (cutoff_ms,)):
            source["archived_transcripts"] += 1
            try:
                raw = blob if encoding == "identity" else _decompress(blob)
                for line in raw.splitlines():
                    if line:
                        source["events_scanned"] += 1
                        consume(json.loads(line), session_id)
            except (ValueError, TypeError, json.JSONDecodeError, RuntimeError):
                source["unreadable_events"] += 1
        session_keys = dict(conn.execute("SELECT session_id, session_key FROM session_windows"))
        for session_id, session_key in conn.execute("SELECT current_session_id, session_key FROM session_nodes WHERE session_key LIKE 'agent:main:project-sync:%'"):
            if isinstance(session_id, str) and session_key == f"agent:main:project-sync:{session_id}":
                session_keys.setdefault(session_id, session_key)
        conn.close()
        missing_fields = {key.removeprefix("missing_"): value for key, value in by_window["30d"].items()
                          if key.startswith("missing_") and value}
        source["missing_field_counts"] = missing_fields
        source["status"] = "complete" if source["unreadable_events"] == 0 and source["missing_usage_events"] == 0 and not missing_fields and not source["missing_event_identity"] else "partial"
        source["coverage"] = (
            "Active transcript events in sessions updated within 30 days plus retained reset/delete archives created within 30 days scanned; one assistant message with usage counts once by session/event id. "
            f"{source['assistant_messages'] - source['missing_usage_events']} usage records counted; "
            f"{source['missing_usage_events']} assistant records lacked usable usage or stable IDs ({source['missing_event_identity']} missing IDs), {source['unreadable_events']} events were unreadable, "
            f"and missing 30-day fields were {json.dumps(missing_fields, sort_keys=True)}."
        )
        source["session_keys"] = session_keys
        source["session_usage"] = {sid: _public_metric(metric) for sid, metric in session_metrics.items()}
        source["daily"] = {day: _public_metric(metric) for day, metric in daily_metrics.items()}
        source["models"] = [{"provider": p, "model": m, "last_event_at": metric.get("last_event_at"),
                              "windows": _public_metric(metric.get("windows", {}))}
                            for (p, m), metric in sorted(by_model.items(), key=lambda item: item[1].get("last_event_at", ""), reverse=True)]
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        source["error"] = type(exc).__name__
        source["status"] = "unavailable"
        source["session_keys"] = {}
        source["session_usage"] = {}
        source["daily"] = {}
        source["running_sessions"] = None
        source["models"] = []
    return source, {k: _public_metric(v) for k, v in by_window.items()}


def _status(value):
    text = str(value or "UNKNOWN").upper().replace("-", "_")
    if text in {"RUNNING", "ACTIVE", "STARTED"}: return "running"
    if text in {"DONE", "COMPLETED", "SUCCEEDED", "SUCCESS", "PASS", "OK", "FINISHED"}: return "completed"
    if text in {"FAILED", "FAIL", "ERROR", "ERRORED", "TIMEOUT", "TIMED_OUT"}: return "failed"
    if text in {"BLOCKED", "WAITING", "PENDING_APPROVAL"}: return "blocked"
    if text in {"ACTION_REQUIRED", "REVIEW_REQUIRED", "NEEDS_REVIEW"}: return "review_required"
    if text in {"QUEUED", "SCHEDULED"}: return "queued"
    if text in {"CANCELLED", "CANCELED", "KILLED", "INTERRUPTED"}: return "cancelled"
    if text == "SKIPPED": return "skipped"
    return "unknown"


def _millis(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return _iso(datetime.fromtimestamp(value / 1000, timezone.utc))
    return None


def _safe_id(value, limit=180):
    return value[:limit] if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:@/-]{1,500}", value) else None


def _project_sync(sessions_by_agent, usage_by_session=None, sync_root=SYNC_ROOT, now=None):
    usage_by_session = usage_by_session or {}
    result = {"status": "complete", "task_count": 0, "linked_count": 0, "unlinked_count": 0, "tasks": [],
              "windows": {},
              "coverage": "All task JSON records scanned; task rows group exact linked HAL sessions and are not separate spend."}
    try:
        paths = []
        with os.scandir(sync_root) as entries:
            for entry in entries:
                if re.fullmatch(r"[0-9a-f-]{36}\.json", entry.name) and entry.is_file(follow_symlinks=False):
                    paths.append(Path(entry.path))
                    if len(paths) > MAX_SYNC_FILES:
                        break
        if len(paths) > MAX_SYNC_FILES:
            result["status"] = "partial"
            paths = paths[:MAX_SYNC_FILES]
        tasks = []
        now = now or datetime.now(timezone.utc)
        cutoffs = {"today": now.replace(hour=0, minute=0, second=0, microsecond=0),
                   "7d": now - timedelta(days=7), "30d": now - timedelta(days=30)}
        outcomes = {name: {"total": 0, "status_counts": Counter()} for name in cutoffs}
        # SQLite session_id is an internal identifier. Resolve task suffixes only via
        # the exact canonical key stored in session_windows, then attach that row's usage.
        internal_by_key = {}
        for agent, sessions in sessions_by_agent.items():
            for internal_id, key in sessions.items():
                if isinstance(key, str) and key.startswith("agent:"):
                    internal_by_key.setdefault(agent, {})[key] = internal_id
        for path in paths:
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict): continue
                task_id = raw.get("task_id")
                session_id = raw.get("session_id")
                exact_key = f"agent:main:project-sync:{session_id}" if isinstance(session_id, str) else None
                internal_id = internal_by_key.get("main", {}).get(exact_key) if exact_key else None
                linked = internal_id is not None
                status = _status(raw.get("status"))
                created_at = _iso(_timestamp(raw.get("created_at")))
                started_at = _iso(_timestamp(raw.get("started_at")))
                ended_at = _iso(_timestamp(raw.get("finished_at")))
                event_time = _timestamp(raw.get("finished_at") or raw.get("started_at") or raw.get("created_at"))
                if event_time:
                    for window, cutoff in cutoffs.items():
                        if event_time >= cutoff:
                            outcomes[window]["total"] += 1
                            outcomes[window]["status_counts"][status] += 1
                task = {"source": "PROJECT_SYNC", "id": _safe_id(task_id), "status": _status(raw.get("status")),
                        "created_at": created_at, "started_at": started_at, "ended_at": ended_at,
                        "owner": "HAL", "usage_link": "exact" if linked else "UNKNOWN",
                        "session_key": exact_key if linked else None,
                        "usage": usage_by_session.get("main", {}).get(internal_id) if linked else None}
                if linked:
                    result["linked_count"] += 1
                else:
                    result["unlinked_count"] += 1
                tasks.append(task)
            except (OSError, ValueError, UnicodeError):
                result["status"] = "partial"
        tasks.sort(key=lambda item: item.get("created_at") or "", reverse=True)
        result["task_count"] = len(tasks)
        result["windows"] = {name: {"total": item["total"], "status_counts": dict(item["status_counts"])}
                              for name, item in outcomes.items()}
        result["tasks"] = tasks[:MAX_RECENT]
        if result["unlinked_count"]:
            result["status"] = "partial"
            result["coverage"] = (f"All {result['task_count']} task JSON records scanned. Exact session keys linked for "
                                  f"{result['linked_count']}; {result['unlinked_count']} remain UNKNOWN. Task rows group HAL sessions and add no spend.")
        return result
    except OSError:
        return {**result, "status": "unavailable", "coverage": "Project Sync task directory unavailable; no task totals asserted."}


def _code3(code3_root=CODE3_ROOT, controller_root=None, now=None):
    controller_root = Path(controller_root) if controller_root else Path(code3_root).parent / "brute-force-runs"
    result = {"status": "complete", "job_count": 0, "status_counts": {}, "usage": _metric_bucket(), "missing_usage_jobs": 0,
              "missing_time_jobs": 0, "missing_reported_total_jobs": 0, "total_reconciliation_mismatches": 0,
              "jobs": [], "controller_group_count": 0, "controller_groups": [],
              "windows": {}, "coverage": "One inference usage record per /jobs/<id>/job.json; brute-force-runs controller group records are excluded, and nested attempts are not added as separate jobs."}
    try:
        controllers = {}
        try:
            with os.scandir(controller_root) as groups:
                group_paths = []
                for item in groups:
                    if item.is_file(follow_symlinks=False) and item.name.endswith(".json"):
                        group_paths.append(Path(item.path))
                        if len(group_paths) > MAX_CODE3_FILES: break
            for path in group_paths[:MAX_CODE3_FILES]:
                try:
                    if path.stat().st_size > 1024 * 1024: continue
                    row = json.loads(path.read_text(encoding="utf-8"))
                    run_id = _safe_id(row.get("run_id")) if isinstance(row, dict) else None
                    if run_id and path.stem == run_id:
                        controllers[run_id] = {"run_id": run_id, "status": _status(row.get("status"))}
                except (OSError, ValueError, UnicodeError):
                    continue
            result["controller_group_count"] = len(controllers)
            result["controller_groups"] = sorted(controllers.values(), key=lambda x: x["run_id"])[-MAX_RECENT:]
        except OSError:
            pass
        paths = []
        with os.scandir(code3_root) as dirs:
            for item in dirs:
                if item.is_dir(follow_symlinks=False):
                    p = Path(item.path) / "job.json"
                    if p.is_file() and not p.is_symlink():
                        paths.append(p)
                        if len(paths) > MAX_CODE3_FILES:
                            break
        if len(paths) > MAX_CODE3_FILES:
            paths = paths[:MAX_CODE3_FILES]
            result["status"] = "partial"
        status_counts = Counter()
        matched_controller_passes = 0
        records = []
        totals = _metric_bucket()
        windows = {name: _metric_bucket() for name in ("today", "7d", "30d")}
        by_model = defaultdict(lambda: {name: _metric_bucket() for name in ("today", "7d", "30d")})
        job_windows = {name: {"total": 0, "status_counts": Counter()} for name in ("today", "7d", "30d")}
        now = now or datetime.now(timezone.utc)
        cutoffs = {"today": now.replace(hour=0, minute=0, second=0, microsecond=0),
                   "7d": now - timedelta(days=7), "30d": now - timedelta(days=30)}
        for path in paths:
            try:
                if path.stat().st_size > 1024 * 1024: raise ValueError("oversized record")
                raw = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict): continue
                state = _status(raw.get("state")); status_counts[state] += 1
                u = raw.get("usage") if isinstance(raw.get("usage"), dict) else None
                usage = None
                if u:
                    cached = _num(u.get("cached_input")); uncached = _num(u.get("uncached_input")); output = _num(u.get("output_tokens"))
                    usage = {}
                    if uncached is not None: usage["input"] = uncached
                    if output is not None: usage["output"] = output
                    if cached is not None: usage["cacheRead"] = cached
                    # CODE3 schema does not report cache-write tokens.
                when = _timestamp(raw.get("finished_at") or raw.get("started_at") or raw.get("created_at"))
                if when is not None:
                    for window, cutoff in cutoffs.items():
                        if when >= cutoff:
                            job_windows[window]["total"] += 1
                            job_windows[window]["status_counts"][state] += 1
                if usage:
                    _add_usage(totals, usage)
                    model_name = _safe_model(raw.get("model"))
                    reported_total = _num(u.get("total_tokens"))
                    component_fields = (u.get("cached_input"), u.get("uncached_input"), u.get("output_tokens"))
                    components_complete = all(_num(value) is not None for value in component_fields)
                    component_total = sum(_num(value) for value in component_fields) if components_complete else None
                    if reported_total is None:
                        result["missing_reported_total_jobs"] += 1
                    else:
                        totals["reported_total_tokens"] = totals.get("reported_total_tokens", 0) + reported_total
                        if components_complete and reported_total != component_total:
                            result["total_reconciliation_mismatches"] += 1
                    if when is None:
                        result["missing_time_jobs"] += 1
                    else:
                        for window, cutoff in cutoffs.items():
                            if when >= cutoff:
                                _add_usage(windows[window], usage)
                                model_window = by_model[model_name][window]
                                _add_usage(model_window, usage)
                                if reported_total is not None:
                                    windows[window]["reported_total_tokens"] = windows[window].get("reported_total_tokens", 0) + reported_total
                                    model_window["reported_total_tokens"] = model_window.get("reported_total_tokens", 0) + reported_total
                                if reported_total is not None and components_complete and reported_total != component_total:
                                    windows[window]["total_reconciliation_mismatches"] = windows[window].get("total_reconciliation_mismatches", 0) + 1
                                    model_window["total_reconciliation_mismatches"] = model_window.get("total_reconciliation_mismatches", 0) + 1
                else:
                    result["missing_usage_jobs"] += 1
                run_id = _safe_id(raw.get("brute_force_run_id")) if raw.get("source") == "brute_force" else None
                pass_num = _num(raw.get("brute_force_pass")) if run_id else None
                controller = controllers.get(run_id) if run_id else None
                has_controller_link = bool(controller and pass_num is not None)
                matched_controller_passes += int(has_controller_link)
                records.append({"source": "CODE3", "id": _safe_id(raw.get("id")) or path.parent.name,
                                "status": state, "title": "CODE3 job",
                                "model": _safe_model(raw.get("model")), "owner": "CODE3",
                                "created_at": raw.get("created_at") if isinstance(raw.get("created_at"), str) else None,
                                "started_at": raw.get("started_at") if isinstance(raw.get("started_at"), str) else None,
                                "ended_at": raw.get("finished_at") if isinstance(raw.get("finished_at"), str) else None,
                                "usage_recorded": bool(usage),
                                "controller_run_id": controller["run_id"] if has_controller_link else None,
                                "controller_status": controller["status"] if has_controller_link else None,
                                "brute_force_pass": pass_num})
            except (OSError, ValueError, UnicodeError):
                result["status"] = "partial"
        records.sort(key=lambda item: item.get("created_at") or "", reverse=True)
        result.update(job_count=sum(status_counts.values()), status_counts=dict(status_counts), usage=_public_metric(totals),
                      windows={key: _public_metric(value) for key, value in windows.items()}, jobs=records[:MAX_RECENT],
                      models=[{"model": model, "provider": "UNKNOWN / unverified", "windows":
                               {name: _public_metric(metric) for name, metric in grouped.items()}}
                              for model, grouped in sorted(by_model.items())])
        result["job_windows"] = {name: {"total": item["total"], "status_counts": dict(item["status_counts"])}
                                  for name, item in job_windows.items()}
        result["matched_controller_passes"] = matched_controller_passes
        if result["missing_usage_jobs"] or result["missing_time_jobs"] or result["missing_reported_total_jobs"]: result["status"] = "partial"
        return result
    except OSError:
        return {**result, "status": "unavailable", "coverage": "CODE3 jobs directory unavailable; no totals asserted."}


def _native(db_path=OPENCLAW_DB, now=None):
    result = {"status": "unavailable", "definitions": {"total": None, "enabled": None, "disabled": None},
              "definition_rows": [], "flow_rows": {"total": None, "status_counts": {}},
              "execution_counts": {}, "executions": [], "job_windows": {},
              "coverage": "Authoritative OpenClaw database unavailable; task and receipt totals are UNKNOWN."}
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA busy_timeout=1500")
        defs = conn.execute("SELECT job_id,name,enabled,owner_agent_id,agent_id FROM cron_jobs LIMIT ?", (MAX_NATIVE_ROWS + 1,)).fetchall()
        if len(defs) > MAX_NATIVE_ROWS: result["status"] = "partial"; defs = defs[:MAX_NATIVE_ROWS]
        result["definitions"] = {"total": len(defs), "enabled": sum(bool(r["enabled"]) for r in defs), "disabled": sum(not bool(r["enabled"]) for r in defs)}
        result["definition_rows"] = [{"id": _safe_id(r["job_id"]), "name": re.sub(r"[^A-Za-z0-9_.:-]", "", str(r["name"] or ""))[:70],
                                      "enabled": bool(r["enabled"]), "owner": _safe_id(r["owner_agent_id"] or r["agent_id"])} for r in defs]
        tasks = conn.execute("SELECT task_id,runtime,task_kind,source_id,requester_session_key,owner_key,child_session_key,parent_flow_id,parent_task_id,agent_id,requester_agent_id,run_id,status,created_at,started_at,ended_at FROM task_runs ORDER BY created_at DESC LIMIT ?", (MAX_NATIVE_ROWS + 1,)).fetchall()
        receipts = conn.execute("SELECT receipt_id,job_id,agent_id,request_run_id,status,started_at_ms,finished_at_ms FROM cron_run_receipts ORDER BY started_at_ms DESC LIMIT ?", (MAX_NATIVE_ROWS + 1,)).fetchall()
        if len(tasks) > MAX_NATIVE_ROWS or len(receipts) > MAX_NATIVE_ROWS: result["status"] = "partial"
        tasks = tasks[:MAX_NATIVE_ROWS]; receipts = receipts[:MAX_NATIVE_ROWS]
        flow_counts = Counter()
        flow_total = 0
        for (status, count) in conn.execute("SELECT status,COUNT(*) FROM flow_runs GROUP BY status"):
            flow_counts[_status(status)] += count; flow_total += count
        result["flow_rows"] = {"total": flow_total, "status_counts": dict(flow_counts), "note": "Workflow grouping rows; excluded from execution totals."}
        conn.close()
        # A cron receipt and task_runs row for the same source/job and exact start instant
        # are two native views of one execution. Keep the task row and attach the receipt.
        covered = set()
        receipt_by_id = {r["receipt_id"]: r for r in receipts}
        items = []
        for row in tasks:
            start = row["started_at"] or row["created_at"]
            matched = None
            if row["runtime"] == "cron":
                for rec in receipts:
                    if row["source_id"] == rec["job_id"] and start == rec["started_at_ms"]:
                        matched = rec; covered.add(rec["receipt_id"]); break
                    run_id = row["run_id"] or ""
                    if run_id and rec["receipt_id"] in run_id and (not rec["request_run_id"] or rec["request_run_id"] in run_id):
                        matched = rec; covered.add(rec["receipt_id"]); break
            status = _status(row["status"])
            if matched:
                # Runtime receipt is the automation terminal authority where task mirror lags.
                status = _status(matched["status"] if matched["status"] != "ok" else "completed")
            items.append({"source": "OpenClaw task", "id": _safe_id(row["task_id"]), "run_id": _safe_id(row["run_id"]),
                          "status": status, "owner": _safe_id(row["agent_id"] or row["requester_agent_id"]),
                          "created_at": _millis(row["created_at"]), "started_at": _millis(row["started_at"]), "ended_at": _millis(row["ended_at"]),
                          "parent_flow_id": _safe_id(row["parent_flow_id"]), "parent_task_id": _safe_id(row["parent_task_id"]),
                          "child_session_key": _safe_id(row["child_session_key"]),
                          "receipt_id": _safe_id(matched["receipt_id"]) if matched else None})
        for rec in receipts:
            if rec["receipt_id"] in covered: continue
            items.append({"source": "OpenClaw receipt", "id": _safe_id(rec["receipt_id"]), "run_id": _safe_id(rec["request_run_id"]),
                          "status": _status(rec["status"] if rec["status"] != "ok" else "completed"),
                          "owner": _safe_id(rec["agent_id"]), "created_at": _millis(rec["started_at_ms"]),
                          "started_at": _millis(rec["started_at_ms"]), "ended_at": _millis(rec["finished_at_ms"]),
                          "parent_flow_id": None, "parent_task_id": None, "child_session_key": None, "receipt_id": _safe_id(rec["receipt_id"])})
        items.sort(key=lambda item: item.get("started_at") or item.get("created_at") or "", reverse=True)
        counts = Counter(item["status"] for item in items)
        now = now or datetime.now(timezone.utc)
        cutoffs = {"today": now.replace(hour=0, minute=0, second=0, microsecond=0),
                   "7d": now - timedelta(days=7), "30d": now - timedelta(days=30)}
        job_windows = {name: {"total": 0, "status_counts": Counter()} for name in cutoffs}
        for item in items:
            stamp = _timestamp(item.get("ended_at") or item.get("started_at") or item.get("created_at"))
            if stamp:
                for window, cutoff in cutoffs.items():
                    if stamp >= cutoff:
                        job_windows[window]["total"] += 1
                        job_windows[window]["status_counts"][item["status"]] += 1
        result.update(status="partial" if result["status"] == "partial" else "complete", execution_counts=dict(counts),
                      execution_total=len(items), executions=items[:MAX_RECENT],
                      job_windows={name: {"total": data["total"], "status_counts": dict(data["status_counts"])}
                                   for name, data in job_windows.items()},
                      coverage=f"{len(tasks)} task runs and {len(receipts)} receipts scanned; exact job+start or receipt/run id matches were deduplicated. {len(covered)} receipts overlap task runs.")
        return result
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        result["error"] = type(exc).__name__
        return result


def _provider_balances(path=COST_BALANCES):
    result = {"status": "unavailable", "observations": [], "coverage": "Provider balance log unavailable; no balance is inferred."}
    try:
        if path.stat().st_size > 2 * 1024 * 1024:
            return {**result, "status": "partial", "coverage": "Provider balance log exceeds the 2 MiB read bound."}
        latest = {}
        malformed = 0
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                if len(line) > 64 * 1024:
                    malformed += 1
                    continue
                try:
                    row = json.loads(line)
                except (ValueError, UnicodeError):
                    malformed += 1
                    continue
                if not isinstance(row, dict) or not isinstance(row.get("provider"), str):
                    malformed += 1
                    continue
                provider = _safe_model(row["provider"])
                stamp = _timestamp(row.get("ts"))
                if not stamp:
                    malformed += 1
                    continue
                if provider not in latest or stamp > latest[provider][0]:
                    latest[provider] = (stamp, row)
        for provider, (stamp, row) in sorted(latest.items()):
            has_observation = any(isinstance(row.get(key), (int, float)) and not isinstance(row.get(key), bool)
                                  and math.isfinite(row.get(key)) for key in
                                  ("value", "total_credits", "remaining", "limit_remaining"))
            available = row.get("metric") != "error" and row.get("is_available") is not False and has_observation
            observation = {"provider": provider, "observed_at": _iso(stamp),
                           "status": "available" if available else "unavailable",
                           "metric": _safe_model(row.get("metric"), "Unknown"),
                           "currency": _safe_model(row.get("currency"), "Unknown")}
            for key in ("value", "total_credits", "total_usage", "remaining", "limit", "limit_remaining",
                        "usage_daily", "usage_weekly", "usage_monthly"):
                value = row.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                    observation[key] = round(float(value), 8)
            latest_balance = observation.get("value", observation.get("remaining"))
            observation["balance"] = latest_balance
            result["observations"].append(observation)
        result["status"] = "partial" if malformed else "complete"
        result["coverage"] = (f"Latest sanitized observation per provider from cost-tracker balances.jsonl; "
                              f"{len(result['observations'])} providers, {malformed} malformed rows omitted. "
                              "Observations are not billing-ledger verification.")
        return result
    except (OSError, RuntimeError):
        return result


def build_usage_jobs(now: datetime | None = None):
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None: now = now.replace(tzinfo=timezone.utc)
    agent_sources = {}; per_agent = {}; session_maps = {}; session_usage_maps = {}; daily = defaultdict(_metric_bucket)
    windows = {name: _metric_bucket() for name in ("today", "7d", "30d")}
    all_models = []
    for agent_id, path in AGENT_DB.items():
        source, metrics = scan_agent_usage(agent_id, path, now)
        session_maps[agent_id] = source.get("session_keys", {})
        session_usage_maps[agent_id] = source.get("session_usage", {})
        for day, metric in source.get("daily", {}).items():
            for key, value in metric.items():
                if isinstance(value, (int, float)): daily[day][key] = daily[day].get(key, 0) + value
        agent_sources[agent_id] = {k: v for k, v in source.items() if k not in {"session_keys", "session_usage", "models", "daily"}}
        per_agent[agent_id] = {"label": AGENTS[agent_id], "status": source["status"],
                               "running_sessions": source.get("running_sessions"), "windows": metrics, "models": source["models"]}
        for window in windows:
            for key, value in metrics[window].items():
                if key in {"runtime_cost_origins"}: continue
                if isinstance(value, (int, float)): windows[window][key] = windows[window].get(key, 0) + value
        for model in source["models"]:
            all_models.append({"agent": agent_id, **model})
    sync = _project_sync(session_maps, session_usage_maps)
    code3 = _code3()
    native = _native()
    balances = _provider_balances()
    agent_windows = {name: _public_metric(metric) for name, metric in windows.items()}
    lab_windows = {name: _public_metric(_combine_metrics(windows[name], code3.get("windows", {}).get(name, {})))
                   for name in windows}
    for model in code3.get("models", []):
        all_models.append({"agent": "CODE3", **model})
    return {
        "observed_at": _iso(now), "cache_ttl_seconds": CACHE_TTL_SECONDS,
        "status": "partial" if any(s["status"] != "complete" for s in agent_sources.values()) or sync["status"] != "complete" or code3["status"] != "complete" or native["status"] != "complete" or balances["status"] != "complete" else "complete",
        "windows": agent_windows, "agent_windows": agent_windows, "lab_windows": lab_windows,
        "daily": [{"date": day, **_public_metric(metric)} for day, metric in sorted(daily.items())],
        "agents": per_agent, "models": all_models,
        "costs": {"runtime_reported": "Recorded per-event cost.total only; runtime metadata and zero values are displayed as recorded.",
                  "api_equivalent_estimates": "unavailable: no verified current price schedule configured",
                  "provider_credit_balance": f"{balances['status']}: {balances['coverage']}",
                  "provider_balance_status": balances["status"], "provider_balances": balances["observations"],
                  "verified_billed_expenditure": "unavailable: no provider billing ledger connected",
                  "note": "OAuth zero-cost reports are not treated as proof of zero billed spend. CODE3 cost is unavailable."},
        "coverage": {"agents": agent_sources, "code3": {k: v for k, v in code3.items() if k != "jobs"},
                     "project_sync": {k: v for k, v in sync.items() if k != "tasks"},
                     "provider_balances": {k: v for k, v in balances.items() if k != "observations"},
                     "openclaw": {k: v for k, v in native.items() if k not in {"executions", "definition_rows"}},
                     "deduplication": "Agent usage is assistant-message usage once per (agent, session, event id), from active events and retained archives. CODE3 once per job.json; nested controller attempts are not jobs. Project Sync task rows group exact session keys and add no usage. Native cron receipts are merged into exact matching task-run rows; workflow rows and transcript sessions are not execution counts."},
        "jobs": {"code3": code3, "project_sync": sync,
                 "openclaw": native}
    }


def _loading_snapshot():
    metric = {"events": None, "input": None, "output": None, "cache_read": None, "cache_write": None,
              "runtime_cost": None, "runtime_cost_events": None}
    window = {"today": dict(metric), "7d": dict(metric), "30d": dict(metric)}
    return {"observed_at": None, "cache_ttl_seconds": CACHE_TTL_SECONDS, "status": "loading",
            "windows": window["30d"], "agent_windows": window, "lab_windows": window,
            "daily": [], "agents": {aid: {"label": label, "status": "loading", "running_sessions": None,
                    "windows": window, "models": []} for aid, label in AGENTS.items()},
            "models": [], "costs": {"runtime_reported": "Pending source read.", "api_equivalent_estimates": "unavailable",
                    "provider_credit_balance": "unavailable", "verified_billed_expenditure": "unavailable"},
            "coverage": {"agents": {aid: {"status": "loading", "coverage": "Canonical source scan in progress."} for aid in AGENTS},
                         "code3": {"status": "loading"}, "project_sync": {"status": "loading"}, "openclaw": {"status": "loading"}},
            "jobs": {"code3": {"status": "loading", "job_count": None, "status_counts": {}, "jobs": []},
                     "project_sync": {"status": "loading", "task_count": None, "tasks": []},
                     "openclaw": {"status": "loading", "execution_total": None, "execution_counts": {}, "executions": [],
                                  "definitions": {"total": None, "enabled": None}, "flow_rows": {"total": None}}}}


def _refresh_snapshot():
    global _cache, _cache_at, _building
    try:
        started = time.monotonic()
        data = build_usage_jobs()
        data["scan_duration_seconds"] = round(time.monotonic() - started, 3)
        data["observed_at"] = _iso(datetime.now(timezone.utc))
        with _cache_lock:
            _cache = data
            _cache_at = time.monotonic()
    except Exception as exc:  # Preserve last valid data and surface a bounded failure marker.
        with _cache_lock:
            if _cache is not None:
                _cache["refresh_error"] = type(exc).__name__
            _cache_at = time.monotonic() - CACHE_TTL_SECONDS + 5
    finally:
        with _cache_lock:
            _building = False


def usage_jobs_data():
    """Return immediately; run expensive source scans once in a short-lived memory-only worker."""
    global _cache, _cache_at, _building
    start_worker = False
    with _cache_lock:
        if _cache is None:
            _cache = _loading_snapshot()
            _cache_at = 0.0
        if time.monotonic() - _cache_at >= CACHE_TTL_SECONDS and not _building:
            _building = True
            start_worker = True
        result = dict(_cache)
        if _building:
            result["refreshing"] = True
    if start_worker:
        threading.Thread(target=_refresh_snapshot, name="usage-jobs-scan", daemon=True).start()
    return result
