"""Integration tests for the end-to-end text command pipeline."""

from pathlib import Path
from types import SimpleNamespace

import httpx

from ai.intent_interpreter import IntentInterpreter
from ai.ollama_client import OllamaClient
from browsers.browser_actions import BrowserActions, ForegroundWindowInfo
from browsers.browser_controller import BrowserController
from browsers.browser_detector import BrowserDetector
from browsers.browser_launcher import BrowserLauncher
from core.action_executor import ActionExecutor
from core.command_mapper import CommandMapper
from core.command_pipeline import TextCommandPipeline


class _MockInput:
    def __init__(self) -> None:
        self.events: list[tuple] = []

    def hotkey(self, *keys: str) -> None:
        self.events.append(("hotkey", keys))

    def write(self, text: str) -> None:
        self.events.append(("write", text))

    def press(self, key: str) -> None:
        self.events.append(("press", key))

    def scroll(self, clicks: int) -> None:
        self.events.append(("scroll", clicks))


def _make_pipeline(
    tmp_path: Path,
    ollama_handler,
    fg_process: str = "msedge.exe",
    active_browser: str | None = "edge",
):
    edge_exe = tmp_path / "msedge.exe"
    edge_exe.write_text("exe", encoding="utf-8")

    detector = BrowserDetector(
        registry_reader=lambda exe: [("registry:HKLM", str(edge_exe))] if exe == "msedge.exe" else [],
        which_fn=lambda _: None,
        environ={},
    )
    launcher = BrowserLauncher(
        detector=detector,
        profile_root=tmp_path / "profiles",
        popen_fn=lambda cmd: SimpleNamespace(pid=1234, poll=lambda: None),
        port_in_use_fn=lambda _: False,
    )
    input_backend = _MockInput()
    actions = BrowserActions(
        foreground_inspector=lambda: ForegroundWindowInfo(hwnd=1, process_name=fg_process, title="Edge"),
        input_backend=input_backend,
    )
    controller = BrowserController(launcher=launcher, actions=actions)
    if active_browser is not None:
        controller.set_active_browser(active_browser)  # type: ignore[arg-type]

    transport = httpx.MockTransport(ollama_handler)
    http_client = httpx.Client(base_url="http://127.0.0.1:11434", transport=transport)
    interpreter = IntentInterpreter(client=OllamaClient(http_client=http_client))
    executor = ActionExecutor(controller=controller, mapper=CommandMapper())
    pipeline = TextCommandPipeline(interpreter=interpreter, executor=executor)
    return pipeline, controller, input_backend


def test_pipeline_executes_command_using_selected_browser(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": '{"status": "action", "action": "search_web", "arguments": {"query": "React internships", "engine": "google", "browser": "active"}}'
                }
            },
        )

    pipeline, _, input_backend = _make_pipeline(tmp_path, handler, fg_process="msedge.exe", active_browser="edge")
    res = pipeline.handle_text("Find me some React internships on Google.")

    assert res.status == "success"
    assert res.execution is not None
    assert res.execution.browser == "edge"
    assert res.inference_seconds >= 0.0
    assert res.total_seconds >= res.inference_seconds
    assert ("write", "https://www.google.com/search?q=React+internships") in input_backend.events


def test_pipeline_never_defaults_to_chrome_when_active_browser_unset(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"message": {"content": '{"status": "action", "action": "refresh_page", "arguments": {"browser": "active"}}'}},
        )

    pipeline, _, input_backend = _make_pipeline(tmp_path, handler, fg_process="chrome.exe", active_browser=None)
    res = pipeline.handle_text("Refresh the page.")

    assert res.status == "error"
    assert res.error_type == "UnsupportedBrowserError"
    assert input_backend.events == []


def test_pipeline_handles_clarify_and_unsupported_without_executing(tmp_path: Path) -> None:
    def clarify_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"message": {"content": '{"status": "clarify", "question": "Which browser should I use?"}'}},
        )

    p1, _, input1 = _make_pipeline(tmp_path, clarify_handler)
    r1 = p1.handle_text("Open the browser.")
    assert r1.status == "clarify"
    assert r1.execution is None
    assert input1.events == []

    def unsupported_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"message": {"content": '{"status": "unsupported", "reason": "Purchases are out of scope."}'}},
        )

    p2, _, input2 = _make_pipeline(tmp_path, unsupported_handler)
    r2 = p2.handle_text("Buy this laptop.")
    assert r2.status == "unsupported"
    assert r2.execution is None
    assert input2.events == []


def test_pipeline_handles_malformed_json_ollama_error_focus_error_and_stop(tmp_path: Path) -> None:
    # 1. Malformed JSON
    p_bad, _, _ = _make_pipeline(
        tmp_path,
        lambda req: httpx.Response(200, json={"message": {"content": "{not json"}}),
    )
    r_bad = p_bad.handle_text("Open Chrome")
    assert r_bad.status == "error"
    assert r_bad.error_type == "ResponseValidationError"

    # 2. Ollama connection failure
    def conn_err(req: httpx.Request):
        raise httpx.ConnectError("Connection refused")

    p_conn, _, _ = _make_pipeline(tmp_path, conn_err)
    r_conn = p_conn.handle_text("Open Chrome")
    assert r_conn.status == "error"
    assert r_conn.error_type == "OllamaConnectionError"

    # 3. Foreground focus error
    p_fg, _, input_fg = _make_pipeline(
        tmp_path,
        lambda req: httpx.Response(
            200, json={"message": {"content": '{"status": "action", "action": "close_tab", "arguments": {}}'}}
        ),
        fg_process="notepad.exe",
        active_browser="edge",
    )
    r_fg = p_fg.handle_text("Close this tab.")
    assert r_fg.status == "error"
    assert r_fg.error_type == "WindowFocusError"
    assert input_fg.events == []

    # 4. Stop cancellation skips Ollama completely
    called = False

    def should_not_call(req: httpx.Request):
        nonlocal called
        called = True
        return httpx.Response(200, json={})

    p_stop, _, _ = _make_pipeline(tmp_path, should_not_call)
    p_stop.executor.request_stop()
    r_stop = p_stop.handle_text("Scroll down.")
    assert r_stop.status == "cancelled"
    assert r_stop.error_type == "ActionCancelledError"
    assert called is False
