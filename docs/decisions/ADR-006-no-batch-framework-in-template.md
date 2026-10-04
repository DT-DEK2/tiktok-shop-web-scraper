# ADR-006: The template ships no batch-processing framework

## Status

Accepted

## Date

2026-09-24

## Context

The template briefly carried an async batch-processing framework
(`src/utils/base_batch_task.py`, `BaseBatchTask`, `TimedTask`, the
`@record_task`/`@batch_task` decorators, NDJSON output and a save queue) plus a
`.kilo/skills/base-batch-task/SKILL.md` describing it and a README section
advertising it. The framework was removed in commit `80f8352` because it was
unused, but the README section and the skill file were left behind and kept
referencing a module that no longer exists.

## Decision

- The template ships only generic, project-independent helpers
  (`file_util.py`, `gc_storage.py`, `gc_bigquery.py`).
- A batch-processing framework is project-specific: the project that needs it
  owns it, documents it and tests it.
- The stale README section and `.kilo/skills/base-batch-task/SKILL.md` are
  removed so the docs match the tree.

## Alternatives Considered

### Restore the framework

- Pros: consumers get a ready pattern.
- Cons: it was removed as unused; it couples the template to one processing
  model (NDJSON, save queues, product ids) that most projects do not share, and
  it grows the surface every copy inherits.
- Rejected: the template stays lean; the code is one `git show 4e3640c` away for
  anyone who wants it.

### Keep the docs as a design reference

- Pros: the pattern stays discoverable.
- Cons: documentation for code that does not exist is drift; readers cannot run
  the examples.
- Rejected: docs describe the current tree (`AGENTS.md`, "Docs sync").

## Consequences

- `docs/` and `README.md` no longer mention `BaseBatchTask`; `.kilo/` is empty
  and removed.
- A project that wants the pattern restores it from git history
  (`git show 4e3640c:src/utils/base_batch_task.py`) and documents it in its own
  repo.
