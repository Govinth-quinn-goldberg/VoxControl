"""Tracks active browser sessions and routes mapped commands to BrowserActions."""

from __future__ import annotations

from typing import Callable

from browsers.browser_actions import ActionResult, BrowserActions
from browsers.browser_detector import BrowserName
from browsers.browser_launcher import BrowserLauncher, LaunchResult, SessionMode
from core.command_mapper import MappedCommand


class BrowserController:
    """Coordinates active browser selection, launching, and action dispatch."""

    def __init__(
        self,
        launcher: BrowserLauncher | None = None,
        actions: BrowserActions | None = None,
        default_session_mode: SessionMode = "normal",
    ) -> None:
        self.launcher = launcher or BrowserLauncher()
        self.actions = actions or BrowserActions()
        self.default_session_mode: SessionMode = default_session_mode
        self.active_browser: BrowserName | None = None
        self.sessions: dict[BrowserName, LaunchResult] = {}

    def set_active_browser(self, browser: BrowserName) -> None:
        """Explicitly set the currently selected browser."""
        self.active_browser = self.launcher.resolve_browser_name(browser)

    def execute_command(
        self,
        command: MappedCommand,
        session_mode: SessionMode | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> ActionResult:
        """Route a validated MappedCommand to BrowserLauncher or BrowserActions."""
        if command.action == "launch_browser":
            mode = session_mode or self.default_session_mode
            launch_res = self.launcher.launch(
                command.arguments["browser"],
                session_mode=mode,
                active_browser=self.active_browser,
            )
            self.active_browser = launch_res.browser
            self.sessions[launch_res.browser] = launch_res
            return ActionResult(
                success=True,
                action="launch_browser",
                browser=launch_res.browser,
                session_mode=launch_res.session_mode,
                message=launch_res.message,
            )

        requested_browser = command.arguments.get("browser", "active")
        target_browser = self.launcher.resolve_browser_name(
            requested_browser, active_browser=self.active_browser
        )
        session = self.sessions.get(target_browser)

        return self.actions.execute(
            action=command.action,
            arguments=command.arguments,
            target_browser=target_browser,
            session=session,
            cancel_check=cancel_check,
        )
