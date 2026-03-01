# Local Tetris (Python)

Local single-player Tetris with modern rules and a gameplay model close to TETR.IO.

![](\assets\1.png)

## Features

- 7-bag piece randomizer
- SRS rotation system (explicit orientation matrices for I/J/L/O/S/T/Z)
- Standard wall-kick logic
- Hold / Ghost / optional 180 rotation
- Spin support:
  - T-Spin Mini
  - T-Spin Single / Double / Triple
  - All-Spin (including common L-Spin / Z-Spin cases)
- Scoring model close to TETR.IO:
  - Spin / Mini Spin / B2B / Combo / All Clear
  - Event text uses Mini/Single/Double/Triple/Quad
- Attack/B2B tracker close to modern TETR.IO:
  - Multiplier combo behavior
  - B2B charging and surge tracking
  - Damage type labels and B2B stats in HUD

## Modes

- 40 Lines
- Blitz (120s)
- Zen (endless)
- Custom (target lines / time limit / endless)
- VS Bot (local 1v1 against a configurable PPS bot)
  - Includes incoming garbage warning bars (red) beside each board
  - Match format configurable via `VS First To` (e.g. first to 3)
  - Match-phase callouts: `MATCH POINT` and `TIE BREAKER`
  - Round break screen with hidden boards + 5-second countdown
  - Final match result page with animated victory/defeat and full stats

## UI Layout (tetr.io-like)

- Hold: top-left
- Next queue: right side
- Stats (Mode/Score/Lines/Level/Time): bottom-left
- Responsive scaling for different resolutions
- `F11` fullscreen toggle, windowed resize supported

## Run

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

Controls for display:

- `F11`: toggle fullscreen/windowed
- In windowed mode, resizing is supported and layout reflows automatically
- In active play, press `ESC` twice (within ~1.2s) to return to menu

## Default Keys

- Move Left: Left
- Move Right: Right
- Soft Drop: Down
- Hard Drop: Space
- Rotate CW: Up
- Rotate CCW: Z
- Rotate 180: A
- Hold: C
- Pause: P
- Restart: R

VS Bot note:

- `R` is disabled during VS rounds (to avoid accidental reset input).

## Settings

Press `S` in-game to open settings.

You can configure:

- Gravity, Lock Delay, DAS, ARR
- SDF (soft-drop interval in ms)
- Ghost, 180 rotation, Hold toggle
- Custom mode parameters
- Bot PPS (for VS Bot mode)
- VS First To (match win condition)
- Full key bindings

Notes:

- Lower SDF means faster held soft drop.
- If soft drop is held and you hard drop, the next piece starts a fresh SDF cycle (no inherited instant drop).
- Config is saved in `config.json` (`F5` saves manually; leaving settings also saves).

## Scope

- Local play (solo + local VS Bot)
- No online multiplayer / matchmaking
- Target behavior is "close to TETR.IO", not a 1:1 official client clone

## Performance Notes

- Board background grid is cached and reused (not fully redrawn every frame)
- Font sizes and UI scale are resolution-aware
- HUD text is clipped to panel width to avoid overflow
