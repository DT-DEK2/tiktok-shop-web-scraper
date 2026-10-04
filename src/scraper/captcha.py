"""Solve the TikTok web captcha (notch puzzle / rotate) through our CDP browser.

Ported from ``tiktok-live/src/utils/captcha_cdp.py`` (same ecosystem) and adapted
to the synchronous ``CDPBrowser``: mouse input goes through
``Input.dispatchMouseEvent`` (``mouse_move``/``mouse_press``/``mouse_release``)
and per-frame JS through ``run_js_frames`` (a captcha inside an iframe keeps its
``blob:`` URLs valid only in its own frame).

TikTok web DOM (2026): the holder is
``div.cap-flex.cap-flex-col.cap-justify-center.cap-items-center`` with the last
two ``img`` elements being the piece and the background; both images carrying
``clip-path: circle(50%)`` means ROTATE, a single ``cap-absolute`` piece means
PUZZLE. The slider handle is ``div.cap-flex.cap-absolute`` inside its track.
Offsets/angles come from ``tenon`` (OpenCV), see ADR-010.
"""

from __future__ import annotations

import json
import math
import random
import time

from typing import Any, Protocol

from loguru import logger
from tenon import notch_identify, rotate_identify

from src.utils.browser.errors import ChromeError


class CaptchaBrowser(Protocol):
    """The browser surface the solver needs (``CDPBrowser`` or a test fake)."""

    def run_js(self, expression: str, *args: Any, timeout: float = 30.0) -> Any: ...

    def run_js_frames(
        self, expression: str, *, timeout: float = 15.0
    ) -> list[dict[str, Any]]: ...

    def mouse_move(self, x: float, y: float, *, buttons: int = 0) -> None: ...

    def mouse_press(self, x: float, y: float) -> None: ...

    def mouse_release(self, x: float, y: float) -> None: ...


PUZZLE_HOLDER = 'div[class*="cap-justify-center"][class*="cap-items-center"]'
SLIDER_HANDLE = 'div[class*="cap-flex"][class*="cap-absolute"]'

# Legacy secsdk DOM used by shop.tiktok.com: `#captcha_container` with
# `captcha_verify_*` classes (the newer `cap-*` markup is the tiktok.com one).
LEGACY_BACKGROUND = "#captcha-verify-image"
LEGACY_PIECE = ".captcha_verify_img_slide"
LEGACY_BAR = ".captcha_verify_slide--slidebar"
# The visible arrow first: the `#secsdk-captcha-drag-wrapper` parent is a 0x0
# react-draggable and `querySelector` returns it first in document order.
LEGACY_HANDLE = ".secsdk-captcha-drag-icon"
LEGACY_HANDLE_FALLBACK = ".secsdk-captcha-drag-sliding"

# Captcha geometry fallbacks, used when the DOM does not expose a natural size.
FALLBACK_BG_W = 552
FALLBACK_TRACK_W = 287
# The handle is nudged this far after the press to prove the input reached it;
# the drag origin is the press point, so the caller subtracts it from the final
# mouse position (position = mouse_x - press_x on both DOM variants).
PRESS_PROBE_PX = 8

DETECT_JS = f"""
(() => {{
  const holder = [...document.querySelectorAll({json.dumps(PUZZLE_HOLDER)})]
    .find(d => {{
      const r = d.getBoundingClientRect();
      return r.width > 100 && r.height > 50 && d.querySelectorAll('img').length >= 2;
    }});
  const slider = document.querySelector({json.dumps(SLIDER_HANDLE)});
  const out = {{ puzzle: false, rotate: false, imgCount: 0, imgs: [], sliderRect: null, trackRect: null }};
  if (!holder || !slider) return out;
  const imgs = [...holder.querySelectorAll('img')].slice(-2);
  out.imgCount = imgs.length;
  out.imgs = imgs.map(img => {{
    const r = img.getBoundingClientRect();
    const style = String(img.getAttribute('style') || '') + ' ' + String(img.className || '');
    return {{
      src: img.src,
      w: r.width,
      h: r.height,
      naturalW: img.naturalWidth,
      naturalH: img.naturalHeight,
      absolute: style.includes('cap-absolute'),
      circle: style.includes('circle'),
    }};
  }});
  const sr = slider.getBoundingClientRect();
  out.sliderRect = {{ x: sr.x, y: sr.y, w: sr.width, h: sr.height }};
  const track = slider.parentElement ? slider.parentElement.getBoundingClientRect() : null;
  if (track && track.width > sr.width) {{
    out.trackRect = {{ x: track.x, y: track.y, w: track.width, h: track.height }};
  }}
  const last = out.imgs[out.imgs.length - 1];
  // Both images clipped to a circle -> ROTATE captcha; a single absolute piece -> PUZZLE.
  if (out.imgs.length >= 2 && last.circle && out.imgs[0].circle) {{
    out.rotate = true;
  }} else if (out.imgs.length >= 2 && last.absolute) {{
    out.puzzle = true;
  }}
  return out;
}})()
"""

