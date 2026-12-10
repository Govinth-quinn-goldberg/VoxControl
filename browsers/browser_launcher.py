"""Unified Windows browser launcher for Brave, Chrome, Edge, and Firefox.

Uses subprocess.Popen (never shell=True) and Windows window activation/foreground
verification (pywin32) without requiring CDP or Playwright.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import subprocess
import time
from typing import Any, Callable

from browsers.browser_detector import (
    BROWSER_SPECS,
    BrowserDetector,
    BrowserInfo,
    BrowserName,
    BrowserProfileInfo,
    EngineFamily,
)
from browsers.windows_automation import (
    DesktopAutomationError,
    WindowInfo,
    activate_window,
    find_browser_windows,
    wait_for_browser_window,
)


class BrowserLauncherError(Exception):
    """Base error for browser launching failures."""


class UnsupportedBrowserError(BrowserLauncherError):
    """Raised when an unknown browser name is requested or active browser is unset."""


class BrowserNotInstalledError(BrowserLauncherError):
    """Raised when the requested browser is not installed on the system."""


class InvalidBrowserExecutableError(BrowserLauncherError):
    """Raised when a detected executable path does not exist or is invalid."""


class ProfileLockedError(BrowserLauncherError):
    """Raised when an existing browser profile is locked and cannot safely be opened."""


class BrowserLaunchError(BrowserLauncherError):
    """Raised when launching, finding, or activating the browser window fails."""


@dataclass(frozen=True)
class LaunchResult:
    """Result of launching or activating a Windows browser window."""

    browser: BrowserName
    display_name: str
    engine_family: EngineFamily
    executable_path: Path
    profile_name: str
    profile_dir: Path
    pid: int | None = None
    hwnd: int | None = None
    cdp_port: int | None = None
    cdp_url: str | None = None
    playwright_managed: bool = False
    supports_dom: bool = False
    message: str = ""


def _default_popen(cmd: list[str]) -> subprocess.Popen[Any]:
    """Launch a detached browser process on Windows without a shell."""
    creation_flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    return subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creation_flags,
        shell=False,
    )


class BrowserLauncher:
    """Launches or activates Brave, Chrome, Edge, and Firefox windows safely."""

    def __init__(
        self,
        detector: BrowserDetector | None = None,
        profile_root: Path | None = None,
        popen_fn: Callable[[list[str]], subprocess.Popen[Any]] | None = None,
        find_windows_fn: Callable[..., list[WindowInfo]] | None = None,
        wait_window_fn: Callable[..., WindowInfo] | None = None,
        activate_window_fn: Callable[..., WindowInfo] | None = None,
    ) -> None:
        self.detector = detector or BrowserDetector()
        self.profile_root = profile_root or (Path.cwd() / ".voxcontrol_profiles")
        self._popen = popen_fn or _default_popen
        self._find_windows = find_windows_fn or find_browser_windows
        self._wait_window = wait_window_fn or wait_for_browser_window
        self._activate_window = activate_window_fn or activate_window
        self._launched_processes: dict[BrowserName, subprocess.Popen[Any]] = {}
        self._active_profile_ids: dict[BrowserName, str] = {}

    def resolve_browser_name(
        self,
        browser: str,
        active_browser: BrowserName | None = None,
    ) -> BrowserName:
        """Resolve 'active' or a concrete browser name without defaulting to Chrome."""
        normalized = (browser or "").strip().lower()
        if normalized == "active":
            if active_browser is None:
                raise UnsupportedBrowserError(
                    "No browser is currently selected. Please select a browser or name one."
                )
            return active_browser
        if normalized not in BROWSER_SPECS:
            raise UnsupportedBrowserError(
                f"Unsupported browser: {browser!r}. Supported: brave, chrome, edge, firefox."
            )
        return normalized  # type: ignore[return-value]

    def _validate_executable(self, info: BrowserInfo) -> Path:
        if not info.installed or info.executable_path is None:
            raise BrowserNotInstalledError(
                f"{info.display_name} is not installed or could not be detected on this PC."
            )
        exe = info.executable_path
        if not exe.exists() or not exe.is_file():
            raise InvalidBrowserExecutableError(
                f"Detected {info.display_name} executable does not exist: {exe}"
            )
        expected_name = BROWSER_SPECS[info.name].executable_name.lower()
        if exe.name.lower() != expected_name:
            raise InvalidBrowserExecutableError(
                f"Unexpected executable name for {info.display_name}: {exe.name}"
            )
        return exe

    def _build_launch_command(
        self,
        target: BrowserName,
        exe: Path,
        profile: BrowserProfileInfo,
    ) -> list[str]:
        spec = BROWSER_SPECS[target]
        if spec.engine_family == "chromium":
            if profile.profile_type == "existing":
                cmd = [str(exe)]
                if profile.profile_directory:
                    cmd.append(f"--profile-directory={profile.profile_directory}")
                cmd.extend(["--force-renderer-accessibility", "--new-window"])
                return cmd
            return [
                str(exe),
                f"--user-data-dir={profile.profile_dir}",
                "--force-renderer-accessibility",
                "--no-first-run",
                "--no-default-browser-check",
                "--new-window",
            ]

        # Firefox
        if profile.profile_type == "existing":
            return [str(exe), "-P", profile.profile_name]
        return [str(exe), "-no-remote", "-allow-downgrade", "-profile", str(profile.profile_dir)]

    def launch(
        self,
        browser: str,
        active_browser: BrowserName | None = None,
        profile: BrowserProfileInfo | None = None,
        startup_timeout: float = 12.0,
    ) -> LaunchResult:
        """Launch or activate the requested browser and verify it is in the foreground."""
        target = self.resolve_browser_name(browser, active_browser=active_browser)
        spec = BROWSER_SPECS[target]
        info = self.detector.detect_browser(target)
        exe = self._validate_executable(info)

        if profile is None:
            profiles = self.detector.list_profiles(target, voxcontrol_profile_root=self.profile_root)
            profile = next((p for p in profiles if p.profile_type == "voxcontrol"), profiles[0])

        if profile.profile_type == "voxcontrol":
            profile.profile_dir.mkdir(parents=True, exist_ok=True)

        # Check if this browser already has a visible window open
        existing_windows = self._find_windows(spec.executable_name)

        # Firefox existing profile lock check
        if spec.engine_family == "firefox" and profile.profile_type == "existing":
            lock_file = profile.profile_dir / "parent.lock"
            if lock_file.exists():
                if existing_windows and self._active_profile_ids.get(target) in (None, profile.profile_id):
                    # Activate the already-running Firefox window instead of failing or duplicating
                    fg = self._activate_window(existing_windows[0].hwnd, spec.executable_name)
                    self._active_profile_ids[target] = profile.profile_id
                    return LaunchResult(
                        browser=target,
                        display_name=spec.display_name,
                        engine_family=spec.engine_family,
                        executable_path=exe,
                        profile_name=profile.display_name,
                        profile_dir=profile.profile_dir,
                        pid=fg.pid,
                        hwnd=fg.hwnd,
                        message=f"Activated running {spec.display_name} window ({profile.display_name}).",
                    )
                raise ProfileLockedError(
                    f"Existing Firefox profile ({profile.display_name}) is locked (parent.lock present). "
                    "Close Firefox first or select 'VoxControl Isolated (default)'."
                )

        # Avoid duplicate launches if the browser is already open with the same profile
        if existing_windows and self._active_profile_ids.get(target) in (None, profile.profile_id):
            if profile.profile_type == "existing" or target in self._launched_processes:
                fg = self._activate_window(existing_windows[0].hwnd, spec.executable_name)
                self._active_profile_ids[target] = profile.profile_id
                return LaunchResult(
                    browser=target,
                    display_name=spec.display_name,
                    engine_family=spec.engine_family,
                    executable_path=exe,
                    profile_name=profile.display_name,
                    profile_dir=profile.profile_dir,
                    pid=fg.pid,
                    hwnd=fg.hwnd,
                    message=f"Activated existing {spec.display_name} window ({profile.display_name}).",
                )

        exclude_hwnds = (
            {w.hwnd for w in existing_windows}
            if profile.profile_type == "voxcontrol" and existing_windows
            else set()
        )
        cmd = self._build_launch_command(target, exe, profile)
        try:
            proc = self._popen(cmd)
        except OSError as exc:
            raise BrowserLaunchError(f"Failed to start {spec.display_name}: {exc}") from exc

        # Briefly check for immediate non-zero exit (Chromium exits 0 when delegating to an open instance)
        time.sleep(0.3)
        exit_code = proc.poll()
        if exit_code is not None and exit_code != 0:
            raise BrowserLaunchError(
                f"{spec.display_name} exited immediately with code {exit_code}."
            )

        self._launched_processes[target] = proc

        try:
            if exclude_hwnds and exit_code is None:
                win = self._wait_window(
                    spec.executable_name,
                    preferred_pid=proc.pid,
                    timeout=startup_timeout,
                    exclude_hwnds=exclude_hwnds,
                )
            else:
                win = self._wait_window(
                    spec.executable_name,
                    preferred_pid=proc.pid if exit_code is None else None,
                    timeout=startup_timeout,
                )
            if spec.engine_family == "firefox" and exit_code is None:
                # Firefox may swap its initial window during cold startup; re-acquire main window
                time.sleep(0.6)
                settled = self._find_windows(spec.executable_name, preferred_pid=proc.pid)
                filtered_settled = [w for w in settled if w.hwnd not in exclude_hwnds]
                if filtered_settled:
                    win = filtered_settled[0]
                elif settled:
                    win = settled[0]
            fg = self._activate_window(win.hwnd, spec.executable_name)
        except DesktopAutomationError as exc:
            raise BrowserLaunchError(
                f"{spec.display_name} started, but its window could not be verified in foreground: {exc}"
            ) from exc

        self._active_profile_ids[target] = profile.profile_id
        return LaunchResult(
            browser=target,
            display_name=spec.display_name,
            engine_family=spec.engine_family,
            executable_path=exe,
            profile_name=profile.display_name,
            profile_dir=profile.profile_dir,
            pid=fg.pid,
            hwnd=fg.hwnd,
            message=f"Launched and verified {spec.display_name} ({profile.display_name}) in foreground.",
        )

    def ensure_active_window(
        self,
        browser: str,
        active_browser: BrowserName | None = None,
    ) -> WindowInfo:
        """Find, activate, and verify a visible window for the requested browser."""
        target = self.resolve_browser_name(browser, active_browser=active_browser)
        spec = BROWSER_SPECS[target]
        windows = self._find_windows(spec.executable_name)
        if not windows:
            raise BrowserLaunchError(
                f"No open window found for {spec.display_name}. Say 'Open {spec.display_name}' first."
            )
        try:
            return self._activate_window(windows[0].hwnd, spec.executable_name)
        except DesktopAutomationError as exc:
            raise BrowserLaunchError(str(exc)) from exc
