"""
chords.py — chord recognition and progression tracking for the Halo app.

Like ``tuner_core``, this is pure (numpy only) and unit-tested: no audio I/O,
no BLE. The host driver feeds it windows of mono PCM and gets back a chord name.

Approach (classic, intentionally simple for v1):
  1. Build a 12-bin **chromagram** (pitch-class energy profile) from the FFT.
  2. Match it against 24 **triad templates** (major + minor for all 12 roots)
     by cosine similarity. The best match is the chord.
  3. ``ProgressionTracker`` debounces the stream and records the sequence of
     distinct chords as you play — the "progression".

Only major/minor triads for now. Sevenths, sus, etc. are a natural extension:
add their interval sets to ``CHORD_QUALITIES``. Song-section learning
(verse/chorus/bridge) will build on the progression history later.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

# Interval sets (semitones from the root) per chord quality. Suffix shown to the
# user. Add e.g. ("7", [0, 4, 7, 10]) or ("m7", [0, 3, 7, 10]) to extend.
CHORD_QUALITIES: list[tuple[str, list[int]]] = [
    ("", [0, 4, 7]),    # major
    ("m", [0, 3, 7]),   # minor
]

# Guitar-relevant pitch range to fold into the chromagram.
DEFAULT_FMIN = 70.0
DEFAULT_FMAX = 1600.0


@dataclass(frozen=True)
class ChordReading:
    name: str          # e.g. "C", "Am", "G"
    confidence: float  # cosine similarity of best template match, 0..1
    chroma: tuple      # the 12-bin chroma vector (for debugging/inspection)


def _build_templates() -> list[tuple[str, np.ndarray]]:
    templates = []
    for root in range(12):
        for suffix, intervals in CHORD_QUALITIES:
            vec = np.zeros(12)
            for iv in intervals:
                vec[(root + iv) % 12] = 1.0
            vec /= np.linalg.norm(vec)
            templates.append((f"{NOTE_NAMES[root]}{suffix}", vec))
    return templates


_TEMPLATES = _build_templates()


def compute_chroma(
    samples: np.ndarray,
    sample_rate: float,
    *,
    fmin: float = DEFAULT_FMIN,
    fmax: float = DEFAULT_FMAX,
    rms_gate: float = 0.01,
) -> np.ndarray | None:
    """
    Fold the magnitude spectrum into a 12-bin pitch-class profile.

    Returns a unit-normalized 12-vector (index 0 == C), or ``None`` if the
    window is essentially silent.
    """
    x = np.asarray(samples, dtype=np.float64).ravel()
    if x.size < 2:
        return None
    if np.issubdtype(np.asarray(samples).dtype, np.integer):
        x = x / 32768.0
    x = x - x.mean()

    rms = math.sqrt(float(np.mean(x * x)))
    if rms < rms_gate:
        return None

    n = x.size
    nfft = 1 << int(math.ceil(math.log2(n * 2)))
    spec = np.abs(np.fft.rfft(x * np.hanning(n), nfft))
    freqs = np.fft.rfftfreq(nfft, d=1.0 / sample_rate)

    band = (freqs >= fmin) & (freqs <= fmax)
    f = freqs[band]
    mag = spec[band]
    if f.size == 0 or mag.sum() <= 0:
        return None

    # Map each bin to its nearest pitch class and accumulate energy there.
    midi = 69.0 + 12.0 * np.log2(f / 440.0)
    pitch_class = np.mod(np.rint(midi).astype(int), 12)

    chroma = np.zeros(12)
    np.add.at(chroma, pitch_class, mag)

    norm = np.linalg.norm(chroma)
    if norm <= 0:
        return None
    return chroma / norm


def detect_chord(
    samples: np.ndarray,
    sample_rate: float,
    *,
    confidence_gate: float = 0.6,
    **chroma_kwargs,
) -> ChordReading | None:
    """
    Identify the major/minor triad best matching a window of audio.

    Returns a :class:`ChordReading`, or ``None`` if silent or no template
    matches above ``confidence_gate``.
    """
    chroma = compute_chroma(samples, sample_rate, **chroma_kwargs)
    if chroma is None:
        return None

    best_name = ""
    best_score = -1.0
    for name, template in _TEMPLATES:
        score = float(np.dot(chroma, template))  # both unit vectors -> cosine
        if score > best_score:
            best_score = score
            best_name = name

    if best_score < confidence_gate:
        return None
    return ChordReading(name=best_name, confidence=best_score, chroma=tuple(chroma))


@dataclass
class ProgressionTracker:
    """
    Debounce a stream of per-window chord guesses into a stable progression.

    A chord must be detected on ``min_stable`` consecutive windows before it's
    "confirmed". A newly confirmed chord that differs from the last one in the
    progression is appended. ``None`` (silence / low confidence) resets the
    candidate but never erases history.
    """

    min_stable: int = 3
    max_display: int = 8
    history: list[str] = field(default_factory=list)
    _candidate: str | None = field(default=None, repr=False)
    _count: int = field(default=0, repr=False)
    _confirmed: str | None = field(default=None, repr=False)

    def update(self, chord: str | None) -> list[str]:
        """Feed one window's chord guess; return the progression so far."""
        if chord is None:
            self._candidate = None
            self._count = 0
            return self.history

        if chord == self._candidate:
            self._count += 1
        else:
            self._candidate = chord
            self._count = 1

        if self._count == self.min_stable and chord != self._confirmed:
            self._confirmed = chord
            if not self.history or self.history[-1] != chord:
                self.history.append(chord)

        return self.history

    @property
    def current(self) -> str | None:
        """The most recently confirmed chord."""
        return self._confirmed

    def recent(self, n: int | None = None) -> list[str]:
        n = n or self.max_display
        return self.history[-n:]

    def reset(self) -> None:
        self.history.clear()
        self._candidate = None
        self._count = 0
        self._confirmed = None
