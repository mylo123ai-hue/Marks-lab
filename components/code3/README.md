# CODE3

CODE3 is a durable FIFO queue and dashboard around native Codex execution.
Each LGM-approved job starts exactly one Codex session in its approved workdir,
using the requested model and reasoning setting. Native Codex runs with
`danger-full-access`, so the labuser OS account's permissions are the filesystem
boundary beyond the starting workdir. The authorized job scope governs what
the job may change. CODE3 prepends
a short instruction forbidding ordinary jobs from modifying its own
`/opt/lab/.openclaw/code3` control/runtime tree; CODE3 maintenance runs
outside CODE3 under separate explicit owner authorization. CODE3 does not add
an outer checks, retry, alternate model, or Security stage.

The worker runs one job at a time. Process execution, engineering acceptance,
verification, and publishing are recorded separately. A zero Codex exit is only
process success: overall `PASS` additionally requires a machine-checkable final
`CODE3_ENGINEERING_COMPLETION_V1` object (legacy) or an opted-in V2 object,
with completed status, met criteria and passed check declarations. V2 matches
the exact submitted criterion IDs. Missing evidence, typed incomplete/blocked
outcomes, unmet criteria or failed/not-run checks record `NEEDS_REVIEW`;
a nonzero exit records `FAIL`. Negative-test evidence may use words such as
"blocked" or "incomplete" without becoming a failure outcome. These are
validated **executor reports**, not independent proof that the work or tests
passed. Publishing and `FINISHED` notices require process success and accepted
reports; publish failure records `NEEDS_REVIEW`. HAL owns whole-task completion.
Jobs persist in `jobs/<id>/job.json`; an interrupted in-flight job is marked
`NEEDS_REVIEW` when the worker restarts, and waiting jobs remain queued. Native
Codex runs have no wall-clock limit unless a job supplies
`max_runtime_seconds`. When supplied, it must be a JSON integer from 1 through
86,400 seconds (24 hours); booleans, floats, strings, and values outside that
range are rejected. An omitted field keeps the existing unlimited behavior,
including for older queued records. The configured limit is persisted with the
job and shown in its handoff. At the monotonic deadline CODE3 sends TERM to the
Codex process group, waits five seconds, then sends KILL if any group member
remains. The worker waits for the process group to disappear before starting
the next FIFO job. Cleanup is checked even after successful parent exit and
closed stdout. Confirmation after KILL has a finite two-second allowance;
if ownership-group disappearance cannot be confirmed, the record retains
`cleanup_confirmed: false` and the queue refuses further execution, including
after worker restart. An external administrator must establish safety and
explicitly reconcile that record; never blindly kill a reused PID or clear the
interlock just to release work. This applies to owned process groups, not
unrelated services; processes escaping their group are outside this guarantee.
A runtime limit expiry is terminal `NEEDS_REVIEW`, records
`engineering.termination_reason: "runtime_limit"`, the configured limit,
observed runtime, and termination outcome, and does not retry or create another
attempt. Any final output and usage already received are retained. Event
activity timestamps, token usage, and Codex's final message are retained.
CODE3 prepends a completion contract requiring that structured final message;
`engineering.process_success`, `engineering.acceptance`, `engineering.verification`,
and `engineering.completion_evidence` preserve the distinct outcomes. The
sanitized final message and the handoff retain the underlying evidence.

Native `thread.started` identification is retained when available. At most
eight diagnostic category/source pairs are retained; stderr classification
inspects at most 8192 bytes while draining the stream. Raw stderr, event error
messages, commands and transcripts are not persisted. Malformed/error event
streams cannot silently produce a successful engineering outcome. Diagnostic
categories support investigation but are not a complete error transcript.

Jobs may include an optional `not_before` ISO 8601 timestamp with an explicit
timezone. CODE3 stores it in UTC (`Z`) form and starts the job no earlier than
that time. FIFO order is preserved among jobs currently eligible to run, so a
future scheduled job does not hold up ordinary work. If only future jobs
remain, the socket-activated worker waits for the earliest scheduled time and
also wakes for new submissions. Overdue waiting jobs run as soon as the worker
activates. Submit one with `--not-before 2026-10-03T22:30:00Z`.

