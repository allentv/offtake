# Proposal

## Why

Environments exist as keys in the artifact store (`<root>/<project>/*/` —
`prod`, `dev-<user>`, CI), but nothing shows them: an operator cannot see
what environments exist, whether prod state is seeded (fresh stacks silently
degrade slim CI to full builds, `state-management`), which jobs target which
environment, or what deployment context the stack runs in — without shell
access to the volumes.

## What Changes

- **Environment settings screen** (`/settings/environments`), read-only:
  - **Environment inventory** — every environment key with manifest/catalog
    presence and last-write time, from the artifact store.
  - **Prod state bootstrap status** — "seeded at `<time>`" or an explicit
    "*no prod manifest — state comparison degraded*" panel showing the exact
    `offtake artifacts seed-state` command to fix it.
  - **Deployment context** — artifacts root (filesystem vs `s3://`), current
    dev identity (`OFFTAKE_DEV_USER` → `dev-<user>`), default retry count.
  - **Job → environment matrix** — each job's target, apply/freshness/defer
    flags, derived from the existing `GET /api/jobs`.
- **New endpoint** `GET /api/environments` — environment keys with artifact
  presence/timestamps plus the deployment-context fields.

### Capabilities

#### New Capabilities

- `environment-settings` — the read-only environment overview screen and
  its listing endpoint.

#### Modified Capabilities

- none. `state-management`, `dev-isolation`, and `orchestration` keep their
  data contracts; this change only presents them.

### Impact

- Affected code: `src/offtake/artifacts.py` (environment-listing helper,
  filesystem + `s3://` roots), `src/offtake/webapi.py` (one endpoint), new
  `web/src/features/settings/environments/`, `docs/ui.md`, tests.
- Contracts untouched: job spec `version: 1`, CLI exit codes, D7 layout.
- Sequencing: nav entry lands separately in `add-settings-nav` (this screen
  ships deep-linkable first).
