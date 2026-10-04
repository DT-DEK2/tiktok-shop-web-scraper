# ADR-002: ruff + pyright (`basic`) + new-findings-only gate + pytest in CI

## Status

Accepted

## Date

2026-09-24

## Context

`.ruff.toml` selects a strict rule set, but nothing enforced it: pre-commit runs
ruff with `--fix --exit-zero`, so findings never block a commit, and the only
workflow built a Docker image. There was no type checker at all.

Measured on 2026-09-24 before adoption:

- `uv run ruff check .` - **315 findings**: 184 in `tests/test_file_util.py`
  (asserts, missing annotations, `os.path`/`open`, blocking calls in async
  tests, magic values) and 131 in `src/` (missing annotations, commented-out
  code, broad `except`, `format` parameter shadowing the builtin, magic values,
  timezone-naive datetimes, a mutable default).
- `uv run pyright` - not configured; with the project venv the only code error
  was `session` possibly unbound in `file_util.py`.
- `uv run pytest tests/` - 30 passing tests.

A strict full-repo check would have been red on day one and blocked every PR. A
gate that only lints changed files would let new debt in silently.

## Decision

`.github/workflows/ci.yml` runs three jobs on every PR:

- `static-checks`: `ruff check`, `ruff format --check`, `pyright` and
  `scripts/dev/env_check.py` from the locked uv environment. This job is green:
  the 131 `src/` findings were fixed in the adoption change, and
  `tests/test_file_util.py` gets per-file ignores for the test-only idioms.
- `quality-gate`: `scripts/dev/ci_quality_gate.py` compares diagnostic
  fingerprints of the working tree with the base ref and fails only on findings
  the change introduces (new files must be fully clean).
- `tests`: `uv run pytest tests/`.

`tests/**` per-file ignores: `S101` (asserts are the test idiom), `ANN001`,
`ANN201`, `ANN202`, `ANN205` (annotations are optional in tests), `PTH110`,
`PTH118`, `PTH123`, `PTH202` (`os.path`/`open` in tests are fine), `ASYNC230`
(tests set up fixtures with blocking writes) and `PLR2004` (magic values are the
data under test).

pyright runs in `basic` mode over `src/`, `tests/` and `scripts/`; strict mode
over legacy code would be a separate project. `venvPath`/`venv` are pinned so
the interpreter resolves the same way through `uv run` and directly.

## Alternatives Considered

### Strict full-repo ruff/pyright only

- Pros: one job, strongest gate.
- Cons: red on day one; nobody can land a PR until all 315 findings are fixed,
  including the tests.
- Rejected: the new-findings gate keeps legacy debt from blocking changes while
  preventing new debt, and the `src/` debt was cleared at adoption anyway.

### Changed-files-only lint (no baseline comparison)

- Pros: simple.
- Cons: a second occurrence of an existing finding in a changed file goes
  unnoticed; no full-repo signal.
- Rejected: the fingerprint gate compares counts, not sets.

### Fix the tests too

- Pros: the whole repo is uniformly strict.
- Cons: 184 findings of churn (`assert` -> explicit checks, `os.path` ->
  `pathlib`, annotations on fixtures) with no behavior change.
- Rejected: per-file ignores document that tests intentionally use these idioms.

### No type checker / pre-commit as the gate

- Pros: less setup.
- Cons: pre-commit is not enforced for every contributor and the hook is
  deliberately non-blocking (`--exit-zero`).
- Rejected: CI is the source of truth; pre-commit stays a convenience.

## Consequences

- New and changed files must be clean; untouched legacy files may keep their
  per-file-ignored idioms until someone edits them.
- Tooling lives in the `dev` dependency group and never reaches the image.
- Revisiting strict pyright or removing a per-file ignore means a new ADR with a
  findings baseline.
