![OpenClaw Lab banner](docs/readme-showcase/banner.svg)

# OpenClaw Lab

## Project at a glance

Public-safe conceptual view of the documented engineering workflow. This overview adds no live infrastructure details. See the existing showcase description and limits below.


### Four principles of bounded engineering

![Four principles of bounded engineering: SCOPE: A fresh task contract defines limits; AUTHORITY: Human approval before execution; RECOVERY: Fail closed and preserve evidence; REVIEW: A process exit is not proof of success](docs/readme-showcase/feature-story.svg)

Source: existing README, architecture and engineering judgment.

![OPENCLAW LAB conceptual workflow: Define goal → Design task → Execute approved scope → Review evidence](docs/readme-showcase/workflow.svg)

<details>
<summary>Text and Mermaid workflow</summary>

```mermaid
flowchart TD
  A["Define goal"]
  B["Design task"]
  C["Execute approved scope"]
  D["Review evidence"]
  A --> B
  B --> C
  C --> D
```

</details>

---

### Bounded autonomy for practical AI engineering

**OpenClaw Lab explores how AI agents can do useful engineering work while staying inside human-authorized boundaries and returning results that can be checked.**

It brings together a human owner, a task designer, an operational coordinator, engineering execution, deterministic observation, and evidence review. The goal is useful autonomy with clear authority and a path to recover when work goes wrong.

> **Showcase · Sanitized source extract · Not a standalone installation**
>
> This showcase contains selected custom orchestration and supporting code from a larger Lab, not a complete copy of the running environment. The live Lab remains private.

## The idea

**Let agents move freely inside the task. Keep authority controlled at the boundary. Recover from problems instead of adding unnecessary restrictions.**

An agent may have broad technical access in its environment. That capability does not authorize every possible action. The current task contract defines what it may do; if the requested work exceeds that scope, it stops and asks for a decision.

The Lab explores this question:

> **How can AI agents investigate, build, test, verify, and recover autonomously while keeping people in control of consequential decisions?**

## How the Lab works

```mermaid
flowchart LR
    Owner["Human owner<br/>sets objective and authorization"]
    Designer["Designer<br/>defines task, scope, acceptance"]
    Sync["PROJECT SYNC<br/>bounded asynchronous handoff"]
    HAL["HAL<br/>coordinates authorized work"]
    Code3["CODE3<br/>bounded engineering jobs"]
    Neural["Neural<br/>read-only observations"]
    Evidence["Results + evidence"]
    Review["Designer reviews<br/>Owner decides next step"]

    Owner --> Designer --> Sync --> HAL
    HAL --> Code3
    HAL --> Neural
    Code3 --> HAL
    Neural --> HAL
    HAL --> Evidence --> Review
```

**In plain language:** the owner sets the goal and authorizes a mode of work. The Designer turns that goal into a task with boundaries and acceptance criteria. PROJECT SYNC carries the task to HAL so it can be handled asynchronously. HAL coordinates the relevant tools, returns results and evidence, and the Designer and owner review what happened. A task uses only the components it needs.

## The agents and their roles

| Role | Responsibility |
| --- | --- |
| **Human owner** | Sets objectives, authorizes tasks, makes consequential decisions, and reviews results. |
| **Designer** | Helps define architecture, constraints, acceptance criteria, and a clear task contract. Design and authorization are separate from execution. |
| **HAL** | Operational coordinator. Frames and routes authorized work, coordinates execution, and returns the task result. Its technical capability does not expand task authority. |
| **CODE3** | Runs bounded engineering jobs and records job lifecycle and structured completion reports. A reported pass is an executor report, not independent proof. |
| **Neural** | Provides bounded, deterministic, read-only observations. It can supply objective evidence for review without write access. |
| **PROJECT SYNC** | Transfers bounded tasks and stores terminal results for later retrieval. It is an asynchronous handoff, not another AI model or an unlimited authorization channel. |
| **Mission Control / Wiki** | Presents read-only views derived from existing state. A dashboard is a view, not the authoritative source of the facts it displays. |
| **External Codex** | Can do separately authorized PC-based or cloud-based engineering. It is not automatically part of HAL’s internal execution chain. |

## GO and LGM: two authorization levels

The Lab’s human-facing operating model describes three stages. The checked-in task machinery uses **READ_ONLY** and **EXECUTION**; the mapping below explains those internal terms in the operating model.

| Stage | What it authorizes | What it does not authorize |
| --- | --- | --- |
| **DISCUSS** | Planning, design, options, and task boundaries. | Operational inspection or changes. |
| **GO** | Read-only investigation: inspect approved sources, gather evidence, and report. This corresponds to the repository’s **READ_ONLY** task mode. | Implementation, writes, or other changes. |
| **LGM** | Implementation or execution inside the specific approved scope. This corresponds to **EXECUTION**. | Work beyond the current task contract or scope expansion. |

Both GO and LGM require human authorization. Technical access is not permission. Agents may make routine implementation decisions inside an approved task; if a material change in scope is needed, they stop for owner approval.

```mermaid
flowchart TB
    Auth["Human authorizes the task"]
    Auth --> Choice{"Authorized mode"}
    Choice -->|GO · READ_ONLY| GO["Inspect · observe · investigate"]
    GO --> ReportGO["Report findings and evidence<br/>No implementation"]
    Choice -->|LGM · EXECUTION| LGM["Implement within approved scope"]
    LGM --> Verify["Test · verify · recover within scope"]
    ReportGO --> Review["Return for human review"]
    Verify --> Review
    Boundary["Technical capability does not widen authorization"]
    Boundary -. applies to both .-> GO
    Boundary -. applies to both .-> LGM
```

