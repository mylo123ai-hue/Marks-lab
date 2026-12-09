# Security, privacy and sanitization

## Sanitization performed on extraction

Every included text file was streamed through a sanitizer during extraction; raw private
bytes never entered this tree.

| Class | Action | Placeholder |
| --- | --- | --- |
| Private home paths | replaced | `/opt/lab` |
| Private host name | replaced | `labhost` |
| Private tailnet name | replaced | `tailnet000000` / `labhost.tailnet-example.ts.net` |
| OS username | replaced | `labuser` |
| Personal names | replaced | `the owner` |
| Email addresses | replaced | `user@example.com` |
| Non-loopback IPv4 | replaced | `<ip-address>` |
| API tokens / keys | redacted | `[REDACTED_TOKEN]` |
| Private key blocks | redacted | `[REDACTED_PRIVATE_KEY]` |
| Account identifiers | replaced | `account://example/...` |

Per-file flags: `manifest/manifest.json`; record: `manifest/sanitization.md`.

## Secret scanning and repository verification

| Tool | Version | Scope | Result |
| --- | --- | --- | --- |
| detect-secrets | 1.5.0 | earlier Phase 4 baseline; all tracked files, 27 default plugins | 5 files / 145 hits, previously triaged false positive |
| tools/scan_private.py | 1.0 | Phase 7 working tree; 99 text files: paths, hosts, tailnets, emails, IPv4, token/key patterns | **0 findings** |
| tools/verify_repo.py | 1.0 | Phase 7 working tree; 25 Python files, 7 JavaScript files | **PASS**; Python compile is in-memory to avoid bytecode output |
| reachable history scan | scanner patterns applied to 115 unique reachable text blobs from local `origin/main` | **0 findings** |
| repository review | tracked files and `manifest/file-review.md` | scanner clean; existing reviewed-false-positive baseline retained |

The 145 detect-secrets hits are two benign classes: SHA-256 provenance digests in
`manifest/*.json`, and three hand-inspected false positives (a negative-test fixture string, a
masked `apiKey` placeholder, and content digests in a worked example). **No real credential,
key or personal datum was found.** The baseline (`.secrets.baseline`) is committed; it contains
hashed fingerprints only and is excluded from its own scan.

A clean automated scan does not prove the absence of vulnerabilities. Human review remains
part of the process, and this repository makes no security guarantee.

## Showcase history and verification limits

This showcase starts with a fresh history from the reviewed source files. It does not carry the original repository’s Git author records, pull requests or historical branches. Historical test results describe the private review extract at the time; missing fixtures and unavailable checks were not counted as passes. See [the test record](../tests/README.md) for scope and limitations.

## Excluded by policy (verified absent)

Runtime state, memory, conversations, session records, queues, logs, backups, secrets,
caches, personal media, generated artifacts, binaries and unlicensed vendor code.

## Reporting

If you find private data in this tree, do not publish it. Treat it as a blocker.
