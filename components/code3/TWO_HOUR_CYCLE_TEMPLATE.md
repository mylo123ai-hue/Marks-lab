# HAL → CODE3: bounded native engineering cycle

This reusable template retains its historical filename. It grants no authority
and makes no two-hour endurance claim. HAL supplies current bounded authority.

**Authorized target:** `<one project, existing workdir, exact editable paths>`.
**Goal:** `<specific measurable engineering outcome>`.
**Scope / DO NOT:** `<explicit permitted changes and exclusions>`. Preserve
unrelated behavior and interfaces. Make ordinary reversible project-local
backups before editing. Do not alter CODE3 or its execution infrastructure,
shared Codex settings, services, HAL, PROJECT SYNC, Neural, Gateway, credentials,
permissions, network/auth/exposure or unrelated projects. No scope expansion.

**Allowance:** `<explicit finite max_runtime_seconds and in-session repair budget>`.
Reserve an appropriate final verification/recovery margin within that allowance.
The cap is an upper safety limit, not a minimum duration. Do not extend it,
launch follow-on sessions, resume paid work or inflate activity with idle waits.
HAL's current invocation is one hour: a longer pilot requires separately
approved integration work. This template does not authorize one.

**Native working contract — one session:**
1. Plan: inspect current code, tests and evidence; identify the smallest change
   and a reversible baseline within the supplied scope.
2. Build: implement that change and record material decisions.
3. Test: reproduce failures, run focused/regression checks and record actual
   commands/results; diagnose and repair ordinary errors inside this session.
4. Review: inspect the diff, scope, criterion coverage, test evidence and rollback.
5. Prioritise: address remaining authorized failures within the allowance; return
   truthful incomplete/blocked when safe continuation is exhausted. Potential
   follow-up outside completed scope is reported, never silently implemented.

Do not add nested agents, an outer execution loop, a separate reviewer service,
daemon, queue, scheduler, watcher or competing state store. CODE3 is subordinate
to HAL and cannot repair or verify its own execution infrastructure.

**Expected criteria file (normal V2 jobs):**
```json
{"version":2,"criteria":[
  {"id":"SCOPE","description":"Changes stay in the exact authorized target and paths"},
  {"id":"BUILD","description":"The requested measurable behavior is implemented"},
  {"id":"TEST","description":"Named acceptance and regression checks pass with observed results"},
  {"id":"REVIEW","description":"Diff/scope review, recovery steps and remaining limitations are reported"}
]}
```
Replace descriptions with the specific authorized outcome/checks before submission.
HAL retains a stable submission key and task ID with the exact specification.
Use --contract-file, --submission-key, --task-id, --receipt-json and the approved
runtime limit. A committed receipt is not proof of activation or completion.

Keep the raw title <=256 UTF-8 bytes and prompt <=2 MiB. Use 1–32 criteria with
unique IDs <=64 ASCII characters and descriptions <=1,000 raw characters,
including padding. The CLI contract file is <=65,536 bytes. Capacity rejection
does not authorize deleting historical jobs or changing Neural's limits.
At directory capacity, use the original stable key/specification to recover an
existing receipt; a different key is a new submission and can be refused.

Large prompt/contract/result values use hash-verified job-local artifacts;
retrieve with core.read(job_directory) or the dashboard evidence endpoint.
Never treat an empty inline artifact placeholder as missing acceptance evidence
or skip retrieval. A missing/corrupt artifact is unavailable evidence, not PASS.
Completion JSON must fit the documented UTF-8 and escaped-event byte budgets;
references preserve complete accepted reports without truncating criteria.

**Return:** V2 JSON with every expected criterion ID exactly once, typed outcomes,
verification check/observed evidence, provenance=executor_reported, blockers,
unknown, reason and review summary/prioritized remaining/rollback. Completed
requires all met/passed declarations, no blockers/unknowns and reason=null.
Otherwise use incomplete, not_started, blocked or action_required truthfully.
ACTION_REQUIRED is only for a genuine owner decision/authority gap with explicit
blockers. Never infer independent proof from a model declaration or exit code.

**HAL reconciliation:** Read the CODE3 job/report, inspect real criterion evidence
and obtain applicable deterministic Neural/runtime observations. CODE3's versioned
task_status is engineering-only; HAL owns the whole-task DONE/BLOCKED/ACTION_REQUIRED
result through existing PROJECT SYNC. Neither template nor prior handoff enlarges
authority. Legacy V1/BF consumers remain on their existing protocol.
