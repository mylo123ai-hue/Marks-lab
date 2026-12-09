# Governance and safety model

This document explains how the Lab describes human authorization and bounded work. The human-facing operating model uses **DISCUSS**, **GO**, and **LGM**. The checked-in machine contract uses **READ_ONLY** and **EXECUTION**. Those terms describe the same read-only and execution phases without rewriting historical contracts.

## Authorization levels

| Human-facing stage | Repository task mode | Permitted work |
| --- | --- | --- |
| **DISCUSS** | No task mode | Plan, design, compare options, set scope and acceptance criteria. No operational inspection or changes. |
| **GO** | **READ_ONLY** | Inspect approved sources, investigate, gather evidence, and report. No implementation or mutation. |
| **LGM** | **EXECUTION** | Implement or execute only within the specifically approved scope and exclusions. |

GO and LGM are both human-authorized. GO corresponds to read-only investigation. LGM corresponds to execution inside approved task bounds. An agent’s technical access, including administrative capability, does not authorize actions outside those bounds.

## Scope is the authority boundary

Before a handoff, the owner and Designer resolve the task mode and boundaries. A task contract should make the following clear:

- Objective and task identifier.
- Permitted scope and explicit exclusions.
- Constraints and evidence references.
- Requested action.
- Acceptance criteria that can be checked.

The checked-in PROJECT SYNC packet documents fields for these items. The launcher resolves and pins the capability and scope before HAL receives the task. HAL does not reinterpret conversation history to widen the authorization.

Agents may choose ordinary implementation details that remain inside the approved task. A material scope expansion, sensitive-boundary crossing, or new external action requires owner approval. If the contract is ambiguous or missing a required bound, fail closed and request clarification.

## Fresh tasks and durable results

The operating model describes each handoff as a fresh bounded worker with a new session identity. It may use the current task packet, applicable durable state, and fresh evidence. Prior conversation, unfinished reasoning, memory, and specialist reports do not create extra authority.

PROJECT SYNC provides asynchronous task exchange: a bounded task can be submitted, worked on, and reviewed later. It is not another AI model, a scheduler, or an unlimited authorization channel. Normal work does not require the owner to supervise each step continuously.

## Recovery, escalation, and terminal results

Recoverable problems should normally be handled within the approved task boundary. Recovery is preferred to unnecessary process restrictions when it can safely achieve the authorized objective.

Escalate to the owner when:

- Required scope, acceptance criteria, or evidence are missing or materially ambiguous.
- The task needs more authority or work outside the approved scope.
- A sensitive or consequential decision is required.
- Safe recovery cannot be completed within the current authorization.

The HAL task contract distinguishes three terminal outcomes:

- **DONE** — acceptance criteria have been achieved and verified.
- **BLOCKED** — the task cannot safely or fully proceed.
- **ACTION_REQUIRED** — an owner decision or authority gap remains.

A CODE3 engineering report is not by itself whole-task completion. CODE3 records process outcome, acceptance, verification declarations, and evidence separately. An accepted executor report is still a report; HAL should obtain independent evidence where the task calls for it.

## External actions and separately scoped work

External publication, messaging, account changes, or other consequential actions need explicit authorization in the task contract. External Codex may perform separately authorized work, but is not automatically in HAL’s execution chain.

## Implementation and design qualification

The READ_ONLY/EXECUTION terminology, PROJECT SYNC packet fields, CODE3 completion records, Neural’s read-only interface, and read-only projections are described in checked-in files. GO/LGM vocabulary, the owner’s decision role, and later Lab operating practices are part of the owner-described operating model and may be newer than this repository snapshot.
