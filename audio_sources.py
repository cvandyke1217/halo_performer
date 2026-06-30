"""
audio_sources.py — windowed audio producers for the host-side tuner driver.

Each source yields fixed-length windows of mono ``float64`` samples (scaled to
roughly [-1, 1]) together with the sample rate, so they all plug into
``tuner_core.detect_pitch`` identically:

    for window, sr in source:
        freq = detect_pitch(window, sr)

Sources:
    synth_windows(...)  — a synthesized sine sweep / steady tone (no deps)
    wav_windows(path)   — a .wav file on disk (stdlib ``wave``)
    MicSource(...)      — your computer's live microphone (needs ``sounddevice``)

The glasses' own microphone is handled separately in ``paired_tuner.py`` via the
SDK's ``RxAudio`` BLE stream — it isn't a source here.
"""
from __future__ import annotations

import math
import wave
from collections.abc import Iterator

import numpy as np

# A ~80 ms analysis window holds several periods of the lowest guitar note
# (~82 Hz) while staying responsive. Used as the default everywhere.
DEFAULT_WINDOW_SECONDS = 0.08


def _window_len(sample_rate: float, window_seconds: float) -> int:
    return max(2, int(round(sample_rate * window_seconds)))


def synth_windows(
    freq: float | list[float],
    *,
    sample_rate: int = 8000,
    duration: float = 1.0,
    window_seconds: float = DEFAULT_WINDOW_SECONDS,
    harmonics: int = 4,
    noise: float = 0.0,
) -> Iterator[tuple[np.ndarray, int]]:
    """
    Yield windows of a synthesized tone — handy for demos and tests.

    ``freq`` may be a single frequency (steady tone) or a list of frequencies
    (linearly swept across ``duration``). A few decaying harmonics are added so
    the timbre is closer to a plucked string than a pure sine.
    """
    n = int(sample_rate * duration)
    t = np.arange(n) / sample_rate

    if isinstance(freq, (int, float)):
        inst_freq = np.full(n, float(freq))
    else:
        inst_freq = np.interp(np.linspace(0, 1, n), np.linspace(0, 1, len(freq)), freq)

    phase = 2 * np.pi * np.cumsum(inst_freq) / sample_rate
    wave_arr = np.zeros(n)
    for h in range(1, harmonics + 1):
        wave_arr += (1.0 / h) * np.sin(h * phase)
    wave_arr /= np.max(np.abs(wave_arr)) or 1.0

    if noise > 0:
        # Deterministic-ish pseudo noise (no global RNG seeding needed).
        idx = np.arange(n)
        wave_arr = wave_arr + noise * np.sin(idx * 12.9898) * np.cos(idx * 78.233)

    step = _window_len(sample_rate, window_seconds)
    for start in range(0, n - step + 1, step):
        yield wave_arr[start : start + step], sample_rate


_CHROMATIC = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def _note_freq(name: str, octave: int) -> float:
    midi = _CHROMATIC.index(name) + 12 * (octave + 1)
    return 440.0 * 2 ** ((midi - 69) / 12.0)


def synth_chord_windows(
    notes: list[tuple[str, int]],
    *,
    sample_rate: int = 8000,
    duration: float = 0.8,
    window_seconds: float = DEFAULT_WINDOW_SECONDS,
    harmonics: int = 3,
) -> Iterator[tuple[np.ndarray, int]]:
    """
    Yield windows of a synthesized chord — a sum of notes (name, octave) with a
    few decaying harmonics each. Handy for chord-detection demos and tests.
    """
    n = int(sample_rate * duration)
    t = np.arange(n) / sample_rate
    wave_arr = np.zeros(n)
    for name, octave in notes:
        f = _note_freq(name, octave)
        for h in range(1, harmonics + 1):
            wave_arr += (1.0 / h) * np.sin(2 * np.pi * h * f * t)
    wave_arr /= np.max(np.abs(wave_arr)) or 1.0

    step = _window_len(sample_rate, window_seconds)
    for start in range(0, n - step + 1, step):
        yield wave_arr[start : start + step], sample_rate


def wav_windows(
    path: str,
    *,
    window_seconds: float = DEFAULT_WINDOW_SECONDS,
) -> Iterator[tuple[np.ndarray, int]]:
    """Yield windows from a mono/stereo PCM .wav file (averaged to mono)."""
    with wave.open(path, "rb") as wf:
        sample_rate = wf.getframerate()
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        frames = wf.readframes(wf.getnframes())

    dtype = {1: np.uint8, 2: np.int16, 4: np.int32}.get(sampwidth)
    if dtype is None:
        raise ValueError(f"Unsupported WAV sample width: {sampwidth} bytes")

    data = np.frombuffer(frames, dtype=dtype).astype(np.float64)
    if sampwidth == 1:  # 8-bit WAV is unsigned, centered at 128
        data = data - 128.0
        data /= 128.0
    else:
        data /= float(1 << (8 * sampwidth - 1))

    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)

    step = _window_len(sample_rate, window_seconds)
    for start in range(0, len(data) - step + 1, step):
        yield data[start : start + step], sample_rate


class MicSource:
    """
    Live microphone capture via ``sounddevice`` (PortAudio).

    Optional dependency — install with ``uv pip install sounddevice`` (or add it
    to your project). Used as a context manager:

        with MicSource() as mic:
            for window, sr in mic:
                ...
    """

    def __init__(
        self,
        *,
        sample_rate: int = 16000,
        window_seconds: float = DEFAULT_WINDOW_SECONDS,
        device: int | str | None = None,
    ) -> None:
        try:
            import sounddevice  # noqa: F401
        except ImportError as exc:  # pragma: no cover - environment dependent
            raise ImportError(
                "Live microphone capture needs the 'sounddevice' package.\n"
                "Install it with:  uv pip install sounddevice"
            ) from exc

        self._sd = sounddevice
        self.sample_rate = sample_rate
        self.blocksize = _window_len(sample_rate, window_seconds)
        self.device = device
        self._stream = None

    def __enter__(self) -> "MicSource":
        self._stream = self._sd.InputStream(
            samplerate=self.sample_rate,
            channels=1,
            dtype="float32",
            blocksize=self.blocksize,
            device=self.device,
        )
        self._stream.start()
        return self

    def __exit__(self, *exc) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

    def __iter__(self) -> Iterator[tuple[np.ndarray, int]]:
        assert self._stream is not None, "Use MicSource as a context manager"
        while True:
            block, _overflowed = self._stream.read(self.blocksize)
            yield block[:, 0].astype(np.float64), self.sample_rate