# A captcha inside an iframe: the main frame gives the iframe viewport offset.
MAIN_FRAME_IFRAMES_JS = """
(() => {
  const out = [];
  for (const f of document.querySelectorAll('iframe')) {
    const r = f.getBoundingClientRect();
    out.push({ src: f.src.slice(0, 300), x: r.x, y: r.y, w: r.width, h: r.height });
  }
  return out;
})()
"""

# Legacy shop.tiktok.com captcha: `#captcha_container` holds the background
# (`#captcha-verify-image`), the piece (`.captcha_verify_img_slide`), the track
# (`.captcha_verify_slide--slidebar`) and the drag handle
# (`.secsdk-captcha-drag-icon`). Images are https CDN URLs (CORS `*`), so the
# generic `_img_base64` fetch works on them too.
DETECT_LEGACY_JS = f"""
(() => {{
  const background = document.querySelector({json.dumps(LEGACY_BACKGROUND)});
  const piece = document.querySelector({json.dumps(LEGACY_PIECE)});
  const bar = document.querySelector({json.dumps(LEGACY_BAR)});
  const handle = document.querySelector({json.dumps(LEGACY_HANDLE)})
    || document.querySelector({json.dumps(LEGACY_HANDLE_FALLBACK)});
  const out = {{ puzzle: false, rotate: false, legacy: true, imgCount: 0, imgs: [], sliderRect: null, trackRect: null }};
  if (!background || !piece || !bar || !handle) return out;
  out.puzzle = true;
  out.imgCount = 2;
  const info = (img) => {{
    const r = img.getBoundingClientRect();
    return {{ src: img.src, w: r.width, h: r.height, naturalW: img.naturalWidth, naturalH: img.naturalHeight }};
  }};
  out.imgs = [info(background), info(piece)];
  const hr = handle.getBoundingClientRect();
  out.sliderRect = {{ x: hr.x, y: hr.y, w: hr.width, h: hr.height }};
  const br = bar.getBoundingClientRect();
  if (br.width > hr.width) {{
    out.trackRect = {{ x: br.x, y: br.y, w: br.width, h: br.height }};
  }}
  return out;
}})()
"""

# Read a blob: image -> dataURL -> base64 (only the base64 payload is returned).
GET_IMG_B64_JS = """
(async () => {
  const url = __SRC__;
  try {
    const resp = await fetch(url);
    const blob = await resp.blob();
    const reader = new FileReader();
    return await new Promise((resolve) => {
      reader.onloadend = () => resolve(String(reader.result).split(',')[1] || null);
      reader.readAsDataURL(blob);
    });
  } catch (e) {
    return 'ERROR: ' + e.message;
  }
})()
"""

# Current rotation of the wheel: the piece's inline transform first, then the
# computed transform.
GET_ROTATE_JS = f"""
(() => {{
  const holder = [...document.querySelectorAll({json.dumps(PUZZLE_HOLDER)})]
    .find(d => d.querySelectorAll('img').length >= 2);
  if (!holder) return null;
  const img = [...holder.querySelectorAll('img')].pop();
  const st = String(img.getAttribute('style') || '');
  const m = st.match(/rotate\\(([-\\d.]+)deg\\)/);
  if (m) return (parseFloat(m[1]) + 360) % 360;
  const cs = getComputedStyle(img).transform;
  if (cs && cs !== 'none') {{
    const mm = cs.match(/matrix\\(([^)]+)\\)/);
    if (mm) {{
      const p = mm[1].split(',').map(parseFloat);
      const angle = Math.round(Math.atan2(p[1], p[0]) * 180 / Math.PI);
      return (angle + 360) % 360;
    }}
  }}
  return 0;
}})()
"""


