"""Strict Pydantic schema, allowlist, and argument validation for Ollama outputs."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from core.action_registry import get_action_spec


class ResponseValidationError(Exception):
    """Raised when an AI response is malformed, unknown, or fails schema validation."""


class _ActionEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["action"]
    action: str = Field(..., min_length=1)
    arguments: dict[str, Any] = Field(default_factory=dict)


class _ClarifyEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["clarify"]
    question: str = Field(..., min_length=3, max_length=300)


class _UnsupportedEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["unsupported"]
    reason: str = Field(..., min_length=3, max_length=300)


@dataclass(frozen=True)
class ActionPlan:
    """Validated, allowlisted browser action ready for downstream mapping/execution."""

    action: str
    arguments: dict[str, Any]
    requires_dom: bool
    requires_field_safety_check: bool
    status: Literal["action"] = "action"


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


InterpretationResult = ActionPlan | ClarificationRequest | UnsupportedRequest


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
            return _validate_action_envelope(envelope)
        if status == "clarify":
            envelope = _ClarifyEnvelope.model_validate(payload)
            return ClarificationRequest(question=envelope.question.strip())
        if status == "unsupported":
            envelope = _UnsupportedEnvelope.model_validate(payload)
            return UnsupportedRequest(reason=envelope.reason.strip())
    except ValidationError as exc:
        raise ResponseValidationError(f"Response envelope validation failed: {exc}") from exc

    raise ResponseValidationError(f"Invalid or missing response status: {status!r}")


def _validate_action_envelope(envelope: _ActionEnvelope) -> ActionPlan:
    """Validate an action name and its arguments against the action registry."""
    spec = get_action_spec(envelope.action)
    if spec is None:
        raise ResponseValidationError(f"Action {envelope.action!r} is not in the allowlist.")

    try:
        validated_args = spec.args_model.model_validate(envelope.arguments)
    except ValidationError as exc:
        raise ResponseValidationError(
            f"Invalid arguments for action {envelope.action!r}: {exc}"
        ) from exc

    return ActionPlan(
        action=spec.name,
        arguments=validated_args.model_dump(),
        requires_dom=spec.requires_dom,
        requires_field_safety_check=spec.requires_field_safety_check,
    )
