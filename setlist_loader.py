"""
setlist_loader.py — read setlists/songs exported by the Halo Setlist Flutter app.

The Flutter companion app (``brilliant_sdk/flutter/.../halo_setlist``) persists a
single JSON file shaped like::

    {
      "setlists": [{"id": ..., "name": ..., "songIds": [...]}],
      "songs": {
        "<id>": {
          "id": ..., "title": ..., "artist": ...,
          "lines": [{"lyrics": ..., "chords": [{"chord": "G", "charIndex": 0}, ...]}]
        }
      }
    }

This module loads that file into the flat structures ``AppController`` needs to
drive the SETLIST screen: a song's ``chord_sequence`` is every chord in document
order (mirroring ``Song.chordSequence`` on the Dart side).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Song:
    id: str
    title: str
    artist: str = ""
    chord_sequence: list[str] = field(default_factory=list)


@dataclass
class SetList:
    id: str
    name: str
    song_ids: list[str] = field(default_factory=list)


@dataclass
class Library:
    songs: dict[str, Song] = field(default_factory=dict)
    setlists: list[SetList] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not self.setlists or not self.songs


def _song_chord_sequence(song_json: dict) -> list[str]:
    sequence: list[str] = []
    for line in song_json.get("lines", []):
        for chord in line.get("chords", []):
            sequence.append(chord["chord"])
    return sequence


def load_library(path: str | Path) -> Library:
    """Parse a Halo Setlist ``setlists.json`` file into a :class:`Library`."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))

    songs = {
        song_id: Song(
            id=song_id,
            title=song_json.get("title", "Untitled"),
            artist=song_json.get("artist", ""),
            chord_sequence=_song_chord_sequence(song_json),
        )
        for song_id, song_json in data.get("songs", {}).items()
    }

    setlists = [
        SetList(
            id=entry["id"],
            name=entry.get("name", "Untitled"),
            song_ids=list(entry.get("songIds", [])),
        )
        for entry in data.get("setlists", [])
    ]

    return Library(songs=songs, setlists=setlists)
