"""
halo_music.py — host driver for the Halo music app (menu -> tuner | chords).

A menu on the glasses lets you pick a tool. Button events from the device drive
navigation; the host runs the audio analysis for the active tool and sends the
rendered screen back. See ``app_controller.AppController`` for the state machine
and ``music_app.lua`` for the on-device renderer.

Pitch/chord detection always runs on the host. Audio comes from:
  * the glasses' own mic (real hardware), or
  * your computer's mic / a .wav / synthesized tones (emulator).

Emulator usage (run from the python/ workspace root):
    uv run python apps/guitar_tuner/halo_music.py --emulator --demo
    uv run python apps/guitar_tuner/halo_music.py --emulator --demo-chords
    uv run python apps/guitar_tuner/halo_music.py --emulator --mic   # live + menu

Real hardware:
    uv run python apps/guitar_tuner/halo_music.py
"""
from __future__ import annotations

import argparse
import asyncio
import time
from pathlib import Path

import numpy as np

from brilliant_msg import TxPlainText

import audio_sources
from app_controller import (
    EV_DOUBLE,
    EV_LONG,
    EV_SINGLE,
    EV_TAP,
    MENU_ITEMS,
    SCREEN_CHORDS,
    SCREEN_TUNER,
    AppController,
)
from chords import detect_chord
from setlist_loader import load_library
from tuner_core import detect_pitch

TEXT_FLAG = 0x0a    # host -> device: screen payload (TxPlainText)
EVENT_FLAG = 0x32   # device -> host: input event (button / tap)

APP_DIR = Path(__file__).resolve().parent
LUA_DIR = APP_DIR / "lua"
LUA_APP = LUA_DIR / "music_app.lua"
SAMPLE_SETLIST = APP_DIR / "sample_setlist.json"

# Device button code -> controller event.
_EVENT_CODES = {1: EV_SINGLE, 2: EV_DOUBLE, 3: EV_LONG, 4: EV_TAP}


# --------------------------------------------------------------------------- #
# Wire helpers
# --------------------------------------------------------------------------- #
def _frame_text(payload: str) -> bytes:
    packed = TxPlainText(payload).pack()
    return bytes([TEXT_FLAG, len(packed) >> 8, len(packed) & 0xFF]) + packed


def send(emu, payload: str) -> None:
    """Inject a screen payload into the emulator (thread-safe)."""
    emu.inject_bluetooth_data(_frame_text(payload))


def assert_ascii_lua(path: Path) -> None:
    """
    Fail loudly if a Lua file contains non-ASCII characters.

    The device/emulator loads Lua as latin-1, so a single non-ASCII byte
    anywhere (even in a comment) makes the whole script fail to load — which
    otherwise just shows up as a blank screen. Catch it here with the exact
    location instead.
    """
    text = path.read_text(encoding="utf-8")
    for lineno, line in enumerate(text.splitlines(), start=1):
        for col, ch in enumerate(line, start=1):
            if ord(ch) > 0x7F:
                raise ValueError(
                    f"{path.name}:{lineno}:{col} contains a non-ASCII character "
                    f"{ch!r} (U+{ord(ch):04X}). Lua is loaded as latin-1, so this "
                    f"would blank the display. Replace it with ASCII "
                    f"(e.g. use '-' instead of an em-dash)."
                )


