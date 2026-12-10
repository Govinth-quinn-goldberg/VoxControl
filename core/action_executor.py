"""Centralized action executor with Stop/cancellation and graceful error handling."""

from __future__ import annotations

from dataclasses import dataclass
import threading
import time
from typing import Any, Callable

from ai.response_validator import ActionPlan, MultiStepPlan
from browsers.browser_actions import BrowserActionCancelledError, BrowserActionError
from browsers.browser_controller import BrowserController
from browsers.browser_launcher import BrowserLauncherError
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
    profile_name: str | None = None
    error_type: str | None = None


@dataclass(frozen=True)
class StepExecutionResult:
    """Result for a single step inside a MultiStepPlan."""

    step_index: int
    total_steps: int
    action: str
    arguments: dict[str, Any]
    result: ExecutionResult


@dataclass(frozen=True)
class MultiStepExecutionResult:
    """Aggregated result of executing a MultiStepPlan sequentially."""

    success: bool
    status: str  # "success" | "partial_failure" | "error" | "cancelled"
    message: str
    step_results: tuple[StepExecutionResult, ...]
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
                profile_name=result.profile_name,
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

    def execute_plan(
        self,
        plan: MultiStepPlan,
        progress_callback: Callable[[int, int, ActionPlan, ExecutionResult | None], None] | None = None,
        plan_timeout_seconds: float = 120.0,
    ) -> MultiStepExecutionResult:
        """Execute a validated MultiStepPlan sequentially, stopping on failure or cancellation."""
        if not isinstance(plan, MultiStepPlan):
            return MultiStepExecutionResult(
                success=False,
                status="error",
                message="execute_plan requires a validated MultiStepPlan.",
                step_results=(),
                error_type="CommandMappingError",
            )

        total = len(plan.steps)
        results: list[StepExecutionResult] = []
        deadline = time.monotonic() + plan_timeout_seconds

        for idx, step in enumerate(plan.steps, start=1):
            if self._stop_event.is_set():
                return MultiStepExecutionResult(
                    success=False,
                    status="cancelled",
                    message=f"Stopped before step {idx}/{total} ({step.action}).",
                    step_results=tuple(results),
                    error_type="ActionCancelledError",
                )

            if time.monotonic() > deadline:
                return MultiStepExecutionResult(
                    success=False,
                    status="partial_failure" if results else "error",
                    message=f"Multi-step plan timed out before step {idx}/{total} ({step.action}).",
                    step_results=tuple(results),
                    error_type="TimeoutError",
                )

            if progress_callback:
                progress_callback(idx, total, step, None)

            step_res = self.execute(step)
            results.append(
                StepExecutionResult(
                    step_index=idx,
                    total_steps=total,
                    action=step.action,
                    arguments=step.arguments,
                    result=step_res,
                )
            )
            if progress_callback:
                progress_callback(idx, total, step, step_res)

            if step_res.status == "cancelled" or self._stop_event.is_set():
                return MultiStepExecutionResult(
                    success=False,
                    status="cancelled",
                    message=f"Stopped during step {idx}/{total} ({step.action}).",
                    step_results=tuple(results),
                    error_type="ActionCancelledError",
                )

            if not step_res.success:
                completed_ok = sum(1 for r in results if r.result.success)
                status = "partial_failure" if completed_ok > 0 else "error"
                return MultiStepExecutionResult(
                    success=False,
                    status=status,
                    message=f"Step {idx}/{total} ({step.action}) failed: {step_res.message}",
                    step_results=tuple(results),
                    error_type=step_res.error_type,
                )

        return MultiStepExecutionResult(
            success=True,
            status="success",
            message=f"Completed all {total} step(s).",
            step_results=tuple(results),
        )
