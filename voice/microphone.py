"""Push-to-talk in-memory microphone capture using sounddevice (16 kHz mono float32)."""

from __future__ import annotations

from dataclasses import dataclass
import threading
from typing import Any, Callable

import numpy as np


class MicrophoneError(Exception):
    """Raised when audio capture fails (e.g., missing microphone or driver error)."""


@dataclass(frozen=True)
class AudioRecording:
    """In-memory 16 kHz mono float32 PCM recording."""

    audio: np.ndarray
    sample_rate: int
    duration_seconds: float


def is_empty_or_silent(
    recording: AudioRecording,
    min_duration_seconds: float = 0.2,
    min_rms: float = 1e-4,
) -> bool:
    """Return True if the recording has too little audio or is effectively silent."""
    if recording.audio.size == 0 or recording.duration_seconds < min_duration_seconds:
        return True
    rms = float(np.sqrt(np.mean(np.square(recording.audio, dtype=np.float64))))
    return rms < min_rms


def _default_stream_factory(
    sample_rate: int,
    channels: int,
    callback: Callable[[np.ndarray, int, Any, Any], None],
) -> Any:
    import sounddevice as sd

    return sd.InputStream(
        samplerate=sample_rate,
        channels=channels,
        dtype="float32",
        callback=callback,
    )


class MicrophoneRecorder:
    """Thread-safe push-to-talk microphone recorder capturing 16 kHz mono PCM."""

    def __init__(
        self,
        sample_rate: int = 16000,
        channels: int = 1,
        stream_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.sample_rate = sample_rate
        self.channels = channels
        self._stream_factory = stream_factory or _default_stream_factory
        self._lock = threading.Lock()
        self._chunks: list[np.ndarray] = []
        self._stream: Any = None
        self._recording = False

    @property
    def is_recording(self) -> bool:
        """Return True while the microphone stream is actively recording."""
        with self._lock:
            return self._recording

    def _audio_callback(self, indata: np.ndarray, frames: int, time_info: Any, status: Any) -> None:
        with self._lock:
            if self._recording:
                self._chunks.append(indata.copy())

    def start(self) -> None:
        """Begin capturing in-memory audio from the default input device."""
        with self._lock:
            if self._recording:
                raise MicrophoneError("Microphone is already recording.")
            self._chunks = []
            try:
                stream = self._stream_factory(
                    self.sample_rate,
                    self.channels,
                    self._audio_callback,
                )
                stream.start()
            except Exception as exc:
                self._stream = None
                self._recording = False
                raise MicrophoneError(f"Failed to start microphone capture: {exc}") from exc

            self._stream = stream
            self._recording = True

    def stop(self) -> AudioRecording:
        """Stop recording and return the concatenated 1D float32 mono audio buffer."""
        with self._lock:
            if not self._recording:
                raise MicrophoneError("Microphone is not currently recording.")
            stream = self._stream
            self._recording = False
            self._stream = None
            chunks = list(self._chunks)
            self._chunks = []

        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception as exc:
                raise MicrophoneError(f"Failed to stop microphone stream cleanly: {exc}") from exc

        if not chunks:
            empty = np.zeros(0, dtype=np.float32)
            return AudioRecording(audio=empty, sample_rate=self.sample_rate, duration_seconds=0.0)

        merged = np.concatenate(chunks, axis=0)
        if merged.ndim > 1:
            merged = np.mean(merged, axis=1)
        merged = np.asarray(merged, dtype=np.float32).reshape(-1)
        duration = float(merged.size) / float(self.sample_rate)
        return AudioRecording(audio=merged, sample_rate=self.sample_rate, duration_seconds=duration)

    def cancel(self) -> None:
        """Stop recording and discard any captured audio."""
        with self._lock:
            stream = self._stream
            self._recording = False
            self._stream = None
            self._chunks = []

        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
