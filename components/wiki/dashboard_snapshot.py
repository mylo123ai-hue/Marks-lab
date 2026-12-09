#!/usr/bin/env python3
"""Build compact, allow-listed Dashboard API projections from persisted Wiki state."""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 2
MAX_RECENT_JOBS = 24
MAX_ACTIVE_ISSUES = 12
MAX_CHANGES = 8
MAX_DREAMS = 80
MAX_DREAMS_PER_AGENT = 200
MAX_DREAM_TEXT = 4000
MAX_LEDGER_BYTES = 2 * 1024 * 1024
SECRET_VALUE = re.compile(r"(?i)(bearer\s+|sk-[a-z0-9_-]{12,}|xox[baprs]-[a-z0-9-]+|AIza[0-9A-Za-z_-]{20,}|gh[pousr]_[A-Za-z0-9_]{20,}|-----BEGIN [^-]+ PRIVATE KEY-----)")
SECRET_ASSIGNMENT = re.compile(r"(?i)\b(?:[A-Z][A-Z0-9_]*_)?(?:PASSWORD|PASSWD|SECRET|API(?:[_\-\s]?KEY)|TOKEN|CREDENTIAL|COOKIE)[A-Z0-9_]*\b\s*[:=]\s*[^\s,;]+")
SECRET_IDENTIFIER = re.compile(r"(?i)\b(?:[A-Z][A-Z0-9_]*_)?(?:PASSWORD|PASSWD|SECRET|API(?:[_\-\s]?KEY)|TOKEN|CREDENTIAL|COOKIE)[A-Z0-9_]*\b")
SENSITIVE_TEXT = re.compile(r"(?i)(system prompt|developer instructions?|ignore (all )?previous|oauth|transcript|conversation history)")
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$")


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def stamp(value: dt.datetime | None = None) -> str:
    return (value or utc_now()).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_time(value: Any) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except ValueError:
        return None


def safe_text(value: Any, limit: int = 180) -> str | None:
    if not isinstance(value, str):
        return None
    text = re.sub(r"[\r\n\t]+", " ", value).strip()
    if not text or SENSITIVE_TEXT.search(text):
        return None
    text = SECRET_VALUE.sub("[redacted]", text)
    text = SECRET_ASSIGNMENT.sub("[redacted]", text)
    text = SECRET_IDENTIFIER.sub("[redacted-name]", text)
    if re.search(r"(?:^|\s)(?:/home/|/root/|/etc/|/var/|~?/\.openclaw/)", text):
        return None
    return text[:limit]


def safe_id(value: Any) -> str | None:
    return value if isinstance(value, str) and SAFE_ID.fullmatch(value) else None


def safe_dream_text(value: str) -> str:
    text = re.sub(r"[\r\t]+", " ", value).strip()[:MAX_DREAM_TEXT]
    text = SECRET_VALUE.sub("[redacted]", text)
    text = SECRET_ASSIGNMENT.sub("[redacted]", text)
    text = SECRET_IDENTIFIER.sub("[redacted-name]", text)
    text = re.sub(r"(?:/home/|/root/|/etc/|/var/|~?/\.openclaw/)[^\s]+", "[redacted path]", text)
    return text


def number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return None
    return value


def source(status: str, observed_at: str | None, name: str, quality: str, detail: str | None = None) -> dict[str, Any]:
    result = {"status": status, "observed_at": observed_at, "source": name, "quality": quality}
    if detail:
        result["detail"] = detail
    return result


def read_dreams(path: Path, known_agents: set[str]) -> tuple[list[dict[str, Any]], str, str | None]:
    """Read only the bounded persisted ledger; never consult or mutate Brain sources."""
    try:
        if path.stat().st_size > MAX_LEDGER_BYTES:
            return [], "unavailable", None
        lines = path.read_text(encoding="utf-8").splitlines()[-2000:]
    except OSError:
        return [], "unavailable", None
    events: dict[str, dict[str, Any]] = {}
    statuses: dict[str, str] = {}
    observed = None
    valid = False
    for line in lines:
        try:
            row = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(row, dict):
            continue
        valid = True
        observed = row.get("recordedAt") if isinstance(row.get("recordedAt"), str) else observed
        dream_id = safe_id(row.get("dreamId"))
        agent_id = safe_id(row.get("agentId"))
        if not dream_id or agent_id not in known_agents:
            continue
        if row.get("event") == "created" and isinstance(row.get("text"), str):
            text = safe_dream_text(row["text"])
            title = safe_text(text.split(".", 1)[0], 180) or "Stored dream"
            events[dream_id] = {
                "id": dream_id, "agent_id": agent_id, "title": title,
                "diary_at": row.get("createdAt") if parse_time(row.get("createdAt")) else None,
                "first_observed_at": row.get("recordedAt") if parse_time(row.get("recordedAt")) else None,
                "promotion_status": None, "text": text,
            }
        elif row.get("event") in {"promoted", "promotion_status", "status"}:
            status = safe_text(row.get("status"), 40)
            if status:
                statuses[dream_id] = status
    for dream_id, row in events.items():
        row["promotion_status"] = statuses.get(dream_id)
    ordered = sorted(events.values(), key=lambda row: parse_time(row.get("diary_at")) or dt.datetime.min.replace(tzinfo=dt.timezone.utc), reverse=True)
    return ordered, "partial" if valid else "unavailable", stamp() if valid else None


