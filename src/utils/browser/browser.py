"""Real Chrome driven over the DevTools Protocol (no webdriver).

Chrome is launched as a normal process with ``--remote-debugging-port`` and the
session talks CDP over the websocket endpoint from ``http://127.0.0.1:<port>/json``.
A dedicated reader thread dispatches CDP events to listeners and completes
request/response calls, so network capture can subscribe to events while the
caller thread keeps issuing commands.
"""

from __future__ import annotations

import contextlib
import json
import os
import platform
import queue
import shutil
import signal
import subprocess
import threading
import time
import urllib.request
import uuid

from collections.abc import Callable
from pathlib import Path
from typing import Any, Self

import websocket

from loguru import logger

from src.utils.browser.element import ElementHandle
from src.utils.browser.errors import (
    BrowserCrashError,
    ChromeError,
    ChromeNavigationError,
    ChromeTimeoutError,
)
from src.utils.port_utils import find_free_port


JsonDict = dict[str, Any]
EventHandler = Callable[[JsonDict], None]

_EXPLICIT_CHROME_PATHS = (
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium-browser",
    "/usr/bin/chromium",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)
_CHROME_NAMES = (
    "google-chrome",
    "google-chrome-stable",
    "chromium-browser",
    "chromium",
    "chrome",
)


def find_chrome(chrome_path: str = "") -> str:
    """Return the Chrome executable: explicit path first, then the usual locations."""
    if chrome_path:
        return chrome_path
    for candidate in _EXPLICIT_CHROME_PATHS:
        if Path(candidate).is_file():
            return candidate
    for name in _CHROME_NAMES:
        found = shutil.which(name)
        if found:
            return found
    raise ChromeError("Chrome executable not found; set CHROME_PATH")


def _flatten_frame_tree(node: JsonDict) -> list[JsonDict]:
    """Depth-first list of frame nodes from ``Page.getFrameTree``."""
    frame = node.get("frame")
    if not isinstance(frame, dict):
        return []
    flat = [frame]
    children = node.get("childFrames")
    if isinstance(children, list):
        for child in children:
            if isinstance(child, dict):
                flat.extend(_flatten_frame_tree(child))
    return flat


