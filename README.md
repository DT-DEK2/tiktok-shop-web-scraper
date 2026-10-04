# tiktok-shop-web

TikTok Shop **web** scraper. It drives a real Chrome browser over the DevTools
Protocol (no webdriver) behind a local proxy middleware that handles
authenticated upstream proxies, extracts the product detail payload from
`shop.tiktok.com`, and is being extended to capture **all product comments /
reviews**.

## How it works

```
settings/.env -> CDPBrowser -> AsyncTransport (local proxy, adds upstream auth)
                    |
                    +-- Chrome --remote-debugging-port -> websocket CDP
                                 |
                                 +-- ProductScraper: XHR the page's own
                                     pdp_h5/page_data API from one shop tab
                                     (--navigate: legacy per-product SSR flow)
                                 +-- ReviewScraper: background XHR
                                     pdp_h5/get_product_reviews from the PDP,
                                     newest first, stop at the time watermark
                                 +-- NetworkCapture: record XHR/fetch for endpoint discovery
```

- `src/utils/browser/` - launch Chrome, CDP client, event listeners, DOM helpers.
- `src/utils/proxy/` - local HTTP/SOCKS5 proxy that forwards HTTP CONNECT / plain
  HTTP to an upstream proxy with `Proxy-Authorization` (or SOCKS5 user/pass).
- `src/scraper/` - `common/` (captcha, capture, storage, merge, pipeline,
  live session), `product/` (parser, PDP scraper, task configs), `review/`
  (background comment scraper).
- `configs/product_ids.yaml` - product ids to process (YAML fallback).
- `configs/product/` - product configs mirrored from R2 (`--config-r2`; gitignored).
- `notebooks/login.ipynb` - keeps a logged-in Chrome alive; CLI runs attach to
  it (ADR-011).

## Setup

```bash
uv sync
cp .env.example .env       # set PROXY_URL; set R2_* to use --config-r2
uv run pre-commit install
```

Requirements: `uv` and a real Chrome install (`google-chrome`, `chromium` or
`CHROME_PATH`). Python 3.12 comes from uv (`.python-version`).

## Usage

```bash
# Scrape products listed in configs/product_ids.yaml (skips already scraped)
uv run python main.py scrape --limit 5

# Or pass ids directly; --no-proxy ignores PROXY_URL
uv run python main.py scrape --product-id 1732501900036507273 --no-proxy

# Legacy per-product navigation (SSR DOM / __ssrDirect) instead of the API fetch
uv run python main.py scrape --limit 5 --navigate

# The product job never calls the review API; reviews are the explicit job:
uv run python main.py scrape --reviews-only --limit 5

# Cap the review pages per product for a quick test:
uv run python main.py scrape --reviews-only --limit 5 --reviews-max-pages 5

# Merge raw files locally but skip the R2 upload
uv run python main.py scrape --limit 5 --no-upload

# Fetch a product config from R2 (tiktok-silver/configs/product/<name>.json)
# into configs/product/<name>.json, then scrape it
uv run python main.py scrape --config-r2 web_v1 --limit 5

# Or scrape a local product config (JSON array) without R2
uv run python main.py scrape --config-file configs/product/web_v1.json

# Discover new endpoints: scroll the opened Chrome window while the command
# records XHR/fetch responses (the review endpoint is already verified, see
# docs/review-scraping.md)
uv run python main.py capture \
  --url "https://shop.tiktok.com/view/product/1732501900036507273?region=VN&local=en" \
  --seconds 120
```

`--product-id`, `--ids-file`, `--config-file` and `--config-r2` are unioned and
deduplicated. The default `configs/product_ids.yaml` is only read when neither
`--config-file` nor `--config-r2` is given, so a fetched config is not polluted
by the sample id it ships with.

### Product source

By default each product is fetched through the page's own API: the first scrape
of a browser session opens `https://shop.tiktok.com/?region=<region>&local=<locale>`
once, then every product is a same-origin `POST /api/shop/pdp_h5/page_data?seo_debugger=0`
asking for the `product_detail` component (~1 s per product, no product page is
rendered). The raw `data` field is that API response; `parser.py` reads
`data.components_map[].component_data.product_info`.

`--navigate` keeps the legacy flow (navigate to each PDP, read
`#__MODERN_ROUTER_DATA__`, fall back to `__ssrDirect=true`) and is also the only
mode that writes `data/html/`. The parser accepts both shapes, so old and
new raw files parse the same way.

Every product leaves one raw record with a `status` field (ADR-016): `ok` plus
the payload, `deleted` / `not_available_region` / `unavailable` when TikTok
answers with a component error stub (`23002002` = "get product detail not
exist" = the product is gone), or `failed` for exhausted transient errors. A
risk-control block writes no record and stops the batch, so a rerun completes
the set; a rerun skips every terminal record and retries only `failed` ones, and
the command exits non-zero only for a block. A `{"code": 10000}` envelope is the
verification gate: the scraper solves a visible captcha and retries once, and a
still-gated request counts as a block.

### Reviews/comments (separate job)

The review job is its own command (`scrape --reviews-only`, ADR-017): the
product scan above never calls the review API. It collects the comments through
the page's own `POST /api/shop/pdp_h5/get_product_reviews` (same-origin
background XHR from the product PDP tab, verified live - see
`docs/review-scraping.md`). The tab is navigated to the product once, a visible
captcha is solved, then pages are requested newest first (`sort_rule=2`,
`page_size=500`, all stars). The stored file keeps the newest `review_time` as a
watermark, so a rerun only fetches comments newer than the last run and stops at
the watermark.