def _usage(jobs: list[dict[str, Any]], now: dt.datetime) -> dict[str, Any]:
    windows: dict[str, Any] = {}
    for key, days in (("24h", 1), ("7d", 7), ("30d", 30)):
        lower = now - dt.timedelta(days=days)
        eligible = []
        for row in jobs:
            when = parse_time(row.get("startedAt"))
            if when and lower <= when < now:
                eligible.append(row)
        field_names = ("inputTokens", "cachedTokens", "outputTokens", "reasoningTokens", "totalTokens", "modelCalls")
        sums: dict[str, int | float | None] = {}
        coverage: dict[str, int] = {}
        for field in field_names:
            values = [number(row.get(field)) for row in eligible]
            values = [value for value in values if value is not None]
            coverage[field] = len(values)
            sums[field] = sum(values) if values else None
        valid_pairs = [(number(row.get("inputTokens")), number(row.get("cachedTokens"))) for row in eligible]
        valid_pairs = [(i, c) for i, c in valid_pairs if i is not None and c is not None and c <= i]
        sum_input = sum(i for i, _ in valid_pairs)
        sum_cached = sum(c for _, c in valid_pairs)
        sums["uncachedInputTokens"] = sum_input - sum_cached if valid_pairs else None
        sums["cacheReusePct"] = (100 * sum_cached / sum_input) if valid_pairs and sum_input > 0 else None
        coverage["cacheReusePairs"] = len(valid_pairs)
        sums["providerCost"] = None
        coverage["providerCost"] = 0
        windows[key] = {
            "tasks": len(eligible), "known_total_tasks": coverage["totalTokens"],
            "total_tokens": sums["totalTokens"], "input": sum_input if valid_pairs else sums["inputTokens"],
            "input_reported": sums["inputTokens"],
            "cached_input": sum_cached if valid_pairs else None, "uncached_input": sums["uncachedInputTokens"],
            "output": sums["outputTokens"], "reasoning": sums["reasoningTokens"],
            "cache_reuse_pct": sums["cacheReusePct"],
            "recorded_model_calls": sums["modelCalls"], "cost": None,
            "coverage": {"eligible_tasks": len(eligible), "fields": coverage, "input_cache_pairs": len(valid_pairs)},
            "quality": "partial" if len(eligible) else "unavailable",
            "total_basis": "normalized source total; provider or source-contract fallback",
        }
    return {"windows": windows, "semantics": {
        "cached_input_is_subset_of_input": True,
        "cache_reuse_formula": "100 * SUM(cached_input) / SUM(input) over valid pairs",
        "recorded_model_calls_basis": "Reported source rows only; lower bound, not scheduler runs",
        "cost_basis": "Provider-reported amount and currency unavailable in verified projection",
        "context": {"quality": "unavailable", "used": None, "limit": None, "detail": "No verified per-session used/limit identity semantics."},
    }}


