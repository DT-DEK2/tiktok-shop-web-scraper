"""Record XHR/fetch responses to discover endpoints the PDP SSR does not expose.

The all-comments endpoint for the web is not verified yet. Run the capture
command, scroll the real Chrome window to the review section, and inspect the
saved JSON:

    uv run python main.py capture --url "https://shop.tiktok.com/view/product/<id>?region=VN&local=en" --seconds 120

Bodies are fetched on the caller thread (CDP listeners run on the reader thread
and must not issue commands), then written to ``<data_dir>/capture/<stamp>/``.
"""

from __future__ import annotations

import base64
import json
import threading
import time

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from loguru import logger

from src.scraper.common.storage import capture_dir, save_json_atomic
from src.utils.browser.errors import ChromeError


if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from src.utils.browser.session import CDPBrowser


_CAPTURE_RESOURCE_TYPES = {"XHR", "Fetch"}


class NetworkCapture:
    """Collect URL/status/headers/body for XHR and fetch responses."""

    def __init__(
        self,
        browser: CDPBrowser,
        *,
        data_dir: str = "data",
        url_markers: Sequence[str] = (),
        stamp: str | None = None,
    ) -> None:
        self.browser = browser
        self.data_dir = data_dir
        self.url_markers = tuple(marker.lower() for marker in url_markers if marker)
        self.stamp = stamp or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        self.records: list[dict[str, Any]] = []
        self._pending: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Listener side (reader thread)
    # ------------------------------------------------------------------

    def start(self) -> None:
        self.browser.add_listener("Network.responseReceived", self._on_response)
        self.browser.enable_network()

    def stop(self) -> None:
        self.browser.remove_listener("Network.responseReceived", self._on_response)

    def _on_response(self, message: dict[str, Any]) -> None:
        params = message.get("params")
        if not isinstance(params, dict):
            return
        resource_type = str(params.get("type", ""))
        response = params.get("response")
        if not isinstance(response, dict):
            return
        url = str(response.get("url", ""))
        mime_type = str(response.get("mimeType", ""))
        if resource_type not in _CAPTURE_RESOURCE_TYPES and "json" not in mime_type:
            return
        if self.url_markers and not any(m in url.lower() for m in self.url_markers):
            return
        request_id = params.get("requestId")
        if not isinstance(request_id, str):
            return
        item = {
            "request_id": request_id,
            "url": url,
            "status": response.get("status"),
            "mime_type": mime_type,
            "resource_type": resource_type,
            "headers": response.get("headers", {}),
        }
        with self._lock:
            self._pending.append(item)

    # ------------------------------------------------------------------
    # Caller side
    # ------------------------------------------------------------------

    def drain(self) -> int:
        """Fetch bodies for queued responses; returns how many were drained."""
        with self._lock:
            pending, self._pending = self._pending, []
        for item in pending:
            try:
                result = self.browser.send_cdp(
                    "Network.getResponseBody",
                    {"requestId": item["request_id"]},
                    timeout=10.0,
                )
                body = result.get("body")
                if result.get("base64Encoded") and isinstance(body, str):
                    body = base64.b64decode(body).decode("utf-8", errors="replace")
                item["body"] = body
            except ChromeError as exc:
                item["body_error"] = str(exc)
            self.records.append(item)
        return len(pending)

    def run(self, seconds: float) -> None:
        """Drain on the caller thread for ``seconds`` while a human scrolls."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.drain()
            time.sleep(0.5)
        self.drain()

    def save(self) -> Path:
        path = capture_dir(self.data_dir, self.stamp) / "capture.json"
        save_json_atomic(
            path,
            {
                "captured_at": datetime.now(UTC).isoformat(),
                "records": self.records,
            },
        )
        logger.info(f"capture: {len(self.records)} responses -> {path}")
        return path


def load_capture(path: Path) -> list[dict[str, Any]]:
    """Read a capture file back (helper for analysis scripts)."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    records = raw.get("records") if isinstance(raw, dict) else None
    return records if isinstance(records, list) else []
