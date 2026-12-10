"""Tests for microphone capture, speech-to-text, and voice-to-pipeline integration."""

from pathlib import Path
from types import SimpleNamespace

import httpx
import numpy as np
import pytest

from ai.intent_interpreter import IntentInterpreter
from ai.ollama_client import OllamaClient
from browsers.browser_actions import BrowserActions
from browsers.windows_automation import WindowInfo
from browsers.browser_controller import BrowserController
from browsers.browser_detector import BrowserDetector
from browsers.browser_launcher import BrowserLauncher
from core.action_executor import ActionExecutor
from core.command_mapper import CommandMapper
from core.command_pipeline import TextCommandPipeline
from voice.microphone import AudioRecording, MicrophoneError, MicrophoneRecorder, is_empty_or_silent
from voice.speech_engine import FasterWhisperEngine, SpeechRecognitionError
from voice.speech_processor import SpeechProcessor


class _FakeStream:
    def __init__(self, callback, fail_on_start: bool = False) -> None:
        self.callback = callback
        self.fail_on_start = fail_on_start
        self.started = False
        self.stopped = False
        self.closed = False

    def start(self) -> None:
        if self.fail_on_start:
            raise RuntimeError("PortAudio input device unavailable")
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def close(self) -> None:
        self.closed = True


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


def test_microphone_records_16khz_mono_and_handles_errors() -> None:
    holder: dict[str, _FakeStream] = {}

    def ok_factory(sr, ch, cb):
        s = _FakeStream(cb)
        holder["stream"] = s
        return s

    rec = MicrophoneRecorder(stream_factory=ok_factory)
    with pytest.raises(MicrophoneError):
        rec.stop()

    rec.start()
    assert rec.is_recording is True
    with pytest.raises(MicrophoneError):
        rec.start()

    # Simulate 0.5s of 16 kHz mono audio
    chunk = np.full((8000, 1), 0.1, dtype=np.float32)
    holder["stream"].callback(chunk, 8000, None, None)

    recording = rec.stop()
    assert rec.is_recording is False
    assert recording.sample_rate == 16000
    assert recording.audio.dtype == np.float32
    assert recording.audio.ndim == 1
    assert recording.duration_seconds == pytest.approx(0.5)
    assert is_empty_or_silent(recording) is False

    # Error when no microphone device
    bad_rec = MicrophoneRecorder(stream_factory=lambda sr, ch, cb: _FakeStream(cb, fail_on_start=True))
    with pytest.raises(MicrophoneError):
        bad_rec.start()


def test_empty_and_silent_audio_detection() -> None:
    empty = AudioRecording(audio=np.zeros(0, dtype=np.float32), sample_rate=16000, duration_seconds=0.0)
    too_short = AudioRecording(audio=np.full(1600, 0.2, dtype=np.float32), sample_rate=16000, duration_seconds=0.1)
    silent = AudioRecording(audio=np.zeros(8000, dtype=np.float32), sample_rate=16000, duration_seconds=0.5)
    assert is_empty_or_silent(empty) is True
    assert is_empty_or_silent(too_short) is True
    assert is_empty_or_silent(silent) is True


def test_faster_whisper_engine_validation_and_error_handling() -> None:
    # Bad sample rate rejected
    eng = FasterWhisperEngine(model_factory=lambda *a: None)
    with pytest.raises(SpeechRecognitionError):
        eng.transcribe(np.ones(1600, dtype=np.float32), sample_rate=44100)

    # Empty array returns empty without loading model
    empty_res = eng.transcribe(np.zeros(0, dtype=np.float32), sample_rate=16000)
    assert empty_res.text == ""

    # Model load error
    bad_load = FasterWhisperEngine(model_factory=lambda *a: (_ for _ in ()).throw(RuntimeError("load failed")))
    with pytest.raises(SpeechRecognitionError):
        bad_load.transcribe(np.ones(8000, dtype=np.float32), sample_rate=16000)

    # Transcribe error
    class _ErrModel:
        def transcribe(self, *a, **kw):
            raise RuntimeError("decode failed")

    bad_tx = FasterWhisperEngine(model_factory=lambda *a: _ErrModel())
    with pytest.raises(SpeechRecognitionError):
        bad_tx.transcribe(np.ones(8000, dtype=np.float32), sample_rate=16000)

    # Successful transcribe
    class _OkModel:
        def transcribe(self, *a, **kw):
            segs = [SimpleNamespace(text=" Search Google "), SimpleNamespace(text="for Python tutorials.")]
            return segs, SimpleNamespace(language="en")

    ok_eng = FasterWhisperEngine(model_factory=lambda *a: _OkModel())
    res = ok_eng.transcribe(np.ones(8000, dtype=np.float32), sample_rate=16000)
    assert res.text == "Search Google for Python tutorials."
    assert res.language == "en"
    assert res.inference_seconds >= 0.0


