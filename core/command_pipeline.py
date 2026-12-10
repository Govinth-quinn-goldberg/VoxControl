"""End-to-end text command pipeline: text -> Ollama -> validation -> mapping -> browser execution."""

from __future__ import annotations

from dataclasses import dataclass
import sys
import time
from typing import Callable

from ai.intent_interpreter import BrowserContext, IntentInterpreter
from ai.ollama_client import OllamaError
from ai.response_validator import (
    ActionPlan,
    ClarificationRequest,
    InterpretationResult,
    MultiStepPlan,
    ResponseValidationError,
    UnsupportedRequest,
)
from browsers.browser_controller import BrowserController
from core.action_executor import (
    ActionExecutor,
    ExecutionResult,
    MultiStepExecutionResult,
)


@dataclass(frozen=True)
class PipelineResult:
    """Structured result for a single text command through the full pipeline."""

    status: str  # "success" | "partial_failure" | "clarify" | "unsupported" | "cancelled" | "error"
    user_text: str
    message: str
    inference_seconds: float
    total_seconds: float
    interpretation: InterpretationResult | None = None
    execution: ExecutionResult | MultiStepExecutionResult | None = None
    error_type: str | None = None


class TextCommandPipeline:
    """Connects IntentInterpreter with ActionExecutor and BrowserController."""

    def __init__(
        self,
        interpreter: IntentInterpreter | None = None,
        executor: ActionExecutor | None = None,
    ) -> None:
        self.interpreter = interpreter or IntentInterpreter()
        self.executor = executor or ActionExecutor()

    def build_context(self) -> BrowserContext:
        """Build minimal non-sensitive BrowserContext from the controller state."""
        controller: BrowserController = self.executor.controller
        active = controller.active_browser
        installed = controller.launcher.detector.get_installed_browsers()
        profile_name = controller.active_profile.display_name if controller.active_profile else None
        return BrowserContext(
            selected_browser=active,
            selected_profile=profile_name,
            available_browsers=installed,
            active_session_supports_dom=True,
        )

    def handle_text(
        self,
        user_text: str,
        progress_callback: Callable[[int, int, ActionPlan, ExecutionResult | None], None] | None = None,
    ) -> PipelineResult:
        """Interpret natural-language text via Ollama and execute safely."""
        total_start = time.perf_counter()

        if self.executor.is_stopped:
            return PipelineResult(
                status="cancelled",
                user_text=user_text,
                message="Execution stopped by user.",
                inference_seconds=0.0,
                total_seconds=time.perf_counter() - total_start,
                error_type="ActionCancelledError",
            )

        context = self.build_context()
        inf_start = time.perf_counter()
        try:
            interpretation = self.interpreter.interpret(user_text, context=context)
        except (OllamaError, ResponseValidationError) as exc:
            inf_elapsed = time.perf_counter() - inf_start
            return PipelineResult(
                status="error",
                user_text=user_text,
                message=str(exc),
                inference_seconds=inf_elapsed,
                total_seconds=time.perf_counter() - total_start,
                error_type=type(exc).__name__,
            )
        inf_elapsed = time.perf_counter() - inf_start

        if self.executor.is_stopped:
            return PipelineResult(
                status="cancelled",
                user_text=user_text,
                message="Execution stopped by user.",
                inference_seconds=inf_elapsed,
                total_seconds=time.perf_counter() - total_start,
                error_type="ActionCancelledError",
            )

        if isinstance(interpretation, ClarificationRequest):
            return PipelineResult(
                status="clarify",
                user_text=user_text,
                message=interpretation.question,
                inference_seconds=inf_elapsed,
                total_seconds=time.perf_counter() - total_start,
                interpretation=interpretation,
            )

        if isinstance(interpretation, UnsupportedRequest):
            return PipelineResult(
                status="unsupported",
                user_text=user_text,
                message=interpretation.reason,
                inference_seconds=inf_elapsed,
                total_seconds=time.perf_counter() - total_start,
                interpretation=interpretation,
            )

        if isinstance(interpretation, MultiStepPlan):
            multi_res = self.executor.execute_plan(
                interpretation,
                progress_callback=progress_callback,
            )
            return PipelineResult(
                status=multi_res.status,
                user_text=user_text,
                message=multi_res.message,
                inference_seconds=inf_elapsed,
                total_seconds=time.perf_counter() - total_start,
                interpretation=interpretation,
                execution=multi_res,
                error_type=multi_res.error_type,
            )

        assert isinstance(interpretation, ActionPlan)
        exec_result = self.executor.execute(interpretation)
        return PipelineResult(
            status=exec_result.status,
            user_text=user_text,
            message=exec_result.message,
            inference_seconds=inf_elapsed,
            total_seconds=time.perf_counter() - total_start,
            interpretation=interpretation,
            execution=exec_result,
            error_type=exec_result.error_type,
        )


def main(argv: list[str] | None = None) -> int:
    """Simple CLI runner for testing text commands from Python."""
    args = argv if argv is not None else sys.argv[1:]
    if not args:
        print('Usage: python -m core.command_pipeline "<natural-language browser command>"')
        return 2

    command_text = " ".join(args)
    pipeline = TextCommandPipeline()
    result = pipeline.handle_text(command_text)
    print(f"Status: {result.status}")
    print(f"Message: {result.message}")
    print(f"Inference: {result.inference_seconds:.3f}s | Total: {result.total_seconds:.3f}s")
    if result.interpretation:
        print(f"Interpretation: {result.interpretation}")
    return 0 if result.status in {"success", "clarify", "unsupported"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
