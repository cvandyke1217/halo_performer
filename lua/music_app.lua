-- music_app.lua - on-device shell for the Halo music app (tuner + chords).
--
-- Pairs with: halo_music.py
--
-- The device is a thin renderer + input forwarder:
--   * It forwards button clicks and IMU taps to the host (flag 0x32) so the
--     host's AppController can drive menu navigation and mode switching.
--   * It renders whatever screen the host sends down (flag 0x0a TxPlainText):
--       MENU|<sel>|<item0>;<item1>;...
--       TUNE|<note>|<cents>|<state>
--       CHORD|<current>|<c1 c2 c3 ...>|<conf>
--
-- On real hardware it also streams the microphone to the host (audio.min);
-- on the emulator the mic is a no-op so the host supplies audio instead.

local data = require('data.min')
local plain_text = require('plain_text.min')

local IS_EMULATOR = (frame.HARDWARE_VERSION == 'EMULATOR')

local audio
if not IS_EMULATOR then
    audio = require('audio.min')
end

local TEXT_FLAG = 0x0a   -- host -> device: screen payload
local EVENT_FLAG = 0x32  -- device -> host: input event

local CX = 128

-- Colors (0xRRGGBB).
local C_DIM   = 0x707070
local C_LABEL = 0xC0C0C0
local C_WHITE = 0xFFFFFF
local C_OK    = 0x33EE55
local C_NEAR  = 0xEEDD33
local C_OFF   = 0xEE7733
local C_TICK  = 0x808080
local C_ACCENT = 0x33AAEE

