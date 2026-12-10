"""Allowlist of approved browser actions, parameter schemas, and safety rules.

Version 1 scope:
- Browser control only (unified Playwright/CDP + Firefox automation).
- Purchases, form submissions, and sending messages are explicitly OUT OF SCOPE.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator

BrowserTarget = Literal["active", "brave", "chrome", "edge", "firefox"]
ConcreteBrowser = Literal["brave", "chrome", "edge", "firefox"]
SearchEngine = Literal["google", "youtube", "bing", "duckduckgo"]
TabDirection = Literal["next", "previous"]
ScrollDirection = Literal["up", "down"]
ScrollAmount = Literal["small", "medium", "large"]
InputPurpose = Literal["search", "address_bar", "text"]
ElementKind = Literal["any", "link", "button", "input", "search_input", "text_input", "dropdown"]
AllowedKey = Literal["ENTER", "TAB", "ESCAPE", "ARROW_DOWN", "ARROW_UP", "BACKSPACE", "SPACE"]

MAX_PLAN_STEPS = 12


class StrictArgsModel(BaseModel):
    """Base argument model that rejects any unexpected fields."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def _reject_control_chars(value: str, field_name: str) -> str:
    """Reject ASCII control characters in text inputs."""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"{field_name} must not contain control characters.")
    return value


class LaunchBrowserArgs(StrictArgsModel):
    """Arguments for launching a supported browser."""

    browser: ConcreteBrowser
    profile: str | None = Field(default=None, max_length=120)


class SearchWebArgs(StrictArgsModel):
    """Arguments for searching the web on a supported search engine."""

    query: str = Field(..., min_length=1, max_length=300)
    engine: SearchEngine = "google"
    browser: BrowserTarget = "active"

    @field_validator("query")
    @classmethod
    def validate_query(cls, value: str) -> str:
        return _reject_control_chars(value, "query")


class SearchOnPageArgs(StrictArgsModel):
    """Arguments for locating a safe search input on the current page, typing, and submitting."""

    query: str = Field(..., min_length=1, max_length=300)
    browser: BrowserTarget = "active"

    @field_validator("query")
    @classmethod
    def validate_query(cls, value: str) -> str:
        return _reject_control_chars(value, "query")


class NavigateToArgs(StrictArgsModel):
    """Arguments for navigating to an HTTP or HTTPS URL."""

    url: str = Field(..., min_length=1, max_length=2048)
    browser: BrowserTarget = "active"

    @field_validator("url")
    @classmethod
    def validate_http_url(cls, value: str) -> str:
        value = _reject_control_chars(value, "url")
        if " " in value:
            raise ValueError("url must not contain spaces.")
        candidate = value if "://" in value else f"https://{value}"
        parsed = urlparse(candidate)
        if parsed.scheme.lower() not in {"http", "https"}:
            raise ValueError("Only http:// and https:// URLs are permitted.")
        if not parsed.netloc or ("." not in parsed.netloc and "localhost" not in parsed.netloc):
            raise ValueError("url must include a valid host.")
        return candidate


class FindAndFocusInputArgs(StrictArgsModel):
    """Arguments for finding and focusing a non-sensitive input on the current page."""

    purpose: InputPurpose = "search"
    label_hint: str | None = Field(default=None, max_length=120)
    browser: BrowserTarget = "active"

    @field_validator("label_hint")
    @classmethod
    def validate_hint(cls, value: str | None) -> str | None:
        if value is not None:
            return _reject_control_chars(value, "label_hint")
        return value


class PressKeyArgs(StrictArgsModel):
    """Arguments for pressing an allowlisted keyboard key."""

    key: AllowedKey
    browser: BrowserTarget = "active"

    @field_validator("key", mode="before")
    @classmethod
    def normalize_key(cls, value: str) -> str:
        if isinstance(value, str):
            return value.strip().upper()
        return value


class ClickElementArgs(StrictArgsModel):
    """Arguments for clicking a non-sensitive webpage element by accessible name/text."""

    text: str = Field(..., min_length=1, max_length=120)
    element_type: ElementKind = "any"
    browser: BrowserTarget = "active"

    @field_validator("text")
    @classmethod
    def validate_text(cls, value: str) -> str:
        return _reject_control_chars(value, "text")


