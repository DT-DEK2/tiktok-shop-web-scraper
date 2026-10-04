# Review and comment scraping

Status: **implemented** (2026-10-04; endpoint verified live the same day).
This is the living plan for the review feature: keep the flows below updated in the
same commit whenever the behavior, layout or commands change.

Goal: scrape **all** product reviews/comments for every product in a batch,
newest first, through background XHR from the product PDP tab (no page reload
per review page).

## Verified endpoint (live recon 2026-10-04)

```
POST /api/shop/pdp_h5/get_product_reviews
```

- Same-origin call from a `shop.tiktok.com` tab. No msToken/X-Bogus/X-Tts-Oec-Bsid.
- The app patches `window.fetch` (it hides the `Response`), so use **XMLHttpRequest**
  (same pattern as `_FETCH_PDP_JS` in `src/scraper/product/product.py`).
- Request body:

```json
{
  "product_id": "1730792491025599396",
  "page_start": 1,
  "page_size": 500,
  "sort_rule": 2,
  "review_filter": {"filter_type": 1, "filter_value": 6}
}
```

| Field | Value | Meaning |
|---|---|---|
| `sort_rule` | 1 | RECOMMENDED |
| `sort_rule` | 2 | MOST_RECENT (newest first) |
| `filter_type` | 1 | filter by star (`filter_value` 1-5, 6 = all) |
| `filter_type` | 2 | reviews with images/videos (`filter_value` = 1) |
| `filter_type` | 3 | verified purchase (`filter_value` = 1) |
| `filter_value` | 6 | all stars |

- Response:

```json
{
  "product_reviews": [],
  "has_more": true,
  "total_reviews": "8649",
  "review_ratings": {},
  "base_resp": {}
}
```

- Review item fields: `review_id`, `product_id`, `sku_id`, `sku_specification`,
  `reviewer_id`, `reviewer_name` (masked), `reviewer_avatar_url`, `review_rating`,
  `review_time` (unix ms, string), `review_text`, `review_images[]`,
  `display_image_url`, `is_verified_purchase`, `is_incentivized_review`,
  `review_country`, `product_name`.

Verified live:

- `page_start` is 1-based; page 1 and page 2 do not overlap; `sort_rule=2`
  returns `review_time` in descending order.
- `page_size=500` is the default; 1000 is accepted (1000 items) and 2000 answers an empty payload, so 500 stays the safe maximum.
- Test products: `1730792491025599396` = 8,649 reviews (87 pages at size 100);
  `1729635493099702830` = 5 reviews.
- Current config: 110 products, about 33,091 reviews -> about 331 requests,
  roughly 11 minutes of pure fetch time at 2s per page.

Risk-control behavior already observed:

- Captcha `#captcha-verify-image`: the existing solver
  (`src/scraper/common/captcha.py`, `ensure_no_captcha`) solves it over CDP.
- `code:100000` (HTTP 200) appeared after about 4-5 consecutive review requests
  and persisted (throttle/soft-block). An invalid product id returns the same code.
- A fresh profile hits `waf_force_login`; a profile with a live session
  (`browser_data/browser_0`) or the ADR-011 login notebook is required.

## Decisions

- **Storage: merge and upload to R2** under `product-review/`
  (`s3://<R2_BUCKET_RAW>/product-review/week=<week>/part-NNNNN.json`), reusing the
  size-bounded merge machinery (`merge.py`, `MERGE_MAX_SIZE_MB`/`MERGE_MAX_FILES`).
- **Incremental by time watermark**: each review file stores the newest
  `review_time` seen so far; a rerun crawls newest-first and stops once a page is
  entirely older than the watermark. No page-by-page resume needed.
- **Reviews are always fetched from the product PDP tab**: the tab is navigated
  to the product PDP once per product, captcha solved if visible, then all review
  pages are fetched in the background.
