# ADR-014: Collect reviews from the pdp_h5 review API with a time watermark

## Status

Accepted

## Date

2026-10-04

## Context

The project goal ("all product comments/reviews") was blocked on the web
endpoint: only `review_count`/`product_rating` were parsed from the product
payload. Live recon on 2026-10-04 (CDP XHR probes on this machine, plus the
frontend bundle `page.<hash>.js`) verified the page's own review endpoint:

- `POST /api/shop/pdp_h5/get_product_reviews`, same-origin, no
  msToken/X-Bogus/X-Tts-Oec-Bsid;
- body `{product_id, page_start, page_size, sort_rule, review_filter}`;
  `sort_rule=2` is most recent, `page_size=100` works, `filter 1/6` returns all
  stars;
- the response carries `product_reviews`, `has_more` and `total_reviews`
  (8,649 reviews on the largest test product);
- TikTok throttles with HTTP 200 `code: 100000` after a few consecutive
  requests, and a visible `#captcha-verify-image` may appear instead;
- the app patches `window.fetch` (it hides the `Response`), so the call must
  use XMLHttpRequest, as in ADR-013.

A full crawl of the current config is about 33k reviews, so reruns must fetch
only what is new instead of walking every page again.

## Decision

- `ReviewScraper` collects reviews by background XHR from the **product PDP
  tab**: the tab is navigated to the product once, a visible captcha is solved
  once (ADR-010), then pages are requested in a loop. No page reload per review
  page.
- Pagination is **newest first** (`sort_rule=2`, `page_size=100`, all stars).
- The stored file keeps the newest `review_time` as a **time watermark**. A
  rerun drops items older than the watermark and stops once a page is entirely
  older, so only new comments are fetched; there is no per-page resume state.
- A non-zero `code` (TikTok throttle `100000`) is retried with exponential
  backoff (`REVIEW_MAX_RETRIES`, `REVIEW_BACKOFF_SECONDS`) and then raises
  `ReviewsBlockedError`; an unsolved captcha or the login wall stops the batch
  too. The existing stop-on-block convention is kept.
- Storage uses the task-first layout
  `data/{file_type}/{task}/{date}/<product_id>.json`: reviews live in
  `data/raw/review/<week>/<pid>.json` and the product payload moves to
  `data/raw/product/<week>/<pid>.json` (paths in ADR-013 are superseded).
  Merged parts live in `data/merge/<task>/<week>/` and keep the existing R2
  prefixes `product-detail/` and `product-review/` (see ADR-012 for the merge
  and publish model).
- Reviews are collected by default; `--no-reviews` skips the pass,
  `--reviews-only` refreshes reviews for ids whose raw file already exists and
  `--reviews-max-pages N` caps the pages (testing).
- `docs/review-scraping.md` is the living flow/design document for this
  feature; update it with behavior changes.

## Alternatives Considered

### Scroll and click the review section in the UI

- Pros: uses exactly what the user sees.
- Cons: slow, one reload/click per 3 reviews (`page_size: 3` in the bundle),
  and every extra DOM interaction deepens risk control. Rejected.

### Use the Android app endpoint or the mobile `sdui_pdp`

- Pros: known from the sibling repo capture.
- Cons: different host, app authentication/signing, and the payload is app
  traffic; web cookies and origin do not apply. Rejected as leads only.

### Third-party review APIs (TikHub-style services)

- Pros: no scraping code.
- Cons: cost, rate dependence and an external service for public data the
  project already reaches through its own browser. Rejected.

### Store the full review-id set for incremental runs

- Pros: exact deduplication.
- Cons: for products with thousands of reviews the state is large and still
  needs a scan; a timestamp watermark plus `review_id` dedupe is enough.
  Rejected.

### Per-page resume checkpoints (stop mid-crawl, continue later)

- Pros: interruptions resume without re-reading pages.
- Cons: reviews shift between pages as new ones arrive, so page checkpoints are
  not stable; the watermark model is simpler and correct for newest-first.
  Rejected.

## Consequences

- With reviews enabled each product gets one PDP navigation (a captcha risk),
  on top of the product XHR; `--no-reviews` keeps the fast product-only batch.
- A throttle can stop the batch; the next run continues from the watermark, so
  progress is never lost.
- The review file grows with the product (a few MB for an 8.6k-review product)
  and is rewritten on each run; the merge layer then folds it into parts.
- R2 receives a second dataset (`product-review/`); its merge manifest and
  uploaded parts are tracked separately from the product merge.
- The verified endpoint and risk handling are documented in
  `docs/review-scraping.md` and referenced from `AGENTS.md`; do not guess
  alternatives without a fresh capture.