local function split(s, sep)
    local out = {}
    for field in (s .. sep):gmatch('([^' .. sep .. ']*)' .. sep) do
        out[#out + 1] = field
    end
    return out
end

-- The Halo display is a CIRCLE, not a square. Only pixels within this radius of
-- the center (128,128) are actually visible, so all text must fit inside the
-- chord of the circle at its vertical position or it gets clipped at the edges.
local SAFE_R = 116

-- Approx width of a glyph string at a given font size (PIL/default-ish metrics).
local function text_width(text, size)
    return #text * size * 0.58
end

-- Half-width of the visible circle at vertical coordinate y.
local function half_width_at(y)
    local dy = math.abs(y - 128)
    if dy >= SAFE_R then return 0 end
    return math.sqrt(SAFE_R * SAFE_R - dy * dy)
end

-- Largest font size <= max_size at which `text` fits the circle at baseline y.
local function fit_size(text, y, max_size, min_size)
    min_size = min_size or 10
    local size = max_size
    while size > min_size do
        -- a glyph row spans y .. y+size; the narrower end constrains us
        local hw = math.min(half_width_at(y), half_width_at(y + size))
        if text_width(text, size) <= 2 * hw then break end
        size = size - 1
    end
    return size
end

-- Draw text horizontally centered, shrinking and clamping to stay in the circle.
-- Returns the size actually used (handy for drawing a backing box first).
local function fit_text(text, y, max_size, color, min_size)
    local size = fit_size(text, y, max_size, min_size)
    frame.display.set_font(1, size)
    local hw = math.min(half_width_at(y), half_width_at(y + size))
    local w = text_width(text, size)
    local x = math.floor(CX - w / 2)
    local left = math.ceil(CX - hw)
    if x < left then x = left end
    frame.display.text(text, x, y, color)
    return size
end

-- ---------------------------------------------------------------- input
local function send_event(code)
    -- Best-effort; retry while Bluetooth is busy.
    for _ = 1, 5 do
        if pcall(frame.bluetooth.send, string.char(EVENT_FLAG, code)) then return end
        frame.sleep(0.003)
    end
end

frame.button.single(function() send_event(1) end)
frame.button.double(function() send_event(2) end)
frame.button.long(function() send_event(3) end)
frame.imu.tap_callback(function() send_event(4) end)

-- ---------------------------------------------------------------- renderers
local function draw_menu(parts)
    local sel = tonumber(parts[2] or '0') or 0
    local items = split(parts[3] or '', ';')

    frame.display.clear(0)
    fit_text('HALO MUSIC', 44, 22, C_ACCENT)

    -- One font size for every item, sized so the longest label fits at the
    -- lowest (narrowest) row.
    local y0, spacing, max_size = 96, 32, 20
    local last_y = y0 + spacing * (#items - 1)
    local size = max_size
    for i = 1, #items do
        size = math.min(size, fit_size(items[i], last_y, max_size))
    end

    local y = y0
    for i = 1, #items do
        local selected = (i - 1 == sel)
        local color = selected and C_OK or C_LABEL
        local w = text_width(items[i], size)
        local x = math.floor(CX - w / 2)
        if selected then
            -- highlight box sits behind the (centered) label
            frame.display.rect(x - 12, y - 4, math.floor(w) + 24, size + 10, 0x203020, true)
        end
        frame.display.set_font(1, size)
        frame.display.text(items[i], x, y, color)
        y = y + spacing
    end

    -- (Navigation hint intentionally omitted; see README for controls.)
    frame.display.show()
end

local function color_for_state(state)
    if state == 'ok' then return C_OK
    elseif state == 'near' then return C_NEAR
    elseif state == 'off' then return C_OFF
    else return C_WHITE end
end

local function draw_tuner(parts)
    local note = parts[2] or '--'
    local cents = math.floor(tonumber(parts[3] or '0') or 0)
    local state = parts[4] or 'idle'

    frame.display.clear(0)
    if note == '--' or state == 'idle' then
        fit_text('Listening...', 116, 22, C_DIM)
        frame.display.show()
        return
    end

    local col = color_for_state(state)
    fit_text(note, 50, 60, col)

    local cstr = (cents >= 0 and '+' or '') .. cents .. ' cents'
    fit_text(cstr, 128, 20, C_LABEL)

    local gy, half = 174, 82
    frame.display.line(CX - half, gy, CX + half, gy, C_TICK)
    frame.display.line(CX, gy - 12, CX, gy + 12, C_WHITE)
    local zone = math.floor(5 / 50 * half)
    frame.display.line(CX - zone, gy - 6, CX - zone, gy + 6, C_OK)
    frame.display.line(CX + zone, gy - 6, CX + zone, gy + 6, C_OK)
    local cc = cents
    if cc > 50 then cc = 50 elseif cc < -50 then cc = -50 end
    local mx = CX + math.floor(cc / 50 * half)
    frame.display.rect(mx - 3, gy - 18, 6, 36, col, true)

    local hint
    if state == 'ok' then hint = 'IN TUNE'
    elseif cents < 0 then hint = 'tune UP'
    else hint = 'tune DOWN' end
    fit_text(hint, 200, 18, col)
    frame.display.show()
end

local function draw_chords(parts)
    local current = parts[2] or '--'
    local progression = split(parts[3] or '', ' ')
    local conf = parts[4] or '-'

    frame.display.clear(0)
    -- Header: "CHORD" with confidence folded in and centered, so the percentage
    -- never runs off the right edge of the circle.
    local header = 'CHORD'
    if conf ~= '-' then header = 'CHORD  ' .. conf .. '%' end
    fit_text(header, 34, 16, C_DIM)

    -- Big current chord.
    local col = (current == '--') and C_DIM or C_OK
    local shown = (current == '--') and '--' or current
    fit_text(shown, 62, 58, col)

    -- Progression line: most recent chords; fit_text shrinks it to the circle.
    local start = math.max(1, #progression - 5)
    local shown_prog = {}
    for i = start, #progression do shown_prog[#shown_prog + 1] = progression[i] end
    local line = table.concat(shown_prog, ' ')
    if line ~= '' then
        fit_text(line, 150, 20, C_LABEL)
    end

    -- Divider + hints.
    frame.display.line(CX - 70, 182, CX + 70, 182, 0x303030)
    fit_text('progression', 190, 16, C_DIM)
    fit_text('hold = menu', 212, 16, C_DIM)
    frame.display.show()
end

local function draw_exit(parts)
    frame.display.clear(0)
    fit_text(parts[2] or 'Goodbye', 116, 30, C_ACCENT)
    frame.display.show()
end

-- Setlist screen: song title, big current chord, small "Next: X" hint.
-- Mirrors halo_setlist's frame_app.lua draw_chord, plus a song title header.
local function draw_setlist(parts)
    local title = parts[2] or ''
    local current = parts[3] or '--'
    local next_chord = parts[4] or ''

    frame.display.clear(0)
    fit_text(title, 34, 16, C_LABEL)
    fit_text(current, 90, 70, C_ACCENT)

    if next_chord ~= '' then
        fit_text('Next: ' .. next_chord, 196, 24, C_WHITE)
    else
        fit_text('End of song', 196, 20, C_LABEL)
    end

    frame.display.show()
end

-- Set by render() when the host asks the app to quit; the main loop sees it,
-- cleans up, and ends the script (returning the glasses to idle).
local exiting = false

local function render(payload)
    local parts = split(payload, '|')
    local screen = parts[1]
    if screen == 'TUNE' then draw_tuner(parts)
    elseif screen == 'CHORD' then draw_chords(parts)
    elseif screen == 'SETLIST' then draw_setlist(parts)
    elseif screen == 'EXIT' then draw_exit(parts); exiting = true
    else draw_menu(parts) end
end

-- ---------------------------------------------------------------- main loop
-- Initial paint at boot; the host re-sends the authoritative menu on connect.
render('MENU|0|Tuner;Progression Detection;Setlist;Exit')
if not IS_EMULATOR then
    audio.start({ sample_rate = 8000, bit_depth = 16 })
end
print(0)   -- ready

while true do
    local ok = pcall(function()
        if not IS_EMULATOR then
            audio.read_and_send_audio()
        end
        local items = data.process_raw_items()
        for i = 1, #items do
            if items[i][1] == TEXT_FLAG then
                local parsed = plain_text.parse_plain_text(items[i][2])
                if parsed ~= nil and parsed.string ~= nil then
                    render(parsed.string)
                end
            end
        end
        frame.sleep(0.02)
    end)
    -- Exit cleanly on a host EXIT message (user picked "Exit") or on any error.
    if exiting or not ok then
        if not IS_EMULATOR and audio ~= nil then pcall(audio.stop) end
        if exiting then frame.sleep(0.6) end  -- let the goodbye screen linger
        frame.display.clear(0)
        frame.display.show()
        break
    end
end
