# ADR-001: `src/` is the only importable package, imports are absolute from the repo root

## Status

Accepted

## Date

2026-09-24

## Context

The template is consumed by copying the tree into a new project, so every copy
picks up the import convention it finds. Two conventions were mixed:

- `tests/test_file_util.py` imports `from src.utils.file_util import ...`, which
  only resolves with the repo root on `sys.path`.
- `src/settings.py` imports `from consts import LogLevel`, which only resolves
  with `src/` itself on `sys.path`.

Nothing documented which one was intended, and pyright cannot resolve the bare
`consts` import from the repo root. The Dockerfile (`WORKDIR /app`, copies
`src/` and `main.py`, runs `python main.py`) works with the repo-root
convention.

## Decision

- `src/` is the only importable package; it has an `__init__.py`.
- All imports are absolute from the repo root: `from src.consts import ...`,
  `from src.utils import ...`.
- The repo root is the working directory for every command: pytest, pyright,
  scripts and the Docker image.
- `src` is never added to `sys.path` and code never relies on being run from
  inside `src/`.
- Host-side tooling under `scripts/` imports application code the same way and
  is never imported by the application.

## Alternatives Considered

### Flat modules at the repo root

- Pros: no package prefix.
- Cons: every copied project invents its own top-level names; the template's
  helpers collide with project code.
- Rejected: the package boundary keeps template code separate from project code.

### Install `src` as a package (`[build-system]` + `pip install -e .`)

- Pros: standard packaging; imports without the prefix.
- Cons: a template does not need to be distributable; it adds build metadata and
  an editable install step for no runtime benefit.
- Rejected: uv runs the code from the repo root without packaging.

### Put `src` on `PYTHONPATH` / `sys.path`

- Pros: makes the bare `from consts` import work.
- Cons: hidden state; behavior differs between the CLI, tests and the image.
- Rejected: one convention, no path hacks.

## Consequences

- `src/settings.py` was fixed to `from src.consts import LogLevel`.
- `python main.py` works because the script's directory (the repo root) is
  `sys.path[0]`; pytest inserts the repo root because `tests/` is a package.
- pyright, ruff and `scripts/dev/` resolve imports from the repo root.
- A copy of the template that renames the package updates every import and the
  Dockerfile.
