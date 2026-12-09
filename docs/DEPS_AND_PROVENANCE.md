# Dependency and provenance inventory

## Actual dependencies (verified Phase 4)

| Dependency | Where used | Bundled? | License (verified) |
| --- | --- | --- | --- |
| Python standard library | all `*.py` | yes (as language) | PSF |
| Node.js standard library | all `*.js` / `*.mjs` | yes (as language) | Node.js/MIT-style |
| `reportlab` 5.0.1 | `examples/pdf-style/charcoal_amber_v2.py` | **no** | **BSD-3-Clause** (ReportLab Inc.) |
| OpenAI Codex CLI | generation tool; `components/code3/core.py` invokes an executor CLI | no | OpenAI terms |
| OpenClaw runtime/CLI | referenced by HAL/Neural/CODE3 | no | upstream |

Verified by reading installed package metadata (`reportlab-5.0.1.dist-info/METADATA` and
`.../licenses/LICENSE`) rather than guessing.

## Import audit

Every `import` / `require` in the tracked Python and JavaScript files resolves to either the
standard library or a sibling module inside this repository, with the single exception of
`reportlab` in the optional PDF example. No other third-party import exists.

## Copied snippets / vendored material / generated assets

- No vendored tree is included (the upstream `llama.cpp` directory was excluded).
- No generated binary assets (PDF/PNG/JPG) are included.
- The example blog content under `examples/lab-blog/site/` is synthetic, written for this
  candidate, and carries no third-party content.

## Excluded third-party material

| Item | Decision |
| --- | --- |
| `tools/llama.cpp` | excluded — vendored third-party tree |
| OpenClaw bundled skills | excluded — upstream distribution |
| npm packages (`playwright`, canvas, …) | excluded — not redistributed |
| fonts / icons / media | excluded — unverified or personal |

## Provenance method

Each included file records its source path and source SHA-256 in `manifest/manifest.json`.
The files were extracted read-only and sanitized on write; no unrelated third-party code was
introduced during extraction.

## Remaining questions

- Confirm the optional PDF example's dependency can be installed by a user (reportlab is BSD-3;
  the example is distributable because it does not bundle reportlab).
- Confirm licenses of any dependency a user installs to run units that need live Lab state.
