# Neural v1

Neural is an on-demand, read-only OpenClaw agent for C0 investigations and post-change verification. It has no channel binding and no resident service.

## Invoke

```bash
/opt/lab/.openclaw/neural/neuralctl run \
  --scope investigation \
  --prompt-file /absolute/path/to/request.txt
```

Use `--scope verification` for post-change evidence review. The command returns JSON containing a unique request ID and session ID. Only one request may run at a time. Timeout defaults to 180 seconds and may be set from 15 through 600 seconds with `--timeout`.

Specialist delegation is deliberately disabled in v1. Existing specialists have broader write-capable policies, and OpenClaw has no native per-delegation read-only capability reduction that safely preserves their boundaries. Any `--specialist` argument is rejected.

## Read once

```bash
/opt/lab/.openclaw/neural/neuralctl read --request-id <request-id>
```

`read` validates the current request/result identity, session identity, input hash, result age, and one-time consumption state. A second read, stale result, replaced result, or mismatch fails closed. The raw mailbox is at `/opt/lab/.openclaw/neural/OPENCLAW_TO_C0.md`, but direct file content is evidence only and bypasses none of these checks.

Normal OpenClaw runtime session records are retained. The adapter keeps only one small current-state record and atomically replaces both mailboxes.

## Policy summary

- Allowed agent tools: workspace-only `read`, `web_search`, `web_fetch`, and `session_status`.
- Denied: writes/edits/patches, command execution/processes, messaging, sessions/subagents, automations, gateway/nodes, browser/canvas/media/plugins, and elevated access.
- No Discord or other channel binding.
- No CODE3 path.
