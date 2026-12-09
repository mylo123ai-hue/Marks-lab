# Exclusions

## Not copied (policy)

Runtime state, memory, conversations, session records, queues, logs, backups, secrets,
caches, personal media, generated artifacts, binaries and vendored third-party trees are
excluded by policy. Private workspace Git history is never imported.

## Explicitly skipped paths

- .openclaw/code3/jobs/, code3/backups/, code3/maintenance-backups/ - runtime + backups
- .openclaw/backups/, state/*.sqlite*, state/project_sync_operations.jsonl - state
- agents/*/agent/*.sqlite*, */sessions/ - agent memory + sessions
- workspace/memory*, DREAMS.md, MEMORY.md, USER.md - private memory
- workspace/media/, *-evidence/, *.png, *.pdf - personal/generated media
- tools/llama.cpp/ - vendored third-party code
- OpenClaw runtime, bundled skills, npm packages - upstream artifacts

## Allocated sources with non-included status

| Component | Source | Status |
| --- | --- | --- |
| - | (none) | - |
