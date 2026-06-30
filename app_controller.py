"""
app_controller.py — the host-side brain for the Halo music app.

Holds the screen state machine (menu / tuner / chords), turns button events
into navigation, and turns audio analysis into the wire payloads that
``music_app.lua`` renders. It owns no audio or BLE — you feed it events and
analysis results and read back a payload string to send to the glasses.

This is deliberately decoupled from where input comes from: on real hardware
the glasses' button fires ``handle_button``; on the emulator a keypress (or an
injected button event routed back through the device) does the same. One brain,
both targets.

Wire payloads (pipe-delimited; first field selects the screen renderer):
    MENU|<selected_index>|<item0>;<item1>;...
    TUNE|<note>|<cents>|<state>            (state: ok|near|off|idle)
    CHORD|<current>|<c1 c2 c3 ...>|<conf>  (conf: 0..100, or "-" when idle)
    SETLIST|<song title>|<current>|<next>  (<next> empty at end of song)
"""
from __future__ import annotations

import threading

from chords import ProgressionTracker, detect_chord
from setlist_loader import Library
from tuner_core import describe_pitch

# Screen identifiers (also the payload tag for tuner/chords).
SCREEN_MENU = "menu"
SCREEN_TUNER = "tuner"
SCREEN_CHORDS = "chords"
SCREEN_SETLIST = "setlist"
SCREEN_EXIT = "exit"

# Menu items: (label shown on device, screen to enter).
MENU_ITEMS: list[tuple[str, str]] = [
    ("Tuner", SCREEN_TUNER),
    ("Progression Detection", SCREEN_CHORDS),
    ("Setlist", SCREEN_SETLIST),
    ("Exit", SCREEN_EXIT),
]

# Button events (match frame.button.* / frame.imu tap).
EV_SINGLE = "single"
EV_DOUBLE = "double"
EV_LONG = "long"
EV_TAP = "tap"


