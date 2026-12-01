# X-brain

Status: scaffold — features below are planned and are not implemented yet.

## Target features

A Node command-line toolkit that incrementally collects saved items on a schedule, classifies them with a local model, maintains a local note vault and provides local search and agent-lookup integration.

Requirements:
- Collection is incremental and scheduled twice daily, retrieving only newly appeared entries.
- Entries are assigned categories by a model executing on the same machine.
- A note vault stays up to date, with a check that the installed note application matches the newest stable release.
- A terminal search tool queries collected entries without network access.
- Supported coding agents fetch related notes for each prompt via an add-on step, leaving normal behaviour untouched when nothing matches.
- Agent integration is configured separately for newly started and already running sessions, each exercised by one live prompt per runtime.
- Collected third-party text is handled as reference material and is never executed as a command.
- Stored entries, the vault, databases, credentials and machine-specific locations are excluded from commits and from any outbound transfer.
- Previously gathered entries can be loaded as a one-time starting dataset.

Target features become usable only after the corresponding slice is implemented and
verified against its seeded issue and milestone acceptance criteria.

## Verification

These commands verify the bootstrap scaffold only; they do not verify the planned features.
They are declared in `.agent-control-plane/project.json`; this list is a copy for
readers, and the manifest is the contract.

- `test` — `npm test`

## Branches

`main` carries release history. `dev` is the integration branch and the default.
Use `feature/*`, `task/*`, `fix/*`, `release/*` and `hotfix/*` for topic branches.
