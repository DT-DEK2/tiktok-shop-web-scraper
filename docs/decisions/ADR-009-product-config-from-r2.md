# ADR-009: Product configs are data on R2; the scraper mirrors them locally

## Status

Accepted

## Date

2026-10-03

## Context

`configs/product_ids.yaml` is a hand-edited input file: every new product list
meant editing and committing the repository. The app pipeline already treats
its task lists as data (ADR-015 there): a file published to
`tiktok-silver/configs/<task>/<name>.json` and downloaded onto the worker
before a run. The products for the web scraper are the product cards of the
silver search items (`tiktok_shop_search/items`, `section_type = '4'`), so a
hand-edited file also has to be kept in sync by hand.

## Decision

- A product task config lives at
  `s3://tiktok-silver/configs/product/<name>.yaml`: a non-empty ``products``
  list of ``(keyword, product_url)`` records rolled up from the silver search
  items where ``section_type = '4'`` (product-card sections), distinct and
  ordered by keyword, product_url. The scraper reads ``product_url`` and
  extracts the product id (``/pdp/<id>`` or ``/view/product/<id>``);
  ``keyword`` is provenance. YAML, not JSON: it matches the repository's
  existing config format (`configs/product_ids.yaml`) and stays readable.
- `main.py scrape --config-r2 <name>` downloads that object through the `R2_*`
  keys of `Settings` into the gitignored `configs/product/<name>.yaml` (atomic
  write) and feeds the ids into the existing pipeline. `--config-file` reads a
  local config without R2; `--ids-file` (YAML) and `--product-id` keep working,
  and all sources are unioned and deduplicated.
- `scripts/build_product_config.py` is the writer side: DuckDB with httpfs reads
  the silver search items over the R2 S3 endpoint, writes
  `configs/product/<name>.yaml`, uploads it to
  `tiktok-silver/configs/product/<name>.yaml` and verifies the object size.
- The default `configs/product_ids.yaml` is only read when neither
  `--config-file` nor `--config-r2` is given, so a run on a fetched config is
  not polluted by the sample id.
- `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`,
  `R2_BUCKET_SILVER` and `R2_REGION` join `Settings`/`.env.example`; `boto3` is
  a runtime dependency.

## Alternatives Considered

### Keep only the YAML input file

- Pros: no R2 dependency.
- Cons: the list drifts from silver; no scheduler can publish a fresh list.
  Rejected.

### Store the config as JSON

- Pros: the app pipeline's task configs are JSON arrays.
- Cons: JSON is a data-interchange format, not an editing format; the product
  list is a table of keyword/URL pairs and the repository already configures
  itself with YAML (`configs/product_ids.yaml`). Rejected by the owner.

### Fetch with a hand-rolled SigV4 client on httpx

- Pros: no boto3/botocore dependency.
- Cons: bespoke signing code for no gain; the ecosystem (app pipeline, Airflow
  scripts) already uses boto3. Rejected.

### Load the R2 object in memory without mirroring it

- Pros: no local file to manage.
- Cons: a run on a fetched config cannot be inspected or replayed offline; the
  mirror is the same "config lands on the machine" contract as the app
  pipeline. Rejected.

## Consequences

- Changing a product list is publishing a new object, not a commit.
- A run that uses `--config-r2` needs network and credentials once; the mirror
  makes reruns work offline (`--config-file`).
- `configs/product/` is gitignored: downloaded configs are data, not source.
