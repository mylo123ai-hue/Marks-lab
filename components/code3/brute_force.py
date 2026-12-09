"""Foreground, bounded Brute Force V1 runner for CODE3."""
import fcntl
import datetime as dt
import json
import os
import pathlib
import re
import sys
import time
import uuid

import core

RUNS = core.ROOT / "brute-force-runs"
MAX_PASSES = 20
TERMINAL = {"PASS", "FAIL", "NEEDS_REVIEW"}
ASSESSMENT = re.compile(r"^[ \t]*BRUTE_FORCE_ASSESSMENT:[ \t]*(IMPROVED|NO_IMPROVEMENT|BLOCKED)[ \t]*$", re.MULTILINE)
SCOPE = re.compile(r"^[ \t]*BRUTE_FORCE_SCOPE:[ \t]*(IN_SCOPE|OUT_OF_SCOPE)[ \t]*$", re.MULTILINE)
BLOCKERS = re.compile(
    r"\b(?:blocked|unable to proceed|cannot proceed|can't proceed|could not proceed|"
    r"out of scope|scope breach|scope violation|ambiguous success|unable to complete|"
    r"unable to verify|could not verify|uncertain|not sure|unclear|failed|failure|error prevented)\b",
    re.IGNORECASE)


def validate_run(spec):
    if not isinstance(spec, dict):
        raise ValueError("Run must be a JSON object")
    required = {"title", "prompt", "workdir", "approved", "max_passes"}
    if not required <= spec.keys():
        raise ValueError("Run requires title, prompt, workdir, approved, and max_passes")
    if spec["approved"] is not True:
        raise ValueError("One owner LGM approval is required for the bounded run")
    maximum = spec["max_passes"]
    if type(maximum) is not int or not 1 <= maximum <= MAX_PASSES:
        raise ValueError(f"max_passes must be an integer from 1 to {MAX_PASSES}")
    allowed = required | {"model", "reasoning", "run_id", "not_before"}
    if set(spec) - allowed:
        raise ValueError("Unknown run fields")
    model = spec.get("model", "gpt-6-luna")
    reasoning = spec.get("reasoning", "high")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("model must be a nonempty string")
    if reasoning not in {"low", "medium", "high", "xhigh", "max", "ultra"}:
        raise ValueError("Unsupported reasoning value")
    if not isinstance(spec["title"], str) or not spec["title"].strip():
        raise ValueError("title must be a nonempty string")
    if not isinstance(spec["prompt"], str) or not spec["prompt"].strip():
        raise ValueError("prompt must be a nonempty string")
    if core.contains_secret(spec["title"]) or core.contains_secret(spec["prompt"]):
        raise ValueError("Task text appears to contain a credential")
    workdir = core.validate({"title": spec["title"], "prompt": spec["prompt"],
                             "workdir": spec["workdir"], "model": model,
                             "reasoning": reasoning, "approved": True})
    run_id = spec.get("run_id", uuid.uuid4().hex)
    if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run_id):
        raise ValueError("run_id may contain only letters, numbers, _ and -")
    result = {"run_id": run_id, "title": spec["title"], "prompt": spec["prompt"],
            "workdir": workdir, "approved": True, "max_passes": maximum,
            "model": model, "reasoning": reasoning}
    if "not_before" in spec:
        scheduled = core.parse_not_before(spec["not_before"])
        result["not_before"] = core.utc_timestamp(scheduled)
    return result


def classify(row):
    """Return (decision, reason), requiring both explicit terminal lines."""
    if row.get("state") != "PASS":
        return "STOP", "job state is " + str(row.get("state", "missing"))
    engineering = row.get("engineering") or {}
    if engineering.get("exit_code") != 0 or engineering.get("timed_out"):
        return "STOP", "engineering outcome is not a clean exit"
    final = row.get("final_output") or ""
    assessments = ASSESSMENT.findall(final)
    scopes = SCOPE.findall(final)
    if len(assessments) == 1 and len(scopes) == 1:
        if scopes[0] != "IN_SCOPE":
            return "STOP", "pass reported work outside the approved scope"
        if assessments[0] == "BLOCKED":
            return "STOP", "pass reported BLOCKED"
        return assessments[0], "explicit in-scope assessment"
    if BLOCKERS.search(final):
        return "STOP", "native final output indicates failure, block, or ambiguity"
    return "STOP", "missing, malformed, or duplicate terminal assessment"


