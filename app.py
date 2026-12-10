"""Application entry point for VoxControl."""

from __future__ import annotations

import tkinter as tk

from ai.intent_interpreter import IntentInterpreter
from ai.ollama_client import OllamaClient, OllamaError
from browsers.browser_actions import BrowserActions
from browsers.browser_controller import BrowserController
from browsers.browser_detector import BrowserDetector
from browsers.browser_launcher import BrowserLauncher
from core.action_executor import ActionExecutor
from core.command_mapper import CommandMapper
from core.command_pipeline import TextCommandPipeline
from interface.main_window import VoxControlWindow
from voice.microphone import MicrophoneRecorder
from voice.speech_engine import FasterWhisperEngine
from voice.speech_processor import SpeechProcessor


def check_ollama_prerequisite(client: OllamaClient) -> tuple[bool, str]:
    """Verify local Ollama server reachability and configured model availability."""
    try:
        _, models = client.check_health()
    except OllamaError as exc:
        return False, f"Ollama unavailable: {exc}"

    if any(m == client.model or m.startswith(f"{client.model}:") for m in models):
        return True, f"Ollama ready ({client.model})"
    return (
        False,
        f"Model {client.model!r} missing in Ollama (run: ollama pull {client.model})",
    )


def build_application(root: tk.Tk) -> VoxControlWindow:
    """Wire all Stage 1-6 components into the Stage 7 Tkinter window."""
    detector = BrowserDetector()
    browser_info = detector.detect_all()

    launcher = BrowserLauncher(detector=detector)
    controller = BrowserController(launcher=launcher, actions=BrowserActions())
    executor = ActionExecutor(controller=controller, mapper=CommandMapper())

    ollama_client = OllamaClient(model="llama3.2:3b", timeout_seconds=60.0)
    interpreter = IntentInterpreter(client=ollama_client)
    text_pipeline = TextCommandPipeline(interpreter=interpreter, executor=executor)

    recorder = MicrophoneRecorder()
    speech_engine = FasterWhisperEngine()
    speech_processor = SpeechProcessor(
        recorder=recorder,
        engine=speech_engine,
        pipeline=text_pipeline,
    )

    return VoxControlWindow(
        root=root,
        speech_processor=speech_processor,
        text_pipeline=text_pipeline,
        browser_info=browser_info,
        health_check_fn=lambda: check_ollama_prerequisite(ollama_client),
    )


def main() -> None:
    """Launch the VoxControl desktop application."""
    root = tk.Tk()
    window = build_application(root)
    root.protocol("WM_DELETE_WINDOW", lambda: (window.shutdown(), root.destroy()))
    root.mainloop()


if __name__ == "__main__":
    main()
