# HAL — operating core and role documents

These files are the Lab's own operating documents, extracted and sanitized for review.

| File | What it is |
| --- | --- |
| `LAB_CORE.md` | The canonical shared operating core injected into every agent |
| `AGENTS.md` | The HAL (hub) role file: hub-specific procedures and rules |
| `IDENTITY.md` | The agent's name/identity stub |
| `SOUL.md` | Persona and tone guidance |
| `ROUTING_REGISTRY.md` / `.json` | Routing truth used to pick the owning agent before a model |

## Important: these are descriptive, not runnable

The paths in these documents (`/opt/lab/...`) are placeholders. They do not exist on your
machine, and the documents assume a specific single-operator multi-agent OpenClaw install.
Copying them verbatim into a different setup will not work and may mislead. Treat them as
design documentation, not a deployment guide. See `docs/ARCHITECTURE.md` for the model.

## Public-source review

`docs/HAL_PUBLIC_REVIEW.md` records what these files expose, the residual risks and the
items the owner may want to decide on before release.
