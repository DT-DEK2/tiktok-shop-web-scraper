# AGENTS.md - tiktok-shop-web

TikTok Shop **web** scraper (shop.tiktok.com). Goal: capture the site's own APIs and
scrape product data, including **all product comments/reviews**. Owner constraints:

- Drive a **real Chrome over CDP** ("no-driver"): launch Chrome with
  `--remote-debugging-port`, talk CDP over `webSocketDebuggerUrl`. Never add
  Selenium/Playwright/Puppeteer/webdriver; see docs/decisions/ADR-007.
- Chrome goes through the **local proxy middleware** (`src/utils/proxy/`) because
  `--proxy-server` cannot carry user:pass. The middleware adds the upstream auth.

## Layout and entry points

- `main.py` -> `scrape` and `capture` subcommands (the only CLI).
- `src/settings.py` -> pydantic-settings; **importing it configures loguru and writes
  `tiktok_shop_web.log`** (side effect inherited from the template).
- `src/utils/browser/` -> `browser.py` (Chrome launch + CDP), `session.py` (`CDPBrowser` =
  proxy + Chrome), `element.py`, `errors.py`.
- `src/utils/proxy/` -> `transport_async.py` (local proxy server), `protocol.py` (wire
  helpers), `url.py` (`parse_proxy_url`).
- `src/scraper/` -> `common/` (`captcha.py` puzzle/rotate solver, ADR-010;
  `capture.py` endpoint discovery; `live_session.py` attach hand-off;
  `merge.py` merge + R2 publish; `pipeline.py` batch runner; `storage.py`
  weekly layout), `product/` (`parser.py` pure unit-tested, `product.py` PDP
  flow, `product_config.py` task config loading), `review/` (`reviews.py`
  background comment scraper).
- `configs/product_ids.yaml` -> input ids (YAML fallback). `configs/product/` ->
  product configs mirrored from R2 at runtime (gitignored, ADR-009).
  `scripts/build_product_config.py` -> publishes a config from silver to R2.
  `scripts/ops/` -> bulk job runners (product/review) over a frozen shared
  source (`build_job_source.py`, `job_product.sh`, `job_review.sh`).
  `notebooks/login.ipynb` -> keeps a logged-in Chrome alive; CLI runs attach to
  it (ADR-011). `tests/` -> offline pytest suite.

## Commands

```bash
uv sync
uv run python main.py scrape --limit 5
uv run python main.py scrape --config-r2 web_v1 --limit 5
uv run python scripts/build_product_config.py --name web_v1 --dry-run
uv run python main.py capture --url "https://shop.tiktok.com/view/product/<id>?region=VN&local=en" --seconds 120
uv run pytest tests/
uv run ruff check . && uv run ruff format --check .
uv run pyright
uv run python scripts/dev/env_check.py
uv run pre-commit run --all-files
```

- `uv` is the only toolchain: `.venv` comes from `uv sync`, never `pip install`, and never
  the system `python3` (this box has 3.10; the project needs 3.12 from `.python-version`).
- Adding a dependency = edit `pyproject.toml` + `uv lock` + `uv sync` in the same change.
  `pyyaml` is a direct dependency because `src/utils/file_util.py` imports `yaml`.
- `scripts/dev/env_check.py` fails when a `Settings` field is missing from `.env.example`
  or when code calls `os.environ.get`/`os.getenv` for an undocumented key. Prefer
  `"KEY" in os.environ` (not scanned) or move the value into `Settings`.
- `notebooks/login.ipynb` runs from VS Code with the project `.venv` kernel
  (`ipykernel` is in the dev group); while its kernel is alive, `scrape`/`capture`
  attach to the live Chrome, `--no-attach` launches a fresh one (ADR-011).

## Architecture invariants

- One `CDPBrowser` = one Chrome profile (`browser_data/browser_<id>/`) + one
  `AsyncTransport`. Start order is proxy -> Chrome; `close()` terminates the Chrome
  process group. `proxy_rotate_every` restarts both for a fresh IP.
- `CDPBrowser(attach_port=...)` (ADR-011) drives a Chrome owned by another process
  (the login notebook): no launch, no proxy middleware, `close()` never kills it.
  `main.py` auto-attaches via `browser_data/live_browser.json`; rotation becomes a
  reconnect, so `proxy_rotate_every` is inert while attached.
- CDP listener handlers run on the **reader thread**. Never call `send_cdp` from a
  listener: queue the data and drain it from the caller thread (see
  `NetworkCapture.drain`). CDP response bodies expire, so drain immediately.
- `ChromeBrowser.navigate(..., wait_load=False)` is the norm for PDPs: the SSR payload is
  read by polling, not by waiting for the load event.
- `run_js` hands the expression to `Runtime.evaluate` as-is: JS constants must be
  invoked IIFEs (`(() => ...)()`). A bare `() => ...` evaluates to a function object,
  so the read silently returns `{}` (see `_READ_ROUTER_DATA_JS` and its regression
  test in `tests/test_product.py`).
