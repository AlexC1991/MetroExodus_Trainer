# Metro Exodus Trainer — Build Plan / Roadmap

Companion to `TRAINER_CAPABILITIES.md`. This is the concrete implementation plan.
Updated 2026-07-11.

## Architecture (already in place)
`metro_trainer.py` = **PySide6 single-window switchboard** (Metro-themed design,
radiation-trefoil icon) + one Frida agent (`AGENT_JS`). Old Tkinter version kept
at `metro_trainer_tk_backup.py`. Layout: header (POS X/Y/Z + MARKED telemetry) ·
NAVIGATION · SURVIVAL SYSTEMS · WEAPON SYSTEMS (+ AMMO) · footer (hotkeys + console).
The agent is **data-driven**: a cheat = one row in `STATS` (freeze a value) or
`PATCHES` (NOP an instruction). Adding a cheat = add its AOB row + a GUI toggle.
Every cheat self-reports **ready / not found** after its AOB scan, so nothing is
written blindly and a build mismatch just greys the toggle out.

- `STATS[]`  -> hook the read instruction, capture base register, freeze `[base+off]`.
- `PATCHES[]` -> scan the instruction, NOP it on toggle (restore original on off).

## Status legend
- ✅ wired in the GUI now (needs your one-time in-game verify)
- 🔜 next: AOB known, just add a row + toggle
- 🔬 research: no clean AOB in the tables

---

## TAB: Player  — ✅ DONE & verified
Teleport, unstuck (up/sideways), waypoints, live position. Coord hook proven.

## TAB: Survival  — ✅ wired (NOP the *decrement*, safe)
> LESSON LEARNED: freeze-by-write (writing a value on every read-hook hit) is
> UNSAFE — a shared read instruction fires for many objects, so we stamped data
> into random memory and crashed on a fall. **Correct method = NOP the subtract.**

| Cheat | AOB (subtract) | NOP len |
|---|---|---|
| Infinite Health | `F3 0F 5C 52 14 F3` | 5 |
| Infinite Mask Durability | `F3 0F 5C 83 88 03 00 00 F3` | 8 |

**Pulled (need their *decrement* AOBs, not the read AOBs):** Infinite Filter,
Battery, Mask-Filter-Time, Air Pressure. The read-hooks (`F3 0F 10 …`) are for
*displaying* the value, not for the cheat. To do these safely we find the
`subss`/`sub` that drains each (same way as health) — moved to 🔜 NEXT.

## TAB: Weapons  — ✅ wired (NOP, beta)
| Cheat | AOB | len |
|---|---|---|
| No Reload | `44 2B FB 44 0F B6 C7` | 3 |
| No Overheat | `F3 0F 10 87 C0 18 00 00` | 8 |
| No Recoil | `F3 0F 59 BC 39 78 17 00 00` | 9 |
| No Spread | `F3 0F 59 B6 24 09 00 00` | 8 |
| No Sway | `F3 44 0F 10 87 40 3A 00 00` | 9 |

---

## ✅ v2 WIRED (2026-07-11) — now live in the GUI
- **NoClip** (both physx NOPs) — LOCATION column toggle + F5.
- **God Mode** — combo switch = infhealth + infmask.
- **Safe Teleport** (default ON) — every teleport/unstuck auto-enables infhealth
  and *pulses* NoClip 2 s (phase through building geometry, then collision
  returns and you settle) so landings/inside-mesh spawns don't kill you.
- **Infinite Ammo / Resources / Medkits / Throwables** — via the safe COUNTERS
  system (capture the struct on its own read, re-write the count on the game's
  proven-valid pointer in onLeave — the ammo pattern, NOT the crash-prone freeze).
- Directional move builder (Fwd/Back/Left/Right/Up/Down stack -> GO); ammo-amount
  UI removed (Infinite Ammo toggle only).

**Live-verify TODO for next time the game is open:**
- **No Reload** — AOB `44 2B FB` matches but patches the wrong instruction on this
  build (mag still empties). Retarget with a live trace of the mag-decrement.
- **True Forward/Back/Left/Right** — currently world-relative (Fwd=+Z). For
  facing-relative, hook camera yaw (`[camHook]+938/+93C`) and rotate the offset.
- Death-bypass / big-fall insta-kill + stamina were left OUT (blind NOP of a
  compare/jump can insta-kill); do them with live testing, not desk-ported.

## 🔜 NEXT — AOBs already extracted, just add rows (Tier 2)
Drop these into `PATCHES`/`COUNTERS` and add a toggle.

| Cheat | AOB | How |
|---|---|---|
| Infinite Stamina | `80 79 40 00 74 16` | patch the `[reg+0x40]==0` check (needs live verify) |
| No Fall Damage / Death Bypass | `3C 01 0F 86 BB 00 00 00` | patch the death compare/jump (needs live verify) |
| No Weapon Cleaning | `48 0F 44 C5 0F B7 08 ...` | patch (from table) |
| FOV | `F3 0F 10 65 50` | stat `[rbp+0x50]` |
| Player Speed / Walk | `F3 0F 10 83 28 21 00 00` | stat `[rbx+0x2128]` |
| Speed multiplier | `F3 0F 59 F0 45 85 F6` | stat/patch |
| Stealth (always) | `89 11 B8 01 00 00 00` | patch |
| Time of Day | `48 8B 80 28 D3 00 00` | write the hour value |
| **Noclip** | physx: `TMNC 89 42 10 8B 46 64`, `TMNC1 F3 0F 11 40 10 F3 0F 10 4D FB` | NOP the collision-position write (near the coord hook) |

**Note on "infinite health" alt path:** the table also NOPs the subtract
`F3 0F 5C 52 14` (subss) — cleaner than freeze; keep the freeze as the safe default.

**Game speed / slow-motion:** FLiNG exposes it; the simple table doesn't have a clean
AOB. Path: find the global **time-scale float** (scan for 1.0 that changes with an
in-game slow-mo trigger, or hook the frame-delta multiply). Light research.

---

## 🔬 RESEARCH — not in any table (Tier 3)
Real reverse-engineering, in rough order of effort:

1. **Give / spawn weapons** — find the "add weapon to inventory" call. Approach:
   hook the pickup path, log the weapon-id argument, then call it with chosen ids.
2. **Add items / ammo types** — same inventory-add path with item ids.
3. **Unlock all upgrades / attachments** — find the per-weapon upgrade bitmask/struct
   and set all bits; or hook the "is upgrade owned" check to always-true.
4. **Money / materials by exact amount** — the resource struct (we have the *count*
   read AOBs) → write an exact value instead of freeze.
5. **Item quality** — locate the quality field on the inventory item struct.
6. **Enemy/NPC control, quest flags** — deep; low priority.

Method for all: Frida hook the relevant read/call, log args live (we have the
tracer pattern), identify the id/field, then expose a GUI control. Each is a
self-contained mini-investigation of ~1 session.

---

## Verification workflow (because AOBs can't be desk-tested)
1. Launch game → in a level → run trainer.
2. Each toggle shows **ready** (AOB matched) or **not found** (build mismatch).
3. Flip a "ready" toggle, watch the effect in-game. If a NOP toggle misbehaves,
   turning it off restores the original bytes; if it ever crashes, that AOB is
   removed/flagged and we use the freeze alternative.
4. Report which are ready/not-found; I adjust patterns for your exact build
   (1.0.0.7 vs Enhanced 2.x may shift some AOBs — that's the only likely gotcha).

## Save-file editor (separate app, already built)
CRC solved → non-position value edits are possible; position is checkpoint-based
(dead end). Folding it in as a 5th "Save" tab is a later nicety, not core.
