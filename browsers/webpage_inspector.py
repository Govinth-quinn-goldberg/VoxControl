"""Cross-browser webpage element inspection and interaction via Windows UI Automation.

Inspects ONLY the active webpage (`ControlType.Document`) inside Brave, Chrome,
Edge, or Firefox — strictly excluding browser chrome (address bar, tabs, toolbar).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
import time
from typing import Any, Callable

import comtypes
import comtypes.client
import pyautogui

from browsers.windows_automation import (
    enter_text_preserving_safety,
    get_foreground_window_info,
    verify_foreground,
)

_SENSITIVE_PATTERN = re.compile(
    r"\b(password|passcode|pwd|cvv|cvc|card|credit|debit|otp|pin|ssn|social\s*security)\b",
    re.IGNORECASE,
)

_SEARCH_SYNONYMS = {
    "search",
    "search bar",
    "search box",
    "search input",
    "search field",
    "search products",
    "search youtube",
    "search amazon",
    "search amazon.in",
}

_NAV_SKIP_NAMES = {
    "youtube home",
    "home",
    "shorts",
    "subscriptions",
    "you",
    "sign in",
    "sign up",
    "watch",
    "skip navigation",
    "skip to main content",
}


class WebpageInspectionError(Exception):
    """Base error for webpage inspection or element interaction failures."""


class ElementNotFoundError(WebpageInspectionError):
    """Raised when no visible, enabled webpage element matches the request."""


class AmbiguousElementError(WebpageInspectionError):
    """Raised when multiple webpage elements match equally and cannot be disambiguated."""


class ElementNotInteractableError(WebpageInspectionError):
    """Raised when a matched element is hidden or disabled."""


class SensitiveElementError(WebpageInspectionError):
    """Raised when attempting to type into a password, payment, or sensitive input."""


@dataclass(frozen=True)
class WebpageElement:
    """Compact structured representation of an active webpage UI element."""

    element_id: str
    element_type: str  # search_input | text_input | textarea | button | link | dropdown | checkbox | radio
    role: str
    name: str
    placeholder: str
    label: str
    visible_text: str
    automation_id: str
    is_visible: bool
    is_enabled: bool
    is_interactable: bool
    is_password: bool = False
    bounds: tuple[int, int, int, int] = (0, 0, 0, 0)
    uia_element: Any = field(default=None, repr=False, compare=False)

    def to_compact_dict(self) -> dict[str, Any]:
        """Return a concise JSON-friendly summary without raw HTML."""
        return {
            "id": self.element_id,
            "type": self.element_type,
            "role": self.role,
            "name": self.name or self.visible_text or self.placeholder,
            "placeholder": self.placeholder,
            "automation_id": self.automation_id,
            "visible": self.is_visible,
            "enabled": self.is_enabled,
        }


@dataclass(frozen=True)
class PageReadinessReport:
    """Result of waiting for an active webpage document to become ready."""

    ready: bool
    document_found: bool
    element_count: int
    refreshes: int
    elapsed_seconds: float
    title: str = ""


def is_sensitive_element(el: WebpageElement) -> bool:
    """Return True if the element is a password or sensitive financial/auth field."""
    if el.is_password:
        return True
    combined = " ".join([el.name, el.placeholder, el.label, el.automation_id])
    return bool(_SENSITIVE_PATTERN.search(combined))


def _normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip().lower())


def _is_search_query_target(query: str) -> bool:
    q = _normalize_text(query)
    return q in _SEARCH_SYNONYMS or (
        "search" in q and any(w in q for w in ("bar", "box", "input", "field", "amazon", "youtube", "products"))
    )


def _matches_element_type(el: WebpageElement, requested_type: str) -> bool:
    req = _normalize_text(requested_type or "any")
    if req in ("", "any"):
        return True
    if req == "input":
        return el.element_type in {"search_input", "text_input", "textarea"}
    if req in {"search", "search_input"}:
        return el.element_type in {"search_input", "text_input"}
    if req in {"text", "text_input"}:
        return el.element_type in {"text_input", "search_input", "textarea"}
    return el.element_type == req


def score_element(el: WebpageElement, query: str, element_type: str = "any") -> int:
    """Score how well a WebpageElement matches a natural-language target."""
    if not _matches_element_type(el, element_type):
        return 0

    q = _normalize_text(query)
    if not q:
        return 0

    fields = [
        _normalize_text(el.name),
        _normalize_text(el.visible_text),
        _normalize_text(el.label),
        _normalize_text(el.placeholder),
        _normalize_text(el.automation_id),
    ]
    non_empty = [f for f in fields if f]

    # Exact match on any primary label/name/id
    if any(f == q for f in non_empty):
        return 120

    # Search-bar intent matching (YouTube "Search", Amazon "Search Amazon.in", etc.)
    if _is_search_query_target(q):
        combined = " ".join(non_empty)
        if el.element_type == "search_input":
            if any(
                k in combined
                for k in ("search amazon", "search youtube", "search products", "twotabsearch", "search_query", "search")
            ):
                return 110 if (el.name.lower() == "search" or "amazon" in combined or "youtube" in combined) else 100
            return 95
        if el.element_type in {"text_input", "textarea"}:
            if any(k in combined for k in ("search", "query", "twotabsearch", "find")):
                return 90
        return 0

    score = 0
    for f in non_empty:
        if q in f:
            score = max(score, 80)
        elif f in q and len(f) >= 3:
            score = max(score, 65)

    q_tokens = [
        t
        for t in re.split(r"\W+", q)
        if len(t) >= 2 and t not in {"the", "a", "an", "inside", "button", "link", "input", "field"}
    ]
    if q_tokens:
        combined = " ".join(non_empty)
        matched = sum(1 for t in q_tokens if t in combined)
        if matched > 0:
            ratio_score = int(45 * matched / len(q_tokens))
            if matched == len(q_tokens):
                ratio_score += 20
            score = max(score, ratio_score)

    return score


def resolve_unique_element(
    elements: list[WebpageElement],
    query: str,
    element_type: str = "any",
) -> WebpageElement:
    """Return a unique visible, enabled matching element or raise a clear error."""
    scored_all: list[tuple[int, WebpageElement]] = []
    for el in elements:
        s = score_element(el, query, element_type=element_type)
        if s > 0:
            scored_all.append((s, el))

    if not scored_all:
        raise ElementNotFoundError(
            f"No webpage element matching {query!r} (type={element_type}) was found on the active page."
        )

    interactable = [(s, el) for s, el in scored_all if el.is_visible and el.is_enabled and el.is_interactable]
    if not interactable:
        raise ElementNotInteractableError(
            f"Webpage element matching {query!r} was found, but it is hidden or disabled."
        )

    interactable.sort(key=lambda pair: pair[0], reverse=True)
    best_score, best_el = interactable[0]

    tied = [el for s, el in interactable if best_score - s <= 5]
    if len(tied) > 1:
        names = ", ".join(repr(e.name or e.visible_text or e.automation_id or e.element_id) for e in tied[:4])
        raise AmbiguousElementError(
            f"Multiple webpage elements match {query!r}: {names}. Please be more specific."
        )

    return best_el


def select_search_result_link(elements: list[WebpageElement], index: int) -> WebpageElement:
    """Select the 1-based actual search result link (preferring YouTube video-title links)."""
    video_links = [
        e
        for e in elements
        if e.element_type == "link"
        and e.is_interactable
        and e.automation_id.lower() in {"video-title", "video-title-link"}
        and len((e.name or "").strip()) >= 2
    ]
    if video_links:
        if index < 1 or index > len(video_links):
            raise ElementNotFoundError(
                f"Video result #{index} not found (found {len(video_links)} video result(s))."
            )
        return video_links[index - 1]

    # General result links: exclude navigation chrome, logo, sign-in, and tiny labels
    content_links = [
        e
        for e in elements
        if e.element_type == "link"
        and e.is_interactable
        and e.automation_id.lower() not in {"logo", "endpoint"}
        and _normalize_text(e.name) not in _NAV_SKIP_NAMES
        and len((e.name or "").strip()) >= 6
    ]
    if index < 1 or index > len(content_links):
        raise ElementNotFoundError(
            f"Search result #{index} not found (only {len(content_links)} content link(s) detected)."
        )
    return content_links[index - 1]


class WebpageInspector:
    """Inspects and interacts with active webpage elements via Windows UI Automation."""

    def __init__(self) -> None:
        self._uia_mod: Any = None
        self._last_doc_found: bool = False

    def _get_uia(self) -> tuple[Any, Any]:
        comtypes.CoInitialize()
        if self._uia_mod is None:
            self._uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
        uia = comtypes.client.CreateObject(
            "{ff48dba4-60ef-4201-aa87-54103eef594e}",
            interface=self._uia_mod.IUIAutomation,
        )
        return uia, self._uia_mod

    def _supports_editable_value(self, item: Any, mod: Any) -> bool:
        if item is None:
            return False
        try:
            pat = item.GetCurrentPattern(mod.UIA_ValuePatternId)
            if pat:
                val_pat = pat.QueryInterface(mod.IUIAutomationValuePattern)
                return not bool(val_pat.CurrentIsReadOnly)
        except Exception:
            return False
        return False

    def _classify_control_type(
        self,
        ct_id: int,
        mod: Any,
        name: str,
        auto_id: str,
        localized: str,
        item: Any = None,
    ) -> tuple[str, str]:
        combined = f"{name} {auto_id} {localized}".lower()
        if ct_id == mod.UIA_EditControlTypeId:
            if "search" in combined or "twotabsearch" in combined:
                return "search_input", "Edit"
            if "multiline" in localized.lower() or "textarea" in combined:
                return "textarea", "Edit"
            return "text_input", "Edit"
        if ct_id == mod.UIA_ComboBoxControlTypeId:
            # YouTube uses <input role="combobox" aria-label="Search"> -> search_input, NOT dropdown!
            is_select_dropdown = "dropdown" in auto_id.lower() or _normalize_text(name) == "search in"
            if not is_select_dropdown and ("search" in combined or self._supports_editable_value(item, mod)):
                return "search_input", "ComboBox"
            return "dropdown", "ComboBox"
        if ct_id == mod.UIA_ButtonControlTypeId:
            return "button", "Button"
        if ct_id == mod.UIA_HyperlinkControlTypeId:
            return "link", "Hyperlink"
        if ct_id == mod.UIA_CheckBoxControlTypeId:
            return "checkbox", "CheckBox"
        if ct_id == mod.UIA_RadioButtonControlTypeId:
            return "radio", "RadioButton"
        return "other", str(ct_id)

    def inspect_hwnd(self, hwnd: int, max_elements: int = 120) -> list[WebpageElement]:
        """Inspect visible, interactable elements inside the active webpage Document."""
        self._last_doc_found = False
        uia, mod = self._get_uia()
        root_el = uia.ElementFromHandle(hwnd)
        if not root_el:
            return []

        doc_cond = uia.CreatePropertyCondition(mod.UIA_ControlTypePropertyId, mod.UIA_DocumentControlTypeId)
        docs = root_el.FindAll(mod.TreeScope_Descendants, doc_cond)
        if not docs or docs.Length == 0:
            return []

        self._last_doc_found = True

        # Pick the largest non-offscreen Document (active tab in multi-document browsers)
        active_doc = docs.GetElement(0)
        best_area = -1
        for i in range(docs.Length):
            d = docs.GetElement(i)
            try:
                if d.CurrentIsOffscreen:
                    continue
                rect = d.CurrentBoundingRectangle
                area = max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)
                if area > best_area:
                    best_area = area
                    active_doc = d
            except Exception:
                continue

        type_ids = [
            mod.UIA_EditControlTypeId,
            mod.UIA_ComboBoxControlTypeId,
            mod.UIA_ButtonControlTypeId,
            mod.UIA_HyperlinkControlTypeId,
            mod.UIA_CheckBoxControlTypeId,
            mod.UIA_RadioButtonControlTypeId,
        ]
        cond = uia.CreatePropertyCondition(mod.UIA_ControlTypePropertyId, type_ids[0])
        for tid in type_ids[1:]:
            cond = uia.CreateOrCondition(
                cond,
                uia.CreatePropertyCondition(mod.UIA_ControlTypePropertyId, tid),
            )

        found = active_doc.FindAll(mod.TreeScope_Descendants, cond)
        if not found:
            return []

        elements: list[WebpageElement] = []
        scan_limit = min(found.Length, 600)
        for i in range(scan_limit):
            if len(elements) >= max_elements:
                break
            item = found.GetElement(i)
            try:
                ct_id = int(item.CurrentControlType)
                name = (item.CurrentName or "").strip()
                auto_id = (item.CurrentAutomationId or "").strip()
                help_text = (item.CurrentHelpText or "").strip()
                localized = (item.CurrentLocalizedControlType or "").strip()
                offscreen = bool(item.CurrentIsOffscreen)
                enabled = bool(item.CurrentIsEnabled)
                is_pwd = bool(item.CurrentIsPassword)
                rect = item.CurrentBoundingRectangle
                bounds = (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
                width = bounds[2] - bounds[0]
                height = bounds[3] - bounds[1]
                is_visible = (not offscreen) and width > 2 and height > 2
                el_type, role = self._classify_control_type(
                    ct_id, mod, name, auto_id, localized, item=item
                )
                if el_type == "other":
                    continue
                elements.append(
                    WebpageElement(
                        element_id=f"el_{len(elements) + 1}",
                        element_type=el_type,
                        role=role,
                        name=name,
                        placeholder=help_text,
                        label=name,
                        visible_text=name,
                        automation_id=auto_id,
                        is_visible=is_visible,
                        is_enabled=enabled,
                        is_interactable=is_visible and enabled,
                        is_password=is_pwd,
                        bounds=bounds,
                        uia_element=item,
                    )
                )
            except Exception:
                continue
        return elements

    def wait_for_page_ready(
        self,
        hwnd: int,
        timeout: float = 25.0,
        poll_interval: float = 0.4,
        cancel_check: Callable[[], bool] | None = None,
    ) -> PageReadinessReport:
        """Poll until the active browser Document and interactive elements are ready."""
        start = time.monotonic()
        deadline = start + max(0.1, timeout)
        refreshes = 0
        while True:
            if cancel_check is not None and cancel_check():
                raise WebpageInspectionError("Cancelled while waiting for page to load.")
            refreshes += 1
            elements: list[WebpageElement] = []
            try:
                elements = self.inspect_hwnd(hwnd)
            except Exception:
                elements = []

            doc_ready = self._last_doc_found or len(elements) > 0
            interactable_count = sum(1 for e in elements if e.is_interactable)
            fg = get_foreground_window_info()
            title = fg.title if fg else ""

            if doc_ready and interactable_count >= 1:
                return PageReadinessReport(
                    ready=True,
                    document_found=doc_ready,
                    element_count=interactable_count,
                    refreshes=refreshes,
                    elapsed_seconds=time.monotonic() - start,
                    title=title,
                )

            if time.monotonic() >= deadline:
                return PageReadinessReport(
                    ready=False,
                    document_found=doc_ready,
                    element_count=interactable_count,
                    refreshes=refreshes,
                    elapsed_seconds=time.monotonic() - start,
                    title=title,
                )
            time.sleep(poll_interval)

    def _build_diagnostics(
        self,
        *,
        browser_name: str,
        page_title: str,
        elapsed: float,
        doc_ready: bool,
        refreshes: int,
        elements: list[WebpageElement],
        reason: str,
    ) -> str:
        visible_inputs = [
            {
                "type": e.element_type,
                "name": e.name or "(unnamed)",
                "placeholder": e.placeholder,
                "id": e.automation_id,
            }
            for e in elements
            if e.is_visible and e.element_type in {"search_input", "text_input", "textarea", "dropdown"}
        ][:8]
        return (
            f"{reason} "
            f"[browser={browser_name}, page={page_title!r}, waited={elapsed:.1f}s, "
            f"document_ready={doc_ready}, uia_refreshes={refreshes}, "
            f"visible_inputs={visible_inputs}]"
        )

    def wait_and_resolve(
        self,
        hwnd: int,
        query: str,
        element_type: str = "any",
        timeout: float = 15.0,
        poll_interval: float = 0.4,
        browser_name: str = "browser",
        cancel_check: Callable[[], bool] | None = None,
    ) -> WebpageElement:
        """Poll the active webpage Document until a unique matching element appears."""
        start = time.monotonic()
        deadline = start + max(0.0, timeout)
        refreshes = 0
        last_elements: list[WebpageElement] = []
        last_reason = f"No webpage element matching {query!r} (type={element_type}) was found."

        while True:
            if cancel_check is not None and cancel_check():
                raise WebpageInspectionError("Cancelled while waiting for webpage element.")
            refreshes += 1
            try:
                last_elements = self.inspect_hwnd(hwnd)
            except Exception as exc:
                last_elements = []
                last_reason = f"Transient UIA inspection failure: {exc}"
            else:
                try:
                    return resolve_unique_element(last_elements, query, element_type=element_type)
                except AmbiguousElementError:
                    raise
                except (ElementNotFoundError, ElementNotInteractableError) as exc:
                    last_reason = str(exc)

            if time.monotonic() >= deadline:
                fg = get_foreground_window_info()
                title = fg.title if fg else ""
                diag = self._build_diagnostics(
                    browser_name=browser_name,
                    page_title=title,
                    elapsed=time.monotonic() - start,
                    doc_ready=self._last_doc_found or bool(last_elements),
                    refreshes=refreshes,
                    elements=last_elements,
                    reason=last_reason,
                )
                raise ElementNotFoundError(diag)
            time.sleep(poll_interval)

    def wait_for_search_result(
        self,
        hwnd: int,
        index: int,
        timeout: float = 15.0,
        poll_interval: float = 0.4,
        browser_name: str = "browser",
        cancel_check: Callable[[], bool] | None = None,
    ) -> WebpageElement:
        """Poll until the index-th actual search result link appears."""
        start = time.monotonic()
        deadline = start + max(0.0, timeout)
        refreshes = 0
        last_elements: list[WebpageElement] = []
        last_reason = f"Search result #{index} not found."

        while True:
            if cancel_check is not None and cancel_check():
                raise WebpageInspectionError("Cancelled while waiting for search results.")
            refreshes += 1
            try:
                last_elements = self.inspect_hwnd(hwnd)
            except Exception as exc:
                last_elements = []
                last_reason = f"Transient UIA inspection failure: {exc}"
            else:
                try:
                    return select_search_result_link(last_elements, index)
                except ElementNotFoundError as exc:
                    last_reason = str(exc)

            if time.monotonic() >= deadline:
                fg = get_foreground_window_info()
                title = fg.title if fg else ""
                diag = self._build_diagnostics(
                    browser_name=browser_name,
                    page_title=title,
                    elapsed=time.monotonic() - start,
                    doc_ready=self._last_doc_found or bool(last_elements),
                    refreshes=refreshes,
                    elements=last_elements,
                    reason=last_reason,
                )
                raise ElementNotFoundError(diag)
            time.sleep(poll_interval)

    def _scroll_into_view(self, el: WebpageElement, mod: Any) -> None:
        if el.uia_element is None:
            return
        try:
            pat = el.uia_element.GetCurrentPattern(mod.UIA_ScrollItemPatternId)
            if pat:
                scroll_pat = pat.QueryInterface(mod.IUIAutomationScrollItemPattern)
                scroll_pat.ScrollIntoView()
                time.sleep(0.1)
        except Exception:
            pass

    def click_element(self, el: WebpageElement, expected_exe: str) -> str:
        """Scroll element into view, verify foreground browser, and click/invoke."""
        verify_foreground(expected_exe)
        if not el.is_visible or not el.is_enabled:
            raise ElementNotInteractableError(f"Element {el.name or el.element_id!r} is not interactable.")

        _, mod = self._get_uia()
        self._scroll_into_view(el, mod)
        verify_foreground(expected_exe)

        if el.element_type in {"button", "link", "checkbox", "radio"} and el.uia_element is not None:
            try:
                pat = el.uia_element.GetCurrentPattern(mod.UIA_InvokePatternId)
                if pat:
                    invoke_pat = pat.QueryInterface(mod.IUIAutomationInvokePattern)
                    invoke_pat.Invoke()
                    time.sleep(0.2)
                    return f"Clicked {el.element_type} '{el.name or el.automation_id or el.element_id}'."
            except Exception:
                pass

        if el.uia_element is not None:
            try:
                el.uia_element.SetFocus()
            except Exception:
                pass

        left, top, right, bottom = el.bounds
        if right > left and bottom > top:
            cx = (left + right) // 2
            cy = (top + bottom) // 2
            verify_foreground(expected_exe)
            pyautogui.click(cx, cy)
            time.sleep(0.15)
            return f"Clicked {el.element_type} '{el.name or el.automation_id or el.element_id}'."

        raise ElementNotInteractableError(
            f"Element '{el.name or el.element_id}' has no clickable bounding box."
        )

    def fill_element(
        self,
        el: WebpageElement,
        text: str,
        expected_exe: str,
        clear_first: bool = True,
        submit: bool = False,
    ) -> str:
        """Safely focus a non-sensitive webpage input, enter text, verify, and optionally submit."""
        if is_sensitive_element(el):
            raise SensitiveElementError(
                f"Refused to type into sensitive field '{el.name or el.automation_id or el.element_id}'."
            )
        if not el.is_visible or not el.is_enabled:
            raise ElementNotInteractableError(f"Input '{el.name or el.element_id}' is not interactable.")

        verify_foreground(expected_exe)
        _, mod = self._get_uia()
        self._scroll_into_view(el, mod)

        if el.uia_element is not None:
            try:
                el.uia_element.SetFocus()
            except Exception:
                pass
        left, top, right, bottom = el.bounds
        if right > left and bottom > top:
            verify_foreground(expected_exe)
            pyautogui.click((left + right) // 2, (top + bottom) // 2)
            time.sleep(0.12)

        verify_foreground(expected_exe)

        used_value_pattern = False
        if el.uia_element is not None and clear_first:
            try:
                pat = el.uia_element.GetCurrentPattern(mod.UIA_ValuePatternId)
                if pat:
                    val_pat = pat.QueryInterface(mod.IUIAutomationValuePattern)
                    if not val_pat.CurrentIsReadOnly:
                        val_pat.SetValue(text)
                        time.sleep(0.08)
                        if (val_pat.CurrentValue or "") == text:
                            used_value_pattern = True
            except Exception:
                used_value_pattern = False

        if not used_value_pattern:
            if clear_first:
                pyautogui.hotkey("ctrl", "a")
                time.sleep(0.05)
                pyautogui.press("backspace")
                time.sleep(0.05)
            enter_text_preserving_safety(text)
            time.sleep(0.12)

            if el.uia_element is not None:
                try:
                    pat = el.uia_element.GetCurrentPattern(mod.UIA_ValuePatternId)
                    if pat:
                        val_pat = pat.QueryInterface(mod.IUIAutomationValuePattern)
                        actual = val_pat.CurrentValue or ""
                        if text not in actual:
                            raise WebpageInspectionError(
                                f"Text entry verification failed for '{el.name or el.automation_id or el.element_id}': "
                                f"expected {text!r}, found {actual!r}."
                            )
                except WebpageInspectionError:
                    raise
                except Exception:
                    pass

        if submit:
            verify_foreground(expected_exe)
            pyautogui.press("enter")
            time.sleep(0.8)
            return f"Entered '{text}' into '{el.name or el.automation_id or el.element_id}' and submitted."

        return f"Entered '{text}' into '{el.name or el.automation_id or el.element_id}'."
