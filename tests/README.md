# Tests

Bundled tests ship with their components. Some were written against a live Lab, so they need
fixtures or assets deliberately excluded from this private review tree. The outcomes below
record the Phase 7 checks run against the integrated Phase 5 baseline.

## Environment

- The checks use the current Python 3 and Node.js runtimes available to the executor.
- Bundled suites use the standard library. No excluded runtime assets were recreated.

## Recorded outcomes

| Suite | Command | Result |
| --- | --- | --- |
| lab-blog site | `PYTHONDONTWRITEBYTECODE=1 python3 -B examples/lab-blog/tests/test_site.py` | PASS - 3 tests |
| lab-blog daily publish | `PYTHONDONTWRITEBYTECODE=1 python3 -B examples/lab-blog/tests/test_daily_publish.py` | PASS - 8 tests |
| Mission Control lab dashboard | `node components/mission-control/lab-dashboard/tests/test.js` | PASS |
| Neural adapter suite | `PYTHONDONTWRITEBYTECODE=1 python3 -B components/neural/tests/test_neuralctl.py` | PASS - 103 tests; the 512/513 boundary fixture adds the 513th record to the existing tree |
| Mission Control bridge suite | `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=components/mission-control/tests:components/mission-control python3 -B components/mission-control/tests/test_bridge.py` | PASS - 18 tests, 3 excluded Research Bureau tests skipped because fixtures/assets are absent (21 cases discovered) |
| Mission Control usage jobs | `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=components/mission-control/tests:components/mission-control python3 -B components/mission-control/tests/test_usage_jobs.py` | PASS - 8 tests; date-window helpers accept an optional fixed `now` used by tests, while production defaults remain UTC current time |
| Project Sync HAL worker | `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=components/project-sync:components/project-sync/tests python3 -B components/project-sync/tests/test_hal_project_sync.py` | PASS - 18 tests |
| Project Sync work status | `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=components/project-sync:components/project-sync/tests python3 -B components/project-sync/tests/test_work_status.py` | PASS - 26 tests |
| Project Sync local repair | `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=components/project-sync:components/project-sync/tests python3 -B -m unittest -v test_project_sync_local_repair` | PASS - 13 tests. The tests now define an isolated in-memory Drive fixture from the production pin, metadata, download, and upload behavior; each test uses temporary local state, pin, log, download, and upload paths. No production code changed. |
| Python / JavaScript syntax | `PYTHONDONTWRITEBYTECODE=1 python3 -B tools/verify_repo.py .` | PASS - 25 Python files, 7 JavaScript files |
| Command Centre | `node components/mission-control/tests/test_command_centre.js` | SKIP - excluded pre-edit backup baseline is absent |
| Neural refresh | `node components/mission-control/tests/test_neural_refresh.js` | SKIP - excluded `components/neural/index.html` is absent |
| Change Tracker | `node components/mission-control/tests/test_change_tracker.js` | SKIP - excluded `components/mission-control/app.js` is absent |

The prerequisite-dependent browser suites above are limitations, not passes. Their wrapper
scripts may print `SKIP` and exit zero when an excluded prerequisite is absent; that exit code
does not mean the suite ran or passed. The local-repair fixture is test-only and verifies the
documented production behavior without live Drive access. The test was run through unittest
discovery because direct execution of this module does not invoke the test runner.

## Running everything

```sh
python3 tools/scan_private.py .
python3 tools/verify_repo.py .
node components/mission-control/lab-dashboard/tests/test.js
(cd examples/lab-blog && python3 tests/test_site.py && python3 tests/test_daily_publish.py)
```
