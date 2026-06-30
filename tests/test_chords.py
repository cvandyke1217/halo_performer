"""Tests for chord recognition and progression tracking."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import chords  # noqa: E402
from chords import ProgressionTracker, detect_chord  # noqa: E402

NOTE_NAMES = chords.NOTE_NAMES


def _note_freq(name, octave):
    midi = NOTE_NAMES.index(name) + 12 * (octave + 1)
    return 440.0 * 2 ** ((midi - 69) / 12.0)


def _synth_chord(notes, sr=8000, dur=0.4, harmonics=3):
    t = np.arange(int(sr * dur)) / sr
    w = np.zeros(len(t))
    for name, octave in notes:
        f = _note_freq(name, octave)
        for h in range(1, harmonics + 1):
            w += (1.0 / h) * np.sin(2 * np.pi * h * f * t)
    return 0.5 * w / np.max(np.abs(w))


# --- detect_chord -------------------------------------------------------------
CHORDS = {
    "C": [("C", 3), ("E", 3), ("G", 3)],
    "G": [("G", 2), ("B", 2), ("D", 3)],
    "Am": [("A", 2), ("C", 3), ("E", 3)],
    "F": [("F", 2), ("A", 2), ("C", 3)],
    "Em": [("E", 2), ("G", 2), ("B", 2)],
    "Dm": [("D", 3), ("F", 3), ("A", 3)],
    "D": [("D", 3), ("F#", 3), ("A", 3)],
}


@pytest.mark.parametrize("expected,notes", list(CHORDS.items()))
def test_detects_major_minor_triads(expected, notes):
    reading = detect_chord(_synth_chord(notes), 8000)
    assert reading is not None, f"{expected}: nothing detected"
    assert reading.name == expected, f"{expected}: got {reading.name} ({reading.confidence:.2f})"
    assert reading.confidence > 0.6


def test_silence_returns_none():
    assert detect_chord(np.zeros(3200), 8000) is None


def test_major_and_minor_distinguished():
    cmaj = detect_chord(_synth_chord([("C", 3), ("E", 3), ("G", 3)]), 8000)
    cmin = detect_chord(_synth_chord([("C", 3), ("D#", 3), ("G", 3)]), 8000)
    assert cmaj.name == "C"
    assert cmin.name == "Cm"


# --- ProgressionTracker -------------------------------------------------------
def test_tracker_commits_after_min_stable():
    t = ProgressionTracker(min_stable=3)
    assert t.update("C") == []      # 1
    assert t.update("C") == []      # 2
    assert t.update("C") == ["C"]   # 3rd -> committed
    assert t.current == "C"


def test_tracker_ignores_brief_blips():
    t = ProgressionTracker(min_stable=3)
    for _ in range(3):
        t.update("C")
    t.update("G")          # blip, not stable
    t.update("C")          # back to C
    assert t.history == ["C"]


def test_tracker_records_distinct_progression():
    t = ProgressionTracker(min_stable=2)
    seq = ["C", "C", "G", "G", "Am", "Am", "F", "F"]
    for c in seq:
        prog = t.update(c)
    assert prog == ["C", "G", "Am", "F"]


def test_tracker_collapses_repeats_and_handles_silence():
    t = ProgressionTracker(min_stable=2)
    for c in ["C", "C", "C", "C"]:
        t.update(c)
    t.update(None)               # silence resets candidate, keeps history
    for c in ["C", "C"]:         # same chord again -> not duplicated
        t.update(c)
    assert t.history == ["C"]


def test_tracker_recent_and_reset():
    t = ProgressionTracker(min_stable=1, max_display=3)
    for c in ["C", "G", "Am", "F", "C"]:
        t.update(c)
    assert t.recent() == ["Am", "F", "C"]
    t.reset()
    assert t.history == [] and t.current is None