def _make_voice_pipeline(tmp_path: Path, ollama_payload: str, stream_cb_audio: np.ndarray | None, fail_mic: bool = False, fail_stt: bool = False):
    edge_exe = tmp_path / "msedge.exe"
    edge_exe.write_text("exe", encoding="utf-8")
    detector = BrowserDetector(
        registry_reader=lambda exe: [("registry:HKLM", str(edge_exe))] if exe == "msedge.exe" else [],
        which_fn=lambda _: None,
        environ={},
    )
    win = WindowInfo(hwnd=1, pid=1234, executable_name="msedge.exe", title="Edge")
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
    controller = BrowserController(launcher=launcher, actions=actions)
    controller.set_active_browser("edge")
    launch_res = launcher.launch("edge")
    controller.sessions["edge"] = launch_res
    actions.attach_session(launch_res)

    ollama_called = {"count": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        ollama_called["count"] += 1
        return httpx.Response(200, json={"message": {"content": ollama_payload}})

    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(base_url="http://127.0.0.1:11434", transport=transport)
    pipeline = TextCommandPipeline(
        interpreter=IntentInterpreter(OllamaClient(http_client=http_client)),
        executor=ActionExecutor(controller=controller, mapper=CommandMapper()),
    )

    stream_holder: dict[str, _FakeStream] = {}

    def stream_factory(sr, ch, cb):
        s = _FakeStream(cb, fail_on_start=fail_mic)
        stream_holder["stream"] = s
        return s

    recorder = MicrophoneRecorder(stream_factory=stream_factory)

    class _FakeModel:
        def transcribe(self, *a, **kw):
            if fail_stt:
                raise RuntimeError("STT failure")
            return [SimpleNamespace(text="Search Google for Python tutorials.")], SimpleNamespace(language="en")

    engine = FasterWhisperEngine(model_factory=lambda *a: _FakeModel())
    processor = SpeechProcessor(recorder=recorder, engine=engine, pipeline=pipeline)

    def simulate_speak():
        processor.start_listening()
        if stream_cb_audio is not None:
            stream_holder["stream"].callback(stream_cb_audio, len(stream_cb_audio), None, None)

    return processor, simulate_speak, mock_page, ollama_called


def test_speech_processor_end_to_end_and_error_paths(tmp_path: Path) -> None:
    spoken = np.full((8000, 1), 0.1, dtype=np.float32)
    payload = '{"status": "action", "action": "search_web", "arguments": {"query": "Python tutorials", "engine": "google", "browser": "active"}}'

    # 1. Success path
    proc, speak, mock_page, ollama_called = _make_voice_pipeline(tmp_path, payload, spoken)
    speak()
    res = proc.stop_and_process()
    assert res.status == "success"
    assert res.transcript == "Search Google for Python tutorials."
    assert ollama_called["count"] == 1
    assert ("goto", "https://www.google.com/search?q=Python+tutorials") in mock_page.calls

    # 2. Empty / silent audio
    proc_empty, speak_empty, _, ollama_empty = _make_voice_pipeline(
        tmp_path, payload, np.zeros((8000, 1), dtype=np.float32)
    )
    speak_empty()
    r_empty = proc_empty.stop_and_process()
    assert r_empty.status == "empty_audio"
    assert ollama_empty["count"] == 0

    # 3. Microphone error
    proc_mic, _, _, ollama_mic = _make_voice_pipeline(tmp_path, payload, spoken, fail_mic=True)
    with pytest.raises(MicrophoneError):
        proc_mic.start_listening()
    assert ollama_mic["count"] == 0

    # 4. Recognition failure
    proc_stt, speak_stt, _, ollama_stt = _make_voice_pipeline(tmp_path, payload, spoken, fail_stt=True)
    speak_stt()
    r_stt = proc_stt.stop_and_process()
    assert r_stt.status == "error"
    assert r_stt.error_type == "SpeechRecognitionError"
    assert ollama_stt["count"] == 0

    # 5. Cancellation
    proc_cancel, speak_cancel, mock_cancel, ollama_cancel = _make_voice_pipeline(tmp_path, payload, spoken)
    speak_cancel()
    proc_cancel.cancel()
    r_cancel = proc_cancel.stop_and_process()
    assert r_cancel.status == "cancelled"
    assert ollama_cancel["count"] == 0
    assert mock_cancel.calls == []
