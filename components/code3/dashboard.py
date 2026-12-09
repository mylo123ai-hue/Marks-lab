"""Small loopback-only, read-only dashboard from CODE3 job.json files."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import datetime as dt
import json
from pathlib import Path
from urllib.parse import urlsplit
from core import JOBS, all_jobs, parse_not_before, redact_secrets, read, queue_safety
import re

STATIC = Path(__file__).resolve().parent / "static"
TERMINAL = {"PASS", "FAIL", "NEEDS_REVIEW"}


def known_sum(values):
    return sum(values) if all(value is not None for value in values) else None


def percentage(numerator, denominator):
    return round(100 * numerator / denominator, 1) if numerator is not None and denominator else None


def usage_fields(row):
    usage = row.get("usage") or {}
    security = (row.get("security") or {}).get("usage") or {}
    fields = {}
    for name in ("total_tokens", "cached_input", "uncached_input", "output_tokens"):
        first, second = usage.get(name), security.get(name)
        fields[name] = known_sum([first, second]) if security else first
    fields["meaningful_tokens"] = known_sum([fields["uncached_input"], fields["output_tokens"]])
    fields["cache_reuse_percent"] = percentage(
        fields["cached_input"], known_sum([fields["cached_input"], fields["uncached_input"]]))
    return fields


def completion_evidence(row):
    engineering = row.get("engineering") or {}
    if row.get("lifecycle_error"):
        return "Lifecycle error: " + str(row["lifecycle_error"])
    if engineering.get("timed_out"):
        return "Codex timed out"
    exit_code = engineering.get("exit_code")
    if type(exit_code) is int:
        return "Codex exit " + str(exit_code)
    return None


def engineering_status(row):
    engineering = row.get("engineering") or {}
    evidence = engineering.get("completion_evidence") or {}
    def bounded(value):
        return redact_secrets(value)[:160] if isinstance(value, str) else None
    return {"process_success": engineering.get("process_success"),
            "exit_code": engineering.get("exit_code"),
            "acceptance": engineering.get("acceptance"), "verification": engineering.get("verification"),
            "reason": bounded(evidence.get("reason") or row.get("task_reason") or row.get("lifecycle_error")),
            "termination_reason": bounded(engineering.get("termination_reason")),
            "timed_out": engineering.get("timed_out"),
            "cleanup_confirmed": engineering.get("cleanup_confirmed"),
            "session_id": bounded(engineering.get("session_id")),
            "evidence_provenance": evidence.get("evidence_provenance"),
            "independent_verification": False if evidence else None,
            "diagnostics": [{"category": bounded(x.get("category")), "source": bounded(x.get("source"))}
                            for x in engineering.get("diagnostics", [])[:8] if isinstance(x, dict)]}


def view():
    rows = all_jobs()
    current = dt.datetime.now(dt.timezone.utc)
    public = []
    for row in rows:
        runtime = row.get("runtime_seconds")
        if row.get("state") == "RUNNING" and row.get("started_at"):
            runtime = max(0, round((current - dt.datetime.fromisoformat(row["started_at"])).total_seconds(), 1))
        activity = row.get("activity") or {}
        activity_age = None
        if row.get("state") == "RUNNING" and activity.get("at"):
            activity_age = max(0, round((current - dt.datetime.fromisoformat(activity["at"])).total_seconds(), 1))
        not_before = row.get("not_before")
        eligibility = None
        if row.get("state") == "WAITING":
            eligibility = "SCHEDULED" if not_before and parse_not_before(not_before) > current else "ELIGIBLE"
        handoff_path = JOBS / row["id"] / "HANDOFF.md"
        item = {"id": row["id"], "sequence": row.get("sequence"), "title": row["title"],
                "state": row["state"], "eligibility": eligibility, "not_before": not_before,
                "created_at": row.get("created_at"), "started_at": row.get("started_at"),
                "finished_at": row.get("finished_at"), "runtime_seconds": runtime,
                "model": row.get("model"), "reasoning": row.get("reasoning"),
                "last_activity_at": activity.get("at"), "last_activity_age_seconds": activity_age,
                "final_output": row.get("final_output") or "",
                "handoff_available": handoff_path.is_file(), "attempts": row.get("attempts"),
                "completion_evidence": completion_evidence(row),
                "engineering_status": engineering_status(row),
                "max_runtime_seconds": row.get("max_runtime_seconds"),
                "task_status_version": row.get("task_status_version"),
                "task_status": row.get("task_status"), "task_reason": row.get("task_reason"),
                "task_status_scope": row.get("task_status_scope"),
                "contract_version": row.get("contract_version") or (row.get("contract") or {}).get("version"),
                "evidence_artifacts": row.get("evidence_artifacts", {}),
                "finalization_status": (row.get("finalization") or {}).get("status"),
                "notification_status": (row.get("completion_notification") or {}).get("status"),
                "historical_components_available": any(key in row for key in (
                    "checks", "verification", "checks_result", "security", "security_attempts", "security_state")),
                **usage_fields(row)}
        if "source" in row:
            item["source"] = row["source"]
        public.append(item)
    running = next((row for row in public if row["state"] == "RUNNING"), None)
    waiting = [row for row in public if row["state"] == "WAITING"]
    # CODE3 chooses the lowest sequence among jobs eligible at selection time.
    waiting.sort(key=lambda row: (row["eligibility"] != "ELIGIBLE",
                                  parse_not_before(row["not_before"]) if row["eligibility"] == "SCHEDULED"
                                  else current, row.get("sequence") or 0))
    done = [row for row in public if row["state"] in TERMINAL
            and isinstance(row.get("sequence"), int) and row["sequence"] >= 42]
    runtimes = [row["runtime_seconds"] for row in done if row["runtime_seconds"] is not None]
    usage_done = [row for row in done if row["total_tokens"] is not None
                  and row["meaningful_tokens"] is not None
                  and row["cached_input"] is not None and row["uncached_input"] is not None]
    total_tokens = sum(row["total_tokens"] for row in usage_done) if usage_done else None
    meaningful = sum(row["meaningful_tokens"] for row in usage_done) if usage_done else None
    cached = sum(row["cached_input"] for row in usage_done) if usage_done else None
    uncached = sum(row["uncached_input"] for row in usage_done) if usage_done else None
    return {"evidence_version": 1, "queue_safety": queue_safety(rows),
            "running": running, "queue": waiting, "recent": list(reversed(done[-30:])),
            "metrics": {"waiting": len(waiting), "completed": len(done),
                        "pass": sum(row["state"] == "PASS" for row in done),
                        "fail": sum(row["state"] == "FAIL" for row in done),
                        "needs_review": sum(row["state"] == "NEEDS_REVIEW" for row in done),
                        "average_runtime_seconds": round(sum(runtimes) / len(runtimes), 1) if runtimes else None,
                        "total_tokens": total_tokens, "meaningful_tokens": meaningful,
                        "meaningful_tokens_per_second": round(meaningful / sum(runtimes), 1)
                        if meaningful is not None and runtimes and sum(runtimes) else None,
                        "cache_reuse_percent": percentage(cached, known_sum([cached, uncached])),
                        "usage_evidence_jobs": len(usage_done),
                        "usage_evidence_total_jobs": len(done)}}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlsplit(self.path).path
        if path.startswith("/code3/"):
            path = path[len("/code3"):]
        if path == "/":
            path = "/index.html"
        if path == "/api/state":
            body = json.dumps(view()).encode()
            kind = "application/json; charset=utf-8"
        elif re.fullmatch(r"/api/evidence/[A-Za-z0-9_-]{1,64}/(?:prompt|contract|final_output)", path):
            _, _, _, ident, field = path.split("/")
            try:
                row = read(JOBS / ident)
                value = row.get(field)
                if isinstance(value, str):
                    value = redact_secrets(value)
                body = json.dumps(value, ensure_ascii=False).encode("utf-8")
            except (OSError, ValueError):
                self.send_error(409, "Evidence unavailable or integrity check failed")
                return
            kind = "application/json; charset=utf-8"
        elif path in {"/index.html", "/app.js", "/style.css"}:
            body = (STATIC / path[1:]).read_bytes()
            kind = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}[Path(path).suffix] + "; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; object-src 'none'")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 18832), Handler).serve_forever()