# --------------------------------------------------------------------------- #
# Emulator setup + input wiring
# --------------------------------------------------------------------------- #
async def setup_emulator(emu, controller: AppController, *, with_audio_lib: bool):
    """Upload libs + the music app, wire device->host button events, start it."""
    from halo_emulator import EmulatorBrilliantMsg

    assert_ascii_lua(LUA_APP)
    frame = EmulatorBrilliantMsg(emu)
    await frame.connect()
    libs = ["data", "plain_text"] + (["audio"] if with_audio_lib else [])
    await frame.upload_stdlua_libs(lib_names=libs)
    await frame.upload_frame_app(local_filename=str(LUA_APP), frame_filename="music_app.lua")
    frame.attach_print_response_handler(lambda *_: None)

    # When the device forwards a button/tap (flag 0x32), navigate and re-render.
    def on_event(data: bytes) -> None:
        if len(data) < 2:
            return
        event = _EVENT_CODES.get(data[1])
        if event:
            send(emu, controller.handle_button(event))

    frame.register_data_response_handler(controller, [EVENT_FLAG], on_event)
    await frame.start_frame_app(frame_app_name="music_app", await_print=True)
    send(emu, controller.render_static())  # authoritative initial menu
    return frame


# --------------------------------------------------------------------------- #
# Live microphone + interactive menu (pygame window)
# --------------------------------------------------------------------------- #
def run_mic_window(emu, controller: AppController, sample_rate: int) -> None:
    import threading

    import pygame

    from audio_sources import MicSource

    stop = threading.Event()

    def worker() -> None:
        # Short blocks keep the tuner responsive; chords accumulate into a
        # longer rolling buffer for low-note frequency resolution.
        chord_buf = np.zeros(0, dtype=np.float64)
        chord_len = int(sample_rate * 0.35)
        try:
            with MicSource(sample_rate=sample_rate, window_seconds=0.08) as mic:
                for window, sr in mic:
                    if stop.is_set():
                        break
                    tool = controller.active_tool
                    if tool == SCREEN_TUNER:
                        send(emu, controller.on_pitch(detect_pitch(window, sr)))
                    elif tool == SCREEN_CHORDS:
                        chord_buf = np.concatenate([chord_buf, window])[-chord_len:]
                        if len(chord_buf) >= chord_len:
                            send(emu, controller.on_chord(detect_chord(chord_buf, sr)))
                    # in the menu: nothing to analyze
        except ImportError as exc:
            print(exc)
        finally:
            stop.set()

    threading.Thread(target=worker, daemon=True, name="audio").start()

    # Keys mirror the emulator CLI: SPACE=single, D=double, L=long, T=tap.
    # We inject them as device button events so the full device->host path runs.
    key_inject = {
        pygame.K_SPACE: "inject_button_single",
        pygame.K_d: "inject_button_double",
        pygame.K_l: "inject_button_long",
        pygame.K_t: "inject_imu_tap",
    }

    pygame.display.init()
    scale, win = 2, 512
    screen = pygame.display.set_mode((win, win))
    pygame.display.set_caption("Halo Music")
    clock = pygame.time.Clock()
    overlay = pygame.Surface((win, win), pygame.SRCALPHA)
    overlay.fill((30, 30, 30, 220))
    hole = pygame.Surface((win, win), pygame.SRCALPHA)
    hole.fill((255, 255, 255, 255))
    pygame.draw.circle(hole, (0, 0, 0, 0), (win // 2, win // 2), win // 2 - 8)
    overlay.blit(hole, (0, 0), special_flags=pygame.BLEND_RGBA_MIN)

    print("Live. SPACE=next  D=prev  L=select / back to menu.  Close window to quit.")
    quit_at = None
    while not stop.is_set():
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                stop.set()
            elif event.type == pygame.KEYDOWN and event.key in key_inject:
                getattr(emu, key_inject[event.key])()
        img = emu.get_framebuffer()
        surface = pygame.image.fromstring(img.tobytes(), (256, 256), img.mode)
        screen.blit(pygame.transform.scale(surface, (win, win)), (0, 0))
        screen.blit(overlay, (0, 0))
        pygame.display.flip()
        clock.tick(30)
        # User picked "Exit": keep showing the goodbye for ~0.7 s, then quit.
        if controller.should_exit:
            if quit_at is None:
                quit_at = pygame.time.get_ticks() + 700
            elif pygame.time.get_ticks() >= quit_at:
                stop.set()
    pygame.display.quit()


# --------------------------------------------------------------------------- #
# Headless demos -> PNGs
# --------------------------------------------------------------------------- #
def _press(emu, method: str, settle: float = 0.2) -> None:
    """Inject a device button event and let the round-trip render settle."""
    getattr(emu, method)()
    time.sleep(settle)


def _feed(emu, controller: AppController, windows, *, kind: str) -> None:
    for window, sr in windows:
        if kind == "tuner":
            send(emu, controller.on_pitch(detect_pitch(window, sr)))
        else:
            send(emu, controller.on_chord(detect_chord(window, sr)))
        time.sleep(0.02)
    time.sleep(0.15)


def run_demo(emu, controller: AppController, out_dir: Path, *, only: str | None) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    saved = []

    def shot(name: str) -> None:
        path = out_dir / f"{name}.png"
        emu.get_framebuffer().save(path)
        saved.append(path.name)
        print(f"  saved {path.name}")

    if only in (None, "menu"):
        print("Menu navigation:")
        shot("menu_0_tuner")                 # Tuner highlighted
        _press(emu, "inject_button_single")  # -> Chords
        shot("menu_1_chords")

    if only in (None, "chords"):
        print("Chord progression (C - G - Am - F):")
        # Ensure Chords is selected, then enter it (long press).
        if controller.index != 1:
            _press(emu, "inject_button_single")
        _press(emu, "inject_button_long")
        progression = {
            "C": [("C", 3), ("E", 3), ("G", 3)],
            "G": [("G", 2), ("B", 2), ("D", 3)],
            "Am": [("A", 2), ("C", 3), ("E", 3)],
            "F": [("F", 2), ("A", 2), ("C", 3)],
        }
        for i, (label, notes) in enumerate(progression.items()):
            # Chords need a longer analysis window than pitch for low-note
            # frequency resolution; ~0.3 s works well.
            windows = audio_sources.synth_chord_windows(
                notes, sample_rate=8000, duration=1.5, window_seconds=0.3
            )
            _feed(emu, controller, windows, kind="chords")
            shot(f"chord_{i}_{label}")
        _press(emu, "inject_button_long")       # back to menu

    if only in (None, "tuner"):
        print("Tuner:")
        # From menu, Tuner is index 0 — cycle the selection until it is.
        for _ in range(len(MENU_ITEMS)):
            if controller.index == 0:
                break
            _press(emu, "inject_button_single", settle=0.05)
        _press(emu, "inject_button_long")
        freq = audio_sources._note_freq("A", 2) * 2 ** (12 / 1200)  # A2 +12 cents
        _feed(emu, controller, audio_sources.synth_windows(freq, sample_rate=8000, duration=0.8), kind="tuner")
        shot("tuner_A2")
        _press(emu, "inject_button_long")  # back to menu

    if only in (None, "setlist"):
        print("Setlist:")
        if controller.library.is_empty:
            controller.load_library(load_library(SAMPLE_SETLIST))
        # From menu, Setlist is index 2 — cycle the selection until it is.
        for _ in range(len(MENU_ITEMS)):
            if controller.index == 2:
                break
            _press(emu, "inject_button_single", settle=0.05)
        _press(emu, "inject_button_long")  # enter Setlist
        shot("setlist_0")
        for i in range(1, 4):
            _press(emu, "inject_button_single")  # advance a chord
            shot(f"setlist_{i}")
        _press(emu, "inject_button_long")  # back to menu

    print(f"\n{len(saved)} frame(s) in {out_dir}/")


# --------------------------------------------------------------------------- #
# Real hardware
# --------------------------------------------------------------------------- #
async def run_hardware(controller: AppController, sample_rate: int) -> None:
    from brilliant_msg import BrilliantMsg, RxAudio

    frame = BrilliantMsg()
    audio_rx = RxAudio(streaming=True)

    def on_event(data: bytes) -> None:
        if len(data) >= 2 and data[1] in _EVENT_CODES:
            payload = controller.handle_button(_EVENT_CODES[data[1]])
            asyncio.create_task(frame.send_message(TEXT_FLAG, TxPlainText(payload).pack()))

    try:
        assert_ascii_lua(LUA_APP)
        await frame.connect()
        await frame.upload_stdlua_libs(lib_names=["data", "plain_text", "audio"])
        await frame.upload_frame_app(local_filename=str(LUA_APP), frame_filename="music_app.lua")
        frame.attach_print_response_handler()
        frame.register_data_response_handler(controller, [EVENT_FLAG], on_event)
        queue = await audio_rx.attach(frame)
        await frame.start_frame_app(frame_app_name="music_app", await_print=True)
        await frame.send_message(TEXT_FLAG, TxPlainText(controller.render_static()).pack())
        print("Connected. Use the glasses button to navigate. Select 'Exit' to quit.")

        pitch_len = int(sample_rate * 0.10)   # short window: responsive tuner
        chord_len = int(sample_rate * 0.35)   # long window: chord resolution
        buf = np.zeros(0, dtype=np.float64)
        while True:
            chunk = await queue.get()
            # End of stream: the device stopped its mic (it exited cleanly).
            if chunk is None or controller.should_exit:
                break
            samples = np.frombuffer(chunk, dtype="<i2").astype(np.float64) / 32768.0
            buf = np.concatenate([buf, samples])[-chord_len:]

            tool = controller.active_tool
            if tool == SCREEN_TUNER and len(buf) >= pitch_len:
                payload = controller.on_pitch(detect_pitch(buf[-pitch_len:], sample_rate))
            elif tool == SCREEN_CHORDS and len(buf) >= chord_len:
                payload = controller.on_chord(detect_chord(buf, sample_rate))
            else:
                continue
            await frame.send_message(TEXT_FLAG, TxPlainText(payload).pack())
    finally:
        audio_rx.detach(frame)
        await frame.stop_frame_app()
        await frame.disconnect()


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main() -> None:
    parser = argparse.ArgumentParser(description="Halo music app (tuner + chords)")
    parser.add_argument("--emulator", action="store_true", help="Use the emulator")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--mic", action="store_true", help="Live mic + interactive menu (pygame window)")
    mode.add_argument("--demo", action="store_true", help="Headless showcase of every screen (default)")
    mode.add_argument("--demo-chords", action="store_true", help="Headless chord-progression demo only")
    mode.add_argument("--demo-tuner", action="store_true", help="Headless tuner demo only")
    mode.add_argument("--demo-menu", action="store_true", help="Headless menu demo only")
    mode.add_argument("--demo-setlist", action="store_true", help="Headless setlist demo only")
    parser.add_argument("--rate", type=int, default=16000, help="Mic / hardware sample rate")
    parser.add_argument("--out", default="music_output", help="Output dir for demo PNGs")
    parser.add_argument(
        "--setlist",
        type=Path,
        default=None,
        help="Path to a Halo Setlist setlists.json file (Setlist screen). "
        "Defaults to the bundled sample for demos.",
    )
    args = parser.parse_args()

    controller = AppController()
    if args.setlist is not None:
        controller.load_library(load_library(args.setlist))

    if not args.emulator:
        asyncio.run(run_hardware(controller, args.rate))
        return

    from halo_emulator import HaloEmulator

    emu = HaloEmulator(sandbox_dir=str(LUA_DIR), print_handler=None)
    asyncio.run(setup_emulator(emu, controller, with_audio_lib=False))
    try:
        if args.mic:
            run_mic_window(emu, controller, args.rate)
        else:
            only = None
            if args.demo_chords:
                only = "chords"
            elif args.demo_tuner:
                only = "tuner"
            elif args.demo_menu:
                only = "menu"
            elif args.demo_setlist:
                only = "setlist"
            run_demo(emu, controller, Path(args.out), only=only)
    finally:
        emu.stop()


if __name__ == "__main__":
    main()