def _pick_frame_value(frames: list[dict[str, Any]], frame_id: str) -> Any:
    for frame in frames:
        if frame.get("frameId") == frame_id:
            return frame.get("value")
    return None


def _run_js_safe(browser: CaptchaBrowser, expression: str, *, timeout: float) -> Any:
    """Run one probe; return ``None`` instead of raising on a CDP error."""
    try:
        return browser.run_js(expression, timeout=timeout)
    except ChromeError as error:
        logger.debug(f"[captcha] JS probe failed: {error}")
        return None


def detect_captcha(browser: CaptchaBrowser) -> dict[str, Any]:
    """Detect the captcha: main frame first (fast), then every frame.

    Both TikTok web DOMs are probed: the newer ``cap-*`` markup (tiktok.com)
    and the legacy ``captcha_verify_*`` markup used by shop.tiktok.com.
    """
    value = _run_js_safe(browser, DETECT_JS, timeout=10.0)
    if isinstance(value, dict) and (value.get("puzzle") or value.get("rotate")):
        value["frameId"] = "main"
        value["isMainFrame"] = True
        return value
    legacy = _run_js_safe(browser, DETECT_LEGACY_JS, timeout=10.0)
    if isinstance(legacy, dict) and (legacy.get("puzzle") or legacy.get("rotate")):
        legacy["frameId"] = "main"
        legacy["isMainFrame"] = True
        return legacy
    frames = browser.run_js_frames(DETECT_JS, timeout=10.0)
    if not frames:
        return {}
    main_frame_id = frames[0].get("frameId")
    for frame in frames:
        data = frame.get("value")
        if isinstance(data, dict) and (data.get("puzzle") or data.get("rotate")):
            return {
                **data,
                "frameId": frame.get("frameId"),
                "frameUrl": frame.get("url", ""),
                "isMainFrame": frame.get("frameId") == main_frame_id,
            }
    return {}


def _iframe_offset(browser: CaptchaBrowser, det: dict[str, Any]) -> tuple[float, float]:
    """Viewport offset (x, y) of the frame that holds the captcha."""
    if det.get("isMainFrame"):
        return 0.0, 0.0
    try:
        iframes = browser.run_js(MAIN_FRAME_IFRAMES_JS, timeout=10.0) or []
    except ChromeError:
        return 0.0, 0.0
    frame_url = str(det.get("frameUrl", ""))
    for frame in iframes:
        src = str(frame.get("src", ""))
        if frame_url and (
            frame_url.startswith(src) or src.startswith(frame_url) or src in frame_url
        ):
            return float(frame.get("x", 0)), float(frame.get("y", 0))
    return 0.0, 0.0


def _img_base64(browser: CaptchaBrowser, det: dict[str, Any], src: str) -> str | None:
    """Base64 of a captcha image: data URLs decode directly, blob: URLs are
    fetched in the frame that owns them; padding is restored for strict decoders.
    """
    if src.startswith("data:"):
        b64 = src.split(",", 1)[1] if "," in src else None
    else:
        frames = browser.run_js_frames(
            GET_IMG_B64_JS.replace("__SRC__", json.dumps(src)), timeout=15.0
        )
        value = _pick_frame_value(frames, str(det.get("frameId")))
        b64 = value if isinstance(value, str) else None
    if b64 is None:
        return None
    if "ERROR" in b64[:8]:
        return b64
    return b64 + "=" * (-len(b64) % 4)


def _wait_captcha_stable(
    browser: CaptchaBrowser, max_wait: float = 4.0
) -> dict[str, Any]:
    """Wait for the captcha overlay to settle before measuring it: re-detect
    until the slider rectangle is identical across two reads."""
    previous: tuple[float, float, float] | None = None
    deadline = time.monotonic() + max_wait
    det: dict[str, Any] = {}
    while time.monotonic() < deadline:
        det = detect_captcha(browser)
        slider = det.get("sliderRect")
        if not slider:
            return det
        key = (round(slider["x"], 1), round(slider["y"], 1), round(slider["w"], 1))
        if previous is not None and key == previous:
            return det
        previous = key
        time.sleep(0.5)
    return det


