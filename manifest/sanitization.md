# Sanitization record

Generated: 2026-10-16T02:23:06.879005+00:00

Every included file was transformed on write; raw private bytes never entered this tree.

| Class | Redactions |
| --- | --- |
| API tokens / keys | 5 |
| Email addresses | 1 |
| Non-loopback IPv4 | 0 |
| Private key blocks | 0 |

Placeholder substitutions applied to every file:

- `/home/<user>` -> `/opt/lab`
- private host name -> `labhost`
- private tailnet -> `tailnet000000` / `labhost.tailnet-example.ts.net`
- OS username -> `labuser`
- personal name -> `the owner`
- email -> `user@example.com`; account ids -> `account://example/...`

Per-file `sanitized` flags are in `manifest/manifest.json`.
