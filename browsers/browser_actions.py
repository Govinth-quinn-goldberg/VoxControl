"""Windows desktop browser actions using pywin32 foreground verification and pyautogui."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import quote_plus

from browsers.browser_detector import BROWSER_SPECS, BrowserName
from browsers.browser_launcher import LaunchResult
from browsers.windows_automation import (
    DesktopAutomationError,
    ForegroundVerificationError,
    WindowActivationError,
    WindowInfo,
    activate_window,
    enter_url_and_submit,
    find_browser_windows,
    press_key as desktop_press_key,
    scroll_desktop,
    send_hotkey,
    type_text_desktop,
    verify_foreground,
)


class BrowserActionError(Exception):
    """Raised when a browser action cannot be executed safely."""


class WindowFocusError(BrowserActionError):
    """Raised when the expected browser window is not focused in foreground."""


class BrowserActionCancelledError(BrowserActionError):
    """Raised when an action is cancelled via Stop."""


@dataclass(frozen=True)
class ActionResult:
    """Structured result of executing a single browser action."""

    success: bool
    action: str
    browser: BrowserName
    profile_name: str
    message: str


_KEY_MAP: dict[str, str] = {
    "ENTER": "enter",
    "TAB": "tab",
    "ESCAPE": "esc",
    "ARROW_DOWN": "down",
    "ARROW_UP": "up",
    "BACKSPACE": "backspace",
    "SPACE": "space",
}

_SCROLL_CLICKS: dict[str, int] = {
    "small": 240,
    "medium": 540,
    "large": 960,
}


def build_search_url(query: str, engine: str = "google") -> str:
    """Build a URL-encoded search URL for the selected search engine."""
    encoded = quote_plus(query.strip())
    engine_norm = (engine or "google").strip().lower()
    if engine_norm == "youtube":
        return f"https://www.youtube.com/results?search_query={encoded}"
    if engine_norm == "bing":
        return f"https://www.bing.com/search?q={encoded}"
    if engine_norm == "duckduckgo":
        return f"https://duckduckgo.com/?q={encoded}"
    return f"https://www.google.com/search?q={encoded}"


class BrowserActions:
    """Executes allowlisted browser actions via verified Windows foreground shortcuts."""

    def __init__(
        self,
        find_windows_fn: Callable[..., list[WindowInfo]] | None = None,
        activate_window_fn: Callable[..., WindowInfo] | None = None,
        verify_foreground_fn: Callable[[str], WindowInfo] | None = None,
        enter_url_fn: Callable[[str, str], WindowInfo] | None = None,
        send_hotkey_fn: Callable[..., WindowInfo] | None = None,
        press_key_fn: Callable[[str, str], WindowInfo] | None = None,
        type_text_fn: Callable[[str, str], WindowInfo] | None = None,
        scroll_fn: Callable[[str, int], WindowInfo] | None = None,
    ) -> None:
        self._find_windows = find_windows_fn or find_browser_windows
        self._activate_window = activate_window_fn or activate_window
        self._verify_foreground = verify_foreground_fn or verify_foreground
        self._enter_url = enter_url_fn or enter_url_and_submit
        self._send_hotkey = send_hotkey_fn or send_hotkey
        self._press_key = press_key_fn or desktop_press_key
        self._type_text = type_text_fn or type_text_desktop
        self._scroll = scroll_fn or scroll_desktop

    def _check_cancel(self, cancel_check: Callable[[], bool] | None) -> None:
        if cancel_check is not None and cancel_check():
            raise BrowserActionCancelledError("Browser action cancelled by user.")

    def _sleep_cancellable(
        self,
        seconds: float,
        cancel_check: Callable[[], bool] | None,
    ) -> None:
        deadline = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < deadline:
            self._check_cancel(cancel_check)
            time.sleep(min(0.15, max(0.0, deadline - time.monotonic())))

    def _ensure_foreground(
        self,
        session: LaunchResult,
        cancel_check: Callable[[], bool] | None = None,
    ) -> WindowInfo:
        """Activate the target browser window and strictly verify foreground ownership."""
        self._check_cancel(cancel_check)
        spec = BROWSER_SPECS[session.browser]
        expected_exe = spec.executable_name

        hwnd = session.hwnd
        if hwnd is None:
            windows = self._find_windows(expected_exe, preferred_pid=session.pid)
            if not windows:
                raise BrowserActionError(
                    f"No visible {spec.display_name} window found. "
                    f"Say 'Open {spec.display_name}' first."
                )
            hwnd = windows[0].hwnd

        try:
            fg = self._activate_window(hwnd, expected_exe)
        except DesktopAutomationError as exc:
            # If the stored hwnd was closed, try locating another open window for this browser
            windows = self._find_windows(expected_exe, preferred_pid=session.pid)
            if windows and windows[0].hwnd != hwnd:
                try:
                    fg = self._activate_window(windows[0].hwnd, expected_exe)
                except (ForegroundVerificationError, WindowActivationError) as retry_exc:
                    raise WindowFocusError(str(retry_exc)) from retry_exc
                except DesktopAutomationError as retry_exc:
                    raise BrowserActionError(str(retry_exc)) from retry_exc
            else:
                if isinstance(exc, (ForegroundVerificationError, WindowActivationError)):
                    raise WindowFocusError(str(exc)) from exc
                raise BrowserActionError(str(exc)) from exc

        self._check_cancel(cancel_check)
        return fg

    def attach_session(self, session: LaunchResult) -> None:
        """Compatibility hook for session tracking."""
        _ = session

    def close_all_sessions(self) -> None:
        """Compatibility hook; desktop windows remain under user control."""
        return None

    def execute(
        self,
        action: str,
        arguments: dict[str, Any],
        target_browser: BrowserName,
        session: LaunchResult,
        cancel_check: Callable[[], bool] | None = None,
    ) -> ActionResult:
        """Execute an allowlisted browser action against a verified foreground browser."""
        self._check_cancel(cancel_check)
        spec = BROWSER_SPECS[target_browser]
        expected_exe = spec.executable_name
        profile_name = session.profile_name

        try:
            fg = self._ensure_foreground(session, cancel_check=cancel_check)

            if action == "activate_browser":
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Activated {spec.display_name} ({fg.title}).",
                )

            if action == "search_web":
                query = str(arguments["query"])
                engine = str(arguments.get("engine", "google"))
                url = build_search_url(query, engine=engine)
                fg = self._enter_url(url, expected_exe)
                self._sleep_cancellable(0.8, cancel_check)
                self._verify_foreground(expected_exe)
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Searched {engine} for '{query}' in {spec.display_name}.",
                )

            if action == "navigate_to":
                url = str(arguments["url"])
                fg = self._enter_url(url, expected_exe)
                self._sleep_cancellable(0.8, cancel_check)
                self._verify_foreground(expected_exe)
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Navigated {spec.display_name} to {url}.",
                )

            if action == "search_on_page":
                query = str(arguments["query"])
                url = build_search_url(query, engine="google")
                fg = self._enter_url(url, expected_exe)
                self._sleep_cancellable(0.8, cancel_check)
                self._verify_foreground(expected_exe)
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Searched for '{query}' in {spec.display_name}.",
                )

            if action == "find_and_focus_input":
                purpose = str(arguments.get("purpose", "address_bar"))
                self._send_hotkey(expected_exe, "ctrl", "l")
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Focused {spec.display_name} address bar (requested: {purpose}).",
                )

            if action == "type_text":
                text = str(arguments["text"])
                self._type_text(expected_exe, text)
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Typed text into {spec.display_name}.",
                )

            if action == "press_key":
                key_name = str(arguments["key"]).upper()
                mapped_key = _KEY_MAP.get(key_name)
                if not mapped_key:
                    raise BrowserActionError(f"Unsupported key: {key_name!r}")
                self._press_key(expected_exe, mapped_key)
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Pressed {key_name} in {spec.display_name}.",
                )

            if action == "go_back":
                self._send_hotkey(expected_exe, "alt", "left")
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Navigated back in {spec.display_name}.",
                )

            if action == "go_forward":
                self._send_hotkey(expected_exe, "alt", "right")
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Navigated forward in {spec.display_name}.",
                )

            if action == "refresh_page":
                self._press_key(expected_exe, "f5")
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Refreshed {spec.display_name}.",
                )

            if action == "new_tab":
                self._send_hotkey(expected_exe, "ctrl", "t")
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Opened a new tab in {spec.display_name}.",
                )

            if action == "close_tab":
                self._send_hotkey(expected_exe, "ctrl", "w")
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Closed the current tab in {spec.display_name}.",
                )

            if action == "switch_tab":
                direction = str(arguments["direction"])
                if direction == "next":
                    self._send_hotkey(expected_exe, "ctrl", "tab")
                else:
                    self._send_hotkey(expected_exe, "ctrl", "shift", "tab")
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Switched to {direction} tab in {spec.display_name}.",
                )

            if action == "scroll_page":
                direction = str(arguments["direction"])
                amount = str(arguments.get("amount", "medium"))
                clicks = _SCROLL_CLICKS.get(amount, 540)
                signed_clicks = -clicks if direction == "down" else clicks
                self._scroll(expected_exe, signed_clicks)
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Scrolled {direction} ({amount}) in {spec.display_name}.",
                )

            if action == "bookmark_page":
                self._send_hotkey(expected_exe, "ctrl", "d")
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Bookmarked current page in {spec.display_name}.",
                )

            if action in {"open_search_result", "click_element"}:
                raise BrowserActionError(
                    f"Action '{action}' requires DOM element inspection, which is not enabled "
                    "in reliable Windows shortcut mode. Use 'search_web' or 'navigate_to' instead."
                )

            raise BrowserActionError(f"Unsupported browser action: {action!r}")

        except BrowserActionCancelledError:
            raise
        except (ForegroundVerificationError, WindowActivationError) as exc:
            raise WindowFocusError(str(exc)) from exc
        except DesktopAutomationError as exc:
            raise BrowserActionError(str(exc)) from exc
