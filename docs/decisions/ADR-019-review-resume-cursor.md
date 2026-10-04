# ADR-019: Review crawls resume from a page cursor

## Status

Accepted

## Date

2026-10-04

## Context

The review bundle was only written after a crawl finished. A block in the
middle (a failed captcha solve after 13 pages of the 8.6k-review product, seen
twice on 2026-10-04) threw the whole crawl away, and the next run walked pages
1..N again - burning the scarce verification windows. The API is page-based
(`page_start`) and offers no cursor token, and pages shift when new reviews
arrive.

## Decision

- The review bundle carries `complete` and `next_page`:
  - the scraper writes a **partial bundle after every page** and again on any
    exception, with `complete=false` and `next_page` = the page that failed;
  - a finished crawl writes `complete=true`.
- A rerun of an incomplete bundle **starts at `next_page`** and walks older
  pages until `has_more=false`; the watermark filter is skipped on purpose
  (the resumed pages are older than the watermark by definition).
- A rerun of a complete bundle refreshes from page 1 and stops at the watermark
  (only new comments). Bundles without `complete` (legacy) count as complete.
- Dedupe by `review_id` absorbs the page shift; an optional overlap check can
  be added later if gaps are observed.
- The review job's chunk skip logic treats an incomplete bundle as missing, so
  a partially crawled product is picked up again.

## Alternatives Considered

### Re-crawl from page 1 after a block

- Pros: no bundle fields.
- Cons: measured to waste the first pages and windows on every retry; the 8.6k
  product lost 13 pages twice. Rejected.

### Store raw per-page responses and rebuild

- Pros: exact replay.
- Cons: much larger storage for a few megabytes of records; the merged bundle
  already keeps the records. Rejected.

### Use an API cursor token

- Does not exist for this endpoint (page-based only). Rejected.

## Consequences

- A review file can be partial (`complete=false`) until its crawl finishes;
  consumers and the job skip logic must check the flag (missing flag = legacy
  complete).
- The resume saves the pages already paid for; with `page_size=500` one page is
  up to 500 reviews, so a block costs at most one page.
- The watermark semantics stay for refreshes; resume runs intentionally bypass
  the watermark filter.
