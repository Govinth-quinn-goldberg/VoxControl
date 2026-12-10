"""Implements OS-shortcut and Playwright DOM browser actions with safety checks."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import time
from typing import Any, Callable
from urllib.parse import quote_plus

from browsers.browser_detector import BROWSER_SPECS, BrowserName
from browsers.browser_launcher import LaunchResult

SENSITIVE_FIELD_KEYWORDS = (
    "password",
    "passcode",
    "pin",
    "otp",
    "cvv",
    "cvc",
    "card",
    "cc-",
    "credit",
    "debit",
    "routing",
    "account",
    "ssn",
    "secret",
    "token",
    "payment",
    "billing",
)


class BrowserActionError(Exception):
    """Base error for browser action execution."""


class BrowserActionCancelledError(BrowserActionError):
    """Raised when an action is cancelled via Stop before or during execution."""


class WindowFocusError(BrowserActionError):
    """Raised when the intended browser window is not verified as foreground."""


class UnsupportedCapabilityError(BrowserActionError):
    """Raised when an action requires a capability (e.g. DOM) unavailable in the current mode."""


class UnsafeFieldError(BrowserActionError):
    """Raised when type_text targets a sensitive or unidentifiable input field."""


@dataclass(frozen=True)
class ActionResult:
    """Structured result of a single browser action."""

    success: bool
    action: str
    browser: str
    session_mode: str
    message: str


@dataclass(frozen=True)
class ForegroundWindowInfo:
    """Metadata about the current Windows foreground window."""

    hwnd: int
    process_name: str
    title: str


def build_search_url(query: str, engine: str = "google") -> str:
    """Build a safe HTTPS search URL for an approved search engine."""
    encoded = quote_plus(query.strip())
    urls = {
        "google": f"https://www.google.com/search?q={encoded}",
        "youtube": f"https://www.youtube.com/results?search_query={encoded}",
        "bing": f"https://www.bing.com/search?q={encoded}",
        "duckduckgo": f"https://duckduckgo.com/?q={encoded}",
    }
    if engine not in urls:
        raise BrowserActionError(f"Unsupported search engine: {engine!r}")
    return urls[engine]


def get_foreground_window_info() -> ForegroundWindowInfo | None:
    """Inspect the current Windows foreground window's HWND, process exe name, and title."""
    try:
        import win32api
        import win32con
        import win32gui
        import win32process

        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return None
        title = win32gui.GetWindowText(hwnd) or ""
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if not pid:
            return None

        handle = win32api.OpenProcess(
            win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid
        )
        try:
            exe_path = win32process.GetModuleFileNameEx(handle, 0)
        finally:
            win32api.CloseHandle(handle)

        return ForegroundWindowInfo(
            hwnd=hwnd,
            process_name=Path(exe_path).name.lower(),
            title=title,
        )
    except Exception:
        return None


def _is_sensitive_dom_field(field_meta: dict[str, Any] | None) -> tuple[bool, str]:
    """Check whether focused DOM element metadata indicates a safe editable field."""
    if not isinstance(field_meta, dict) or not field_meta.get("isEditable"):
        return False, "No editable input field is currently focused."

    if field_meta.get("readOnly") or field_meta.get("disabled"):
        return False, "Focused input field is read-only or disabled."

    input_type = str(field_meta.get("type", "")).lower()
    if input_type == "password":
        return False, "Refusing to type into a password field."

    identifying_fields = (
        str(field_meta.get("name", "")),
        str(field_meta.get("id", "")),
        str(field_meta.get("autocomplete", "")),
        str(field_meta.get("ariaLabel", "")),
        str(field_meta.get("placeholder", "")),
        str(field_meta.get("associatedLabels", "")),
    )
    if not any(v.strip() for v in identifying_fields) and input_type not in {"search", "url"}:
        return False, "Focused input field lacks identifying attributes; refusing ambiguous type_text."

    combined = " ".join(
        str(field_meta.get(k, "")).lower()
        for k in ("type", "name", "id", "autocomplete", "ariaLabel", "placeholder", "associatedLabels")
    )
    for keyword in SENSITIVE_FIELD_KEYWORDS:
        if keyword in combined:
            return False, f"Refusing to type into sensitive field matching {keyword!r}."

    return True, "Editable non-sensitive field verified."


