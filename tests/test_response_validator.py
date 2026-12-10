"""Tests for strict JSON schema validation, allowlist enforcement, and sanitization."""

import pytest

from ai.response_validator import (
    ActionPlan,
    ClarificationRequest,
    ResponseValidationError,
    UnsupportedRequest,
    validate_response,
)
from core.action_registry import get_allowed_action_names


def test_allowed_action_count_and_out_of_scope_excluded() -> None:
    allowed = set(get_allowed_action_names())
    assert len(allowed) == 13
    assert "purchase_item" not in allowed
    assert "submit_form" not in allowed
    assert "send_message" not in allowed


@pytest.mark.parametrize(
    "payload, expected_action",
    [
        ({"status": "action", "action": "launch_browser", "arguments": {"browser": "chrome"}}, "launch_browser"),
        ({"status": "action", "action": "search_web", "arguments": {"query": "React internships", "engine": "google", "browser": "active"}}, "search_web"),
        ({"status": "action", "action": "navigate_to", "arguments": {"url": "github.com"}}, "navigate_to"),
        ({"status": "action", "action": "open_search_result", "arguments": {"index": 1}}, "open_search_result"),
        ({"status": "action", "action": "switch_tab", "arguments": {"direction": "next"}}, "switch_tab"),
        ({"status": "action", "action": "close_tab", "arguments": {}}, "close_tab"),
        ({"status": "action", "action": "new_tab", "arguments": {"browser": "edge"}}, "new_tab"),
        ({"status": "action", "action": "scroll_page", "arguments": {"direction": "down", "amount": "large"}}, "scroll_page"),
        ({"status": "action", "action": "type_text", "arguments": {"text": "hello world"}}, "type_text"),
        ({"status": "action", "action": "navigate_back", "arguments": {}}, "navigate_back"),
        ({"status": "action", "action": "navigate_forward", "arguments": {}}, "navigate_forward"),
        ({"status": "action", "action": "refresh_page", "arguments": {}}, "refresh_page"),
        ({"status": "action", "action": "bookmark_page", "arguments": {}}, "bookmark_page"),
    ],
)
def test_valid_allowlisted_actions(payload: dict, expected_action: str) -> None:
    result = validate_response(payload)
    assert isinstance(result, ActionPlan)
    assert result.action == expected_action


def test_navigate_to_normalizes_domain_and_rejects_unsafe_schemes() -> None:
    plan = validate_response(
        {"status": "action", "action": "navigate_to", "arguments": {"url": "github.com"}}
    )
    assert isinstance(plan, ActionPlan)
    assert plan.arguments["url"] == "https://github.com"

    for bad_url in ["javascript:alert(1)", "file:///C:/Windows/System32", "ftp://example.com", "not a url"]:
        with pytest.raises(ResponseValidationError):
            validate_response(
                {"status": "action", "action": "navigate_to", "arguments": {"url": bad_url}}
            )


def test_rejects_unexpected_top_level_and_argument_fields() -> None:
    with pytest.raises(ResponseValidationError):
        validate_response(
            {
                "status": "action",
                "action": "refresh_page",
                "arguments": {},
                "confidence": 0.99,
            }
        )

    with pytest.raises(ResponseValidationError):
        validate_response(
            {
                "status": "action",
                "action": "close_tab",
                "arguments": {"browser": "active", "shell_cmd": "whoami"},
            }
        )


@pytest.mark.parametrize(
    "unknown_action",
    ["run_shell", "execute_python", "purchase_item", "submit_form", "send_message", "delete_file"],
)
def test_rejects_unknown_or_out_of_scope_actions(unknown_action: str) -> None:
    with pytest.raises(ResponseValidationError):
        validate_response({"status": "action", "action": unknown_action, "arguments": {}})


def test_rejects_invalid_arguments() -> None:
    # Invalid browser
    with pytest.raises(ResponseValidationError):
        validate_response({"status": "action", "action": "launch_browser", "arguments": {"browser": "safari"}})

    # Out-of-range search result index
    with pytest.raises(ResponseValidationError):
        validate_response({"status": "action", "action": "open_search_result", "arguments": {"index": 0}})

    # Control character injection in type_text
    with pytest.raises(ResponseValidationError):
        validate_response({"status": "action", "action": "type_text", "arguments": {"text": "hello\nworld"}})


def test_rejects_malformed_json_and_invalid_roots() -> None:
    for raw in ["", "   ", "{not valid json", "[]", '"just a string"', '{"status": "unknown"}']:
        with pytest.raises(ResponseValidationError):
            validate_response(raw)


def test_clarify_and_unsupported_envelopes() -> None:
    clarify = validate_response('{"status": "clarify", "question": "Which browser should I open?"}')
    assert isinstance(clarify, ClarificationRequest)
    assert "browser" in clarify.question.lower()

    unsupported = validate_response('{"status": "unsupported", "reason": "Purchases are out of scope."}')
    assert isinstance(unsupported, UnsupportedRequest)
    assert "out of scope" in unsupported.reason.lower()
