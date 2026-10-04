from __future__ import annotations

import json

from typing import TYPE_CHECKING, Any

from src.utils.browser.errors import ChromeError


if TYPE_CHECKING:
    from src.utils.browser.browser import ChromeBrowser


class ElementHandle:
    """A CDP remote object (nodeId resolved to objectId) with sync helpers."""

    def __init__(self, browser: ChromeBrowser, object_id: str) -> None:
        self._browser = browser
        self._object_id = object_id

    def _call_fn(self, fn_decl: str, *, return_by_value: bool = True) -> dict[str, Any]:
        result = self._browser.send_cdp(
            "Runtime.callFunctionOn",
            {
                "functionDeclaration": fn_decl,
                "objectId": self._object_id,
                "returnByValue": return_by_value,
            },
        )
        if "exceptionDetails" in result:
            raise ChromeError(f"Element error: {result['exceptionDetails']}")
        return result

    def click(self) -> None:
        self._call_fn("function(){ this.click() }", return_by_value=False)

    def focus(self) -> None:
        self._call_fn("function(){ this.focus() }", return_by_value=False)

    def set_value(self, text: str) -> None:
        """Set an input value and notify the page (React/Vue listeners)."""
        self._call_fn(
            "function(){ this.value = "
            f"{json.dumps(text)};"
            " this.dispatchEvent(new Event('input', {bubbles:true})) }",
            return_by_value=False,
        )

    def text(self) -> str | None:
        result = self._call_fn("function(){ return this.textContent }")
        value = result.get("result", {}).get("value")
        return str(value) if value is not None else None

    def attr(self, name: str) -> str | None:
        result = self._call_fn(f"function(){{ return this.getAttribute('{name}') }}")
        value = result.get("result", {}).get("value")
        return str(value) if value is not None else None

    def value(self) -> str | None:
        result = self._call_fn("function(){ return this.value }")
        value = result.get("result", {}).get("value")
        return str(value) if value is not None else None

    def is_visible(self) -> bool:
        result = self._call_fn(
            "function(){ const r=this.getBoundingClientRect();"
            " return r.width>0 && r.height>0 }"
        )
        return bool(result.get("result", {}).get("value"))

    def query_selector(self, css: str) -> ElementHandle | None:
        result = self._call_fn(
            f"function(){{ return this.querySelector('{css}') }}",
            return_by_value=False,
        )
        object_id = result.get("result", {}).get("objectId")
        if object_id:
            return ElementHandle(self._browser, str(object_id))
        return None
