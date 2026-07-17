# Metro Exodus Trainer — What's Possible (capability map)

Compiled 2026-07-11 from: your CE tables (Ultimate CT, Metro Exodus.CT), FLiNG +10,
the {hex} +34 trainer, the pointer map we built, and what we've **actually proven** this session.

Confidence is tied to **mechanism**, because that's what decides difficulty:

- **Pointer value** = find a base pointer via one code hook, then read/write `[base+offset]`.
  This is *exactly* how our working teleport works — so anything in this class is essentially done tech.
- **Code hook** = patch/NOP an instruction (e.g. the "ammo -= 1" line). Frida can do this
  (`Memory.patchCode`), and **your CE tables already contain the exact byte patterns**, so it's
  *porting*, not discovery.
- **Needs research** = the item / inventory / upgrade systems, which none of the tables expose cleanly.

---

## TIER 1 — 100% (proven mechanism: pointer read/write + our "freeze" loop)

Same exact method as the teleport that already works. To make something "infinite," we just
keep writing the max value every frame (the hold loop we already built). Very high confidence.

| Feature | How | Source |
|---|---|---|
| **Teleport / set position** | `[coordHook]+10/14/18` | ✅ DONE, working |
| **Unstuck (up / sideways)** | write player XYZ | ✅ DONE |
| **Waypoints (save/return)** | store + write XYZ | ✅ DONE |
| **Infinite / set Health** | `[healthHook]+388` (clamp to max) | Ultimate CT |
| **Infinite Gas Mask Durability** | `[gasMaskDur]+388` | Ultimate CT |
| **Infinite Gas Mask Filter (+ reserve)** | `+A90/+A94`, `[reserve]+390` | Ultimate CT |
| **Infinite Air Pressure / Battery** | `[airHook]+1A70`, battery ptr | Ultimate CT |
| **Set Time of Day** | `[timeHook]+3C` | Ultimate CT |
| **Camera pitch/yaw read+set** | `[camHook]+938/+93C` | Ultimate CT |
| **Read live health/filters/etc. in GUI** | read the same pointers | — |

> These are "give me X" / "keep X full" cheats. They're the safest, fastest wins after teleport.

---

## TIER 2 — Possible now (port the CE code-hooks to Frida)

Each needs an AOB scan + a small code patch. **The CE tables already have the exact patterns and
patch bytes**, so this is porting + a quick live verify per cheat — not open-ended research.
Confidence: high; effort: ~a handful per session.

**Combat / survival**
- Infinite Ammo (takes effect on reload)   — hook the ammo decrement
- No Reload
- One-Hit-Kill / Damage Multiplier  (combatant-health hook)
- No Fall Damage
- Radiation immunity (prevent radiation health drain)
- Infinite Medkits
- Infinite Throwables
- Infinite Resources / crafting materials (clamp on use)

**Weapon handling**
- No Overheat / No Weapon Heat
- No Recoil, No Spread, No Sway
- Fire-rate modifier
- No Weapon Jamming
- Clean weapons / no dirt buildup

**Movement / world**
- **No Collision (noclip)** — the *ultimate* unstuck; in Metro Exodus.CT
- Super Speed / player speed
- Game Speed: **Slow-motion / speed-up / freeze time** (time-scale)
- FOV change
- Turn off all light sources

---

## TIER 3 — Needs more research (not in the tables; deeper RE)

These touch the item/inventory/upgrade/quest systems, which none of your tables or trainers
expose cleanly. Each is a real RE task (find the struct, understand item IDs, etc.).

- **Give / spawn specific weapons**
- **Add specific items** to inventory (by type)
- **Unlock all weapon upgrades / attachments**
- Edit **money / materials by exact amount** (vs just "infinite")
- **Item quality** editing
- Ammo-type / loadout swapping
- Enemy / NPC manipulation, spawn control
- Quest / story flags

---

## Save-file editing (separate track — different from runtime trainer)

| Thing | Status |
|---|---|
| **Save CRC checksum** | ✅ **SOLVED** — edited saves load (CRC32 trailer) |
| **Player position in the save** | ❌ **Not viable** — proven checkpoint/navmesh-based, not an editable coordinate |
| **Inventory / resources / upgrades in the save** | ⚠️ **Possible but needs research** — CRC is solved, so *if* we locate a field we can edit it; finding each field is the work |

---

## Bottom line / recommended order

1. **Tier 1 stat cheats** (health, gas mask, filters, air, time) — quick, 100%, right after teleport. ← do next
2. **Noclip + game-speed + no-fall-damage** (Tier 2, high value, easy ports).
3. **Infinite ammo / no reload / one-hit-kill / weapon mods** (Tier 2 combat ports).
4. **Item/weapon giving & upgrades** (Tier 3) — only if you want it; it's real research.

Everything in Tier 1 and Tier 2 is achievable with the trainer we've already built (Frida + GUI +
hotkeys/console). Tier 3 is the only part that would need genuine new reverse-engineering.
