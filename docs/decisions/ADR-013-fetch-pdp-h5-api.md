# ADR-013: Fetch PDP data from the page's pdp_h5 API; navigation is the fallback

## Status

Accepted

## Date

2026-10-04

## Context

Until now every product required a full PDP navigation: Chrome rendered
`https://shop.tiktok.com/view/product/<id>`, the scraper polled
`#__MODERN_ROUTER_DATA__` and fell back to the response body of the request
whose URL contains `__ssrDirect=true`. One rendered product page per id is slow
and it is the riskiest step of the run: every visit can draw a captcha and
deepens TikTok risk control.

Live recon on 2026-10-04 (`main.py capture` plus CDP probes on this machine)
verified the page's own data endpoint:

- `POST /api/shop/pdp_h5/page_data?seo_debugger=0`, same-origin, cookies
  included, body `{"page_config": "<json string>", "extra_info": "<json string>"}`
  asking for the `product_detail` component;
- the response carries
  `data.components_map[].component_data.product_info` with the full flat
  product fields (title, sold_count, skus, seller, review, specifications);
- it answers from the shop home page, one request per product (~1 s),
  three products in a row were verified, and no msToken/X-Bogus/X-Tts-Oec-Bsid
  was needed;
- the page patches `window.fetch` (the wrapper parses JSON itself and hides the
  `Response`), so the call must use `XMLHttpRequest`.

## Decision

- `ProductScraper`'s default source is **fetch**: the first scrape of a browser
  session opens `https://shop.tiktok.com/?region=<region>&local=<locale>` once
  (the shop home page, not a product), then every product is an XHR to the
  `pdp_h5/page_data` API. No product page is opened.
- `--navigate` keeps the legacy per-product navigation flow as an escape hatch
  (endpoint regression, rescue runs). In that mode the page HTML is still
  written to `data/html/<week>/`; the fetch mode writes no HTML.
- `parser.py` accepts the API shape: `PRODUCT_COMPONENT_TYPES` covers
  `product_info` (DOM/`__ssrDirect`) and `product_detail` (API), and
  `find_product_component` searches `data.components_map` as well as
  `page_config.components_map`. Existing raw files stay readable.
- The raw `data` field now holds the `pdp_h5/page_data` response (`code`,
  `message`, `data.components_map`); the merge/R2 layer is unchanged.
- Risk-control policy is unchanged: a visible `#captcha-verify-image` is solved
  once per page (ADR-010), a reappearing captcha or a failed solve stops the
  batch (`CaptchaDetectedError`), and the forced login wall stops it
  (`LoginRequiredError`).
- The verified endpoint is documented in `AGENTS.md`; do not guess alternatives
  without a fresh capture.

## Alternatives Considered

### Call `fetch()` in the page context

- Pros: the user-facing name and a modern API.
- Cons: TikTok wraps `window.fetch` and returns a parsed/hidden object, so
  `Response.text()` is unavailable; a probe failed with
  `Cannot read properties of undefined (reading 'text')`. Rejected; XHR is not
  wrapped and works.

### Request the API from Python (httpx/curl-cffi)

- Pros: no page context at all.
- Cons: loses the browser TLS fingerprint, cookies and origin; the whole
  no-driver CDP setup (ADR-007) exists to avoid exactly that. Rejected.

### Append `__ssrDirect=true` to the product URL

- Pros: the existing fallback shape.
- Cons: the current page load does not issue that request; the API is the
  verified route. Rejected.

### Navigate once to the first product, then fetch the rest

- Pros: one product visit.
- Cons: the shop home page answers the API just as well, so even that visit is
  unnecessary. Rejected.

### Remove the navigate flow entirely

- Pros: less code.
- Cons: if the API starts requiring a token or changes shape, there is no
  fallback left; `--navigate` is cheap to keep. Rejected.

## Consequences

- A batch drops from a full page render per product (~4-6 s and a captcha risk
  each) to ~1 s per XHR plus one home-page load per browser session.
- The API may change or start requiring a token; `--navigate` is the documented
  fallback and a fresh capture is the way to re-verify.
- Raw payloads have a new shape; consumers read
  `data.data.components_map[].component_data.product_info`. The parser handles
  both shapes, so mixed old/new raw data parses.
- `data/html/<week>/` only receives files from `--navigate` runs.