- **Stored payload**: review records + metadata only; raw per-page responses are
  not kept (a `--reviews-raw` flag can be added later if debugging needs it).

## Flows

### Flow 1 - the two jobs (main.py -> pipeline)

```
PRODUCT JOB                                   REVIEW JOB
main.py scrape                                main.py scrape --reviews-only
   |                                             |
   +- 1. Collect product ids (same sources)      +- 1. Collect product ids (same sources)
   +- 2. Open browser: attach notebook (ADR-011) +- 2. Open browser (same)
   |      or launch Chrome + proxy               |
   +- 3. run_scrape(ids)                         +- 3. run_scrape(ids)
        |                                             |
        +- ProductScraper.scrape(pid)                 +- ReviewScraper.scrape_all(pid)
        |    +- tab not on shop.tiktok.com?           |    +- navigate tab to the product PDP
        |    |   -> open shop home once               |    +- XHR get_product_reviews (loop pages)
        |    +- captcha? -> solver once               |    +- save data/raw/review/<week>/<pid>.json
        |    +- XHR page_data (1 per product)         |
        |    +- captcha/verification gate (code       +- blocked? (unsolved captcha / login wall /
        |    |   10000) -> solve + retry, then stop    |    code 100000 after retries)
        |    +- save data/raw/product/<week>/<pid>.json     -> stop the batch, rerun later
        |         with status ok/deleted/...          |
        |                                             +- batch end: merge review files
        +- blocked? -> stop the batch                 -> R2 product-review/week=...
             (terminal statuses keep the batch going)
        |
        +- batch end: merge product files
             -> R2 product-detail/week=...
```

The product scan never calls the review API; the review job never fetches
product payloads (`--reviews-only` skips the product step for every id). A
rerun skips terminal product records and refreshes reviews from the watermark.

### Flow 2 - review loop (reviews.py)

```
scrape_all(product_id)
   |
   +- read previous review file, if any -> watermark = newest review_time
   |
   +- ensure the tab is on the product PDP; captcha? -> solve once
   |
   +- page_start = 1, seen_ids = {}, collected = []
   |
   +- LOOP: XHR POST /api/shop/pdp_h5/get_product_reviews
     |    body = {product_id, page_start, page_size: 500,
     |            sort_rule: 2,                          (newest first)
     |            review_filter: {filter_type: 1, filter_value: 6}}
     |
     |   +- captcha visible on the tab?
     |   |     -> ensure_no_captcha once per page
     |   |     -> solve failed or captcha returned -> CaptchaDetectedError (stop batch)
     |   |
     |   +- code 10000 / 100000 (verification gate)?
     |   |     -> renew: solve a visible captcha, else clear the shop
     |   |        cookies/cache/storage and solve the fresh challenge, else
     |   |        restart the browser, else rotate the exit IP
     |   |        (PROXY_CHANGE_IP_URL); reopen the PDP, solve, retry the page
     |   |     -> renewal failed or REVIEW_GATE_CYCLES reached
     |   |        -> ReviewsBlockedError (stop batch, rerun later)
     |   |
     |   +- any other code / empty first page with a total?
     |   |     -> backoff 5s -> 15s -> 45s, retry the same page
     |   |     -> retries exhausted -> ReviewsBlockedError
     |   |
     |   +- append product_reviews[] to collected, dedupe by review_id
     |   +- save the partial bundle (complete=false, next_page=page+1)
     |   |
     |   +- page entirely older than the watermark -> break (nothing new)
     |   +- has_more == false and stored ~ total -> break (complete=true)
     |   +- has_more == false but stored << total -> keep walking
     |   +- two consecutive empty pages -> break (complete=true)
     |   +- page_start += 1; sleep(~0.2-0.5s jitter)
     |
     +- save data/raw/review/<week>/<pid>.json
          {complete, next_page, total_reviews, fetched_reviews,
           newest_review_time, reviews: [ newest first, deduped ]}
```

