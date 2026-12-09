# Project Sync local authority

`project_sync.py` now reads operational SYNC state from `project-sync-state/01/SYNC.json` through `project-sync-state/10/SYNC.json`. Each file is validated against the existing schema before use. Missing or invalid local state fails closed; ordinary commands do not recover state from Drive.

## Initial migration or deliberate recovery

Run this command once during cutover, or deliberately when rebuilding local state from the pinned Drive mirror:

```sh
python3 /opt/lab/.openclaw/tools/project_sync.py migrate-from-drive
```

The command reads and validates all ten pinned files before installing any of them. It preserves each SYNC document's fields, exchange ID, timestamp, assignment, and result in canonical JSON. An existing local state directory is retained under a `.pre-migration-*` sibling before the new directory is installed. The command is explicit and never runs as part of status, summary, hub-sync, or another normal operation.

## Writes and Drive mirror

Every state transition is validated and atomically replaced locally with owner-only permissions before Drive is contacted. The mirror step checks the existing pin's metadata/version and uploads by `replace_file_id`; it has no create path and does not retry. A mirror failure leaves the local transition committed and returns `mirror_status: FAILED` with a fixed, secret-safe `mirror_error`. A successful mirror returns `mirror_status: PASS`.

Use the existing `status`, `summary`, `hub-sync`, `hub-assign`, `spoke-activate`, `spoke-publish`, `spoke-handoff`, and `hub-result` commands as before. `verify` checks local state and pinned Drive metadata; it does not use Drive content as operational state.

## Repair verification and rollback

The repair was checked with `python3 -m py_compile project_sync.py test_project_sync.py test_project_sync_local_repair.py` and `python3 -m unittest -q test_project_sync test_project_sync_local_repair`. Migration tests use temporary directories and fake Drive transport. This repair session did not run live migration.

Normal `status` retains `drive_version` as `null`, since it does not contact Drive. Aggregate operations inspect all ten local spokes; the old active-spoke hint cannot hide local work. Mirror failure is reported on the successful transition (or on each collected result), without changing the CLI success exit code. A failed migration installation restores the retained previous directory.

The pre-repair backup is `backups/project-sync-local-repair-20261003T174033685663Z`. Restore its code and tests to roll back the repair; preserve the current local state directory separately. The pin map is unchanged. A rollback to Drive authority requires reconciling any local transitions whose mirrors failed first.
