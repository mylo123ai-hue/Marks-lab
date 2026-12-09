# HAL public-source review (owner-facing)

Scope: `components/hal/*` — the six operating documents. Reviewed during OPENCLAW-OSS-PHASE-04.

## What would become public

1. The Lab's operating model: one coordinating hub (HAL), narrow specialists (Neural for
   read-only evidence, CODE3 for bounded engineering), and a deterministic handoff protocol
   with READ_ONLY / EXECUTION task modes and a fixed terminal JSON contract.
2. The routing registry: pattern lists that map a request to an owning agent before a model
   is chosen (the most substantial technical artifact in this folder).
3. Persona/identity files (`SOUL.md`, `IDENTITY.md`) and the shared core (`LAB_CORE.md`).
4. Design philosophy and operating rules written for a single-operator private lab.

## Privacy and security findings

- **No credentials, tokens, keys, emails, account identifiers or live endpoints** were found
  in any `components/hal/*` file (two scanners + manual read).
- **No runtime state, memory, sessions or personal data** are present.
- Absolute paths are placeholders (`/opt/lab/...`); host and tailnet names are placeholders.
- No private values are reproduced in this summary.

## Residual risks (low)

| Risk | Assessment |
| --- | --- |
| Internal jargon and codenames | `LGM`, `RDC`, `SOL`, executor model names, and agent ids are
  retained for architectural fidelity. They reveal the Lab's internal workflow vocabulary,
  not any credential or private datum. |
| Operating assumptions | The documents describe a private multi-agent install with a Discord/
  WhatsApp routing surface, a tailnet-only HTTPS route and a Google account integration. These
  are generic service references; an external reader cannot use them to reach anything. |
| Misleading if copied | A reader could try to use these as a setup guide. Mitigated by the note
  above and in `components/hal/README.md`. |
| Persona tone | `SOUL.md` is informal and opinionated; harmless, but the owner may prefer not to
  publish a persona file. |

## Owner decisions (optional, not blocking)

1. Keep the internal codenames/model names for fidelity, or generalize them.
2. Ship the operating documents (`AGENTS.md`, `LAB_CORE.md`) as-is, or ship only the neutral
   `docs/ARCHITECTURE.md` summary. Both are defensible; neither affects rights or safety.
3. Publish or drop `SOUL.md` / `IDENTITY.md`.

These are presentation choices. Nothing in this folder is a blocker for a private upload.
