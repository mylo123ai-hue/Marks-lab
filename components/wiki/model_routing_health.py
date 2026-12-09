"""Deterministic, read-only Model Routing Health projection for the Wiki."""
from __future__ import annotations

import datetime as dt
import math
import re
from typing import Any


MIN_PERCENTILE_SAMPLES = 10
GOOD_SAMPLE_COUNT = 30
MIN_ANOMALY_BASELINE_SAMPLES = 30
RECOMMENDATION_THRESHOLDS = {
    "materialTokenChangePct": 20,
    "cacheReuseDropPp": 10,
    "halMinimumRequests": 20,
    "halMinimumSharePct": 20,
    "confidenceLowMin": 10,
    "confidenceMediumMin": 20,
    "confidenceHighMin": 50,
}
SAFE_TASK_ID = re.compile(r"^(?:TASK-[A-Za-z0-9_-]{8,}|[0-9]{8}T[0-9]{6}Z-[a-f0-9]{8})$")
ROUTE_RESULTS = {"specialist", "main", "main_fallback", "explicit_specialist", "unmatched", "unavailable"}


def _model(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("primary") or value.get("model")
    return value.strip() if isinstance(value, str) and value.strip() and value.lower() != "unknown" else None


def _model_list(value: Any) -> list[str]:
    """Normalize model identifiers without losing the configured order."""
    values = value if isinstance(value, list) else [value]
    result = []
    for item in values:
        model = _model(item)
        if model:
            result.append(model)
    return result


def ordered_chains_equal(left: Any, right: Any) -> bool:
    """Compare complete model chains by value and position."""
    return _model_list(left) == _model_list(right)


def _effective_chain(agent_model: Any, default_model: Any) -> tuple[list[str], bool]:
    """Return the effective chain and whether its fallback list is agent-pinned."""
    defaults = default_model if isinstance(default_model, dict) else {}
    configured = agent_model if isinstance(agent_model, dict) else {}
    primary = _model(agent_model) or _model(default_model)
    if isinstance(agent_model, dict) and "fallbacks" in agent_model:
        fallback_value = agent_model.get("fallbacks")
        fallback_pinned = True
    else:
        fallback_value = defaults.get("fallbacks")
        fallback_pinned = False
    chain = ([primary] if primary else []) + _model_list(fallback_value)
    return chain, fallback_pinned


def _agent_entries(config: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    entries = (config.get("agents") or {}).get("entries", {})
    if isinstance(entries, dict):
        return [(str(key), value) for key, value in entries.items() if isinstance(value, dict) and str(key).lower() not in {"dev3", "dev4"}]
    if isinstance(entries, list):
        return [(str(item.get("id")), item) for item in entries if isinstance(item, dict) and item.get("id") and str(item["id"]).lower() not in {"dev3", "dev4"}]
    return []


def _chains_from_registry(registry: Any) -> tuple[dict[str, list[str]], set[str]]:
    """Collect complete ordered model chains from known-shaped registry records."""
    chains: dict[str, list[str]] = {}
    specialists: set[str] = set()
    if not isinstance(registry, (dict, list)):
        return chains, specialists

    def add(ident: str, record: dict[str, Any]) -> None:
        specialists.add(ident)
        primary = _model(record.get("primaryModel") or record.get("model") or record.get("primary"))
        if not primary:
            return
        fallback_value = record.get("fallbacks") if "fallbacks" in record else record.get("fallback", [])
        chains[ident] = [primary, *_model_list(fallback_value)]

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key in ("specialistId", "agentId", "agent_id", "agent"):
                ident = value.get(key)
                if isinstance(ident, str) and ident.strip():
                    add(ident.strip(), value)
            # Registries often key specialist policy by agent ID.
            for key, child in value.items():
                if key in {"specialists", "agents", "routing"} and isinstance(child, dict):
                    for ident, record in child.items():
                        if isinstance(record, dict):
                            add(str(ident), record)
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
    walk(registry)
    return chains, specialists


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    # Nearest-rank percentile; stable for the same input and easy to explain.
    return ordered[max(0, math.ceil(pct * len(ordered)) - 1)]


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2


def _nonnegative_number(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
        return float(value)
    return None


def _configured_context_cap(config: dict[str, Any], primary: str | None) -> float | None:
    """Return an explicitly authored provider/model context cap, when present."""
    if not primary or "/" not in primary:
        return None
    provider, model_id = primary.split("/", 1)
    providers = ((config.get("models") or {}).get("providers") or {})
    provider_cfg = providers.get(provider) if isinstance(providers, dict) else None
    models = provider_cfg.get("models") if isinstance(provider_cfg, dict) else None
    if not isinstance(models, list):
        return None
    for row in models:
        if isinstance(row, dict) and row.get("id") == model_id:
            return _nonnegative_number(row.get("contextTokens"))
    return None


def _row_latency(row: dict[str, Any]) -> float | None:
    latency = _nonnegative_number(row.get("latencyMs"))
    if latency is not None:
        return latency
    duration = _nonnegative_number(row.get("durationSeconds"))
    return duration * 1000 if duration is not None else None


def _cache_rate(rows: list[dict[str, Any]]) -> tuple[float | None, int]:
    pairs = [(input_value, cached_value) for row in rows
             if (input_value := _nonnegative_number(row.get("inputTokens"))) is not None
             and (cached_value := _nonnegative_number(row.get("cachedTokens"))) is not None]
    input_total = sum(item[0] for item in pairs)
    cached_total = sum(item[1] for item in pairs)
    denominator = input_total + cached_total
    return (cached_total / denominator if denominator else None, len(pairs))


def _confidence(sample_count: int) -> str:
    if sample_count < MIN_PERCENTILE_SAMPLES:
        return "INSUFFICIENT DATA"
    if sample_count < GOOD_SAMPLE_COUNT:
        return "LIMITED"
    return "GOOD"


def _trend_label(change_pct: float | None) -> str:
    if change_pct is None:
        return "INSUFFICIENT DATA"
    if abs(change_pct) <= 5:
        return "Stable"
    return "Increased" if change_pct > 0 else "Decreased"


def _change_pct(current: float | None, previous: float | None, minimum_samples_met: bool) -> float | None:
    if not minimum_samples_met or current is None or previous is None or previous == 0:
        return None
    return (current - previous) / previous * 100


def validate_routing_event(record: Any) -> dict[str, Any] | None:
    """Validate and project metadata-only routing decisions; discard all extra fields."""
    if not isinstance(record, dict) or record.get("event") != "routing_decision":
        return None
    if record.get("schema_version") != 1:
        return None
    task_id = record.get("task_id") if "task_id" in record else record.get("taskId")
    requester = record.get("requester")
    selected_agent = record.get("selected_agent") or record.get("selectedAgent")
    result = record.get("route_result") or record.get("routeResult")
    stamp = record.get("timestamp")
    matched_id = record.get("matched_rule_id") or record.get("matchedRuleId")
    priority = record.get("matched_priority") if "matched_priority" in record else record.get("matchedPriority")
    handoffs = record.get("handoff_count") if "handoff_count" in record else record.get("handoffCount")
    correlation = record.get("correlation_status") or record.get("correlationStatus")
    if task_id is None:
        if correlation != "PARTIAL":
            return None
    elif not isinstance(task_id, str) or not SAFE_TASK_ID.fullmatch(task_id) or correlation not in (None, "EXACT"):
        return None
    if not isinstance(requester, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", requester):
        return None
    if not isinstance(selected_agent, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", selected_agent):
        return None
    if result not in ROUTE_RESULTS or _timestamp(stamp) is None:
        return None
    if matched_id is not None and (not isinstance(matched_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", matched_id)):
        return None
    if priority is not None and (not isinstance(priority, int) or isinstance(priority, bool)):
        return None
    if not isinstance(handoffs, int) or isinstance(handoffs, bool) or not 0 <= handoffs <= 8:
        return None
    return {"event": "routing_decision", "schemaVersion": 1, "taskId": task_id, "correlationStatus": "EXACT" if task_id else "PARTIAL", "timestamp": stamp,
            "requester": requester, "matchedRuleId": matched_id, "matchedPriority": priority,
            "selectedAgent": selected_agent, "routeResult": result, "handoffCount": handoffs}


def _evidence_confidence(samples: int, coverage: float | None = 100) -> str:
    if samples < 10:
        return "INSUFFICIENT"
    state = "LOW" if samples < 20 else "MEDIUM" if samples < 50 else "HIGH"
    if coverage is not None and coverage < 80:
        return "LOW" if state in {"MEDIUM", "HIGH"} else state
    if coverage is not None and coverage < 95 and state == "HIGH":
        return "MEDIUM"
    return state


def _route_efficiency(events: list[dict[str, Any]], usage_by_task: dict[str, dict[str, Any]], clock: dt.datetime) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    current_start, previous_start, prior_start = (clock - dt.timedelta(days=7), clock - dt.timedelta(days=14), clock - dt.timedelta(days=21))
    joined = []
    for event in events:
        usage = usage_by_task.get(event["taskId"]) if event.get("taskId") else None
        if usage:
            joined.append({"event": event, "usage": usage})
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in joined:
        event = item["event"]
        group = f"rule:{event['matchedRuleId']}" if event.get("matchedRuleId") else f"class:{event['routeResult']}"
        groups.setdefault(group, []).append(item)
    result = []
    for group, observations in sorted(groups.items()):
        def window(start: dt.datetime, end: dt.datetime) -> list[dict[str, Any]]:
            return [x for x in observations if (stamp := _timestamp(x["usage"].get("startedAt"))) is not None and start <= stamp < end]
        cur, prev = window(current_start, clock), window(previous_start, current_start)
        prior = window(prior_start, previous_start)
        def metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
            usages = [x["usage"] for x in rows]
            totals = [v for row in usages if (v := _nonnegative_number(row.get("totalTokens"))) is not None]
            inputs = [v for row in usages if (v := _nonnegative_number(row.get("inputTokens"))) is not None]
            outputs = [v for row in usages if (v := _nonnegative_number(row.get("outputTokens"))) is not None]
            latency = [v for row in usages if (v := _row_latency(row)) is not None]
            cache, cache_n = _cache_rate(usages)
            return {"taskCount": len(rows), "medianTotalTokens": _median(totals), "p75": _percentile(totals, .75) if len(totals) >= 10 else None,
                    "p90": _percentile(totals, .90) if len(totals) >= 10 else None, "p95": _percentile(totals, .95) if len(totals) >= 10 else None,
                    "medianInput": _median(inputs), "medianOutput": _median(outputs), "cacheReuseRate": cache, "cacheSamples": cache_n,
                    "medianLatencyMs": _median(latency), "selectedAgents": _counts([x["event"]["selectedAgent"] for x in rows]),
                    "models": _counts([x["usage"].get("model") for x in rows if x["usage"].get("model")])}
        current, previous, older = metrics(cur), metrics(prev), metrics(prior)
        delta = _change_pct(current["medianTotalTokens"], previous["medianTotalTokens"], current["taskCount"] >= 10 and previous["taskCount"] >= 10)
        result.append({"route": group, "matchedRuleId": observations[0]["event"].get("matchedRuleId"), "routeClass": observations[0]["event"]["routeResult"],
                       "current": current, "previous": previous, "prior": older, "medianTotalPctChange": delta,
                       "confidence": _evidence_confidence(current["taskCount"], 100), "comparisonClass": None})
    total_events = len(events)
    with_id = sum(bool(row.get("taskId")) for row in events)
    matched = len(joined)
    usage_match_count = len({item["usage"].get("jobId") or item["usage"].get("taskId") for item in joined})
    join = {"status": "AVAILABLE" if matched else "PARTIAL" if with_id else "UNAVAILABLE", "routingRecords": total_events,
            "routingRecordsWithTaskId": with_id, "routingRecordsWithMatchingUsage": matched, "usageRecordsWithMatchingRouting": usage_match_count,
            "coveragePct": matched / with_id * 100 if with_id else None, "ambiguousTaskIds": 0,
            "observations": [{"taskId": x["event"]["taskId"], "timestamp": x["event"]["timestamp"], "requester": x["event"]["requester"],
                              "matchedRuleId": x["event"]["matchedRuleId"], "selectedAgent": x["event"]["selectedAgent"], "routeResult": x["event"]["routeResult"],
                              "actualAgent": x["usage"].get("agent"), "model": x["usage"].get("model"), "provider": x["usage"].get("provider"),
                              "totalTokens": x["usage"].get("totalTokens"), "inputTokens": x["usage"].get("inputTokens"), "cacheReadTokens": x["usage"].get("cachedTokens"),
                              "outputTokens": x["usage"].get("outputTokens"), "latencyMs": _row_latency(x["usage"])} for x in joined[:5000]]}
    join_coverage = matched / with_id * 100 if with_id else None
    for route in result:
        route["confidence"] = _evidence_confidence(route["current"]["taskCount"], join_coverage)
    return result, join


def _counts(values: list[Any]) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    for value in values:
        if isinstance(value, str):
            counts[value] = counts.get(value, 0) + 1
    return [{"value": key, "count": counts[key]} for key in sorted(counts)]


def _timestamp(value: Any) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=dt.timezone.utc) if parsed.tzinfo is None else parsed.astimezone(dt.timezone.utc)
    except ValueError:
        return None


def build_model_routing_health(
    config: Any,
    registry: Any,
    lab: Any,
    router: Any,
    jobs: list[dict[str, Any]] | None,
    telemetry_sources: list[str] | None = None,
    generated_at: str | None = None,
    now: dt.datetime | None = None,
    routing_events: list[dict[str, Any]] | None = None,
    context_sessions: list[dict[str, Any]] | None = None,
    optimization_baseline: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a safe snapshot. Inputs are already fixed-source, local projections."""
    config_available = isinstance(config, dict)
    config = config if config_available else {}
    registry_ok = isinstance(registry, (dict, list))
    lab = lab if isinstance(lab, dict) else {}
    router = router if isinstance(router, dict) else {}
    jobs = [row for row in (jobs or []) if isinstance(row, dict)]
    context_sessions = [row for row in (context_sessions or []) if isinstance(row, dict)]
    optimization_baseline = optimization_baseline if isinstance(optimization_baseline, dict) else {}
    sources = telemetry_sources or []
    clock = now or dt.datetime.now(dt.timezone.utc)
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=dt.timezone.utc)
    defaults = ((config.get("agents") or {}).get("defaults") or {})
    default_config = defaults.get("model") or {}
    default_chain, _ = _effective_chain(None, default_config)
    primary = default_chain[0] if default_chain else None
    fallback_models = default_chain[1:]
    fallback = fallback_models[0] if fallback_models else None

    entries = _agent_entries(config)
    assignments = []
    live_by_id: dict[str, str | None] = {}
    display_names = {"main": "HAL", "email-agent": "Google", "security-agent": "Security",
                     "research-analysis-agent": "Eyes1", "ai-lab-agent": "Lab",
                     "google": "Google", "security": "Security", "eyes1": "Eyes1", "lab": "Lab"}
    for ident, entry in entries:
        configured = entry.get("model")
        model_chain, fallback_pinned = _effective_chain(configured, default_config)
        agent_primary = model_chain[0] if model_chain else None
        agent_fallbacks = model_chain[1:]
        agent_fallback = agent_fallbacks[0] if agent_fallbacks else None
        live_by_id[ident] = agent_primary
        assignments.append({
            "agentId": ident,
            "displayName": display_names.get(ident.lower(), entry.get("name") if isinstance(entry.get("name"), str) else ident),
            "primaryModel": agent_primary,
            "fallbackModels": agent_fallbacks,
            "fallbackModel": agent_fallback,
            "modelChain": model_chain,
            "fallbackSource": "agent-explicit" if fallback_pinned else "inherited-default",
            "status": "VALID" if model_chain else "UNKNOWN",
            "notes": None if model_chain else "No effective model is recorded in live config.",
        })

    policy_chains, specialist_ids = _chains_from_registry(registry)
    live_ids = set(live_by_id)
    context_sessions = [row for row in context_sessions if str(row.get("agentId", "")).lower() in {ident.lower() for ident in live_ids}]
    policy_mismatches = []
    registry_missing_agents = sorted(specialist_ids - live_ids)
    assignment_by_id = {row["agentId"]: row for row in assignments}
    for ident, policy_chain in sorted(policy_chains.items()):
        live_chain = assignment_by_id.get(ident, {}).get("modelChain")
        if live_chain is not None and not ordered_chains_equal(policy_chain, live_chain):
            policy_mismatches.append({"agentId": ident, "policyChain": policy_chain, "liveChain": live_chain, "kind": "ordered-model-chain"})
    policy_mismatches.extend({"agentId": ident, "policyModel": None, "liveModel": None, "kind": "missing-live-agent"} for ident in registry_missing_agents)

    lab_models = lab.get("models") if isinstance(lab.get("models"), list) else []
    lab_agents = lab.get("agents") if isinstance(lab.get("agents"), list) else []
    lab_by_agent: dict[str, str] = {}
    lab_mismatches = []
    lab_update_required: list[str] = []
    for row in lab_agents:
        if not isinstance(row, dict):
            continue
        ident = row.get("id") or row.get("agentId") or row.get("agent_id") or row.get("agent")
        model_value = row.get("model") or row.get("primaryModel")
        if isinstance(ident, str) and isinstance(model_value, str):
            lab_by_agent[ident] = model_value
            if ident in live_by_id and live_by_id[ident] and model_value != live_by_id[ident]:
                lab_mismatches.append({"agentId": ident, "labModel": model_value, "liveModel": live_by_id[ident], "kind": "agent-primary"})
        if row.get("lab_update_required") is True and isinstance(ident, str):
            lab_update_required.append(ident)
        # Prefer structured Lab chains; accept the legacy human-readable pin during migration.
        lab_chain = row.get("effective_model_chain") or row.get("model_chain")
        if isinstance(lab_chain, list) and isinstance(ident, str) and ident in live_ids:
            expected_chain = _model_list(lab_chain)
            live_chain = assignment_by_id.get(ident, {}).get("modelChain", [])
            if not ordered_chains_equal(expected_chain, live_chain):
                lab_mismatches.append({"agentId": ident, "labChain": expected_chain, "liveChain": live_chain, "kind": "model-chain"})
        pin = row.get("model_pin")
        if not isinstance(lab_chain, list) and isinstance(pin, str) and isinstance(ident, str) and ident in live_ids:
            expected_primary = re.search(r"\bprimary\s*=\s*([A-Za-z0-9._/-]+)", pin)
            expected_fallbacks = re.search(r"\bfallbacks\s*=\s*\[([^\]]*)\]", pin)
            if expected_primary and expected_fallbacks:
                expected_chain = [expected_primary.group(1), *_model_list(re.findall(r"[A-Za-z0-9._/-]+", expected_fallbacks.group(1)))]
                live_chain = assignment_by_id.get(ident, {}).get("modelChain", [])
                if not ordered_chains_equal(expected_chain, live_chain):
                    lab_mismatches.append({"agentId": ident, "labChain": expected_chain, "liveChain": live_chain, "kind": "model-pin-chain"})
    # Some older Lab V2 snapshots expose agent-specific models only in `models`.
    for row in lab_models:
        if not isinstance(row, dict):
            continue
        ident = row.get("agentId") or row.get("agent_id") or row.get("agent")
        model_value = row.get("model") or row.get("primaryModel")
        if isinstance(ident, str) and isinstance(model_value, str):
            lab_by_agent[ident] = model_value
            if ident in live_by_id and live_by_id[ident] and model_value != live_by_id[ident]:
                lab_mismatches.append({"agentId": ident, "labModel": model_value, "liveModel": live_by_id[ident], "kind": "catalogue-agent"})
    mismatched_agents = {item.get("agentId") for item in (*policy_mismatches, *lab_mismatches)}
    for row in assignments:
        if row["agentId"] in mismatched_agents:
            row["status"] = "MISMATCH"
    lab_stamp = _timestamp(lab.get("last_reconciled") or lab.get("lastReconciled") or lab.get("generatedAt"))
    lab_age_hours = max(0, (clock.astimezone(dt.timezone.utc) - lab_stamp).total_seconds() / 3600) if lab_stamp else None
    lab_stale = lab_age_hours is not None and lab_age_hours > 24

    router_stamp = next((_timestamp(router.get(key)) for key in ("last_successful_usage_check", "lastSuccessfulUsageCheck", "updatedAt", "generatedAt", "timestamp") if _timestamp(router.get(key))), None)
    router_age_days = max(0, (clock.astimezone(dt.timezone.utc) - router_stamp).total_seconds() / 86400) if router_stamp else None
    # Investigation found the router service and 30-minute timer inactive, with
    # no active state writer. Keep its data visible as historical context.
    router_status = "HISTORICAL" if router_stamp else "UNAVAILABLE"

    usable = [row for row in jobs if not row.get("historical")]
    v3_jobs = [row for row in usable if row.get("source") == "openclaw_v3_usage"]
    # V3 remains the canonical source for every efficiency/trend/anomaly metric.
    analysis_jobs = v3_jobs
    dimension_names = {"totalTokens": "total", "inputTokens": "input", "outputTokens": "output", "cachedTokens": "cache", "model": "model", "agent": "agent"}

    def coverage_for(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for field, name in dimension_names.items():
            if field in {"model", "agent"}:
                available = sum(isinstance(row.get(field), str) and bool(row.get(field)) for row in rows)
            else:
                available = sum(_nonnegative_number(row.get(field)) is not None for row in rows)
            result[name] = {"available": available, "total": len(rows), "pct": available / len(rows) * 100 if rows else None}
        return result

    coverage = coverage_for(usable)
    v3_coverage = coverage_for(v3_jobs)
    current_clock = clock.astimezone(dt.timezone.utc)
    current_start = current_clock - dt.timedelta(days=7)
    previous_start = current_clock - dt.timedelta(days=14)
    dated_current: list[tuple[dt.datetime, dict[str, Any]]] = []
    dated_previous: list[tuple[dt.datetime, dict[str, Any]]] = []
    for row in analysis_jobs:
        stamp = _timestamp(row.get("startedAt"))
        if stamp is None or stamp > current_clock:
            continue
        if stamp >= current_start:
            dated_current.append((stamp, row))
        elif stamp >= previous_start:
            dated_previous.append((stamp, row))
    totaled_current = [(stamp, row) for stamp, row in dated_current if _nonnegative_number(row.get("totalTokens")) is not None]
    totaled_previous = [(stamp, row) for stamp, row in dated_previous if _nonnegative_number(row.get("totalTokens")) is not None]
    by_model: dict[str, float] = {}
    by_agent: dict[str, float] = {}
    daily: dict[str, float] = {}
    for stamp, row in totaled_current:
        tokens = _nonnegative_number(row.get("totalTokens")) or 0
        model_name = row.get("model") if isinstance(row.get("model"), str) and row.get("model") else "Unavailable"
        by_model[model_name] = by_model.get(model_name, 0) + tokens
        agent_name = row.get("agent") if isinstance(row.get("agent"), str) and row.get("agent") else "Unavailable"
        by_agent[agent_name] = by_agent.get(agent_name, 0) + tokens
        day = stamp.date().isoformat()
        daily[day] = daily.get(day, 0) + tokens

    all_current_tokens = [value for _, row in totaled_current if (value := _nonnegative_number(row.get("totalTokens"))) is not None]
    current_cache_rate, current_cache_count = _cache_rate([row for _, row in dated_current])
    current_latencies = [value for _, row in dated_current if (value := _row_latency(row)) is not None]
    current_inputs = [_nonnegative_number(row.get("inputTokens")) for _, row in dated_current]
    current_inputs = [value for value in current_inputs if value is not None]
    cache_values = [_nonnegative_number(row.get("cachedTokens")) for _, row in dated_current]
    cache_values = [value for value in cache_values if value is not None]
    output_values = [_nonnegative_number(row.get("outputTokens")) for _, row in dated_current]
    output_values = [value for value in output_values if value is not None]

    assignments_by_id = {row["agentId"]: row for row in assignments}
    agent_efficiency: list[dict[str, Any]] = []
    efficiency_trends: list[dict[str, Any]] = []
    anomalies_by_agent: list[dict[str, Any]] = []
    anomaly_tasks: list[dict[str, Any]] = []
    eligible_current_anomaly_samples = 0
    total_anomaly_count = 0
    rate_anomaly_count = 0
    for ident in sorted(live_by_id):
        assignment = assignments_by_id.get(ident, {})
        current_rows = [row for _, row in dated_current if str(row.get("agent", "")).lower() == ident.lower()]
        previous_rows = [row for _, row in dated_previous if str(row.get("agent", "")).lower() == ident.lower()]
        current_totals = [value for row in current_rows if (value := _nonnegative_number(row.get("totalTokens"))) is not None]
        previous_totals = [value for row in previous_rows if (value := _nonnegative_number(row.get("totalTokens"))) is not None]
        current_cache, current_cache_samples = _cache_rate(current_rows)
        previous_cache, previous_cache_samples = _cache_rate(previous_rows)
        current_latency = [value for row in current_rows if (value := _row_latency(row)) is not None]
        previous_latency = [value for row in previous_rows if (value := _row_latency(row)) is not None]
        current_inputs_agent = [value for row in current_rows if (value := _nonnegative_number(row.get("inputTokens"))) is not None]
        current_outputs_agent = [value for row in current_rows if (value := _nonnegative_number(row.get("outputTokens"))) is not None]
        current_cached_agent = [value for row in current_rows if (value := _nonnegative_number(row.get("cachedTokens"))) is not None]
        sample_count = len(current_totals)
        quality_state = _confidence(sample_count)

        historical_p95 = _percentile(previous_totals, .95) if len(previous_totals) >= MIN_ANOMALY_BASELINE_SAMPLES else None
        current_anomalies = [row for row in current_rows
                             if historical_p95 is not None
                             and (total := _nonnegative_number(row.get("totalTokens"))) is not None
                             and total > historical_p95]
        anomaly_count = len(current_anomalies)
        if historical_p95 is not None:
            total_anomaly_count += anomaly_count
            if sample_count >= MIN_PERCENTILE_SAMPLES:
                eligible_current_anomaly_samples += sample_count
                rate_anomaly_count += anomaly_count
        visible_anomalies = []
        for row in sorted(current_anomalies, key=lambda item: (-(_nonnegative_number(item.get("totalTokens")) or 0), str(item.get("jobId") or "")))[:10]:
            task_id = row.get("jobId") or row.get("taskId")
            if not isinstance(task_id, str) or not SAFE_TASK_ID.fullmatch(task_id):
                continue
            projected = {"agentId": ident, "displayName": assignment.get("displayName", ident), "taskId": task_id,
                         "total": _nonnegative_number(row.get("totalTokens")), "thresholdP95": historical_p95,
                         "startedAt": row.get("startedAt") if _timestamp(row.get("startedAt")) else None}
            visible_anomalies.append(projected)
            anomaly_tasks.append(projected)
        anomalies_by_agent.append({"agentId": ident, "displayName": assignment.get("displayName", ident),
                                   "baselineSamples": len(previous_totals), "baselineStatus": "READY" if historical_p95 is not None else "INSUFFICIENT DATA",
                                   "thresholdP95": historical_p95, "anomalyCount": anomaly_count if historical_p95 is not None else None,
                                   "anomalyRate": anomaly_count / sample_count if historical_p95 is not None and sample_count >= MIN_PERCENTILE_SAMPLES else None,
                                   "highestTotal": max(current_totals) if current_totals else None, "tasks": visible_anomalies})

        task_count = len(current_rows)
        def field_coverage(values: list[Any]) -> float | None:
            return len(values) / task_count * 100 if task_count else None
        agent_cache_rate, agent_cache_samples = _cache_rate(current_rows)
        agent_efficiency.append({
            "agentId": ident, "displayName": assignment.get("displayName", ident), "taskCount": task_count,
            "sampleCount": sample_count, "totalReported": sum(current_totals) if current_totals else None,
            "medianTotal": _median(current_totals),
            "p75": _percentile(current_totals, .75) if sample_count >= MIN_PERCENTILE_SAMPLES else None,
            "p90": _percentile(current_totals, .90) if sample_count >= MIN_PERCENTILE_SAMPLES else None,
            "p95": _percentile(current_totals, .95) if sample_count >= MIN_PERCENTILE_SAMPLES else None,
            "medianInput": _median(current_inputs_agent), "medianOutput": _median(current_outputs_agent),
            "medianCached": _median(current_cached_agent), "cacheReuseRate": agent_cache_rate,
            "cacheSampleCount": agent_cache_samples, "medianLatencyMs": _median(current_latency),
            "telemetryCoveragePct": field_coverage(current_totals),
            "fieldCoverage": {"input": field_coverage(current_inputs_agent), "output": field_coverage(current_outputs_agent),
                              "cached": field_coverage(current_cached_agent), "latency": field_coverage(current_latency)},
            "dataQuality": quality_state, "telemetryStatus": "AVAILABLE" if task_count else "UNAVAILABLE",
        })

        enough_totals = len(current_totals) >= MIN_PERCENTILE_SAMPLES and len(previous_totals) >= MIN_PERCENTILE_SAMPLES
        median_change = _change_pct(_median(current_totals), _median(previous_totals), enough_totals)
        enough_cache = current_cache_samples >= MIN_PERCENTILE_SAMPLES and previous_cache_samples >= MIN_PERCENTILE_SAMPLES
        cache_change_pp = (current_cache - previous_cache) * 100 if enough_cache and current_cache is not None and previous_cache is not None else None
        enough_latency = len(current_latency) >= MIN_PERCENTILE_SAMPLES and len(previous_latency) >= MIN_PERCENTILE_SAMPLES
        latency_change = _change_pct(_median(current_latency), _median(previous_latency), enough_latency)
        volume_change = ((task_count - len(previous_rows)) / len(previous_rows) * 100) if previous_rows else None
        efficiency_trends.append({"agentId": ident, "displayName": assignment.get("displayName", ident),
                                  "currentTasks": task_count, "previousTasks": len(previous_rows),
                                  "medianTotalPctChange": median_change, "medianTotalTrend": _trend_label(median_change),
                                  "cacheReuseChangePp": cache_change_pp, "cacheReuseTrend": _trend_label(cache_change_pp),
                                  "medianLatencyPctChange": latency_change, "medianLatencyTrend": _trend_label(latency_change),
                                  "taskCountPctChange": volume_change, "taskCountTrend": _trend_label(volume_change)})

    configured_context_cap = _configured_context_cap(config, primary)
    context_by_agent: list[dict[str, Any]] = []
    all_context_pairs: list[tuple[float, float]] = []
    native_codex_sessions = 0
    for ident in sorted(live_by_id):
        session_rows = [row for row in context_sessions if str(row.get("agentId", "")).lower() == ident.lower()]
        pairs: list[tuple[float, float]] = []
        for row in session_rows:
            input_value = _nonnegative_number(row.get("inputTokens"))
            limit_value = _nonnegative_number(row.get("contextTokens"))
            if input_value is not None and limit_value not in (None, 0):
                pairs.append((input_value, limit_value))
                all_context_pairs.append((input_value, limit_value))
        native_count = sum(str(row.get("runtime", "")).lower() == "codex" for row in session_rows)
        native_codex_sessions += native_count
        pressures = [input_value / limit_value * 100 for input_value, limit_value in pairs]
        latest = max(session_rows, key=lambda row: _nonnegative_number(row.get("updatedAt")) or 0, default={})
        latest_input = _nonnegative_number(latest.get("inputTokens"))
        latest_limit = _nonnegative_number(latest.get("contextTokens"))
        latest_pressure = latest_input / latest_limit * 100 if latest_input is not None and latest_limit not in (None, 0) else None
        context_by_agent.append({
            "agentId": ident,
            "displayName": assignments_by_id.get(ident, {}).get("displayName", ident),
            "sessionCount": len(session_rows),
            "sampleCount": len(pairs),
            "medianInputTokens": _median([item[0] for item in pairs]),
            "medianContextLimit": _median([item[1] for item in pairs]),
            "medianPressurePct": _median(pressures),
            "p95PressurePct": _percentile(pressures, .95) if pressures else None,
            "nearLimitCount": sum(value >= 80 for value in pressures),
            "overLimitCount": sum(value > 100 for value in pressures),
            "nativeCodexSessions": native_count,
            "latestInputTokens": latest_input,
            "latestContextLimit": latest_limit,
            "latestPressurePct": latest_pressure,
        })
    all_pressures = [input_value / limit_value * 100 for input_value, limit_value in all_context_pairs]
    context_health = {
        "status": "AVAILABLE" if all_context_pairs else "UNAVAILABLE",
        "source": "OpenClaw active sessions · last 24h · inputTokens/contextTokens",
        "configuredCap": configured_context_cap,
        "activeCount": len(context_sessions),
        "sampleCount": len(all_context_pairs),
        "medianInputTokens": _median([item[0] for item in all_context_pairs]),
        "medianContextLimit": _median([item[1] for item in all_context_pairs]),
        "medianPressurePct": _median(all_pressures),
        "p95PressurePct": _percentile(all_pressures, .95) if all_pressures else None,
        "nearLimitCount": sum(value >= 80 for value in all_pressures),
        "overLimitCount": sum(value > 100 for value in all_pressures),
        "nativeCodexCount": native_codex_sessions,
        "byAgent": context_by_agent,
    }

    def optimisation_change(before: Any, after: Any) -> float | None:
        left, right = _nonnegative_number(before), _nonnegative_number(after)
        if left in (None, 0) or right is None:
            return None
        return (right - left) / left * 100

    baseline_headline = optimization_baseline.get("headline") if isinstance(optimization_baseline.get("headline"), dict) else {}
    baseline_agents = optimization_baseline.get("agentMedianInputBaseline") if isinstance(optimization_baseline.get("agentMedianInputBaseline"), dict) else {}
    headline_rows = []
    for key, label, before_key, after_key in (
        ("effective-context", "Effective Codex context ceiling", "effectiveContextBefore", "effectiveContextAfter"),
        ("compaction-test", "Real near-limit compaction test", "compactionBefore", "compactionAfter"),
        ("host-noop", "Healthy host watcher", "hostHealthyTokensBefore", "hostHealthyTokensAfter"),
        ("dream-noop", "Dream photo · no match", "dreamNoMatchTokensBefore", "dreamNoMatchTokensAfter"),
    ):
        before = _nonnegative_number(baseline_headline.get(before_key))
        after = _nonnegative_number(baseline_headline.get(after_key))
        if before is None or after is None:
            continue
        headline_rows.append({
            "id": key,
            "label": label,
            "before": before,
            "after": after,
            "changePct": optimisation_change(before, after),
        })

    current_context_by_agent = {row["agentId"]: row for row in context_by_agent}
    baseline_agent_rows = []
    for ident, before_value in baseline_agents.items():
        if ident not in current_context_by_agent:
            continue
        before = _nonnegative_number(before_value)
        after = _nonnegative_number(current_context_by_agent[ident].get("medianInputTokens"))
        if before is None or after is None:
            continue
        baseline_agent_rows.append({
            "agentId": ident,
            "displayName": assignments_by_id.get(ident, {}).get("displayName", ident),
            "baselineMedianInput": before,
            "currentMedianInput": after,
            "changePct": optimisation_change(before, after),
        })
    context_optimization = {
        "status": "AVAILABLE" if headline_rows else "UNAVAILABLE",
        "project": optimization_baseline.get("project"),
        "captured": optimization_baseline.get("captured"),
        "source": optimization_baseline.get("source"),
        "headline": headline_rows,
        "agentMedianInput": baseline_agent_rows,
        "notes": [str(item) for item in optimization_baseline.get("notes", []) if isinstance(item, str)][:10],
    }

    anomaly_tasks.sort(key=lambda row: (-(_nonnegative_number(row.get("total")) or 0), row["agentId"], row["taskId"]))
    ready_baselines = sum(row["baselineStatus"] == "READY" for row in anomalies_by_agent)
    raw_routing_events = routing_events or []
    routing_events = [projected for item in raw_routing_events if (projected := validate_routing_event(item)) is not None]
    invalid_routing_events = sum(isinstance(item, dict) for item in raw_routing_events) - len(routing_events)
    decision_count = len(routing_events)
    specialist_handoffs = sum(row["handoffCount"] for row in routing_events)
    matched_decisions = sum(row["matchedRuleId"] is not None for row in routing_events)
    main_decisions = [row for row in routing_events if row["requester"].lower() == "main"]
    main_fallbacks = sum(row["routeResult"] == "main_fallback" for row in main_decisions)
    unmatched = sum(row["routeResult"] == "unmatched" for row in main_decisions)
    intentional_hal = sum(row["routeResult"] == "main" for row in main_decisions)
    fallback_count = main_fallbacks + unmatched
    task_occurrences: dict[str, list[dict[str, Any]]] = {}
    for row in v3_jobs:
        task_id = row.get("jobId") or row.get("taskId")
        if isinstance(task_id, str) and SAFE_TASK_ID.fullmatch(task_id):
            task_occurrences.setdefault(task_id, []).append(row)
    usage_by_task = {task_id: rows[0] for task_id, rows in task_occurrences.items() if len(rows) == 1}
    ambiguous_ids = sum(len(rows) > 1 for rows in task_occurrences.values())
    route_efficiency, routing_join = _route_efficiency(routing_events, usage_by_task, current_clock)
    routing_join["ambiguousTaskIds"] = ambiguous_ids
    hal_joined = [item for item in routing_join["observations"] if item["requester"].lower() == "main"]
    hal_groups: dict[str, list[dict[str, Any]]] = {}
    for item in hal_joined:
        label = item["matchedRuleId"] or item["routeResult"]
        hal_groups.setdefault(str(label), []).append(item)
    hal_breakdown = [{"route": key, "taskCount": len(rows), "medianTokens": _median([float(row["totalTokens"]) for row in rows if _nonnegative_number(row.get("totalTokens")) is not None]),
                      "routeResult": rows[0]["routeResult"], "selectedAgents": _counts([row["selectedAgent"] for row in rows])}
                     for key, rows in sorted(hal_groups.items())]
    route_check_status = "AVAILABLE" if decision_count and invalid_routing_events == 0 else "PARTIAL" if decision_count or invalid_routing_events else "NOT YET INSTRUMENTED"
    routing_observability = {"status": route_check_status, "eventCount": decision_count, "invalidEventCount": invalid_routing_events,
                             "decisions": decision_count if decision_count else None,
                             "halTotalRequests": len(main_decisions) if main_decisions else None,
                             "intentionalHalRequests": intentional_hal if main_decisions else None,
                             "unmatchedRequests": unmatched if main_decisions else None,
                             "mainFallbackRequests": main_fallbacks if main_decisions else None,
                             "halFallbackRate": fallback_count / len(main_decisions) if main_decisions else None,
                             "mainDecisionCount": len(main_decisions), "specialistHandoffs": specialist_handoffs if decision_count else None,
                             "matchedRuleCoverage": matched_decisions / decision_count if decision_count else None,
                             "taskIdCorrelation": "PARTIAL" if decision_count and any(not row.get("taskId") for row in routing_events) else "EXACT" if decision_count else "UNAVAILABLE",
                             "writerStatus": "IMPLEMENTED · NOT ACTIVATED",
                             "joinCoveragePct": routing_join["coveragePct"], "halBreakdown": hal_breakdown,
                             "checkId": "routing-telemetry-not-instrumented",
                             "proposedHook": "semantic-router before_dispatch after deterministic route selection; metadata only"}
    recommendations = []
    if policy_mismatches:
        recommendations.append({"id": "review-policy-live-mismatch", "title": "Review routing policy and live model differences",
                                "evidence": f"{len(policy_mismatches)} registry/live assignment difference(s) are present.",
                                "observations": len(policy_mismatches), "confidence": _evidence_confidence(len(policy_mismatches)), "action": "Review only", "automaticChange": False})
    if lab_mismatches or lab_update_required:
        observations = max(len(lab_mismatches), len(lab_update_required))
        recommendations.append({"id": "review-lab-live-mismatch", "title": "Review Lab V2 and live model differences",
                                "evidence": f"{len(lab_mismatches)} Lab/live difference(s); {len(lab_update_required)} Lab update flag(s).",
                                "observations": observations, "confidence": _evidence_confidence(observations), "action": "Review only", "automaticChange": False})
    for trend in efficiency_trends:
        ident = trend["agentId"]
        prior_agent_rows = [(stamp, row) for row in analysis_jobs if (stamp := _timestamp(row.get("startedAt"))) is not None
                            and current_clock - dt.timedelta(days=21) <= stamp < previous_start
                            and str(row.get("agent", "")).lower() == ident.lower()]
        current_agent_values = [v for _, row in dated_current if str(row.get("agent", "")).lower() == ident.lower() and (v := _nonnegative_number(row.get("totalTokens"))) is not None]
        previous_agent_values = [v for _, row in dated_previous if str(row.get("agent", "")).lower() == ident.lower() and (v := _nonnegative_number(row.get("totalTokens"))) is not None]
        prior_agent_values = [v for _, row in prior_agent_rows if (v := _nonnegative_number(row.get("totalTokens"))) is not None]
        first_delta = _change_pct(_median(current_agent_values), _median(previous_agent_values), len(current_agent_values) >= 10 and len(previous_agent_values) >= 10)
        second_delta = _change_pct(_median(previous_agent_values), _median(prior_agent_values), len(previous_agent_values) >= 10 and len(prior_agent_values) >= 10)
        if first_delta is not None and second_delta is not None and first_delta >= RECOMMENDATION_THRESHOLDS["materialTokenChangePct"] and second_delta >= RECOMMENDATION_THRESHOLDS["materialTokenChangePct"]:
            recommendations.append({"id": f"review-token-trend-{trend['agentId']}", "title": f"Investigate sustained token increase for {trend['displayName']}",
                                    "evidence": f"Median tokens increased {first_delta:.1f}% and {second_delta:.1f}% across two consecutive seven day comparisons.",
                                    "observations": trend["currentTasks"], "confidence": _evidence_confidence(trend["currentTasks"]), "action": "Review only", "automaticChange": False})
        if trend["cacheReuseChangePp"] is not None and trend["cacheReuseChangePp"] <= -RECOMMENDATION_THRESHOLDS["cacheReuseDropPp"]:
            recommendations.append({"id": f"review-cache-drop-{trend['agentId']}", "title": f"Review cache reuse for {trend['displayName']}",
                                    "evidence": f"Cache reuse fell {abs(trend['cacheReuseChangePp']):.1f} percentage points versus the previous seven days.",
                                    "observations": trend["currentTasks"], "confidence": _evidence_confidence(trend["currentTasks"]), "action": "Review only", "automaticChange": False})
    if len(main_decisions) >= RECOMMENDATION_THRESHOLDS["halMinimumRequests"] and fallback_count / len(main_decisions) * 100 >= RECOMMENDATION_THRESHOLDS["halMinimumSharePct"]:
        recommendations.append({"id": "review-specialist-routing-coverage", "title": "Review specialist routing coverage",
                                "evidence": f"{fallback_count} of {len(main_decisions)} HAL requests ({fallback_count / len(main_decisions) * 100:.1f}%) were unmatched or marked main fallback.",
                                "observations": len(main_decisions), "confidence": _evidence_confidence(len(main_decisions)), "action": "Review only", "automaticChange": False})
    for route in route_efficiency:
        if (route["current"]["cacheSamples"] >= 10 and route["previous"]["cacheSamples"] >= 10
                and route["current"]["cacheReuseRate"] is not None and route["previous"]["cacheReuseRate"] is not None
                and (route["current"]["cacheReuseRate"] - route["previous"]["cacheReuseRate"]) * 100 <= -RECOMMENDATION_THRESHOLDS["cacheReuseDropPp"]):
            drop_pp = (route["current"]["cacheReuseRate"] - route["previous"]["cacheReuseRate"]) * 100
            recommendations.append({"id": "review-route-cache-drop-" + re.sub(r"[^A-Za-z0-9_-]", "_", route["route"]),
                                    "title": "Review route cache reuse", "evidence": f"{route['route']} cache reuse fell {abs(drop_pp):.1f} percentage points versus the previous seven days.",
                                    "observations": route["current"]["cacheSamples"], "confidence": route["confidence"], "action": "Review only", "automaticChange": False})
        if (route["current"]["taskCount"] >= 10 and route["previous"]["taskCount"] >= 10 and route["prior"]["taskCount"] >= 10
                and route["medianTotalPctChange"] is not None and route["medianTotalPctChange"] >= RECOMMENDATION_THRESHOLDS["materialTokenChangePct"]
                and _change_pct(route["previous"]["medianTotalTokens"], route["prior"]["medianTotalTokens"], True) is not None
                and _change_pct(route["previous"]["medianTotalTokens"], route["prior"]["medianTotalTokens"], True) >= RECOMMENDATION_THRESHOLDS["materialTokenChangePct"]):
            recommendations.append({"id": "review-route-token-trend-" + re.sub(r"[^A-Za-z0-9_-]", "_", route["route"]),
                                    "title": "Investigate route token increase", "evidence": f"{route['route']} median token use increased {route['medianTotalPctChange']:.1f}% versus the previous seven day window.",
                                    "observations": route["current"]["taskCount"], "confidence": route["confidence"], "action": "Review only", "automaticChange": False})
    recommendations_state = {"status": "AVAILABLE" if recommendations else "NO QUALIFIED RECOMMENDATIONS", "advisoryOnly": True,
                             "automaticChange": False, "thresholds": RECOMMENDATION_THRESHOLDS, "items": recommendations,
                             "suppressed": ["Route class comparisons require explicit comparable-class metadata; none is currently recorded.",
                                            "Two consecutive seven day increases are required for a sustained-trend recommendation."]}
    model_execution = {"status": "NOT YET INSTRUMENTED", "requestedModel": "UNAVAILABLE", "actualModel": "UNAVAILABLE",
                       "fallbackEvents": None, "fallbackRate": None, "providerFailures": None,
                       "checkId": "model-attempt-telemetry-unavailable",
                       "sourceFinding": "V3 usage records contain no attempt sequence or fallback-reason fields."}

    metric_coverage = v3_coverage if v3_jobs else coverage
    total_coverage = metric_coverage["total"]["pct"]
    numeric_coverage = [metric_coverage[key]["pct"] for key in ("input", "output", "cache") if metric_coverage[key]["pct"] is not None]
    overall_coverage = sum(value for value in (metric_coverage["agent"]["pct"], metric_coverage["model"]["pct"], total_coverage) if value is not None) / max(1, sum(value is not None for value in (metric_coverage["agent"]["pct"], metric_coverage["model"]["pct"], total_coverage)))
    telemetry_quality = {
        "available": ["Per-agent efficiency statistics" if agent_efficiency and any(row["sampleCount"] for row in agent_efficiency) else "", "Tokens per task" if metric_coverage["total"]["pct"] == 100 and analysis_jobs else "", "Model per agent" if metric_coverage["model"]["pct"] == 100 and analysis_jobs else "", "Active context/session pressure" if context_health["status"] == "AVAILABLE" else ""],
        "partial": ["Numeric token dimensions" if numeric_coverage and any(value < 100 for value in numeric_coverage) else "", "Per-agent sample confidence" if any(row["dataQuality"] != "GOOD" for row in agent_efficiency) else ""],
        "unavailable": ["Routing decisions" if decision_count == 0 else "", "Routing accuracy", "HAL fallback rate" if not main_decisions else "", "Specialist handoffs" if decision_count == 0 else "", "Matched-rule coverage" if decision_count == 0 else "", "Model attempt telemetry", "Fallback rate", "Context utilization" if context_health["status"] != "AVAILABLE" else ""],
        "coverage": metric_coverage,
        "v3Coverage": v3_coverage,
        "perAgentConfidence": {"minimumForPercentiles": MIN_PERCENTILE_SAMPLES, "goodAt": GOOD_SAMPLE_COUNT,
                               "good": sum(row["dataQuality"] == "GOOD" for row in agent_efficiency),
                               "limited": sum(row["dataQuality"] == "LIMITED" for row in agent_efficiency),
                               "insufficient": sum(row["dataQuality"] == "INSUFFICIENT DATA" for row in agent_efficiency)},
    }
    for key in ("available", "partial", "unavailable"):
        telemetry_quality[key] = [item for item in telemetry_quality[key] if item]

    problems = []
    if policy_mismatches:
        problems.append({"id": "routing-policy-live-mismatch", "severity": "warning", "title": "Routing policy differs from live models", "detail": f"{len(policy_mismatches)} registry model assignment(s) differ from effective live config."})
    if lab_mismatches or lab_update_required:
        problems.append({"id": "lab-live-model-mismatch", "severity": "warning", "title": "Lab V2 model projection differs from live config", "detail": f"{len(lab_mismatches)} Lab model-order mismatch(es); update required for {len(lab_update_required)} agent(s)."})
    elif lab_stale:
        problems.append({"id": "lab-state-stale", "severity": "warning", "title": "Lab V2 state is stale", "detail": f"Last Lab reconciliation is {lab_age_hours:.1f} hours old."})
    if registry_missing_agents:
        problems.append({"id": "registry-agent-missing", "severity": "warning", "title": "Registry references agents outside the live roster", "detail": f"{len(registry_missing_agents)} specialist ID(s) are not present in live agent config."})
    if invalid_routing_events:
        problems.append({"id": "routing-event-schema-invalid", "severity": "warning", "title": "Routing telemetry records failed validation", "detail": f"{invalid_routing_events} metadata event(s) were rejected by the deterministic schema."})

    missing_core = not primary
    valid_assignments = sum(row["status"] == "VALID" for row in assignments)
    if not config_available and not registry_ok and not usable:
        overall = "Unknown"
    elif missing_core or valid_assignments == 0:
        overall = "Critical"
    elif problems or not registry_ok or not usable or overall_coverage < 100:
        overall = "Warning"
    else:
        overall = "Healthy"
    config_status = "AVAILABLE" if primary else "UNAVAILABLE"
    lab_status = "MISMATCH" if lab_mismatches or lab_update_required else "AVAILABLE" if lab_agents or lab_models else "UNAVAILABLE"
    registry_status = "MISMATCH" if policy_mismatches else "AVAILABLE" if registry_ok else "UNAVAILABLE"
    usage_status = "AVAILABLE" if analysis_jobs and total_coverage == 100 else "PARTIAL" if analysis_jobs else "UNAVAILABLE"
    current_cache_rate, current_cache_count = _cache_rate([row for _, row in dated_current])
    current_latency_values = [value for _, row in dated_current if (value := _row_latency(row)) is not None]
    token_values = [value for _, row in totaled_current if (value := _nonnegative_number(row.get("totalTokens"))) is not None]
    anomaly_rate = rate_anomaly_count / eligible_current_anomaly_samples if eligible_current_anomaly_samples else None
    return {
        "generatedAt": generated_at,
        "overallState": overall,
        "summary": {"routingPolicyMismatchCount": len(policy_mismatches), "validAgentRoutes": None,
                    "totalAgents": len(assignments), "validModelAssignments": valid_assignments,
                    "efficiencyState": "AVAILABLE" if token_values else "UNAVAILABLE",
                    "telemetryCoveragePct": round(overall_coverage, 1) if usable else None,
                    "usageCoveragePct": round(v3_coverage["total"]["pct"], 1) if v3_coverage["total"]["pct"] is not None else None,
                    "v3UsageRecords": len(v3_jobs),
                    "numericTokenCoveragePct": round(sum(numeric_coverage) / len(numeric_coverage), 1) if numeric_coverage else None,
                    "goodEfficiencyAgents": telemetry_quality["perAgentConfidence"]["good"],
                    "limitedEfficiencyAgents": telemetry_quality["perAgentConfidence"]["limited"],
                    "insufficientEfficiencyAgents": telemetry_quality["perAgentConfidence"]["insufficient"],
                    "anomalyCount": total_anomaly_count, "anomalyRate": anomaly_rate},
        "liveConfig": {"primaryModel": primary, "fallbackModels": fallback_models, "fallbackModel": fallback,
                       "modelChain": default_chain, "reasoningDefault": defaults.get("thinkingDefault"), "status": config_status},
        "configChecks": {"liveConfig": config_status, "routingRegistry": registry_status, "labV2State": "MISMATCH" if lab_mismatches or lab_update_required else "STALE" if lab_stale else lab_status,
                         "labAgeHours": round(lab_age_hours, 1) if lab_age_hours is not None else None,
                         "routerState": router_status, "routerAuthority": "HISTORICAL_NON_AUTHORITATIVE", "routerAgeDays": round(router_age_days, 1) if router_age_days is not None else None,
                         "routerCurrentModel": router.get("current_selected_model")},
        "agentAssignments": assignments,
        "runtimeUsage": {"range": "Last 7 days · V3 usage ledger where source timestamps are present", "byModel": [{"model": key, "totalTokens": value} for key, value in sorted(by_model.items(), key=lambda item: (-item[1], item[0]))],
                         "byAgent": [{"agent": key, "totalTokens": value} for key, value in sorted(by_agent.items(), key=lambda item: (-item[1], item[0]))],
                         "timeSeries": [{"date": key, "totalTokens": value} for key, value in sorted(daily.items())],
        "totals": {"totalTokens": sum(row["totalTokens"] for _, row in totaled_current) if totaled_current else None,
                                    "tasksWithTotals": len(totaled_current), "coverage": metric_coverage, "allSourceCoverage": coverage, "v3Coverage": v3_coverage}},
        "tokenEfficiency": {"medianTokensPerTask": _median(token_values), "cacheReuseRate": current_cache_rate,
                            "cacheCoverageTasks": current_cache_count, "cacheReuseFormula": "cached / (cached + uncached input)",
                            "medianLatencyMs": _median(current_latency_values)},
        "agentEfficiency": agent_efficiency,
        "efficiencyTrends": efficiency_trends,
        "efficiencyAnomalies": {"status": "AVAILABLE" if ready_baselines == len(agent_efficiency) and ready_baselines else "PARTIAL" if ready_baselines else "INSUFFICIENT DATA",
                                "baselineWindow": "Previous 7 days", "currentWindow": "Current 7 days",
                                "minimumBaselineSamples": MIN_ANOMALY_BASELINE_SAMPLES, "minimumCurrentSamplesForRate": MIN_PERCENTILE_SAMPLES,
                                "agentsEvaluated": ready_baselines, "agentsWithInsufficientBaseline": len(agent_efficiency) - ready_baselines,
                                "eligibleCurrentSamples": eligible_current_anomaly_samples, "anomalyCount": total_anomaly_count,
                                "anomalyRate": anomaly_rate, "agents": anomalies_by_agent, "tasks": anomaly_tasks[:50]},
        "routingObservability": routing_observability,
        "routingJoin": routing_join,
        "routeEfficiency": route_efficiency,
        "contextHealth": context_health,
        "contextOptimization": context_optimization,
        "routingRecommendations": recommendations_state,
        "modelExecution": model_execution,
        "telemetryQuality": telemetry_quality,
        "confirmedProblems": problems,
        "details": {"policyMismatches": policy_mismatches, "labMismatches": lab_mismatches,
                    "registryMissingAgents": registry_missing_agents, "labUpdateRequiredAgents": sorted(set(lab_update_required)), "usageStatus": usage_status,
                    "agentRouteValidation": "UNAVAILABLE",
                    "routingAccuracy": "UNAVAILABLE", "fallbackTelemetry": "UNAVAILABLE", "contextUtilization": context_health["status"],
                    "stableCheckIds": ["routing-telemetry-not-instrumented", "model-attempt-telemetry-unavailable",
                                       "routing-policy-live-mismatch", "lab-live-model-mismatch"]},
    }
