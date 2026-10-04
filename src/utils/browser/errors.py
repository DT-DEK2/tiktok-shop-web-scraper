class ChromeError(Exception):
    """Base error for the CDP browser layer."""


class ChromeTimeoutError(ChromeError):
    """A CDP command or page load did not finish in time."""


class ChromeNavigationError(ChromeError):
    """Page.navigate failed or the connection dropped."""


class BrowserCrashError(ChromeError):
    """Chrome exited while the session was alive."""