**The distinction is authorization, not technical skill.** GO allows evidence gathering; LGM allows scoped execution. Neither grants open-ended authority.

## A bounded engineering task, from goal to result

```mermaid
flowchart TD
    A["1 · Owner defines objective"]
    B["2 · Designer writes task contract<br/>scope · constraints · acceptance"]
    C["3 · Owner authorizes GO or LGM"]
    D["4 · PROJECT SYNC hands off task"]
    E["5 · HAL investigates or coordinates execution"]
    F["6 · CODE3 and/or Neural contribute when relevant"]
    G["7 · Return result and evidence"]
    H["8 · Designer reviews against criteria"]
    I{"9 · Outcome"}
    A --> B --> C --> D --> E --> F --> G --> H --> I
    I -->|DONE| J["Verified criteria met"]
    I -->|BLOCKED| K["Work cannot safely or fully proceed"]
    I -->|ACTION_REQUIRED| L["Owner decision or authority needed"]
    K --> M["Recover within scope or explain blocker"]
    M --> G
    L --> N["Owner decides whether to authorize next step"]
    J --> N
```

**In plain language:** the task has a defined goal and stopping point before execution. HAL can work asynchronously, so the owner does not need to supervise routine steps continuously. Results return with evidence for later review. Recoverable problems can be handled within the approved scope; a blocker or authority gap is surfaced instead of silently widening the task.

The repository’s terminal task statuses are **DONE**, **BLOCKED**, and **ACTION_REQUIRED**. In CODE3, an accepted structured report helps validate the executor’s result, while HAL owns whole-task completion. Where independent verification is applicable, evidence should come from a deterministic observation or another checkable source.

## What the repository demonstrates

The checked-in source and documentation provide reviewable examples of:

- **Bounded handoffs:** PROJECT SYNC defines task fields such as objective, scope, constraints, evidence references, requested action, and acceptance criteria; results are retrieved by task ID.
- **Engineering lifecycle records:** CODE3 records process outcome, acceptance, verification declarations, and completion evidence separately. Its documentation explicitly distinguishes a successful process from a verified task.
- **Read-only evidence collection:** Neural exposes a fixed observation interface and records request/result identity and freshness checks.
- **Read-only projections:** Mission Control and Wiki render views from their underlying state owners rather than claiming ownership of those facts.
- **Sanitized review:** the repository includes a private-data scanner, a structural verifier, per-file provenance records, and documented exclusions.

These are properties of the checked-in review extract. Later operating examples described by the owner are not presented here as repository-verified case studies.

## Architecture and engineering judgment

The architecture favors narrow responsibilities and inspectable boundaries:

- One coordinator routes work; specialists own limited responsibilities.
- A fresh task contract carries scope and acceptance criteria.
- Human authorization is resolved before work is submitted.
- Read-only tasks cannot become write tasks through context or technical access.
- Durable terminal records make asynchronous work reviewable.
- Dashboards are projections, not competing sources of truth.
- Fail-closed behavior and explicit recovery limit ambiguity when evidence is missing.

See [Architecture](docs/ARCHITECTURE.md) for component and evidence flows, and [Governance](docs/GOVERNANCE.md) for task modes, scope, and escalation.

## What is included — and what is not

This is a **sanitized review extract** of custom Lab orchestration and supporting code. It is useful for technical review, but it is **not** the full running Lab and is **not** a turnkey distribution.

It includes selected source for HAL, PROJECT SYNC, CODE3, Neural, Mission Control, Wiki, portable examples, tests, and provenance/checking tools. It excludes live configuration, credentials, memory, conversations, sessions, runtime databases, logs, backups, generated artifacts, and other private state. Some components depend on Lab-wide state and will not run end to end without adaptation.

Start with [Setup and review checks](docs/SETUP.md) to understand the extract’s limits. Do not treat descriptive operating documents as deployment instructions.

## Documentation

| Document | What it answers |
| --- | --- |
| [Architecture](docs/ARCHITECTURE.md) | How responsibilities, task flow, and evidence fit together |
| [Governance](docs/GOVERNANCE.md) | What DISCUSS, GO, LGM, READ_ONLY, and EXECUTION mean |
| [Security and sanitization](docs/SECURITY_AND_SANITIZATION.md) | What was excluded, what was scanned, and the limits of those checks |
| [Setup and review](docs/SETUP.md) | What can be checked locally and why this is not a runnable distribution |
| [HAL public-source review](docs/HAL_PUBLIC_REVIEW.md) | Scope and findings from the HAL-document review |
| [Dependency and provenance inventory](docs/DEPS_AND_PROVENANCE.md) | Included dependencies, source provenance, and unresolved questions |
| [Test record](tests/README.md) | Historical suite outcomes, skips, and their limitations |
| [Licensing and authorship](LICENSING.md) | MIT intent, AI-assisted authorship, and legal qualifications |

## Authorship and provenance

The owner conceived, directed, and architected the project; defined operating boundaries; reviewed outcomes; and integrated AI-assisted work. The implementation is **primarily AI-generated**, largely by OpenAI Codex under the owner’s direction. This repository does not claim the owner personally hand-coded every file, or that AI-generated code is automatically free of third-party rights.

The repository preserves its existing provenance manifest and licensing qualifications. See [Licensing](LICENSING.md) and [Dependency and provenance inventory](docs/DEPS_AND_PROVENANCE.md).

---

**About this showcase:** It starts with a clean Git history. It excludes live credentials, configuration, activity records and private commit metadata. It is not a deployment package.