```bash
uv run python main.py scrape --limit 5                       # product job only
uv run python main.py scrape --reviews-only --limit 5        # review job only
uv run python main.py scrape --reviews-only --limit 5 --reviews-max-pages 20
```

A refusal that is not the verification gate is retried with exponential backoff
and then stops the batch instead of burning the session; an unsolved captcha
stops the batch too.

### Verification gate (review job)

TikTok gates the review API much harder than the product API: a solved captcha
opens a window of a few requests (up to ~1500 reviews per window at
`page_size=500`; 1000 is accepted, 2000 answers empty), then
`code 10000`; the logged-in profile is hard-gated while anonymous profiles get
the puzzle. The review job therefore owns a dedicated profile
(`REVIEW_BROWSER_ID`, default 8) behind the proxy and never attaches. On the
gate `ReviewScraper._renew_gate`
(`docs/decisions/ADR-018-review-gate-rotation.md`):

- solve a visible captcha first (the cheap path);
- else clear the shop cookies/cache/storage and reload for a fresh challenge
  (measured: no logout wall, no profile churn);
- else restart the owned browser (same profile and IP) as a fallback;
- else rotate the exit IP through `PROXY_CHANGE_IP_URL` (reserved for a real
  ban/exception);
- `REVIEW_GATE_CYCLES` renewals per page before the batch stops.

```dotenv
PROXY_URL=103.186.66.193:8070:user:pass
PROXY_CHANGE_IP_URL=https://api.zingproxy.com/open/change-ip/<key>
REVIEW_BROWSER_ID=8
REVIEW_GATE_CYCLES=30
```

### Bulk jobs (product + review)

The two jobs share one frozen source but run as separate, resumable commands:

```bash
# Freeze the first 500 ids of the mirrored config (configs/product/ids_500.yaml)
uv run python scripts/ops/build_job_source.py --config web_v1 --count 500

# Job 1: product payloads only (retries a blocked pass after 15 minutes)
nohup bash scripts/ops/job_product.sh > logs/job_product/nohup.log 2>&1 &

# Job 2: comments only, 25-id chunks; skips chunks already fetched
nohup bash scripts/ops/job_review.sh > logs/job_review/nohup.log 2>&1 &
```

`job_review.sh` needs a clean session (ADR-011 notebook or `PROXY_URL`) and runs
after `job_product.sh` on the same Chrome profile. Both runners are
parameterised with `SRC`, `LOG`, `SLEEP_BLOCK` and `MAX_PASSES`/`MAX_ROUNDS`.

### Persistent login session (notebook)

A flagged session is redirected to the forced login wall
(`waf_force_login`), so the scraper needs a logged-in profile. Open
`notebooks/login.ipynb` in VS Code, pick the project `.venv` kernel
(`ipykernel` is part of the dev group) and run the cells: one headed Chrome
opens with the project profile and the proxy from `.env`, log in manually
(QR/phone/email), then verify a real PDP. Leave the kernel running.

```bash
# While the notebook kernel is alive these attach to its Chrome:
uv run python main.py scrape --limit 5
uv run python main.py capture --url "https://shop.tiktok.com/view/product/<id>?region=VN&local=en" --seconds 120

# Launch a fresh Chrome instead of attaching:
uv run python main.py scrape --limit 5 --no-attach
```

The notebook records the CDP port in `browser_data/live_browser.json`; a stale
file is ignored because the port is probed first. Proxy rotation
(`PROXY_ROTATE_EVERY`) has no effect while attached - the live browser keeps
the proxy it was started with. If the kernel dies, Chrome stays open without
its proxy transport: close the window and start the notebook again. Run the
notebook's shutdown cell when done.

### Product configs (ADR-009)

Product lists are data, not source: a non-empty ``products`` list published at
`s3://tiktok-silver/configs/product/<name>.yaml`, one record per
`(keyword, product_url)` pair from the product-card sections
(`section_type = '4'`) of the silver search items. The scraper reads
`product_url` and extracts the product id; `keyword` is provenance.

```yaml
products:
  - keyword: "sữa bột"
    product_url: "https://shop.tiktok.com/view/product/1732501900036507273"
  - keyword: "sữa cho bé"
    product_url: "https://shop.tiktok.com/vn/pdp/1734101703355892843"
```

Publish a fresh config from silver (DuckDB reads the Parquet over R2, then the
local mirror is uploaded and verified):

```bash
uv run python scripts/build_product_config.py --name web_v1 --dry-run
uv run python scripts/build_product_config.py --name web_v1
```

