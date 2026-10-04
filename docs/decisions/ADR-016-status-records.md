# ADR-016: Terminal status in the product raw record

## Status

Accepted

## Date

2026-10-04

## Context

A 500-product batch surfaced four products that TikTok answers with a component
error stub (`error_code 23002002`, `"get product detail not exist"`) instead of
product data, while HTTP and the API envelope stay 200/`code:0`. The batch exit
code treated those terminal failures as a run failure, so the job runner kept
sleeping and retrying them, and a consumer could not tell a removed product from
a product that had simply not been scraped yet. The owner requirement is one
file per selected product ("100 products -> 100 files") that records the real
status of every product.

## Decision

- Every processed product writes exactly one record to
  `data/raw/product/<week>/<pid>.json`:
  - `status: ok` plus the payload for a successful fetch;
  - a terminal status without a payload for an unavailable product:
    `deleted` (error code `23002002` / a "not exist" message),
    `not_available_region` (message names a region/country),
    `unavailable` (any other component error stub), each with
    `error_code`/`error_message` verbatim;
  - `failed` for exhausted transient errors (and any other retryable error);
    a `failed` record is retried and overwritten by the next run;
  - a risk-control block (`captcha`/login/`code 100000`) writes **no** record
    and stops the batch, so a rerun fills the gap instead of fossilizing it.
- `validate_product_payload` raises `ProductUnavailableError` carrying
  `error_code`/`error_message`; `classify_product_error` maps a stub to the
  status value. Known codes are not guessed beyond the observed
  `23002002`; other stubs are stored verbatim as `unavailable`.
- `skip_existing` treats a raw record as done when its status is terminal
  (`ok`, `deleted`, `not_available_region`, `unavailable`); `failed` records
  and missing files are scraped again; records without a `status` field (legacy
  files) count as `ok`.
- `cmd_scrape` exits `0` when no product was blocked, even when terminal
  failures exist; only a block (or a merge/upload failure) returns `1`. The
  `[DONE]` line counts the statuses, and the job runners retry only on a block.
- Status records ride the existing `product-detail` merge/R2 dataset; no new
  prefix is introduced (the owner chose "raw dir, local only").

## Alternatives Considered

### Separate `data/status/product/<week>/` dataset

- Pros: keeps the raw payload dataset clean.
- Cons: two files per product and a second dataset to merge/upload; the owner
  explicitly preferred one file per product in the raw directory. Rejected.

### Keep failures out of the raw directory (log only)

- Pros: no schema change.
- Cons: no auditable per-product status; a rerun cannot distinguish "done" from
  "not reached". Rejected.

### Retry deleted products on every run

- Pros: a removed product may come back.
- Cons: burns requests on a terminal answer and makes jobs loop forever (the
  observed 6-hour retry loop). Rejected; a `deleted` product is data.

### Upload a distinct `product-status/` prefix

- Pros: clean status dataset.
- Cons: an extra dataset for metadata that fits one field per record. Rejected.

## Consequences

- Product-detail parts now contain records without `data`; consumers must filter
  `status != "ok"` (or read `error_code`) before parsing.
- A completed batch has one raw file per selected product (`500 -> 500`),
  including removed products, and `deleted`/`unavailable` products are skipped
  by the next run.
- The job runners stop retrying a batch whose only failures are terminal.
- Legacy raw files without a status field stay valid and are treated as `ok`;
  they are not rewritten (a rewrite would re-merge them and duplicate records).
