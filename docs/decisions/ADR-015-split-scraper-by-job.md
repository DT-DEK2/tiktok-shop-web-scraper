# ADR-015: Split src/scraper by job (common / product / review)

## Status

Accepted

## Date

2026-10-04

## Context

`src/scraper/` grew into nine flat modules that mix two jobs with shared
plumbing: the product job (`product.py`, `parser.py`, `product_config.py`), the
review job (`reviews.py`) and code both depend on (`captcha.py`, `capture.py`,
`live_session.py`, `merge.py`, `pipeline.py`, `storage.py`). Flat imports
(`src.scraper.<module>`) hide the job boundaries, and the CLI already exposes the
two jobs separately (`--no-reviews` / `--reviews-only`), so the package layout no
longer matched how the code is used and operated.

## Decision

- Split `src/scraper/` into three subpackages:
  - `common/`: `captcha.py`, `capture.py`, `live_session.py`, `merge.py`,
    `pipeline.py`, `storage.py`;
  - `product/`: `parser.py`, `product.py`, `product_config.py`;
  - `review/`: `reviews.py`.
- Each subpackage has an `__init__.py` that re-exports its public names, so
  imports read by job: `from src.scraper.product import ProductScraper`,
  `from src.scraper.review import ReviewScraper, ReviewsBlockedError`,
  `from src.scraper.common.storage import raw_path, reviews_path`. The top-level
  `src/scraper/__init__.py` keeps its re-export surface.
- Inside the package, modules import concrete modules (no cycles); the review
  job may import the product package for the shared PDP URL/error helpers
  (`build_product_url`, `CaptchaDetectedError`, `LoginRequiredError`,
  `is_login_wall`) - a one-way product <- review dependency.
- Tests mirror the package: `tests/common/`, `tests/product/`,
  `tests/review/`; CLI, browser, proxy and utility tests stay at `tests/` root.
- No behavior, CLI, storage or R2 change; only module paths and docs change.

## Alternatives Considered

### Keep the flat package

- Pros: no import churn.
- Cons: job boundaries stay implicit, and the two jobs keep growing into one
  namespace; rejected once the review job landed (ADR-014).

### Only add `product/` and `review/` (shared files at the root)

- Pros: smaller diff.
- Cons: the root would mix job packages and shared modules, so "where does a new
  file go" stays ambiguous. Rejected.

### Group by artifact type (`api/`, `parsing/`, `storage/`, `support/`)

- Pros: familiar layering names.
- Cons: the codebase is organized and operated by job (two runners, two sources,
  two R2 prefixes), not by layer; layer folders would scatter one job across
  four places. Rejected.

## Consequences

- Import paths change across ~18 files (`main.py`, `src/`, `tests/`, `scripts/`);
  the `__init__.py` re-exports keep the public surface stable.
- Ruff per-file ignores for the captcha solver moved to the new path; no rule
  changes.
- Future shared helpers belong in `common/`, not in `product/`; the review job's
  one-way import of the product package is tolerated until those helpers move.
- Living docs (`AGENTS.md`, `docs/review-scraping.md`, `README.md`) list the new
  layout; accepted ADRs are not edited.