class FindElementArgs(StrictArgsModel):
    """Arguments for locating a visible webpage element without clicking it."""

    target: str = Field(..., min_length=1, max_length=120)
    element_type: ElementKind = "any"
    browser: BrowserTarget = "active"

    @field_validator("target")
    @classmethod
    def validate_target(cls, value: str) -> str:
        return _reject_control_chars(value, "target")


class FillInputArgs(StrictArgsModel):
    """Arguments for focusing a non-sensitive webpage input and entering text."""

    target: str = Field(..., min_length=1, max_length=120)
    text: str = Field(..., min_length=1, max_length=500)
    submit: bool = False
    browser: BrowserTarget = "active"

    @field_validator("target", "text")
    @classmethod
    def validate_fields(cls, value: str) -> str:
        return _reject_control_chars(value, "input")


class OpenSearchResultArgs(StrictArgsModel):
    """Arguments for opening a numbered search result (1-based)."""

    index: int = Field(..., ge=1, le=20)
    browser: BrowserTarget = "active"


class SwitchTabArgs(StrictArgsModel):
    """Arguments for switching to the next or previous browser tab."""

    direction: TabDirection
    browser: BrowserTarget = "active"


class BrowserOnlyArgs(StrictArgsModel):
    """Arguments for actions that only target a browser window."""

    browser: BrowserTarget = "active"


class ScrollPageArgs(StrictArgsModel):
    """Arguments for scrolling the current page."""

    direction: ScrollDirection
    amount: ScrollAmount = "medium"
    browser: BrowserTarget = "active"


class TypeTextArgs(StrictArgsModel):
    """Arguments for typing text into the focused non-sensitive browser input."""

    text: str = Field(..., min_length=1, max_length=500)
    browser: BrowserTarget = "active"

    @field_validator("text")
    @classmethod
    def validate_text(cls, value: str) -> str:
        return _reject_control_chars(value, "text")


@dataclass(frozen=True)
class ActionSpec:
    """Metadata and validation specification for an allowlisted browser action."""

    name: str
    description: str
    args_model: type[StrictArgsModel]
    requires_dom: bool = False
    requires_field_safety_check: bool = False