- Writes go through `save_json_atomic` / `save_text_atomic` (temp + replace); tests must
  not write into `data/` - use `tmp_path`.

## TikTok Shop domain notes

- Product URL: `https://shop.tiktok.com/view/product/<product_id>?region=VN&local=en`.
- Product configs are data (ADR-009): `s3://tiktok-silver/configs/product/<name>.yaml`
  is a non-empty `products` list of `(keyword, product_url)` records from the silver
  search items where `section_type = '4'` (product-card sections); the scraper
  extracts the product id from `product_url`. `--config-r2 <name>` mirrors it to
  `configs/product/<name>.yaml`; `--config-file` reads a local config offline.
  R2 creds come from `R2_*` in `.env` (never committed).
- Default product source (verified 2026-10-04): same-origin `POST
  /api/shop/pdp_h5/page_data?seo_debugger=0` from a `shop.tiktok.com` tab; the
  shop home page (`https://shop.tiktok.com/?region=<r>&local=<l>`) is warmed up
  once per browser session, then one XHR per product. Body
  `{"page_config": "<json string>", "extra_info": "<json string>"}` asking for
  `component_type: product_detail`; response
  `data.components_map[].component_data.product_info` (flat SSR shape, same
  fields as below). No msToken/X-Bogus/X-Tts-Oec-Bsid needed; the page patches
  `window.fetch` (it hides the `Response`), so use XHR. Do not guess endpoints.
  A `{"code": 10000}` envelope is the verification gate: the scraper solves a
  visible captcha and retries once; a still-gated request raises
  `CaptchaDetectedError` = a block (no raw record, batch stops), never a
  retryable `failed` record.
- Every processed product writes one raw record with a `status` field per
  ADR-016: `ok` plus the payload, `deleted` / `not_available_region` /
  `unavailable` for TikTok component error stubs (`23002002` = "get product
  detail not exist" = the product is gone; the stub carries `error_code` and
  `error_message` and no `data`), or `failed` for exhausted transient errors
  (retried by the next run). A risk-control block writes no record and stops
  the batch, and `scrape` exits non-zero only for a block. Raw files without a
  `status` field are legacy and count as `ok`.
- Legacy source (`--navigate`): navigate to the product URL and read
  `#__MODERN_ROUTER_DATA__` JSON ->
  `loaderData["(region)/pdp/(product_name_slug$)/(product_id)/page"].page_config.components_map`
  -> component `product_info` -> `component_data` (dict). Validate the product id inside
  before accepting. The current SSR `component_data.product_info` is flat (`title`,
  `sold_count`, `images`, `skus` with `price.sale_price_decimal`, `seller`, `review`);
  the older dataexpress shape nested them under
  `product_model`/`review_model`/`seller_model`. `parser.py` accepts all shapes.
- Legacy fallback when the HTML has no SSR data: the response whose URL contains
  `__ssrDirect=true`; its `page_config` is top-level, not under `loaderData`.
- Comments/reviews: only `review_count` / `product_rating` are mapped by the parser
  today. The web all-comments endpoint is **verified** (2026-10-04): same-origin
  `POST /api/shop/pdp_h5/get_product_reviews` via XHR (the page patches
  `window.fetch`) with `{product_id, page_start, page_size, sort_rule,
  review_filter{filter_type, filter_value}}`; `sort_rule=2` is newest first,
  `page_size=500` works, the response carries `product_reviews`/`has_more`/
  `total_reviews`; a throttle surfaces as HTTP 200 `code: 100000`. The
  implementation plan, flows and risk handling live in `docs/review-scraping.md`.
  Do not guess endpoints. The Android sibling `DT-DEK2/tiktok_shop_app`
  (`docs/pdp_poc_report.md`, `core/capture/scope.py`) lists review/comment
  fragments, but they are app traffic: leads only.
- Review verification gate (ADR-018): a solved captcha opens a window of a few
  requests (`page_size=500` -> up to ~1500 reviews per window; 1000 is
  accepted, 2000 answers empty), then the API answers
  `code 10000`; reopening the PDP does not re-challenge, but restarting the
  browser does. The logged-in profile is hard-gated while anonymous profiles
  get the puzzle, so the review job owns a dedicated profile
  (`REVIEW_BROWSER_ID`, default 8) behind the proxy and never attaches.
  `ReviewScraper._renew_gate` solves a visible captcha, else clears the shop
  cookies/cache/storage and solves the fresh challenge (no logout wall, no
  profile churn), else restarts the owned browser, else rotates the exit IP
  through `PROXY_CHANGE_IP_URL` (reserved for a real ban/exception);
  `REVIEW_GATE_CYCLES` caps renewals per page. Run **one review crawl at a
  time**: two processes over overlapping ids race on the same review file
  (seen 2026-10-04), so stop the job before a manual test run.
- Review completion (ADR-020): `has_more=false` is trusted only when the stored
  count is close to `total_reviews`; a premature false (seen after a gate
  renewal) keeps walking pages and two consecutive empty pages end the crawl.
  A bundle with `complete=false` resumes from `next_page` (ADR-019).
