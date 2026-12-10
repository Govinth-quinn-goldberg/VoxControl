"""Tracks active browser/profile selections and routes mapped commands."""

from __future__ import annotations

from typing import Callable

from browsers.browser_actions import ActionResult, BrowserActionError, BrowserActions
from browsers.browser_detector import BROWSER_SPECS, BrowserName, BrowserProfileInfo
from browsers.browser_launcher import BrowserLauncher, LaunchResult
from core.command_mapper import MappedCommand


class BrowserController:
    """Coordinates active browser/profile selection, launching, and action dispatch."""

    def __init__(
        self,
        launcher: BrowserLauncher | None = None,
        actions: BrowserActions | None = None,
    ) -> None:
        self.launcher = launcher or BrowserLauncher()
        self.actions = actions or BrowserActions()
        self.active_browser: BrowserName | None = None
        self.active_profile: BrowserProfileInfo | None = None
        self.sessions: dict[BrowserName, LaunchResult] = {}

    def set_active_browser(self, browser: BrowserName) -> None:
        """Explicitly set the currently selected browser."""
        self.active_browser = self.launcher.resolve_browser_name(browser)

    def set_active_profile(self, profile: BrowserProfileInfo | None) -> None:
        """Explicitly set the selected profile for the active browser."""
        self.active_profile = profile

    def close_all_sessions(self) -> None:
        """Clear tracked session references."""
        self.actions.close_all_sessions()
        self.sessions.clear()

    def execute_command(
        self,
        command: MappedCommand,
        cancel_check: Callable[[], bool] | None = None,
    ) -> ActionResult:
        """Route a validated MappedCommand to BrowserLauncher or BrowserActions."""
        if command.action == "launch_browser":
            target = self.launcher.resolve_browser_name(
                command.arguments["browser"], active_browser=self.active_browser
            )
            requested_profile_str = command.arguments.get("profile")
            profile_to_use: BrowserProfileInfo | None = None

            if requested_profile_str:
                profiles = self.launcher.detector.list_profiles(
                    target, voxcontrol_profile_root=self.launcher.profile_root
                )
                profile_to_use = self.launcher.detector.resolve_profile(
                    profiles, requested_profile_str
                )
                if profile_to_use is None:
                    available = ", ".join(p.display_name for p in profiles) if profiles else "none"
                    raise BrowserActionError(
                        f"Profile {requested_profile_str!r} was not found for {target}. "
                        f"Available profiles: {available}"
                    )
            elif self.active_profile is not None and self.active_profile.browser == target:
                profile_to_use = self.active_profile

            launch_res = self.launcher.launch(
                target,
                active_browser=self.active_browser,
                profile=profile_to_use,
            )
            self.active_browser = launch_res.browser
            self.sessions[launch_res.browser] = launch_res
            self.actions.attach_session(launch_res)
            return ActionResult(
                success=True,
                action="launch_browser",
                browser=launch_res.browser,
                profile_name=launch_res.profile_name,
                message=launch_res.message,
            )

        requested_browser = command.arguments.get("browser", "active")
        target_browser = self.launcher.resolve_browser_name(
            requested_browser, active_browser=self.active_browser
        )
        session = self.sessions.get(target_browser)
        if session is None:
            # Auto-discover an already-open window for the selected browser if present
            win = self.launcher.ensure_active_window(
                target_browser, active_browser=self.active_browser
            )
            info = self.launcher.detector.detect_browser(target_browser)
            spec = BROWSER_SPECS[target_browser]
            profile_label = (
                self.active_profile.display_name
                if self.active_profile and self.active_profile.browser == target_browser
                else "Active Window"
            )
            profile_dir = (
                self.active_profile.profile_dir
                if self.active_profile and self.active_profile.browser == target_browser
                else (self.launcher.profile_root / target_browser)
            )
            session = LaunchResult(
                browser=target_browser,
                display_name=spec.display_name,
                engine_family=spec.engine_family,
                executable_path=info.executable_path or spec.executable_name,  # type: ignore[arg-type]
                profile_name=profile_label,
                profile_dir=profile_dir,
                pid=win.pid,
                hwnd=win.hwnd,
                message=f"Using active {spec.display_name} window.",
            )
            self.sessions[target_browser] = session

        return self.actions.execute(
            action=command.action,
            arguments=command.arguments,
            target_browser=target_browser,
            session=session,
            cancel_check=cancel_check,
        )