ACTION_SPECS: dict[str, ActionSpec] = {
    "launch_browser": ActionSpec(
        name="launch_browser",
        description="Open a supported browser (brave, chrome, edge, or firefox) with the selected profile.",
        args_model=LaunchBrowserArgs,
    ),
    "activate_browser": ActionSpec(
        name="activate_browser",
        description="Bring an already-open supported browser window to the foreground.",
        args_model=BrowserOnlyArgs,
    ),
    "navigate_to": ActionSpec(
        name="navigate_to",
        description="Open a specific http:// or https:// website URL.",
        args_model=NavigateToArgs,
        requires_dom=True,
    ),
    "find_and_focus_input": ActionSpec(
        name="find_and_focus_input",
        description="Locate a visible, non-sensitive input (e.g. search bar or address bar) and verify focus.",
        args_model=FindAndFocusInputArgs,
        requires_dom=True,
        requires_field_safety_check=True,
    ),
    "type_text": ActionSpec(
        name="type_text",
        description="Type text into the currently focused non-sensitive browser field.",
        args_model=TypeTextArgs,
        requires_dom=True,
        requires_field_safety_check=True,
    ),
    "press_key": ActionSpec(
        name="press_key",
        description="Press an allowlisted key (ENTER, TAB, ESCAPE, ARROW_DOWN, ARROW_UP, BACKSPACE, SPACE).",
        args_model=PressKeyArgs,
        requires_dom=True,
    ),
    "search_web": ActionSpec(
        name="search_web",
        description="Search for a query using google, youtube, bing, or duckduckgo.",
        args_model=SearchWebArgs,
        requires_dom=True,
    ),
    "search_on_page": ActionSpec(
        name="search_on_page",
        description="Find the search input on the current page, focus it, type the query, and submit Enter.",
        args_model=SearchOnPageArgs,
        requires_dom=True,
        requires_field_safety_check=True,
    ),
    "open_search_result": ActionSpec(
        name="open_search_result",
        description="Open a 1-based search result link on the current results page.",
        args_model=OpenSearchResultArgs,
        requires_dom=True,
    ),
    "click_element": ActionSpec(
        name="click_element",
        description="Click a visible non-sensitive webpage element (button, link, search bar, or input) matching the given text.",
        args_model=ClickElementArgs,
        requires_dom=True,
    ),
    "find_element": ActionSpec(
        name="find_element",
        description="Locate and verify a visible webpage element without clicking it.",
        args_model=FindElementArgs,
        requires_dom=True,
    ),
    "inspect_page": ActionSpec(
        name="inspect_page",
        description="Inspect visible interactable elements on the active webpage.",
        args_model=BrowserOnlyArgs,
        requires_dom=True,
    ),
    "type_into_element": ActionSpec(
        name="type_into_element",
        description="Focus a specific non-sensitive webpage input by label/placeholder and type text into it.",
        args_model=FillInputArgs,
        requires_dom=True,
        requires_field_safety_check=True,
    ),
    "fill_input": ActionSpec(
        name="fill_input",
        description="Clear and fill a specific non-sensitive webpage input by label/placeholder, optionally submitting Enter.",
        args_model=FillInputArgs,
        requires_dom=True,
        requires_field_safety_check=True,
    ),
    "scroll_page": ActionSpec(
        name="scroll_page",
        description="Scroll the current webpage up or down.",
        args_model=ScrollPageArgs,
        requires_dom=True,
    ),
    "go_back": ActionSpec(
        name="go_back",
        description="Go back to the previous page in browser history.",
        args_model=BrowserOnlyArgs,
        requires_dom=True,
    ),
    "go_forward": ActionSpec(
        name="go_forward",
        description="Go forward to the next page in browser history.",
        args_model=BrowserOnlyArgs,
        requires_dom=True,
    ),
    "refresh_page": ActionSpec(
        name="refresh_page",
        description="Reload the current webpage.",
        args_model=BrowserOnlyArgs,
        requires_dom=True,
    ),
    "new_tab": ActionSpec(
        name="new_tab",
        description="Open a new blank tab in the browser.",
        args_model=BrowserOnlyArgs,
        requires_dom=True,
    ),
    "close_tab": ActionSpec(
        name="close_tab",
        description="Close the currently active browser tab.",
        args_model=BrowserOnlyArgs,
        requires_dom=True,
    ),
    "switch_tab": ActionSpec(
        name="switch_tab",
        description="Switch to the next or previous tab in the browser.",
        args_model=SwitchTabArgs,
        requires_dom=True,
    ),
    "bookmark_page": ActionSpec(
        name="bookmark_page",
        description="Bookmark the current webpage.",
        args_model=BrowserOnlyArgs,
    ),
}


def get_allowed_action_names() -> tuple[str, ...]:
    """Return the tuple of all allowlisted action names."""
    return tuple(ACTION_SPECS.keys())


def get_action_spec(action_name: str) -> ActionSpec | None:
    """Return the ActionSpec for an action name, or None if not allowlisted."""
    return ACTION_SPECS.get(action_name)


def build_ollama_response_schema() -> dict:
    """Build a strict JSON Schema for Ollama's structured `format` parameter."""
    step_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["action", "arguments"],
        "properties": {
            "action": {
                "type": "string",
                "enum": list(ACTION_SPECS.keys()),
            },
            "arguments": {
                "type": "object",
            },
        },
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["status"],
        "properties": {
            "status": {
                "type": "string",
                "enum": ["action", "plan", "clarify", "unsupported"],
            },
            "action": {
                "type": "string",
                "enum": list(ACTION_SPECS.keys()),
            },
            "arguments": {
                "type": "object",
            },
            "steps": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_PLAN_STEPS,
                "items": step_schema,
            },
            "question": {
                "type": "string",
            },
            "reason": {
                "type": "string",
            },
        },
    }
