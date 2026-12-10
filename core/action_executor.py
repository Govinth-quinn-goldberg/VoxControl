"""Centralized action executor with Stop/cancellation and graceful error handling."""

from __future__ import annotations

from dataclasses import dataclass
import threading
from typing import Any

from ai.response_validator import ActionPlan
from browsers.browser_actions import BrowserActionCancelledError, BrowserActionError
from browsers.browser_controller import BrowserController
from browsers.browser_launcher import BrowserLauncherError, SessionMode
from core.command_mapper import CommandMapper, CommandMappingError


class ActionCancelledError(Exception):
    """Raised when an ongoing or queued action is cancelled via Stop."""


@dataclass(frozen=True)
class ExecutionResult:
    """User-facing result of executing a validated ActionPlan."""

    success: bool
    status: str
    action: str | None
    message: str
    browser: str | None = None
    session_mode: str | None = None
    error_type: str | None = None


class ActionExecutor:
    """Executes mapped browser operations safely with Stop cancellation support."""

    def __init__(
        self,
        controller: BrowserController | None = None,
        mapper: CommandMapper | None = None,
    ) -> None:
        self.controller = controller or BrowserController()
        self.mapper = mapper or CommandMapper()
        self._stop_event = threading.Event()

    def request_stop(self) -> None:
        """Signal any pending or running action to stop."""
        self._stop_event.set()

    def reset_stop(self) -> None:
        """Clear the stop signal before starting a new action."""
        self._stop_event.clear()

    @property
    def is_stopped(self) -> bool:
        """Return True if a stop has been requested."""
        return self._stop_event.is_set()

    def execute(
        self,
        plan: ActionPlan | Any,
        session_mode: SessionMode | None = None,
    ) -> ExecutionResult:
        """Map and execute a validated ActionPlan, returning a structured ExecutionResult."""
        if self._stop_event.is_set():
            return ExecutionResult(
                success=False,
                status="cancelled",
                action=getattr(plan, "action", None),
                message="Execution stopped by user.",
                error_type="ActionCancelledError",
            )

        try:
            mapped = self.mapper.map_action(plan)
            result = self.controller.execute_command(
                mapped,
                session_mode=session_mode,
                cancel_check=self._stop_event.is_set,
            )
            if self._stop_event.is_set():
                return ExecutionResult(
                    success=False,
                    status="cancelled",
                    action=result.action,
                    message="Execution stopped by user.",
                    error_type="ActionCancelledError",
                )
            return ExecutionResult(
                success=result.success,
                status="success",
                action=result.action,
                message=result.message,
                browser=result.browser,
                session_mode=result.session_mode,
            )
        except BrowserActionCancelledError as exc:
            return ExecutionResult(
                success=False,
                status="cancelled",
                action=getattr(plan, "action", None),
                message=str(exc),
                error_type="ActionCancelledError",
            )
        except (CommandMappingError, BrowserActionError, BrowserLauncherError) as exc:
            return ExecutionResult(
                success=False,
                status="error",
                action=getattr(plan, "action", None),
                message=str(exc),
                error_type=type(exc).__name__,
            )
        except Exception as exc:
            return ExecutionResult(
                success=False,
                status="error",
                action=getattr(plan, "action", None),
                message=f"Unexpected execution error: {exc}",
                error_type=type(exc).__name__,
            )