- Captcha: `#captcha-verify-image`. `src/scraper/common/captcha.py` (ADR-010) solves the
  puzzle/rotate once per page over CDP (`CAPTCHA_MAX_ATTEMPTS`, 0 disables); if the
  solve fails, `CaptchaDetectedError` stops the batch on purpose - a burst deepens
  TikTok risk control. A solved captcha on a flagged direct session lands on the
  forced login wall (`waf_force_login`): `LoginRequiredError` stops the batch too -
  use a proxy or keep `notebooks/login.ipynb` (ADR-011) running.
- Silent blocking: HTTP 200 with an empty body means blocked; pace requests (see
  `request_delay_*`) and stop instead of tight retries.
- www.tiktok.com trade tokens (msToken, X-Bogus/X-Gnarly) may not apply to the shop host;
  verify with a capture before building a signer.
- Partition is the **Monday of the current week** (`week_partition()` in
  `src/scraper/common/storage.py`); layout is `data/raw/<task>/<week>/` and
  `data/merge/<task>/<week>/` with `<task>` = `product` / `review`
  (`data/html/product/<week>/` only in `--navigate` mode).
- After each `scrape` batch `merge.py` folds the new `raw/<task>/<week>/*.json`
  into `merge/<task>/<week>/part-NNNNN.json` (compact JSON: `metadata` +
  `records`), closing a part at `MERGE_MAX_SIZE_MB` or `MERGE_MAX_FILES`; the
  open part continues in the next batch. Changed product parts are uploaded to
  `s3://<R2_BUCKET_RAW>/product-detail/week=<week>/part-NNNNN.json` and review
  parts to `.../product-review/week=<week>/part-NNNNN.json`, sizes verified
  (`--no-upload` skips; missing creds only warn).

## References (canonical; local checkouts are this machine only)

- **repo-template** - origin of this layout/contract:
  `git@github.com:DT-DEK2/repo-template.git` (local `/home/dat/repository/abc_repo_template`).
- **Working scraper this flow was ported from** - `abcinsight/8_dataexpress_pipeline`
  branch `tri_train`, `jobs/tiktokweb` (private, SSH works). `scraper_tiktokweb_productId_v3.py`
  is the flow, `transform_tiktokweb_productId.py` the field mapping, `src/tiktokweb/`
  the proxy/captcha helpers. Re-clone into `/tmp/opencode/dataexpress` with:
  `git clone --depth 1 --branch tri_train --filter=blob:none --sparse git@github.com:abcinsight/8_dataexpress_pipeline.git /tmp/opencode/dataexpress`
- **CDP/proxy reference** - `/home/dat/repository/nestlie_scraper_pjt/src/utils/`
  (`cdp_browser.py`, `chrome/`, `proxy/`); simplified original on branch
  `feature/naver_main`, `src/utils/proxy_middleware.py`.
- **TikTok API reverse-engineering** - `git@github.com:DT-DEK2/titkok-research.git`
  (local `/home/dat/repository/titkok-research`, misspelled): `PROJECT_SUMMARY.md`,
  `tiktok-signer/`, and `tiktok-research/skills/reverse-engineer-web-api/workflow.md`.

## Conventions and git

- English only in code, comments, logs, docs and commits; no emoji, ASCII markers
  (`->`, `[OK]`, `[FAIL]`). Reference code is Vietnamese-commented; do not copy that.
- Never commit on `main`: branch (`feat/`, `fix/`, ...), conventional commits, PR.
  `origin` is set and `main` is the base branch; feature work is stacked as
  `feat/...` branches with PRs. Pre-commit only checks tracked files, so run it
  after the first commit.
- Log through `loguru`, config through `Settings`, `pathlib` over `os.path`,
  timezone-aware datetimes. `gitleaks` scans commits; `.env`, `data/`, `browser_data/`
  and proxy credentials stay out of git.
- A change that alters layout, commands or behavior updates `README.md` and `docs/` in the
  same commit; architecture decisions get an ADR (`docs/decisions/`).
- In-flight features keep a living doc under `docs/` with their flow diagrams
  (`docs/review-scraping.md` for reviews); update the flow in the same commit
  whenever behavior, layout or commands change.
- Keep the configuration surface minimal: add a `Settings` field, a CLI flag or
  a function parameter only when it is truly needed. Prefer a module constant
  (tests patch it) or a derived value over a new knob, and keep parameters
  simple: primitive types with sensible defaults, no option bags.
- Keep the CLI simple: `scrape` and `capture`, with boolean mode flags
  (`--reviews-only`, `--navigate`, `--no-attach`, ...) that map to a distinct
  job; add a subcommand only when the job is genuinely separate.
- Keep functions small and single-purpose, yet able to process every input
  source (ids file, local config, R2 config, product URL) without per-source
  parameters: take the source as one simple argument and derive the rest.
- Live recon helpers on this box: `google-chrome` 154, Node 24 (`tiktok-signer`), and the
  `chrome-devtools` MCP (anti-bot launch args in titkok-research `opencode.jsonc`).