On completion CODE3 writes `jobs/<id>/HANDOFF.md` with the title, job ID,
result, model, runtime, token count, and final Codex message. Before a run,
CODE3 looks for the newest terminal job with the same normalized workdir and a
handoff. If found, only that handoff is appended after the current task as
clearly marked prior context; the current task remains authoritative. No old
transcripts are replayed. Existing records are not migrated.

Terminal engineering facts are committed with `finalization.status=PENDING`
before writing the derived handoff, then READY after success. Worker activation
recovers at most 32 missing/pending reports from job.json. Recovery runs no
Codex and sends no notifications, even without a previous notice marker.
Existing at-most-once notice markers are preserved. Consequently a crash can
leave a notice unattempted; durable job/report retrieval remains authoritative.
The dashboard remains read-only and does not trigger recovery.

## Owner workflow

`DISCUSS` defines the goal and scope. `GO` authorizes read-only investigation.
`LGM` is the owner authorization to execute the agreed change and submit work.
Every queued job must carry the LGM approval flag. Workdirs must be existing
directories and cannot be CODE3's control directory, an ancestor, or a
descendant of it. CODE3's dashboard is loopback-only and read-only.

## Submit a job

```sh
/opt/lab/.openclaw/code3/bin/code3 "Short title" /path/to/task-prompt.txt \
  --workdir /opt/lab/.openclaw/path/to/project \
  --model gpt-6-luna --reasoning high --lgm-approved
```

Optionally bound wall-clock runtime with `--max-runtime-seconds 7200` (integer
1–86400). Omission preserves unlimited behavior. Expiry terminates the existing
Codex process group and leaves the job in `NEEDS_REVIEW` with timeout evidence.

```sh
/opt/lab/.openclaw/code3/bin/code3 "Bounded task" /path/to/task-prompt.txt \
  --workdir /opt/lab/.openclaw/path/to/project \
  --max-runtime-seconds 7200 --lgm-approved
```

The title and prompt file are required. `--workdir`, `--model`, and
`--reasoning` select the job context and native Codex settings. `--lgm-approved`
is required. There is no `--check` option.

### Stable submission identity

Default CLI stdout remains one committed job ID, and `core.submit(spec)` still
returns that string. A socket wake failure no longer loses the committed ID;
it does not prove activation or job start. Callers needing activation evidence
use `--receipt-json` / `submit(spec, receipt=True)`. The receipt contains job_id,
committed, deduplicated, state_at_receipt and wake.status (SIGNALED,
UNCONFIRMED or NOT_NEEDED). A signal is not proof of execution.

Use `--submission-key stable-caller-key` for safe transport resubmission. Under
the existing queue flock, an identical normalized specification returns the
same job, even if terminal. A different specification with that key is rejected.
Unreadable history fails keyed deduplication closed. Preserve the key/spec
across uncertain delivery; use a new key only for separately authorized work.
Unkeyed identical submissions remain distinct intentional jobs. Deduplication
uses existing job records and no additional state store. `--task-id` is optional
correlation, never authority. No automatic paid retry or resume is introduced.

### Versioned bounded agentic contract

An optional `--contract-file /path/to/contract.json` contains:

```json
{"version":2,"criteria":[
  {"id":"A1","description":"The specific requested behavior and authorized paths"},
  {"id":"A2","description":"Named regression checks pass with observed evidence"}
]}
```