def pass_prompt(run, number):
    return ("This is Brute Force V1 pass " + str(number) + " of at most " + str(run["max_passes"]) +
            ". Inspect the current artifact state in the approved workdir before acting. Make only an "
            "in-scope improvement under the original approved target and task below. Do not broaden scope, "
            "work outside the approved workdir, or add adjacent requests. If requested work would escape "
            "the approved target/scope, stop without doing it and report that scope breach. Assess the "
            "artifact against the original request; report IMPROVED only when you made a concrete in-scope "
            "improvement, or NO_IMPROVEMENT when no useful in-scope improvement remains. If blocked, "
            "unable to proceed, unsuccessful, or uncertain, say so plainly. Your final message MUST contain "
            "exactly one line `BRUTE_FORCE_ASSESSMENT: IMPROVED`, `BRUTE_FORCE_ASSESSMENT: NO_IMPROVEMENT`, "
            "or `BRUTE_FORCE_ASSESSMENT: BLOCKED`, and exactly one line `BRUTE_FORCE_SCOPE: IN_SCOPE` or "
            "`BRUTE_FORCE_SCOPE: OUT_OF_SCOPE`. Do not claim success if uncertain.\n\n"
            "Original approved target: " + run["workdir"] + "\nOriginal approved task and scope:\n" + run["prompt"])


def wait_for_job(job_id, poll_seconds=2, on_state=None):
    path = core.JOBS / job_id / "job.json"
    while True:
        try:
            row = core.read(path.parent)
        except (OSError, ValueError):
            row = None
        if row and on_state:
            on_state(row)
        if row and row.get("state") in TERMINAL:
            return row
        time.sleep(poll_seconds)


def wait_until_due(not_before):
    if not not_before:
        return
    due = core.parse_not_before(not_before)
    while True:
        remaining = (due - dt.datetime.now(dt.timezone.utc)).total_seconds()
        if remaining <= 0:
            return
        time.sleep(min(remaining, 30))


def run(spec, submit=None, wait=wait_for_job, resume=False):
    run_spec = validate_run(spec)
    RUNS.mkdir(mode=0o700, exist_ok=True)
    # A run-specific lock prevents two new controllers from submitting the same pass.
    # The global lock is acquired only when due, and is shared with old controllers.
    with open(RUNS / (run_spec["run_id"] + ".lock"), "a+") as owner:
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state_path = RUNS / (run_spec["run_id"] + ".json")
        if state_path.exists():
            if not resume:
                raise ValueError("run_id already exists; inspect its state file or resume it")
            state = json.loads(state_path.read_text())
            if state.get("spec") != run_spec:
                raise ValueError("resume specification does not match the persisted run")
            if state.get("status") not in {"INTERRUPTED", "SCHEDULED", "RUNNING"}:
                raise ValueError("run is already terminal; inspect its state file")
        else:
            if resume:
                raise ValueError("no persisted run exists for this run_id")
            state = {"run_id": run_spec["run_id"], "title": run_spec["title"],
                     "workdir": run_spec["workdir"], "max_passes": run_spec["max_passes"],
                     "model": run_spec["model"], "reasoning": run_spec["reasoning"],
                     "spec": run_spec, "status": "SCHEDULED" if "not_before" in run_spec else "RUNNING",
                     "passes": [], "created_at": core.now()}
            if "not_before" in run_spec:
                state["not_before"] = run_spec["not_before"]
            core.write(state_path, state)
        # CODE3 is the single execution queue.  Each BF controller owns only its
        # run-specific lock, submits one pass, waits for it, then evaluates before
        # submitting the next pass.  Different BF runs may therefore queue normally.
        if run_spec.get("not_before") and state.get("active_job"):
            return advance(run_spec, state, state_path, submit, wait)
        wait_until_due(run_spec.get("not_before"))
        state = json.loads(state_path.read_text())
        if state.get("status") not in {"INTERRUPTED", "SCHEDULED", "RUNNING"}:
            raise ValueError("run is already terminal; inspect its state file")
        return advance(run_spec, state, state_path, submit, wait)


