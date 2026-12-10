"""End-to-end text command pipeline: text -> Ollama -> validation -> mapping -> browser execution."""

from __future__ import annotations

from dataclasses import dataclass
import sys
import time

from ai.intent_interpreter import BrowserContext, IntentInterpreter
from ai.ollama_client import OllamaError
from ai.response_validator import (
    ActionPlan,
    ClarificationRequest,
    InterpretationResult,
    ResponseValidationError,
    UnsupportedRequest,
)
from browsers.browser_controller import BrowserController
from browsers.browser_launcher import SessionMode
from core.action_executor import ActionExecutor, ExecutionResult


@dataclass(frozen=True)
class PipelineResult:
    """Structured result for a single text command through the full pipeline."""

    status: str  # "success" | "clarify" | "unsupported" | "cancelled" | "error"
    user_text: str
    message: str
    inference_seconds: float
    total_seconds: float
    interpretation: InterpretationResult | None = None
    execution: ExecutionResult | None = None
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
        session = controller.sessions.get(active) if active else None
        supports_dom = bool(session and session.supports_dom)
        return BrowserContext(
            selected_browser=active,
            available_browsers=installed,
            active_session_supports_dom=supports_dom,
        )

    def handle_text(
        self,
        user_text: str,
        session_mode: SessionMode | None = None,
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

        assert isinstance(interpretation, ActionPlan)
        exec_result = self.executor.execute(interpretation, session_mode=session_mode)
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
