# Changelog

## v1.0.0

First public release.

**Cheats**
- Infinite Ammo, Infinite Medkits, Infinite Throwables
- God Mode (player-only — enemies stay killable) and One-Hit-Kill (adjustable damage x)
- No Reload, No Recoil, No Overheat, No Spread, No Sway, Always Stealth
- Inf Gas Filter (filter reserve → effectively infinite mask time), Inf Battery/Flashlight,
  Inf Mask Filter Time, Inf Air Pressure
- Gas mask **repair** — equip a cracked mask and it restores to pristine
- FOV slider, Time of Day (freeze + day/night nudge)
- Display-mode switcher (Borderless / Windowed / Restore) — adds the borderless mode Metro
  lacks and fixes the game closing on alt-tab

**Movement**
- Super Speed (walk-based, no stamina), Super Jump (grounded-gated, long-jump glide),
  Fly mode (Space/Ctrl/WASD), Safe Teleport, waypoints, directional move builder, NoClip

**Under the hood**
- Full in-game overlay (keyboard-navigable, no mouse needed)
- Anti-tamper hardened: hooks **all** decrypted "cave" copies of each protected function,
  and a **Re-scan** button arms cheats whose code decrypts after you use that system
- Rebindable hotkeys, command console

**Known limitations**
- Mask per-filter countdown isn't frozen directly (the 90-filter reserve covers it)
- ~10s scan pause when the trainer first attaches (one-time)
