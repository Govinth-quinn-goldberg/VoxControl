"""Windows desktop window detection, activation, foreground verification, and keyboard automation."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import time
from typing import Callable

import pyautogui
import win32clipboard
import win32con
import win32gui
import win32process

pyautogui.FAILSAFE = False

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32 = ctypes.WinDLL("user32", use_last_error=True)

_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL
_kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
_kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL


class DesktopAutomationError(Exception):
    """Base error for Windows desktop automation failures."""


class WindowNotFoundError(DesktopAutomationError):
    """Raised when no visible window is found for the target browser."""


class WindowActivationError(DesktopAutomationError):
    """Raised when activating/focusing the browser window fails."""


class ForegroundVerificationError(DesktopAutomationError):
    """Raised when the foreground window does not belong to the expected browser."""


@dataclass(frozen=True)
class WindowInfo:
    """Metadata for a top-level Windows application window."""

    hwnd: int
    pid: int
    executable_name: str
    title: str
    is_minimized: bool = False


def get_process_executable_name(pid: int) -> str | None:
    """Return the lowercase executable basename (e.g. 'chrome.exe') for a PID."""
    if not pid or pid <= 0:
        return None
    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        buf_size = wintypes.DWORD(512)
        buf = ctypes.create_unicode_buffer(buf_size.value)
        if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_size)):
            full_path = buf.value
            if full_path:
                return full_path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    finally:
        _kernel32.CloseHandle(handle)
    return None


def is_process_running(executable_name: str) -> bool:
    """Return True if any visible browser window or process exists for executable_name."""
    return bool(find_browser_windows(executable_name))


def find_browser_windows(
    executable_name: str,
    preferred_pid: int | None = None,
) -> list[WindowInfo]:
    """Return visible top-level windows belonging to executable_name."""
    target_exe = executable_name.strip().lower()
    matches: list[WindowInfo] = []

    def _enum_cb(hwnd: int, _extra: object) -> bool:
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            if win32gui.GetWindow(hwnd, win32con.GW_OWNER) != 0:
                return True
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            if not title:
                return True
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            exe = get_process_executable_name(pid)
            if exe and exe.lower() == target_exe:
                matches.append(
                    WindowInfo(
                        hwnd=hwnd,
                        pid=pid,
                        executable_name=exe.lower(),
                        title=title,
                        is_minimized=bool(win32gui.IsIconic(hwnd)),
                    )
                )
        except Exception:
            pass
        return True

    win32gui.EnumWindows(_enum_cb, None)

    def _sort_key(win: WindowInfo) -> tuple[int, int]:
        pid_rank = 0 if (preferred_pid is not None and win.pid == preferred_pid) else 1
        min_rank = 1 if win.is_minimized else 0
        return (pid_rank, min_rank)

    matches.sort(key=_sort_key)
    return matches


def get_foreground_window_info() -> WindowInfo | None:
    """Return WindowInfo for the current Windows foreground window, or None."""
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd:
        return None
    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        exe = get_process_executable_name(pid) or ""
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        return WindowInfo(
            hwnd=hwnd,
            pid=pid,
            executable_name=exe.lower(),
            title=title,
            is_minimized=bool(win32gui.IsIconic(hwnd)),
        )
    except Exception:
        return None


def verify_foreground(expected_exe: str) -> WindowInfo:
    """Verify the current foreground window belongs to expected_exe."""
    target_exe = expected_exe.strip().lower()
    fg = get_foreground_window_info()
    if fg is None or not fg.executable_name:
        raise ForegroundVerificationError(
            f"Expected {target_exe} in foreground, but no active foreground window was detected. "
            "Refusing to send keystrokes."
        )
    if fg.executable_name.lower() != target_exe:
        raise ForegroundVerificationError(
            f"Expected {target_exe} in foreground, but found {fg.executable_name} "
            f"({fg.title or 'untitled'}). Refusing to send keystrokes."
        )
    return fg


def activate_window(
    hwnd: int,
    expected_exe: str,
    retries: int = 4,
    settle_seconds: float = 0.35,
) -> WindowInfo:
    """Bring hwnd to the foreground and verify expected_exe is active."""
    target_exe = expected_exe.strip().lower()
    last_error: str = ""

    for attempt in range(retries):
        try:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            else:
                win32gui.ShowWindow(hwnd, win32con.SW_SHOW)

            fg_hwnd = win32gui.GetForegroundWindow()
            cur_tid = _kernel32.GetCurrentThreadId()
            fg_tid = win32process.GetWindowThreadProcessId(fg_hwnd)[0] if fg_hwnd else 0

            attached = False
            if fg_tid and fg_tid != cur_tid:
                try:
                    attached = bool(_user32.AttachThreadInput(fg_tid, cur_tid, True))
                except Exception:
                    attached = False
            try:
                try:
                    _user32.AllowSetForegroundWindow(-1)
                except Exception:
                    pass
                try:
                    win32gui.BringWindowToTop(hwnd)
                except Exception:
                    pass
                try:
                    win32gui.SetForegroundWindow(hwnd)
                except Exception:
                    # Windows focus-lock fallback: brief ALT key event
                    _user32.keybd_event(0x12, 0, 0, 0)
                    _user32.keybd_event(0x12, 0, 2, 0)
                    win32gui.SetForegroundWindow(hwnd)
            finally:
                if attached:
                    try:
                        _user32.AttachThreadInput(fg_tid, cur_tid, False)
                    except Exception:
                        pass
        except Exception as exc:
            last_error = str(exc)

        time.sleep(settle_seconds)
        fg = get_foreground_window_info()
        if fg is not None and fg.executable_name.lower() == target_exe:
            time.sleep(0.05)
            fg2 = get_foreground_window_info()
            if fg2 is not None and fg2.executable_name.lower() == target_exe:
                return fg2
            fg = fg2
        if fg is not None:
            last_error = f"Foreground is {fg.executable_name} ({fg.title})"
        else:
            last_error = "No foreground window detected"

    raise WindowActivationError(
        f"Failed to activate {target_exe} window in foreground ({last_error})."
    )


def wait_for_browser_window(
    executable_name: str,
    preferred_pid: int | None = None,
    timeout: float = 12.0,
    poll_interval: float = 0.25,
    cancel_check: Callable[[], bool] | None = None,
    exclude_hwnds: set[int] | None = None,
) -> WindowInfo:
    """Wait until a visible window for executable_name appears."""
    deadline = time.monotonic() + timeout
    excluded = exclude_hwnds or set()
    while time.monotonic() < deadline:
        if cancel_check is not None and cancel_check():
            raise DesktopAutomationError("Cancelled while waiting for browser window.")
        windows = find_browser_windows(executable_name, preferred_pid=preferred_pid)
        filtered = [w for w in windows if w.hwnd not in excluded]
        if filtered:
            return filtered[0]
        if not excluded and windows:
            return windows[0]
        time.sleep(poll_interval)
    raise WindowNotFoundError(
        f"Timed out waiting for a visible {executable_name} window to appear."
    )


def _clipboard_paste_text(text: str) -> bool:
    """Copy text to Windows clipboard and paste with Ctrl+V, restoring previous text."""
    previous_text: str | None = None
    try:
        win32clipboard.OpenClipboard()
        try:
            if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                val = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
                if isinstance(val, str):
                    previous_text = val
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
        finally:
            win32clipboard.CloseClipboard()
    except Exception:
        return False

    time.sleep(0.05)
    pyautogui.hotkey("ctrl", "v")
    time.sleep(0.08)

    if previous_text is not None:
        try:
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, previous_text)
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            pass
    return True


def enter_text_preserving_safety(text: str) -> None:
    """Enter text via clipboard paste (safe for URLs/Unicode) with pyautogui fallback."""
    if not _clipboard_paste_text(text):
        pyautogui.write(text, interval=0.01)


def enter_url_and_submit(url: str, expected_exe: str) -> WindowInfo:
    """Focus address bar with Ctrl+L, enter URL, press Enter, and return active WindowInfo."""
    verify_foreground(expected_exe)
    pyautogui.hotkey("ctrl", "l")
    time.sleep(0.18)
    verify_foreground(expected_exe)
    enter_text_preserving_safety(url)
    time.sleep(0.08)
    verify_foreground(expected_exe)
    pyautogui.press("enter")
    time.sleep(0.35)
    return verify_foreground(expected_exe)


def send_hotkey(expected_exe: str, *keys: str) -> WindowInfo:
    """Verify foreground browser and send a keyboard shortcut."""
    fg = verify_foreground(expected_exe)
    pyautogui.hotkey(*keys)
    return fg


def press_key(expected_exe: str, key: str) -> WindowInfo:
    """Verify foreground browser and press a single key."""
    fg = verify_foreground(expected_exe)
    pyautogui.press(key)
    return fg


def type_text_desktop(expected_exe: str, text: str) -> WindowInfo:
    """Verify foreground browser and enter text."""
    fg = verify_foreground(expected_exe)
    enter_text_preserving_safety(text)
    return fg


def scroll_desktop(expected_exe: str, clicks: int) -> WindowInfo:
    """Verify foreground browser and scroll vertically."""
    fg = verify_foreground(expected_exe)
    pyautogui.scroll(clicks)
    return fg