IDs are unique (1–32 criteria). The equivalent API field is `contract`.
V2 normal jobs use native `--output-schema completion-v2.schema.json`; failure
outcomes are representable and do not require a forced completed declaration.
The result must use CODE3_ENGINEERING_COMPLETION_V2, exactly the submitted IDs
once each, typed acceptance/check outcomes, executor_reported provenance,
blockers/unknown arrays, reason and review summary/remaining/rollback.
Completed requires met/passed declarations, nonempty evidence, no blockers or
unknowns and reason=null. The review's remaining list is prioritized possible
follow-up outside completed scope; unmet authorized criteria remain incomplete.
Unknown/duplicate IDs, downgrade to V1, duplicate JSON keys and false independent
provenance are rejected. V1 jobs and BF's existing trailer remain compatible;
BF does not opt into this schema. No model invocation/schema interoperability
claim is inferred from offline tests; paid live validation requires approval.

The native-session instruction is **plan → build → test → review → prioritise**:
inspect current evidence; make reversible project-local backups; implement;
reproduce/repair ordinary errors and rerun checks; inspect diff/scope and
acceptance; prioritize remaining in-scope repairs within the same session.
No outer loop, nested agent/session, separate reviewer or infrastructure is
added. Stop truthfully when safe continuation or authority is exhausted.

New terminal records add task_status_version=1, task_status, task_reason and
task_status_scope=CODE3_ENGINEERING_ONLY, preserving PASS/FAIL/NEEDS_REVIEW:
- DONE: process success and accepted engineering report; **not HAL completion**.
- BLOCKED: engineering cannot safely finish, is incomplete or cannot be verified.
- ACTION_REQUIRED: V2 explicitly reports owner_decision/authority_gap with blockers.

HAL must still establish whole-task acceptance and obtain applicable independent
Neural/runtime evidence. Existing acceptance/verification PASS fields describe
the report gate; completion_evidence.independent_verification is false. Dashboard
engineering_status exposes these distinctions, cleanup/diagnostic/session data,
runtime cap, report and notice status; historical missing fields remain unknown.

Units: `code3-worker.socket`, `code3-worker.service`, and
`code3-dashboard.service`. The dashboard listens on loopback port 18832 and is
exposed to the tailnet at `/code3/` on HTTPS 8443.

## Optional private static publish

An LGM-approved job may request a private static Tailscale Serve path with:

    code3 TITLE PROMPT --workdir /opt/lab/.openclaw/example --publish-path /example/ --lgm-approved

Native Codex uses the same `danger-full-access` execution setting for publish
jobs. Only after process success and verified engineering acceptance, CODE3 may
publish that exact approved workdir as a static directory on the existing
tailnet-only HTTPS 8443 Serve endpoint.

Publish is intentionally narrow:
- one top-level /name/ path only;
- /code3/, /chess/, and / cannot be claimed;
- an existing different handler is never overwritten;
- no Funnel/public exposure or Tailscale auth/network configuration;
- publish failure changes the job result to NEEDS_REVIEW;
- publish evidence is recorded in job.json and HANDOFF.md.

Omit --publish-path for normal engineering-only jobs.

## Bounded Brute Force V1

An owner may authorize one bounded Brute Force run for an existing workdir and
an explicit target prompt. Save a run specification such as:

```json
{
  "title": "Polish the approved artifact",
  "prompt": "Improve the report layout in this project; keep changes within this workdir.",
  "workdir": "/opt/lab/.openclaw/path/to/project",
  "approved": true,
  "max_passes": 4
}
```

Run it in the foreground with `python3 brute_force.py RUN_SPEC.json`. The
default model/reasoning is `gpt-6-luna` / `high`; each pass is submitted as a
normal FIFO CODE3 job with `source: "brute_force"`. An optional `not_before`
field accepts the same timezone-required ISO 8601 timestamps as CODE3 jobs.
The run record is persisted immediately. For a future `not_before`, the
controller waits while owning its per-run lock. Once due, it submits Pass 1
with the original `not_before` through CODE3's existing FIFO.
The CODE3 job is therefore visible in the dashboard only after submission;
its S and B markers remain visible then. Later passes remain sequential and
start after the preceding pass completes. The
runner waits for each persisted terminal job before submitting another, and
stops on failure, a block, an ambiguous assessment, a reported scope breach, two consecutive
`NO_IMPROVEMENT` outcomes, or the pass ceiling. The inspectable controller
record is written to `brute-force-runs/<run_id>.json`. A run requires one
owner LGM approval for its bounded scope and maximum pass count.
The state record retains the validated specification and active CODE3 job. If
the foreground controller is interrupted, resume it with
`python3 brute_force.py --resume RUN_ID`; it continues waiting for the recorded
job and does not submit a duplicate pass.
Multiple future run records can coexist. Separate due runs may submit normally;
CODE3 is the sole execution queue. Per-run locks prevent two controllers from
submitting the same run concurrently. Scheduled runs remain durable but absent
from CODE3's queue until their controller reaches the due time and submits.
A stopped controller requires explicit separately authorized `--resume`;
there is no background run-resume service.


