"""Hand-off file between the login notebook and the CLI (ADR-011).

``notebooks/login.ipynb`` keeps one Chrome alive with a manually logged-in
profile and records its CDP port in ``<profile_dir>/live_browser.json``;
``main.py`` reads the file and attaches to that browser instead of launching a
second Chrome on a locked profile. The file lives under ``browser_data/``,
which is gitignored.
"""

from __future__ import annotations

import json
import urllib.request

from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from src.scraper.common.storage import save_json_atomic


LIVE_STATE_FILE = "live_browser.json"


@dataclass(frozen=True)
class LiveBrowser:
    """A Chrome kept alive outside the current process."""

    cdp_port: int
    pid: int
    profile: str


def live_state_path(profile_dir: str) -> Path:
    return Path(profile_dir) / LIVE_STATE_FILE


def save_live_browser(state: LiveBrowser, *, profile_dir: str) -> Path:
    """Record the live browser so later CLI runs can attach to it."""
    path = live_state_path(profile_dir)
    save_json_atomic(
        path,
        {"cdp_port": state.cdp_port, "pid": state.pid, "profile": state.profile},
    )
    logger.info(f"live browser: port {state.cdp_port} -> {path}")
    return path


def _cdp_reachable(port: int, timeout: float) -> bool:
    """True when a CDP endpoint answers on the local port."""
    try:
        request = urllib.request.Request(f"http://127.0.0.1:{port}/json/version")
        with urllib.request.urlopen(request, timeout=timeout):  # noqa: S310
            return True
    except (OSError, ValueError):
        return False


def load_live_browser(profile_dir: str, *, timeout: float = 1.0) -> LiveBrowser | None:
    """Read the hand-off file; ``None`` when missing, corrupt or long gone."""
    path = live_state_path(profile_dir)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    try:
        cdp_port = int(raw["cdp_port"])
        pid = int(raw["pid"])
        profile = str(raw["profile"])
    except (KeyError, TypeError, ValueError):
        return None
    if cdp_port <= 0 or not _cdp_reachable(cdp_port, timeout):
        return None
    return LiveBrowser(cdp_port=cdp_port, pid=pid, profile=profile)


def clear_live_browser(profile_dir: str) -> None:
    """Remove the hand-off file (shutdown cell / after a failed attach)."""
    live_state_path(profile_dir).unlink(missing_ok=True)


__all__ = [
    "LIVE_STATE_FILE",
    "LiveBrowser",
    "clear_live_browser",
    "live_state_path",
    "load_live_browser",
    "save_live_browser",
]
