"""Interprets natural-language transcripts into validated browser action plans."""

from __future__ import annotations

from dataclasses import dataclass

from ai.ollama_client import OllamaClient
from ai.prompts import build_system_prompt, build_user_prompt
from ai.response_validator import ClarificationRequest, InterpretationResult, validate_response
from core.action_registry import build_ollama_response_schema


@dataclass(frozen=True)
class BrowserContext:
    """Minimal non-sensitive browser state passed to Ollama for intent resolution."""

    selected_browser: str | None = None
    available_browsers: tuple[str, ...] = ("brave", "chrome", "edge", "firefox")
    active_session_supports_dom: bool = False


class IntentInterpreter:
    """Coordinates prompt building, Ollama inference, and strict JSON validation."""

    def __init__(self, client: OllamaClient | None = None) -> None:
        self.client = client or OllamaClient()
        self._system_prompt = build_system_prompt()
        self._response_schema = build_ollama_response_schema()

    def interpret(
        self,
        transcript: str,
        context: BrowserContext | None = None,
    ) -> InterpretationResult:
        """Interpret a natural-language transcript into an ActionPlan, ClarificationRequest, or UnsupportedRequest."""
        cleaned = transcript.strip()
        if not cleaned:
            return ClarificationRequest(question="I didn't catch that. Please repeat your browser command.")

        ctx = context or BrowserContext()
        user_prompt = build_user_prompt(
            transcript=cleaned,
            selected_browser=ctx.selected_browser,
            available_browsers=ctx.available_browsers,
            active_session_supports_dom=ctx.active_session_supports_dom,
        )

        raw_content = self.client.chat_json(
            system_prompt=self._system_prompt,
            user_prompt=user_prompt,
            json_schema=self._response_schema,
        )
        return validate_response(raw_content)
