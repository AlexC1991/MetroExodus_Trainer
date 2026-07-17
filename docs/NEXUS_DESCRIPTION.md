# Modding-site description (paste-ready)

Nexus Mods and most modding sites accept **BBCode** in the description box. Paste the
block below, then upload `screenshots/trainer_full.png` and `screenshots/trainer_overlay.png`
through the site's own image uploader (they don't read local paths).

---

[size=6][b]Metro Exodus Trainer[/b][/size]

A self-contained live trainer for [b]Metro Exodus[/b] (Steam). No Cheat Engine, no extra
tools — launch it and it attaches to the running game on its own. [b]Single-player only.
It only reads/writes live memory and never touches your save files.[/b]

[size=5][b]Features[/b][/size]

[b]Combat & weapons[/b]
[list]
[*]Infinite Ammo (all weapons) & Infinite Throwables
[*]God Mode — protects [i]you only[/i], enemies still die
[*]One-Hit-Kill (adjustable damage multiplier)
[*]No Reload, No Recoil, No Overheat, No Spread, No Sway
[/list]

[b]Survival[/b]
[list]
[*]Infinite Medkits
[*]Infinite Gas Filter (effectively infinite mask time)
[*]Infinite Battery / Flashlight, Air Pressure
[*]Gas mask [b]repair[/b] — equip a cracked mask and it goes pristine
[*]Always Stealth (AI can't detect you)
[/list]

[b]Movement[/b]
[list]
[*]Super Speed (walk-based — no stamina drain)
[*]Super Jump (grounded-gated, running long-jumps)
[*]Fly mode (Space = up, Ctrl = down, WASD = move)
[*]Safe Teleport + waypoints + directional move builder
[*]NoClip (experimental)
[/list]

[b]World / QoL[/b]
[list]
[*]FOV slider
[*]Time of Day — freeze the day/night clock or nudge to day/night
[*][b]Display-mode switcher[/b]: Borderless / Windowed / Restore — adds the borderless
mode Metro is missing and [b]fixes the game closing when you alt-tab[/b]
[*]Full keyboard-navigable in-game overlay (no mouse needed)
[*]Rebindable hotkeys + command console
[/list]

[size=5][b]Requirements[/b][/size]
[list]
[*]Windows, Metro Exodus (Steam)
[*]Python 3.12 with PySide6, frida, keyboard ([i]pip install -r requirements.txt[/i])
[*]Run as Administrator (Frida needs it to attach)
[/list]

[size=5][b]How to use[/b][/size]
[list=1]
[*]Launch the game and [b]load a save[/b] (be in actual gameplay, not the menu).
[*]Run [b]TRAINER.bat[/b] (or [b]TRAINER_OVERLAY.bat[/b] for the overlay).
[*]Toggle cheats. If one is greyed out, [b]use that system once[/b] (fire a gun, use a
medkit, wear the mask…) then click [b]Re-scan cheats[/b] — Metro encrypts some cheat
code until the system is first used.
[/list]

[size=5][b]Notes[/b][/size]
[list]
[*]Runtime only — nothing is written to your saves or game files.
[*]A brief ~10s scan happens when the trainer first attaches.
[/list]

[i]Made with PySide6 + Frida. MIT licensed.[/i]
