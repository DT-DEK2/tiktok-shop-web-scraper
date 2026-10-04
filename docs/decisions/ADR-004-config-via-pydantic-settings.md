# ADR-004: Configuration comes from `Settings` (pydantic-settings) and `.env.example`

## Status

Accepted

## Date

2026-09-24

## Context

`src/settings.py` defines the `Settings` class (`pydantic-settings`) and reads
`.env`, environment variables and CLI arguments. But `.env.example` was an empty
file, nothing documented the settings, and nothing prevented new code from
reading `os.environ` directly or from adding a setting that no template lists.
A copy of the template then has no single place to see or edit configuration.

## Decision

- `Settings` in `src/settings.py` is the only configuration surface. New code
  receives values from it; it never reads `os.environ` directly.
- `.env.example` is committed, holds every key with a placeholder or default,
  and never holds secrets; `.env` is gitignored.
- Adding a setting means adding a field to `Settings` and the matching key to
  `.env.example` in the same commit.
- `scripts/dev/env_check.py` (also a CI step) fails when `Settings` fields, the
  `.env.example` keys and `os.environ` reads drift apart.
- `Settings` keeps `cli_parse_args=True`, so CLI flags override the file.

## Alternatives Considered

### `os.environ` everywhere

- Pros: no class, no dependency.
- Cons: no defaults, no validation, no discoverability; typos fail at runtime.
- Rejected: pydantic-settings already provides validation and CLI parsing.

### `python-dotenv` plus manual parsing

- Pros: minimal.
- Cons: reimplements what `Settings` already does and still has no validation.
- Rejected: the dependency exists (`python-dotenv` is used by `main.py`) but
  settings belong in one typed model.

### No committed example file

- Pros: nothing to keep in sync.
- Cons: a fresh copy has no list of what to configure; secrets creep into
  committed files.
- Rejected: the example file is the contract, the check keeps it honest.

## Consequences

- `.env.example` lists `LOG_LEVEL`, `HOST`, `PORT` and `WORKERS`.
- The env check runs in CI, so drift fails a PR instead of a deployment.
- Secrets stay in `.env` (gitignored) and in the platform's secret store; the
  template never commits a real credential.
