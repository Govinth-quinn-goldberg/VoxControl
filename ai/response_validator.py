"""Strict Pydantic schema, allowlist, and argument validation for Ollama outputs."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from core.action_registry import MAX_PLAN_STEPS, get_action_spec

_ACTION_ALIASES = {
    "navigate_back": "go_back",
    "navigate_forward": "go_forward",
}


class ResponseValidationError(Exception):
    """Raised when an AI response is malformed, unknown, or fails schema validation."""


class _PlanStepEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str = Field(..., min_length=1)
    arguments: dict[str, Any] = Field(default_factory=dict)


class _ActionEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["action"]
    action: str = Field(..., min_length=1)
    arguments: dict[str, Any] = Field(default_factory=dict)


class _PlanEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["plan"]
    steps: list[_PlanStepEnvelope] = Field(..., min_length=1, max_length=MAX_PLAN_STEPS)


class _ClarifyEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["clarify"]
    question: str = Field(..., min_length=1)


class _UnsupportedEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["unsupported"]
    reason: str = Field(..., min_length=1)


@dataclass(frozen=True)
class ActionPlan:
    """Validated, allowlisted browser action ready for downstream mapping/execution."""

    action: str
    arguments: dict[str, Any]
    requires_dom: bool
    requires_field_safety_check: bool
    status: Literal["action"] = "action"


@dataclass(frozen=True)
class MultiStepPlan:
    """Validated sequence of allowlisted browser actions (1..MAX_PLAN_STEPS)."""

    steps: tuple[ActionPlan, ...]
    status: Literal["plan"] = "plan"


@dataclass(frozen=True)
class ClarificationRequest:
    """Returned when the user's request is ambiguous and needs clarification."""

    question: str
    status: Literal["clarify"] = "clarify"


@dataclass(frozen=True)
class UnsupportedRequest:
    """Returned when a request is out of scope or rejected by safety rules."""

    reason: str
    status: Literal["unsupported"] = "unsupported"


InterpretationResult = ActionPlan | MultiStepPlan | ClarificationRequest | UnsupportedRequest


def _clamp_text(text: str, max_len: int = 300, fallback: str = "") -> str:
    """Trim text cleanly to max_len without raising validation errors on verbose clarifications."""
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        return fallback
    if len(cleaned) <= max_len:
        return cleaned
    cut = cleaned[: max_len - 3].rsplit(" ", 1)[0].strip()
    return f"{cut}..." if cut else cleaned[: max_len - 3] + "..."


def validate_response(raw_response: str | dict[str, Any]) -> InterpretationResult:
    """Parse and strictly validate an Ollama JSON response against the allowlist."""
    if isinstance(raw_response, str):
        stripped = raw_response.strip()
        if not stripped:
            raise ResponseValidationError("Empty response from AI model.")
        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ResponseValidationError(f"Malformed JSON from AI model: {exc}") from exc
    elif isinstance(raw_response, dict):
        payload = raw_response
    else:
        raise ResponseValidationError("AI response must be a JSON string or dictionary.")

    if not isinstance(payload, dict):
        raise ResponseValidationError("AI response JSON root must be an object.")

    status = payload.get("status")
    try:
        if status == "action":
            envelope = _ActionEnvelope.model_validate(payload)
            return _validate_step(envelope.action, envelope.arguments)
        if status == "plan":
            envelope = _PlanEnvelope.model_validate(payload)
            steps = tuple(_validate_step(s.action, s.arguments) for s in envelope.steps)
            return MultiStepPlan(steps=steps)
        if status == "clarify":
            raw_q = payload.get("question")
            if isinstance(raw_q, str) and not raw_q.strip():
                return ClarificationRequest(
                    question="Could you clarify what you would like the browser to do?"
                )
            envelope = _ClarifyEnvelope.model_validate(payload)
            return ClarificationRequest(
                question=_clamp_text(
                    envelope.question,
                    max_len=300,
                    fallback="Could you clarify what you would like the browser to do?",
                )
            )
        if status == "unsupported":
            envelope = _UnsupportedEnvelope.model_validate(payload)
            return UnsupportedRequest(
                reason=_clamp_text(
                    envelope.reason,
                    max_len=300,
                    fallback="This request is not supported in Version 1.",
                )
            )
    except ValidationError as exc:
        raise ResponseValidationError(f"Response envelope validation failed: {exc}") from exc

    raise ResponseValidationError(f"Invalid or missing response status: {status!r}")


def _validate_step(action_name: str, arguments: dict[str, Any]) -> ActionPlan:
    """Validate an action name and its arguments against the action registry."""
    canonical = _ACTION_ALIASES.get(action_name, action_name)
    spec = get_action_spec(canonical)
    if spec is None:
        raise ResponseValidationError(f"Action {action_name!r} is not in the allowlist.")

    try:
        validated_args = spec.args_model.model_validate(arguments)
    except ValidationError as exc:
        raise ResponseValidationError(
            f"Invalid arguments for action {canonical!r}: {exc}"
        ) from exc

    return ActionPlan(
        action=spec.name,
        arguments=validated_args.model_dump(),
        requires_dom=spec.requires_dom,
        requires_field_safety_check=spec.requires_field_safety_check,
    )
