# PROJECT SYNC report publish handoff

## Changes

- `project_sync.py`: added `spoke-report-publish --spoke 01..05 --result '<JSON object>'` and the matching `ProjectSync.spoke_report_publish` API. It accepts only a validated `CLOSED` state, validates the result with the existing payload bounds, creates a fresh UUID exchange, and atomically commits `SPOKE_READY` through the existing local-authority and pinned Drive mirror path. Since schema v1 requires an assignment object for `SPOKE_READY`, reports use the explicit marker `{"report_only":true}`; no Hub assignment is created. Existing `hub-sync` collects the result and closes the state.
- `test_project_sync.py`: added report transition, result preservation, fresh exchange, rejection without mutation, invalid/oversized payload, and existing assignment workflow coverage. Updated the test pin fixture and related expectations to the implementation's active spoke range 01–05.
- `HANDOFF.md`: this implementation and rollback note.

## Verification

- `python3 -m unittest -v test_project_sync`: **PASS**, 29 tests.
- `python3 -m py_compile project_sync.py test_project_sync.py`: **PASS**.
- No deployment or live Drive operation was performed as part of this change.

## Rollback

To remove this feature, revert the `spoke_report_publish` method and the `spoke-report-publish` parser/dispatch additions in `project_sync.py`, then remove the report-publish tests from `test_project_sync.py`. The test fixture edits align the tests with active spokes 01–05 and can remain. Remove this `HANDOFF.md` if the handoff record should also be reverted. The feature has no state migration and writes only through the existing PROJECT SYNC atomic commit and pinned replacement behavior.
