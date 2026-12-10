"""Integration tests for the end-to-end text command pipeline."""

from pathlib import Path
from types import SimpleNamespace

import httpx

from ai.intent_interpreter import IntentInterpreter
from ai.ollama_client import OllamaClient
from browsers.browser_actions import BrowserActions
from browsers.windows_automation import ForegroundVerificationError, WindowInfo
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


class _MockPage:
    def __init__(self) -> None:
        self.url = "about:blank"
        self.calls: list[tuple] = []
        self.keyboard = SimpleNamespace(
            type=lambda text: self.calls.append(("type", text)),
            press=lambda key: self.calls.append(("press", key)),
        )
        self.mouse = SimpleNamespace(wheel=lambda dx, dy: self.calls.append(("wheel", dx, dy)))

    def goto(self, url: str, timeout: int | None = None, wait_until: str | None = None) -> None:
        self.url = url
        self.calls.append(("goto", url))

    def reload(self, timeout: int | None = None) -> None:
        self.calls.append(("reload",))

    def wait_for_load_state(self, state: str, timeout: int | None = None) -> None:
        pass


def _make_pipeline(
    tmp_path: Path,
    ollama_handler,
    fg_process: str = "msedge.exe",
    active_browser: str | None = "edge",
    launch_first: bool = True,
):
    edge_exe = tmp_path / "msedge.exe"
    edge_exe.write_text("exe", encoding="utf-8")

    detector = BrowserDetector(
        registry_reader=lambda exe: [("registry:HKLM", str(edge_exe))] if exe == "msedge.exe" else [],
        which_fn=lambda _: None,
        environ={},
    )
    win = WindowInfo(hwnd=1, pid=1234, executable_name=fg_process, title="Edge")

    def fake_activate(hwnd, expected_exe):
        if fg_process.lower() != expected_exe.lower():
            raise ForegroundVerificationError(
                f"Expected {expected_exe} in foreground, but found {fg_process}."
            )
        return win

    launcher = BrowserLauncher(
        detector=detector,
        profile_root=tmp_path / "profiles",
        popen_fn=lambda cmd: SimpleNamespace(pid=1234, poll=lambda: None),
        find_windows_fn=lambda exe, preferred_pid=None: [],
        wait_window_fn=lambda exe, **kw: win,
        activate_window_fn=lambda hwnd, exe: win,
    )
    mock_page = _MockPage()
    input_backend = _MockInput()
    actions = BrowserActions(
        find_windows_fn=lambda exe, preferred_pid=None: [win],
        activate_window_fn=fake_activate,
        verify_foreground_fn=lambda exe: fake_activate(1, exe),
        enter_url_fn=lambda url, exe: mock_page.calls.append(("goto", url)) or win,
        send_hotkey_fn=lambda exe, *keys: input_backend.events.append(("hotkey", keys)) or win,
        press_key_fn=lambda exe, key: input_backend.events.append(("press", key)) or win,
        type_text_fn=lambda exe, text: input_backend.events.append(("type", text)) or win,
        scroll_fn=lambda exe, clicks: input_backend.events.append(("scroll", clicks)) or win,
    )
    controller = BrowserController(launcher=launcher, actions=actions)
    if active_browser is not None:
        controller.set_active_browser(active_browser)  # type: ignore[arg-type]
        if launch_first:
            launch_res = launcher.launch(active_browser)
            controller.sessions[active_browser] = launch_res  # type: ignore[index]
            actions.attach_session(launch_res)

    transport = httpx.MockTransport(ollama_handler)
    http_client = httpx.Client(base_url="http://127.0.0.1:11434", transport=transport)
    interpreter = IntentInterpreter(client=OllamaClient(http_client=http_client))
    executor = ActionExecutor(controller=controller, mapper=CommandMapper())
    pipeline = TextCommandPipeline(interpreter=interpreter, executor=executor)
    return pipeline, controller, mock_page, input_backend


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

    pipeline, _, mock_page, _ = _make_pipeline(tmp_path, handler, fg_process="msedge.exe", active_browser="edge")
    res = pipeline.handle_text("Find me some React internships on Google.")

    assert res.status == "success"
    assert res.execution is not None
    assert res.execution.browser == "edge"
    assert res.inference_seconds >= 0.0
    assert res.total_seconds >= res.inference_seconds
    assert ("goto", "https://www.google.com/search?q=React+internships") in mock_page.calls


