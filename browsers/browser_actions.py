"""Windows desktop browser actions + UIA webpage element inspection and interaction."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import quote_plus

from browsers.browser_detector import BROWSER_SPECS, BrowserName
from browsers.browser_launcher import LaunchResult
from browsers.webpage_inspector import (
    WebpageElement,
    WebpageInspectionError,
    WebpageInspector,
    is_sensitive_element,
)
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
    """Executes allowlisted browser & webpage actions via verified foreground control."""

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
        inspector: WebpageInspector | None = None,
        page_ready_timeout: float = 25.0,
        element_timeout: float = 15.0,
    ) -> None:
        self._find_windows = find_windows_fn or find_browser_windows
        self._activate_window = activate_window_fn or activate_window
        self._verify_foreground = verify_foreground_fn or verify_foreground
        self._enter_url = enter_url_fn or enter_url_and_submit
        self._send_hotkey = send_hotkey_fn or send_hotkey
        self._press_key = press_key_fn or desktop_press_key
        self._type_text = type_text_fn or type_text_desktop
        self._scroll = scroll_fn or scroll_desktop
        self.inspector = inspector or WebpageInspector()
        self.page_ready_timeout = page_ready_timeout
        self.element_timeout = element_timeout
        self._last_elements: dict[BrowserName, WebpageElement] = {}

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
        """Clear tracked element state; desktop windows remain under user control."""
        self._last_elements.clear()

    def execute(
        self,
        action: str,
        arguments: dict[str, Any],
        target_browser: BrowserName,
        session: LaunchResult,
        cancel_check: Callable[[], bool] | None = None,
    ) -> ActionResult:
        """Execute an allowlisted browser or webpage action against a verified foreground browser."""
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
                self._last_elements.pop(target_browser, None)
                fg = self._enter_url(url, expected_exe)
                self._sleep_cancellable(1.2, cancel_check)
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
                self._last_elements.pop(target_browser, None)
                fg = self._enter_url(url, expected_exe)
                if self._enter_url is enter_url_and_submit:
                    self._sleep_cancellable(1.0, cancel_check)
                    self.inspector.wait_for_page_ready(
                        fg.hwnd,
                        timeout=self.page_ready_timeout,
                        cancel_check=cancel_check,
                    )
                else:
                    self._sleep_cancellable(0.2, cancel_check)
                self._verify_foreground(expected_exe)
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Navigated {spec.display_name} to {url}.",
                )

            if action == "inspect_page":
                elements = self.inspector.inspect_hwnd(fg.hwnd)
                interactable = [e.to_compact_dict() for e in elements if e.is_interactable][:20]
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Inspected {len(interactable)} interactable webpage element(s) in {spec.display_name}: {interactable}",
                )

            if action == "find_element":
                target = str(arguments["target"])
                el_type = str(arguments.get("element_type", "any"))
                el = self.inspector.wait_and_resolve(
                    fg.hwnd,
                    target,
                    element_type=el_type,
                    timeout=self.element_timeout,
                    browser_name=spec.display_name,
                    cancel_check=cancel_check,
                )
                self._last_elements[target_browser] = el
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Found {el.element_type} '{el.name or el.automation_id or el.element_id}' in {spec.display_name}.",
                )

            if action == "click_element":
                target = str(arguments["text"])
                el_type = str(arguments.get("element_type", "any"))
                el = self.inspector.wait_and_resolve(
                    fg.hwnd,
                    target,
                    element_type=el_type,
                    timeout=self.element_timeout,
                    browser_name=spec.display_name,
                    cancel_check=cancel_check,
                )
                self._last_elements[target_browser] = el
                msg = self.inspector.click_element(el, expected_exe)
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=msg,
                )

            if action in {"type_into_element", "fill_input"}:
                target = str(arguments["target"])
                text = str(arguments["text"])
                submit = bool(arguments.get("submit", False))
                el = self.inspector.wait_and_resolve(
                    fg.hwnd,
                    target,
                    element_type="input",
                    timeout=self.element_timeout,
                    browser_name=spec.display_name,
                    cancel_check=cancel_check,
                )
                self._last_elements[target_browser] = el
                msg = self.inspector.fill_element(
                    el,
                    text,
                    expected_exe,
                    clear_first=(action == "fill_input"),
                    submit=submit,
                )
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=msg,
                )

            if action == "search_on_page":
                query = str(arguments["query"])
                el = self.inspector.wait_and_resolve(
                    fg.hwnd,
                    "search bar",
                    element_type="search_input",
                    timeout=self.element_timeout,
                    browser_name=spec.display_name,
                    cancel_check=cancel_check,
                )
                self._last_elements[target_browser] = el
                msg = self.inspector.fill_element(el, query, expected_exe, clear_first=True, submit=True)
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=msg,
                )

            if action == "find_and_focus_input":
                purpose = str(arguments.get("purpose", "search"))
                if purpose == "address_bar":
                    self._last_elements.pop(target_browser, None)
                    self._send_hotkey(expected_exe, "ctrl", "l")
                    return ActionResult(
                        success=True,
                        action=action,
                        browser=target_browser,
                        profile_name=profile_name,
                        message=f"Focused {spec.display_name} address bar.",
                    )
                hint = str(arguments.get("label_hint") or ("search bar" if purpose == "search" else "input"))
                el = self.inspector.wait_and_resolve(
                    fg.hwnd,
                    hint,
                    element_type="input",
                    timeout=self.element_timeout,
                    browser_name=spec.display_name,
                    cancel_check=cancel_check,
                )
                self._last_elements[target_browser] = el
                msg = self.inspector.click_element(el, expected_exe)
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Focused webpage input: {msg}",
                )

            if action == "type_text":
                text = str(arguments["text"])
                last_el = self._last_elements.get(target_browser)
                if last_el is not None and last_el.element_type in {"search_input", "text_input", "textarea"}:
                    if is_sensitive_element(last_el):
                        raise BrowserActionError(
                            f"Refused to type into sensitive field '{last_el.name or last_el.element_id}'."
                        )
                    msg = self.inspector.fill_element(last_el, text, expected_exe, clear_first=False, submit=False)
                    return ActionResult(
                        success=True,
                        action=action,
                        browser=target_browser,
                        profile_name=profile_name,
                        message=msg,
                    )
                self._type_text(expected_exe, text)
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Typed text into {spec.display_name}.",
                )

            if action == "open_search_result":
                index = int(arguments["index"])
                chosen = self.inspector.wait_for_search_result(
                    fg.hwnd,
                    index,
                    timeout=self.element_timeout,
                    browser_name=spec.display_name,
                    cancel_check=cancel_check,
                )
                self._last_elements[target_browser] = chosen
                msg = self.inspector.click_element(chosen, expected_exe)
                self._sleep_cancellable(0.8, cancel_check)
                self._verify_foreground(expected_exe)
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=msg,
                )

            if action == "press_key":
                key_name = str(arguments["key"]).upper()
                mapped_key = _KEY_MAP.get(key_name)
                if not mapped_key:
                    raise BrowserActionError(f"Unsupported key: {key_name!r}")
                before_title = fg.title
                last_el = self._last_elements.get(target_browser)
                self._press_key(expected_exe, mapped_key)
                if key_name == "ENTER" and last_el is not None:
                    self._sleep_cancellable(1.2, cancel_check)
                    after_fg = self._verify_foreground(expected_exe)
                    self._last_elements.pop(target_browser, None)
                    if type(self.inspector) is WebpageInspector and after_fg.title == before_title:
                        # Poll briefly more in case navigation is still completing
                        self._sleep_cancellable(1.0, cancel_check)
                        after_fg = self._verify_foreground(expected_exe)
                        if after_fg.title == before_title:
                            # Check whether the page DOM changed (e.g. search results loaded without title change)
                            try:
                                post_els = self.inspector.inspect_hwnd(after_fg.hwnd)
                                same_unsubmitted = any(
                                    e.automation_id == last_el.automation_id
                                    and e.name == last_el.name
                                    and e.bounds == last_el.bounds
                                    for e in post_els
                                )
                                if same_unsubmitted and len(post_els) <= 3:
                                    raise BrowserActionError(
                                        "Pressed ENTER, but search navigation could not be verified."
                                    )
                            except BrowserActionError:
                                raise
                            except Exception:
                                pass
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Pressed {key_name} in {spec.display_name}.",
                )

            if action == "go_back":
                self._last_elements.pop(target_browser, None)
                self._send_hotkey(expected_exe, "alt", "left")
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Navigated back in {spec.display_name}.",
                )

            if action == "go_forward":
                self._last_elements.pop(target_browser, None)
                self._send_hotkey(expected_exe, "alt", "right")
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Navigated forward in {spec.display_name}.",
                )

            if action == "refresh_page":
                self._last_elements.pop(target_browser, None)
                self._press_key(expected_exe, "f5")
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Refreshed {spec.display_name}.",
                )

            if action == "new_tab":
                self._last_elements.pop(target_browser, None)
                self._send_hotkey(expected_exe, "ctrl", "t")
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Opened a new tab in {spec.display_name}.",
                )

            if action == "close_tab":
                self._last_elements.pop(target_browser, None)
                self._send_hotkey(expected_exe, "ctrl", "w")
                return ActionResult(
                    success=True,
                    action=action,
                    browser=target_browser,
                    profile_name=profile_name,
                    message=f"Closed the current tab in {spec.display_name}.",
                )

            if action == "switch_tab":
                self._last_elements.pop(target_browser, None)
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

            raise BrowserActionError(f"Unsupported browser action: {action!r}")

        except BrowserActionCancelledError:
            raise
        except (ForegroundVerificationError, WindowActivationError) as exc:
            raise WindowFocusError(str(exc)) from exc
        except (DesktopAutomationError, WebpageInspectionError) as exc:
            raise BrowserActionError(str(exc)) from exc