class ChromeBrowser:
    """Launch Chrome with remote debugging and speak CDP to it.

    With ``attach_to`` set it connects to an already-running Chrome instead
    (ADR-011): nothing is launched and nothing is killed on ``close``.
    """

    def __init__(
        self,
        *,
        cdp_port: int = 0,
        attach_to: int = 0,
        profile: str = "",
        headless: bool = False,
        block_images: bool = False,
        keep_profile: bool = True,
        proxy: str = "",
        chrome_path: str = "",
        lang: str = "",
    ) -> None:
        # ``attach_to`` (a live CDP port) turns the browser into a client of a
        # Chrome it does not own: no launch, no profile handling, no kill on
        # close (see ADR-011).
        self.attach_to = int(attach_to)
        self.cdp_port = self.attach_to or cdp_port or find_free_port()
        self.chrome_path = (
            find_chrome(chrome_path) if not self.attach_to else chrome_path
        )
        self.profile = (
            Path(profile) if profile else Path("browser_data") / uuid.uuid4().hex[:8]
        )
        self.headless = headless
        self.block_images = block_images
        self.keep_profile = keep_profile
        self.proxy = proxy
        self.lang = lang

        self._process: subprocess.Popen[bytes] | None = None
        self._ws: Any = None
        self._reader: threading.Thread | None = None
        self._running = False
        self._stop = threading.Event()
        self._id_counter = 0
        self._id_lock = threading.Lock()
        self._pending: dict[int, queue.Queue[JsonDict]] = {}
        self._pending_lock = threading.Lock()
        self._listeners: dict[str, list[EventHandler]] = {}
        self._listeners_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self, wait_ws: float = 10.0) -> None:
        """Launch Chrome or attach to a running one, then connect CDP.

        In attach mode (``attach_to``) there is no process to own: the profile
        is never touched and ``close`` only drops the websocket, leaving the
        live Chrome and its proxy alone.
        """
        if self._running:
            return
        if self.attach_to:
            logger.info(f"Chrome: attaching port={self.attach_to}")
        else:
            profile = self.profile.resolve()
            if not self.keep_profile and profile.exists():
                shutil.rmtree(profile, ignore_errors=True)
            profile.mkdir(parents=True, exist_ok=True)

            logger.info(f"Chrome: launching port={self.cdp_port} profile={profile}")
            self._process = subprocess.Popen(  # noqa: S603 - fixed executable, no shell
                self._build_args(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=platform.system() != "Windows",
            )
        self._stop.clear()
        self._connect_ws(wait_ws)
        self._reader = threading.Thread(
            target=self._reader_loop, name="chrome-cdp", daemon=True
        )
        self._reader.start()
        self._running = True
        self.send_cdp("Page.enable")
        self.send_cdp("Runtime.enable")

    def close(self) -> None:
        """Stop the reader and drop the websocket; kill Chrome when we own it.

        In attach mode there is no owned process, so the live Chrome stays up.
        """
        self._running = False
        self._stop.set()
        ws = self._ws
        self._ws = None
        if ws is not None:
            with contextlib.suppress(Exception):
                ws.close()
        if self._reader is not None:
            self._reader.join(timeout=5)
            self._reader = None
        if self._process is not None:
            self._terminate_process()
            self._process = None
        with self._pending_lock:
            for pending in self._pending.values():
                pending.put({"error": {"message": "browser closed"}})
            self._pending.clear()

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    @property
    def is_alive(self) -> bool:
        return self._running and (bool(self.attach_to) or self._process is not None)

    # ------------------------------------------------------------------
    # Events
    # ------------------------------------------------------------------

    def add_listener(self, event: str, handler: EventHandler) -> None:
        """Subscribe to a CDP event; handlers run on the reader thread."""
        with self._listeners_lock:
            self._listeners.setdefault(event, []).append(handler)

    def remove_listener(self, event: str, handler: EventHandler) -> None:
        with self._listeners_lock:
            handlers = self._listeners.get(event, [])
            if handler in handlers:
                handlers.remove(handler)

    def enable_network(
        self,
        *,
        max_total_buffer: int = 100_000_000,
        max_resource_buffer: int = 50_000_000,
    ) -> None:
        """Enable Network events; large buffers keep response bodies readable."""
        self.send_cdp(
            "Network.enable",
            {
                "maxTotalBufferSize": max_total_buffer,
                "maxResourceBufferSize": max_resource_buffer,
            },
        )

    # ------------------------------------------------------------------
    # Navigation and JS
    # ------------------------------------------------------------------

    def navigate(
        self, url: str, *, timeout: float = 30.0, wait_load: bool = True
    ) -> None:
        """Navigate to ``url``; optionally wait for the load event."""
        loaded = threading.Event()

        def on_load(_message: JsonDict) -> None:
            loaded.set()

        if wait_load:
            self.add_listener("Page.loadEventFired", on_load)
        try:
            try:
                self.send_cdp("Page.navigate", {"url": url}, timeout=timeout)
            except ChromeError as exc:
                raise ChromeNavigationError(f"Navigate failed: {url}: {exc}") from exc
            if wait_load and not loaded.wait(timeout):
                raise ChromeTimeoutError(f"Page load timeout: {url}")
        finally:
            if wait_load:
                self.remove_listener("Page.loadEventFired", on_load)

    def run_js(
        self,
        expression: str,
        *args: Any,
        return_by_value: bool = True,
        timeout: float = 30.0,
    ) -> Any:
        """Evaluate ``expression``; positional args are exposed as ``arguments``.

        CDP evaluates the expression as-is: pass an invoked function expression
        (``(() => ...)()``), because a bare ``() => ...`` evaluates to a function
        object instead of running (see ``_READ_ROUTER_DATA_JS``).
        """
        if args:
            payload = json.dumps(list(args))
            expression = (
                f"(async () => {{ const arguments = {payload}; {expression} }})()"
            )
        result = self.send_cdp(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": return_by_value,
                "awaitPromise": True,
            },
            timeout=timeout,
        )
        if "exceptionDetails" in result:
            raise ChromeError(f"JS error: {result['exceptionDetails']}")
        return result.get("result", {}).get("value")

    def page_source(self, timeout: float = 10.0) -> str | None:
        value = self.run_js("document.documentElement.outerHTML", timeout=timeout)
        return str(value) if value is not None else None

    # ------------------------------------------------------------------
    # DOM
    # ------------------------------------------------------------------

    def query_selector(self, css: str) -> ElementHandle | None:
        try:
            document = self.send_cdp("DOM.getDocument")
            root = document.get("root", {})
            node_id = root.get("nodeId")
            if not node_id:
                return None
            result = self.send_cdp(
                "DOM.querySelector", {"nodeId": node_id, "selector": css}
            )
            found = result.get("nodeId", 0)
            if not found:
                return None
            resolved = self.send_cdp("DOM.resolveNode", {"nodeId": found})
        except ChromeError:
            # The document can be replaced between the two calls (SPA reload);
            # a stale node id means "not found" for a polling caller.
            return None
        object_id = resolved.get("object", {}).get("objectId")
        if not object_id:
            return None
        return ElementHandle(self, str(object_id))

    def wait_for_selector(
        self, css: str, *, timeout: float = 30.0, poll: float = 0.2
    ) -> ElementHandle:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            element = self.query_selector(css)
            if element is not None:
                return element
            time.sleep(poll)
        raise ChromeTimeoutError(f"Selector not found: {css}")

    def click(self, css: str, *, timeout: float = 10.0) -> None:
        element = self.wait_for_selector(css, timeout=timeout)
        element.click()

    def fill(self, css: str, text: str, *, timeout: float = 10.0) -> None:
        element = self.wait_for_selector(css, timeout=timeout)
        element.click()
        element.focus()
        element.set_value(text)

    # ------------------------------------------------------------------
    # Input and frames (captcha solving, ADR-010)
    # ------------------------------------------------------------------

    def mouse_move(self, x: float, y: float, *, buttons: int = 0) -> None:
        """Move the mouse; pass ``buttons=1`` while a drag is in progress."""
        self.send_cdp(
            "Input.dispatchMouseEvent",
            {"type": "mouseMoved", "x": x, "y": y, "buttons": buttons},
        )

    def mouse_press(self, x: float, y: float) -> None:
        """Press the left mouse button at ``(x, y)``."""
        self.send_cdp(
            "Input.dispatchMouseEvent",
            {
                "type": "mousePressed",
                "x": x,
                "y": y,
                "button": "left",
                "buttons": 1,
                "clickCount": 1,
            },
        )

    def mouse_release(self, x: float, y: float) -> None:
        """Release the left mouse button at ``(x, y)``."""
        self.send_cdp(
            "Input.dispatchMouseEvent",
            {
                "type": "mouseReleased",
                "x": x,
                "y": y,
                "button": "left",
                "buttons": 0,
                "clickCount": 1,
            },
        )

    def run_js_frames(
        self, expression: str, *, timeout: float = 15.0
    ) -> list[JsonDict]:
        """Evaluate ``expression`` in the main frame and every child frame.

        Returns ``[{frameId, url, value|error}]`` (main frame first). A captcha
        inside an iframe keeps its ``blob:`` URLs valid only in its own frame,
        so the caller can pick the result that carries the challenge.
        """
        results: list[JsonDict] = []
        main_url = ""
        try:
            main_url = str(self.run_js("location.href", timeout=timeout) or "")
            value = self.run_js(expression, timeout=timeout)
            results.append({"frameId": "main", "url": main_url, "value": value})
        except ChromeError as error:
            results.append({"frameId": "main", "url": main_url, "error": str(error)})
        try:
            tree = self.send_cdp("Page.getFrameTree", timeout=timeout)
        except ChromeError:
            return results
        frames = _flatten_frame_tree(tree.get("frameTree", {}))
        for frame in frames[1:]:  # the main frame is already evaluated
            frame_id = str(frame.get("id", ""))
            frame_url = str(frame.get("url", ""))
            outcome = self._eval_in_frame(expression, frame_id, timeout)
            results.append({"frameId": frame_id, "url": frame_url, **outcome})
        return results

    def _eval_in_frame(
        self, expression: str, frame_id: str, timeout: float
    ) -> JsonDict:
        """Evaluate in one frame; return ``{value}`` or ``{error}`` (never raise)."""
        try:
            world = self.send_cdp(
                "Page.createIsolatedWorld", {"frameId": frame_id}, timeout=timeout
            )
            context_id = world.get("executionContextId")
            if context_id is None:
                return {"error": "no execution context for frame"}
            evaluated = self.send_cdp(
                "Runtime.evaluate",
                {
                    "expression": expression,
                    "contextId": context_id,
                    "returnByValue": True,
                    "awaitPromise": True,
                },
                timeout=timeout,
            )
        except ChromeError as error:
            return {"error": str(error)[:200]}
        if "exceptionDetails" in evaluated:
            return {"error": f"JS error: {evaluated['exceptionDetails']}"[:200]}
        return {"value": evaluated.get("result", {}).get("value")}

    def block_resources(self, *patterns: str) -> None:
        self.send_cdp("Network.enable")
        self.send_cdp("Network.setBlockedURLs", {"urls": list(patterns)})

    # ------------------------------------------------------------------
    # CDP internals
    # ------------------------------------------------------------------

    def send_cdp(
        self, method: str, params: JsonDict | None = None, *, timeout: float = 30.0
    ) -> JsonDict:
        """Send a CDP command and wait for its id-matched response."""
        if self._ws is None:
            raise ChromeError("WebSocket not connected")
        message_id = self._next_id()
        pending: queue.Queue[JsonDict] = queue.Queue(maxsize=1)
        with self._pending_lock:
            self._pending[message_id] = pending
        try:
            self._ws.send(
                json.dumps({"id": message_id, "method": method, "params": params or {}})
            )
            try:
                message = pending.get(timeout=timeout)
            except queue.Empty:
                raise ChromeTimeoutError(f"CDP timeout: {method}") from None
        finally:
            with self._pending_lock:
                self._pending.pop(message_id, None)
        if "error" in message:
            raise ChromeError(f"CDP error in {method}: {message['error']}")
        result = message.get("result")
        if not isinstance(result, dict):
            raise ChromeError(f"CDP {method}: malformed result")
        return result

    def _reader_loop(self) -> None:
        while not self._stop.is_set():
            ws = self._ws
            if ws is None:
                break
            try:
                raw = ws.recv()
            except websocket.WebSocketTimeoutException:
                continue
            except (websocket.WebSocketException, OSError):
                break
            if not raw:
                break
            try:
                message: JsonDict = json.loads(raw)
            except json.JSONDecodeError:
                logger.debug("CDP: dropped a non-JSON frame")
                continue
            message_id = message.get("id")
            if isinstance(message_id, int):
                with self._pending_lock:
                    target = self._pending.pop(message_id, None)
                if target is not None:
                    target.put(message)
                continue
            method = message.get("method")
            if isinstance(method, str):
                with self._listeners_lock:
                    handlers = list(self._listeners.get(method, ()))
                for handler in handlers:
                    try:
                        handler(message)
                    except Exception:  # noqa: BLE001 - a bad listener must not kill CDP
                        logger.exception(f"CDP listener failed for {method}")

    def _next_id(self) -> int:
        with self._id_lock:
            self._id_counter += 1
            return self._id_counter

    def _build_args(self) -> list[str]:
        args = [
            self.chrome_path,
            f"--remote-debugging-port={self.cdp_port}",
            "--remote-allow-origins=*",
            f"--user-data-dir={self.profile.resolve()}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-session-crashed-bubble",
            "--disable-background-networking",
            "--disable-breakpad",
            "--disable-gpu",
            "--disable-blink-features=AutomationControlled",
        ]
        if platform.system() != "Windows":
            args.append("--disable-dev-shm-usage")
        if self.headless or (
            platform.system() == "Linux" and "DISPLAY" not in os.environ
        ):
            args.append("--headless=new")
        if self.block_images:
            args.append("--blink-settings=imagesEnabled=false")
        if self.proxy:
            args.append(f"--proxy-server={self.proxy}")
        if self.lang:
            args.append(f"--lang={self.lang}")
        return args

    def _connect_ws(self, wait_ws: float) -> None:
        deadline = time.monotonic() + wait_ws
        ws_url: str | None = None
        while time.monotonic() < deadline:
            try:
                request = urllib.request.Request(
                    f"http://127.0.0.1:{self.cdp_port}/json"
                )
                with urllib.request.urlopen(request, timeout=2) as response:  # noqa: S310
                    targets = json.loads(response.read())
            except (OSError, json.JSONDecodeError):
                time.sleep(0.2)
                continue
            pages = [
                target
                for target in targets
                if target.get("type") == "page" and target.get("webSocketDebuggerUrl")
            ]
            # A live browser may have chrome:// tabs; prefer an http page so
            # the caller drives the site, not the new-tab page.
            http_pages = [
                page for page in pages if str(page.get("url", "")).startswith("http")
            ]
            if http_pages or pages:
                chosen = (http_pages or pages)[0]
                ws_url = str(chosen["webSocketDebuggerUrl"])
                break
            if targets:
                ws_url = str(targets[0]["webSocketDebuggerUrl"])
                break
        if not ws_url:
            raise ChromeError("Could not connect to Chrome DevTools")
        self._ws = websocket.create_connection(ws_url, timeout=10)

    def _terminate_process(self) -> None:
        process = self._process
        if process is None:
            return
        if process.poll() is not None:
            return
        try:
            if platform.system() == "Windows":
                process.kill()
            else:
                os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        except (OSError, ProcessLookupError):
            pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                process.kill()
            raise BrowserCrashError("Chrome did not stop after SIGTERM") from None


__all__ = ["ChromeBrowser", "find_chrome"]