## Reusable two-hour improvement cycle

Use [TWO_HOUR_CYCLE_TEMPLATE.md](TWO_HOUR_CYCLE_TEMPLATE.md) as the HAL-to-CODE3 handoff skeleton. It is documentation only; it adds no task type or orchestration.

The filename retains historical naming, not an endurance guarantee. Runtime is
an upper allowance, not productive-duration evidence. HAL's current one-hour
invocation remains a separately gated dependency. Do not start a longer live
pilot before separately approved integration work. Neural's limits remain
unchanged; the storage/admission contract below respects them.

## Compact records and complete evidence (record_version=2)

Every new `job.json` write is serialized as UTF-8 and refused before replacing
the canonical file if it exceeds 16,384 bytes. Admission reserves 8,192 bytes
for lifecycle metadata before changing the sequence or creating a directory.
Job identity, state, approval, workdir/model, task correlation, criterion IDs,
process/safety status, usage, finalization and notification markers stay inline.
No historical job is migrated or rewritten by this format change.

Prompt, contract and final_output values exceeding 2,048 serialized bytes are
stored atomically as job-local `evidence-FIELD-SHA256.json` files, mode 0600.
`evidence_artifacts[FIELD]` records version=1, file, SHA-256 and exact byte count.
The inline placeholder is empty text (or null for contract), never an abbreviated
acceptance report. `contract_version` and `expected_criterion_ids` remain inline.
Files and parent directory entries are fsynced before committing references.
Unchanged immutable artifacts are verified and reused during metadata updates;
corrupt existing content is refused, not overwritten or silently ignored.
An artifact write failure cannot commit a PASS that references missing evidence.
Interrupted writes can leave unreferenced artifacts; no automatic deletion is
introduced. They are not new jobs or a separate state owner.

`core.read(job_directory)` hydrates and verifies references. `all_jobs()` reads
compact metadata for bounded queue/dashboard scans. Execution, BF waiting and
handoff generation use verified hydration; missing/corrupt/symlinked evidence
fails closed. Handoffs include the full small final message; above 65,536 UTF-8
bytes they include its immutable artifact reference, hash and retrieval method,
keeping the existing Accounts attachment below its 2 MiB limit. The read-only
dashboard exposes references and `GET /code3/api/evidence/JOB_ID/FIELD` for
prompt, contract or final_output. Its UI loads full output on demand. Integrity
failure returns HTTP 409; paths are constrained to a job ID and named field.
Credential rejection/redaction is retained; stored final evidence is the exact
redacted message validated by the completion gate. No raw stderr is retained.

Input budgets apply to raw values, including padding: title <=256 UTF-8 bytes,
prompt <=2,097,152, workdir <=4,096, publish path <=256. Models must match Neural's
bounded identifier syntax. Criteria remain 1–32 unique IDs <=64 ASCII characters;
descriptions are nonblank, <=1,000 raw characters including whitespace, and the
serialized contract is <=262,144 UTF-8 bytes (CLI contract file <=65,536 bytes).
Submission keys/task IDs retain their existing 128-character bound. Impossible
metadata/contracts are refused before work is admitted. Finite usage counters
also prevent unbounded metadata growth.