def _page_url(browser: CaptchaBrowser) -> str | None:
    try:
        value = browser.run_js("location.href", timeout=5.0)
        return str(value) if value is not None else None
    except ChromeError:
        return None


def _human_move(
    browser: CaptchaBrowser, x0: float, y0: float, x1: float, y1: float
) -> None:
    """Move the mouse like a human: 4-10 px steps, ease in-out speed, a sine
    y-drift plus jitter and a random 20-60 ms pause per step."""
    distance = abs(x1 - x0)
    if distance < 1:
        return
    direction = 1 if x1 >= x0 else -1
    steps = max(5, int(distance / random.uniform(4, 8)))
    previous_x, previous_y = x0, y0
    for index in range(1, steps + 1):
        t = index / steps
        eased = t * t * (3 - 2 * t)  # ease in-out
        next_x = x0 + direction * distance * eased
        next_y = y0 + math.sin(t * math.pi) * 1.2 + random.uniform(-0.8, 0.8)
        if abs(next_x - previous_x) < 0.5 and abs(next_y - previous_y) < 0.5:
            continue
        browser.mouse_move(next_x, next_y, buttons=1)
        previous_x, previous_y = next_x, next_y
        time.sleep(random.uniform(0.02, 0.06))


def _press_handle(
    browser: CaptchaBrowser, det: dict[str, Any], probe_px: int = PRESS_PROBE_PX
) -> tuple[bool, dict[str, Any], float, float]:
    """Press the handle and nudge it a little (a human pauses before dragging).

    Returns ``(ok, fresh_det, x, y)``; a handle that does not move is released
    and reported as ``ok=False`` so the caller can retry.
    """
    slider = det.get("sliderRect")
    if not slider:
        return False, det, 0.0, 0.0
    offset_x, offset_y = _iframe_offset(browser, det)
    start_x = offset_x + slider["x"] + slider["w"] / 2
    start_y = offset_y + slider["y"] + slider["h"] / 2
    try:
        browser.mouse_press(start_x, start_y)
        time.sleep(random.uniform(0.15, 0.35))
        _human_move(browser, start_x, start_y, start_x + probe_px, start_y)
        time.sleep(0.2)
        fresh = detect_captcha(browser)
        moved = fresh.get("sliderRect")
        if moved and abs(moved["x"] - slider["x"]) >= 3:
            return True, fresh, start_x + probe_px, start_y
        browser.mouse_release(start_x + probe_px, start_y)
        time.sleep(0.4)
    except ChromeError as error:
        logger.debug(f"[captcha] press handle failed: {error}")
    return False, det, 0.0, 0.0


