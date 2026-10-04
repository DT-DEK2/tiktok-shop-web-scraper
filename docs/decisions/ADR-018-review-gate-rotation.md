# ADR-018: Review gate renews through captcha windows and a dedicated profile

## Status

Accepted

## Date

2026-10-04

## Context

The web review API (`pdp_h5/get_product_reviews`) is gated far harder than the
product API. Live measurements on 2026-10-04:

- a solved captcha opens a window of a few requests (page_size 500 -> up to
  ~1500 reviews per window; 1000 is accepted, 2000 answers empty); the next
  answer is `code 10000` (verification required);
- reopening the PDP in the same browser session does **not** produce a second
  challenge, so the window cannot be renewed by navigation alone;
- **restarting the browser** (same profile, same exit IP) also produces a
  fresh captcha and a new window - measured over two rounds on an anonymous
  profile (4 and 5 successful calls per solve) - and is kept as a fallback;
- **clearing the shop cookies/cache/storage** (no restart) produces the fresh
  challenge too: measured 2026-10-04 on a fresh profile, 7 calls OK, then
  `code 10000`; clear + reload -> new captcha -> solve -> data flows, with no
  logout wall. This is now the primary renewal because it churns nothing;
- the **logged-in profile is hard-gated**: on `browser_0` no captcha is offered
  at all (only `code 10000`/`100000`), while anonymous profiles (`browser_9`,
  `browser_7`) get the puzzle; reviews do not need a login;
- rotating the exit IP through ZingProxy's `open/change-ip/<key>` also yields a
  new challenge (`103.99.3.115` -> `14.225.43.208` in the test), but it burns
  the rotation quota.

The owner's policy: keep a live browser behind the proxy, and rotate the exit
IP only when the session is banned or an exception occurs.

## Decision

- The review job owns a **dedicated Chrome profile** (`REVIEW_BROWSER_ID`,
  default 8) behind the proxy and never attaches to the live login browser:
  reviews need no login, and the logged-in profile is hard-gated. The product
  job keeps the live/notebook profile (ADR-011).
- `ReviewScraper` handles the gate in `_renew_gate`, called on `code 10000` or
  `code 100000`, in this order:
  1. solve a visible captcha (cheap path);
  2. **clear the shop cookies/cache/storage** (`Network.clearBrowserCookies`,
     `Network.clearBrowserCache`, `Storage.clearDataForOrigin`), reload the PDP
     and solve the fresh challenge - measured to work without a logout wall and
     without touching the profile;
  3. **restart the owned browser** (same profile and IP) as a fallback when the
     clear yields no challenge, keeping profile churn minimal;
  4. when no challenge is offered at all (banned/exception), rotate the exit IP
     through `PROXY_CHANGE_IP_URL` (`src.utils.proxy.zingproxy.change_ip`,
     borrowing the browser's CDP port for the Cloudflare clearance), reopen the
     PDP and solve the new challenge.
  The page is retried after a successful renewal; a failed renewal or
  `REVIEW_GATE_CYCLES` renewals for one page raise `ReviewsBlockedError`, which
  stops the batch so the job can rerun later. The periodic
  `PROXY_ROTATE_EVERY` restart is disabled for the review job (it would only
  add profile churn).
- Refusals that are not the verification gate keep the exponential-backoff
  retry (module constants in `reviews.py`).
- `PROXY_CHANGE_IP_URL` is a `Settings` field; empty disables rotation (the
  scraper then blocks after the restart attempt instead of hammering).

## Alternatives Considered

### Rotate the IP for every window

- Pros: predictable windows.
- Cons: burns the rotation quota (a product with 8.6k reviews needs ~18
  rotations) although a browser restart renews for free; the owner asked to
  rotate only on a ban/exception. Rejected.

### Keep attaching to the logged-in notebook browser

- Pros: one live browser for everything (ADR-011).
- Cons: measured to be hard-gated with no captcha, and an attached browser
  cannot be restarted by the job, so the cheap renewal is unavailable.
  Rejected.

### Retry the same page with backoff only (the previous behavior)

- Pros: no restarts.
- Cons: measured to never recover in the same session; the batch always blocks.
  Rejected.

### Use a third-party review API

- Pros: no gate handling.
- Cons: cost, external dependency, and the data is already reachable through
  the project's own browser. Rejected (same as ADR-014).

## Consequences

- Renewal costs about five to ten seconds (storage clear + PDP load + captcha)
  per ~500 reviews; browser restarts happen only when the clear yields no
  challenge, and IP rotations are reserved for a real ban and stay within the
  provider quota.
- The review job owns its profile, so it can restart freely without touching
  the login session; the product job and the notebook keep working as before.
- A browser restart resets the page target; the scraper reopens the PDP and
  retries the page it was gated on.
- Offline tests cover the renewal paths with a fake browser (restart counter)
  and a mocked `change_ip`; live verification stays in
  `docs/review-scraping.md`.
