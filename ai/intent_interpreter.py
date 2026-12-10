"""Interprets natural-language transcripts into validated browser action plans."""

from __future__ import annotations

from dataclasses import dataclass
import re

from ai.ollama_client import OllamaClient
from ai.prompts import build_system_prompt, build_user_prompt
from ai.response_validator import (
    ActionPlan,
    ClarificationRequest,
    InterpretationResult,
    MultiStepPlan,
    ResponseValidationError,
    validate_response,
)
from core.action_registry import build_ollama_response_schema


@dataclass(frozen=True)
class BrowserContext:
    """Minimal non-sensitive browser state passed to Ollama for intent resolution."""

    selected_browser: str | None = None
    selected_profile: str | None = None
    available_browsers: tuple[str, ...] = ("brave", "chrome", "edge", "firefox")
    active_session_supports_dom: bool = True


class IntentInterpreter:
    """Coordinates prompt building, Ollama inference, controlled retry, and strict validation."""

    def __init__(self, client: OllamaClient | None = None) -> None:
        self.client = client or OllamaClient()
        self._system_prompt = build_system_prompt()
        self._response_schema = build_ollama_response_schema()

    def interpret(
        self,
        transcript: str,
        context: BrowserContext | None = None,
    ) -> InterpretationResult:
        """Interpret natural-language speech into a validated plan, clarification, or refusal."""
        cleaned = transcript.strip()
        if not cleaned:
            return ClarificationRequest(question="I didn't catch that. Please repeat your browser command.")

        ctx = context or BrowserContext()
        user_prompt = build_user_prompt(
            transcript=cleaned,
            selected_browser=ctx.selected_browser,
            selected_profile=ctx.selected_profile,
            available_browsers=ctx.available_browsers,
            active_session_supports_dom=ctx.active_session_supports_dom,
        )

        raw_content = self.client.chat_json(
            system_prompt=self._system_prompt,
            user_prompt=user_prompt,
            json_schema=self._response_schema,
        )
        try:
            result = validate_response(raw_content)
        except ResponseValidationError as first_err:
            # One controlled retry asking Ollama to fix schema/argument formatting
            retry_prompt = (
                f"{user_prompt}\n\n"
                f"Previous JSON failed validation ({first_err}). "
                f"Return valid JSON using only allowlisted actions and valid arguments."
            )
            retry_content = self.client.chat_json(
                system_prompt=self._system_prompt,
                user_prompt=retry_prompt,
                json_schema=self._response_schema,
            )
            result = validate_response(retry_content)

        missing_reason = self._detect_omitted_search_steps(cleaned, result)
        if missing_reason:
            retry_prompt = (
                f"{user_prompt}\n\n"
                f"Previous plan was incomplete ({missing_reason}). "
                f"Include ALL requested steps (including type_text and press_key ENTER, "
                f"or fill_input with submit=true) and do not stop at click_element."
            )
            retry_content = self.client.chat_json(
                system_prompt=self._system_prompt,
                user_prompt=retry_prompt,
                json_schema=self._response_schema,
            )
            result = validate_response(retry_content)
            still_missing = self._detect_omitted_search_steps(cleaned, result)
            if still_missing:
                return ClarificationRequest(
                    question="I couldn't map the typing and Enter steps after clicking the input. Please repeat what to type."
                )

        return result

    @staticmethod
    def _detect_omitted_search_steps(transcript: str, result: InterpretationResult) -> str | None:
        """Detect when the user asked to click a search bar AND type/search/press Enter,
        but the model stopped at click_element/find_and_focus_input."""
        if not isinstance(result, (ActionPlan, MultiStepPlan)):
            return None
        steps = [result] if isinstance(result, ActionPlan) else list(result.steps)
        actions = [s.action for s in steps]
        lower = transcript.lower()

        has_click_focus = any(a in {"click_element", "find_and_focus_input"} for a in actions)
        if not has_click_focus:
            return None

        wants_type_after_click = bool(
            re.search(r"\b(type|enter|search\s+for|search)\b", lower)
            and re.search(r"\b(search\s+bar|search\s+box|input|inside\s+the\s+website)\b", lower)
        )
        has_text_entry = any(
            a in {"type_text", "fill_input", "type_into_element", "search_on_page"}
            for a in actions
        )
        if wants_type_after_click and not has_text_entry:
            return "stopped after clicking the input without typing the requested query"

        wants_enter = bool(re.search(r"\b(click|press|hit)\s+enter\b", lower))
        has_enter = (
            any(a == "press_key" and s.arguments.get("key") == "ENTER" for a, s in zip(actions, steps))
            or any(a in {"fill_input", "type_into_element"} and s.arguments.get("submit") is True for a, s in zip(actions, steps))
            or ("search_on_page" in actions)
        )
        if wants_enter and not has_enter:
            return "omitted press_key ENTER after typing"

        return None
