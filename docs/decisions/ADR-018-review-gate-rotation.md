# ADR-018: Review gate renews through captcha windows and ZingProxy rotation

## Status

Accepted

## Date

2026-10-04

## Context

The web review API (`pdp_h5/get_product_reviews`) is gated far harder than the
product API. Live measurements on 2026-10-04:

- on the direct exit IP the envelope answers `code 100000` and no captcha is
  offered - a hard ban for the session;
- through a ZingProxy exit, the PDP shows the captcha, and after the solver
  (ADR-010) answers it the review API returns real data;
- one solve opens a window of about **five requests** (page_size 100 -> 500
  reviews); the sixth answer is `code 10000` (verification required);
- reopening the PDP on the same IP does not produce a second challenge, so the
  window cannot be renewed without changing the exit IP;
- calling `open/change-ip/<key>` rotates the exit IP (`103.99.3.115` ->
  `14.225.43.208` in the test) and the new IP gets its own challenge.

The owner's policy: keep a live, logged-in Chrome (notebook, ADR-011) behind
the proxy and rotate the IP only when the session is banned or an exception
occurs.

## Decision

- The review job runs against a **live Chrome started with the proxy**
  (`notebooks/login.ipynb`, `USE_PROXY=True`); CLI runs attach to it (ADR-011).
- `ReviewScraper` handles the gate in `_renew_gate`, called on `code 10000` or
  `code 100000`:
  1. solve a visible captcha (the cheap path, no rotation);
  2. when TikTok offers no challenge (banned), rotate the exit IP through
     `PROXY_CHANGE_IP_URL` (`src.utils.proxy.zingproxy.change_ip`, borrowing
     the live Chrome for the Cloudflare clearance), reopen the PDP and solve
     the new IP's challenge.
  The page is retried after a successful renewal; a failed renewal or
  `REVIEW_GATE_CYCLES` renewals for one page raise `ReviewsBlockedError`, which
  stops the batch so the job can rerun later.
- Refusals that are not the verification gate keep the exponential-backoff
  retry (`REVIEW_MAX_RETRIES`, `REVIEW_BACKOFF_SECONDS`).
- `PROXY_CHANGE_IP_URL` is a `Settings` field; empty disables rotation (the
  scraper then blocks instead of hammering).

## Alternatives Considered

### Rotate the IP for every window

- Pros: predictable windows.
- Cons: burns the ZingProxy rotation quota (a product with 8.6k reviews needs
  ~18 rotations); the owner asked to rotate only on a ban/exception. Rejected.

### Retry the same page with backoff only (the previous behavior)

- Pros: no rotation.
- Cons: measured to never recover on the same IP; the batch always blocks.
  Rejected.

### Use a third-party review API

- Pros: no gate handling.
- Cons: cost, external dependency, and the data is already reachable through
  the project's own browser. Rejected (same as ADR-014).

### Solve the captcha on a fresh browser profile per window

- Pros: maybe a fresh challenge without rotating.
- Cons: loses the logged-in session and is not verified; the challenge follows
  the exit IP, not the profile. Rejected.

## Consequences

- A big product needs roughly one rotation per 500 reviews; the ZingProxy key's
  daily rotation quota becomes the throughput limit.
- The live Chrome must stay reachable while the review job runs: the rotation
  call reads its cookies and can open a challenge tab for the clearance.
- The gate state is per exit IP, so an IP rotation also invalidates the
  verification window of an in-flight page; the scraper retries the page after
  the renewal.
- Offline tests cover the renewal paths with a fake browser and a mocked
  `change_ip`; live verification stays in `docs/review-scraping.md`.