class AppController:
    """Thread-safe state machine + payload builder."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.screen = SCREEN_MENU
        self.index = 0
        self.tracker = ProgressionTracker()
        # Set when the user selects "Exit"; the driver tears down on seeing it.
        self.should_exit = False

        # Setlist screen: a loaded library plus a cursor (setlist/song/chord).
        self.library = Library()
        self.setlist_idx = 0
        self.song_idx = 0
        self.chord_idx = 0

    # ------------------------------------------------------------------ state
    @property
    def active_tool(self) -> str | None:
        """The tool currently capturing audio, or None otherwise."""
        return self.screen if self.screen in (SCREEN_TUNER, SCREEN_CHORDS) else None

    def load_library(self, library: Library) -> None:
        """Load songs/setlists for the Setlist screen and reset its cursor."""
        with self._lock:
            self.library = library
            self.setlist_idx = 0
            self.song_idx = 0
            self.chord_idx = 0

    # ------------------------------------------------------------- navigation
    def handle_button(self, event: str) -> str:
        """Apply a button event and return the screen's static payload."""
        with self._lock:
            if self.screen == SCREEN_MENU:
                if event == EV_SINGLE:
                    self.index = (self.index + 1) % len(MENU_ITEMS)
                elif event == EV_DOUBLE:
                    self.index = (self.index - 1) % len(MENU_ITEMS)
                elif event == EV_LONG:
                    self._enter(MENU_ITEMS[self.index][1])
            elif self.screen == SCREEN_SETLIST:
                # Single/double step through the chart; long-press exits to menu.
                if event == EV_SINGLE:
                    self._setlist_advance()
                elif event == EV_DOUBLE:
                    self._setlist_back()
                elif event == EV_LONG:
                    self.screen = SCREEN_MENU
            else:
                # Inside a tool: long-press or double-click returns to the menu.
                if event in (EV_LONG, EV_DOUBLE):
                    self.screen = SCREEN_MENU
            return self._static_payload()

    def _enter(self, screen: str) -> None:
        self.screen = screen
        if screen == SCREEN_EXIT:
            self.should_exit = True
        elif screen == SCREEN_CHORDS:
            self.tracker.reset()
        elif screen == SCREEN_SETLIST:
            self.setlist_idx = 0
            self.song_idx = 0
            self.chord_idx = 0

    # --------------------------------------------------------------- payloads
    def _static_payload(self) -> str:
        """Render the current screen without consuming new audio analysis."""
        if self.screen == SCREEN_MENU:
            return self.menu_payload()
        if self.screen == SCREEN_TUNER:
            return self.tuner_payload(None)
        if self.screen == SCREEN_CHORDS:
            return self._chord_payload(self.tracker.current)
        if self.screen == SCREEN_SETLIST:
            return self._setlist_payload()
        if self.screen == SCREEN_EXIT:
            return "EXIT|Goodbye"
        return self.menu_payload()

    def render_static(self) -> str:
        with self._lock:
            return self._static_payload()

    def menu_payload(self) -> str:
        items = ";".join(label for label, _ in MENU_ITEMS)
        return f"MENU|{self.index}|{items}"

    def on_pitch(self, freq: float | None) -> str:
        """Tuner screen: turn a frequency into a TUNE payload."""
        with self._lock:
            if self.screen != SCREEN_TUNER:
                return self._static_payload()
            return self.tuner_payload(freq)

    @staticmethod
    def tuner_payload(freq: float | None) -> str:
        if freq is None:
            return "TUNE|--|0|idle"
        r = describe_pitch(freq)
        return f"TUNE|{r.note}|{int(round(r.cents))}|{r.state}"

    def on_chord(self, reading) -> str:
        """Chords screen: feed a ChordReading (or None) and build the payload."""
        with self._lock:
            if self.screen != SCREEN_CHORDS:
                return self._static_payload()
            name = reading.name if reading is not None else None
            self.tracker.update(name)
            conf = int(round(reading.confidence * 100)) if reading is not None else None
            return self._chord_payload(name, conf)

    def _chord_payload(self, current: str | None, conf: int | None = None) -> str:
        cur = current or "--"
        progression = " ".join(self.tracker.recent())
        conf_str = str(conf) if conf is not None else "-"
        return f"CHORD|{cur}|{progression}|{conf_str}"

    # ---------------------------------------------------------------- setlist
    def _current_setlist(self):
        if not self.library.setlists:
            return None
        return self.library.setlists[self.setlist_idx]

    def _current_song(self):
        setlist = self._current_setlist()
        if setlist is None or not setlist.song_ids:
            return None
        song_id = setlist.song_ids[self.song_idx]
        return self.library.songs.get(song_id)

    def _setlist_advance(self) -> None:
        song = self._current_song()
        seq = song.chord_sequence if song else []
        if self.chord_idx < len(seq) - 1:
            self.chord_idx += 1
        else:
            self._setlist_change_song(+1, to_end=False)

    def _setlist_back(self) -> None:
        if self.chord_idx > 0:
            self.chord_idx -= 1
        else:
            self._setlist_change_song(-1, to_end=True)

    def _setlist_change_song(self, step: int, *, to_end: bool) -> None:
        setlist = self._current_setlist()
        if setlist is None or not setlist.song_ids:
            return
        new_idx = self.song_idx + step
        if not (0 <= new_idx < len(setlist.song_ids)):
            return
        self.song_idx = new_idx
        song = self._current_song()
        seq = song.chord_sequence if song else []
        self.chord_idx = max(len(seq) - 1, 0) if to_end else 0

    def _setlist_payload(self) -> str:
        song = self._current_song()
        if song is None:
            return "SETLIST|No songs loaded|--|--"

        seq = song.chord_sequence
        current = seq[self.chord_idx] if self.chord_idx < len(seq) else "--"
        next_chord = seq[self.chord_idx + 1] if self.chord_idx + 1 < len(seq) else ""
        return f"SETLIST|{song.title}|{current}|{next_chord}"