def solve_puzzle(browser: CaptchaBrowser, max_attempts: int = 3) -> dict[str, Any]:
    """Solve the PUZZLE captcha: notch offset, then one human-like drag.

    Only a captcha that is really gone (re-checked, same URL) counts as solved.
    """
    report: dict[str, Any] = {"attempts": 0, "solved": False}
    url_before = _page_url(browser)
    for attempt in range(1, max_attempts + 1):
        report["attempts"] = attempt
        det = _wait_captcha_stable(browser)
        if not det.get("puzzle"):
            confirmed, _ = _confirm_gone(browser, url_before)
            if confirmed:
                report["solved"] = True
                report["reason"] = "captcha gone (confirmed twice, URL unchanged)"
                return report
            if _page_url(browser) != url_before:
                report["reason"] = "captcha gone but the page navigated"
                return report
            report["reason"] = f"attempt {attempt}: captcha reappeared"
            continue

        imgs = det.get("imgs") or []
        if len(imgs) < 2:
            report["reason"] = f"missing captcha images: {len(imgs)}"
            return report
        piece = _img_base64(browser, det, imgs[-1]["src"])
        background = _img_base64(browser, det, imgs[-2]["src"])
        if (
            not piece
            or not background
            or piece.startswith("ERROR")
            or background.startswith("ERROR")
        ):
            report["reason"] = (
                f"cannot read captcha images: piece={str(piece)[:30]} "
                f"background={str(background)[:30]}"
            )
            return report

        offset = notch_identify(piece, background, image_type=0)
        background_natural_w = imgs[-2].get("naturalW")
        track_w = (det.get("trackRect") or {}).get("w") or FALLBACK_TRACK_W
        if background_natural_w and background_natural_w > 0:
            distance = int(offset * track_w / background_natural_w)
        else:
            background_display_w = imgs[-2].get("w") or FALLBACK_BG_W
            distance = int(offset * track_w / background_display_w)

        ok, det, current_x, current_y = _press_handle(
            browser, det, probe_px=PRESS_PROBE_PX
        )
        if not ok:
            report["reason"] = f"attempt {attempt}: could not press the handle"
            continue
        # The drag origin is the press point: the widget maps
        # ``position = mouse_x - press_x``, so the probe nudge must not count.
        press_x = current_x - PRESS_PROBE_PX
        overshoot = int(distance * random.uniform(0.04, 0.08))
        _human_move(
            browser, current_x, current_y, press_x + distance + overshoot, current_y
        )
        time.sleep(random.uniform(0.1, 0.25))
        _human_move(
            browser,
            press_x + distance + overshoot,
            current_y,
            press_x + distance,
            current_y,
        )
        time.sleep(random.uniform(0.1, 0.3))
        browser.mouse_release(press_x + distance, current_y)
        time.sleep(2.5)

        if _verify_solved(browser, url_before):
            report["solved"] = True
            report["reason"] = (
                f"puzzle solved (attempt {attempt}, offset={offset}, distance={distance})"
            )
            return report
        report["reason"] = (
            f"attempt {attempt}: puzzle still up (offset={offset}, distance={distance})"
        )
    return report


def _piece_angle(browser: CaptchaBrowser) -> float:
    try:
        value = browser.run_js(GET_ROTATE_JS, timeout=10.0)
        return float(value) if value is not None else 0.0
    except (ChromeError, TypeError, ValueError):
        return 0.0


def _confirm_gone(
    browser: CaptchaBrowser, url_before: str | None
) -> tuple[bool, dict[str, Any]]:
    """Confirm the captcha is really gone: re-detect after 1.5 s (the overlay
    re-renders during transitions) and require the URL to be unchanged."""
    time.sleep(1.5)
    det = detect_captcha(browser)
    if det.get("puzzle") or det.get("rotate"):
        return False, det
    if _page_url(browser) != url_before:
        return False, det
    return True, det


def _verify_solved(browser: CaptchaBrowser, url_before: str | None) -> bool:
    det = detect_captcha(browser)
    if det.get("puzzle") or det.get("rotate"):
        return False
    return _page_url(browser) == url_before


