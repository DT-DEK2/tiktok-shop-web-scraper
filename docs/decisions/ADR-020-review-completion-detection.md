# ADR-020: Review completion is judged by the total, not by `has_more`

## Status

Accepted

## Date

2026-10-04

## Context

The review endpoint answers `has_more=false` on the page it considers last, but
the flag is not reliable mid-crawl: after a gate renewal the API answered
`has_more=false` while the stored count was far below `total_reviews` (measured
2026-10-04: 1000/8651, 1998/3746 and 1000/3560 on the top-review products, plus
three smaller bundles of the first job chunks). The old stop rule
(`has_more == false` -> complete) marked those bundles complete, so the job
skipped them and the truncation stuck.

## Decision

- A `has_more=false` answer is trusted only when the stored count is close to
  `total_reviews` (`TRUNCATION_RATIO=0.98` and an absolute gap of at least
  `TRUNCATION_MIN_GAP=5`); otherwise the crawl keeps walking pages.
- Two consecutive empty pages end the crawl (`EMPTY_PAGE_LIMIT=2`) and mark the
  bundle complete - that is the API really refusing to serve more.
- A page whose dated items are all older than the watermark still ends a
  refresh run first (unchanged).
- Bundles already written with a suspicious gap were repaired by hand: flipped
  to `complete=false` with `next_page = stored // page_size + 1` so the job
  resumes (the overlap is absorbed by the `review_id` dedupe, never a skip).

## Alternatives Considered

### Trust `has_more` and accept the truncation

- Pros: no extra requests.
- Cons: silently loses most of a product's reviews (88% on the 8.6k product).
  Rejected.

### Always fetch until an empty page (ignore `has_more`)

- Pros: one rule.
- Cons: two extra requests per product even for complete crawls, on a host
  where requests are the scarce resource. Rejected; the total check avoids the
  probes for complete crawls.

## Consequences

- Products whose total includes deleted reviews (gap under 2% or under 5
  items) are accepted as complete; bigger gaps cost up to two probe requests
  once, then the bundle is marked complete with whatever the API served.
- `total_reviews` is the reference; a missing or invalid total keeps the old
  `has_more` semantics.
- The repair was one-off; new bundles carry the right flag from the start.
