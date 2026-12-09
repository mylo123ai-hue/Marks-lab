import json
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import bridge


def research_spawn_policy(payload, session_id, tool="sessions_spawn", agent_id="research-analysis-agent",
                          target=None, reused=False):
    """Tiny pure policy model for the manual commissioning contract."""
    if not payload or not session_id or tool != "sessions_spawn" or agent_id != "research-analysis-agent":
        raise ValueError("research tasks require a fresh research-analysis-agent spawn")
    if target is not None or reused or session_id.endswith(":main"):
        raise ValueError("main-session targeting and child reuse are forbidden")
    return {"task": payload, "tool": tool, "agent_id": agent_id, "session_id": session_id}


class BridgeTests(unittest.TestCase):
    def test_sensitive_text_redaction(self):
        text = bridge.safe_text("password=hunter2 Authorization: Bearer abcdefghijklmnopqrst https://alice:user@example.com [REDACTED_TOKEN]")
        for value in ("hunter2", "abcdefghijklmnopqrst", "alice:user@example.com"):
            self.assertNotIn(value, text)
        self.assertIn("[redacted]", text)

    def test_system_health_allowlist_fresh_stale_and_zero_values(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            health_path, issues_path = root / "system-health.json", root / "issues.json"
            now = bridge.now_utc()
            from datetime import datetime, timedelta, timezone
            future = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(timespec="seconds").replace("+00:00", "Z")
            health = {"schemaVersion": 2, "generatedAt": now, "cycleDurationMs": 100,
                      "nextCycleAt": future, "status": "WARNING",
                      "counts": {"UNKNOWN": 1, "WARNING": 1, "CRITICAL": 0, "HEALTHY": 16}, "probeCount": 6,
                      "private": "must-not-escape", "probes": [
                          {"id": "disk-free", "name": "Root disk free", "tier": "heartbeat", "status": "HEALTHY",
                           "checkedAt": now, "summary": "Disk capacity was measured.", "value": 0, "threshold": ">=10% free",
                           "source": "/home/private/path", "error": "password=must-not-escape"},
                          {"id": "memory-available", "name": "Available memory", "tier": "heartbeat", "status": "HEALTHY",
                           "checkedAt": now, "summary": "Memory was measured.", "value": 0, "threshold": ">=10% available"},
                          {"id": "scheduler-inventory", "name": "Scheduler inventory", "tier": "integrity", "status": "HEALTHY",
                           "checkedAt": now, "summary": "Structured scheduler inventory parsed.", "value": 0, "threshold": "valid JSON job list"},
                          {"id": "scheduler-failures", "name": "Enabled scheduler failures", "tier": "integrity", "status": "HEALTHY",
                           "checkedAt": now, "summary": "No repeated enabled-job failures.", "value": 0},
                          {"id": "automation-reconciliation", "name": "Automation registry/runtime", "tier": "integrity", "status": "HEALTHY",
                           "checkedAt": now, "summary": "No scheduler reconciliation mismatches.", "value": 0},
                          {"id": "weekly-summary", "name": "Weekly summary", "tier": "weekly", "status": "WARNING",
                           "checkedAt": now, "summary": "A bounded audit reported one warning."},
                          {"id": ["malicious"], "name": "ignored", "status": "CRITICAL", "summary": "must-not-escape"},
                      ]}
            issues = {"schemaVersion": 1, "discoveryCadenceSeconds": 3600, "lastScanAt": now, "definitions": "ignored", "issues": [
                {"id": "secret-id", "title": "Safe unresolved title", "priority": "Warning", "status": "Open",
                 "firstSeen": now, "lastSeen": now, "description": "must-not-escape", "evidence": "/private/secret"},
                {"id": "another-id", "title": "Investigating title", "priority": "Critical", "status": "Investigating", "firstSeen": now, "lastSeen": now},
                {"title": "Resolved title", "priority": "Critical", "status": "Resolved"},
                {"title": "Ignored title", "priority": "Warning", "status": "Ignored"},
            ]}
            health_path.write_text(json.dumps(health)); issues_path.write_text(json.dumps(issues))
            result = bridge.system_health_data(health_path, issues_path)
            self.assertEqual((result["status"], result["freshness"], result["overall"]), ("available", "FRESH", "WARNING"))
            self.assertEqual(result["schema_version"], "2")
            self.assertEqual(result["issues"]["schema_version"], "1")
            self.assertEqual(result["probes"][0]["value"], 0)
            self.assertEqual(result["scheduler"]["inventory_total"], 0)
            self.assertEqual(result["scheduler"]["repeated_failures"], 0)
            self.assertEqual(result["scheduler"]["reconciliation_mismatches"], 0)
            self.assertEqual(result["issues"]["unresolved_total"], 2)
            self.assertEqual(result["issues"]["by_priority"], {"Critical": 1, "Warning": 1, "Info": 0})
            self.assertEqual(result["alerts"][0]["id"], "weekly-summary")
            encoded = json.dumps(result)
            for forbidden in ("must-not-escape", "/home/private", "/private/secret", "secret-id", "another-id", "Resolved title", "Ignored title"):
                self.assertNotIn(forbidden, encoded)
            old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(timespec="seconds").replace("+00:00", "Z")
            health["generatedAt"] = old
            health["nextCycleAt"] = old
            health_path.write_text(json.dumps(health))
            stale = bridge.system_health_data(health_path, issues_path)
            self.assertEqual(stale["freshness"], "STALE")
            self.assertEqual(stale["status"], "UNKNOWN")
            self.assertEqual(stale["overall"], "UNKNOWN")

    def test_system_health_missing_malformed_symlink_and_oversize_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            health, issues = root / "health.json", root / "issues.json"
            health.write_text("{")
            issues.write_text(json.dumps({"schemaVersion": 1, "discoveryCadenceSeconds": 3600, "lastScanAt": bridge.now_utc(), "issues": []}))
            malformed = bridge.system_health_data(health, issues)
            self.assertEqual(malformed["status"], "UNAVAILABLE")
            self.assertEqual(malformed["overall"], "UNKNOWN")
            self.assertEqual(malformed["issues"]["status"], "available")
            health.unlink()
            missing = bridge.system_health_data(health, issues)
            self.assertEqual(missing["status"], "UNAVAILABLE")
            health.write_text("{}")
            symlink = root / "health-link.json"
            symlink.symlink_to(health)
            self.assertEqual(bridge.system_health_data(symlink, issues)["status"], "UNAVAILABLE")
            health.write_bytes(b" " * (bridge.SYSTEM_FILE_LIMIT + 1))
            self.assertEqual(bridge.system_health_data(health, issues)["status"], "UNAVAILABLE")
            directory = root / "directory.json"
            directory.mkdir()
            self.assertEqual(bridge.system_health_data(directory, issues)["status"], "UNAVAILABLE")
            from datetime import datetime, timedelta, timezone
            now = bridge.now_utc()
            next_cycle = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(timespec="seconds").replace("+00:00", "Z")
            health.write_text(json.dumps({"schemaVersion": 2, "generatedAt": now, "nextCycleAt": next_cycle,
                                          "cycleDurationMs": 100, "status": "HEALTHY",
                                          "counts": {"UNKNOWN": 0, "WARNING": 0, "CRITICAL": 0, "HEALTHY": 0},
                                          "probeCount": 0, "probes": []}))
            no_issues = bridge.system_health_data(health, root / "missing-issues.json")
            self.assertEqual(no_issues["issues"]["status"], "UNAVAILABLE")
            self.assertEqual(no_issues["status"], "partial")
            self.assertEqual(no_issues["counts"], {"UNKNOWN": 0, "WARNING": 0, "CRITICAL": 0, "HEALTHY": 0})

    def test_system_health_required_schema_fails_closed_and_preserves_zeroes(self):
        from datetime import datetime, timedelta, timezone
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); health_path = root / "health.json"; issues_path = root / "issues.json"
            now = bridge.now_utc()
            future = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(timespec="seconds").replace("+00:00", "Z")
            health = {"schemaVersion": 2, "generatedAt": now, "nextCycleAt": future, "cycleDurationMs": 100,
                      "status": "HEALTHY", "counts": {"UNKNOWN": 0, "WARNING": 0, "CRITICAL": 0, "HEALTHY": 0},
                      "probeCount": 0, "probes": []}
            issues = {"schemaVersion": 1, "lastScanAt": now, "discoveryCadenceSeconds": 3600, "issues": []}
            health_path.write_text(json.dumps(health)); issues_path.write_text(json.dumps(issues))
            valid = bridge.system_health_data(health_path, issues_path)
            self.assertEqual(valid["status"], "available")
            self.assertEqual(valid["counts"], {"UNKNOWN": 0, "WARNING": 0, "CRITICAL": 0, "HEALTHY": 0})
            self.assertEqual(valid["issues"]["unresolved_total"], 0)

            for key in ("counts", "status", "schemaVersion", "generatedAt", "nextCycleAt", "cycleDurationMs", "probeCount", "probes"):
                invalid = dict(health); invalid.pop(key)
                health_path.write_text(json.dumps(invalid))
                result = bridge.system_health_data(health_path, issues_path)
                self.assertIn(result["status"], {"UNKNOWN", "UNAVAILABLE"}, key)
                self.assertTrue(all(v is None for v in result["counts"].values()), key)
            for bad_status in (None, "unexpected"):
                invalid = dict(health); invalid["status"] = bad_status
                health_path.write_text(json.dumps(invalid))
                result = bridge.system_health_data(health_path, issues_path)
                self.assertIn(result["status"], {"UNKNOWN", "UNAVAILABLE"})
                self.assertTrue(all(v is None for v in result["counts"].values()))
            invalid = dict(health); invalid["schemaVersion"] = "2"
            health_path.write_text(json.dumps(invalid))
            result = bridge.system_health_data(health_path, issues_path)
            self.assertIn(result["status"], {"UNKNOWN", "UNAVAILABLE"})
            self.assertTrue(all(v is None for v in result["counts"].values()))

            malformed_issue = dict(issues)
            malformed_issue["issues"] = [{"status": "Open", "priority": "Urgent", "title": "Unmapped priority"}]
            issues_path.write_text(json.dumps(malformed_issue)); health_path.write_text(json.dumps(health))
            result = bridge.system_health_data(health_path, issues_path)
            self.assertEqual(result["issues"]["freshness"], "UNKNOWN")
            self.assertIsNone(result["issues"]["unresolved_total"])
            self.assertEqual(result["status"], "partial")
            for key in ("schemaVersion", "lastScanAt", "discoveryCadenceSeconds", "issues"):
                malformed_issue = dict(issues); malformed_issue.pop(key)
                issues_path.write_text(json.dumps(malformed_issue))
                result = bridge.system_health_data(health_path, issues_path)
                self.assertEqual(result["issues"]["status"], "UNAVAILABLE", key)
                self.assertIsNone(result["issues"]["unresolved_total"], key)

    def test_project_sync_allowlist_and_request_deletion(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            task_id = "11111111-2222-3333-4444-555555555555"
            task = {
                "task_id": task_id,
                "created_at": "2026-10-08T12:00:00Z",
                "started_at": "2026-10-08T12:01:00Z",
                "finished_at": None,
                "status": "RUNNING",
                "phase": "LGM",
                "notification_status": "NOT_ATTEMPTED",
                "session_id": "must-not-escape",
                "error": "must-not-escape",
                "artifact_ref": "must-not-escape",
                "result": {"summary": "Working", "verified": ["Safe fact"], "raw": "must-not-escape"},
            }
            (root / f"{task_id}.json").write_text(json.dumps(task))
            request_path = root / f"{task_id}.request.json"
            request_path.write_text(json.dumps({"packet": {
                "objective": "Safe objective secret=objective-secret-fixture", "requested_action": "Read status", "scope": "fixed scope",
                "acceptance_criteria": "Read only", "constraints": ["must-not-escape"],
                "credentials": "password=must-not-escape"}, "extra": "must-not-escape"}))

            first = bridge.project_sync_data(root)
            self.assertEqual(first["status"], "partial")
            self.assertEqual(len(first["tasks"]), 1)
            row = first["tasks"][0]
            self.assertEqual(row["request"]["available"], True)
            self.assertEqual(set(row), {"task_id", "created_at", "started_at", "finished_at", "status", "phase", "notification_status", "result", "request"})
            self.assertEqual(set(row["request"]["fields"]), set(bridge.PACKET_FIELDS))
            self.assertNotIn("session_id", row)
            self.assertEqual(set(row["result"]), {"summary", "verified"})
            encoded = json.dumps(first)
            self.assertNotIn("must-not-escape", encoded)
            self.assertNotIn("objective-secret-fixture", encoded)
            self.assertIn("[redacted]", encoded)
            self.assertEqual(row["result"]["summary"], "Working")

            request_path.unlink()
            second = bridge.project_sync_data(root)
            self.assertFalse(second["tasks"][0]["request"]["available"])
            self.assertEqual(set(second["tasks"][0]["request"]["fields"].values()), {None})

    def test_exact_routes_and_non_get_methods(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), bridge.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        original_neural = bridge.neural_data
        original_project = bridge.project_sync_data
        original_bureau = bridge.research_bureau_data
        original_change_tracker = bridge.change_tracker_data
        original_system_health = bridge.system_health_data
        bridge.neural_data = lambda: {"kind": "neural"}
        bridge.project_sync_data = lambda: {"kind": "project-sync"}
        bridge.research_bureau_data = lambda: {"kind": "research-bureau"}
        bridge.change_tracker_data = lambda: {"kind": "change-tracker"}
        bridge.system_health_data = lambda: {"kind": "system-health"}
        try:
            for path, expected in (("/api/lab/neural", "neural"), ("/api/lab/project-sync", "project-sync"),
                                   ("/api/lab/research-bureau", "research-bureau"),
                                   ("/api/lab/change-tracker", "change-tracker"),
                                   ("/api/lab/system-health", "system-health"),
                                   ("/api/lab/system-health?path=/etc/passwd", "system-health")):
                request = urllib.request.Request(base + path, headers={"Origin": bridge.ALLOWED_ORIGIN})
                with urllib.request.urlopen(request, timeout=2) as response:
                    self.assertEqual(json.load(response)["kind"], expected)
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    self.assertEqual(response.headers["Access-Control-Allow-Origin"], bridge.ALLOWED_ORIGIN)
            for path in ("/api/lab/neural", "/api/lab/project-sync", "/api/lab/research-bureau", "/api/lab/change-tracker", "/api/lab/system-health"):
                for method in ("HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"):
                    request = urllib.request.Request(base + path, method=method, data=b"{}" if method in {"POST", "PUT", "PATCH"} else None)
                    with self.assertRaises(urllib.error.HTTPError) as caught:
                        urllib.request.urlopen(request, timeout=2)
                    self.assertEqual(caught.exception.code, 405, method)
                    caught.exception.close()
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(base + "/api/lab/neural/extra", timeout=2)
            self.assertEqual(caught.exception.code, 404)
            caught.exception.close()
            bad_origin = urllib.request.Request(base + "/api/lab/neural", headers={"Origin": "https://example.invalid"})
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(bad_origin, timeout=2)
            self.assertEqual(caught.exception.code, 403)
            caught.exception.close()
        finally:
            bridge.neural_data = original_neural
            bridge.project_sync_data = original_project
            bridge.research_bureau_data = original_bureau
            bridge.change_tracker_data = original_change_tracker
            bridge.system_health_data = original_system_health
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_neural_projection_has_only_live_categories(self):
        data = bridge.neural_data()
        self.assertEqual(set(data), {"observed_at", "status", "sections", "coverage_note"})
        self.assertEqual(set(data["sections"]), {"host", "network", "processes", "units"})
        self.assertEqual(set(data["sections"]["host"]), {"source", "observed_at", "status", "cpu_busy_percent", "load_1_5_15", "memory_total_bytes", "memory_available_bytes", "memory_used_bytes", "root_total_bytes", "root_free_bytes", "root_used_bytes", "uptime_seconds"})
        self.assertEqual(set(data["sections"]["network"]), {"source", "observed_at", "status", "interfaces", "listeners"})
        self.assertEqual(set(data["sections"]["processes"]), {"source", "observed_at", "status", "process_count", "truncated", "samples"})
        self.assertEqual(set(data["sections"]["units"]), {"source", "observed_at", "status", "units", "gateway_tcp_18789"})
        self.assertIn(data["status"], {"verified", "partial", "error"})
        self.assertTrue(all("source" in section and "observed_at" in section and "status" in section
                            for section in data["sections"].values()))
        encoded = json.dumps(data).lower()
        self.assertNotIn('"token_count"', encoded)
        self.assertNotIn('"environment"', encoded)

    @unittest.skip("excluded Research Bureau database fixture is not part of the release extract")
    def test_research_bureau_projection_matches_fixed_database(self):
        data = bridge.research_bureau_data()
        self.assertEqual(data["status"], "verified")
        self.assertEqual(len(data["assets"]), 10)
        db_path = Path("/opt/lab/.openclaw/workspace/projects/autonomous-research-bureau-v0/data/bureau.sqlite3")
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
            labels = [row[0] for row in conn.execute("SELECT label FROM instrument ORDER BY label LIMIT 10")]
            self.assertEqual([entry["asset"]["label"] for entry in data["assets"]], labels)
            for entry in data["assets"]:
                did = entry["dossier"]["dossier_id"]
                expected = conn.execute("""SELECT count(*) FROM claim c JOIN claim_revision r ON r.claim_id=c.id
                    WHERE c.dossier_id=? AND r.revision_no=(SELECT max(r2.revision_no) FROM claim_revision r2 WHERE r2.claim_id=c.id)
                    AND r.status='current' AND r.unverified=0""", (did,)).fetchone()[0]
                self.assertEqual(entry["verified_current_claim_count"], expected)
                questions = conn.execute("SELECT count(*) FROM open_question WHERE dossier_id=? AND status='open'", (did,)).fetchone()[0]
                self.assertEqual(sum(q["status"] == "open" for q in entry["open_questions"]), questions)
            btc = next(entry for entry in data["assets"] if entry["asset"]["label"] == "BTC")
            self.assertEqual([row["pass_no"] for row in reversed(btc["passes"])], [1, 2])
            self.assertEqual(len(json.loads(btc["passes"][0]["delta_json"])), 5)
            self.assertEqual(btc["passes"][1]["delta_json"], "[]")
            one_pass = next(entry for entry in data["assets"] if entry["asset"]["label"] == "SPY")
            self.assertEqual(len(one_pass["passes"]), 1)
            self.assertEqual(one_pass["passes"][0]["delta_json"], "[]")
        self.assertTrue(any(item["source_title"] for asset in data["assets"] for item in asset["evidence"]))
        self.assertTrue(any(item["canonical_url"] for asset in data["assets"] for item in asset["sources"]))

    @unittest.skipUnless((Path(__file__).parent / "research-bureau" / "app.js").is_file(),
                         "excluded Research Bureau frontend prerequisite is absent")
    def test_research_bureau_empty_unknown_and_error_ui(self):
        original = bridge.RESEARCH_BUREAU_DB
        try:
            bridge.RESEARCH_BUREAU_DB = Path(tempfile.gettempdir()) / "missing-research-bureau.sqlite3"
            result = bridge.research_bureau_data()
            self.assertEqual(result["status"], "error")
            self.assertEqual(result["assets"], [])
            self.assertIn("unavailable", result["error"])
        finally:
            bridge.RESEARCH_BUREAU_DB = original
        js = (Path(__file__).parent / "research-bureau" / "app.js").read_text(encoding="utf-8")
        for expected in ("No dossier projections are available.", "None recorded.", "Stale · refresh failed",
                         "Research Bureau data could not be loaded.", 'fetch(endpoint, { cache: "no-store"',
                         'item === null || item === undefined || item === "" ? "—"'):
            self.assertIn(expected, js)

    def test_change_tracker_strict_event_projection_and_private_exclusions(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            sync = root / "sync"
            jobs = root / "jobs"
            sync.mkdir()
            jobs.mkdir()
            valid_id = "11111111-2222-3333-4444-555555555555"
            event = {"component": "Bridge", "result": "SUCCESS", "summary": "Bridge updated labhost.tailnet-example.ts.net labhost:8765 127.0.0.1 11111111-2222-3333-4444-555555555555",
                     "actor": "invented actor", "origin": "private path", "rollback": "delete command",
                     "secret": "must-not-escape"}
            payload = {"status": "DONE", "finished_at": "2026-10-13T04:00:00Z",
                       "result": {"summary": "private task text must-not-escape", "change_event": event},
                       "task_id": "must-not-escape", "session_id": "must-not-escape"}
            (sync / f"{valid_id}.json").write_text(json.dumps(payload))
            excluded = "d5f6905d-6514-4ed8-a869-8d632fb46582"
            (sync / f"{excluded}.json").write_text(json.dumps({**payload, "task_id": excluded}))
            malformed = {**payload, "finished_at": "yesterday"}
            (sync / "22222222-2222-3333-4444-555555555555.json").write_text(json.dumps(malformed))
            job_dir = jobs / "000000000001-fixture"
            job_dir.mkdir()
            (job_dir / "job.json").write_text(json.dumps({"state": "PASS", "finished_at": "2026-10-13T04:01:00+00:00",
                "verification": {"change_event": {"component": "CODE3", "result": "SUCCESS", "summary": "Job evidence verified"}},
                "id": "must-not-escape", "prompt": "must-not-escape"}))

            result = bridge.change_tracker_data(sync, jobs)
            self.assertEqual(result["status"], "verified")
            self.assertEqual(len(result["events"]), 2)
            self.assertEqual({row["source"] for row in result["events"]}, {"Project Sync", "CODE3"})
            row = next(row for row in result["events"] if row["source"] == "Project Sync")
            self.assertEqual(row["actor"], "not recorded")
            self.assertEqual(row["origin"], "not recorded")
            self.assertEqual(row["rollback"], "not recorded")
            self.assertNotIn("task_id", row)
            self.assertNotIn("session_id", row)
            encoded = json.dumps(result)
            for forbidden in ("must-not-escape", excluded, "private path", "delete command", "tailnet000000", "labhost", "127.0.0.1", "11111111-2222-3333-4444-555555555555"):
                self.assertNotIn(forbidden, encoded)
            partial = bridge.change_tracker_data(sync, root / "missing-jobs")
            self.assertEqual(partial["status"], "partial")
            unavailable = bridge.change_tracker_data(root / "missing-sync", root / "missing-jobs")
            self.assertEqual(unavailable["status"], "unavailable")

    def test_change_tracker_bounded_sources_and_genuine_empty_feed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            sync = root / "sync"
            jobs = root / "jobs"
            sync.mkdir()
            jobs.mkdir()
            for index in range(60):
                task_id = f"{index:08x}-2222-3333-4444-555555555555"
                path = sync / f"{task_id}.json"
                result_payload = {"summary": "generic task result; not a change event"}
                if index == 0:
                    result_payload["change_event"] = {"component": "VPS", "result": "SUCCESS", "summary": "Too old for bounded window"}
                path.write_text(json.dumps({"status": "DONE", "finished_at": "2026-10-13T04:00:00Z",
                    "result": result_payload}))
                os.utime(path, ns=(index + 1, index + 1))
            result = bridge.change_tracker_data(sync, jobs)
            self.assertEqual(result["status"], "verified")
            self.assertEqual(result["events"], [])
            self.assertEqual([row["status"] for row in result["sources"]], ["available", "available"])
            self.assertIn("No complete history is claimed", result["coverage_note"])

    def test_change_tracker_fixed_get_endpoint_methods_and_query_do_not_expand(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), bridge.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        original = bridge.change_tracker_data
        expected = {"status": "verified", "events": [], "sources": []}
        bridge.change_tracker_data = lambda: expected
        try:
            for path in ("/api/lab/change-tracker", "/api/lab/change-tracker?path=/etc/passwd"):
                request = urllib.request.Request(base + path, headers={"Origin": bridge.ALLOWED_ORIGIN})
                with urllib.request.urlopen(request, timeout=2) as response:
                    self.assertEqual(json.load(response), expected)
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
            for method in ("HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"):
                request = urllib.request.Request(base + "/api/lab/change-tracker", method=method,
                    data=b"{}" if method in {"POST", "PUT", "PATCH"} else None)
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(request, timeout=2)
                self.assertEqual(caught.exception.code, 405)
                caught.exception.close()
            for path in ("/api/lab/change-tracker/extra", "/api/lab/change-tracker/../project-sync"):
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(base + path, timeout=2)
                self.assertEqual(caught.exception.code, 404)
                caught.exception.close()
            bad_origin = urllib.request.Request(base + "/api/lab/change-tracker", headers={"Origin": "https://example.invalid"})
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(bad_origin, timeout=2)
            self.assertEqual(caught.exception.code, 403)
            caught.exception.close()
        finally:
            bridge.change_tracker_data = original
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_hal_scorecard_aggregation_statuses_timestamps_and_redaction(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            sync = root / "sync"
            jobs = root / "jobs"
            sync.mkdir()
            jobs.mkdir()
            fixtures = [
                ("11111111-2222-3333-4444-555555555555", "DONE", "GO", "2026-10-10T00:00:00Z", "2026-10-10T00:02:00Z"),
                ("22222222-2222-3333-4444-555555555555", "FINISHED", "LGM", "2026-10-11T00:00:00.500Z", "2026-10-11T00:01:00Z"),
                ("33333333-2222-3333-4444-555555555555", "BLOCKED", "LGM", "bad-date", "2026-10-12T00:01:00Z"),
                ("44444444-2222-3333-4444-555555555555", "ACTION_REQUIRED", "NOPE", "2026-10-12T00:00:00Z", None),
                ("55555555-2222-3333-4444-555555555555", "RUNNING", "GO", "2026-10-12T00:00:00Z", None),
                ("66666666-2222-3333-4444-555555555555", ["injection"], "GO", "2026-10-12T00:00:00Z", None),
            ]
            for task_id, status, phase, created, finished in fixtures:
                (sync / f"{task_id}.json").write_text(json.dumps({
                    "status": status, "phase": phase, "created_at": created, "started_at": created,
                    "finished_at": finished, "session_id": "private", "prompt": "private <script>",
                    "result": {"summary": "Completed requested review", "verified": ["x"], "unknown": ["y"]},
                }))
                (sync / f"{task_id}.request.json").write_text(json.dumps({
                    "packet": {"objective": "Review bounded task evidence", "prompt": "private prompt",
                               "session_id": "private session", "constraints": ["private constraint"]}
                }))
            job_id = "000000000123-deadbeef"
            job_dir = jobs / job_id
            job_dir.mkdir()
            (job_dir / "job.json").write_text(json.dumps({
                "state": "PASS", "phase": "GO", "created_at": "2026-10-12T00:00:00+00:00",
                "started_at": "2026-10-12T00:00:10Z", "finished_at": "2026-10-12T00:03:00Z",
                "prompt": "private", "title": "A reviewed CODE3 job", "final_output": "DO_NOT_RETURN_GENERIC_OUTPUT",
                "engineering": {"exit_code": 0},
            }))
            review_dir = jobs / "000000000124-cafebabe"
            review_dir.mkdir()
            (review_dir / "job.json").write_text(json.dumps({"state": "NOT_VERIFIED", "phase": "VERIFY",
                "created_at": "2026-10-12T00:00:00Z"}))
            data = bridge.hal_scorecard_data(sync, jobs)
            self.assertEqual(data["status"], "available")
            self.assertEqual({row["task_id"] for row in data["records"]},
                             {f[0] for f in fixtures} | {job_id, "000000000124-cafebabe"})
            states = {row["task_id"]: row for row in data["records"]}
            self.assertEqual(set(states[fixtures[0][0]]), {"task_id", "label", "outcome", "source", "phase", "status",
                "created_at", "started_at", "finished_at", "turnaround_seconds", "evidence"})
            self.assertEqual(states[fixtures[0][0]]["status"], "DONE")
            self.assertEqual(states[fixtures[1][0]]["status"], "LEGACY_FINISHED")
            self.assertNotEqual(states[fixtures[1][0]]["status"], "DONE")
            self.assertEqual(states[fixtures[2][0]]["status"], "BLOCKED")
            self.assertEqual(states[fixtures[3][0]]["status"], "ACTION_REQUIRED")
            self.assertEqual(states[fixtures[4][0]]["status"], "RUNNING")
            self.assertEqual(states[fixtures[5][0]]["status"], "UNKNOWN")
            self.assertEqual(states[fixtures[2][0]]["created_at"], None)
            self.assertIsNone(states[fixtures[2][0]]["turnaround_seconds"])
            self.assertEqual(states[fixtures[0][0]]["turnaround_seconds"], 120)
            self.assertEqual(states[job_id]["source"], "CODE3")
            self.assertEqual(states[job_id]["evidence"]["exit_code_recorded"], True)
            self.assertEqual(states[job_id]["label"], "A reviewed CODE3 job")
            self.assertEqual(states[job_id]["phase"], "UNKNOWN", "CODE3 phase has no proven GO/LGM mapping")
            self.assertEqual(states[job_id]["outcome"], "Outcome not recorded",
                             "generic final_output and process exit are not a verified product outcome")
            self.assertEqual(states[fixtures[0][0]]["label"], "Review bounded task evidence")
            self.assertEqual(states[fixtures[0][0]]["outcome"], "Verified 1 · Unknown 1 · Completed requested review")
            self.assertEqual(states[fixtures[2][0]]["outcome"], "Blocked · Verified 1 · Unknown 1 · Completed requested review")
            self.assertEqual(states["000000000124-cafebabe"]["label"], "Unnamed task")
            self.assertEqual(states["000000000124-cafebabe"]["status"], "UNKNOWN")
            encoded = json.dumps(data)
            for forbidden in ("private", "<script>", "<img", "onerror", "secret", "DO_NOT_RETURN_GENERIC_OUTPUT"):
                self.assertNotIn(forbidden, encoded)
            self.assertEqual(data["sources"][0]["candidate_count"], 6)
            self.assertEqual(data["sources"][0]["turnaround_count"], 2)

    def test_hal_scorecard_bounded_scan_missing_source_and_bad_dates(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            sync = root / "sync"
            jobs = root / "jobs"
            sync.mkdir()
            jobs.mkdir()
            for index in range(55):
                task_id = f"{index:08x}-2222-3333-4444-555555555555"
                path = sync / f"{task_id}.json"
                path.write_text(json.dumps({"status": "DONE", "phase": "GO", "created_at": "2026-02-30T00:00:00Z"}))
                os.utime(path, ns=(index + 1, index + 1))
            data = bridge.hal_scorecard_data(sync, root / "missing-jobs")
            self.assertEqual(len(data["records"]), 50)
            self.assertEqual(data["sources"][0]["candidate_count"], 55)
            self.assertEqual(data["sources"][0]["omitted_count"], 5)
            self.assertEqual(data["sources"][0]["created_timestamp_count"], 0)
            self.assertEqual(data["sources"][1]["status"], "unavailable")
            self.assertEqual(data["status"], "available")

    def test_hal_scorecard_skips_unapproved_text_without_decoding(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            sync_path = root / "11111111-2222-3333-4444-555555555555.json"
            job_path = root / "job.json"
            sync_path.write_text(json.dumps({"status": "DONE", "created_at": "2026-10-12T00:00:00Z",
                "result": {"summary": "Safe bounded summary", "verified": ["safe count"]},
                "session_id": "DO_NOT_DECODE_SESSION", "request": {"prompt": "DO_NOT_DECODE_PROMPT"}}))
            sync_path.with_name(sync_path.stem + ".request.json").write_text(json.dumps({
                "packet": {"objective": "Safe bounded objective", "prompt": "DO_NOT_DECODE_PACKET_PROMPT",
                           "session_id": "DO_NOT_DECODE_PACKET_SESSION",
                           "constraints": ["DO_NOT_DECODE_PACKET_CONSTRAINT"]}}))
            job_path.write_text(json.dumps({"state": "PASS", "created_at": "2026-10-12T00:00:00Z",
                "prompt": "DO_NOT_DECODE_CODE3_PROMPT", "title": "Allowed CODE3 title",
                "final_output": "DO_NOT_DECODE_RESPONSE", "engineering": {"exit_code": 0}}))
            original = bridge.json.loads
            decoded = []
            def watched(value, *args, **kwargs):
                decoded.append(value if isinstance(value, bytes) else str(value).encode())
                return original(value, *args, **kwargs)
            bridge.json.loads = watched
            try:
                sync = bridge._scorecard_read(sync_path, "project-sync")
                job = bridge._scorecard_read(job_path, "code3")
            finally:
                bridge.json.loads = original
            self.assertEqual(sync["verified_items"], 1)
            self.assertEqual(sync["summary"], "Safe bounded summary")
            self.assertEqual(bridge._scorecard_packet_objective(sync_path), "Safe bounded objective")
            self.assertTrue(job["exit_code_recorded"])
            self.assertEqual(job["title"], "Allowed CODE3 title")
            decoded_bytes = b" ".join(decoded)
            for secret in ("DO_NOT_DECODE_SYNC_RESULT", "DO_NOT_DECODE_SESSION", "DO_NOT_DECODE_PROMPT",
                           "DO_NOT_DECODE_PACKET_PROMPT", "DO_NOT_DECODE_PACKET_SESSION",
                           "DO_NOT_DECODE_PACKET_CONSTRAINT",
                           "DO_NOT_DECODE_CODE3_PROMPT", "DO_NOT_DECODE_RESPONSE",
                           '"prompt"', '"final_output"', '"session_id"', '"constraints"'):
                self.assertNotIn(secret.encode(), decoded_bytes)

    def test_hal_scorecard_packet_objective_nested_allowlist_and_rejections(self):
        with tempfile.TemporaryDirectory() as temp:
            task_path = Path(temp) / "11111111-2222-3333-4444-555555555555.json"
            request_path = task_path.with_name(task_path.stem + ".request.json")
            cases = [
                ('{"packet":{"objective":"A grounded readable objective","prompt":"private"}}',
                 "A grounded readable objective"),
                ('{"packet":{"prompt":"private"}}', None),
                ('{"packet":{"objective":', None),
                ('{"packet":{"objective":{"text":"not scalar"}}}', None),
                ('{"packet":{"objective":["not scalar"]}}', None),
                ('{"objective":"root decoy","packet":{"prompt":"private"}}', None),
                ('{"objective":"root decoy"}', None),
                ('{"packet":{"objective":"session_id=private-value"}}', None),
                ('{"packet":{"objective":"See https://private.invalid/path"}}', None),
            ]
            task_path.write_text("{}")
            for payload, expected in cases:
                request_path.write_text(payload)
                self.assertEqual(bridge._scorecard_packet_objective(task_path), expected, payload)
            request_path.write_text(json.dumps({"packet": {"objective": "x" * 181}}))
            self.assertIsNone(bridge._scorecard_packet_objective(task_path), "oversized objectives are rejected")
            request_path.write_text(json.dumps({"packet": {"objective": "Valid objective"}}))
            request_path.write_bytes(request_path.read_bytes() + b" " * bridge.SCORECARD_FILE_LIMIT)
            self.assertIsNone(bridge._scorecard_packet_objective(task_path), "oversized request files are rejected")

    def test_hal_scorecard_missing_invalid_labels_and_private_text(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); sync = root / "sync"; jobs = root / "jobs"
            sync.mkdir(); jobs.mkdir()
            task_id = "11111111-2222-3333-4444-555555555555"
            task_path = sync / f"{task_id}.json"
            task_path.write_text(json.dumps({"status": "BLOCKED", "phase": "GO", "created_at": "2026-10-12T00:00:00Z",
                "result": {"summary": "Sensitive host labhost.tailnet-example.ts.net"}}))
            (sync / f"{task_id}.request.json").write_text(json.dumps({"objective": ["invalid"], "prompt": "skip"}))
            job_id = "000000000123-deadbeef"; jobdir = jobs / job_id; jobdir.mkdir()
            (jobdir / "job.json").write_text(json.dumps({"state": "NOT_VERIFIED", "phase": "LGM", "title": {"bad": 1},
                "created_at": "2026-10-12T00:00:00Z", "final_output": "not trusted"}))
            data = bridge.hal_scorecard_data(sync, jobs)
            rows = {row["task_id"]: row for row in data["records"]}
            self.assertEqual(rows[task_id]["label"], "Unnamed task")
            self.assertEqual(rows[task_id]["outcome"], "Blocked · Outcome not recorded")
            self.assertEqual(rows[job_id]["label"], "Unnamed task")
            self.assertEqual(rows[job_id]["outcome"], "Outcome not recorded")
            self.assertEqual(rows[job_id]["phase"], "UNKNOWN")
            self.assertNotIn("tailnet000000", json.dumps(data))
            self.assertEqual(len(bridge._scorecard_safe_text("x" * 250)), 180, "allowlisted text is capped")
            self.assertIsNone(bridge._scorecard_safe_text("Open /home/private/data"), "local paths are omitted")

    def test_hal_scorecard_project_sync_summary_display_name_fallback(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); sync = root / "sync"; jobs = root / "jobs"
            sync.mkdir(); jobs.mkdir()
            fixtures = [
                ("11111111-2222-3333-4444-555555555555", "Packet objective wins", "Useful task summary",
                 {"packet": {"objective": "Packet objective wins", "prompt": "private"}}),
                ("22222222-2222-3333-4444-555555555555", "Useful task summary", "Useful task summary", None),
                ("33333333-2222-3333-4444-555555555555", "Unnamed task", "session_id=private-value", None),
                ("44444444-2222-3333-4444-555555555555", "x" * 180, "x" * 200, None),
                ("55555555-2222-3333-4444-555555555555", "Unnamed task",
                 "Sensitive host labhost.tailnet-example.ts.net", None),
                ("66666666-2222-3333-4444-555555555555", "Unnamed task", "password=private-value", None),
                ("77777777-2222-3333-4444-555555555555", '<img src=x onerror="alert(1)">',
                 '<img src=x onerror="alert(1)">', None),
            ]
            for task_id, _, summary, packet in fixtures:
                task_path = sync / f"{task_id}.json"
                task_path.write_text(json.dumps({
                    "status": "BLOCKED", "phase": "GO", "created_at": "2026-10-12T00:00:00Z",
                    "started_at": "2026-10-12T00:00:10Z", "finished_at": "2026-10-12T00:02:00Z",
                    "result": {"summary": summary, "verified": ["one", "two"], "unknown": []},
                    "prompt": "must not be used as a title",
                }))
                if packet is not None:
                    task_path.with_name(task_path.stem + ".request.json").write_text(json.dumps(packet))

            data = bridge.hal_scorecard_data(sync, jobs)
            rows = {row["task_id"]: row for row in data["records"]}
            for task_id, expected_label, _, _ in fixtures:
                self.assertEqual(rows[task_id]["label"], expected_label)
            self.assertEqual(len(rows[fixtures[3][0]]["label"]), 180)
            html_label = rows[fixtures[-1][0]]["label"]
            self.assertEqual(html_label, '<img src=x onerror="alert(1)">')
            round_tripped = {row["task_id"]: row for row in json.loads(json.dumps(data))["records"]}
            self.assertEqual(round_tripped[fixtures[-1][0]]["label"], html_label,
                             "the bridge returns the untrusted value as JSON text")
            self.assertEqual(set(rows[fixtures[1][0]]), {"task_id", "label", "outcome", "source", "phase", "status",
                "created_at", "started_at", "finished_at", "turnaround_seconds", "evidence"})
            self.assertEqual(rows[fixtures[1][0]]["outcome"], "Blocked · Verified 2 · Unknown 0 · Useful task summary")
            self.assertEqual(rows[fixtures[1][0]]["status"], "BLOCKED")
            self.assertEqual(rows[fixtures[1][0]]["created_at"], "2026-10-12T00:00:00Z")
            self.assertEqual(rows[fixtures[1][0]]["started_at"], "2026-10-12T00:00:10Z")
            self.assertEqual(rows[fixtures[1][0]]["finished_at"], "2026-10-12T00:02:00Z")
            self.assertEqual(rows[fixtures[1][0]]["evidence"], {"result_recorded": True,
                "verified_list_recorded": True, "verified_items": 2,
                "unknown_list_recorded": True, "unknown_items": 0})
            self.assertEqual(data["sources"][0]["scan_limit"], 50)

    def test_hal_scorecard_fixed_get_endpoint_methods_and_path_allowlist(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), bridge.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        original = bridge.hal_scorecard_data
        expected = {"records": [], "sources": [], "status": "available"}
        bridge.hal_scorecard_data = lambda: expected
        try:
            for path in ("/api/lab/hal-scorecard", "/api/lab/hal-scorecard?path=/etc/passwd"):
                request = urllib.request.Request(base + path, headers={"Origin": bridge.ALLOWED_ORIGIN})
                with urllib.request.urlopen(request, timeout=2) as response:
                    self.assertEqual(json.load(response), expected)
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    self.assertEqual(response.headers["Access-Control-Allow-Origin"], bridge.ALLOWED_ORIGIN)
            for method in ("HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"):
                request = urllib.request.Request(base + "/api/lab/hal-scorecard", method=method,
                    data=b"{}" if method in {"POST", "PUT", "PATCH"} else None)
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(request, timeout=2)
                self.assertEqual(caught.exception.code, 405)
                caught.exception.close()
            for path in ("/api/lab/hal-scorecard/extra", "/api/lab/hal-scorecard/../project-sync"):
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(base + path, timeout=2)
                self.assertEqual(caught.exception.code, 404)
                caught.exception.close()
            bad_origin = urllib.request.Request(base + "/api/lab/hal-scorecard", headers={"Origin": "https://example.invalid"})
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(bad_origin, timeout=2)
            self.assertEqual(caught.exception.code, 403)
            caught.exception.close()
        finally:
            bridge.hal_scorecard_data = original
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_usage_jobs_fixed_get_endpoint_origin_no_store_and_methods(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), bridge.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        original = bridge.usage_jobs_data
        expected = {"status": "partial", "windows": {}, "agents": {}}
        bridge.usage_jobs_data = lambda: expected
        try:
            request = urllib.request.Request(base + "/api/lab/usage-jobs", headers={"Origin": bridge.ALLOWED_ORIGIN})
            with urllib.request.urlopen(request, timeout=2) as response:
                self.assertEqual(json.load(response), expected)
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(response.headers["Access-Control-Allow-Origin"], bridge.ALLOWED_ORIGIN)
            for method in ("HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"):
                request = urllib.request.Request(base + "/api/lab/usage-jobs", method=method,
                    data=b"{}" if method in {"POST", "PUT", "PATCH"} else None)
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(request, timeout=2)
                self.assertEqual(caught.exception.code, 405)
                caught.exception.close()
            for path in ("/api/lab/usage-jobs/extra", "/api/lab/usage-jobs/../project-sync"):
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(base + path, timeout=2)
                self.assertEqual(caught.exception.code, 404)
                caught.exception.close()
            bad_origin = urllib.request.Request(base + "/api/lab/usage-jobs", headers={"Origin": "https://example.invalid"})
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(bad_origin, timeout=2)
            self.assertEqual(caught.exception.code, 403)
            caught.exception.close()
        finally:
            bridge.usage_jobs_data = original
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    @unittest.skip("excluded Research Bureau prompt is not part of the release extract")
    def test_manual_commissioning_policy_spawns_distinct_children(self):
        prompt_path = Path("/opt/lab/.openclaw/workspace/projects/autonomous-research-bureau-v0/RESEARCH_AGENT_PROMPT.md")
        prompt = prompt_path.read_text(encoding="utf-8")
        for required in ("sessions_spawn", 'agentId: "research-analysis-agent"', "fresh isolated child session",
                         "distinct child identity", "sessions_send", "sessions_turn", "research-analysis-agent:main",
                         "new isolated child"):
            self.assertIn(required, prompt)
        first = research_spawn_policy({"asset": "fixture-A", "question": "one"}, "child-session-fixture-001")
        second = research_spawn_policy({"asset": "fixture-B", "question": "two"}, "child-session-fixture-002")
        self.assertNotEqual(first["session_id"], second["session_id"])
        self.assertEqual((first["tool"], first["agent_id"]), (second["tool"], second["agent_id"]))
        with self.assertRaises(ValueError):
            research_spawn_policy({"task": "fixture"}, "agent:research-analysis-agent:main", tool="sessions_send",
                                  target="agent:research-analysis-agent:main")
        with self.assertRaises(ValueError):
            research_spawn_policy({"task": "fixture"}, "old-child", reused=True)


if __name__ == "__main__":
    unittest.main()
