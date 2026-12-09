"""Focused timeout/reconciliation tests for the durable HAL PROJECT SYNC worker."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from types import SimpleNamespace

import hal_project_sync as sync


TASK_ID = "e8c4f1a7-6b32-4d95-a280-7c5e9f36b124"
DONE = {"task_status": "DONE", "summary": "verified", "verified": ["ok"],
        "unknown": [], "recommendation": None, "next_action": None}
CODE3_FAILED = {"task_status": "BLOCKED", "summary": "CODE3 reported FAIL", "verified": [],
                "unknown": ["engineering failed"], "recommendation": None,
                "next_action": "inspect CODE3 handoff"}


class LongCode3TimeoutTests(unittest.TestCase):
    PREVIOUS_OUTER_BUDGET_SECONDS = 630
    SIMULATED_LONG_CODE3_RUNTIME_SECONDS = 1800

    def run_worker(self, response_or_error):
        root = Path(tempfile.mkdtemp())
        task = {"schema_version": 1, "task_id": TASK_ID, "phase": "LGM",
                "status": "RUNNING", "created_at": "now", "started_at": "now",
                "finished_at": None, "session_id": "6922b09b-5d5f-4be9-8e1e-cba8cae7a5c1",
                "result": None, "error": None, "notification_status": "NOT_ATTEMPTED"}
        sync.atomic_json(sync.task_path(TASK_ID, root), task)
        request = {"packet": {"task_id": TASK_ID, "scope": "bounded"},
                   "phase": "LGM", "authorized_scope": "bounded"}
        sync.atomic_json(sync.request_path(TASK_ID, root), request)
        calls = []

        def runner(command, **kwargs):
            calls.append((command, kwargs))
            if isinstance(response_or_error, Exception):
                raise response_or_error
            return SimpleNamespace(returncode=0,
                                   stdout=json.dumps({"result": {"payloads": [
                                       {"text": json.dumps(response_or_error)}]}}))

        result = sync.run_worker(TASK_ID, root=root, runner=runner,
                                 notifier=lambda _ident, status: "SENT")
        return result, calls

    def test_long_engineering_window_reconciles_success_without_false_block(self):
        result, calls = self.run_worker(DONE)  # models a 20+ minute job completing within the budget
        command, kwargs = calls[0]
        self.assertEqual(result["status"], "DONE")
        self.assertGreater(self.SIMULATED_LONG_CODE3_RUNTIME_SECONDS,
                           self.PREVIOUS_OUTER_BUDGET_SECONDS)
        self.assertLess(self.SIMULATED_LONG_CODE3_RUNTIME_SECONDS, kwargs["timeout"])
        self.assertIn(["--timeout", "3600"], [command[i:i + 2] for i in range(len(command) - 1)])
        self.assertEqual(kwargs["timeout"], 3630)

    def test_normal_short_success_is_done(self):
        result, _ = self.run_worker(DONE)
        self.assertEqual(result["status"], "DONE")
        self.assertIsNone(result["error"])

    def test_explicit_code3_failure_remains_blocked(self):
        result, _ = self.run_worker(CODE3_FAILED)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["result"]["summary"], "CODE3 reported FAIL")

    def test_malformed_hal_terminal_result_remains_blocked(self):
        result, _ = self.run_worker({"task_status": "DONE"})
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["result"]["unknown"],
                         ["HAL response did not provide a valid structured terminal result."])

    def test_genuine_hal_timeout_fails_closed(self):
        result, _ = self.run_worker(subprocess.TimeoutExpired("openclaw", 3630))
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("timed out", result["error"])


class ChildTerminalReconciliationTests(unittest.TestCase):
    CHILD_KEY = "agent:research-analysis-agent:subagent:3c05f99d-57a7-4ec7-991f-1a6568ba962d"
    CHILD_RUN_ID = "ab573db4-d80e-4d1d-9ae2-d8952d249220"

    def run_child_worker(self, parent_final, child_reply="{\"research\":\"useful result\"}", *,
                         bad_wait=False, children=None, wait_results=None):
        root = Path(tempfile.mkdtemp())
        task = {"schema_version": 1, "task_id": TASK_ID, "phase": "LGM",
                "status": "RUNNING", "created_at": "now", "started_at": "now",
                "finished_at": None, "session_id": "6922b09b-5d5f-4be9-8e1e-cba8cae7a5c1",
                "result": None, "error": None, "notification_status": "NOT_ATTEMPTED"}
        sync.atomic_json(sync.task_path(TASK_ID, root), task)
        sync.atomic_json(sync.request_path(TASK_ID, root),
                         {"packet": {"task_id": TASK_ID, "scope": "bounded"},
                          "phase": "LGM", "authorized_scope": "bounded"})
        calls = []
        continuation_inputs = []
        if children is None:
            children = [{"childSessionKey": self.CHILD_KEY, "runId": self.CHILD_RUN_ID,
                         "expectsCompletionMessage": True}]
        initial = {"result": {"acceptedSessionSpawns": children,
            "meta": {"livenessState": "paused"}}}

        def runner(command, **kwargs):
            calls.append((command, kwargs))
            if len(calls) == 1:
                value = initial
            elif "agent.wait" in command:
                params = json.loads(command[command.index("--params") + 1])
                run_index = next(i for i, child in enumerate(children)
                                 if child.get("runId") == params["runId"])
                if wait_results is not None:
                    value = wait_results[run_index]
                elif bad_wait:
                    value = {"runId": params["runId"], "status": "timeout"}
                else:
                    reply = child_reply if len(children) == 1 else f"reply for {params['runId']}"
                    value = {"runId": params["runId"], "status": "ok",
                             "terminalReply": {"disposition": "visible", "text": reply}}
            else:
                message_file = command[command.index("--message-file") + 1]
                continuation_inputs.append(Path(message_file).read_text(encoding="utf-8"))
                value = {"result": {"payloads": [{"text": json.dumps(parent_final)}]}}
            return SimpleNamespace(returncode=0, stdout=json.dumps(value))

        result = sync.run_worker(TASK_ID, root=root, runner=runner,
                                 notifier=lambda _ident, status: "SENT")
        artifact = json.loads(sync.artifact_path(TASK_ID, root).read_text()) if sync.artifact_path(TASK_ID, root).exists() else None
        return result, calls, artifact, continuation_inputs

    def test_child_completion_is_waited_for_and_preserved_in_parent_done(self):
        child = '{"schema":"arb-research-result/1","status":"partial","claims":["verified evidence"]}'
        parent = {**DONE, "summary": "Research result reviewed and incorporated.",
                  "verified": ["Child result: verified evidence"]}
        result, calls, artifact, continuation_inputs = self.run_child_worker(parent, child)
        self.assertEqual(result["status"], "DONE")
        self.assertEqual(len(calls), 3)
        self.assertIn("agent.wait", calls[1][0])
        self.assertEqual(len(continuation_inputs), 1)
        self.assertIn(child, continuation_inputs[0])
        self.assertEqual(calls[0][0][calls[0][0].index("--session-key") + 1],
                         calls[2][0][calls[2][0].index("--session-key") + 1])
        self.assertEqual(artifact["content"]["child_completion"]["terminalReply"]["text"], child)
        self.assertEqual(artifact["content"]["final_parent_response"]["result"]["payloads"][0]["text"],
                         json.dumps(parent))

    def test_child_path_propagates_parent_blocked(self):
        result, _, _, _ = self.run_child_worker(CODE3_FAILED)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["result"]["summary"], "CODE3 reported FAIL")

    def test_child_path_propagates_parent_action_required(self):
        action = {**DONE, "task_status": "ACTION_REQUIRED", "summary": "Owner decision needed."}
        result, _, _, _ = self.run_child_worker(action)
        self.assertEqual(result["status"], "ACTION_REQUIRED")
        self.assertEqual(result["result"]["summary"], "Owner decision needed.")

    def test_child_blocked_terminal_is_continuation_input_and_parent_status_is_preserved(self):
        child = {"task_status": "BLOCKED", "summary": "Child needs a source document.",
                 "verified": [], "unknown": ["source document unavailable"],
                 "recommendation": "provide source document", "next_action": "retry research"}
        parent = {**child, "summary": "Research is blocked pending the source document."}
        child_text = json.dumps(child)
        result, _, _, continuation_inputs = self.run_child_worker(parent, child_text)
        self.assertIn(child_text, continuation_inputs[0])
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["result"]["summary"], parent["summary"])
        self.assertEqual(result["result"]["unknown"], parent["unknown"])
        self.assertEqual(result["result"]["recommendation"], parent["recommendation"])
        self.assertEqual(result["result"]["next_action"], parent["next_action"])

    def test_child_action_required_terminal_is_continuation_input_and_parent_status_is_preserved(self):
        child = {"task_status": "ACTION_REQUIRED", "summary": "Child needs an owner choice.",
                 "verified": ["two viable options found"], "unknown": ["owner preference"],
                 "recommendation": "choose an option", "next_action": "request owner decision"}
        parent = {**child, "summary": "Owner decision required to continue."}
        child_text = json.dumps(child)
        result, _, _, continuation_inputs = self.run_child_worker(parent, child_text)
        self.assertIn(child_text, continuation_inputs[0])
        self.assertEqual(result["status"], "ACTION_REQUIRED")
        self.assertEqual(result["result"]["summary"], parent["summary"])
        self.assertEqual(result["result"]["verified"], parent["verified"])
        self.assertEqual(result["result"]["unknown"], parent["unknown"])
        self.assertEqual(result["result"]["recommendation"], parent["recommendation"])
        self.assertEqual(result["result"]["next_action"], parent["next_action"])

    def test_missing_child_completion_fails_closed(self):
        result, calls, artifact, _ = self.run_child_worker(DONE, bad_wait=True)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("research child", result["error"])
        self.assertIn("HAL reported an unsuccessful agent result", result["error"])
        self.assertEqual(len(calls), 2)
        self.assertIsNone(artifact)

    def test_two_fresh_children_are_reconciled_once_in_one_parent_continuation(self):
        child_key_2 = "agent:research-analysis-agent:subagent:019b55de-49df-4019-91ea-6816e7ff5c45"
        child_run_2 = "db3e7555-41a4-4adb-91d6-2cd61b56af60"
        children = [
            {"childSessionKey": self.CHILD_KEY, "runId": self.CHILD_RUN_ID},
            {"childSessionKey": child_key_2, "runId": child_run_2},
        ]
        blocked = {"task_status": "BLOCKED", "summary": "One source was unavailable.",
                   "verified": [], "unknown": ["source unavailable"],
                   "recommendation": None, "next_action": None}
        malformed = "not JSON: child could not produce its contracted report"
        waits = [
            {"runId": self.CHILD_RUN_ID, "status": "ok",
             "terminalReply": {"disposition": "visible", "text": json.dumps(blocked)}},
            {"runId": child_run_2, "status": "ok",
             "terminalReply": {"disposition": "visible", "text": malformed}},
        ]
        parent = {**DONE, "summary": "Both child outcomes were reviewed as task evidence."}
        result, calls, artifact, continuations = self.run_child_worker(
            parent, children=children, wait_results=waits)
        self.assertEqual(result["status"], "DONE")
        self.assertEqual(len(calls), 4)
        wait_calls = [call for call in calls if "agent.wait" in call[0]]
        waited = [json.loads(call[0][call[0].index("--params") + 1])["runId"]
                  for call in wait_calls]
        self.assertEqual(waited, [self.CHILD_RUN_ID, child_run_2])
        self.assertEqual(len(continuations), 1)
        self.assertIn(json.dumps(blocked), continuations[0])
        self.assertIn(malformed, continuations[0])
        self.assertIn(self.CHILD_KEY, continuations[0])
        self.assertIn(child_key_2, continuations[0])
        self.assertEqual(calls[0][0][calls[0][0].index("--session-key") + 1],
                         calls[-1][0][calls[-1][0].index("--session-key") + 1])
        self.assertEqual(len(artifact["content"]["child_completion"]), 2)
        self.assertEqual(artifact["content"]["final_parent_response"]["result"]["payloads"][0]["text"],
                         json.dumps(parent))

    def test_duplicate_or_invalid_child_metadata_fails_closed_before_waiting(self):
        duplicate_run = [
            {"childSessionKey": self.CHILD_KEY, "runId": self.CHILD_RUN_ID},
            {"childSessionKey": "agent:research-analysis-agent:subagent:other", "runId": self.CHILD_RUN_ID},
        ]
        duplicate_key = [
            {"childSessionKey": self.CHILD_KEY, "runId": self.CHILD_RUN_ID},
            {"childSessionKey": self.CHILD_KEY, "runId": "another-fresh-run"},
        ]
        invalid_key = [{"childSessionKey": "agent:other:child", "runId": "fresh-run"}]
        for children, expected in ((duplicate_run, "duplicate runId"),
                                   (duplicate_key, "invalid or duplicate childSessionKey"),
                                   (invalid_key, "invalid or duplicate childSessionKey")):
            with self.subTest(expected=expected):
                result, calls, artifact, _ = self.run_child_worker(DONE, children=children)
                self.assertEqual(result["status"], "BLOCKED")
                self.assertIn(expected, result["error"])
                self.assertEqual(len(calls), 1)
                self.assertIsNone(artifact)

    def test_missing_second_child_reply_fails_closed_after_one_wait_per_child(self):
        child_key_2 = "agent:research-analysis-agent:subagent:019b55de-49df-4019-91ea-6816e7ff5c45"
        child_run_2 = "db3e7555-41a4-4adb-91d6-2cd61b56af60"
        children = [
            {"childSessionKey": self.CHILD_KEY, "runId": self.CHILD_RUN_ID},
            {"childSessionKey": child_key_2, "runId": child_run_2},
        ]
        waits = [
            {"runId": self.CHILD_RUN_ID, "status": "ok", "replyText": "first child done"},
            {"runId": child_run_2, "status": "timeout"},
        ]
        result, calls, artifact, continuations = self.run_child_worker(
            DONE, children=children, wait_results=waits)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn(child_run_2, result["error"])
        self.assertIn("wait failed", result["error"])
        self.assertEqual(len([call for call in calls if "agent.wait" in call[0]]), 2)
        self.assertEqual(continuations, [])
        self.assertIsNone(artifact)

    def test_malformed_parent_after_child_completion_fails_closed(self):
        result, _, _, _ = self.run_child_worker({"task_status": "DONE"})
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["result"]["unknown"],
                         ["HAL response did not provide a valid structured terminal result."])

    def test_non_child_parent_response_keeps_single_invocation_path(self):
        result, calls = LongCode3TimeoutTests().run_worker(DONE)
        self.assertEqual(result["status"], "DONE")
        self.assertEqual(len(calls), 1)


class DurableSubmitWorkerIntegrationTests(unittest.TestCase):
    def packet(self, task_id):
        return {"schema_version": 1, "task_id": task_id,
                "objective": "Verify the one-shot worker path.",
                "scope": "Temporary test fixture only.",
                "constraints": ["No external execution."], "evidence_refs": [],
                "requested_action": "Return a deterministic structured result.",
                "acceptance_criteria": "The durable task reaches DONE."}

    @staticmethod
    def successful_runner(calls):
        def runner(command, **kwargs):
            calls.append((command, kwargs))
            envelope = {"result": {"payloads": [{"text": json.dumps(DONE)}]}}
            return SimpleNamespace(returncode=0, stdout=json.dumps(envelope))
        return runner

    def test_submit_worker_reconcile_commits_done_before_consuming_request(self):
        with tempfile.TemporaryDirectory() as temp_root:
            root = Path(temp_root)
            task_id = str(sync.uuid.uuid4())
            packet = self.packet(task_id)
            calls = []
            launch_calls = []
            notifier_observations = []
            runner = self.successful_runner(calls)

            def silent_notifier(ident, status):
                record = sync.read_task(ident, root)
                request_exists = sync.request_path(ident, root).exists()
                notifier_observations.append((record, status, request_exists))
                return "SENT"

            def fake_launcher(ident):
                launch_calls.append(ident)
                submitted = sync.read_task(ident, root)
                self.assertEqual(submitted["status"], "RUNNING")
                self.assertTrue(sync.request_path(ident, root).exists())
                worker_result = sync.run_worker(
                    ident, root=root, runner=runner, notifier=silent_notifier)
                self.assertEqual(worker_result["status"], "DONE")

            submitted = sync.submit(packet, "GO", root=root, launcher=fake_launcher)
            retrieved = sync.read_task(task_id, root)

            self.assertEqual(submitted["status"], "RUNNING")
            self.assertEqual(retrieved["status"], "DONE")
            self.assertEqual(retrieved["result"]["summary"], DONE["summary"])
            self.assertEqual(retrieved["result"]["verified"], DONE["verified"])
            self.assertEqual(retrieved["result"]["artifact_ref"], f"artifacts/{task_id}.json")
            artifact = json.loads(sync.artifact_path(task_id, root).read_text(encoding="utf-8"))
            self.assertEqual(json.loads(artifact["content"]), DONE)
            self.assertEqual(artifact["session_id"], retrieved["session_id"])
            self.assertTrue(sync.uuid.UUID(retrieved["session_id"]))
            self.assertEqual(len(launch_calls), 1)
            self.assertEqual(launch_calls, [task_id])
            self.assertEqual(len(calls), 1)
            session_key = calls[0][0][calls[0][0].index("--session-key") + 1]
            self.assertEqual(session_key, f"agent:main:project-sync:{retrieved['session_id']}")
            self.assertEqual(len(notifier_observations), 1)
            committed, notify_status, request_existed_at_notify = notifier_observations[0]
            self.assertEqual(committed["status"], "DONE")
            self.assertEqual(notify_status, "FINISHED")
            self.assertTrue(request_existed_at_notify)
            self.assertFalse(sync.request_path(task_id, root).exists())

    def test_nonzero_runner_exit_blocks_once_and_notifies_after_commit(self):
        with tempfile.TemporaryDirectory() as temp_root:
            root = Path(temp_root)
            task_id = str(sync.uuid.uuid4())
            packet = self.packet(task_id)
            calls = []
            notifier_observations = []

            def failing_runner(command, **kwargs):
                calls.append((command, kwargs))
                return SimpleNamespace(returncode=17, stdout="private runner diagnostics")

            def silent_notifier(ident, status):
                record = sync.read_task(ident, root)
                notifier_observations.append((record, status,
                                              sync.request_path(ident, root).exists(),
                                              sync.artifact_path(ident, root).exists()))
                return "SENT"

            def fake_launcher(ident):
                sync.run_worker(ident, root=root, runner=failing_runner,
                                notifier=silent_notifier)

            submitted = sync.submit(packet, "GO", root=root, launcher=fake_launcher)
            retrieved = sync.read_task(task_id, root)

            self.assertEqual(submitted["status"], "RUNNING")
            self.assertEqual(len(calls), 1)
            self.assertEqual(retrieved["status"], "BLOCKED")
            self.assertEqual(retrieved["error"], "HAL session failed; inspect local diagnostics")
            self.assertIsNone(retrieved["result"])
            self.assertFalse(sync.artifact_path(task_id, root).exists())
            self.assertFalse(sync.request_path(task_id, root).exists())
            self.assertEqual(len(notifier_observations), 1)
            committed, notify_status, request_exists, artifact_exists = notifier_observations[0]
            self.assertEqual(committed["status"], "BLOCKED")
            self.assertEqual(committed["notification_status"], "ATTEMPTED")
            self.assertEqual(notify_status, "BLOCKED")
            self.assertTrue(request_exists)
            self.assertFalse(artifact_exists)
            self.assertEqual(retrieved["notification_status"], "SENT")


if __name__ == "__main__":
    unittest.main()
