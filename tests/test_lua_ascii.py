"""Guard: the device Lua app must be pure ASCII (it loads as latin-1)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from halo_music import LUA_APP, assert_ascii_lua  # noqa: E402


def test_real_lua_app_is_ascii():
    # Regression guard: a stray non-ASCII char anywhere in music_app.lua would
    # silently blank the display on device/emulator.
    assert_ascii_lua(LUA_APP)


def test_guard_rejects_non_ascii(tmp_path):
    bad = tmp_path / "bad.lua"
    bad.write_text("-- em-dash — here\n", encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        assert_ascii_lua(bad)
    msg = str(exc.value)
    assert "bad.lua:1:" in msg          # reports location
    assert "U+2014" in msg              # reports the offending codepoint


def test_guard_accepts_ascii(tmp_path):
    ok = tmp_path / "ok.lua"
    ok.write_text("-- plain ascii comment\nframe.display.clear(0)\n", encoding="utf-8")
    assert_ascii_lua(ok)  # should not raise
