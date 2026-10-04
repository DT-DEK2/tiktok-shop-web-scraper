# scripts/ - host-side tooling

Scripts that run on a developer machine or in CI. Nothing here is imported by
the application and nothing here is copied into the Docker image.

| Script | Purpose |
|---|---|
| `dev/ci_quality_gate.py` | fail only on new ruff/pyright findings versus a base ref |
| `dev/env_check.py` | keep `.env.example`, `Settings` and `os.environ` reads in sync |
| `dev/zingproxy_check.py` | verify a ZingProxy change-ip key rotates the proxy exit IP |

## Conventions

- `ROOT="$(cd "$(dirname "$0")/../.." && pwd)"` - two levels up from any set.
- Shell scripts start with `set -euo pipefail` and print ASCII markers
  (`[TAG]`, `[1/3]`, `->`, `OK`), never emoji (`AGENTS.md`, "Language and style").
- Python tooling runs through `uv run`, is fully annotated, and passes
  `ruff check` and `pyright` in `basic` mode.
- Paths and credentials come from the environment; scripts never hardcode them.
- `scripts/` is host tooling, not a package: `INP001` is ignored there
  (`.ruff.toml`, per-file ignores).

## Adding a script

1. Put it under the set it belongs to (`dev/` for repo tooling).
2. Add a row to the table above and to the `README.md` structure tree.
