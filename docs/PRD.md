# X-brain — specification

## Goal

A Python command-line toolkit (in `tools/xb`) that incrementally collects saved items on a schedule, classifies them with a local model, maintains a local note vault and provides local search and agent-lookup integration.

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

## Non-goals

- Anything the goal above does not name. A non-goal added later is a scope change and
  belongs in a decision record, not here.

## Acceptance

### Bootstrap scaffold

Every verification command below must pass at the exact head being judged.
A passing scaffold test only verifies the scaffold; it does not verify the planned product features.

- `test` — `npm test`

### Product completion

Product completion requires the seeded issues' acceptance criteria in their issue bodies
and milestone descriptions to be satisfied.