def solve_rotate(browser: CaptchaBrowser, max_attempts: int = 5) -> dict[str, Any]:
    """Solve the ROTATE captcha: one drag with a feedback loop.

    Press, drag in small steps (~15 px), re-read the wheel's real angle after
    each step, correct, then release. Every attempt re-reads the slider, the
    images and the target (TikTok resets the wheel and refreshes the images
    after a failure). Only a captcha that is really gone counts as solved.
    """
    report: dict[str, Any] = {"attempts": 0, "solved": False}
    url_before = _page_url(browser)
    for attempt in range(1, max_attempts + 1):
        report["attempts"] = attempt
        det = _wait_captcha_stable(browser)
        if not det.get("rotate"):
            confirmed, _ = _confirm_gone(browser, url_before)
            if confirmed:
                report["solved"] = True
                report["reason"] = "captcha gone (confirmed twice, URL unchanged)"
                return report
            if _page_url(browser) != url_before:
                report["reason"] = "captcha gone but the page navigated"
                return report
            report["reason"] = f"attempt {attempt}: captcha reappeared"
            continue

        imgs = det.get("imgs") or []
        if len(imgs) < 2:
            report["reason"] = f"missing captcha images: {len(imgs)}"
            return report
        inner = _img_base64(browser, det, imgs[-1]["src"])
        outer = _img_base64(browser, det, imgs[-2]["src"])
        if (
            not inner
            or not outer
            or inner.startswith("ERROR")
            or outer.startswith("ERROR")
        ):
            report["reason"] = (
                f"cannot read captcha images: inner={str(inner)[:30]} "
                f"outer={str(outer)[:30]}"
            )
            return report
        result = rotate_identify(inner, outer, image_type=0)
        target = result.inner_rotate_angle % 360

        ok = False
        for _ in range(3):
            if not det.get("rotate"):
                break
            ok, det, current_x, current_y = _press_handle(browser, det, probe_px=5)
            if ok:
                break
            det = detect_captcha(browser)
        if not ok:
            report["reason"] = (
                f"attempt {attempt}: could not press the handle (3 tries)"
            )
            continue

        # Feedback loop inside one drag: read the real angle after each ~15 px
        # step, compute the remainder and correct, so dropped events recover.
        base_x = current_x - 5  # handle position before the 5 px probe
        track_w = (det.get("trackRect") or {}).get("w") or FALLBACK_TRACK_W
        handle_w = (det.get("sliderRect") or {}).get("w") or 64
        max_px = max(1, int(track_w - handle_w))
        no_progress = 0
        previous_angle: float | None = None
        attempt_start = time.monotonic()
        attempt_budget = 25.0  # never let one attempt drag on forever
        while time.monotonic() - attempt_start < attempt_budget:
            current = _piece_angle(browser)
            needed = (target - current) % 360
            if needed <= 3.0 or needed >= 357.0:
                break
            direction = 1 if needed <= 180 else -1
            degrees = needed if direction == 1 else 360 - needed
            step_px = max(2, min(int(degrees / 0.634), random.randint(12, 22)))
            offset = current_x - base_x
            if direction == 1:
                step_px = min(step_px, max_px - offset)
            else:
                step_px = min(step_px, offset)
            if step_px <= 1:
                break
            if previous_angle is not None and abs(current - previous_angle) < 0.2:
                no_progress += 1
                if no_progress >= 4:
                    break  # the wheel stopped moving
            else:
                no_progress = 0
            previous_angle = current
            current_x += direction * step_px
            browser.mouse_move(current_x, current_y, buttons=1)
            time.sleep(random.uniform(0.03, 0.06))

        time.sleep(random.uniform(0.08, 0.2))
        # Human micro-correction: 1-2 px back/forth before releasing.
        browser.mouse_move(
            current_x + random.choice((-2, -1, 0, 1, 2)),
            current_y + random.uniform(-1, 1),
            buttons=1,
        )
        time.sleep(random.uniform(0.05, 0.12))
        browser.mouse_release(current_x, current_y)

        # Read the angle right after release: TikTok resets the wheel fast on a miss.
        time.sleep(0.15)
        landed = _piece_angle(browser)
        time.sleep(2.35)

        if _verify_solved(browser, url_before):
            report["solved"] = True
            report["reason"] = (
                f"rotate solved (attempt {attempt}, target={target}, landed={landed:.1f})"
            )
            return report
        report["reason"] = (
            f"attempt {attempt}: no match (target={target}, landed={landed:.1f})"
        )
    return report


def wait_for_captcha(
    browser: CaptchaBrowser, *, timeout: float = 8.0, poll: float = 0.5
) -> dict[str, Any]:
    """Poll until the captcha DOM is recognised.

    The container (``#captcha-verify-image``) is painted before the slider
    pieces, so a solve that starts immediately can see only part of the DOM.
    """
    deadline = time.monotonic() + timeout
    det: dict[str, Any] = {}
    while time.monotonic() < deadline:
        det = detect_captcha(browser)
        if det.get("puzzle") or det.get("rotate"):
            return det
        time.sleep(poll)
    return {}


def ensure_no_captcha(
    browser: CaptchaBrowser, max_attempts: int = 3, *, wait_timeout: float = 8.0
) -> dict[str, Any]:
    """Wait for a recognised captcha and solve it; report absent when none shows."""
    det = wait_for_captcha(browser, timeout=wait_timeout)
    if not det.get("puzzle") and not det.get("rotate"):
        return {"solved": False, "detected": False, "reason": "captcha not recognised"}
    if det.get("rotate"):
        result = solve_rotate(browser, max_attempts=max_attempts)
    else:
        result = solve_puzzle(browser, max_attempts=max_attempts)
    result["detected"] = True
    return result