class _DefaultKeyboardMouseBackend:
    """Thin PyAutoGUI wrapper for OS-level shortcuts and scrolling."""

    def hotkey(self, *keys: str) -> None:
        import pyautogui

        pyautogui.hotkey(*keys)

    def write(self, text: str) -> None:
        import pyautogui

        pyautogui.write(text, interval=0.01)

    def press(self, key: str) -> None:
        import pyautogui

        pyautogui.press(key)

    def scroll(self, clicks: int) -> None:
        import pyautogui

        pyautogui.scroll(clicks)


class BrowserActions:
    """Executes allowlisted browser actions in OS-shortcut or Playwright DOM mode."""

    def __init__(
        self,
        foreground_inspector: Callable[[], ForegroundWindowInfo | None] | None = None,
        input_backend: Any | None = None,
        cdp_connector: Callable[[str], Any] | None = None,
    ) -> None:
        self._inspect_foreground = foreground_inspector or get_foreground_window_info
        self._input = input_backend or _DefaultKeyboardMouseBackend()
        self._cdp_connector = cdp_connector or self._default_cdp_connect

    @staticmethod
    def _default_cdp_connect(cdp_url: str) -> Any:
        from playwright.sync_api import sync_playwright

        pw = sync_playwright().start()
        try:
            browser = pw.chromium.connect_over_cdp(cdp_url)
            return {"playwright": pw, "browser": browser}
        except Exception:
            pw.stop()
            raise

    def verify_foreground_browser(self, target_browser: BrowserName) -> ForegroundWindowInfo:
        """Verify the intended browser window is currently foreground; never switch apps."""
        expected_exe = BROWSER_SPECS[target_browser].executable_name.lower()
        fg = self._inspect_foreground()
        if fg is None or not fg.process_name:
            raise WindowFocusError(
                f"Cannot verify foreground window; refusing to send input to {target_browser}."
            )
        if fg.process_name.lower() != expected_exe:
            raise WindowFocusError(
                f"Expected {BROWSER_SPECS[target_browser].display_name} ({expected_exe}) in foreground, "
                f"but found {fg.process_name!r}. Refusing to send keystrokes."
            )
        return fg

    @staticmethod
    def _check_cancelled(cancel_check: Callable[[], bool] | None) -> None:
        if cancel_check and cancel_check():
            raise BrowserActionCancelledError("Action cancelled by user.")

    def execute(
        self,
        action: str,
        arguments: dict[str, Any],
        target_browser: BrowserName,
        session: LaunchResult | None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> ActionResult:
        """Execute a validated browser action using the appropriate mode."""
        self._check_cancelled(cancel_check)

        if session is not None and session.session_mode == "dedicated":
            result = self._execute_dedicated(
                action=action,
                arguments=arguments,
                target_browser=target_browser,
                session=session,
                cancel_check=cancel_check,
            )
            self._check_cancelled(cancel_check)
            return result

        result = self._execute_normal_os(
            action=action,
            arguments=arguments,
            target_browser=target_browser,
            cancel_check=cancel_check,
        )
        self._check_cancelled(cancel_check)
        return result

    def _execute_normal_os(
        self,
        action: str,
        arguments: dict[str, Any],
        target_browser: BrowserName,
        cancel_check: Callable[[], bool] | None = None,
    ) -> ActionResult:
        """Execute an action via verified foreground window + OS keyboard shortcuts."""
        if action == "open_search_result":
            raise UnsupportedCapabilityError(
                "open_search_result requires a dedicated Playwright session and is not supported "
                "in normal OS-shortcut mode."
            )

        if action == "type_text":
            # In normal OS-shortcut mode, VoxControl cannot inspect DOM attributes to rule out
            # password/payment fields, so it refuses rather than typing blindly.
            self.verify_foreground_browser(target_browser)
            raise UnsafeFieldError(
                "Cannot reliably verify that the focused field in a normal browser session is "
                "non-sensitive. Refusing type_text; use a dedicated Playwright session or type manually."
            )

        self.verify_foreground_browser(target_browser)

        if action == "new_tab":
            self._input.hotkey("ctrl", "t")
            return ActionResult(True, action, target_browser, "normal", "Opened a new tab.")
        if action == "close_tab":
            self._input.hotkey("ctrl", "w")
            return ActionResult(True, action, target_browser, "normal", "Closed current tab.")
        if action == "switch_tab":
            direction = arguments["direction"]
            if direction == "next":
                self._input.hotkey("ctrl", "tab")
            else:
                self._input.hotkey("ctrl", "shift", "tab")
            return ActionResult(True, action, target_browser, "normal", f"Switched to {direction} tab.")
        if action == "navigate_back":
            self._input.hotkey("alt", "left")
            return ActionResult(True, action, target_browser, "normal", "Navigated back.")
        if action == "navigate_forward":
            self._input.hotkey("alt", "right")
            return ActionResult(True, action, target_browser, "normal", "Navigated forward.")
        if action == "refresh_page":
            self._input.hotkey("ctrl", "r")
            return ActionResult(True, action, target_browser, "normal", "Refreshed the page.")
        if action == "bookmark_page":
            self._input.hotkey("ctrl", "d")
            return ActionResult(True, action, target_browser, "normal", "Triggered bookmark dialog.")
        if action == "scroll_page":
            clicks_map = {"small": 250, "medium": 500, "large": 900}
            clicks = clicks_map[arguments.get("amount", "medium")]
            if arguments["direction"] == "down":
                clicks = -clicks
            self._input.scroll(clicks)
            return ActionResult(True, action, target_browser, "normal", f"Scrolled {arguments['direction']}.")
        if action == "navigate_to":
            url = arguments["url"]
            self._input.hotkey("ctrl", "l")
            time.sleep(0.05)
            self._check_cancelled(cancel_check)
            self._input.write(url)
            self._check_cancelled(cancel_check)
            self._input.press("enter")
            return ActionResult(True, action, target_browser, "normal", f"Navigated to {url}.")
        if action == "search_web":
            url = build_search_url(arguments["query"], arguments.get("engine", "google"))
            self._input.hotkey("ctrl", "l")
            time.sleep(0.05)
            self._check_cancelled(cancel_check)
            self._input.write(url)
            self._check_cancelled(cancel_check)
            self._input.press("enter")
            return ActionResult(
                True,
                action,
                target_browser,
                "normal",
                f"Searched {arguments.get('engine', 'google')} for {arguments['query']!r}.",
            )

        raise UnsupportedCapabilityError(f"Unsupported action in normal mode: {action!r}")

    def _get_playwright_context(self, session: LaunchResult) -> tuple[Any, Callable[[], None]]:
        """Obtain a Playwright BrowserContext for either dedicated Chromium CDP or Firefox."""
        if session.engine_family == "firefox":
            handle = session.session_handle
            if not isinstance(handle, dict) or "context" not in handle:
                raise BrowserActionError("Dedicated Firefox session handle is missing.")
            return handle["context"], (lambda: None)

        if not session.cdp_url:
            raise BrowserActionError("Dedicated Chromium session is missing cdp_url.")
        conn = self._cdp_connector(session.cdp_url)
        pw = conn["playwright"]
        browser = conn["browser"]
        if not browser.contexts:
            pw.stop()
            raise BrowserActionError("No active browser context found over CDP.")
        return browser.contexts[0], pw.stop

    def _execute_dedicated(
        self,
        action: str,
        arguments: dict[str, Any],
        target_browser: BrowserName,
        session: LaunchResult,
        cancel_check: Callable[[], bool] | None = None,
    ) -> ActionResult:
        """Execute an action inside a dedicated Chromium CDP or Playwright-managed Firefox session."""
        context, cleanup = self._get_playwright_context(session)
        try:
            pages = context.pages
            page = pages[-1] if pages else context.new_page()

            self._check_cancelled(cancel_check)

            if action == "new_tab":
                context.new_page()
                return ActionResult(True, action, target_browser, "dedicated", "Opened a new tab.")

            if action == "close_tab":
                page.close()
                return ActionResult(True, action, target_browser, "dedicated", "Closed current tab.")

            if action == "switch_tab":
                if len(pages) <= 1:
                    return ActionResult(True, action, target_browser, "dedicated", "Only one tab is open.")
                idx = pages.index(page)
                offset = 1 if arguments["direction"] == "next" else -1
                target_page = pages[(idx + offset) % len(pages)]
                target_page.bring_to_front()
                return ActionResult(
                    True, action, target_browser, "dedicated", f"Switched to {arguments['direction']} tab."
                )

            if action == "navigate_to":
                page.goto(arguments["url"], timeout=10000)
                return ActionResult(
                    True, action, target_browser, "dedicated", f"Navigated to {arguments['url']}."
                )

            if action == "search_web":
                url = build_search_url(arguments["query"], arguments.get("engine", "google"))
                page.goto(url, timeout=10000)
                return ActionResult(
                    True,
                    action,
                    target_browser,
                    "dedicated",
                    f"Searched {arguments.get('engine', 'google')} for {arguments['query']!r}.",
                )

            if action == "navigate_back":
                page.go_back(timeout=10000)
                return ActionResult(True, action, target_browser, "dedicated", "Navigated back.")

            if action == "navigate_forward":
                page.go_forward(timeout=10000)
                return ActionResult(True, action, target_browser, "dedicated", "Navigated forward.")

            if action == "refresh_page":
                page.reload(timeout=10000)
                return ActionResult(True, action, target_browser, "dedicated", "Refreshed the page.")

            if action == "scroll_page":
                delta_map = {"small": 300, "medium": 650, "large": 1200}
                delta = delta_map[arguments.get("amount", "medium")]
                if arguments["direction"] == "up":
                    delta = -delta
                page.mouse.wheel(0, delta)
                return ActionResult(
                    True, action, target_browser, "dedicated", f"Scrolled {arguments['direction']}."
                )

            if action == "type_text":
                field_meta = page.evaluate(
                    """() => {
                        const el = document.activeElement;
                        if (!el) return { isEditable: false };
                        const tag = (el.tagName || '').toLowerCase();
                        const isEditable = tag === 'input' || tag === 'textarea' || el.isContentEditable;
                        const labels = Array.from(el.labels || [])
                            .map(l => l.innerText || l.textContent || '')
                            .join(' ');
                        const labelledBy = (el.getAttribute('aria-labelledby') || '')
                            .split(/\\s+/)
                            .map(id => {
                                const node = id ? document.getElementById(id) : null;
                                return node ? (node.innerText || node.textContent || '') : '';
                            })
                            .join(' ');
                        return {
                            isEditable,
                            readOnly: Boolean(el.readOnly),
                            disabled: Boolean(el.disabled),
                            type: el.getAttribute('type') || '',
                            name: el.getAttribute('name') || '',
                            id: el.getAttribute('id') || '',
                            autocomplete: el.getAttribute('autocomplete') || '',
                            ariaLabel: el.getAttribute('aria-label') || '',
                            placeholder: el.getAttribute('placeholder') || '',
                            associatedLabels: (labels + ' ' + labelledBy).trim()
                        };
                    }"""
                )
                is_safe, reason = _is_sensitive_dom_field(field_meta)
                if not is_safe:
                    raise UnsafeFieldError(reason)
                self._check_cancelled(cancel_check)
                page.keyboard.type(arguments["text"])
                return ActionResult(
                    True, action, target_browser, "dedicated", "Typed text into verified input field."
                )

            if action == "open_search_result":
                index = arguments["index"]
                locator = page.locator("main a h3, #search a h3, a h3")
                count = locator.count()
                if count < index:
                    raise BrowserActionError(
                        f"Requested search result #{index}, but only {count} result(s) were found."
                    )
                self._check_cancelled(cancel_check)
                locator.nth(index - 1).click(timeout=10000)
                return ActionResult(
                    True, action, target_browser, "dedicated", f"Opened search result #{index}."
                )

            if action == "bookmark_page":
                self.verify_foreground_browser(target_browser)
                self._input.hotkey("ctrl", "d")
                return ActionResult(
                    True, action, target_browser, "dedicated", "Triggered bookmark dialog."
                )

            raise UnsupportedCapabilityError(f"Unsupported action in dedicated mode: {action!r}")
        finally:
            cleanup()
