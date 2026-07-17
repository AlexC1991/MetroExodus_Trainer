# Metro Exodus Trainer

A self-contained live trainer for **Metro Exodus** (Steam build). PySide6 GUI +
[Frida](https://frida.re) runtime memory hooking. No Cheat Engine or other tools
required — it attaches to the running game on its own.

> Single-player only. Runtime memory only — it never touches your save files.

![Trainer – full window](screenshots/trainer_full.png)

<p align="center"><img src="screenshots/trainer_overlay.png" alt="In-game overlay" width="300"></p>

*Left/top: the full control window. Above: the keyboard-navigable in-game overlay
(arrow keys to move, → to toggle, Insert to hide — works without a mouse).*

## Files (this folder)

| File | What it is |
|---|---|
| `metro_trainer.py` | The trainer (GUI + Frida agent, all in one) |
| `metro_display.py` | Win32 display-mode switcher (borderless/windowed) |
| `TRAINER.bat` | Launches the full window |
| `TRAINER_OVERLAY.bat` | Launches the keyboard-navigable in-game overlay |
| `metro_trainer_tk_backup.py` | Old Tkinter version (backup only) |
| `trainer_waypoints.json` | Saved teleport waypoints |
| `_archive/` | All earlier dev/probe scripts + the save-editor tools (kept, not deleted) |

## Requirements

- The pinned Python (Python 3.12) with: `PySide6`, `frida`, `keyboard`
- Run **as Administrator** (Frida needs it to attach)

## How to use

1. Launch **Metro Exodus** and **load a save** (be in actual gameplay, not the menu).
2. Run `TRAINER.bat` (or `TRAINER_OVERLAY.bat` for the in-game overlay).
3. Flip cheats on/off. Set hotkeys in the footer chips.

> **IMPORTANT — the "Re-scan" button.** Metro's anti-tamper keeps some gameplay
> code (ammo, medkits, survival meters, God-Mode's player check, time-of-day)
> **encrypted until you first use that system this session.** So a cheat can show
> greyed-out (N/F) until you fire a gun / use a medkit / breathe through the mask,
> etc. After using a system, click **Re-scan cheats** (WORLD panel) to arm it.
> There's a brief pause while it scans — that's normal.

## Cheats

**Confirmed working**
- **Infinite Ammo**, **Infinite Medkits**
- **God Mode** (protects *you* only — enemies still die) + **One-Hit-Kill** (enemies)
  — these need the player-pointer, which arms after you take one hit
- **No Reload** (magazine guns; the crossbow re-cocks by design)
- **Inf Gas Filter** (tops up your filter reserve → effectively infinite mask time)
- **Inf Battery / Flashlight**
- **Mask + Repair** — equip a cracked mask and it restores to pristine
- **FOV** slider, **Time of Day** (freeze + Day/Night nudges)
- **Display mode** — Borderless / Windowed / Restore (adds the borderless mode Metro
  lacks; **fixes the game closing on alt-tab**)

**Movement**
- **Super Speed** — walk-based, no stamina; adjustable multiplier
- **Super Jump** — press **Space**; grounded-gated (no air-jump); running jumps sail
  forward (long-jump); adjustable height; pair with God Mode for big drops
- **Fly** — **Space** = up, **Left-Ctrl** = down, release = hover, **WASD** = move
- **Safe Teleport**, waypoints, directional move builder, NoClip (experimental)

**Weapon / world (ported patterns — enable and verify on your build)**
- No Recoil, No Spread, No Sway, No Overheat, Always Stealth
- Inf Throwables, Inf Mask Filter Time (per-filter countdown)

## Known limitations

- **Mask filter countdown** (the watch timer) isn't frozen directly; Inf Gas Filter's
  90-filter reserve covers it in practice.
- **Attach scan can pause the game ~10s** while it hooks all anti-tamper copies. This is
  a one-time cost per attach.

## Notes

- All cheats are runtime-only (nothing is written to your save or game files).
- If a cheat greys out after working, use **Re-scan** — the anti-tamper code may have
  relocated to a new memory cave.
