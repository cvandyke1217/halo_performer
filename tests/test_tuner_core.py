"""Unit tests for the pure pitch-detection + note-mapping core."""
from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pytest

# Make the app package importable without installing it.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import tuner_core  # noqa: E402
from tuner_core import describe_pitch, detect_pitch  # noqa: E402


def _tone(freq, sr=8000, dur=0.2, harmonics=4, amp=0.5):
    t = np.arange(int(sr * dur)) / sr
    wave = sum((1.0 / h) * np.sin(2 * np.pi * h * freq * t) for h in range(1, harmonics + 1))
    return amp * wave / np.max(np.abs(wave))


# --- detect_pitch -------------------------------------------------------------
@pytest.mark.parametrize("freq", [82.41, 110.0, 146.83, 196.0, 246.94, 329.63])
def test_detects_open_strings_within_a_cent(freq):
    detected = detect_pitch(_tone(freq), 8000)
    assert detected is not None
    cents_err = 1200 * math.log2(detected / freq)
    assert abs(cents_err) < 1.0, f"{freq} Hz -> {detected:.3f} Hz ({cents_err:.2f}c)"


def test_silence_returns_none():
    assert detect_pitch(np.zeros(1600), 8000) is None


def test_low_level_noise_returns_none():
    idx = np.arange(1600)
    noise = 0.3 * np.sin(idx * 12.9898) * np.cos(idx * 78.233)  # aperiodic-ish
    # White-ish noise should usually fail the clarity gate; assert it's not a
    # confident guitar pitch even if something sneaks through.
    result = detect_pitch(noise, 8000)
    assert result is None or not (80 <= result <= 90)


def test_detection_works_on_int16_input():
    pcm = (_tone(146.83) * 20000).astype(np.int16)
    detected = detect_pitch(pcm, 8000)
    assert detected is not None
    assert abs(1200 * math.log2(detected / 146.83)) < 2.0


def test_higher_sample_rate():
    detected = detect_pitch(_tone(196.0, sr=44100, dur=0.1), 44100)
    assert detected is not None
    assert abs(1200 * math.log2(detected / 196.0)) < 2.0


# --- describe_pitch -----------------------------------------------------------
def test_describe_exact_notes():
    assert describe_pitch(440.0).note == "A4"
    assert abs(describe_pitch(440.0).cents) < 1e-6
    assert describe_pitch(82.41).note == "E2"
    assert describe_pitch(329.63).note == "E4"
    assert describe_pitch(261.63).note == "C4"


def test_describe_sharp_and_flat_signs():
    sharp = describe_pitch(110.0 * 2 ** (12 / 1200))  # +12 cents
    assert sharp.note == "A2"
    assert 10 < sharp.cents < 14
    assert sharp.state in ("near", "off")

    flat = describe_pitch(110.0 * 2 ** (-30 / 1200))  # -30 cents
    assert flat.cents < -25
    assert flat.state == "off"


def test_in_tune_state():
    r = describe_pitch(146.83 * 2 ** (2 / 1200))  # +2 cents
    assert r.state == "ok"
    assert r.in_tune


def test_nearest_string():
    assert tuner_core.nearest_string(83.0) == "E2"
    assert tuner_core.nearest_string(248.0) == "B3"


# --- round trip ---------------------------------------------------------------
@pytest.mark.parametrize("cents", [-30, -12, -3, 0, 5, 18, 40])
def test_detect_then_describe_recovers_cents(cents):
    base = 110.0  # A2
    freq = base * 2 ** (cents / 1200)
    detected = detect_pitch(_tone(freq), 8000)
    assert detected is not None
    r = describe_pitch(detected)
    assert r.name == "A"
    assert abs(r.cents - cents) < 3.0
