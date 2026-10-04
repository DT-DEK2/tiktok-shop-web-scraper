# ADR-017: The product scan is product-only; reviews are an explicit job

## Status

Accepted

## Date

2026-10-04

## Context

ADR-014 made review collection part of every `scrape` run, with `--no-reviews`
as the opt-out and `REVIEWS_ENABLED` as a settings switch. In practice the two
datasets are operated as two disjoint jobs (product payloads vs comments):
separate scripts, separate sources of truth for progress (`status` records vs
review watermarks) and very different risk profiles - the review API throttles
with `code 100000` after a few requests, and a single review block stops the
whole batch. Coupling them meant a product scan could be interrupted by a
review throttle (observed: a batch run without `--no-reviews` stopped at the
first product because its review page was gated), and the product job had to
carry review flags and settings it should not care about.

## Decision

- `main.py scrape` is **product-only**: it never constructs a `ReviewScraper`
  and never calls `get_product_reviews`.
- `main.py scrape --reviews-only` is the **review job**: it skips the product
  step for every id and only collects comments.
- Remove `--no-reviews` (there is no longer anything to opt out of) and the
  `REVIEWS_ENABLED` / `reviews_enabled` setting.
- `run_scrape` keeps its review parameter for the review job; the combined
  product+review flow is no longer reachable from the CLI.
- Supersedes the "reviews are collected by default / `--no-reviews`" part of
  ADR-014; everything else in ADR-014 (endpoint, newest-first ordering,
  watermark, stop-on-block) still stands.

## Alternatives Considered

### Keep reviews on by default with `--no-reviews`

- Pros: one command refreshes both datasets.
- Cons: the jobs stay coupled in configuration, source selection and failure
  behavior; the review throttle can stop a product run (observed live), and the
  owner explicitly asked to remove the flag. Rejected.

### Split into `scrape-products` / `scrape-reviews` subcommands

- Pros: the two jobs are visible in `--help`.
- Cons: more CLI churn and duplicated id/config handling for a distinction the
  `--reviews-only` flag already expresses; the job runners own the separation.
  Rejected.

### Keep `--no-reviews` as a compatibility no-op

- Pros: old command lines would keep working.
- Cons: a dead flag that suggests a behavior that no longer exists. Rejected.

## Consequences

- Refreshing both datasets needs two runs (`job_product.sh`, then
  `job_review.sh`); each is resumable and paced on its own.
- `.env.example` loses `REVIEWS_ENABLED`; `scripts/dev/env_check.py` stays in
  sync.
- The review settings (`REVIEW_*`) are only read when `--reviews-only` is set.
- The living flow document (`docs/review-scraping.md`) shows the two jobs
  side by side.