def advance(run_spec, state, state_path, submit, wait):
    submit = submit or core.submit
    no_improvement = 0
    if state.get("consecutive_no_improvement"):
        no_improvement = state["consecutive_no_improvement"]
    try:
        while True:
            if state.get("active_job"):
                active = state["active_job"]
                number = state["passes"][-1]["number"]
                job_id = active
            else:
                number = state.get("pending_pass", state.get("next_pass", len(state["passes"]) + 1))
                if number > run_spec["max_passes"]:
                    break
                job_spec = {"title": f"{run_spec['title']} · Brute Force {number}",
                            "prompt": pass_prompt(run_spec, number), "workdir": run_spec["workdir"],
                            "model": run_spec["model"], "reasoning": run_spec["reasoning"],
                            "approved": True, "source": "brute_force",
                            "brute_force_run_id": run_spec["run_id"], "brute_force_pass": number}
                if number == 1 and "not_before" in run_spec:
                    job_spec["not_before"] = run_spec["not_before"]
                state["pending_pass"] = number
                core.write(state_path, state)
                existing_job = next((row for row in core.all_jobs()
                                     if row.get("brute_force_run_id") == run_spec["run_id"] and
                                     row.get("brute_force_pass") == number), None)
                job_id = existing_job["id"] if existing_job else submit(job_spec)
                state["active_job"] = job_id
                scheduled = number == 1 and "not_before" in run_spec
                state["passes"].append({"number": number, "job_id": job_id,
                                        "status": "WAITING", "scheduled": scheduled})
                state["status"] = "SCHEDULED" if scheduled else "RUNNING"
                state.pop("pending_pass", None)
                state.pop("next_pass", None)
                core.write(state_path, state)

            def observe(row):
                pass_state = row.get("state")
                state["passes"][-1]["status"] = pass_state
                state["passes"][-1]["started_at"] = row.get("started_at")
                state["status"] = "RUNNING" if pass_state == "RUNNING" else (
                    "SCHEDULED" if pass_state == "WAITING" and state["passes"][-1].get("scheduled")
                    else "RUNNING")
                core.write(state_path, state)

            if wait is wait_for_job:
                row = wait(job_id, on_state=observe)
            else:
                row = wait(job_id)
            decision, reason = classify(row)
            state["passes"][-1].update({"status": row.get("state"), "decision": decision,
                                        "reason": reason, "finished_at": row.get("finished_at")})
            state.pop("active_job", None)
            state["last_job"] = job_id
            if decision == "STOP":
                state["status"], state["stop_reason"] = "STOPPED", reason
                break
            no_improvement = no_improvement + 1 if decision == "NO_IMPROVEMENT" else 0
            state["consecutive_no_improvement"] = no_improvement
            if no_improvement >= 2:
                state["status"], state["stop_reason"] = "STOPPED", "two consecutive NO_IMPROVEMENT outcomes"
                break
            if number == run_spec["max_passes"]:
                state["status"], state["stop_reason"] = "MAX_PASSES", "maximum pass ceiling reached"
                break
            state["status"] = "RUNNING"
            state["next_pass"] = number + 1
            core.write(state_path, state)
        state["finished_at"] = core.now()
        core.write(state_path, state)
        return state
    except KeyboardInterrupt:
        state["status"] = "INTERRUPTED"
        state["stop_reason"] = "controller interrupted; resume with the same run specification"
        core.write(state_path, state)
        raise


def main(argv):
    if len(argv) == 2 and argv[0] == "--resume":
        try:
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", argv[1]):
                raise ValueError("run_id may contain only letters, numbers, _ and -")
            state_path = RUNS / (argv[1] + ".json")
            state = json.loads(state_path.read_text())
            result = run(state["spec"], resume=True)
        except (OSError, KeyError, ValueError, BlockingIOError) as exc:
            raise SystemExit(str(exc)) from exc
        print(json.dumps(result, indent=2))
        return
    if len(argv) != 1:
        raise SystemExit("Usage: brute_force.py RUN_SPEC.json | brute_force.py --resume RUN_ID")
    try:
        state = run(json.loads(pathlib.Path(argv[0]).read_text()))
    except (ValueError, BlockingIOError) as exc:
        raise SystemExit(str(exc)) from exc
    print(json.dumps(state, indent=2))


if __name__ == "__main__":
    os.umask(0o077)
    main(sys.argv[1:])
