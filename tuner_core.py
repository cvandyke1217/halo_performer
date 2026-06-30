"""
tuner_core.py — pitch detection and note mapping for the Halo guitar tuner.

Pure, dependency-light (numpy only) and fully unit-testable: no audio I/O, no
BLE, no device. The host driver (``paired_tuner.py``) feeds windows of PCM
samples in here and turns the result into a display message for the glasses.

The two public entry points are:

    detect_pitch(samples, sample_rate) -> float | None   # fundamental in Hz
    describe_pitch(freq) -> NoteReading                  # note name + cents

Pitch detection uses normalized autocorrelation (robust for a monophonic
plucked string) with parabolic interpolation of the peak for sub-sample
accuracy, plus an RMS gate (silence) and a clarity gate (no clear pitch).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

# Chromatic note names, indexed by MIDI note number modulo 12 (0 == C).
NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

# Standard 6-string guitar tuning (scientific pitch notation -> frequency, Hz).
# Handy for showing "which string is this closest to".
STANDARD_TUNING = {
    "E2": 82.41,
    "A2": 110.00,
    "D3": 146.83,
    "G3": 196.00,
    "B3": 246.94,
    "E4": 329.63,
}

# Guitar fundamentals run from ~82 Hz (low E open) up the neck. We cap the
# search a bit above the open high-E so harmonics of low notes don't masquerade
# as the fundamental.
DEFAULT_FMIN = 70.0
DEFAULT_FMAX = 420.0


@dataclass(frozen=True)
class NoteReading:
    """The musical interpretation of a detected frequency."""

    freq: float          # the detected frequency (Hz)
    note: str            # nearest note in scientific notation, e.g. "E2"
    name: str            # note letter incl. accidental, e.g. "E" or "A#"
    octave: int          # octave number, e.g. 2
    midi: int            # nearest MIDI note number
    target_freq: float   # exact frequency of that nearest note (Hz)
    cents: float         # signed offset from target: <0 flat, >0 sharp

    @property
    def in_tune(self) -> bool:
        return abs(self.cents) <= 5.0

    @property
    def state(self) -> str:
        """Coarse bucket used to drive display color/text."""
        a = abs(self.cents)
        if a <= 5.0:
            return "ok"      # in tune
        if a <= 15.0:
            return "near"    # close
        return "off"         # way out


def detect_pitch(
    samples: np.ndarray,
    sample_rate: float,
    *,
    fmin: float = DEFAULT_FMIN,
    fmax: float = DEFAULT_FMAX,
    rms_gate: float = 0.01,
    clarity_gate: float = 0.5,
) -> float | None:
    """
    Estimate the fundamental frequency of a window of mono PCM samples.

    Parameters
    ----------
    samples:
        1-D array of samples. Any numeric dtype; values are treated as a
        waveform (scale-independent — int16 or float [-1, 1] both work).
    sample_rate:
        Samples per second.
    fmin, fmax:
        Frequency search bounds in Hz.
    rms_gate:
        Minimum normalized RMS (relative to full scale, assuming int16 if the
        input is integer) below which the window is considered silent.
    clarity_gate:
        Minimum normalized autocorrelation peak height (0..1). Below this the
        signal is too noisy / aperiodic to call a pitch.

    Returns
    -------
    The fundamental frequency in Hz, or ``None`` if the window is silent or has
    no clear pitch.
    """
    x = np.asarray(samples, dtype=np.float64).ravel()
    if x.size < 2:
        return None

    # Normalize integer PCM to [-1, 1] so the RMS gate is scale-independent.
    if np.issubdtype(np.asarray(samples).dtype, np.integer):
        x = x / 32768.0

    x = x - x.mean()

    rms = math.sqrt(float(np.mean(x * x)))
    if rms < rms_gate:
        return None  # silence

    # We need at least a couple of periods of the lowest frequency in-window.
    max_lag = int(sample_rate / fmin)
    min_lag = max(1, int(sample_rate / fmax))
    if x.size <= max_lag or max_lag <= min_lag:
        return None

    # Autocorrelation via FFT (Wiener-Khinchin). Zero-pad to >= 2N and to a
    # power of two for a fast transform.
    n = x.size
    window = np.hanning(n)
    xw = x * window
    size = 1 << int(math.ceil(math.log2(2 * n)))
    spec = np.fft.rfft(xw, size)
    acf = np.fft.irfft(spec * np.conj(spec))[:n]

    if acf[0] <= 0:
        return None

    seg = acf[min_lag : max_lag + 1]
    if seg.size == 0:
        return None

    peak = int(np.argmax(seg)) + min_lag
    clarity = acf[peak] / acf[0]
    if clarity < clarity_gate:
        return None  # no clear pitch

    # Parabolic interpolation around the integer-lag peak for sub-sample
    # resolution (critical for accurate cents at low frequencies).
    if 1 <= peak < n - 1:
        a, b, c = acf[peak - 1], acf[peak], acf[peak + 1]
        denom = a - 2 * b + c
        shift = 0.5 * (a - c) / denom if denom != 0 else 0.0
    else:
        shift = 0.0

    period = peak + shift
    if period <= 0:
        return None

    freq = sample_rate / period
    if not (fmin <= freq <= fmax):
        return None
    return float(freq)


def describe_pitch(freq: float, *, a4: float = 440.0) -> NoteReading:
    """Map a frequency to the nearest chromatic note and a cents offset."""
    midi_float = 69.0 + 12.0 * math.log2(freq / a4)
    midi = int(round(midi_float))
    target = a4 * 2.0 ** ((midi - 69) / 12.0)
    cents = 1200.0 * math.log2(freq / target)
    name = NOTE_NAMES[midi % 12]
    octave = midi // 12 - 1
    return NoteReading(
        freq=freq,
        note=f"{name}{octave}",
        name=name,
        octave=octave,
        midi=midi,
        target_freq=target,
        cents=cents,
    )


def nearest_string(freq: float) -> str:
    """Return the standard-tuning string name closest (in cents) to ``freq``."""
    best = min(
        STANDARD_TUNING.items(),
        key=lambda kv: abs(1200.0 * math.log2(freq / kv[1])),
    )
    return best[0]
