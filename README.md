# Halo Music

A multi-tool musician's app for the Brilliant Labs Halo glasses. A menu on the
glasses lets you pick a tool:

| Tool | What it does |
|------|--------------|
| **Tuner** | Listens to a plucked string and shows the note, cents offset, and which way to tune. |
| **Chords** | Recognizes the chord you're playing and builds up the progression on screen as you go. |
| **Setlist** | Loads songs/setlists exported by the Halo Setlist companion app and steps through each song's chord chart (current + next chord), button-driven. |

<p>
<img src="docs/menu.png" width="200" alt="menu">
<img src="docs/chords.png" width="200" alt="chord detection">
<img src="docs/tuner.png" width="200" alt="tuner">
</p>

## Architecture

The host is the brain; the glasses are a thin renderer + input forwarder. This
keeps DSP off the constrained device and makes everything testable without
hardware.

```
   button events ─────────────────▶  AppController (host)
   (device 0x32)                      menu / tuner / chords state machine
                                              │
   audio ──▶ pitch / chord detect  ──────────┤
   (host or  (host, numpy)                    ▼
    glasses)                          screen payload (0x0a) ──▶  Halo display (Lua)
```

| File | Role |
|------|------|
| `tuner_core.py` | Pitch detection (autocorrelation) + note/cents mapping. Pure, tested. |
| `chords.py` | Chromagram + triad template matching (24 maj/min chords) + `ProgressionTracker`. Pure, tested. |
| `setlist_loader.py` | Parses a Halo Setlist `setlists.json` export into songs + chord sequences. Pure, tested. |
| `app_controller.py` | Menu/mode state machine; turns button events + analysis into wire payloads. Pure, tested. |
| `audio_sources.py` | Windowed audio: synth tones, synth chords, `.wav`, live mic. |
| `halo_music.py` | Host driver: emulator demos, live mic window, real-hardware path. |
| `lua/music_app.lua` | On-device renderer (menu/tuner/chord/setlist) + button/tap forwarding. |

**One device app, both targets.** `music_app.lua` branches on
`frame.HARDWARE_VERSION`: on real glasses it streams its mic to the host *and*
renders; on the emulator (mic is a no-op) it only renders and the host supplies
the audio (your laptop mic, a `.wav`, or synthesized notes).

**The display is a circle, not a square.** The framebuffer is 256×256 but only
the inscribed circle is visible on real hardware, so text near the edges (and
especially near the narrow top/bottom) gets clipped. `music_app.lua` uses a
`fit_text` helper that computes the available width at each vertical position
(the chord of the circle) and auto-shrinks/centers text to stay inside. Any new
screen should draw through `fit_text` rather than positioning text by hand.

### Navigation

The glasses' button drives the menu — same input path on emulator (injected
events) and hardware (forwarded device buttons):

| Input | In menu | In Tuner / Chords | In Setlist |
|-------|---------|--------------------|------------|
| single click | next item | — | next chord (next song at end) |
| double click | previous item | back to menu | previous chord (previous song at start) |
| long press | select item | back to menu | back to menu |

(In the emulator `--mic` window these map to keys: `Space`=single, `D`=double,
`L`=long, `T`=tap.)

### Exiting

Select **Exit** from the menu (navigate to it, then long-press). The device
stops the mic, shows a brief "Goodbye", clears the screen, and ends the script —
returning the glasses to idle. The host sees this and tears down too, so both
sides stop cleanly. (You can also just close the `--mic` window or Ctrl-C the
host.)

## Run it on the emulator (no hardware)

From the `python/` workspace root:

```bash
# Headless showcase of every screen -> PNGs in ./music_output/
uv run python apps/guitar_tuner/halo_music.py --emulator --demo

# Just the chord-progression demo (C - G - Am - F)
uv run python apps/guitar_tuner/halo_music.py --emulator --demo-chords

# Just the setlist demo (uses the bundled sample_setlist.json)
uv run python apps/guitar_tuner/halo_music.py --emulator --demo-setlist

# Live: tune and detect chords from your computer's mic, navigate the menu
uv pip install sounddevice          # one-time, optional
uv run python apps/guitar_tuner/halo_music.py --emulator --mic
#   window keys: SPACE=next  D=prev  L=select / back to menu
```

### Loading your own setlist

Pass the `setlists.json` exported by the Halo Setlist Flutter app (its app
documents directory) to drive the Setlist screen with your own songs:

```bash
uv run python apps/guitar_tuner/halo_music.py --emulator --mic \
    --setlist /path/to/setlists.json
```

Without `--setlist`, the demos fall back to the bundled `sample_setlist.json`.

## Run it on real Halo glasses

Same app, no `--emulator` — the glasses stream their own mic to the host:

```bash
uv run python apps/guitar_tuner/halo_music.py
```

> The hardware path uses `BrilliantMsg` + `RxAudio` streaming but hasn't been
> tested on a physical device yet. Expect to tune the window/sample settings on
> first run.

## Tests

```bash
uv run --with pytest python -m pytest apps/guitar_tuner/tests/ -q
```

Covers pitch accuracy (within ~1 cent on synthesized strings), chord
recognition for all the common open chords, progression debouncing, and the
menu state machine.

## How chord detection works

1. **Chromagram** — fold the FFT magnitude spectrum into 12 pitch-class bins.
2. **Template match** — cosine-similarity against 24 binary triad templates
   (major + minor for each root); the best match wins, gated on confidence.
3. **Progression** — `ProgressionTracker` requires a chord to hold for a few
   windows before "confirming" it, then appends distinct chords to the history.

Chords use a longer analysis window than the tuner (~0.35 s vs ~0.1 s) for
low-note frequency resolution — the live/hardware drivers keep a rolling buffer
for this.

### Extending it

- **More chord types** — add interval sets to `CHORD_QUALITIES` in `chords.py`
  (e.g. `("7", [0,4,7,10])`, `("m7", [0,3,7,10])`, `("sus4", [0,5,7])`).
- **Song sections (verse / chorus / bridge)** — *deferred.* The progression is
  kept as an ordered list in `ProgressionTracker.history`; the next step is to
  run repeated-subsequence detection over it to label recurring sections. The
  data structure is already in place for this.

## Wire format

Host → device is a `TxPlainText` (flag `0x0a`); the first field selects the
on-device renderer:

| Payload | Screen |
|---------|--------|
| `MENU\|<sel>\|Tuner;Chords;Setlist;Exit` | menu, item `<sel>` highlighted |
| `TUNE\|<note>\|<cents>\|<state>` | tuner (`state`: ok/near/off/idle) |
| `CHORD\|<current>\|<c1 c2 ...>\|<conf>` | chord + progression + confidence% |
| `SETLIST\|<song title>\|<current>\|<next>` | setlist chart (`<next>` empty at end of song) |

Device → host is a 2-byte input event on flag `0x32`:
`[0x32, code]` where code is `1`=single, `2`=double, `3`=long, `4`=tap.
