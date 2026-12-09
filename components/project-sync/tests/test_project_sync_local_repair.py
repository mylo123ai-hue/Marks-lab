"""Regression coverage for local commit ordering and recovery failure boundaries."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

import project_sync
from project_sync import AccountsDrive, ProjectSync, SyncError, _document


class LocalRepairDrive:
    """Deterministic in-memory Drive transport for the documented mirror API."""

    def __init__(self, pins):
        self.pins = pins
        self.docs = {spoke: _document(spoke, "CLOSED", None, None, None)
                     for spoke in pins}
        self.versions = {spoke: "1" for spoke in pins}
        self.calls = []
        self.upload_payloads = []
        self.fail_all = False

    def call(self, action, payload):
        self.calls.append((action, payload.copy()))
        if self.fail_all:
            raise RuntimeError("simulated Drive outage")
        spoke = next((key for key, pin in self.pins.items()
                      if pin["file_id"] == payload.get("file_id")
                      or pin["file_id"] == payload.get("replace_file_id")), None)
        if spoke is None:
            raise AssertionError("test requested an unknown pinned file")
        pin = self.pins[spoke]
        if action == "drive.files.metadata":
            return {"file": {
                "id": pin["file_id"], "parents": [pin["folder_id"]],
                "name": "SYNC.json", "mimeType": "application/json",
                "isAppAuthorized": True, "capabilities": {
                    "canEdit": True, "canModifyContent": True,
                }, "version": self.versions[spoke],
            }}
        if action == "drive.files.download":
            destination = Path(payload["destination"])
            destination.write_text(project_sync._canonical(self.docs[spoke]), encoding="utf-8")
            return {"local_path": str(destination)}
        if action == "drive.files.upload":
            self.upload_payloads.append(payload.copy())
            self.docs[spoke] = json.loads(Path(payload["local_path"]).read_text(encoding="utf-8"))
            self.versions[spoke] = str(int(self.versions[spoke]) + 1)
            return {"file": {"id": pin["file_id"]}}
        raise AssertionError(f"unexpected Drive action: {action}")


class LocalRepairTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.state_root = root / "project-sync-state"
        self.pin_path = root / "project_sync_files.json"
        self.pins = {
            f"{number:02d}": {"file_id": f"file-{number:02d}",
                              "folder_id": f"folder-{number:02d}"}
            for number in range(1, 6)
        }
        self.pin_path.write_text(json.dumps({"schema_version": 1, "spokes": self.pins}),
                                 encoding="utf-8")
        self.drive = LocalRepairDrive(self.pins)
        self.sync = ProjectSync(self.pin_path, self.drive, self.state_root)
        for spoke in self.pins:
            self.sync._commit_local(spoke, _document(spoke, "CLOSED", None, None, None))
        for name, value in (
            ("OPERATIONS_LOG_PATH", root / "operations.jsonl"),
            ("DOWNLOAD_ROOT", root / "downloads"),
            ("UPLOAD_ROOT", root / "uploads"),
        ):
            patcher = patch.object(project_sync, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        guard = patch.object(AccountsDrive, "call", side_effect=AssertionError("live Drive forbidden"))
        guard.start()
        self.addCleanup(guard.stop)

    def local_doc(self, spoke="01"):
        return json.loads(self.sync._local_path(spoke).read_text(encoding="utf-8"))

    def write_local(self, spoke, doc):
        path = self.sync._local_path(spoke)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(project_sync._canonical(doc) + "\n", encoding="utf-8")

    def test_local_commit_precedes_every_drive_call_and_mirror_bytes_are_exact(self):
        call = self.drive.call
        actions = []
        def observe(action, payload):
            actions.append(action)
            doc = self.local_doc()
            self.assertEqual(doc["state"], "HUB_READY")
            path = self.sync._local_path("01")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            if action == "drive.files.upload":
                self.assertEqual(Path(payload["local_path"]).read_bytes(), path.read_bytes())
            return call(action, payload)
        with patch.object(self.drive, "call", side_effect=observe):
            result = self.sync.hub_assign("01", {"task": "exact", "unicode": "é"})
        self.assertEqual(result["mirror_status"], "PASS")
        self.assertEqual(actions, ["drive.files.metadata", "drive.files.upload"])

    def test_failed_atomic_replace_leaves_old_bytes_and_never_calls_drive(self):
        path = self.sync._local_path("01")
        original = path.read_bytes()
        with patch.object(project_sync.os, "replace", side_effect=OSError("disk failure")):
            with self.assertRaises(OSError):
                self.sync.hub_assign("01", {"task": "x"})
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(list(path.parent.glob(".SYNC-*.tmp")), [])
        self.assertEqual(self.drive.calls, [])

    def test_atomic_replace_receives_complete_private_temp_before_commit(self):
        path = self.sync._local_path("01")
        original = path.read_bytes()
        replace = os.replace
        def observe(source, target):
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(Path(source).parent, path.parent)
            self.assertEqual(Path(source).stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(Path(source).read_text())["state"], "HUB_READY")
            replace(source, target)
        with patch.object(project_sync.os, "replace", side_effect=observe):
            self.sync.hub_assign("01", {"task": "x"})

    def test_metadata_failure_is_secret_safe_success_without_upload(self):
        with patch.object(self.drive, "call", side_effect=RuntimeError("secret-token")) as call:
            result = self.sync.hub_assign("01", {"task": "x"})
        self.assertEqual(call.call_count, 1)
        self.assertEqual(result["mirror_status"], "FAILED")
        self.assertNotIn("secret-token", json.dumps(result))
        self.assertEqual(self.local_doc()["state"], "HUB_READY")

    def test_all_transitions_keep_local_success_during_outage(self):
        self.drive.fail_all = True
        assigned = self.sync.hub_assign("01", {"task": "x"})
        exchange = assigned["exchange_id"]
        for result in (assigned, self.sync.spoke_activate("01"),
                       self.sync.spoke_publish("01", exchange, {"done": True}),
                       self.sync.hub_close("01", exchange)):
            self.assertEqual(result["mirror_status"], "FAILED")
        self.assertEqual(self.local_doc()["state"], "CLOSED")
        self.assertEqual(len(self.drive.calls), 4)
        self.assertEqual(self.sync.hub_sync(), {"collected": [], "errors": []})
        self.assertEqual(len(self.drive.calls), 4)

    def test_wrong_metadata_never_uploads_but_keeps_commit(self):
        call = self.drive.call
        for field, value in (("id", "wrong"), ("parents", ["wrong"]), ("version", False),
                             ("name", "other"), ("isAppAuthorized", False)):
            with self.subTest(field=field):
                self.write_local("01", _document("01", "CLOSED", None, None, None))
                def wrong(action, payload):
                    response = call(action, payload)
                    response["file"][field] = value
                    return response
                with patch.object(self.drive, "call", side_effect=wrong):
                    result = self.sync.hub_assign("01", {"task": "x"})
                self.assertEqual(result["mirror_status"], "FAILED")
                self.assertEqual(self.local_doc()["state"], "HUB_READY")
        self.assertEqual(self.drive.upload_payloads, [])

    def test_bad_upload_response_does_not_undo_commit_or_retry(self):
        call = self.drive.call
        def wrong(action, payload):
            response = call(action, payload)
            return {"file": {"id": "wrong"}} if action == "drive.files.upload" else response
        with patch.object(self.drive, "call", side_effect=wrong):
            result = self.sync.hub_assign("01", {"task": "x"})
        self.assertEqual(result["mirror_status"], "FAILED")
        self.assertEqual(self.local_doc()["state"], "HUB_READY")
        self.assertEqual(len(self.drive.upload_payloads), 1)

    def test_hub_sync_isolates_missing_local_and_ignores_stale_hint(self):
        exchange = "89a54b86-092f-4018-a386-cb3ac65ed669"
        self.write_local("01", _document("01", "SPOKE_READY", exchange, {"task": "x"}, {"done": True}))
        self.sync._local_path("02").unlink()
        self.pin_path.with_name("pins.active.json").write_text('{"active":[]}')
        result = self.sync.hub_sync()
        self.assertEqual([x["spoke_id"] for x in result["collected"]], ["01"])
        self.assertEqual([x["spoke_id"] for x in result["errors"]], ["02"])
        self.assertEqual(self.sync.summary()["errors"], 1)
        self.assertEqual(self.sync.hub_sync()["collected"], [])
        self.assertEqual(len(self.drive.upload_payloads), 1)

    def test_local_invalid_encodings_duplicates_and_size_never_fallback(self):
        for raw in (b'\xff', b'{"state":1,"state":2}', b'x' * (project_sync.MAX_DOCUMENT_BYTES + 1)):
            with self.subTest(raw=raw[:20]):
                self.sync._local_path("01").write_bytes(raw)
                with self.assertRaises(SyncError):
                    self.sync.status("01")
        self.assertEqual(self.drive.calls, [])

    def test_migration_preserves_every_field_for_active_records_without_upload(self):
        exchange = "89a54b86-092f-4018-a386-cb3ac65ed669"
        self.drive.docs["01"] = _document("01", "SPOKE_READY", exchange, {"task": "keep"}, {"done": True})
        self.drive.docs["03"] = _document("03", "HUB_READY", exchange, {"task": "preserve"}, None)
        self.drive.docs["05"] = _document("05", "CLOSED", exchange, None, None)
        result = self.sync.migrate_from_drive()
        for spoke, expected in self.drive.docs.items():
            self.assertEqual(self.local_doc(spoke=spoke), expected)
            self.assertEqual(self.sync._local_path(spoke).read_text(), project_sync._canonical(expected) + "\n")
        self.assertTrue(Path(result["backup"]).is_dir())
        self.assertEqual(self.drive.upload_payloads, [])

    def test_migration_install_failure_restores_previous_directory(self):
        before = {s: self.sync._local_path(s).read_bytes() for s in self.drive.docs}
        replace = os.replace
        def fail_install(source, target):
            if Path(source).name.startswith(".project-sync-import-") and Path(target) == self.state_root:
                raise OSError("install failed")
            return replace(source, target)
        with patch.object(project_sync.os, "replace", side_effect=fail_install):
            with self.assertRaises(OSError):
                self.sync.migrate_from_drive()
        self.assertEqual({s: self.sync._local_path(s).read_bytes() for s in self.drive.docs}, before)
        self.assertEqual(list(self.state_root.parent.glob(".project-sync-import-*")), [])

    def test_reconcile_reads_only_local_and_preserves_outcomes(self):
        result = self.sync.hub_assign("01", {"task": "x"})
        self.drive.calls.clear()
        self.drive.fail_all = True
        digest = project_sync._assignment_sha256({"task": "x"})
        observed = self.sync.hub_reconcile_assignment("01", result["exchange_id"], digest)
        self.assertEqual(observed["outcome"], "VERIFIED")
        with self.assertRaises(SyncError):
            self.sync.hub_reconcile_assignment("01", result["exchange_id"], "a" * 64)
        self.assertEqual(self.drive.calls, [])

    def test_cli_mirror_failure_returns_zero_and_metadata_only_log(self):
        self.drive.fail_all = True
        out, err = io.StringIO(), io.StringIO()
        with patch.object(project_sync, "ProjectSync", return_value=self.sync):
            with redirect_stdout(out), redirect_stderr(err):
                code = project_sync.main(["hub-assign", "--spoke", "01", "--assignment", '{"task":"payload-secret"}'])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["mirror_status"], "FAILED")
        log = project_sync.OPERATIONS_LOG_PATH.read_text()
        self.assertNotIn("payload-secret", log)
        self.assertEqual(json.loads(log)["status"], "PASS")
        self.assertEqual(err.getvalue(), "")