def build_projection(state: dict[str, Any], dream_ledger: Path, checked_at: str | None = None) -> dict[str, Any]:
    now = parse_time(checked_at) or utc_now()
    generated_at = stamp(now)
    dashboard = state.get("dashboard") if isinstance(state.get("dashboard"), dict) else {}
    state_generated = state.get("generatedAt") if isinstance(state.get("generatedAt"), str) else None
    observed = generated_at if state_generated else None
    agents_in = state.get("agents") if isinstance(state.get("agents"), list) else dashboard.get("agents", [])
    dashboards_agents = {str(row.get("id")): row for row in dashboard.get("agents", []) if isinstance(row, dict) and isinstance(row.get("id"), str)}
    agents = []
    known_agents: set[str] = set()
    for raw in agents_in[:80]:
        if not isinstance(raw, dict):
            continue
        ident = safe_id(raw.get("id"))
        if not ident:
            continue
        known_agents.add(ident)
        activity = dashboards_agents.get(ident, raw)
        agents.append({
            "id": ident, "name": safe_text(raw.get("name"), 100) or ident,
            "status": "configured" if raw.get("workspace") else "unknown",
            "health_basis": "configuration/workspace presence; worker liveness not probed",
            "configured_model": safe_text(raw.get("model") or raw.get("configuredModel"), 120),
            "observed_model": None, "active_session_count": None,
            "current_task": None, "last_task": safe_text(activity.get("lastTask"), 180),
            "last_activity_at": activity.get("lastTaskTime") if parse_time(activity.get("lastTaskTime")) else None,
            "usage_7d": None,
            "context": {"quality": "unavailable", "used": None, "limit": None},
            "source": "persisted Wiki agent/config projection",
        })
    jobs_in = dashboard.get("jobs") if isinstance(dashboard.get("jobs"), list) else []
    jobs_in = [row for row in jobs_in if isinstance(row, dict)]
    jobs_in.sort(key=lambda row: parse_time(row.get("startedAt")) or dt.datetime.min.replace(tzinfo=dt.timezone.utc), reverse=True)
    recent_jobs = []
    for row in jobs_in[:MAX_RECENT_JOBS]:
        status = str(row.get("status") or "unknown").lower()
        if status not in {"running", "passed", "failed", "unknown", "queued", "interrupted", "needs_review"}:
            status = "unknown"
        recent_jobs.append({
            "id": safe_id(row.get("jobId") or row.get("taskId")), "domain": "agent",
            "status": status, "title": safe_text(row.get("taskTitle") or row.get("title") or row.get("taskSummary"), 180) or "Structured task",
            "agent_id": safe_id(row.get("agent")), "model": safe_text(row.get("model"), 100),
            "started_at": row.get("startedAt") if parse_time(row.get("startedAt")) else None,
            "finished_at": row.get("finishedAt") if parse_time(row.get("finishedAt")) else None,
            "runtime_seconds": number(row.get("durationSeconds")),
            "usage": {"input": number(row.get("inputTokens")), "cached_input": number(row.get("cachedTokens")), "output": number(row.get("outputTokens")), "reasoning": number(row.get("reasoningTokens")), "total": number(row.get("totalTokens")), "model_calls": number(row.get("modelCalls")), "cost": None},
            "source": safe_text(row.get("source"), 80) or "structured telemetry", "quality": row.get("usageQuality") if row.get("usageQuality") in {"reliable", "partial", "unavailable"} else "partial",
        })
        if status == "running":
            aid = safe_id(row.get("agent"))
            for agent in agents:
                if agent["id"] == aid and agent["current_task"] is None:
                    agent["current_task"] = recent_jobs[-1]["title"]
    recent_jobs.sort(key=lambda row: parse_time(row.get("started_at")) or dt.datetime.min.replace(tzinfo=dt.timezone.utc), reverse=True)
    recent_jobs = recent_jobs[:MAX_RECENT_JOBS]
    work = {"recent_jobs": recent_jobs, "recent_jobs_cap": MAX_RECENT_JOBS,
            "active_agent_jobs": sum(1 for row in recent_jobs if row["status"] == "running"),
            "recent_jobs_quality": "partial" if jobs_in else "unavailable"}
    usage = _usage(jobs_in, now)
    for agent in agents:
        agent_jobs = [row for row in jobs_in if str(row.get("agent") or "").casefold() == agent["id"].casefold()]
        agent_usage = _usage(agent_jobs, now)["windows"]["7d"]
        agent["usage_7d"] = {"total_tokens": agent_usage["total_tokens"], "tasks": agent_usage["tasks"],
                             "known_total_tasks": agent_usage["known_total_tasks"], "quality": agent_usage["quality"]}
    issue_state = state.get("issues") if isinstance(state.get("issues"), dict) else None
    issue_valid = issue_state is not None and issue_state.get("schemaVersion") == 1 and isinstance(issue_state.get("issues"), list)
    issue_rows = issue_state.get("issues", []) if issue_valid else []
    statuses = {"open": 0, "investigating": 0, "resolved": 0, "closed": 0}
    active_issues = []
    for row in issue_rows:
        if not isinstance(row, dict):
            continue
        status = str(row.get("status") or "").lower()
        if status in statuses:
            statuses[status] += 1
        if status in {"open", "investigating"}:
            active_issues.append({"id": safe_id(row.get("id")), "title": safe_text(row.get("title"), 180) or "Issue title unavailable",
                "priority": safe_text(row.get("priority") or row.get("severity"), 30), "status": status,
                "source": safe_text(row.get("source"), 80), "component": safe_text(row.get("component"), 80),
                "first_seen": row.get("firstSeen") if parse_time(row.get("firstSeen")) else None,
                "last_seen": row.get("lastSeen") if parse_time(row.get("lastSeen")) else None,
                "occurrences": number(row.get("occurrences")), "resolution_evidence": None})
    active_issues.sort(key=lambda row: (row.get("priority") or "", row.get("last_seen") or ""), reverse=True)
    issues = {"quality": "reliable" if issue_valid else "unavailable", "source": source("ok" if issue_valid else "unavailable", issue_state.get("lastScanAt") if issue_valid else None, "Lab Issues V1", "reliable" if issue_valid else "unavailable"),
              "counts": statuses if issue_valid else None, "active": active_issues[:MAX_ACTIVE_ISSUES] if issue_valid else [], "active_cap": MAX_ACTIVE_ISSUES}
    system_in = dashboard.get("system") if isinstance(dashboard.get("system"), dict) else {}
    system_health = state.get("systemHealth") if isinstance(state.get("systemHealth"), dict) else {}
    health_at = system_health.get("generatedAt") if isinstance(system_health.get("generatedAt"), str) else None
    health_age = (now - parse_time(health_at)).total_seconds() if parse_time(health_at) else None
    monitor_status = str(system_health.get("status") or "UNKNOWN").upper()
    health_fresh = health_age is not None and 0 <= health_age <= 1800
    services = []
    for row in dashboard.get("services", [])[:40] if isinstance(dashboard.get("services"), list) else []:
        if not isinstance(row, dict):
            continue
        if str(row.get("id") or "").casefold() == "code1" or "code1" in str(row.get("name") or "").casefold():
            continue
        services.append({"id": safe_id(row.get("id")), "name": safe_text(row.get("name"), 100),
                         "status": safe_text(row.get("status"), 40) or "unknown",
                         "evidence_basis": "tracked Wiki service projection; not exhaustive process supervision"})
    system = {
        "health": {"status": monitor_status.lower() if health_fresh else "unknown", "summary": "Deterministic System Health monitor snapshot" if health_fresh else "System Health evidence is missing or stale", "observed_at": health_at, "quality": "reliable" if health_fresh else "stale" if health_at else "unavailable"},
        "services": services,
        "ram": {"used_percent": number(system_in.get("ramUsedPercent")), "available_bytes": number(system_in.get("ramAvailableBytes")), "total_bytes": number(system_in.get("ramTotalBytes"))},
        "disk": {"used_percent": number(system_in.get("diskUsedPercent")), "free_bytes": number(system_in.get("diskFreeBytes")), "total_bytes": number(system_in.get("diskTotalBytes"))},
        "swap": {"used_bytes": number(system_in.get("swapUsedBytes")), "total_bytes": number(system_in.get("swapTotalBytes")), "observed_at": observed, "quality": "reliable" if system_in.get("swapTotalBytes") is not None else "unavailable"},
        "uptime_seconds": number(system_in.get("uptimeSeconds")), "version": safe_text((state.get("source") or {}).get("version"), 100),
        "backups": {"status": "owner_managed", "freshness": "unverified"},
        "source": source("ok" if observed else "unavailable", observed, "persisted Wiki/system projection", "partial"),
    }
    dreams_rows, dreams_status, dreams_observed = read_dreams(dream_ledger, known_agents)
    dreams = {"quality": dreams_status, "source": source(dreams_status, dreams_observed, "bounded dream-history ledger", dreams_status),
              "known_agents": sorted(known_agents), "latest": dreams_rows[:MAX_DREAMS], "cap": MAX_DREAMS,
              "metadata": {"model": None, "tokens": None, "cost": None, "influences": None, "quality": "unavailable"}}
    for agent_id in known_agents:
        dreams.setdefault("by_agent", {})[agent_id] = [row for row in dreams_rows if row["agent_id"] == agent_id][:MAX_DREAMS_PER_AGENT]
    # Source freshness is explicit and does not imply that a stale monitor is healthy.
    sources = {
        "wiki_state": source("ok" if observed else "unavailable", observed, "wiki-state.json", "partial"),
        "system_health": source("ok" if health_fresh else "stale" if health_at else "unavailable", health_at, "Lab System Health snapshot", "reliable" if health_fresh else "stale" if health_at else "unavailable"),
        "issues": issues["source"], "usage": source("partial" if jobs_in else "unavailable", observed, "normalized Wiki task telemetry", "partial" if jobs_in else "unavailable"),
        "dreams": dreams["source"],
    }
    attention = []
    for row in active_issues[:4]:
        attention.append({"id": row["id"], "kind": "issue", "title": row["title"], "priority": row["priority"], "updated_at": row["last_seen"]})
    for row in recent_jobs:
        if row["status"] == "failed" and len(attention) < 8:
            attention.append({"id": row["id"], "kind": "job", "title": "Failed job: " + row["title"], "priority": "high", "updated_at": row["finished_at"] or row["started_at"]})
    for row in services:
        if row["status"].lower() not in {"healthy", "running", "active", "ok"} and len(attention) < 8:
            attention.append({"id": row["id"], "kind": "service", "title": f"{row['name']} is {row['status']}", "priority": "unknown", "updated_at": observed})
    status_map = {"HEALTHY": "healthy", "WARNING": "warning", "CRITICAL": "critical"}
    overview_status = status_map.get(monitor_status, "unknown") if health_fresh and issue_valid and observed else "unknown"
    if overview_status == "healthy" and attention:
        overview_status = "warning"
    overview = {"health": {"status": overview_status, "summary": "Lab health from deterministic System Health evidence" if health_fresh else "Lab health is unknown because required evidence is stale or unavailable", "observed_at": health_at, "source": "system_health", "quality": "reliable" if health_fresh else "stale" if health_at else "unavailable"},
        "attention": attention[:8], "work": {"active_jobs": work["active_agent_jobs"], "active_agents": len({row.get("agent_id") for row in recent_jobs if row["status"] == "running" and row.get("agent_id")}), "latest_completed": next((row for row in recent_jobs if row["status"] in {"passed", "failed"}), None)},
        "efficiency": {"usage_7d_total": usage["windows"]["7d"]["total_tokens"], "usage_7d_coverage_pct": (100 * usage["windows"]["7d"]["known_total_tasks"] / usage["windows"]["7d"]["tasks"]) if usage["windows"]["7d"]["tasks"] else None, "cache_reuse_pct": usage["windows"]["7d"]["cache_reuse_pct"], "basis": "normalized structured telemetry; partial source coverage"},
        "recent_changes": [{"at": row.get("at"), "component": safe_text(row.get("component"), 80), "summary": safe_text(row.get("summary"), 160)} for row in (dashboard.get("changes", [])[:MAX_CHANGES] if isinstance(dashboard.get("changes"), list) else []) if isinstance(row, dict)], "sources": sources}
    return {"schema_version": SCHEMA_VERSION, "generated_at": generated_at, "sources": sources,
        "overview": overview, "agents": {"quality": "partial", "source": source("partial", observed, "persisted Wiki agent/config projection", "partial"), "items": agents},
        "work": {"quality": work["recent_jobs_quality"], "source": source("partial" if jobs_in else "unavailable", observed, "persisted normalized task telemetry", work["recent_jobs_quality"]), **work},
        "usage": {"quality": "partial" if jobs_in else "unavailable", "source": sources["usage"], **usage}, "issues": issues, "system": system, "dreams": dreams}


def domain_payload(snapshot: dict[str, Any], domain: str, agent_id: str | None = None, limit: int = 40, offset: int = 0) -> dict[str, Any] | None:
    if domain == "dreams" and agent_id is not None:
        known = snapshot.get("dreams", {}).get("known_agents", [])
        if agent_id not in known:
            return None
        rows = snapshot.get("dreams", {}).get("by_agent", {}).get(agent_id, [])
        return {"schema_version": SCHEMA_VERSION, "generated_at": snapshot.get("generated_at"), "agent_id": agent_id,
                "items": rows[offset:offset + limit], "total_retained": len(rows), "limit": limit, "offset": offset,
                "source": snapshot.get("dreams", {}).get("source"), "metadata": snapshot.get("dreams", {}).get("metadata")}
    if domain not in {"overview", "agents", "work", "usage", "issues", "system", "dreams"}:
        return None
    payload = snapshot.get(domain)
    if not isinstance(payload, dict):
        return None
    result = {"schema_version": SCHEMA_VERSION, "generated_at": snapshot.get("generated_at"), **payload}
    if domain == "dreams":
        rows = payload.get("latest", [])
        result["latest"] = rows[offset:offset + limit]
        result["limit"] = limit
        result["offset"] = offset
    return result
