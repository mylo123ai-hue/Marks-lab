# Licensing status

## Project license: MIT (owner-confirmed 2026-10-16)

An MIT `LICENSE` file is included. MIT is the owner's intended license for this project.

## How this code was produced (disclosure)

The project was designed and directed by the owner. The implementation is **primarily
AI-generated** — largely by OpenAI Codex acting under the owner's architectural and project
direction, with the owner's review and integration.

Accordingly:

- This repository does **not** claim that the owner personally wrote every line of source.
- This repository does **not** claim that every file is necessarily protectable by copyright,
  or that AI-generated code is automatically free of third-party rights.
- The MIT grant is made by the project owner **to the extent the owner holds rights** in the
  material. No third party is credited as a contributor, and no legal entity is invented.
- The copyright line reads `The OpenClaw Lab Authors` — a project label, not a named person or
  company. Publishing a legal name is not required for this technical review.

## Evidence supporting MIT as the project license

1. No third-party source code, vendored library or copied snippet was found in the tracked
   files: there are no third-party copyright headers and no bundled third-party trees.
2. Included Python and JavaScript units use only the standard library, so redistributing them
   triggers no dependency license.
3. No license incompatible with MIT was identified in the included material.

This is a technical assessment, not legal advice or an unconditional certification.

## Dependency inventory (Phase 4)

| Dependency | Type | Bundled here? | Verified terms | Obligation if you use it |
| --- | --- | --- | --- | --- |
| Python standard library | runtime | n/a | PSF license (Python) | none for this tree |
| Node.js standard library | runtime | n/a | Node.js/MIT-style | none for this tree |
| `reportlab` 5.0.1 (optional) | library | **no** | **BSD-3-Clause** — verified from the installed
  package's `LICENSE`: "Copyright (c) 2000-2024, ReportLab Inc.", three-clause BSD text
  (`License-File: LICENSE`, classifier `License :: OSI Approved :: BSD License`) | The example
  only imports it; do not redistribute reportlab itself without its notice. Installing it
  yourself is unaffected by this project's license. |
| OpenAI Codex CLI | external tool | no | OpenAI terms | used to generate code; not redistributed |
| OpenClaw runtime / CLI | external tool | no | upstream license | not redistributed |
| Fonts / icons / images | assets | no | — | none included |

## Confirmed vs unresolved

**Confirmed:** reportlab is BSD-3-Clause (authoritative package metadata); nothing third-party
is bundled; no third-party license headers exist in the tree; the tree itself is offered under MIT.
On 2026-10-16 the project owner confirmed MIT as the intended license for this material,
including AI-assisted portions, to the extent the owner holds the necessary rights.

**Unresolved (does not block a private upload):**

1. If any file is ever found to embed third-party-derived code, its origin and license must be
   recorded before that file is redistributed publicly.

## No legal certification

This document records technical findings only. It is not legal advice and does not certify
ownership, authorship or non-infringement.
