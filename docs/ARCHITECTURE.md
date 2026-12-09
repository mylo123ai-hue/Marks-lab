# Architecture

OpenClaw Lab separates task authority, operational coordination, engineering execution, observation, and review. The checked-in implementation is a sanitized extract from a larger Lab, so this document describes the architecture evidenced by this repository alongside the owner-described operating model.

## Responsibility map

| Responsibility | Owner | What the boundary means |
| --- | --- | --- |
| Objective and authorization | Human owner | The owner defines the goal, authorizes a task mode, makes consequential decisions, and reviews results. |
| Task design | Designer | Shapes the objective into scope, constraints, evidence references, requested action, and acceptance criteria. Design is not authorization. |
| Operational coordination | HAL | Frames and routes authorized work and returns the whole-task result. HAL’s technical access does not enlarge a task’s authorization. |
| Engineering lifecycle | CODE3 | Runs bounded engineering jobs and records execution, acceptance, verification declarations, and completion evidence as distinct facts. |
| Deterministic observation | Neural | Provides a fixed, bounded, read-only evidence interface. It does not write or independently expand scope. |
| Asynchronous task exchange | PROJECT SYNC | Carries a bounded task to HAL and stores a durable terminal result retrievable by task ID. It does not grant authority. |
| Read-only presentation | Mission Control / Wiki | Projects state from its owner. A dashboard is not the source of truth for the facts it displays. |

External Codex work may be separately authorized, but it is not automatically part of HAL’s internal execution chain. A task does not need to involve every component.

## Task and evidence flow

```mermaid
flowchart LR
    Owner["Owner<br/>objective + authorization"]
    Designer["Designer<br/>task contract + criteria"]
    Sync["PROJECT SYNC<br/>bounded packet"]
    HAL["HAL<br/>operational coordinator"]
    CODE3["CODE3<br/>engineering lifecycle"]
    Neural["Neural<br/>read-only evidence"]
    Result["Terminal result<br/>and evidence"]
    Review["Designer review<br/>owner decision"]

    Owner --> Designer --> Sync --> HAL
    HAL --> CODE3
    HAL --> Neural
    CODE3 --> HAL
    Neural --> HAL
    HAL --> Result --> Review
```

**Plain-language equivalent:** the owner authorizes the work; the Designer specifies it; PROJECT SYNC transports the bounded packet; HAL coordinates the relevant execution or observation; results return for review. CODE3 owns its job lifecycle, while Neural supplies read-only observations. The whole-task result goes back to the Designer and owner.

The normal task packet documented in the source includes schema_version, task_id, objective, scope, constraints, evidence_refs, requested_action, and acceptance_criteria. A packet is task data, not a way to create or widen capability.

## Delegation and authorization

The repository’s internal task modes are **READ_ONLY** and **EXECUTION**:

- **READ_ONLY** permits inspection and reporting without mutation.
- **EXECUTION** permits work only inside the packet’s exact scope and stated exclusions.

The owner-described human-facing terms **GO** and **LGM** correspond to those phases: GO is read-only investigation; LGM is scoped execution. The checked-in machine terminology remains unchanged. The launcher resolves and pins mode and scope before submission; HAL receives the resolved mode and bounds. Missing or malformed required fields fail closed.

CODE3 requires an approved job flag and a structured completion contract. It records process success separately from engineering acceptance and verification declarations. Its accepted report is evidence about what the executor reported; it is not independent proof. HAL remains responsible for whole-task completion and should obtain applicable independent evidence, such as a deterministic Neural observation.

Neural is deliberately narrow. Its checked-in README describes a fixed read-only tool set and rejected specialist delegation in its current design. Use it for observation; use CODE3 for bounded engineering jobs. Do not infer broader permissions from an agent’s technical access.

## Asynchronous handoff and recovery

PROJECT SYNC provides a durable, task-ID-based handoff and retrieval path. It lets approved work be submitted and reviewed later, without requiring a human to watch each normal execution step. It is not a scheduler, another model, or an additional authority channel.

HAL workers return one terminal status:

- **DONE** — the acceptance criteria were achieved and verified.
- **BLOCKED** — the work cannot safely or completely proceed.
- **ACTION_REQUIRED** — an owner decision or authority is required.

Recoverable problems can be handled within the existing task scope. When recovery needs new authority, changes the agreed goal, or crosses a sensitive boundary, the task should stop and request an owner decision. A terminal result should include what was verified, what remains unknown, and the next action where appropriate.

## Observation and views

Neural’s interface is bounded and read-only. It supports objective observation without granting mutation access. The underlying native system remains the source for live facts; Neural owns its observation records.

Mission Control and Wiki are read-only projections. They help a person inspect existing state but do not replace the underlying owner or create a second source of truth. The exact dashboards/assets included in this extract vary; see the repository inventory and test record for exclusions and skips.

## Design principles

1. **Authority comes from the task contract.** Capability, prior context, and transport do not grant extra scope.
2. **One fact, one owner.** Views derive from the system that owns a fact.
3. **Use the minimum necessary specialist.** Not every task needs CODE3, Neural, or a dashboard.
4. **Evidence separates report from outcome.** A successful process or agent claim alone is not proof that acceptance criteria were met.
5. **Fail closed and recover clearly.** Missing required information is surfaced as a failure or blocker, not guessed around.
6. **Keep normal work asynchronous.** Durable handoffs and results make review possible without continuous human supervision.
