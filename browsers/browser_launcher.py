"""Launches supported browsers in normal or dedicated automation profile mode.

Browser launching is intentionally kept separate from browser action execution.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import socket
import subprocess
import time
from typing import Any, Callable, Literal

import httpx

from browsers.browser_detector import (
    BROWSER_SPECS,
    BrowserDetector,
    BrowserInfo,
    BrowserName,
    EngineFamily,
)

SessionMode = Literal["normal", "dedicated"]
MIN_CDP_PORT = 1024
MAX_CDP_PORT = 65535


class BrowserLauncherError(Exception):
    """Base error for browser launching failures."""


class UnsupportedBrowserError(BrowserLauncherError):
    """Raised when an unknown browser name is requested or active browser is unset."""


class BrowserNotInstalledError(BrowserLauncherError):
    """Raised when the requested browser is not installed on the system."""


class InvalidBrowserExecutableError(BrowserLauncherError):
    """Raised when a detected executable path does not exist or is invalid."""


class InvalidCdpPortError(BrowserLauncherError):
    """Raised when a custom CDP port is not an integer in 1024..65535."""


class DebuggingPortInUseError(BrowserLauncherError):
    """Raised when the required Chromium CDP debugging port is already occupied."""


class BrowserLaunchError(BrowserLauncherError):
    """Raised when launching the browser process or Playwright session fails."""


@dataclass(frozen=True)
class LaunchResult:
    """Result of launching a browser session."""

    browser: BrowserName
    display_name: str
    engine_family: EngineFamily
    session_mode: SessionMode
    executable_path: Path
    pid: int | None = None
    profile_dir: Path | None = None
    cdp_port: int | None = None
    cdp_url: str | None = None
    playwright_managed: bool = False
    supports_dom: bool = False
    message: str = ""
    session_handle: Any = None


def validate_cdp_port(port: Any) -> int:
    """Validate that a CDP port is a non-boolean integer between 1024 and 65535."""
    if isinstance(port, bool) or not isinstance(port, int):
        raise InvalidCdpPortError(
            f"CDP port must be an integer between {MIN_CDP_PORT} and {MAX_CDP_PORT}, got {port!r}."
        )
    if port < MIN_CDP_PORT or port > MAX_CDP_PORT:
        raise InvalidCdpPortError(
            f"CDP port must be between {MIN_CDP_PORT} and {MAX_CDP_PORT}, got {port}."
        )
    return port


def is_port_in_use(port: int) -> bool:
    """Return True if a TCP port on localhost (IPv4 or IPv6) is accepting connections."""
    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as sock:
                sock.settimeout(0.3)
                if sock.connect_ex((host, port)) == 0:
                    return True
        except OSError:
            continue
    return False


def _default_cdp_probe(cdp_url: str) -> dict[str, Any] | None:
    """Query Chromium's /json/version endpoint to verify the CDP session is alive."""
    try:
        response = httpx.get(f"{cdp_url}/json/version", timeout=0.5)
        if response.status_code == 200:
            data = response.json()
            if isinstance(data, dict):
                return data
    except (httpx.HTTPError, ValueError):
        return None
    return None


def _default_popen(cmd: list[str]) -> subprocess.Popen[Any]:
    """Launch a detached browser process on Windows."""
    creation_flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    return subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creation_flags,
    )


def _default_firefox_playwright_launcher(profile_dir: Path) -> Any:
    """Launch an isolated Playwright-managed Firefox persistent context."""
    from playwright.sync_api import sync_playwright

    pw = sync_playwright().start()
    try:
        context = pw.firefox.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=False,
        )
        return {"playwright": pw, "context": context}
    except Exception:
        pw.stop()
        raise


def _terminate_launched_process(proc: Any) -> None:
    """Cleanly terminate only the process launched by VoxControl if still alive."""
    poll_fn = getattr(proc, "poll", None)
    terminate_fn = getattr(proc, "terminate", None)
    if callable(poll_fn) and poll_fn() is not None:
        return
    if callable(terminate_fn):
        try:
            terminate_fn()
        except OSError:
            pass


