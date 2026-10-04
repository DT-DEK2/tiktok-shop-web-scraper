# ADR-007: Real Chrome over CDP, authenticated upstream proxy via a local middleware

## Status

Accepted

## Date

2026-10-03

## Context

TikTok Shop web (shop.tiktok.com) is protected by risk control (captcha, silent
empty responses). The working reference scraper
(`abcinsight/8_dataexpress_pipeline`, `jobs/tiktokweb`) uses Playwright with a
bundled Chrome and a plain proxy URL; that stack leaks automation signals
(`navigator.webdriver`, bundled build, automation flags) and cannot authenticate
to an upstream proxy that requires user/pass. The owner requires:

- a **real Chrome** driven through the DevTools Protocol ("no-driver"), so the
  browser presents the fingerprint of a normal install;
- a **local proxy middleware** because `--proxy-server` cannot carry
  `user:pass` credentials; the middleware adds `Proxy-Authorization` (HTTP) or
  performs SOCKS5 user/pass auth.

## Decision

- `src/utils/browser/browser.py` launches the installed Chrome binary with
  `--remote-debugging-port`, a persistent `--user-data-dir` and
  `--disable-blink-features=AutomationControlled`, then speaks CDP over the
  websocket endpoint from `http://127.0.0.1:<port>/json`. No Selenium,
  Playwright, Puppeteer or webdriver is used anywhere.
- `src/utils/proxy/` runs a local forward proxy (`AsyncTransport`) on
  `127.0.0.1`; Chrome is started with `--proxy-server=127.0.0.1:<port>` and the
  middleware forwards HTTP CONNECT, plain HTTP and no-auth SOCKS5 to the
  upstream, adding credentials only there. With no upstream configured it
  dials targets directly.
- One `CDPBrowser` (`src/utils/browser/session.py`) owns one Chrome profile and
  one proxy instance and is the only public browser surface the scraper sees.
- A CDP reader thread dispatches events; callers subscribe with
  `add_listener`, and listener handlers must queue work instead of issuing
  commands (see `src/scraper/capture.py`).

## Alternatives Considered

### Playwright with a bundled Chromium (the reference job)

- Pros: batteries included, one API for context/proxy.
- Cons: automation fingerprint (`navigator.webdriver`, bundle flags), proxy
  credentials only through Playwright's own proxy support, and no control over
  a persistent real profile. Rejected by the owner.

### undetected-chromedriver / Selenium patching

- Pros: familiar API.
- Cons: still a webdriver connection that risk control recognises, and it
  fights the browser instead of driving it. Rejected.

### Chrome with credentials embedded in `--proxy-server`

- Pros: no extra process.
- Cons: Chrome ignores user:pass in the proxy URL and has no flag for proxy
  credentials. Rejected as unworkable.

## Consequences

- Chrome must be installed on the host (`CHROME_PATH` overrides detection);
  containers need a Chrome binary and an X server or `HEADLESS=true`.
- Profiles persist under `browser_data/` (gitignored), so logged-in sessions
  survive restarts; `PROXY_ROTATE_EVERY` restarts Chrome + proxy between
  products for a fresh IP.
- Listener handlers run on the CDP reader thread: calling `send_cdp` from a
  handler deadlocks the session. Network bodies must be fetched from the
  caller thread (drain loop) because CDP response bodies expire.
- The proxy middleware is process-local: no external dependency, testable
  offline against a local `http.server` (tests/test_transport_async.py).
