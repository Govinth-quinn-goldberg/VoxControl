"""GUI and wiring tests for VoxControlWindow and app.py (no physical microphone required)."""

from pathlib import Path
import time
import tkinter as tk
from types import SimpleNamespace

import httpx
import numpy as np
import pytest

import app as vox_app
from ai.intent_interpreter import IntentInterpreter
from ai.ollama_client import OllamaClient
from browsers.browser_actions import BrowserActions
from browsers.windows_automation import WindowInfo
from browsers.browser_controller import BrowserController
from browsers.browser_detector import BrowserDetector, BrowserInfo
from browsers.browser_launcher import BrowserLauncher
from core.action_executor import ActionExecutor
from core.command_mapper import CommandMapper
from core.command_pipeline import TextCommandPipeline
from interface.main_window import VoxControlWindow
from voice.microphone import MicrophoneRecorder
from voice.speech_engine import FasterWhisperEngine
from voice.speech_processor import SpeechProcessor


class _FakeStream:
    def __init__(self, callback, fail: bool = False) -> None:
        self.callback = callback
        self.fail = fail

    def start(self) -> None:
        if self.fail:
            raise RuntimeError("No microphone detected")

    def stop(self) -> None:
        pass

    def close(self) -> None:
        pass


class _MockInputBackend:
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


@pytest.fixture(scope="module")
def tk_root():
    try:
        root = tk.Tk()
        root.withdraw()
    except tk.TclError as exc:
        pytest.skip(f"Tkinter display unavailable: {exc}")
    yield root
    try:
        root.destroy()
    except tk.TclError:
        pass


def _make_window(tk_root: tk.Tk, tmp_path: Path, fail_mic: bool = False):
    top = tk.Toplevel(tk_root)
    top.withdraw()
    edge_exe = tmp_path / "msedge.exe"
    edge_exe.write_text("exe", encoding="utf-8")
    chrome_exe = tmp_path / "chrome.exe"
    chrome_exe.write_text("exe", encoding="utf-8")

    browser_info = {
        "brave": BrowserInfo("brave", "Brave", "chromium", False, None, error="Not installed"),
        "chrome": BrowserInfo("chrome", "Google Chrome", "chromium", True, chrome_exe, "registry:HKLM"),
        "edge": BrowserInfo("edge", "Microsoft Edge", "chromium", True, edge_exe, "registry:HKLM"),
        "firefox": BrowserInfo("firefox", "Mozilla Firefox", "firefox", False, None, error="Not installed"),
    }

    detector = BrowserDetector(
        registry_reader=lambda exe: [("registry:HKLM", str(chrome_exe))] if exe == "chrome.exe" else [],
        which_fn=lambda _: None,
        environ={},
    )
    win = WindowInfo(hwnd=1, pid=1234, executable_name="chrome.exe", title="Google Chrome")
    launcher = BrowserLauncher(
        detector=detector,
        profile_root=tmp_path / "profiles",
        popen_fn=lambda cmd: SimpleNamespace(pid=1234, poll=lambda: None),
        find_windows_fn=lambda exe, preferred_pid=None: [],
        wait_window_fn=lambda exe, **kw: win,
        activate_window_fn=lambda hwnd, exe: win,
    )
    mock_page = SimpleNamespace(calls=[])
    input_backend = _MockInputBackend()
    actions = BrowserActions(
        find_windows_fn=lambda exe, preferred_pid=None: [win],
        activate_window_fn=lambda hwnd, exe: win,
        verify_foreground_fn=lambda exe: win,
        enter_url_fn=lambda url, exe: mock_page.calls.append(("goto", url)) or win,
        send_hotkey_fn=lambda exe, *keys: input_backend.events.append(("hotkey", keys)) or win,
        press_key_fn=lambda exe, key: input_backend.events.append(("press", key)) or win,
        type_text_fn=lambda exe, text: input_backend.events.append(("type", text)) or win,
        scroll_fn=lambda exe, clicks: input_backend.events.append(("scroll", clicks)) or win,
    )
    actions._test_calls = mock_page.calls  # type: ignore[attr-defined]
    controller = BrowserController(launcher=launcher, actions=actions)
    launch_res = launcher.launch("chrome")
    controller.sessions["chrome"] = launch_res
    actions.attach_session(launch_res)
    executor = ActionExecutor(controller=controller, mapper=CommandMapper())

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": '{"status": "action", "action": "search_web", "arguments": {"query": "Python tutorials", "engine": "google", "browser": "active"}}'
                }
            },
        )

    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(base_url="http://127.0.0.1:11434", transport=transport)
    pipeline = TextCommandPipeline(
        interpreter=IntentInterpreter(OllamaClient(http_client=http_client)),
        executor=executor,
    )

    stream_holder: dict[str, _FakeStream] = {}

    def stream_factory(sr, ch, cb):
        s = _FakeStream(cb, fail=fail_mic)
        stream_holder["stream"] = s
        return s

    recorder = MicrophoneRecorder(stream_factory=stream_factory)
    engine = FasterWhisperEngine(
        model_factory=lambda *a: SimpleNamespace(
            transcribe=lambda *x, **kw: (
                [SimpleNamespace(text="Search Google for Python tutorials.")],
                SimpleNamespace(language="en"),
            )
        )
    )
    processor = SpeechProcessor(recorder=recorder, engine=engine, pipeline=pipeline)

    window = VoxControlWindow(
        root=top,
        speech_processor=processor,
        text_pipeline=pipeline,
        browser_info=browser_info,
        health_check_fn=lambda: (True, "Ollama ready (llama3.2:3b)"),
    )
    return top, window, stream_holder, input_backend


