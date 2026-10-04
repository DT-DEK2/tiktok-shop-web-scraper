# ADR-012: Drop the parsed layer; merge raw files per batch and publish to R2

## Status

Accepted

## Date

2026-10-04

## Context

Every scraped product produced three artifacts: `raw/<week>/<product_id>.json`,
`parsed/<week>/<product_id>.json` (flattened fields) and the debugging HTML. The
parsed layer duplicated the raw bytes, and its only consumer was the test suite:
downstream reads the raw payload and does its own mapping. The owner instruction
(2026-10-04) is to drop parsed, merge raw files by size, and upload the merge to
R2 after each batch.

Raw as one small JSON per product is also a poor delivery shape: a consumer
lists and reads thousands of tiny objects. The sibling `tiktok_shop_app`
publishes compacted day parts to the `tiktok-raw` bucket (its ADR-0006 /
ADR-0022), and this repository already carries `R2_BUCKET_RAW=tiktok-raw` in
`.env`.

## Decision

- Remove the parsed output: `parsed_path` and its write disappear from
  `storage.py`/`pipeline.py`; `ProductScraper.scrape` returns
  `{product_id, url, data}` after `validate_product_payload` checks the
  `product_info` component is present and not an error stub. The flattened
  field mapping in `parser.py` stays as a pure, unit-tested module, but nothing
  writes `data/parsed/` anymore.
- Add the merge level (`src/scraper/merge.py`, `data/merge/<week>/`):
  - `part-NNNNN.json` is one compact-JSON object: `metadata` (week, part
    number, record count, source file names, created/updated timestamps) plus
    `records` (the raw records verbatim);
  - a part is closed when it reaches `MERGE_MAX_SIZE_MB` (default 100) or
    `MERGE_MAX_FILES` (default 100) source files; the last part stays open and
    the next batch keeps filling it, so the sequence has no gaps and no
    undersized part is abandoned while the next batch could top it up;
  - `manifest.json` (local only) tracks each source file's size/mtime, part
    state and upload state; a raw file whose stats changed (a `--no-skip`
    rerun) is merged again as a new record, append-only history.
- Each `scrape` batch ends with merge + upload: every changed part goes to
  `s3://<R2_BUCKET_RAW>/product-detail/week=<week>/part-NNNNN.json`, the
  uploaded size is verified with `head_object`, and the upload state is
  persisted per part so a failure is retried by the next run and unchanged
  parts are not re-uploaded. `--no-upload` skips the upload; missing R2
  credentials only log a warning (the local merge still happens).
- `R2_BUCKET_RAW`, `MERGE_MAX_SIZE_MB` and `MERGE_MAX_FILES` join
  `Settings`/`.env.example`; `R2_BUCKET_SILVER` (ADR-009) keeps serving product
  configs.

## Alternatives Considered

### Keep parsed locally for debugging

- Pros: flattened fields without re-parsing.
- Cons: duplicates the same bytes and has no consumer in this repository; the
  lakehouse maps raw itself. Rejected by the owner.

### One merged file per week

- Pros: the simplest shape.
- Cons: batches can be days apart, and each batch would rewrite and re-upload
  the whole week. Rejected by the owner.

### A new part per batch (append-only keys)

- Pros: no manifest, no rewriting.
- Cons: parts stay undersized, and a rerun of the same batch uploads duplicates
  under a new key. Rejected in favor of continuing the open part.

### Repack the whole week on every batch

- Pros: stateless; deterministic part names.
- Cons: rewrites and re-uploads closed parts for no new bytes. Rejected.

### Upload the manifest next to the parts

- Pros: R2 alone would describe the merge.
- Cons: the manifest carries machine-local state (mtime, local paths); each
  part's `metadata` already names its sources and timestamps. Rejected.

## Consequences

- One deliverable shape per batch: `data/merge/<week>/part-NNNNN.json`; R2
  receives only the parts that changed.
- `data/parsed/` from earlier runs is no longer produced; deleting it is an
  owner data decision.
- A merged part is one JSON object with a `records` array, readable by DuckDB
  `read_json`; the `product-detail` key prefix marks the channel.
- The open part is re-uploaded as it grows; a consumer should read after the
  batch finishes.
- Losing the local `manifest.json` restarts part numbering while old parts stay
  on disk/R2 untracked; acceptable for local state, and the raw files remain
  the source of truth.
