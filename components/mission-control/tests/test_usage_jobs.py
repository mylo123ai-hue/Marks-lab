import ctypes
import ctypes.util
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

import usage_jobs as uj
from unittest import mock


def zstd_compress(data):
    lib = ctypes.CDLL(ctypes.util.find_library("zstd"))
    lib.ZSTD_compressBound.argtypes = [ctypes.c_size_t]
    lib.ZSTD_compressBound.restype = ctypes.c_size_t
    lib.ZSTD_compress.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    lib.ZSTD_compress.restype = ctypes.c_size_t
    target = ctypes.create_string_buffer(lib.ZSTD_compressBound(len(data)))
    src = ctypes.create_string_buffer(data)
    size = lib.ZSTD_compress(target, len(target), src, len(data), 2)
    return target.raw[:size]


def event(event_id, timestamp, usage_marker=True, usage=None, numeric_time=False):
    stamp = int(datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp() * 1000) if numeric_time else timestamp
    message = {"role": "assistant", "timestamp": stamp, "provider": "openrouter", "model": "fixture/model"}
    if usage_marker:
        message["usage"] = usage or {"input": 100, "output": 10, "cacheRead": 20, "cacheWrite": 3,
                                    "cost": {"total": 0.02, "totalOrigin": "fixture-runtime"}}
    return {"type": "message", "id": event_id, "timestamp": stamp, "message": message}


def fixture_agent_db(path, now):
    conn = sqlite3.connect(path)
    conn.executescript("""
    CREATE TABLE session_nodes(session_key TEXT,status TEXT,current_session_id TEXT);
    CREATE TABLE session_windows(session_id TEXT PRIMARY KEY,session_key TEXT,updated_at INTEGER);
    CREATE TABLE session_transcript_active_events(session_id TEXT,event_seq INTEGER);
    CREATE TABLE transcript_events(session_id TEXT,seq INTEGER,event_json TEXT,event_zstd BLOB,event_utf8_bytes INTEGER,PRIMARY KEY(session_id,seq));
    CREATE TABLE session_transcript_archives(session_id TEXT,generation TEXT,archive_blob BLOB,encoding TEXT,created_at INTEGER);
    """)
    cutoff_ms = int(now.timestamp() * 1000)
    conn.execute("INSERT INTO session_nodes VALUES('agent:main:project-sync:session-fixture','running','session-fixture')")
    conn.execute("INSERT INTO session_windows VALUES('session-fixture','agent:main:project-sync:session-fixture',?)", (cutoff_ms,))
    missing_id = event("event-no-id", "2026-10-11T03:00:00Z")
    missing_id.pop("id")
    rows = [event("event-a", "2026-10-13T03:00:00Z"),
            event("event-b", "2026-10-05T03:00:00Z", usage={"input": 200, "output": 20, "cacheRead": 0,
                                                             "cost": {"total": 0, "totalOrigin": "reported-zero"}}, numeric_time=True),
            event("event-missing", "2026-10-12T03:00:00Z", usage_marker=False), missing_id]
    for seq, obj in enumerate(rows, 1):
        raw = json.dumps(obj).encode()
        if seq == 2:
            conn.execute("INSERT INTO transcript_events VALUES(?,?,?,?,?)", ("session-fixture", seq, None, zstd_compress(raw), len(raw)))
        else:
            conn.execute("INSERT INTO transcript_events VALUES(?,?,?,?,?)", ("session-fixture", seq, raw.decode(), None, len(raw)))
        conn.execute("INSERT INTO session_transcript_active_events VALUES(?,?)", ("session-fixture", seq))
    # event-a repeats in the retained archive and must be counted once; event-c is archive-only.
    archive_events = [rows[0], event("event-c", "2026-10-10T03:00:00Z", usage={"input": 40, "output": 5,
                    "cacheRead": 0, "cacheWrite": 0})]
    archive = b"\n".join(json.dumps(e).encode() for e in archive_events)
    conn.execute("INSERT INTO session_transcript_archives VALUES(?,?,?,?,?)",
                 ("session-fixture", "generation-1", zstd_compress(archive), "zstd", cutoff_ms))
    conn.commit(); conn.close()


class UsageJobsTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 10, 13, 12, tzinfo=timezone.utc)

    def test_compressed_active_archive_dedup_and_utc_windows(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "agent.sqlite"
            fixture_agent_db(db, self.now)
            source, windows = uj.scan_agent_usage("main", db, self.now)
            self.assertEqual(windows["today"]["events"], 1)
            self.assertEqual(windows["today"]["input"], 100)
            self.assertEqual(windows["7d"]["events"], 2)
            self.assertEqual(windows["7d"]["input"], 140)
            self.assertEqual(windows["30d"]["events"], 3)
            self.assertEqual(windows["30d"]["input"], 340)
            self.assertEqual(windows["30d"]["output"], 35)
            self.assertEqual(windows["30d"]["cache_read"], 20)
            self.assertEqual(source["missing_usage_events"], 2)
            self.assertEqual(source["missing_event_identity"], 1)
            self.assertEqual(source["status"], "partial")
            self.assertEqual(source["session_keys"]["session-fixture"], "agent:main:project-sync:session-fixture")

    def test_project_sync_requires_exact_session_key(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); task_id = "11111111-2222-3333-4444-555555555555"
            (root / f"{task_id}.json").write_text(json.dumps({"task_id": task_id, "session_id": "s-1", "status": "DONE",
                "created_at": "2026-10-13T10:00:00Z", "started_at": "2026-10-13T10:00:01Z", "finished_at": "2026-10-13T10:01:00Z",
                "prompt": "must not be returned", "error": "private text"}))
            usage = {"events": 2, "input": 10, "output": 5, "cache_read": 0, "cache_write": 0}
            # The task suffix is a canonical key component; the usage map uses
            # the unrelated SQLite internal session id.
            linked = uj._project_sync({"main": {"sqlite-internal-99": "agent:main:project-sync:s-1"}},
                                      {"main": {"sqlite-internal-99": usage}}, root, now=self.now)
            self.assertEqual(linked["linked_count"], 1)
            self.assertEqual(linked["tasks"][0]["usage"], usage)
            self.assertEqual(linked["tasks"][0]["session_key"], "agent:main:project-sync:s-1")
            self.assertEqual(linked["windows"]["today"]["total"], 1)
            self.assertEqual(linked["windows"]["today"]["status_counts"], {"completed": 1})
            self.assertNotIn("must not", json.dumps(linked))
            wrong = uj._project_sync({"main": {"s-1": "agent:main:other:s-1"}}, {"main": {"s-1": usage}}, root,
                                     now=self.now)
            self.assertEqual(wrong["unlinked_count"], 1)
            self.assertEqual(wrong["tasks"][0]["usage_link"], "UNKNOWN")
            self.assertIsNone(wrong["tasks"][0]["usage"])

    def test_code3_job_usage_once_group_links_and_selected_window_counts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "jobs"; root.mkdir(); controllers = Path(temp) / "brute-force-runs"; controllers.mkdir()
            (controllers / "controller-fixture.json").write_text(json.dumps({"run_id": "controller-fixture", "status": "running",
                                                                              "spec": {"prompt": "must not leak"}}))
            for jid, state, usage in [("20261013T120000000000Z-abcdef12", "PASS", {"total_tokens": 130, "cached_input": 100,
                    "uncached_input": 20, "output_tokens": 10, "attempts": [{"total_tokens": 900}]}),
                    ("20261013T120001000000Z-acde1234", "BLOCKED", None)]:
                folder = root / jid; folder.mkdir()
                record = {"id": jid, "title": "Private prompt must not appear", "state": state, "usage": usage,
                          "created_at": "2026-10-13T11:00:00Z", "started_at": "2026-10-13T11:00:01Z"}
                if state == "PASS": record.update(source="brute_force", brute_force_run_id="controller-fixture", brute_force_pass=3)
                (folder / "job.json").write_text(json.dumps(record))
            data = uj._code3(root, controllers, now=self.now)
            self.assertEqual(data["job_count"], 2)
            self.assertEqual(data["controller_group_count"], 1, "controller grouping file is reported separately, not added as a job")
            self.assertEqual(data["job_windows"]["today"]["total"], 2)
            self.assertEqual(data["job_windows"]["today"]["status_counts"], {"completed": 1, "blocked": 1})
            linked = next(row for row in data["jobs"] if row["status"] == "completed")
            self.assertEqual((linked["controller_run_id"], linked["brute_force_pass"], linked["controller_status"]),
                             ("controller-fixture", 3, "running"))
            self.assertEqual(data["status_counts"], {"completed": 1, "blocked": 1})
            self.assertEqual(data["usage"]["events"], 1)
            self.assertEqual(data["usage"]["input"], 20)
            self.assertEqual(data["usage"]["cache_read"], 100)
            self.assertEqual(data["usage"]["output"], 10)
            self.assertEqual(data["usage"]["reported_total_tokens"], 130)
            self.assertEqual(data["total_reconciliation_mismatches"], 0)
            self.assertEqual(data["windows"]["today"]["reported_total_tokens"], 130)
            self.assertEqual(data["missing_usage_jobs"], 1)
            self.assertNotIn("Private prompt", json.dumps(data))
            self.assertNotIn("must not leak", json.dumps(data))

    def test_lab_recorded_total_combines_agent_and_code3_once_by_window_and_model(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "jobs"; root.mkdir()
            folder = root / "job-fixture"; folder.mkdir()
            (folder / "job.json").write_text(json.dumps({
                "id": "job-fixture", "state": "PASS", "model": "fixture/code3-model",
                "created_at": "2026-10-13T11:00:00Z",
                "usage": {"total_tokens": 35, "cached_input": 20, "uncached_input": 10,
                          "output_tokens": 5, "attempts": [{"total_tokens": 999}]}
            }))

            agent_metric = {"events": 1, "input": 100, "output": 10, "cache_read": 4,
                            "cache_write": 2, "runtime_cost": 0.0, "runtime_cost_events": 0,
                            "runtime_cost_zero_events": 0}
            agent_windows = {name: dict(agent_metric) for name in ("today", "7d", "30d")}
            agent_windows["7d"]["input"] = 120
            agent_windows["30d"]["input"] = 140

            def fake_agent(agent_id, db_path, now):
                source = {"agent": agent_id, "label": uj.AGENTS[agent_id], "status": "complete",
                          "session_keys": {}, "session_usage": {}, "daily": {}, "models": [],
                          "running_sessions": 0}
                return source, agent_windows if agent_id == "main" else {
                    name: uj._metric_bucket() for name in ("today", "7d", "30d")}

            complete = {"status": "complete", "coverage": "fixture", "observations": []}
            with mock.patch.object(uj, "AGENT_DB", {"main": Path("fixture.sqlite")}), \
                 mock.patch.object(uj, "scan_agent_usage", side_effect=fake_agent), \
                 mock.patch.object(uj, "_code3", return_value=uj._code3(root, Path(temp) / "controllers", now=self.now)), \
                 mock.patch.object(uj, "_project_sync", return_value={"status": "complete", "tasks": []}), \
                 mock.patch.object(uj, "_native", return_value={"status": "complete", "executions": [], "definition_rows": []}), \
                 mock.patch.object(uj, "_provider_balances", return_value=complete):
                data = uj.build_usage_jobs(self.now)
            self.assertEqual(data["agent_windows"]["today"]["input"] + data["agent_windows"]["today"]["output"] +
                             data["agent_windows"]["today"]["cache_read"] + data["agent_windows"]["today"]["cache_write"], 116)
            lab = data["lab_windows"]["today"]
            self.assertEqual(lab["input"] + lab["output"] + lab["cache_read"] + lab["cache_write"], 151)
            self.assertEqual((lab["input"], lab["output"], lab["cache_read"], lab["cache_write"]), (110, 15, 24, 2))
            self.assertEqual(lab["missing_cache_write"], 1, "CODE3 cache-write remains unknown, so total is a lower bound")
            self.assertNotIn("runtime_cost", lab, "Lab token subtotal must not turn CODE3's unknown cost into zero")
            self.assertEqual(data["lab_windows"]["7d"]["input"] + data["lab_windows"]["7d"]["output"] +
                             data["lab_windows"]["7d"]["cache_read"] + data["lab_windows"]["7d"]["cache_write"], 171)
            code3_model = next(row for row in data["models"] if row["agent"] == "CODE3")
            self.assertEqual(code3_model["model"], "fixture/code3-model")
            self.assertEqual(code3_model["provider"], "UNKNOWN / unverified")
            self.assertEqual(code3_model["windows"]["today"]["reported_total_tokens"], 35)
            self.assertEqual(code3_model["windows"]["today"]["input"] + code3_model["windows"]["today"]["output"] +
                             code3_model["windows"]["today"]["cache_read"], 35)
            self.assertEqual(code3_model["windows"]["today"].get("total_reconciliation_mismatches", 0), 0)

    def test_native_receipt_task_dedup_and_outcomes(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "openclaw.sqlite"
            conn = sqlite3.connect(db)
            conn.executescript("""
            CREATE TABLE cron_jobs(job_id TEXT,name TEXT,enabled INTEGER,owner_agent_id TEXT,agent_id TEXT);
            CREATE TABLE cron_run_receipts(receipt_id TEXT,job_id TEXT,agent_id TEXT,request_run_id TEXT,status TEXT,started_at_ms INTEGER,finished_at_ms INTEGER);
            CREATE TABLE task_runs(task_id TEXT,runtime TEXT,task_kind TEXT,source_id TEXT,requester_session_key TEXT,owner_key TEXT,child_session_key TEXT,parent_flow_id TEXT,parent_task_id TEXT,agent_id TEXT,requester_agent_id TEXT,run_id TEXT,status TEXT,created_at INTEGER,started_at INTEGER,ended_at INTEGER);
            CREATE TABLE flow_runs(status TEXT);
            """)
            conn.execute("INSERT INTO cron_jobs VALUES('j1','daily',1,'main','main')")
            start = int(self.now.timestamp()*1000); finish = start+3000
            conn.execute("INSERT INTO cron_run_receipts VALUES('r1','j1','main','request-r1','ok',?,?)", (start,finish))
            conn.execute("INSERT INTO task_runs VALUES('t1','cron','automation_run','j1','','',NULL,NULL,NULL,'main',NULL,'cron:j1:r1','failed',?,?,?)", (start,start,finish))
            conn.execute("INSERT INTO task_runs VALUES('t2','task','run',NULL,'','',NULL,'flow-x','parent-x','neural',NULL,'run-2','blocked',?,?,NULL)", (start+10,start+20))
            conn.execute("INSERT INTO flow_runs VALUES('succeeded')"); conn.commit(); conn.close()
            data = uj._native(db, now=self.now)
            self.assertEqual(data["definitions"], {"total": 1, "enabled": 1, "disabled": 0})
            self.assertEqual(data["execution_total"], 2)
            self.assertEqual(data["execution_counts"]["completed"], 1)
            self.assertEqual(data["execution_counts"]["blocked"], 1)
            self.assertEqual(data["job_windows"]["today"]["total"], 2)
            self.assertEqual(data["job_windows"]["today"]["status_counts"], {"completed": 1, "blocked": 1})
            self.assertEqual(data["flow_rows"]["total"], 1)
            self.assertEqual(sum(1 for row in data["executions"] if row["receipt_id"] == "r1"), 1)
            self.assertEqual(data["executions"][0]["parent_flow_id"], "flow-x")

    def test_expensive_scan_is_single_flight_background_and_memory_only(self):
        self.assertEqual(uj.CACHE_TTL_SECONDS, 60, "usage/jobs snapshots expire after 60 seconds")
        original_cache, original_at, original_building = uj._cache, uj._cache_at, uj._building
        done = threading.Event(); calls = []
        def slow_build():
            calls.append(1); time.sleep(0.12); done.set()
            return {"status": "complete", "observed_at": "2026-10-13T12:00:00Z", "windows": {}, "agents": {}}
        try:
            uj._cache = None; uj._cache_at = 0; uj._building = False
            with mock.patch.object(uj, "build_usage_jobs", side_effect=slow_build):
                before = time.monotonic(); first = uj.usage_jobs_data(); elapsed = time.monotonic() - before
                second = uj.usage_jobs_data()
                self.assertLess(elapsed, 0.08)
                self.assertEqual(first["status"], "loading")
                self.assertTrue(second["refreshing"])
                time.sleep(0.02)
                self.assertEqual(len(calls), 1)
                self.assertTrue(done.wait(1))
                time.sleep(0.02)
                self.assertEqual(uj.usage_jobs_data()["status"], "complete")
                self.assertEqual(len(calls), 1)
        finally:
            uj._cache, uj._cache_at, uj._building = original_cache, original_at, original_building

    def test_provider_balance_observations_are_latest_sanitized_and_not_billing(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "balances.jsonl"
            rows = [
                {"ts": "2026-10-12T12:00:00Z", "provider": "openrouter", "metric": "credits", "currency": "USD",
                 "remaining": 1.5, "total_usage": 4.0, "is_available": True},
                {"ts": "2026-10-13T12:00:00Z", "provider": "openrouter", "metric": "error", "http": 401,
                 "error": "private API key must never be included", "is_available": False},
                {"ts": "2026-10-13T11:00:00Z", "provider": "deepseek", "metric": "total_balance", "currency": "USD",
                 "value": 3.22, "is_available": True},
            ]
            path.write_text("\n".join(json.dumps(row) for row in rows))
            data = uj._provider_balances(path)
            observations = {row["provider"]: row for row in data["observations"]}
            self.assertEqual(observations["openrouter"]["status"], "unavailable")
            self.assertNotIn("remaining", observations["openrouter"])
            self.assertEqual(observations["deepseek"]["balance"], 3.22)
            self.assertNotIn("private API key", json.dumps(data))
            self.assertIn("not billing-ledger", data["coverage"])

    def test_native_terminal_status_mapping_preserves_timeout_and_skip(self):
        self.assertEqual(uj._status("timed_out"), "failed")
        self.assertEqual(uj._status("skipped"), "skipped")
        self.assertEqual(uj._status("interrupted"), "cancelled")
        self.assertEqual(uj._status("needs_review"), "review_required")


if __name__ == "__main__":
    unittest.main()