def test_pipeline_never_defaults_to_chrome_when_active_browser_unset(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"message": {"content": '{"status": "action", "action": "refresh_page", "arguments": {"browser": "active"}}'}},
        )

    pipeline, _, mock_page, _ = _make_pipeline(tmp_path, handler, fg_process="chrome.exe", active_browser=None)
    res = pipeline.handle_text("Refresh the page.")

    assert res.status == "error"
    assert res.error_type == "UnsupportedBrowserError"
    assert mock_page.calls == []


def test_pipeline_handles_clarify_and_unsupported_without_executing(tmp_path: Path) -> None:
    def clarify_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"message": {"content": '{"status": "clarify", "question": "Which browser should I use?"}'}},
        )

    p1, _, mock1, _ = _make_pipeline(tmp_path, clarify_handler)
    r1 = p1.handle_text("Open the browser.")
    assert r1.status == "clarify"
    assert r1.execution is None
    assert mock1.calls == []

    def unsupported_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"message": {"content": '{"status": "unsupported", "reason": "Purchases are out of scope."}'}},
        )

    p2, _, mock2, _ = _make_pipeline(tmp_path, unsupported_handler)
    r2 = p2.handle_text("Buy this laptop.")
    assert r2.status == "unsupported"
    assert r2.execution is None
    assert mock2.calls == []


def test_pipeline_handles_malformed_json_ollama_error_focus_error_and_stop(tmp_path: Path) -> None:
    # 1. Malformed JSON (retries once, then raises ResponseValidationError)
    p_bad, _, _, _ = _make_pipeline(
        tmp_path,
        lambda req: httpx.Response(200, json={"message": {"content": "{not json"}}),
    )
    r_bad = p_bad.handle_text("Open Chrome")
    assert r_bad.status == "error"
    assert r_bad.error_type == "ResponseValidationError"

    # 2. Ollama connection failure
    def conn_err(req: httpx.Request):
        raise httpx.ConnectError("Connection refused")

    p_conn, _, _, _ = _make_pipeline(tmp_path, conn_err)
    r_conn = p_conn.handle_text("Open Chrome")
    assert r_conn.status == "error"
    assert r_conn.error_type == "OllamaConnectionError"

    # 3. Foreground focus error on bookmark_page
    p_fg, _, _, input_fg = _make_pipeline(
        tmp_path,
        lambda req: httpx.Response(
            200, json={"message": {"content": '{"status": "action", "action": "bookmark_page", "arguments": {}}'}}
        ),
        fg_process="notepad.exe",
        active_browser="edge",
    )
    r_fg = p_fg.handle_text("Bookmark this page.")
    assert r_fg.status == "error"
    assert r_fg.error_type == "WindowFocusError"
    assert input_fg.events == []

    # 4. Stop cancellation skips Ollama completely
    called = False

    def should_not_call(req: httpx.Request):
        nonlocal called
        called = True
        return httpx.Response(200, json={})

    p_stop, _, _, _ = _make_pipeline(tmp_path, should_not_call)
    p_stop.executor.request_stop()
    r_stop = p_stop.handle_text("Scroll down.")
    assert r_stop.status == "cancelled"
    assert r_stop.error_type == "ActionCancelledError"
    assert called is False


def test_pipeline_cancel_during_ollama_inference_prevents_execution(tmp_path: Path) -> None:
    holder: dict[str, TextCommandPipeline] = {}

    def cancel_mid_inference(req: httpx.Request) -> httpx.Response:
        holder["pipe"].executor.request_stop()
        return httpx.Response(
            200,
            json={"message": {"content": '{"status": "clarify", "question": "Which tab?"}'}},
        )

    pipe, _, mock_page, _ = _make_pipeline(tmp_path, cancel_mid_inference)
    holder["pipe"] = pipe
    res = pipe.handle_text("Close tab.")
    assert res.status == "cancelled"
    assert res.error_type == "ActionCancelledError"
    assert mock_page.calls == []


