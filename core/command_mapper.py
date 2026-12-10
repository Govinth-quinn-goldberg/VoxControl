"""Maps validated AI ActionPlans into approved executable browser operations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ai.response_validator import ActionPlan
from core.action_registry import get_action_spec


class CommandMappingError(Exception):
    """Raised when an action plan cannot be mapped to an approved operation."""


@dataclass(frozen=True)
class MappedCommand:
    """Validated, allowlisted operation ready for ActionExecutor."""

    action: str
    arguments: dict[str, Any]
    requires_dom: bool
    requires_field_safety_check: bool


class CommandMapper:
    """Converts validated ActionPlan objects into MappedCommand instances.

    Never accepts raw LLM output strings or unvalidated dictionaries.
    """

    def map_action(self, plan: Any) -> MappedCommand:
        """Validate and map an ActionPlan to an approved MappedCommand."""
        if not isinstance(plan, ActionPlan):
            raise CommandMappingError(
                "CommandMapper requires a validated ActionPlan; raw LLM output is not permitted."
            )

        spec = get_action_spec(plan.action)
        if spec is None:
            raise CommandMappingError(f"Action {plan.action!r} is not in the allowlist.")

        try:
            validated_args = spec.args_model.model_validate(plan.arguments)
        except Exception as exc:
            raise CommandMappingError(
                f"Invalid or missing arguments for action {plan.action!r}: {exc}"
            ) from exc

        return MappedCommand(
            action=spec.name,
            arguments=validated_args.model_dump(),
            requires_dom=spec.requires_dom,
            requires_field_safety_check=spec.requires_field_safety_check,
        )
