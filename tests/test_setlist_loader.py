"""Tests for loading Halo Setlist's setlists.json export."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from setlist_loader import load_library  # noqa: E402

SAMPLE = Path(__file__).resolve().parents[1] / "sample_setlist.json"


def test_loads_setlists_and_songs():
    library = load_library(SAMPLE)
    assert not library.is_empty
    assert [s.name for s in library.setlists] == ["Demo Set"]
    assert library.setlists[0].song_ids == ["song-1"]

    song = library.songs["song-1"]
    assert song.title == "Amazing Grace"
    assert song.artist == "Traditional"
    assert song.chord_sequence == ["G", "G7", "C", "G", "G", "Em", "D"]


def test_empty_library_is_empty(tmp_path):
    path = tmp_path / "empty.json"
    path.write_text('{"setlists": [], "songs": {}}', encoding="utf-8")
    library = load_library(path)
    assert library.is_empty