V2 schema character bounds are retained (evidence 4,000, check 1,000, review
summary/rollback 4,000, blockers/unknown/remaining 32 x 2,000). Unicode scalar
characters can require four UTF-8 or twelve escaped JSON bytes. In addition to
the schema, completion validation requires <=8,388,608 UTF-8 final bytes and
`len(json.dumps(final, ensure_ascii=True).encode('ascii')) + 4096 <= 16777216`.
The native event reader captures up to 16,777,216 bytes per event. This covers
the maximal ordinary serialized V2 reports, including emoji/control escaping,
and rejects excessive padding or impossible wire representations. Oversized or
malformed nonconforming events are explicitly diagnosed and cannot pass; this
does not promise unbounded event logging. Full accepted evidence is preserved,
never shortened to make the record or acceptance checks pass.

The submission flock counts **all** jobs-root entries before sequence/directory
mutation. At 1,024 entries a new job is refused. Stable-key lookup precedes that
check, so a matching committed job is still recoverable at capacity; mismatched
specifications remain rejected. The queue sequence can retain gaps after I/O
failure, as before. There is no history deletion, migration or automatic archive.

## Persistent interlock and source downgrade guard

Native execution persists a cleanup-pending preparation marker before spawning,
then its owned process group before sending the prompt. Confirmed cleanup replaces that marker at terminal
commit. Unconfirmed cleanup persists across restarts and prevents the next job.
No automatic process signalling based on stale/reused IDs or latch clearing is
introduced. During active execution cleanup is still pending; a worker restart
with this marker requires external reconciliation, not an automatic resume.

Blocked socket activations drain bounded pending wake connections, attempt at
most 32 derived terminal handoff recoveries, close their listener and exit 0.
Under the unchanged Restart=on-failure policy this expected blocked state does
not trigger automatic failure restarts. Repeated callers may cause further
clean activations; none executes engineering or resends a notification. Recovery
is derived only. The latch is independent of the last 30 dashboard history items:
`queue_safety` exposes blocked, reason and all affected job IDs.

Before any separately authorized old-worker rollback, gate new submissions,
confirm the worker is inactive, its service cgroup is empty, the queue is stable
and no BF controller is active, then run the **new candidate's**:

    python3 /path/to/repaired-candidate/bin/code3 --rollback-preflight --state-root /opt/lab/.openclaw/code3

The explicit state root selects the intended jobs and existing lock without
changing source/configuration. Omission checks the candidate's own state tree.
Do not infer live safety from a fixture preflight. A missing lock/tree refuses
without creating either. The CLI prints versioned JSON and returns 0 if safe, 2 if refused. It is
a read-only decision under the existing submission lock, not a rollback tool or
a replacement for quiescing admissions. It refuses queued/running V2 jobs,
running records, queued artifact-backed V1 jobs, unresolved cleanup interlocks,
unreadable evidence, or any recorded group still present/uncertain (including
possible PID reuse). It never kills a group, clears a latch or modifies history.
Use explicit reconciliation or forward repair when refused; do not bypass it.

Source rollback restores only the selected source/assets from the approved
permission-preserving backup after a safe gate. Keep **all current** job.json,
queue-sequence.json, queue.lock, job artifacts, handoffs and BF controller records.
Never restore stale queue snapshots. Keep the repaired reader/tool available to
retrieve terminal evidence if old dashboard code lacks artifact support. A
source-only rollback cannot restore old format assumptions for pending work.
The resident dashboard would require a targeted restart after release/rollback;
an idle socket-activated worker loads source on its next activation. The socket,
Neural, HAL, PROJECT SYNC and all unrelated services remain untouched. Any active
worker, unsafe preflight or uncertain ownership blocks a release or rollback.

This is a staged candidate only. Production release, live dashboard restart,
HAL integration and a paid native schema/model pilot require separate LGM.
Initial release also requires quiesced admissions and no active BF controller:
an already-running controller retains its imported old raw-record reader.
Do not modify stale BF controller records or automatically resume them to make
these gates pass. Future authorized controllers load the hydrated reader.
