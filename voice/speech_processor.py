"""Coordinates microphone capture, speech-to-text, and TextCommandPipeline."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from core.command_pipeline import PipelineResult, TextCommandPipeline
from voice.microphone import MicrophoneError, MicrophoneRecorder, is_empty_or_silent
from voice.speech_engine import SpeechEngine, SpeechRecognitionError, TranscriptionResult


@dataclass(frozen=True)
class SpeechProcessingResult:
    """Combined result of speech capture, transcription, and command execution."""

    status: str  # "success" | "clarify" | "unsupported" | "empty_audio" | "cancelled" | "error"
    transcript: str
    message: str
    transcription: TranscriptionResult | None = None
    pipeline_result: PipelineResult | None = None
    error_type: str | None = None


class SpeechProcessor:
    """Connects push-to-talk MicrophoneRecorder -> SpeechEngine -> TextCommandPipeline."""

    def __init__(
        self,
        recorder: MicrophoneRecorder,
        engine: SpeechEngine,
        pipeline: TextCommandPipeline,
    ) -> None:
        self.recorder = recorder
        self.engine = engine
        self.pipeline = pipeline

    def start_listening(self) -> None:
        """Reset cancellation state and start push-to-talk audio capture."""
        self.pipeline.executor.reset_stop()
        self.recorder.start()

    def cancel(self) -> None:
        """Cancel active recording and signal the executor to stop."""
        self.recorder.cancel()
        self.pipeline.executor.request_stop()

    def stop_and_process(
        self,
        progress_callback: Callable[..., Any] | None = None,
    ) -> SpeechProcessingResult:
        """Stop recording, transcribe locally, and pass text to TextCommandPipeline."""
        if self.pipeline.executor.is_stopped:
            self.recorder.cancel()
            return SpeechProcessingResult(
                status="cancelled",
                transcript="",
                message="Voice command cancelled by user.",
                error_type="ActionCancelledError",
            )

        try:
            recording = self.recorder.stop()
        except MicrophoneError as exc:
            return SpeechProcessingResult(
                status="error",
                transcript="",
                message=str(exc),
                error_type=type(exc).__name__,
            )

        if is_empty_or_silent(recording):
            return SpeechProcessingResult(
                status="empty_audio",
                transcript="",
                message="No speech detected. Please speak clearly while holding the microphone button.",
            )

        try:
            transcription = self.engine.transcribe(recording.audio, recording.sample_rate)
        except SpeechRecognitionError as exc:
            return SpeechProcessingResult(
                status="error",
                transcript="",
                message=str(exc),
                error_type=type(exc).__name__,
            )

        if self.pipeline.executor.is_stopped:
            return SpeechProcessingResult(
                status="cancelled",
                transcript=transcription.text,
                message="Voice command cancelled before execution.",
                transcription=transcription,
                error_type="ActionCancelledError",
            )

        if not transcription.text.strip():
            return SpeechProcessingResult(
                status="empty_audio",
                transcript="",
                message="Could not recognize any words from the audio.",
                transcription=transcription,
            )

        pipeline_res = self.pipeline.handle_text(
            transcription.text,
            progress_callback=progress_callback,
        )
        return SpeechProcessingResult(
            status=pipeline_res.status,
            transcript=transcription.text,
            message=pipeline_res.message,
            transcription=transcription,
            pipeline_result=pipeline_res,
            error_type=pipeline_res.error_type,
        )
