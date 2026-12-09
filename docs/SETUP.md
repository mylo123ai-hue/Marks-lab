# Setup and local review

## What this repository is

This repository is a **sanitized review extract**, not a runnable distribution or complete copy of the Lab. Components were written for a specific private environment and may depend on Lab-wide state, services, or files that are deliberately excluded. A successful syntax or privacy check does not make the system turnkey.

The code and configuration use documented placeholders. Do not treat those placeholders as working host values or copy the operating documents into a different installation as deployment instructions.

## Requirements for the documented checks

- Python 3.11 or newer (the recorded packaging environment used Python 3.14).
- Node.js 20 or newer for JavaScript checks.
- Git.

The bundled repository checks use standard-library Python. The optional PDF example imports ReportLab, which is not bundled; see [Dependency and provenance inventory](DEPS_AND_PROVENANCE.md).

## Review checks

From the repository root:

```sh
python3 tools/scan_private.py .
python3 tools/verify_repo.py .
python3 -m compileall -q components examples tools
node --check components/wiki/semantic_router_routing_writer.mjs
```

The scanner checks text files for documented private-data and secret patterns; it is an approximation, not proof that sensitive information or vulnerabilities are absent. The verifier checks required files, forbidden runtime directories, Python and JavaScript syntax, and manifest JSON structure.

## Tests and excluded dependencies

Bundled test suites have different prerequisites. Some are self-contained; others depend on live-Lab adapters or assets intentionally absent from this extract. Read [tests/README.md](../tests/README.md) for the recorded outcomes, skips, and exact limitations. A skip caused by a missing subject asset is not a pass.

## Configuration and operation

The repository contains sanitized examples and operating documentation. Some components refer to placeholder paths and assume state or services that are not included. This extract does not provide credentials, runtime databases, live configuration, deployment automation, or the full running environment. End-to-end operation requires separate environment-specific engineering and authorization.
