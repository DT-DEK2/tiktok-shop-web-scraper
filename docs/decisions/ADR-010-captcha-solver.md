# ADR-010: The captcha solver is ported from tiktok-live and runs over CDP

## Status

Accepted

## Date

2026-10-03

## Context

TikTok risk control answers the first direct PDP request with
`#captcha-verify-image` (the secsdk puzzle/rotate captcha); `CaptchaDetectedError`
used to stop the batch. The ecosystem already has a proven CDP solver
(`tiktok-live/src/utils/captcha_cdp.py`) for the 2026 TikTok web DOM: it detects
the puzzle/rotate variant, reads the challenge images (``blob:`` URLs are fetched
inside their own frame), computes the notch offset or the rotation with `tenon`
(OpenCV) and performs a human-like drag. The port had to fit this repository's
constraints: no webdriver/Playwright (ADR-007), a synchronous `CDPBrowser`,
English-only code.

## Decision

- `src/scraper/captcha.py` ports the tiktok-live solver to the synchronous
  `CDPBrowser`: mouse input through `Input.dispatchMouseEvent`
  (`mouse_move`/`mouse_press`/`mouse_release`) and per-frame evaluation through
  `run_js_frames` (`Page.getFrameTree` + `Page.createIsolatedWorld` +
  `Runtime.evaluate`), added to `ChromeBrowser`/`CDPBrowser`.
- Both variants are handled: PUZZLE (notch offset via `notch_identify`, scaled
  from the background's natural width to the track) and ROTATE (angle via
  `rotate_identify` with a feedback loop that re-reads the wheel angle after
  each step). Only a captcha that is really gone (re-checked after 1.5 s, same
  URL) counts as solved; the drag is a random, eased, jittered movement.
- `ProductScraper` gets one solve per page: when `#captcha-verify-image` is
  visible it calls `ensure_no_captcha` and then requires the element to
  disappear; a captcha that returns after a solve stops the batch as before.
  `CAPTCHA_MAX_ATTEMPTS` (default 3, 0 disables) bounds the attempts.
- `tenon` is a runtime dependency; `[tool.uv] override-dependencies` replaces
  its exact `opencv-python==4.5.5.64` pin (source-only, numpy-1 ABI) with a
  modern opencv build, because the solver only uses stable cv2 APIs.

## Alternatives Considered

### Keep stopping on captcha

- Pros: zero risk of a wrong answer (every wrong answer is a strike).
- Cons: with a direct connection every run dies on the first product; the owner
  asked for handling. Rejected.

### Use pytok's solver (slide/whirl)

- Pros: pure API answer (`/captcha/verify` with a synthetic trajectory).
- Cons: its drag path is Playwright, which this repository forbids (ADR-007);
  the web DOM it targets is older than the secsdk `cap-*` markup. Rejected.

### Android screenshot solver from tiktok_shop_app

- Pros: proven on oec-verify.
- Cons: expects 1080x2400 device screenshots and a device driver, not a desktop
  Chrome viewport. Rejected.

## Consequences

- A blocked page is answered once instead of ending the batch; if the answer is
  wrong, the run still stops (a burst deepens risk control).
- `opencv-python` and `tenon` join the image (tens of MB); the Docker image
  grows.
- The solver is DOM-dependent: if TikTok changes the `cap-*` markup, detection
  returns "no captcha" and `#captcha-verify-image` still stops the run.
