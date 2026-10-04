# docs/ - project details and decisions

`README.md` at the repo root is the entry point and [`AGENTS.md`](../AGENTS.md)
is the working contract. Everything that concerns one topic in depth lives here.

| Path | Contents |
|---|---|
| `performance.md` | async vs sync file I/O benchmarks and the guidance they support |
| `review-scraping.md` | review/comment scraping: verified endpoint, decisions and flows (living doc) |
| `decisions/` | architecture decision records (ADRs) |

## Conventions

- English only, no emoji (see `AGENTS.md`, "Language and style").
- One file per topic, named after the topic.
- A decision that is expensive to reverse gets an ADR under `decisions/`, using
  the Status / Date / Context / Decision / Alternatives Considered / Consequences
  format.
- Accepted ADRs are never edited: write a new ADR that supersedes one.
- A change that alters behavior, layout or commands updates the docs in the same
  commit.
- In-flight features keep a living doc here with their flow diagrams
  (`docs/review-scraping.md` is the current one); update the flow whenever the
  behavior or layout changes so it stays easy to follow.

## Decisions

| ADR | Decision |
|---|---|
| [ADR-001](decisions/ADR-001-layout-and-import-roots.md) | `src/` is the only importable package; imports are absolute from the repo root |
| [ADR-002](decisions/ADR-002-quality-gate.md) | ruff + pyright (`basic`) + new-findings-only gate + pytest in CI |
| [ADR-003](decisions/ADR-003-english-only-docs.md) | English-only docs and source strings, no emoji |
| [ADR-004](decisions/ADR-004-config-via-pydantic-settings.md) | Configuration comes from `Settings` (pydantic-settings) and `.env.example` |
| [ADR-005](decisions/ADR-005-python-pinned-to-image.md) | Python 3.12 and the dependency pins mirror the Docker image |
| [ADR-006](decisions/ADR-006-no-batch-framework-in-template.md) | The template ships no batch-processing framework; project repos own theirs |
| [ADR-007](decisions/ADR-007-no-driver-cdp-and-local-proxy.md) | Real Chrome over CDP; authenticated upstream proxy via local middleware |
| [ADR-008](decisions/ADR-008-settings-without-cli-parsing.md) | `Settings` reads `.env`/env only; argparse subcommands own the CLI |
| [ADR-009](decisions/ADR-009-product-config-from-r2.md) | Product configs are data on R2 (`configs/product/<name>.yaml`); the scraper mirrors them locally |
| [ADR-010](decisions/ADR-010-captcha-solver.md) | The captcha solver is ported from tiktok-live (puzzle/rotate, CDP, `tenon`) |
| [ADR-011](decisions/ADR-011-persistent-login-notebook.md) | A login notebook keeps Chrome alive; the CLI attaches to it |
| [ADR-012](decisions/ADR-012-drop-parsed-merge-raw-to-r2.md) | Drop the parsed layer; merge raw per batch and publish to `tiktok-raw` |
| [ADR-013](decisions/ADR-013-fetch-pdp-h5-api.md) | Fetch PDP data from the page's `pdp_h5` API; navigation is the fallback |
| [ADR-014](decisions/ADR-014-review-scraping.md) | Collect reviews from the `pdp_h5` review API, newest first with a time watermark |
| [ADR-015](decisions/ADR-015-split-scraper-by-job.md) | Split `src/scraper` by job: `common/`, `product/`, `review/` |
| [ADR-016](decisions/ADR-016-status-records.md) | Terminal status in the product raw record; only a block fails a run |
| [ADR-017](decisions/ADR-017-separate-review-job.md) | The product scan is product-only; reviews are an explicit `--reviews-only` job |
| [ADR-018](decisions/ADR-018-review-gate-rotation.md) | Review gate renews through captcha windows and ZingProxy IP rotation |
| [ADR-019](decisions/ADR-019-review-resume-cursor.md) | Review crawls resume from a page cursor (`complete` / `next_page`) |
| [ADR-020](decisions/ADR-020-review-completion-detection.md) | Review completion is judged by `total_reviews`, not by `has_more` |
