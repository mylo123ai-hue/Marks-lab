# Per-file privacy and security review

Method: every file in the candidate was passed through two scanners - detect-secrets 1.5.0
(all 27 default plugins, --all-files) and the repository's own tools/scan_private.py
(private paths, hostnames, tailnet names, emails, IPv4, token and private-key patterns).
Files produced by this clearance pass (manifest, docs, synthetic example content) were
reviewed by construction. No secret values are recorded here.

Findings summary: 5 files carried scanner hits; all 5 were inspected and confirmed false
positives (test fixtures, masked placeholders and SHA-256 content digests).

| File | Review verdict |
| --- | --- |
| `.env.example` | clean: no finding (detect-secrets + scan_private) |
| `.gitignore` | clean: no finding (detect-secrets + scan_private) |
| `.secrets.baseline` | clean: no finding (detect-secrets + scan_private) |
| `LICENSE` | clean: no finding (detect-secrets + scan_private) |
| `LICENSING.md` | clean: no finding (detect-secrets + scan_private) |
| `README.md` | clean: no finding (detect-secrets + scan_private) |
| `SECURITY.md` | clean: no finding (Phase 7 scan_private) |
| `components/code3/README.md` | clean: no finding (detect-secrets + scan_private) |
| `components/code3/TWO_HOUR_CYCLE_TEMPLATE.md` | clean: no finding (detect-secrets + scan_private) |
| `components/code3/acceptance/specs/1.json` | clean: no finding (detect-secrets + scan_private) |
| `components/code3/acceptance/specs/2.json` | clean: no finding (detect-secrets + scan_private) |
| `components/code3/acceptance/specs/3.json` | clean: no finding (detect-secrets + scan_private) |
| `components/code3/acceptance/specs/4.json` | clean: no finding (detect-secrets + scan_private) |
| `components/code3/acceptance/specs/5.json` | clean: no finding (detect-secrets + scan_private) |
| `components/code3/bin/code3` | clean: no finding (detect-secrets + scan_private) |
| `components/code3/brute_force.py` | clean: no finding (detect-secrets + scan_private) |
| `components/code3/config.example.json` | clean: no finding (detect-secrets + scan_private) |
| `components/code3/core.py` | clean: no finding (detect-secrets + scan_private) |
| `components/code3/dashboard.py` | clean: no finding (detect-secrets + scan_private) |
| `components/code3/schemas/completion-v2.schema.json` | clean: no finding (detect-secrets + scan_private) |
| `components/hal/AGENTS.md` | clean: no finding (detect-secrets + scan_private) |
| `components/hal/IDENTITY.md` | clean: no finding (detect-secrets + scan_private) |
| `components/hal/LAB_CORE.md` | clean: no finding (detect-secrets + scan_private) |
| `components/hal/README.md` | clean: no finding (detect-secrets + scan_private) |
| `components/hal/ROUTING_REGISTRY.json` | clean: no finding (detect-secrets + scan_private) |
| `components/hal/ROUTING_REGISTRY.md` | clean: no finding (detect-secrets + scan_private) |
| `components/hal/SOUL.md` | clean: no finding (detect-secrets + scan_private) |
| `components/mission-control/bridge.py` | clean: no finding (detect-secrets + scan_private) |
| `components/mission-control/index.html` | clean: no finding (detect-secrets + scan_private) |
| `components/mission-control/lab-dashboard/app.js` | clean: no finding (detect-secrets + scan_private) |
| `components/mission-control/lab-dashboard/index.html` | clean: no finding (detect-secrets + scan_private) |
| `components/mission-control/lab-dashboard/styles.css` | clean: no finding (detect-secrets + scan_private) |
| `components/mission-control/lab-dashboard/tests/test.js` | clean: no finding (detect-secrets + scan_private) |
| `components/mission-control/tests/test_bridge.py` | reviewed: scanner finding audited as false positive - Secret Keyword: negative-test fixture (must-not-escape) |
| `components/mission-control/tests/test_change_tracker.js` | clean: no finding (detect-secrets + scan_private) |
| `components/mission-control/tests/test_command_centre.js` | clean: no finding (detect-secrets + scan_private) |
| `components/mission-control/tests/test_neural_refresh.js` | clean: no finding (detect-secrets + scan_private) |
| `components/mission-control/tests/test_usage_jobs.py` | clean: no finding (detect-secrets + scan_private) |
| `components/mission-control/usage_jobs.py` | clean: no finding (detect-secrets + scan_private) |
| `components/mission-control/verify.py` | clean: no finding (detect-secrets + scan_private) |
| `components/neural/C0_TO_OPENCLAW.md` | clean: no finding (detect-secrets + scan_private) |
| `components/neural/OPENCLAW_TO_C0.md` | reviewed: scanner finding audited as false positive - Hex High Entropy String: content SHA-256 digests in a worked example |
| `components/neural/README.md` | clean: no finding (detect-secrets + scan_private) |
| `components/neural/neuralctl` | clean: no finding (detect-secrets + scan_private) |
| `components/neural/tests/test_neuralctl.py` | reviewed: scanner finding audited as false positive - Secret Keyword: masked placeholder + test fixture |
| `components/project-sync/HANDOFF.md` | clean: no finding (detect-secrets + scan_private) |
| `components/project-sync/PROJECT_SYNC_LOCAL_MIGRATION.md` | clean: no finding (detect-secrets + scan_private) |
| `components/project-sync/hal_project_sync.py` | clean: no finding (detect-secrets + scan_private) |
| `components/project-sync/project_sync.py` | clean: no finding (detect-secrets + scan_private) |
| `components/project-sync/tests/test_hal_project_sync.py` | clean: no finding (detect-secrets + scan_private) |
| `components/project-sync/tests/test_project_sync_local_repair.py` | clean: no finding (detect-secrets + scan_private) |
| `components/project-sync/tests/test_work_status.py` | clean: no finding (detect-secrets + scan_private) |
| `components/project-sync/ui/index.html` | clean: no finding (detect-secrets + scan_private) |
| `components/project-sync/work_status.py` | clean: no finding (detect-secrets + scan_private) |
| `components/wiki/current_state_snapshot.py` | clean: no finding (detect-secrets + scan_private) |
| `components/wiki/dashboard_snapshot.py` | clean: no finding (detect-secrets + scan_private) |
| `components/wiki/model_routing_health.py` | clean: no finding (detect-secrets + scan_private) |
| `components/wiki/semantic_router_routing_writer.mjs` | clean: no finding (detect-secrets + scan_private) |
| `docs/ARCHITECTURE.md` | clean: no finding (detect-secrets + scan_private) |
| `docs/DEPS_AND_PROVENANCE.md` | clean: no finding (detect-secrets + scan_private) |
| `docs/GOVERNANCE.md` | clean: no finding (detect-secrets + scan_private) |
| `docs/HAL_PUBLIC_REVIEW.md` | clean: no finding (detect-secrets + scan_private) |
| `docs/SECURITY_AND_SANITIZATION.md` | clean: no finding (detect-secrets + scan_private) |
| `docs/SETUP.md` | clean: no finding (detect-secrets + scan_private) |
| `examples/bargain-hunter/capability.js` | clean: no finding (detect-secrets + scan_private) |
| `examples/lab-blog/scripts/build.py` | clean: no finding (detect-secrets + scan_private) |
| `examples/lab-blog/scripts/daily_publish.py` | clean: no finding (detect-secrets + scan_private) |
| `examples/lab-blog/site/assets/site.css` | clean: no finding (detect-secrets + scan_private) |
| `examples/lab-blog/site/index.html` | clean: no finding (detect-secrets + scan_private) |
| `examples/lab-blog/site/posts/autonomy.html` | clean: no finding (detect-secrets + scan_private) |
| `examples/lab-blog/site/posts/capability.html` | clean: no finding (detect-secrets + scan_private) |
| `examples/lab-blog/site/posts/current-state.html` | clean: no finding (detect-secrets + scan_private) |
| `examples/lab-blog/site/posts/final-proofs.html` | clean: no finding (detect-secrets + scan_private) |
| `examples/lab-blog/site/posts/origin.html` | clean: no finding (detect-secrets + scan_private) |
| `examples/lab-blog/site/posts/phase-1.html` | clean: no finding (detect-secrets + scan_private) |
| `examples/lab-blog/site/posts/phase-2.html` | clean: no finding (detect-secrets + scan_private) |
| `examples/lab-blog/site/posts/phase-3.html` | clean: no finding (detect-secrets + scan_private) |
| `examples/lab-blog/site/posts/roles.html` | clean: no finding (detect-secrets + scan_private) |
| `examples/lab-blog/site/posts/simplify.html` | clean: no finding (detect-secrets + scan_private) |
| `examples/lab-blog/site/posts/sync.html` | clean: no finding (detect-secrets + scan_private) |
| `examples/lab-blog/tests/test_daily_publish.py` | clean: no finding (detect-secrets + scan_private) |
| `examples/lab-blog/tests/test_site.py` | clean: no finding (detect-secrets + scan_private) |
| `examples/pdf-style/charcoal_amber_v2.py` | clean: no finding (detect-secrets + scan_private) |
| `manifest/allowlist.json` | reviewed: scanner finding audited as false positive - Hex High Entropy String: our own SHA-256 provenance digests |
| `manifest/exclusions.md` | clean: no finding (detect-secrets + scan_private) |
| `manifest/file-review.md` | clean: no finding (detect-secrets + scan_private) |
| `manifest/manifest.json` | reviewed: scanner finding audited as false positive - Hex High Entropy String: our own SHA-256 provenance digests |
| `manifest/sanitization.md` | clean: no finding (detect-secrets + scan_private) |
| `tests/README.md` | clean: no finding (detect-secrets + scan_private) |
| `tools/scan_private.py` | clean: no finding (detect-secrets + scan_private) |
| `tools/verify_repo.py` | clean: no finding (detect-secrets + scan_private) |

Phase 7: the integrated baseline contains 91 tracked files. `tools/scan_private.py` reviewed
99 text files in the working tree and reported no findings. The historical detect-secrets
results above are carried forward from Phase 4, not represented as a Phase 7 rerun.

Total tracked files reviewed: 91
