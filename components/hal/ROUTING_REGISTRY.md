# OpenClaw Specialist Routing Registry

`ROUTING_REGISTRY.json` is the executable source of truth. This file is a concise human-readable summary and must be reconciled against live configuration and the JSON registry.

## Current ownership — verified 2026-10-06

| Agent / owner | Current scope |
|---|---|
| main (HAL/C0) | Ordinary conversation, task coordination, deterministic Lab V2 state/history lookup, engineering coordination, and final owner-facing response. |
| CODE3 | Engineering execution and durable engineering job lifecycle, reached through main/C0 after DISCUSS → GO → LGM. |
| neural | Bounded read-only current runtime evidence; the neural evidence tool is used directly first, with the agent used when interpretation adds value. |
| security-agent | Security inspection and security-sensitive review. |
| email-agent | Authorized Google account actions within its configured capabilities. |
| research-analysis-agent | Current research, source validation, evidence review, weather, and briefings. |

The live configured roster contains the five OpenClaw agents listed above. CODE3 is the engineering execution path, not an OpenClaw agent row. Specialist selection precedes model selection; routing permits at most one specialist handoff. Handoffs contain only the minimum objective, constraints, state delta, evidence references, requested action, and acceptance criteria.

Dev3, Dev4, Dev5, and ai-lab-agent references in older records are historical unless live configuration and the executable registry are checked and show otherwise. The ai-lab-agent database and history remain preserved; this document does not authorize their archival or deletion.
