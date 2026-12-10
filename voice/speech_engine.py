"""Local speech-to-text engine abstraction for VoxControl.

Uses in-memory 16 kHz mono float32 PCM NumPy arrays to avoid unnecessary
audio-file decoding. Keeps the engine behind a Protocol so the backend can
be swapped before commercial packaging.
"""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any, Callable, Protocol

import numpy as np

DEFAULT_WHISPER_MODEL = "Systran/faster-whisper-tiny.en"
EXPECTED_SAMPLE_RATE = 16000


class SpeechRecognitionError(Exception):
    """Raised when speech-to-text model loading or transcription fails."""


@dataclass(frozen=True)
class TranscriptionResult:
    """Result of transcribing an in-memory audio buffer."""

    text: str
    language: str
    audio_duration_seconds: float
    inference_seconds: float


class SpeechEngine(Protocol):
    """Protocol for pluggable local speech-to-text backends."""

    def transcribe(self, audio: np.ndarray, sample_rate: int = EXPECTED_SAMPLE_RATE) -> TranscriptionResult:
        """Transcribe a 1D float32 mono PCM array into text."""


def _default_whisper_factory(model_id: str, device: str, compute_type: str) -> Any:
    from faster_whisper import WhisperModel

    return WhisperModel(model_id, device=device, compute_type=compute_type)


class FasterWhisperEngine:
    """Offline CPU speech-to-text engine backed by faster-whisper (tiny.en default)."""

    def __init__(
        self,
        model_id: str = DEFAULT_WHISPER_MODEL,
        device: str = "cpu",
        compute_type: str = "int8",
        model_factory: Callable[[str, str, str], Any] | None = None,
    ) -> None:
        self.model_id = model_id
        self.device = device
        self.compute_type = compute_type
        self._model_factory = model_factory or _default_whisper_factory
        self._model: Any = None

    def load_model(self) -> Any:
        """Lazy-load the WhisperModel on first use."""
        if self._model is None:
            try:
                self._model = self._model_factory(self.model_id, self.device, self.compute_type)
            except Exception as exc:
                raise SpeechRecognitionError(
                    f"Failed to load speech model {self.model_id!r}: {exc}"
                ) from exc
        return self._model

    def transcribe(
        self,
        audio: np.ndarray,
        sample_rate: int = EXPECTED_SAMPLE_RATE,
    ) -> TranscriptionResult:
        """Transcribe in-memory 16 kHz mono float32 PCM audio."""
        if sample_rate != EXPECTED_SAMPLE_RATE:
            raise SpeechRecognitionError(
                f"Expected {EXPECTED_SAMPLE_RATE} Hz audio, got {sample_rate} Hz."
            )

        pcm = np.asarray(audio, dtype=np.float32).reshape(-1)
        duration = float(pcm.size) / float(sample_rate) if pcm.size else 0.0
        if pcm.size == 0:
            return TranscriptionResult(
                text="",
                language="en",
                audio_duration_seconds=0.0,
                inference_seconds=0.0,
            )

        model = self.load_model()
        start = time.perf_counter()
        try:
            segments, info = model.transcribe(
                pcm,
                language="en",
                beam_size=1,
                vad_filter=False,
            )
            text = " ".join(seg.text.strip() for seg in segments if seg.text and seg.text.strip()).strip()
        except Exception as exc:
            raise SpeechRecognitionError(f"Speech transcription failed: {exc}") from exc
        elapsed = time.perf_counter() - start

        detected_lang = getattr(info, "language", "en") or "en"
        return TranscriptionResult(
            text=text,
            language=detected_lang,
            audio_duration_seconds=duration,
            inference_seconds=elapsed,
        )
