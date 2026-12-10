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
from browsers.browser_actions import BrowserActions, ForegroundWindowInfo
from browsers.browser_controller import BrowserController
from browsers.browser_detector import BrowserDetector, BrowserInfo
from browsers.browser_launcher import BrowserLauncher
from core.action_executor import ActionExecutor
from core.command_mapper import CommandMapper
from core.command_pipeline import TextCommandPipeline
from interface.main_window import VoxControlWindow
from voice.microphone import MicrophoneError, MicrophoneRecorder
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
        registry_reader=lambda exe: [("registry:HKLM", str(edge_exe))] if exe == "msedge.exe" else [],
        which_fn=lambda _: None,
        environ={},
    )
    launcher = BrowserLauncher(detector=detector, profile_root=tmp_path / "profiles")
    input_backend = _MockInputBackend()
    actions = BrowserActions(
        foreground_inspector=lambda: ForegroundWindowInfo(1, "chrome.exe", "Google Chrome"),
        input_backend=input_backend,
    )
    controller = BrowserController(launcher=launcher, actions=actions)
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


def test_gui_push_to_talk_executes_off_main_thread_and_updates_ui(tk_root: tk.Tk, tmp_path: Path) -> None:
    root, window, stream_holder, input_backend = _make_window(tk_root, tmp_path)
    try:
        # Initial browser selection picks first installed browser (chrome)
        assert window.text_pipeline.executor.controller.active_browser == "chrome"

        window.start_push_to_talk()
        assert window._is_listening is True
        spoken = np.full((8000, 1), 0.1, dtype=np.float32)
        stream_holder["stream"].callback(spoken, 8000, None, None)

        window.stop_push_to_talk()

        # Pump queue until background worker completes
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            window.process_pending_events()
            tk_root.update()
            if window.transcript_var.get() != "—":
                break
            time.sleep(0.02)

        assert window.transcript_var.get() == "Search Google for Python tutorials."
        assert "search_web" in window.action_var.get()
        assert "Python tutorials" in window.execution_status_var.get()
        assert window.history_listbox.size() >= 1
        assert ("write", "https://www.google.com/search?q=Python+tutorials") in input_backend.events
    finally:
        window.shutdown()
        root.destroy()


def test_gui_handles_microphone_error_and_stop_cancellation(tk_root: tk.Tk, tmp_path: Path) -> None:
    # Microphone error
    root1, win1, _, _ = _make_window(tk_root, tmp_path, fail_mic=True)
    try:
        win1.start_push_to_talk()
        assert win1._is_listening is False
        assert "error" in win1.mic_status_var.get().lower()
        assert win1.history_listbox.size() >= 1
    finally:
        win1.shutdown()
        root1.destroy()

    # Stop cancellation
    root2, win2, _, _ = _make_window(tk_root, tmp_path, fail_mic=False)
    try:
        win2.start_push_to_talk()
        assert win2._is_listening is True
        win2.on_stop_clicked()
        assert win2._is_listening is False
        assert win2.text_pipeline.executor.is_stopped is True
        assert "stopped" in win2.mic_status_var.get().lower()
    finally:
        win2.shutdown()
        root2.destroy()


def test_ollama_prerequisite_check_and_app_wiring(tk_root: tk.Tk) -> None:
    # Ready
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

    # Missing model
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

    # App wiring
    top = tk.Toplevel(tk_root)
    top.withdraw()
    try:
        win = vox_app.build_application(top)
        assert isinstance(win, VoxControlWindow)
    finally:
        win.shutdown()
        top.destroy()