def test_pipeline_multi_step_execution_partial_failure_and_stop_between_steps(tmp_path: Path) -> None:
    plan_json = (
        '{"status": "plan", "steps": ['
        '{"action": "launch_browser", "arguments": {"browser": "edge"}},'
        '{"action": "navigate_to", "arguments": {"url": "https://example.com", "browser": "edge"}},'
        '{"action": "refresh_page", "arguments": {"browser": "edge"}}'
        "]}"
    )

    # 1. All 3 steps succeed sequentially with progress updates
    progress_events: list[tuple] = []
    pipe_ok, _, mock_ok, input_ok = _make_pipeline(
        tmp_path,
        lambda req: httpx.Response(200, json={"message": {"content": plan_json}}),
        fg_process="msedge.exe",
        active_browser="edge",
        launch_first=False,
    )
    res_ok = pipe_ok.handle_text(
        "Open Edge, go to example.com, and refresh.",
        progress_callback=lambda i, t, sp, sr: progress_events.append((i, t, sp.action, sr.success if sr else None)),
    )
    assert res_ok.status == "success"
    assert len(progress_events) == 6
    assert ("goto", "https://example.com") in mock_ok.calls
    assert ("press", "f5") in input_ok.events

    # 2. Failure on step 2 (bookmark_page with wrong foreground app) stops step 3
    fail_plan = (
        '{"status": "plan", "steps": ['
        '{"action": "launch_browser", "arguments": {"browser": "edge"}},'
        '{"action": "bookmark_page", "arguments": {"browser": "edge"}},'
        '{"action": "refresh_page", "arguments": {"browser": "edge"}}'
        "]}"
    )
    pipe_fail, _, mock_fail, _ = _make_pipeline(
        tmp_path,
        lambda req: httpx.Response(200, json={"message": {"content": fail_plan}}),
        fg_process="notepad.exe",
        active_browser="edge",
        launch_first=False,
    )
    res_fail = pipe_fail.handle_text("Open Edge, bookmark, and refresh.")
    assert res_fail.status == "partial_failure"
    assert res_fail.execution is not None
    assert len(res_fail.execution.step_results) == 2
    assert ("reload",) not in mock_fail.calls

    # 3. Stop between step 1 and step 2 cancels remaining steps
    pipe_stop, _, mock_stop, _ = _make_pipeline(
        tmp_path,
        lambda req: httpx.Response(200, json={"message": {"content": plan_json}}),
        fg_process="msedge.exe",
        active_browser="edge",
        launch_first=False,
    )

    def stop_after_step1(idx, total, step_plan, step_res):
        if idx == 1 and step_res is not None:
            pipe_stop.executor.request_stop()

    res_stop = pipe_stop.handle_text(
        "Open Edge, go to example.com, and refresh.",
        progress_callback=stop_after_step1,
    )
    assert res_stop.status == "cancelled"
    assert res_stop.execution is not None
    assert len(res_stop.execution.step_results) == 1
    assert mock_stop.calls == []


def test_pipeline_failed_typing_prevents_success_status_and_stops_enter(tmp_path: Path) -> None:
    plan_json = (
        '{"status": "plan", "steps": ['
        '{"action": "launch_browser", "arguments": {"browser": "edge"}},'
        '{"action": "navigate_to", "arguments": {"url": "https://www.amazon.in", "browser": "edge"}},'
        '{"action": "type_text", "arguments": {"text": "gum", "browser": "edge"}},'
        '{"action": "press_key", "arguments": {"key": "ENTER", "browser": "edge"}}'
        "]}"
    )
    pipe, ctrl, _, input_backend = _make_pipeline(
        tmp_path,
        lambda req: httpx.Response(200, json={"message": {"content": plan_json}}),
        fg_process="msedge.exe",
        active_browser="edge",
        launch_first=False,
    )
    ctrl.actions._type_text = lambda exe, text: (_ for _ in ()).throw(RuntimeError("Text entry verification failed"))
    res = pipe.handle_text("Open Edge, go to amazon.in, type gum and press enter.")
    assert res.status == "partial_failure"
    assert res.execution is not None
    assert res.execution.success is False
    assert ("press", "enter") not in input_backend.events
