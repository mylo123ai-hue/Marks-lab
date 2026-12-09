#!/usr/bin/env python3
"""Deterministic, single-current-state Hub/Spoke local exchange with a pinned Drive mirror."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
BUILD_MODE_SCRIPT = ROOT.parent / "code1" / "build_mode.py"
BUILD_MODE_PLAN_PATH = ROOT.parent / "code1" / "build_plan.json"
PIN_PATH = ROOT / "project_sync_files.json"
STATE_ROOT = ROOT / "project-sync-state"
ACCOUNTS_ROOT = Path("/opt/lab/.openclaw/workspace-email-ext")
DOWNLOAD_ROOT = ACCOUNTS_ROOT / "accounts" / "downloads" / "project-sync"
UPLOAD_ROOT = ACCOUNTS_ROOT / "accounts" / "uploads" / "project-sync"
ACCOUNT_ID = "account://example/google/example"
ACCOUNT_AGENT = "project-sync"
KEYRING_ENV_PATH = Path("/opt/lab/.config/gogcli/keyring.env")
OPERATIONS_LOG_PATH = Path("/opt/lab/.openclaw/state/project_sync_operations.jsonl")
OPERATIONS_LOG_MAX_BYTES = 256 * 1024
SCHEMA_VERSION = 1
STATES = ("CLOSED", "HUB_READY", "SPOKE_ACTIVE", "SPOKE_READY")
ACTIVE_SPOKES = tuple(f"{i:02d}" for i in range(1, 6))
SPOKE_NAMES = {
    "01": "Engineering",
    "02": "Security",
    "03": "Systems",
    "04": "Accounts & Integrations",
    "05": "Research & Product",
}
REQUIRED_FIELDS = {
    "schema_version", "spoke_id", "state", "exchange_id", "updated_at",
    "assignment", "result",
}
MAX_DOCUMENT_BYTES = 16_384
MAX_PAYLOAD_BYTES = 6_000
_ID = re.compile(r"^[A-Za-z0-9@._+-]{1,512}$")
_SPOKE = re.compile(r"^0[1-5]$")
_EXCHANGE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
_KEYRING_ASSIGNMENT = re.compile(r"GOG_KEYRING_PASSWORD=([A-Za-z0-9._~+/-]+)\n?\Z")


class SyncError(RuntimeError):
    """Safe, concise validation or operation failure."""


class CommitIndeterminate(RuntimeError):
    """A hub assignment may have committed, but strict verification did not prove it."""

    def __init__(self, spoke_id: str, exchange_id: str, assignment_sha256: str):
        super().__init__("assignment outcome is indeterminate; do not retry; reconcile read-only")
        self.spoke_id = spoke_id
        self.exchange_id = exchange_id
        self.assignment_sha256 = assignment_sha256


def _accounts_environment() -> dict[str, str]:
    """Build the Accounts child environment with its protected keyring secret."""
    try:
        raw = KEYRING_ENV_PATH.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise SyncError("protected keyring environment is missing or unreadable") from None
    match = _KEYRING_ASSIGNMENT.fullmatch(raw)
    if match is None or not match.group(1):
        raise SyncError("protected keyring environment is malformed")
    return {
        **os.environ,
        "PYTHONPATH": str(ACCOUNTS_ROOT),
        "GOG_KEYRING_PASSWORD": match.group(1),
    }


def _pairs_no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise SyncError("duplicate JSON key")
        result[key] = value
    return result


def _json_loads(raw: str) -> Any:
    try:
        return json.loads(raw, object_pairs_hook=_pairs_no_duplicates,
                          parse_constant=lambda _: (_ for _ in ()).throw(SyncError("invalid JSON number")))
    except (json.JSONDecodeError, UnicodeError):
        raise SyncError("invalid JSON") from None


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)


def _assignment_sha256(assignment: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical(assignment).encode("utf-8")).hexdigest()


def _validate_payload(value: Any, label: str) -> None:
    if not isinstance(value, dict):
        qualifier = "single " if label == "result" else ""
        raise SyncError(f"{label} must be a {qualifier}JSON object")
    try:
        encoded = _canonical(value).encode("utf-8")
    except (TypeError, ValueError):
        raise SyncError(f"{label} must contain finite JSON values") from None
    if len(encoded) > MAX_PAYLOAD_BYTES:
        raise SyncError(f"{label} exceeds {MAX_PAYLOAD_BYTES} bytes")
    def walk(item: Any, depth: int = 0) -> None:
        if depth > 8:
            raise SyncError(f"{label} is nested too deeply")
        if isinstance(item, str):
            if len(item) > 2048 or "\x00" in item:
                raise SyncError(f"{label} contains an oversized string")
        elif isinstance(item, dict):
            if len(item) > 64:
                raise SyncError(f"{label} has too many fields")
            for key, child in item.items():
                if not isinstance(key, str) or len(key) > 128 or "\x00" in key:
                    raise SyncError(f"{label} has an invalid key")
                walk(child, depth + 1)
        elif isinstance(item, list):
            if len(item) > 64:
                raise SyncError(f"{label} has too many items")
            for child in item:
                walk(child, depth + 1)
        elif item is not None and not isinstance(item, (bool, int, float)):
            raise SyncError(f"{label} contains a non-JSON value")
        elif isinstance(item, float) and not (float("-inf") < item < float("inf")):
            raise SyncError(f"{label} contains a non-finite number")
    walk(value)


def validate_state(doc: Any, expected_spoke: str) -> dict[str, Any]:
    if not isinstance(doc, dict) or set(doc) != REQUIRED_FIELDS:
        raise SyncError("SYNC document has an invalid schema")
    if type(doc["schema_version"]) is not int or doc["schema_version"] != SCHEMA_VERSION:
        raise SyncError("unsupported SYNC schema version")
    if doc["spoke_id"] != expected_spoke or not isinstance(doc["spoke_id"], str):
        raise SyncError("SYNC spoke_id does not match its pin")
    state = doc["state"]
    if state not in STATES:
        raise SyncError("unexpected SYNC state")
    exchange = doc["exchange_id"]
    if exchange is not None and (not isinstance(exchange, str) or not _EXCHANGE.fullmatch(exchange)):
        raise SyncError("invalid exchange_id")
    updated = doc["updated_at"]
    if not isinstance(updated, str):
        raise SyncError("invalid updated_at")
    try:
        parsed = datetime.fromisoformat(updated.replace("Z", "+00:00"))
    except ValueError:
        raise SyncError("invalid updated_at") from None
    if parsed.tzinfo is None:
        raise SyncError("updated_at must include a timezone")
    assignment, result = doc["assignment"], doc["result"]
    if state == "CLOSED":
        if assignment is not None or result is not None:
            raise SyncError("CLOSED state must not contain work")
    elif state in ("HUB_READY", "SPOKE_ACTIVE"):
        if exchange is None or result is not None:
            raise SyncError(f"{state} state is inconsistent")
        _validate_payload(assignment, "assignment")
    elif state == "SPOKE_READY":
        if exchange is None:
            raise SyncError("SPOKE_READY state has no exchange_id")
        _validate_payload(assignment, "assignment")
        _validate_payload(result, "result")
    return doc


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _append_operation_log(operation: str, duration_ms: int, status: str,
                          error_category: str | None) -> None:
    """Append only fixed metadata; logging failures never affect sync behavior."""
    try:
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "operation": operation,
            "duration_ms": max(0, int(duration_ms)),
            "status": status,
            "error_category": error_category,
        }
        encoded = (json.dumps(entry, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")
        path = OPERATIONS_LOG_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        rotated = path.with_name(path.name + ".1")

        # Repair oversized pre-existing log files deterministically before rotation.
        for existing in (path, rotated):
            if existing.exists() and existing.stat().st_size > OPERATIONS_LOG_MAX_BYTES:
                content = existing.read_bytes()[-OPERATIONS_LOG_MAX_BYTES:]
                if content and not content.endswith(b"\n"):
                    boundary = content.find(b"\n")
                    content = content[boundary + 1:] if boundary >= 0 else b""
                existing.write_bytes(content)

        if path.exists() and path.stat().st_size + len(encoded) > OPERATIONS_LOG_MAX_BYTES:
            rotated.unlink(missing_ok=True)
            os.replace(path, rotated)
        with path.open("ab") as stream:
            stream.write(encoded)
    except Exception:
        # Diagnostics must never alter Drive state transitions or CLI results.
        return


def _document(spoke: str, state: str, exchange: str | None,
              assignment: dict[str, Any] | None, result: dict[str, Any] | None) -> dict[str, Any]:
    doc = {
        "schema_version": SCHEMA_VERSION,
        "spoke_id": spoke,
        "state": state,
        "exchange_id": exchange,
        "updated_at": _now(),
        "assignment": assignment,
        "result": result,
    }
    return validate_state(doc, spoke)


class AccountsDrive:
    """Thin invocation layer over the installed Accounts Google CLI."""

    def __init__(self, agent: str = ACCOUNT_AGENT):
        self.agent = agent

    def call(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        command = [sys.executable, "-m", "accounts.cli", "execute", "--account", ACCOUNT_ID,
                   "--agent", self.agent, "--action", action]
        try:
            proc = subprocess.run(command, input=json.dumps(payload), text=True,
                                  capture_output=True, timeout=90,
                                  cwd=str(ACCOUNTS_ROOT),
                                  env=_accounts_environment())
        except (OSError, subprocess.TimeoutExpired):
            raise SyncError("Accounts Google operation failed") from None
        if proc.returncode:
            # Do not relay connector output, which may contain remote content.
            raise SyncError("Accounts Google operation failed")
        try:
            value = _json_loads(proc.stdout)
        except SyncError:
            raise SyncError("Accounts Google returned invalid response") from None
        if not isinstance(value, dict) or "error" in value:
            raise SyncError("Accounts Google returned an unexpected response")
        return value


class ProjectSync:
    def __init__(self, pins_path: Path = PIN_PATH, drive: Any | None = None,
                 state_root: Path | None = None):
        self.pins_path = Path(pins_path)
        self.state_root = (Path(state_root) if state_root is not None
                           else STATE_ROOT)
        self.drive = drive if drive is not None else AccountsDrive()
        self.pins = self._load_pins()

    def _load_pins(self) -> dict[str, dict[str, Any]]:
        try:
            raw = self.pins_path.read_text(encoding="utf-8")
        except OSError:
            raise SyncError("pin map is missing or unreadable") from None
        pins = _json_loads(raw)
        if not isinstance(pins, dict) or set(pins) != {"schema_version", "spokes"}:
            raise SyncError("pin map has an invalid schema")
        if type(pins["schema_version"]) is not int or pins["schema_version"] != 1:
            raise SyncError("unsupported pin map version")
        spokes = pins["spokes"]
        if not isinstance(spokes, dict) or set(spokes) != set(ACTIVE_SPOKES):
            raise SyncError("active pin map must define exactly spokes 01 through 05")
        seen: set[str] = set()
        for spoke, entry in spokes.items():
            if not isinstance(entry, dict) or set(entry) != {"file_id", "folder_id"}:
                raise SyncError(f"pin entry {spoke} has an invalid schema")
            for field in ("file_id", "folder_id"):
                value = entry[field]
                if value is not None and (not isinstance(value, str) or not _ID.fullmatch(value) or value.startswith("-")):
                    raise SyncError(f"pin {field} for spoke {spoke} is invalid")
            if (entry["file_id"] is None) != (entry["folder_id"] is None):
                raise SyncError(f"pin for spoke {spoke} is incomplete")
            if entry["file_id"] is not None:
                if entry["file_id"] in seen:
                    raise SyncError("ambiguous duplicate pinned file ID")
                seen.add(entry["file_id"])
        return spokes

    def _pin(self, spoke: str) -> dict[str, str]:
        if not isinstance(spoke, str) or not _SPOKE.fullmatch(spoke):
            raise SyncError("spoke must be active spoke 01 through 05")
        entry = self.pins[spoke]
        if not entry["file_id"] or not entry["folder_id"]:
            raise SyncError(f"missing pin for spoke {spoke}; bootstrap is required")
        return entry

    def _metadata(self, spoke: str) -> dict[str, Any]:
        pin = self._pin(spoke)
        value = self.drive.call("drive.files.metadata", {
            "file_id": pin["file_id"], "verification_fields": True,
        })
        meta = value.get("file", value)
        if not isinstance(meta, dict):
            raise SyncError("Drive metadata is malformed")
        if meta.get("id") != pin["file_id"]:
            raise SyncError("Drive returned a different file ID")
        parents = meta.get("parents")
        if not isinstance(parents, list) or parents != [pin["folder_id"]]:
            raise SyncError("pinned SYNC file has the wrong parent")
        if meta.get("name") != "SYNC.json" or meta.get("mimeType") != "application/json":
            raise SyncError("pinned file is not the expected SYNC.json")
        if meta.get("isAppAuthorized") is not True:
            raise SyncError("Drive authorization to the pinned file is unavailable")
        capabilities = meta.get("capabilities")
        if not isinstance(capabilities, dict) or capabilities.get("canEdit") is not True or capabilities.get("canModifyContent") is not True:
            raise SyncError("pinned SYNC file is not editable")
        version = meta.get("version")
        if isinstance(version, bool) or not re.fullmatch(r"[1-9][0-9]{0,19}", str(version)):
            raise SyncError("Drive returned an invalid file version")
        return {**meta, "version": str(version)}

    def _read_drive(self, spoke: str) -> tuple[dict[str, Any], dict[str, Any]]:
        before = self._metadata(spoke)
        DOWNLOAD_ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name != "nt":
            os.chmod(DOWNLOAD_ROOT, 0o700)
        destination = DOWNLOAD_ROOT / f"{spoke}-{uuid.uuid4().hex}.json"
        try:
            response = self.drive.call("drive.files.download", {
                "file_id": self._pin(spoke)["file_id"], "destination": str(destination),
            })
            local_path = response.get("local_path", str(destination))
            path = Path(local_path)
            if path != destination or not path.is_file():
                raise SyncError("download did not produce the expected pinned file")
            raw = path.read_bytes()
            if len(raw) > MAX_DOCUMENT_BYTES:
                raise SyncError("SYNC document exceeds the size limit")
            try:
                doc = _json_loads(raw.decode("utf-8"))
            except UnicodeDecodeError:
                raise SyncError("SYNC document is not UTF-8 JSON") from None
        finally:
            destination.unlink(missing_ok=True)
        after = self._metadata(spoke)
        if before["version"] != after["version"]:
            raise SyncError("SYNC file changed while it was being read")
        return validate_state(doc, spoke), after

    def _local_path(self, spoke: str) -> Path:
        if not isinstance(spoke, str) or not _SPOKE.fullmatch(spoke):
            raise SyncError("spoke must be active spoke 01 through 05")
        return self.state_root / spoke / "SYNC.json"

    def _read(self, spoke: str) -> tuple[dict[str, Any], dict[str, Any]]:
        path = self._local_path(spoke)
        try:
            if self.state_root.is_symlink() or path.parent.is_symlink() or path.is_symlink():
                raise SyncError("local SYNC state must not be a symlink")
            with path.open("rb") as stream:
                raw = stream.read(MAX_DOCUMENT_BYTES + 1)
        except OSError:
            raise SyncError("local SYNC state is missing or unreadable; explicit migration is required") from None
        if len(raw) > MAX_DOCUMENT_BYTES:
            raise SyncError("SYNC document exceeds the size limit")
        try:
            doc = _json_loads(raw.decode("utf-8"))
        except UnicodeError:
            raise SyncError("SYNC document is not UTF-8 JSON") from None
        return validate_state(doc, spoke), {"version": None}

    def _commit_local(self, spoke: str, doc: dict[str, Any]) -> bytes:
        validate_state(doc, spoke)
        encoded = (_canonical(doc) + "\n").encode("utf-8")
        if len(encoded) > MAX_DOCUMENT_BYTES:
            raise SyncError("SYNC document exceeds the size limit")
        path = self._local_path(spoke)
        if self.state_root.is_symlink() or path.parent.is_symlink() or path.is_symlink():
            raise SyncError("local SYNC state must not be a symlink")
        self.state_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.state_root, 0o700)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        os.chmod(path.parent, 0o700)
        fd, name = tempfile.mkstemp(prefix=".SYNC-", suffix=".tmp", dir=path.parent)
        temporary = Path(name)
        try:
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        return encoded

    def migrate_from_drive(self) -> dict[str, Any]:
        # Validate every remote document before creating or moving local state.
        docs = {spoke: self._read_drive(spoke)[0] for spoke in sorted(self.pins)}
        self.state_root.parent.mkdir(parents=True, exist_ok=True)
        stage = Path(tempfile.mkdtemp(prefix=".project-sync-import-", dir=self.state_root.parent))
        backup = None
        try:
            staged = ProjectSync(self.pins_path, self.drive, state_root=stage)
            for spoke, doc in docs.items():
                staged._commit_local(spoke, doc)
                if _canonical(staged._read(spoke)[0]) != _canonical(doc):
                    raise SyncError("local migration verification failed")
            if self.state_root.is_symlink():
                raise SyncError("local SYNC state must not be a symlink")
            if self.state_root.exists():
                backup = self.state_root.with_name(
                    self.state_root.name + ".pre-migration-" + uuid.uuid4().hex)
                os.replace(self.state_root, backup)
            try:
                os.replace(stage, self.state_root)
            except OSError:
                if backup is not None:
                    os.replace(backup, self.state_root)
                raise
        finally:
            if stage.exists():
                shutil.rmtree(stage)
        return {"migrated": True, "spokes": sorted(docs),
                "state_root": str(self.state_root),
                "backup": str(backup) if backup is not None else None}

    def _mirror(self, spoke: str, encoded: bytes) -> None:
        meta = self._metadata(spoke)
        UPLOAD_ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(UPLOAD_ROOT, 0o700)
        fd, name = tempfile.mkstemp(prefix=f"{spoke}-", suffix=".json", dir=UPLOAD_ROOT)
        path = Path(name)
        try:
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            response = self.drive.call("drive.files.upload", {
                "local_path": str(path), "name": "SYNC.json", "mime_type": "application/json",
                "replace_file_id": self._pin(spoke)["file_id"], "if_version": meta["version"],
            })
            uploaded = response.get("file", response)
            if not isinstance(uploaded, dict) or uploaded.get("id") != self._pin(spoke)["file_id"]:
                raise SyncError("Drive returned a different file ID")
        finally:
            path.unlink(missing_ok=True)

    def _replace(self, spoke: str, doc: dict[str, Any], meta: dict[str, Any]) -> dict[str, str]:
        encoded = self._commit_local(spoke, doc)
        try:
            self._mirror(spoke, encoded)
        except Exception:
            return {"mirror_status": "FAILED", "mirror_error": "Drive mirror failed; local state committed"}
        return {"mirror_status": "PASS"}

    def hub_assign(self, spoke: str, assignment: dict[str, Any]) -> dict[str, Any]:
        _validate_payload(assignment, "assignment")
        old, meta = self._read(spoke)
        if old["state"] != "CLOSED":
            raise SyncError("cannot assign: current work is active or uncollected")
        exchange = str(uuid.uuid4())
        if exchange == old["exchange_id"]:
            raise SyncError("new exchange_id is not fresh")
        doc = _document(spoke, "HUB_READY", exchange, assignment, None)
        mirror = self._replace(spoke, doc, meta)
        return {"spoke_id": spoke, "state": doc["state"], "exchange_id": exchange,
                "assignment": assignment, "outcome": "VERIFIED", **mirror}

    def hub_reconcile_assignment(self, spoke: str, exchange_id: str,
                                 assignment_sha256: str) -> dict[str, Any]:
        _validate_exchange(exchange_id)
        if not isinstance(assignment_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", assignment_sha256):
            raise SyncError("assignment_sha256 must be 64 lowercase hexadecimal characters")
        self._local_path(spoke)
        try:
            observed, _ = self._read(spoke)
        except Exception:
            raise CommitIndeterminate(spoke, exchange_id, assignment_sha256) from None
        state = observed["state"]
        observed_exchange = observed["exchange_id"]
        if observed_exchange == exchange_id:
            if state == "CLOSED":
                return {"spoke_id": spoke, "state": state, "exchange_id": exchange_id,
                        "outcome": "VERIFIED_COMPLETED"}
            if state in ("HUB_READY", "SPOKE_ACTIVE", "SPOKE_READY"):
                if _assignment_sha256(observed["assignment"]) == assignment_sha256:
                    return {"spoke_id": spoke, "state": state, "exchange_id": exchange_id,
                            "outcome": "VERIFIED"}
                raise SyncError("assignment reconciliation conflict: preserved assignment does not match")
        if observed_exchange is not None:
            raise SyncError("assignment reconciliation conflict: a different exchange is present")
        if state == "CLOSED":
            raise CommitIndeterminate(spoke, exchange_id, assignment_sha256)
        raise SyncError("assignment reconciliation conflict: observed state does not match")

    def spoke_activate(self, spoke: str) -> dict[str, Any]:
        old, meta = self._read(spoke)
        if old["state"] != "HUB_READY":
            raise SyncError("no unclaimed Hub assignment is available")
        doc = _document(spoke, "SPOKE_ACTIVE", old["exchange_id"], old["assignment"], None)
        mirror = self._replace(spoke, doc, meta)
        return {"spoke_id": spoke, "state": doc["state"], "exchange_id": doc["exchange_id"], "assignment": doc["assignment"], **mirror}

    def spoke_publish(self, spoke: str, exchange_id: str, result: dict[str, Any]) -> dict[str, Any]:
        _validate_exchange(exchange_id)
        _validate_payload(result, "result")
        old, meta = self._read(spoke)
        if old["exchange_id"] != exchange_id:
            raise SyncError("stale exchange_id")
        if old["state"] != "SPOKE_ACTIVE":
            raise SyncError("result can only be published for the active exchange")
        doc = _document(spoke, "SPOKE_READY", exchange_id, old["assignment"], result)
        mirror = self._replace(spoke, doc, meta)
        return {"spoke_id": spoke, "state": doc["state"], "exchange_id": exchange_id, **mirror}

    def spoke_report_publish(self, spoke: str, result: dict[str, Any]) -> dict[str, Any]:
        """Publish a bounded, user-triggered report from a clean CLOSED spoke."""
        _validate_payload(result, "result")
        old, meta = self._read(spoke)
        if old["state"] != "CLOSED":
            raise SyncError("report can only be published from CLOSED state")
        exchange = str(uuid.uuid4())
        if exchange == old["exchange_id"]:
            raise SyncError("new exchange_id is not fresh")
        # SPOKE_READY requires an assignment object in schema v1. This explicit
        # marker distinguishes a report exchange without inventing a Hub task.
        doc = _document(spoke, "SPOKE_READY", exchange, {"report_only": True}, result)
        mirror = self._replace(spoke, doc, meta)
        return {"spoke_id": spoke, "state": doc["state"], "exchange_id": exchange, **mirror}

    def spoke_handoff(self, spoke: str, exchange_id: str) -> dict[str, Any]:
        """Close an active exchange after its assignment was durably handed off."""
        _validate_exchange(exchange_id)
        old, meta = self._read(spoke)
        if old["exchange_id"] != exchange_id:
            raise SyncError("stale exchange_id")
        if old["state"] != "SPOKE_ACTIVE":
            raise SyncError("handoff can only close the active exchange")
        _require_build_mode_admission(old["assignment"])
        doc = _document(spoke, "CLOSED", exchange_id, None, None)
        mirror = self._replace(spoke, doc, meta)
        return {"spoke_id": spoke, "state": doc["state"], "exchange_id": exchange_id,
                "outcome": "ACCEPTED_HANDED_OFF", **mirror}

    def hub_close(self, spoke: str, exchange_id: str) -> dict[str, Any]:
        _validate_exchange(exchange_id)
        old, meta = self._read(spoke)
        if old["exchange_id"] != exchange_id:
            raise SyncError("stale exchange_id")
        if old["state"] != "SPOKE_READY":
            raise SyncError("there is no single ready result to collect")
        # State validation ensures exactly one bounded object result is available.
        result = old["result"]
        if not isinstance(result, dict):
            raise SyncError("Hub result is ambiguous or malformed")
        doc = _document(spoke, "CLOSED", exchange_id, None, None)
        mirror = self._replace(spoke, doc, meta)
        return {"spoke_id": spoke, "state": doc["state"], "exchange_id": exchange_id, "result": result, **mirror}

    def hub_sync(self) -> dict[str, Any]:
        """Collect local ready results, independently and in stable spoke order."""
        collected: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        for spoke in sorted(self.pins):
            try:
                old, meta = self._read(spoke)
                if old["state"] != "SPOKE_READY":
                    continue
                closed = _document(spoke, "CLOSED", old["exchange_id"], None, None)
                mirror = self._replace(spoke, closed, meta)
                collected.append({"spoke_id": spoke, "exchange_id": old["exchange_id"],
                                  "result": old["result"], **mirror})
            except Exception:
                errors.append({"spoke_id": spoke, "error": "unable to collect ready result"})
        return {"collected": collected, "errors": errors}

    def summary(self) -> dict[str, int]:
        """Count validated local states across the five active spokes."""
        counts = {state: 0 for state in STATES}
        errors = 0
        total_checked = 0
        for spoke in ACTIVE_SPOKES:
            total_checked += 1
            try:
                doc, _ = self._read(spoke)
                counts[doc["state"]] += 1
            except Exception:
                # Each spoke is independent; do not expose remote content or retry.
                errors += 1
        return {**counts, "errors": errors, "total_checked": total_checked}

    def status(self, spoke: str) -> dict[str, Any]:
        doc, meta = self._read(spoke)
        return {"spoke_id": spoke, "state": doc["state"], "exchange_id": doc["exchange_id"],
                "updated_at": doc["updated_at"], "drive_version": meta["version"]}

    def verify(self) -> dict[str, Any]:
        report = []
        for spoke in sorted(self.pins):
            self._pin(spoke)
            doc, _ = self._read(spoke)
            meta = self._metadata(spoke)
            report.append({"spoke_id": spoke, "file_id": meta["id"], "folder_id": self.pins[spoke]["folder_id"],
                           "state": doc["state"], "capabilities": meta["capabilities"]})
        return {"verified": True, "spokes": report}


def _validate_exchange(value: str) -> None:
    if not isinstance(value, str) or not _EXCHANGE.fullmatch(value):
        raise SyncError("exchange_id must be a UUID")


def _require_build_mode_admission(assignment: dict[str, Any]) -> None:
    """Require the exchange's Build Mode identity and hash in the durable plan."""
    job_id = assignment.get("build_mode_job_id")
    approved_hash = assignment.get("approved_spec_hash")
    if (not isinstance(job_id, str) or not job_id or len(job_id) > 512
            or "\x00" in job_id or not isinstance(approved_hash, str)
            or not re.fullmatch(r"[0-9a-f]{64}", approved_hash)):
        raise SyncError("matching durable Build Mode admission is missing or ambiguous")
    try:
        spec = importlib.util.spec_from_file_location("project_sync_build_mode", BUILD_MODE_SCRIPT)
        if spec is None or spec.loader is None:
            raise ValueError("Build Mode loader unavailable")
        build_mode = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(build_mode)
        plan = build_mode.load_plan(BUILD_MODE_PLAN_PATH)
        matches = [job for job in plan["jobs"] if job["id"] == job_id]
        if (len(matches) != 1 or matches[0]["approval"] != "LGM"
                or matches[0]["approved_spec_hash"] != approved_hash
                or build_mode.spec_hash(matches[0]["spec"]) != approved_hash):
            raise ValueError("Build Mode admission does not match")
    except Exception:
        raise SyncError("matching durable Build Mode admission is missing or ambiguous") from None


