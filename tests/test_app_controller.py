"""Tests for the menu / mode state machine."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app_controller import (  # noqa: E402
    EV_DOUBLE,
    EV_LONG,
    EV_SINGLE,
    SCREEN_CHORDS,
    SCREEN_MENU,
    SCREEN_SETLIST,
    SCREEN_TUNER,
    AppController,
)
from setlist_loader import Library, SetList, Song  # noqa: E402


def test_starts_in_menu_on_tuner():
    c = AppController()
    assert c.screen == SCREEN_MENU
    assert c.index == 0
    assert c.active_tool is None
    assert c.menu_payload() == "MENU|0|Tuner;Progression Detection;Setlist;Exit"


def test_single_click_cycles_selection():
    c = AppController()
    assert c.handle_button(EV_SINGLE) == "MENU|1|Tuner;Progression Detection;Setlist;Exit"
    assert c.handle_button(EV_SINGLE) == "MENU|2|Tuner;Progression Detection;Setlist;Exit"
    assert c.handle_button(EV_SINGLE) == "MENU|3|Tuner;Progression Detection;Setlist;Exit"
    assert c.handle_button(EV_SINGLE) == "MENU|0|Tuner;Progression Detection;Setlist;Exit"  # wraps


def test_double_click_cycles_backwards():
    c = AppController()
    assert c.handle_button(EV_DOUBLE) == "MENU|3|Tuner;Progression Detection;Setlist;Exit"  # wraps to last


def test_long_press_enters_tool_and_returns():
    c = AppController()
    payload = c.handle_button(EV_LONG)             # enter Tuner (index 0)
    assert c.screen == SCREEN_TUNER
    assert payload.startswith("TUNE|")
    # long-press inside a tool goes back to the menu
    back = c.handle_button(EV_LONG)
    assert c.screen == SCREEN_MENU
    assert back.startswith("MENU|")


def test_select_exit_sets_flag_and_payload():
    c = AppController()
    assert c.should_exit is False
    c.handle_button(EV_SINGLE)   # -> Chords
    c.handle_button(EV_SINGLE)   # -> Setlist
    c.handle_button(EV_SINGLE)   # -> Exit
    payload = c.handle_button(EV_LONG)   # select Exit
    assert c.should_exit is True
    assert payload == "EXIT|Goodbye"
    assert c.active_tool is None  # exit screen captures no audio


def test_enter_chords_resets_progression():
    c = AppController()
    c.handle_button(EV_SINGLE)        # select Chords
    c.handle_button(EV_LONG)          # enter
    assert c.screen == SCREEN_CHORDS
    assert c.tracker.history == []


def test_tuner_payload_format():
    assert AppController.tuner_payload(None) == "TUNE|--|0|idle"
    p = AppController.tuner_payload(440.0)
    assert p.startswith("TUNE|A4|") and p.endswith("|ok")


def test_chord_payload_builds_progression():
    c = AppController()
    c.handle_button(EV_SINGLE)
    c.handle_button(EV_LONG)          # in Chords screen

    class FakeReading:
        def __init__(self, name, conf=0.9):
            self.name = name
            self.confidence = conf

    payload = None
    for name in ["C", "C", "C", "G", "G", "G"]:  # min_stable default 3
        payload = c.on_chord(FakeReading(name))
    # current chord, progression, confidence
    screen, current, prog, conf = payload.split("|")
    assert screen == "CHORD"
    assert current == "G"
    assert prog == "C G"
    assert conf == "90"


def test_on_pitch_ignored_when_not_in_tuner():
    c = AppController()  # in menu
    # Should not crash; returns the static menu payload.
    assert c.on_pitch(440.0).startswith("MENU|")


def _enter_setlist(c: AppController) -> None:
    while c.index != 2:  # Setlist's menu index
        c.handle_button(EV_SINGLE)
    c.handle_button(EV_LONG)     # enter


def _library_with_one_song() -> Library:
    song = Song(id="s1", title="Test Song", artist="", chord_sequence=["G", "C", "D", "Em"])
    return Library(songs={"s1": song}, setlists=[SetList(id="sl1", name="Set", song_ids=["s1"])])


def test_setlist_payload_with_no_library_loaded():
    c = AppController()
    _enter_setlist(c)
    assert c.screen == SCREEN_SETLIST
    assert c.render_static() == "SETLIST|No songs loaded|--|--"


def test_setlist_steps_through_chords():
    c = AppController()
    c.load_library(_library_with_one_song())
    _enter_setlist(c)

    assert c.render_static() == "SETLIST|Test Song|G|C"
    assert c.handle_button(EV_SINGLE) == "SETLIST|Test Song|C|D"
    assert c.handle_button(EV_SINGLE) == "SETLIST|Test Song|D|Em"
    assert c.handle_button(EV_SINGLE) == "SETLIST|Test Song|Em|"  # end of song
    # advancing past the end is a no-op
    assert c.handle_button(EV_SINGLE) == "SETLIST|Test Song|Em|"

    # step back
    assert c.handle_button(EV_DOUBLE) == "SETLIST|Test Song|D|Em"
    assert c.handle_button(EV_DOUBLE) == "SETLIST|Test Song|C|D"
    assert c.handle_button(EV_DOUBLE) == "SETLIST|Test Song|G|C"
    # stepping back past the start is a no-op
    assert c.handle_button(EV_DOUBLE) == "SETLIST|Test Song|G|C"


def test_setlist_long_press_returns_to_menu():
    c = AppController()
    c.load_library(_library_with_one_song())
    _enter_setlist(c)
    payload = c.handle_button(EV_LONG)
    assert c.screen == SCREEN_MENU
    assert payload.startswith("MENU|")


def test_setlist_resets_cursor_on_reentry():
    c = AppController()
    c.load_library(_library_with_one_song())
    _enter_setlist(c)
    c.handle_button(EV_SINGLE)   # advance to C
    c.handle_button(EV_LONG)     # back to menu
    _enter_setlist(c)
    assert c.render_static() == "SETLIST|Test Song|G|C"