A blocked crawl keeps its partial bundle (`complete=false`, `next_page` = the
gated page); the next run resumes there instead of walking page 1 again
(ADR-019). A complete bundle refreshes from page 1 and stops at the watermark.
A `has_more=false` answer is trusted only when the stored count is close to
`total_reviews`; a premature false (seen after a gate renewal) keeps walking
and two consecutive empty pages end the crawl (ADR-020).

### Verification gate (ADR-018)

Measured live 2026-10-04:

- a solved captcha opens a window of a few requests (page_size 500 ->
  up to ~1500 reviews per window), then the envelope answers `code 10000`;
- reopening the PDP in the same browser session does not re-challenge, but
  **restarting the browser** (same profile, same IP) produces a fresh captcha
  and a new window - the cheap renewal;
- the **logged-in profile is hard-gated** (no captcha at all); reviews do not
  need a login, so the review job owns a dedicated profile
  (`REVIEW_BROWSER_ID`, default 8) behind the proxy and never attaches;
- rotating the exit IP (`open/change-ip/<key>`) also yields a new challenge and
  is reserved for a real ban/exception (owner policy), because it burns the
  provider quota.

`_renew_gate` therefore: solves a visible captcha, else **clears the shop
cookies/cache/storage** and solves the fresh challenge (measured: no logout
wall, no profile churn), else restarts the owned browser, else rotates the exit
IP through `PROXY_CHANGE_IP_URL` (reserved for a real ban/exception);
`REVIEW_GATE_CYCLES` caps the renewals per page. Pages are fetched back-to-back
inside the window (a 0.2-0.5s jitter constant in `reviews.py`; pacing between
products uses `REQUEST_DELAY_*`), and the periodic `PROXY_ROTATE_EVERY` restart
is disabled for the review job.

### Flow 3 - storage and merge

```
data/
 |- raw/product/<week>/<pid>.json      (page_data payload)
 |     -> merge.py -> data/merge/product/<week>/part-NNNNN.json
 |                  -> R2 product-detail/week=<week>/...
 |
 |- raw/review/<week>/<pid>.json       (new: reviews + metadata, newest first)
 |     -> merge.py -> data/merge/review/<week>/part-NNNNN.json
 |                  -> R2 product-review/week=<week>/...
 |
 |- html/product/<week>/<pid>.html     (only with --navigate)
 +- capture/<stamp>/capture.json       (endpoint discovery, unchanged)
```

### Flow 4 - before and after

```
BEFORE: 1 product = 1 page_data request            -> only review_count / rating
AFTER:  1 product = 1 page_data request
                  + N review page requests
         N = ceil(total_reviews / 100), 1-3s apart
         no page reload per review page: all through XHR in the open tab

Example: 110 products / about 33,091 reviews -> about 331 review requests,
about 11 minutes of pure fetch. One 8,649-review product -> 87 pages,
about 3 minutes at 2s per page (plus backoff when 100000 appears).
```

## Design

### `src/scraper/review/reviews.py` (new)

- `REVIEWS_API_PATH = "/api/shop/pdp_h5/get_product_reviews"`.
- `REVIEWS_XHR_JS`: XHR helper following `_FETCH_PDP_JS` (arguments =
  `[apiPath, body]`).
- `ReviewScraper(browser, *, page_size=500, sort_rule=2, filter_type=1,
  filter_value=6, delay_min, delay_max, captcha_attempts, max_pages=0,
  change_ip_url="", gate_cycles=30)`:
  - `scrape_all(product_id) -> dict`.
  - `ReviewsBlockedError` when the verification gate cannot be renewed or the
    non-gate retries are exhausted; reuse `CaptchaDetectedError` and
    `LoginRequiredError` from `product.py`.
  - `_renew_gate`: solve a visible captcha, else restart the owned browser,
    else rotate the exit IP through `change_ip` (ADR-018).
  - PDP tab management and captcha guard, same conventions as `ProductScraper`.