Then mirror it back and scrape:

```bash
uv run python main.py scrape --config-r2 web_v1 --limit 5
```

Publish a fresh config from silver (DuckDB reads the Parquet over R2, then the
local mirror is uploaded and verified):

```bash
uv run python scripts/build_product_config.py --name web_v1 --dry-run
uv run python scripts/build_product_config.py --name web_v1
```

Then mirror it back and scrape:

```bash
uv run python main.py scrape --config-r2 web_v1 --limit 5
```

Offline only (no R2 write), from the spark-transform-core silver mirror:

```bash
uv run --group dev python -c "import duckdb; duckdb.sql(\"\"\"
COPY (
  SELECT product_id,
         any_value(product_url) AS product_url,
         any_value(shop_id)     AS shop_id,
         any_value(title)       AS title,
         min(day)::VARCHAR      AS first_day,
         max(day)::VARCHAR      AS last_day
  FROM read_parquet('../spark-transform-core/data/silver/tiktok_shop_shop/shop_products/**/*.parquet',
                    hive_partitioning = true)
  WHERE product_id IS NOT NULL AND product_url IS NOT NULL
  GROUP BY product_id
  ORDER BY first_day DESC, product_id
) TO 'configs/product/web_v1.json' (FORMAT JSON, ARRAY true)
\"\"\")"
```

Output layout (weekly partition, Monday):

```
data/raw/product/<date>/<product_id>.json   # payload + status (ok/deleted/…)
data/raw/review/<date>/<product_id>.json    # all reviews, newest first + watermark
data/merge/product/<date>/part-00001.json   # raw merge: metadata + records, compact JSON
data/merge/review/<date>/part-00001.json    # review merge: one record per product
data/merge/product/<date>/manifest.json     # merge state (local, not uploaded)
data/html/product/<date>/<product_id>.html  # rendered page, --navigate mode only
data/capture/<stamp>/capture.json           # endpoint-discovery responses
```

### Merge and R2 upload

At the end of every `scrape` batch the new source files are folded into parts
under `data/merge/<task>/<week>/`. A part keeps collecting records until it
reaches `MERGE_MAX_SIZE_MB` (default 100 MB) or `MERGE_MAX_FILES` (default 100
source files); the last part stays open and the next batch keeps filling it, so
the sequence has no gaps. Each part is one compact-JSON object with `metadata`
(`week`, `part`, `records`, `source_files`, timestamps) and `records` (the
source records verbatim; a review record is one product's review bundle).

Every changed part is uploaded to
`s3://<R2_BUCKET_RAW>/product-detail/week=<week>/part-NNNNN.json` for the
product task and `s3://<R2_BUCKET_RAW>/product-review/week=<week>/part-NNNNN.json`
for the review task (bucket default `tiktok-raw`); the uploaded size is verified
with `head_object` and recorded in the manifest, so a failed upload is retried
by the next run. `--no-upload` skips the upload, and empty R2 credentials only
log a warning (the local merges still happen).

## Quality gate

```bash
uv run pytest tests/
uv run ruff check . && uv run ruff format --check .
uv run pyright
uv run python scripts/dev/env_check.py
```

## Status

- Product extraction defaults to the page's own `pdp_h5/page_data` API
  (same-origin XHR from one shop tab; verified 2026-10-04), so no product page
  is rendered per id; `--navigate` keeps the SSR DOM / `__ssrDirect=true` flow
  as a fallback. Each payload is validated against the product component before
  it is written as raw. The flattened field mapping in `parser.py` follows the
  dataexpress `jobs/tiktokweb` transform but is no longer written as a parsed
  layer.
- Reviews/comments: a separate job (`scrape --reviews-only`, ADR-017) collects
  the full review list through the page's own `pdp_h5/get_product_reviews` API
  (background XHR from the PDP, newest first, time-watermark reruns;
  `--reviews-max-pages` caps the pages). Both tasks merge into size-bounded
  parts and publish to R2 (`product-detail/`, `product-review/`) - see
  `docs/review-scraping.md` for the verified request/response and the flows.
- Captcha (`#captcha-verify-image`): the solver ported from tiktok-live
  (puzzle/rotate over CDP, ADR-010) answers it once per page
  (`CAPTCHA_MAX_ATTEMPTS`, 0 disables); if it cannot solve, the batch stops
  instead of retrying into TikTok risk control.
- After a solved captcha a flagged direct session is redirected to the forced
  login wall (`waf_force_login`); the run stops with `LoginRequiredError`
  instead of retrying - use a proxy or run `notebooks/login.ipynb` once to keep
  a logged-in profile warm (ADR-011).

## References

- `AGENTS.md` - working contract and hard-earned context.
- `docs/` - architecture decisions and benchmarks.
- `git@github.com:DT-DEK2/repo-template.git` - project template.
- `https://github.com/abcinsight/8_dataexpress_pipeline` (`tri_train`,
  `jobs/tiktokweb`) - the working scraper this flow is ported from.
- `git@github.com:DT-DEK2/titkok-research.git` - TikTok API reverse-engineering.