class BrowserLauncher:
    """Launches Brave, Chrome, Edge, or Firefox in normal or dedicated mode."""

    def __init__(
        self,
        detector: BrowserDetector | None = None,
        profile_root: Path | None = None,
        popen_fn: Callable[[list[str]], Any] | None = None,
        port_in_use_fn: Callable[[int], bool] | None = None,
        cdp_probe_fn: Callable[[str], dict[str, Any] | None] | None = None,
        firefox_session_launcher: Callable[[Path], Any] | None = None,
        cdp_startup_timeout: float = 5.0,
    ) -> None:
        self.detector = detector or BrowserDetector()
        self.profile_root = profile_root or (Path.cwd() / ".voxcontrol_profiles")
        self._popen = popen_fn or _default_popen
        self._port_in_use = port_in_use_fn or is_port_in_use
        self._cdp_probe = cdp_probe_fn or _default_cdp_probe
        self._firefox_launcher = firefox_session_launcher or _default_firefox_playwright_launcher
        self._cdp_startup_timeout = cdp_startup_timeout

    def resolve_browser_name(
        self,
        browser: str,
        active_browser: BrowserName | None = None,
    ) -> BrowserName:
        """Resolve 'active' to the currently selected browser without defaulting to Chrome."""
        normalized = browser.strip().lower()
        if normalized == "active":
            if active_browser is None:
                raise UnsupportedBrowserError(
                    "No active browser is selected. Specify Brave, Chrome, Edge, or Firefox."
                )
            normalized = active_browser

        if normalized not in BROWSER_SPECS:
            raise UnsupportedBrowserError(
                f"Unsupported browser {browser!r}. Supported: brave, chrome, edge, firefox."
            )
        return normalized  # type: ignore[return-value]

    def _get_validated_info(self, browser_name: BrowserName) -> BrowserInfo:
        """Ensure the browser is installed and its executable path is valid."""
        info = self.detector.detect_browser(browser_name)
        if not info.installed or info.executable_path is None:
            raise BrowserNotInstalledError(
                info.error or f"{info.display_name} is not installed on this system."
            )
        if not info.executable_path.is_file():
            raise InvalidBrowserExecutableError(
                f"Invalid executable path for {info.display_name}: {info.executable_path}"
            )
        return info

    def launch(
        self,
        browser: str,
        session_mode: SessionMode = "normal",
        active_browser: BrowserName | None = None,
        cdp_port: int | None = None,
    ) -> LaunchResult:
        """Launch a browser in either 'normal' (OS-shortcut) or 'dedicated' (DOM) mode."""
        browser_name = self.resolve_browser_name(browser, active_browser=active_browser)
        info = self._get_validated_info(browser_name)
        assert info.executable_path is not None

        if session_mode == "normal":
            return self._launch_normal(info)
        if session_mode == "dedicated":
            return self._launch_dedicated(info, cdp_port=cdp_port)
        raise ValueError(f"Unsupported session_mode: {session_mode!r}")

    def _launch_normal(self, info: BrowserInfo) -> LaunchResult:
        """Launch a normal user browser session (OS-shortcut control only, no DOM)."""
        assert info.executable_path is not None
        try:
            proc = self._popen([str(info.executable_path)])
        except OSError as exc:
            raise BrowserLaunchError(
                f"Failed to launch {info.display_name}: {exc}"
            ) from exc

        return LaunchResult(
            browser=info.name,
            display_name=info.display_name,
            engine_family=info.engine_family,
            session_mode="normal",
            executable_path=info.executable_path,
            pid=getattr(proc, "pid", None),
            supports_dom=False,
            message=f"Launched {info.display_name} in normal user session mode (OS shortcuts only).",
        )

    def _verify_cdp_ownership(self, proc: Any, cdp_url: str, display_name: str) -> None:
        """Verify the newly launched Chromium process owns the CDP endpoint."""
        deadline = time.monotonic() + self._cdp_startup_timeout
        poll_fn = getattr(proc, "poll", None)

        while True:
            if callable(poll_fn) and poll_fn() is not None:
                raise BrowserLaunchError(
                    f"{display_name} exited before its dedicated CDP endpoint became ready."
                )

            version_info = self._cdp_probe(cdp_url)
            if isinstance(version_info, dict) and version_info.get("webSocketDebuggerUrl"):
                if callable(poll_fn) and poll_fn() is not None:
                    raise BrowserLaunchError(
                        f"{display_name} process terminated; refusing to attach to an external endpoint."
                    )
                return

            if time.monotonic() >= deadline:
                _terminate_launched_process(proc)
                raise BrowserLaunchError(
                    f"Timed out verifying dedicated CDP endpoint for {display_name} at {cdp_url}."
                )
            time.sleep(0.1)

    def _launch_dedicated(self, info: BrowserInfo, cdp_port: int | None = None) -> LaunchResult:
        """Launch an isolated automation session without touching user profile data."""
        assert info.executable_path is not None
        profile_dir = (self.profile_root / info.name).resolve()
        profile_dir.mkdir(parents=True, exist_ok=True)

        if info.engine_family == "chromium":
            spec = BROWSER_SPECS[info.name]
            raw_port = cdp_port if cdp_port is not None else spec.default_cdp_port
            port = validate_cdp_port(raw_port)

            if self._port_in_use(port):
                raise DebuggingPortInUseError(
                    f"Cannot launch dedicated {info.display_name}: CDP port {port} is already in use."
                )

            cmd = [
                str(info.executable_path),
                f"--user-data-dir={profile_dir}",
                f"--remote-debugging-port={port}",
                "--no-first-run",
                "--no-default-browser-check",
            ]
            try:
                proc = self._popen(cmd)
            except OSError as exc:
                raise BrowserLaunchError(
                    f"Failed to launch dedicated {info.display_name}: {exc}"
                ) from exc

            cdp_url = f"http://127.0.0.1:{port}"
            try:
                self._verify_cdp_ownership(proc, cdp_url, info.display_name)
            except Exception:
                _terminate_launched_process(proc)
                raise

            return LaunchResult(
                browser=info.name,
                display_name=info.display_name,
                engine_family=info.engine_family,
                session_mode="dedicated",
                executable_path=info.executable_path,
                pid=getattr(proc, "pid", None),
                profile_dir=profile_dir,
                cdp_port=port,
                cdp_url=cdp_url,
                playwright_managed=False,
                supports_dom=True,
                message=(
                    f"Launched dedicated {info.display_name} session with isolated profile "
                    f"and CDP port {port}."
                ),
            )

        # Firefox uses a Playwright-managed isolated session (not the existing Firefox session)
        try:
            handle = self._firefox_launcher(profile_dir)
        except Exception as exc:
            raise BrowserLaunchError(
                f"Failed to start Playwright-managed isolated Firefox session: {exc}"
            ) from exc

        return LaunchResult(
            browser=info.name,
            display_name=info.display_name,
            engine_family=info.engine_family,
            session_mode="dedicated",
            executable_path=info.executable_path,
            profile_dir=profile_dir,
            cdp_port=None,
            cdp_url=None,
            playwright_managed=True,
            supports_dom=True,
            message=(
                "Started Playwright-managed isolated Firefox session "
                "(separate from your existing Firefox session)."
            ),
            session_handle=handle,
        )