### `common/pipeline.py` and `common/storage.py`

- `reviews_path(data_dir, product_id, partition)` ->
  `data/raw/review/<week>/<pid>.json`, written with `save_json_atomic` by the
  scraper (it owns the watermark read/merge).
- The `data/{file_type}/{task}/{date}/...` layout lives in `storage.py`
  (`raw_dir`/`raw_path`/`reviews_path`/`merge_dir`/`merge_part_path`/
  `merge_manifest_path`).
- `run_scrape`: the review job collects reviews for every selected id; a review
  failure never discards a raw payload. Captcha/login/gate blocks stop the
  batch (`blocked=True`).
- `ScrapeResult` gains `reviews_path`, `reviews_count`, `review_error`.
- `merge.py` is generalized to run twice (product and review) through a
  `MergeDataset(task, r2_prefix)`; the R2 prefixes stay `product-detail` and
  `product-review`.

### CLI and settings

- `scrape` (product job): never calls the review API.
- `scrape --reviews-only` (review job): skips the product step for every id.
- `scrape --reviews-max-pages N` (0 = all; useful for testing).
- Settings: `review_page_size=500`, `review_gate_cycles=30`,
  `review_browser_id=8` (dedicated profile) and `proxy_change_ip_url` (empty
  disables rotation; `REVIEWS_ENABLED` was removed with ADR-017). Page pacing
  and non-gate retries are module constants in `reviews.py`, not settings.

### Tests (offline, `tmp_path`, never `data/`)

- `tests/review/test_reviews.py` with a `FakeBrowser` (like `tests/product/test_product_fetch.py`):
  pagination stop rules (premature `has_more`, empty pages, watermark); dedupe
  by `review_id`; gate renewal paths (captcha, rotation with a mocked
  `change_ip`, cycle cap); captcha guard; XHR JS receives `arguments`.
- `tests/common/test_storage.py`: task-aware paths (`reviews_path`, `merge_dir`).
- `tests/common/test_pipeline_reviews.py`: review-only flow and review block
  stops the batch.
- `tests/test_main_reviews.py`: the review CLI flags.

### Docs

- `AGENTS.md` domain notes point here for the verified endpoint.
- `README.md` documents the new commands and the data layout.
- ADR: `docs/decisions/ADR-014-review-scraping.md` (background XHR,
  newest-first, watermark, stop-on-block),
  `docs/decisions/ADR-017-separate-review-job.md` (the product scan is
  product-only; reviews are an explicit job),
  `docs/decisions/ADR-018-review-gate-rotation.md` (captcha windows + ZingProxy
  rotation), `docs/decisions/ADR-019-review-resume-cursor.md` (partial bundle +
  `next_page`) and `docs/decisions/ADR-020-review-completion-detection.md`
  (trust `has_more` only near the total).

## Rollout

1. Small product (`1729635493099702830`, 5 reviews):
   `uv run python main.py scrape --reviews-only --product-id 1729635493099702830
   --reviews-max-pages 5`
   -> inspect `data/raw/review/<week>/1729635493099702830.json`.
2. Large product (`1730792491025599396`, 8.6k reviews): run a limited number of
   pages and measure how many pages each captcha window yields; adjust the
   page-jitter constants in `reviews.py` if the restarts are too frequent.
3. Batches of 5, then 20, then the full config. If blocks persist, run through
   the ADR-011 login notebook so the CLI attaches to a fresh session.

## Risks and open items

- `code:100000` may be a temporary throttle or a longer-lived per-session gate;
  rollout steps 1-2 measure it. The design backs off and stops instead of
  hammering.
- `page_size` above 1000 is untested; 500 is the chosen default (1000 is accepted, 2000 answers an empty payload).
- The PDP requirement for reviews is a design choice; if a later recon shows
  the endpoint also works from the home tab, the extra navigation can be
  dropped.