def _assignment_arg(raw: str) -> dict[str, Any]:
    value = _json_loads(raw)
    _validate_payload(value, "assignment")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("hub-assign", help="create a new assignment")
    create.add_argument("--spoke", required=True)
    create.add_argument("--assignment", required=True, help="bounded JSON object")
    reconcile = sub.add_parser("hub-reconcile-assignment", help="read-only reconciliation of an assignment")
    reconcile.add_argument("--spoke", required=True)
    reconcile.add_argument("--exchange-id", required=True)
    reconcile.add_argument("--assignment-sha256", required=True)
    activate = sub.add_parser("spoke-activate", help="retrieve and activate current assignment")
    activate.add_argument("--spoke", required=True)
    publish = sub.add_parser("spoke-publish", help="publish the current result")
    publish.add_argument("--spoke", required=True)
    publish.add_argument("--exchange-id", required=True)
    publish.add_argument("--result", required=True, help="bounded JSON object")
    report_publish = sub.add_parser("spoke-report-publish", help="publish a bounded report from CLOSED")
    report_publish.add_argument("--spoke", required=True)
    report_publish.add_argument("--result", required=True, help="bounded JSON object")
    handoff = sub.add_parser("spoke-handoff", help="close after durable Build Mode admission")
    handoff.add_argument("--spoke", required=True)
    handoff.add_argument("--exchange-id", required=True)
    close = sub.add_parser("hub-result", help="retrieve and close the current result")
    close.add_argument("--spoke", required=True)
    close.add_argument("--exchange-id", required=True)
    sub.add_parser("hub-sync", help="collect and close all ready pinned results")
    sub.add_parser("summary", help="count validated states across pinned spokes")
    status = sub.add_parser("status", help="read-only state for one spoke")
    status.add_argument("--spoke", required=True)
    sub.add_parser("migrate-from-drive", help="explicitly import the five active pinned states")
    sub.add_parser("verify", help="verify the five active pinned IDs, parents, and capabilities")
    args = parser.parse_args(argv)
    started_ns = time.perf_counter_ns()
    status = "PASS"
    error_category: str | None = None
    try:
        sync = ProjectSync()
        if args.command == "migrate-from-drive":
            result = sync.migrate_from_drive()
        elif args.command == "hub-assign":
            result = sync.hub_assign(args.spoke, _assignment_arg(args.assignment))
        elif args.command == "hub-reconcile-assignment":
            result = sync.hub_reconcile_assignment(args.spoke, args.exchange_id, args.assignment_sha256)
        elif args.command == "spoke-activate":
            result = sync.spoke_activate(args.spoke)
        elif args.command == "spoke-publish":
            result = sync.spoke_publish(args.spoke, args.exchange_id, _json_loads(args.result))
        elif args.command == "spoke-report-publish":
            result = sync.spoke_report_publish(args.spoke, _json_loads(args.result))
        elif args.command == "spoke-handoff":
            result = sync.spoke_handoff(args.spoke, args.exchange_id)
        elif args.command == "hub-result":
            result = sync.hub_close(args.spoke, args.exchange_id)
        elif args.command == "hub-sync":
            result = sync.hub_sync()
        elif args.command == "summary":
            result = sync.summary()
        elif args.command == "status":
            result = sync.status(args.spoke)
        else:
            result = sync.verify()
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        return 0
    except CommitIndeterminate as exc:
        status = "ERROR"
        error_category = "indeterminate_commit"
        print(json.dumps({
            "outcome": "INDETERMINATE",
            "spoke_id": exc.spoke_id,
            "exchange_id": exc.exchange_id,
            "assignment_sha256": exc.assignment_sha256,
            "message": str(exc),
        }, separators=(",", ":")), file=sys.stderr)
        return 3
    except (SyncError, OSError, ValueError) as exc:
        status = "ERROR"
        if isinstance(exc, SyncError):
            error_category = "sync_error"
        elif isinstance(exc, OSError):
            error_category = "io_error"
        else:
            error_category = "value_error"
        print(json.dumps({"error": str(exc)}, separators=(",", ":")), file=sys.stderr)
        return 2
    except Exception:
        status = "ERROR"
        error_category = "internal_error"
        raise
    finally:
        duration_ms = (time.perf_counter_ns() - started_ns) // 1_000_000
        _append_operation_log(args.command, duration_ms, status, error_category)


if __name__ == "__main__":
    raise SystemExit(main())