def test_gui_toggle_recording_executes_off_main_thread_and_updates_ui(tk_root: tk.Tk, tmp_path: Path) -> None:
    root, window, stream_holder, input_backend = _make_window(tk_root, tmp_path)
    try:
        assert window.text_pipeline.executor.controller.active_browser == "chrome"

        # First click starts recording
        window.toggle_recording()
        assert window._is_listening is True
        assert "LISTENING" in window.mic_status_var.get()

        spoken = np.full((8000, 1), 0.1, dtype=np.float32)
        stream_holder["stream"].callback(spoken, 8000, None, None)

        # Second click stops recording and processes
        window.toggle_recording()
        assert window._is_listening is False
        assert window._worker_busy is True

        # Duplicate toggle while processing is ignored
        window.toggle_recording()
        assert window._is_listening is False

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            window.process_pending_events()
            tk_root.update()
            if window._get_text(window.transcript_text) != "":
                break
            time.sleep(0.02)

        assert window._get_text(window.transcript_text) == "Search Google for Python tutorials."
        assert "search_web" in window._get_text(window.plan_text)
        assert "Python tutorials" in window._get_text(window.status_text)
        assert "Search Google for Python tutorials." in window._get_text(window.history_text)
        assert ("goto", "https://www.google.com/search?q=Python+tutorials") in window.text_pipeline.executor.controller.actions._test_calls
    finally:
        window.shutdown()
        root.destroy()


def test_gui_selectable_copyable_text_and_profile_selection(tk_root: tk.Tk, tmp_path: Path) -> None:
    root, window, _, _ = _make_window(tk_root, tmp_path)
    try:
        window._set_text(window.transcript_text, "Copyable speech text")
        window.transcript_text.tag_add("sel", "1.0", "end-1c")
        window._copy_from_text(window.transcript_text)
        assert root.clipboard_get() == "Copyable speech text"

        # Profile selector is populated with VoxControl Isolated (default)
        assert "VoxControl Isolated (default)" in window.selected_profile_var.get()
        assert "Google Chrome" in window.active_target_var.get()

        # Optional text command input works cleanly
        window.text_command_var.set("Search Google for Python tutorials.")
        window.submit_text_command()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and window._worker_busy:
            window.process_pending_events()
            tk_root.update()
            time.sleep(0.02)
        assert "SUCCESS" in window._get_text(window.status_text)
    finally:
        window.shutdown()
        root.destroy()


def test_gui_handles_microphone_error_and_stop_cancellation(tk_root: tk.Tk, tmp_path: Path) -> None:
    root1, win1, _, _ = _make_window(tk_root, tmp_path, fail_mic=True)
    try:
        win1.toggle_recording()
        assert win1._is_listening is False
        assert "error" in win1.mic_status_var.get().lower()
        assert win1._get_text(win1.history_text) != ""
    finally:
        win1.shutdown()
        root1.destroy()

    root2, win2, _, _ = _make_window(tk_root, tmp_path, fail_mic=False)
    try:
        win2.toggle_recording()
        assert win2._is_listening is True
        win2.on_stop_clicked()
        assert win2._is_listening is False
        assert win2.text_pipeline.executor.is_stopped is True
        assert "stopped" in win2.mic_status_var.get().lower()
    finally:
        win2.shutdown()
        root2.destroy()


def test_gui_stop_during_worker_preserves_stopped_status(tk_root: tk.Tk, tmp_path: Path) -> None:
    root, window, _, _ = _make_window(tk_root, tmp_path, fail_mic=False)
    try:
        def slow_process(progress_callback=None):
            time.sleep(0.15)
            from voice.speech_processor import SpeechProcessingResult

            return SpeechProcessingResult(status="success", transcript="Open Chrome", message="Done")

        window.speech_processor.stop_and_process = slow_process  # type: ignore[method-assign]
        window.toggle_recording()
        window.toggle_recording()
        assert window._worker_busy is True

        window.on_stop_clicked()
        assert "STOPPED" in window.mic_status_var.get()

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and window._worker_busy:
            window.process_pending_events()
            tk_root.update()
            time.sleep(0.02)

        assert window._worker_busy is False
        assert "STOPPED" in window.mic_status_var.get()
        assert str(window.mic_button.cget("state")) == "normal"
    finally:
        window.shutdown()
        root.destroy()


def test_ollama_prerequisite_check_and_app_wiring(tk_root: tk.Tk) -> None:
    c_ok = OllamaClient(
        model="llama3.2:3b",
        http_client=httpx.Client(
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, json={"models": [{"name": "llama3.2:3b"}]})
            ),
        ),
    )
    ok, msg = vox_app.check_ollama_prerequisite(c_ok)
    assert ok is True
    assert "llama3.2:3b" in msg

    c_missing = OllamaClient(
        model="llama3.2:3b",
        http_client=httpx.Client(
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"models": []})),
        ),
    )
    ok2, msg2 = vox_app.check_ollama_prerequisite(c_missing)
    assert ok2 is False
    assert "missing" in msg2.lower()

    top = tk.Toplevel(tk_root)
    top.withdraw()
    try:
        win = vox_app.build_application(top)
        assert isinstance(win, VoxControlWindow)
    finally:
        win.shutdown()
        top.destroy()
