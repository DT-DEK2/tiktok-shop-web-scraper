# ADR-005: Python 3.12 and the dependency pins mirror the Docker image

## Status

Accepted

## Date

2026-09-24

## Context

The Python version appears in five places: `.python-version`, `requires-python`
in `pyproject.toml`, `[tool.ruff] target-version`, the CI `python-version` and
the Docker base image (`ghcr.io/astral-sh/uv:python3.12-bookworm-slim`). The
dependency versions live in `uv.lock`, and the Dockerfile installs with
`uv sync --locked`. Drift between any of these means CI, local development and
production run different interpreters or dependency sets.

## Decision

- Python 3.12 everywhere; the five version declarations move together in one
  commit.
- `uv.lock` is the single dependency source: `uv sync` locally, `uv sync
  --locked` in CI and in the Dockerfile.
- Never `pip install` into `.venv`; add the dependency to `pyproject.toml`, run
  `uv lock`, then `uv sync`.
- Runtime dependencies stay in `[project.dependencies]`; test and tooling
  dependencies (pytest, ruff, pyright, pre-commit) stay in the `dev` group so
  the image does not ship them.

## Alternatives Considered

### Track the newest Python and let the image float

- Pros: no coordination work.
- Cons: local runs and the image diverge silently; a syntax or wheel change
  fails only in production.
- Rejected: the template is copied into projects where that failure is costly.

### Separate requirement files per environment

- Pros: explicit.
- Cons: duplicates `uv.lock`, drifts from it, and uv already models groups.
- Rejected: one lock file, one source of truth.

## Consequences

- `pytest` and `pytest-asyncio` moved from the runtime dependencies to the `dev`
  group; the image no longer installs them.
- Bumping Python means touching `.python-version`, `pyproject.toml`,
  `.ruff.toml`, `pyproject.toml` `[tool.pyright]`, `.github/workflows/ci.yml`
  and `docker/Dockerfile` in the same commit.
