# ADR-008: `Settings` does not parse the CLI; the subcommands own their flags

## Status

Accepted

Supersedes the CLI clause of
[ADR-004](ADR-004-config-via-pydantic-settings.md) ("`Settings` keeps
`cli_parse_args=True`").

## Date

2026-10-03

## Context

ADR-004 kept `cli_parse_args=True` so CLI flags could override the settings file.
This repository exposes a **subcommand CLI** through argparse (`main.py scrape`,
`main.py capture`). With the pydantic CLI source active, `--help` is captured by
`Settings` before argparse runs: `python main.py --help` printed the Settings
options and `python main.py scrape --help` never reached the subcommand help.
Two parsers also made flag ownership ambiguous (`--limit` was ignored by
`Settings`, `--page_timeout` by argparse), and platform rules keep tuning knobs
out of the CLI surface.

## Decision

- `Settings` reads `.env` and environment variables only (`cli_parse_args`
  disabled).
- Task flags live in `main.py` argparse and say *what* to do (`--product-id`,
  `--ids-file`, `--limit`, `--no-proxy`, `--no-skip`, `--url`, `--seconds`).
- Values that are decisions rather than task inputs (delays, retries, rotate
  interval, region/locale defaults) stay as `Settings` fields or module
  constants, not CLI flags.

## Alternatives Considered

### Keep `cli_parse_args=True` and rename colliding flags

- Pros: no change to ADR-004.
- Cons: `--help` still belongs to `Settings`; any future field name can collide
  with a task flag. Rejected.

### Instantiate `Settings` lazily after `argparse`

- Pros: argparse's `--help` would win.
- Cons: hides a second parser that still reads `sys.argv` from import paths and
  tests; ownership stays ambiguous. Rejected.

### Strip `--help` from `sys.argv` before importing `Settings`

- Pros: minimal diff.
- Cons: fragile and surprising; any tooling that imports `src.settings` inherits
  the hack. Rejected.

## Consequences

- `python main.py --help` and `main.py scrape --help` show the real CLI.
- `.env.example` is still the full configuration contract and
  `scripts/dev/env_check.py` still guards it; only the CLI override path is gone.
- A setting change is a field plus a `.env.example` key; a task-input change is
  an argparse argument.
