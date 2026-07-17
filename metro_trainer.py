#!/usr/bin/env python3
"""
Metro Exodus Trainer (Frida + global hotkeys, no Cheat Engine).

PySide6 Metro-themed switchboard rebuilt from the design handoff:

  Header              - title, live POS X/Y/Z + MARKED telemetry
  LOCATION & MOVEMENT - safe teleport, directional move builder, mark/return, waypoints, noclip
  SURVIVAL SYSTEMS    - god mode, infinite health / mask, infinite supplies
  WEAPON SYSTEMS      - infinite ammo, no reload / overheat / recoil / spread / sway
  Footer              - rebindable global hotkeys + command console

Runtime engine: Frida. Coord teleport hook proven; stat/patch AOBs ported from
the CE tables (MetroExodus.exe / PhysX3_x64.dll). Cheats whose AOB isn't found
are greyed out; nothing is written blindly.

Safety model:
  * teleport / unstuck  -> write player XYZ (+ freeze briefly)
  * "infinite X" damage -> NOP the *decrement* instruction (never freeze-write to
    a base captured from a shared read hook; that corrupts memory and crashes)
  * "infinite supplies / ammo" -> capture the item struct on its own read, then
    re-write the count on the game's own proven-valid pointer (safe, like ammo)
"""
from __future__ import annotations
import json
import sys
import threading
import time
from pathlib import Path

import frida
try:
    import keyboard
    HAVE_KB = True
except Exception:
    HAVE_KB = False
try:
    import metro_display          # Win32 display-mode switcher (borderless/windowed) - no Frida needed
    HAVE_DISPLAY = True
except Exception:
    HAVE_DISPLAY = False

from PySide6.QtCore import Qt, QThread, Signal, QTimer, QPointF, QRectF, QSize, QEvent
from PySide6.QtGui import QPainter, QColor, QPixmap, QIcon, QFont, QPen, QPolygonF
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QLabel, QLineEdit, QPushButton, QFrame,
    QVBoxLayout, QHBoxLayout, QGridLayout, QListWidget, QAbstractButton,
    QInputDialog, QMessageBox, QMenu, QScrollArea,
)

PROC = "MetroExodus.exe"
# Config lives next to this script so the trainer is portable (no hardcoded user path).
_HERE = Path(__file__).resolve().parent
WAYPOINTS = _HERE / "trainer_waypoints.json"
HOTKEYS_FILE = _HERE / "trainer_hotkeys.json"

# ---------------------------------------------------------------------------
# Frida agent
# ---------------------------------------------------------------------------
AGENT_JS = r"""
'use strict';

/* ---------- teleport / coordinates (proven) ---------- */
const COORD_MOD = 'PhysX3_x64.dll';
const COORD_OFF = ptr('0x118364');
let seen = {}, remembered = null, freezeXYZ = null, freezeUntil = 0, holdOn = false;
/* Super Speed: amplify the player's own per-frame movement (works walking too, so
   no stamina/sprint needed). Proven live via position read/write. */
let speedOn = false, speedMult = 3.0, speedLast = null;
/* Super Jump: on each jump keypress Python calls jumpkick(); we add a smooth,
   decaying upward velocity to the player Y (data write, same field teleport uses).
   Works while moving because the keypress is caught raw, not amplified from motion. */
/* Super Jump (velocity-based). Player velocity block: vx=+0x40, vy=+0x44, vz=+0x48
   (confirmed live by writing them). A vy impulse launches a clean gravity arc; the
   horizontal velocity captured at launch is maintained through the air so a running
   jump sails forward (long-jump). Velocity is the engine's authoritative field, so
   writes aren't overridden the way position was. Works even on empty stamina.
   Grounded gate blocks air-jumps: standing = |dy|<0.002/frame, jumping ~0.04/frame
   (measured); "grounded" = no vertical move for ~140ms, else jumpkick refuses. */
let jLastY = null, jLastVMove = 0, jLaunchFrames = 0, jImpulse = 8.0, jGliding = false, jGlVX = 0, jGlVZ = 0;
/* Fly Mode: pin vertical velocity each frame (0 = hover/cancel gravity, +/- = rise/sink).
   Python feeds flyVy from the Space/Ctrl key state; horizontal is the game's native
   air-WASD (confirmed to drift fine). */
let flyOn = false, flyVy = 0.0;
function readXYZ(b) { return { x: b.add(0x10).readFloat(), y: b.add(0x14).readFloat(), z: b.add(0x18).readFloat() }; }
function writeXYZ(b, x, y, z) { try { Memory.protect(b.add(0x10), 16, 'rw-'); } catch (e) {} b.add(0x10).writeFloat(x); b.add(0x14).writeFloat(y); b.add(0x18).writeFloat(z); }
function plausible(x, y, z) { if (!isFinite(x) || !isFinite(y) || !isFinite(z)) return false; if (Math.abs(x) > 50000 || Math.abs(y) > 50000 || Math.abs(z) > 50000) return false; if (Math.abs(x) + Math.abs(y) + Math.abs(z) < 0.001) return false; return true; }
function onCoord(rax) { try { const p = readXYZ(rax); if (!plausible(p.x, p.y, p.z)) return; const k = rax.toString(); const now = Date.now(); const s = seen[k] || { calls: 0, ptr: rax }; s.x = p.x; s.y = p.y; s.z = p.z; s.t = now; s.calls++; seen[k] = s; } catch (e) {} }
function pickBest() { const now = Date.now(); const keys = Object.keys(seen); if (keys.length > 4000) { for (const k of keys) if (now - seen[k].t > 30000) delete seen[k]; } let best = null, bc = -1; for (const k in seen) { const s = seen[k]; if (now - s.t > 3000) continue; if (s.calls > bc) { bc = s.calls; best = k; } } return best; }
function playerPtr() { const k = pickBest(); if (k && seen[k]) remembered = seen[k].ptr; return remembered; }

/* ---------- patches (NOP an instruction to disable a behaviour) ----------
   nopoff = start the NOP this many bytes into the match (default 0). */
const PATCHES = [
  // infhealth is NO LONGER a blanket NOP here - the shared damage instruction
  // 'subss xmm2,[rdx+14]' hits BOTH the player and enemies, so NOPing it made
  // enemies invincible too. It's now handled by the DMG hook (player-specific
  // God Mode + One-Hit-Kill), see initDamage().
  // infmask is also NO LONGER a NOP: [rbx+388] is the mask CONDITION (0=broken,
  // 1=pristine), not a decrement. The MASK hook writes it to 1.0 (repairs + maintains,
  // the CT's proven method 'mov [rbx+388],(float)1.0'), see initMask().
  // No Reload = NOP the clip decrement 'sub r15d,ebx' at MetroExodus.exe+4D7E91.
  // Anchor on the STABLE preceding code (movzx r15d,[rsi+11A9]; mov rax,[rsi]) and
  // NOP the 3 bytes after it, so it matches this build whether or not the decrement
  // was already patched by a CE table. NB: magazine firearms only - the crossbow is
  // a pneumatic single-shot that re-cocks regardless (special-cased even in the CT).
  { id: 'noreload',  module: 'MetroExodus.exe', scan: '44 0F B6 BE A9 11 00 00 48 8B 06', nopoff: 11, len: 3 },
  { id: 'norecoil',  module: 'MetroExodus.exe', scan: 'F3 0F 59 BC 39 78 17 00 00', len: 9 },
  { id: 'nospread',  module: 'MetroExodus.exe', scan: 'F3 0F 59 B6 24 09 00 00', len: 8 },
  { id: 'nosway',    module: 'MetroExodus.exe', scan: 'F3 44 0F 10 87 40 3A 00 00', len: 9 },
  { id: 'nooverheat',module: 'MetroExodus.exe', scan: 'F3 0F 10 87 C0 18 00 00 4C', len: 8 },   // +4C disambiguates (the bare 8-byte pattern matched 2 sites, first was wrong)
  // noclip: stop the engine writing the player's collision position -> pass through geometry
  { id: 'noclip1',   module: 'PhysX3_x64.dll',  scan: '89 42 10 8B 46 64', len: 3 },            // mov [rdx+10],eax
  { id: 'noclip2',   module: 'PhysX3_x64.dll',  scan: 'F3 0F 11 40 10 F3 0F 10 4D FB', len: 5 }, // movss [rax+10],xmm0
  // Stealth (AI can't detect you): flip 'mov eax,1' -> 'mov eax,0' at two detection sites.
  { id: 'stealth1',  module: 'MetroExodus.exe', scan: '89 11 B8 01 00 00 00', patchoff: 2, bytes: [0xB8, 0x00] },
  { id: 'stealth2',  module: 'MetroExodus.exe', scan: '30 85 C0 75 15 B8 01 00 00 00', patchoff: 5, bytes: [0xB8, 0x00] },
];
let patchState = {};  // id -> {addr, len, orig, on, found}

/* ---------- counters (ammo / supplies): capture the item struct on its own
   read, then re-write the count on the game's proven-valid pointer. Safe. ---------- */
const COUNTERS = [
  // 'resources' removed: its read instruction (0F B7 41 70 C3) doesn't drive the displayed
  // scrap/chemicals count on this build (it never fired on backpack open), so it can't hold.
  { id: 'medkits',    module: 'MetroExodus.exe', scan: '0F B7 81 90 03 00 00',          reg: 'rcx', off: 0x390, val: 99,  hook: 'leave' }, // movzx eax,[rcx+390]
  { id: 'throwables', module: 'MetroExodus.exe', scan: '0F B7 81 00 05 00 00 C3',       reg: 'rcx', off: 0x500, val: 99,  hook: 'leave' }, // movzx eax,[rcx+500]
];
let counterState = {}; // id -> {ptr, off, reg, inf, val, found}

/* ---------- Infinite Ammo (ported from Metro Exodus.CT, SAFE) ----------
   The store 'mov [rcx+70],dx' is SHARED by many objects. The CT filters by the
   ammo-type id at [[rcx+58]+1C] and only acts on real ammo, setting dx before
   the store. We do the same: read the type id, and if it's real ammo, patch the
   dx register (this.context.rdx low word). Nothing is written to random memory. */
const AMMO_IDS = [0x0101007A/*Bolts*/, 0x0101007B/*Explosive Bolts*/, 0x01010082/*Buckshot*/,
                  0x01010080/*Handgun*/, 0x0101007E/*Sniper*/, 0x0101007C/*Assault Rifle*/,
                  0x0101007F/*AR Incendiary*/, 0x01010084/*Steel Balls*/,
                  0x01010085/*Incendiary Capsules*/, 0x01010086/*Flamethrower Fuel*/];
let AMMO = { found: false, inf: false, val: 999, ptr: null, hooked: {} };
function initAmmo() {
  scanAOBAll('MetroExodus.exe', '66 89 51 70 41 8B E8').forEach(function (addr) {   // mov [rcx+70],dx - hook every copy
    const k = addr.toString();
    if (AMMO.hooked[k]) return;
    try {
      Interceptor.attach(addr, { onEnter() {
        try {
          const rcx = this.context.rcx;
          const typeObj = rcx.add(0x58).readPointer();
          const id = typeObj.add(0x1C).readU32() >>> 0;
          if (((id & 0xFFFFFF00) >>> 0) !== 0x01010000) return;   // ammo-type family 0x010100xx only (type-checked, safe on false matches)
          AMMO.ptr = rcx;                            // remember for read/set
          if (AMMO.inf) {                            // force dx = val before the store runs
            this.context.rdx = this.context.rdx.and(ptr('0xFFFFFFFFFFFF0000')).or(AMMO.val & 0xFFFF);
          }
        } catch (e) {}
      }});
      AMMO.hooked[k] = 1;
    } catch (e) {}
  });
  AMMO.found = Object.keys(AMMO.hooked).length > 0;
}

function scanAOB(module, aob) {
  // Fast path: the module's own range (core-engine code lives here).
  try { const m = Process.getModuleByName(module); const r = Memory.scanSync(m.base, m.size, aob); if (r.length) return r[0].address; } catch (e) {}
  // Fallback: anti-tamper (Denuvo) decrypts protected gameplay functions into
  // executable "caves" OUTSIDE any module, and only AFTER the system is first used.
  // Scan every executable region so these are found wherever they land.
  try {
    let rs = Process.enumerateRanges('r-x');
    try { rs = rs.concat(Process.enumerateRanges('rwx')); } catch (e) {}
    for (let i = 0; i < rs.length; i++) {
      try { const r = Memory.scanSync(rs[i].base, rs[i].size, aob); if (r.length) return r[0].address; } catch (e) {}
    }
  } catch (e) {}
  return null;
}
// Like scanAOB but returns EVERY match (module + all executable caves), de-duplicated.
// Anti-tamper makes many cave copies of a protected instruction and the game may run any
// of them, so value-freeze cheats must hook them ALL (validated on Inf Battery: hooking
// only the first copy did nothing; hooking all 20 worked).
function scanAOBAll(module, aob) {
  const out = [], seen = {};
  function add(a) { const k = a.toString(); if (!seen[k]) { seen[k] = 1; out.push(a); } }
  try { const m = Process.getModuleByName(module); Memory.scanSync(m.base, m.size, aob).forEach(r => add(r.address)); } catch (e) {}
  try {
    let rs = Process.enumerateRanges('r-x');
    try { rs = rs.concat(Process.enumerateRanges('rwx')); } catch (e) {}
    for (let i = 0; i < rs.length; i++) { try { Memory.scanSync(rs[i].base, rs[i].size, aob).forEach(r => add(r.address)); } catch (e) {} }
  } catch (e) {}
  return out;
}
function initPatches() {
  PATCHES.forEach(function (p) {
    if (patchState[p.id] && patchState[p.id].found) return;   // already located (rescan-safe)
    const base = scanAOB(p.module, p.scan);
    if (base) {
      const off = (p.patchoff !== undefined) ? p.patchoff : (p.nopoff || 0);
      const len = p.bytes ? p.bytes.length : p.len;
      const addr = base.add(off);
      let orig = null; try { orig = addr.readByteArray(len); } catch (e) {}
      patchState[p.id] = { addr: addr, len: len, bytes: p.bytes || null, orig: orig, on: false, found: true };
    } else if (!patchState[p.id]) { patchState[p.id] = { found: false }; }
  });
}
/* float/byte freezes (survival): capture base on the value's own read, then write
   the pinned value when the cheat is on. Player-specific reads -> safe (from the CT). */
const FLOATS = [
  { id: 'inffilter',   module: 'MetroExodus.exe', scan: 'F3 0F 10 81 90 03 00 00',       reg: 'rcx', off: 0x390,  val: 5400.0, type: 'f' }, // gas filter
  { id: 'infmasktime', module: 'MetroExodus.exe', scan: 'F3 0F 10 87 90 0A 00 00 48 85', reg: 'rdi', off: 0xA90,  val: 600.0,  type: 'f' }, // mask filter time
  { id: 'infair',      module: 'MetroExodus.exe', scan: 'F3 0F 10 8B 70 1A 00 00 0F 28', reg: 'rbx', off: 0x1A70, val: 0.665,  type: 'f' }, // air pressure (pneumatic weapons)
  { id: 'infbattery',  module: 'MetroExodus.exe', scan: 'F3 0F 10 9B 98 0A 00 00',       reg: 'rbx', off: 0xA98,  val: 0.8,    type: 'f' }, // flashlight/charge
];
// NOTE: Infinite Stamina removed - its instruction (80 79 40 00 74 16) is shared by
// ~184 objects (blind write = crash), and it's only an is-exhausted CHECK, not the
// drain, so it can't keep the bar full. Super Speed (works while walking) covers the need.
let floatState = {};
function initFloats() {
  FLOATS.forEach(function (fl) {
    let st = floatState[fl.id];
    if (!st) st = floatState[fl.id] = { off: fl.off, reg: fl.reg, val: fl.val, type: fl.type, inf: false, found: false, hooked: {} };
    scanAOBAll(fl.module, fl.scan).forEach(function (addr) {   // hook EVERY cave copy
      const k = addr.toString();
      if (st.hooked[k]) return;                                // already hooked this copy (rescan-safe)
      try {
        Interceptor.attach(addr, { onEnter() {
          if (!st.inf) return;
          const base = this.context[fl.reg]; if (!base) return;
          try { if (st.type === 'f') base.add(st.off).writeFloat(st.val); else base.add(st.off).writeU8(st.val & 0xFF); } catch (e) {}
        } });
        st.hooked[k] = 1;
      } catch (e) {}
    });
    st.found = Object.keys(st.hooked).length > 0;
  });
}
function initCounters() {
  COUNTERS.forEach(function (c) {
    let st = counterState[c.id];
    if (!st) st = counterState[c.id] = { off: c.off, reg: c.reg, val: c.val, inf: false, ptr: null, found: false, hooked: {} };
    scanAOBAll(c.module, c.scan).forEach(function (addr) {   // hook EVERY cave copy
      const k = addr.toString();
      if (st.hooked[k]) return;
      try {
        Interceptor.attach(addr, {
          onEnter() { st.ptr = this.context[c.reg]; },
          onLeave() { if (st.inf && st.ptr) { try { st.ptr.add(st.off).writeU16(st.val & 0xFFFF); } catch (e) {} } }
        });
        st.hooked[k] = 1;
      } catch (e) {}
    });
    st.found = Object.keys(st.hooked).length > 0;
  });
}

function nopPatch(p, on) {
  try {
    if (on) {
      let data;
      if (p.bytes) { data = p.bytes.slice(); }
      else { data = []; for (let i = 0; i < p.len; i++) data.push(0x90); }
      Memory.patchCode(p.addr, p.len, c => c.writeByteArray(data));
    } else if (p.orig) {
      Memory.patchCode(p.addr, p.len, c => c.writeByteArray(Array.from(new Uint8Array(p.orig))));
    }
    p.on = !!on; return true;
  } catch (e) { return false; }
}

function init() {
  const mod = Process.getModuleByName(COORD_MOD);
  const addr = mod.base.add(COORD_OFF);
  try { const b = new Uint8Array(addr.readByteArray(1)); if (b[0] === 0xE9) Memory.patchCode(addr, 5, c => c.writeByteArray([0xF3, 0x0F, 0x10, 0x40, 0x10])); } catch (e) {}
  Interceptor.attach(addr, { onEnter() { onCoord(this.context.rax); } });
  setInterval(function () { if (freezeXYZ && Date.now() < freezeUntil) { const p = playerPtr(); if (p) { try { writeXYZ(p, freezeXYZ.x, freezeXYZ.y, freezeXYZ.z); } catch (e) {} } } }, 8);
  // super speed: add extra displacement in the direction you're already moving
  setInterval(function () {
    if (!speedOn) { speedLast = null; return; }
    if (freezeXYZ && Date.now() < freezeUntil) { speedLast = null; return; }  // don't fight teleport
    const p = playerPtr(); if (!p) return;
    try {
      const x = p.add(0x10).readFloat(), y = p.add(0x14).readFloat(), z = p.add(0x18).readFloat();
      if (speedLast) {
        const dx = x - speedLast[0], dz = z - speedLast[2], d = Math.sqrt(dx * dx + dz * dz);
        if (d > 0.0001 && d < 3) {   // normal movement (skip teleports/level loads)
          const nx = x + dx * (speedMult - 1), nz = z + dz * (speedMult - 1);
          try { Memory.protect(p.add(0x10), 16, 'rw-'); } catch (e) {}
          p.add(0x10).writeFloat(nx); p.add(0x18).writeFloat(nz);
          speedLast = [nx, y, nz];
        } else { speedLast = [x, y, z]; }
      } else { speedLast = [x, y, z]; }
    } catch (e) {}
  }, 16);
  // super jump: track vertical motion (grounded gate) + vy impulse launch + momentum carry
  setInterval(function () {
    const p = playerPtr(); if (!p) return;
    try {
      const y = p.add(0x14).readFloat(); const now = Date.now();
      const frozen = (freezeXYZ && now < freezeUntil);          // don't fight teleport
      if (jLastY !== null && Math.abs(y - jLastY) > 0.018) jLastVMove = now;   // natural jump/fall
      if (jLaunchFrames > 0) {
        if (frozen) { jLaunchFrames = 0; jGliding = false; }
        else { p.add(0x44).writeFloat(jImpulse); jLastVMove = now; jLaunchFrames--; }        // vy launch
      }
      if (jGliding) {
        if (now - jLastVMove >= 140) { jGliding = false; }                                   // landed
        else if (!frozen) { p.add(0x40).writeFloat(jGlVX); p.add(0x48).writeFloat(jGlVZ); }  // hold horizontal momentum
      }
      jLastY = y;
    } catch (e) {}
  }, 16);
  // fly mode: hold vertical velocity to hover/rise/sink (gravity cancelled while on)
  setInterval(function () {
    if (!flyOn) return;
    if (freezeXYZ && Date.now() < freezeUntil) return;   // don't fight teleport
    const p = playerPtr(); if (!p) return;
    try { p.add(0x44).writeFloat(flyVy); } catch (e) {}
  }, 16);
  initPatches();
  initCounters();
  initAmmo();
  initFloats();
  initFOV();
  initDamage();
  initMask();
  initTOD();
  // time-of-day freeze: hold the day/night clock at the captured value
  setInterval(function () { if (TOD.freeze && TOD.set) { try { TOD.base.add(0xD32B).writeS32(TOD.hold); } catch (e) {} } }, 50);
  // NOTE: no periodic auto-rescan - a full-exec scan is ~600-800ms per not-found AOB
  // (~3s of frozen game every cycle for the 4 gameplay ones). Instead the user hits the
  // "Re-scan" button (rescan rpc) after using a system to arm the cheats that just
  // decrypted. One intentional pause beats constant hitching.
  send({ type: 'log', text: 'attached; full-exec scan done - use Re-scan button to arm cheats decrypted later' });
}

function rescan() {
  try {
    initPatches(); initCounters(); initAmmo(); initFloats();
    initFOV(); initDamage(); initMask(); initTOD();
  } catch (e) {}
}

/* Time of Day: instruction 'mov rax,[rax+D328]' - rax is the TOD manager; the current
   time is a 4-byte value at rax+0xD32B. Advancing it cycles the sky (confirmed live).
   Freeze holds it; nudge steps day<->night. */
let TOD = { base: null, set: false, freeze: false, hold: 0, found: false };
function initTOD() {
  if (TOD.found) return;   // already located (rescan-safe)
  const a = scanAOB('MetroExodus.exe', '48 8B 80 28 D3 00 00 48 F7 F1 49');
  if (a) { Interceptor.attach(a, { onEnter() { TOD.base = this.context.rax; TOD.set = true; } }); TOD.found = true; }
}

/* Gas mask: [rbx+0x388] is the mask CONDITION (0=broken, 1=pristine). Writing 1.0 on the
   mask's own instruction repairs cracks AND keeps it pristine (the CT's method). Only
   fires while the mask is active (equipped/in a hazard). */
let MASK = { on: false, found: false };
function initMask() {
  if (MASK.found) return;   // already located (rescan-safe)
  const a = scanAOB('MetroExodus.exe', 'F3 0F 5C 83 88 03 00 00 F3');
  if (a) { Interceptor.attach(a, { onEnter() { if (MASK.on) { try { this.context.rbx.add(0x388).writeFloat(1.0); } catch (e) {} } } }); MASK.found = true; }
}

/* Damage control (player-safe God Mode + One-Hit-Kill). The shared damage instruction
   'subss xmm2,[rdx+14]' applies damage to any entity; rcx == captured player pointer
   means it's the PLAYER taking damage, otherwise an enemy. God zeroes player damage
   (enemies stay killable, unlike the old blanket NOP); OHK multiplies enemy damage.
   Player pointer is captured from 'movss xmm0,[rdi+388]' where the entity is in rcx. */
let DMG = { pp: null, ppSet: false, god: false, ohk: false, ohkMult: 100.0, found: false, ppHooked: false, dmgHooked: false };
function initDamage() {
  // PlayerPointer capture is anti-tamper protected (appears later than the damage instr).
  if (!DMG.ppHooked) {
    const pp = scanAOB('MetroExodus.exe', 'F3 0F 10 87 88 03 00 00 45');
    if (pp) { Interceptor.attach(pp, { onEnter() { DMG.pp = this.context.rcx; DMG.ppSet = true; } }); DMG.ppHooked = true; }
  }
  if (!DMG.dmgHooked) {
    const d = scanAOB('MetroExodus.exe', 'F3 0F 5C 52 14');
    if (d) {
      Interceptor.attach(d, { onEnter() {
        if (!DMG.god && !DMG.ohk) return;
        try {
          const rcx = this.context.rcx, a = this.context.rdx.add(0x14);
          if (DMG.ppSet && rcx.equals(DMG.pp)) { if (DMG.god) a.writeFloat(0.0); }   // player: no damage
          else if (DMG.ppSet && DMG.ohk) { a.writeFloat(a.readFloat() * DMG.ohkMult); }   // enemy: multiplied (only once PP known, so we never amplify player)
        } catch (e) {}
      } });
      DMG.dmgHooked = true; DMG.found = true;
    }
  }
}

/* FOV: the mulss reads a constant (r_base_fov, default 80). Find it build-robustly
   by the movss+mulss anchor and follow the rip-relative disp to the constant. */
let FOV = { found: false, addr: null, base: 80.0 };
function initFOV() {
  if (FOV.found) return;   // already located (rescan-safe)
  const anchor = scanAOB('MetroExodus.exe', 'F3 0F 10 65 50 F3 0F 59 25');  // movss xmm4,[rbp+50]; mulss xmm4,[rip+..]
  if (!anchor) return;
  try {
    const mulss = anchor.add(5);                 // F3 0F 59 25 <disp32>
    const disp = mulss.add(4).readS32();
    FOV.addr = mulss.add(8).add(disp);           // rip target
    FOV.base = FOV.addr.readFloat();
    FOV.found = (FOV.base > 10 && FOV.base < 200);
  } catch (e) { FOV.found = false; }
}
rpc.exports = {
  getpos: function () { const p = playerPtr(); if (!p) return null; try { return readXYZ(p); } catch (e) { return null; } },
  setpos: function (x, y, z) { const p = playerPtr(); if (!p) return 'no_target'; try { writeXYZ(p, x, y, z); } catch (e) { return 'err:' + e; } freezeXYZ = { x: x, y: y, z: z }; freezeUntil = Date.now() + (holdOn ? 3600000 : 2500); return 'ok'; },
  hold: function (v) { holdOn = !!v; if (holdOn) { if (!freezeXYZ) { const p = playerPtr(); if (p) { try { freezeXYZ = readXYZ(p); } catch (e) {} } } freezeUntil = Date.now() + 3600000; } else { freezeUntil = 0; } return holdOn; },
  speedset: function (on) { speedOn = !!on; speedLast = null; return true; },
  speedmult: function (v) { const m = parseFloat(v); if (m >= 1 && m <= 20) speedMult = m; return speedMult; },
  jumpkick: function () { if (Date.now() - jLastVMove < 140) return false; const p = playerPtr(); if (!p) return false;
    try { jGlVX = p.add(0x40).readFloat(); jGlVZ = p.add(0x48).readFloat(); } catch (e) { return false; }
    jLaunchFrames = 3; jGliding = true; jLastVMove = Date.now(); return true; },
  jumppower: function (v) { const m = parseFloat(v); if (m >= 1 && m <= 10) jImpulse = (8.0 / 3.0) * m; return jImpulse; },
  flyset: function (on) { flyOn = !!on; flyVy = 0.0; return true; },
  flyvy: function (v) { flyVy = parseFloat(v) || 0.0; return true; },
  rescan: function () { rescan(); return true; },
  patchlist: function () { const o = {}; for (const k in patchState) o[k] = patchState[k].found; return o; },
  patchset: function (id, on) { const p = patchState[id]; if (!p || !p.found) return false; return nopPatch(p, on); },
  counterlist: function () { const o = {}; for (const k in counterState) o[k] = counterState[k].found; return o; },
  counterinf: function (id, on) { const c = counterState[id]; if (!c) return false; c.inf = !!on; return c.found; },
  counterset: function (id, n) { const c = counterState[id]; if (!c || !c.found) return 'not_found'; c.val = n & 0xFFFF; if (!c.ptr) return 'no_ptr'; try { c.ptr.add(c.off).writeU16(c.val); return 'ok'; } catch (e) { return 'err:' + e; } },
  counterval: function (id, n) { const c = counterState[id]; if (c) c.val = n & 0xFFFF; return true; },
  ammofound: function () { return AMMO.found; },
  ammoready: function () { return AMMO.found && AMMO.ptr !== null; },
  ammoinf: function (on) { AMMO.inf = !!on; return AMMO.found; },
  ammoamount: function (n) { AMMO.val = n & 0xFFFF; return true; },
  ammocur: function () { if (!AMMO.ptr) return null; try { return AMMO.ptr.add(0x70).readU16(); } catch (e) { return null; } },
  ammoset: function (n) { if (!AMMO.found) return 'not_found'; AMMO.val = n & 0xFFFF; if (!AMMO.ptr) return 'no_ptr'; try { AMMO.ptr.add(0x70).writeU16(AMMO.val); return 'ok'; } catch (e) { return 'err:' + e; } },
  floatlist: function () { const o = {}; for (const k in floatState) o[k] = floatState[k].found; return o; },
  floatinf: function (id, on) { const f = floatState[id]; if (!f) return false; f.inf = !!on; return f.found; },
  fovfound: function () { return FOV.found; },
  fovbase: function () { return FOV.base; },
  fovget: function () { if (!FOV.addr) return null; try { return FOV.addr.readFloat(); } catch (e) { return null; } },
  fovset: function (v) { if (!FOV.addr) return false; try { Memory.protect(FOV.addr, 4, 'rw-'); FOV.addr.writeFloat(v); return true; } catch (e) { return false; } },
  dmgfound: function () { return DMG.found; },
  dmggod: function (on) { DMG.god = !!on; return DMG.found; },
  dmgohk: function (on) { DMG.ohk = !!on; return DMG.found; },
  dmgmult: function (v) { const m = parseFloat(v); if (m >= 2 && m <= 100000) DMG.ohkMult = m; return DMG.ohkMult; },
  todfound: function () { return TOD.found; },
  todget: function () { if (!TOD.set) return null; try { return TOD.base.add(0xD32B).readS32(); } catch (e) { return null; } },
  todfreeze: function (on) { TOD.freeze = !!on; if (on && TOD.set) { try { TOD.hold = TOD.base.add(0xD32B).readS32(); } catch (e) {} } return TOD.found; },
  todadd: function (delta) { const d = parseInt(delta) || 0; if (!TOD.set) return false; try { const a = TOD.base.add(0xD32B); const v = a.readS32() + d; a.writeS32(v); if (TOD.freeze) TOD.hold = v; return true; } catch (e) { return false; } },
  maskfound: function () { return MASK.found; },
  maskset: function (on) { MASK.on = !!on; return MASK.found; },
};
init();
"""

# ---------------------------------------------------------------------------
# Palette (from the design handoff)
# ---------------------------------------------------------------------------
CANVAS = "#100e0a"
CARD = "#17140f"
BORDER = "#39321f"
BORDER_DIM = "#2a2517"
INPUT_BG = "#0b0a06"
INK = "#e9e3d1"
TEXT = "#c7c1ac"
MUTED = "#8d8770"
DIM = "#5c5842"
TEAL = "#4ad9c4"
TEAL_DK = "#2f8f80"
RUST = "#d97a3d"
DANGER = "#b8503c"
DANGER_LT = "#c17563"
SUCCESS = "#8fae5c"

FONT_HEAD = "'Bahnschrift SemiBold','Bahnschrift','Bebas Neue','Segoe UI Semibold','Segoe UI'"
FONT_LABEL = "'Segoe UI','Oswald',sans-serif"
FONT_MONO = "'Consolas','Share Tech Mono','Cascadia Mono','Courier New',monospace"


# ---------------------------------------------------------------------------
# Radiation-trefoil icon (replaces the old star / teal diamond)
# ---------------------------------------------------------------------------
def rad_pixmap(size: int, color: str) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    cx = cy = size / 2.0
    R = size * 0.46
    rect = QRectF(cx - R, cy - R, 2 * R, 2 * R)
    for base in (30, 150, 270):        # three 60-deg blades, gap points up
        p.drawPie(rect, int((base - 30) * 16), int(60 * 16))
    r = size * 0.17
    p.drawEllipse(QPointF(cx, cy), r, r)
    p.end()
    return pm


def rad_icon(size: int = 64, color: str = TEAL) -> QIcon:
    return QIcon(rad_pixmap(size, color))


# ---------------------------------------------------------------------------
# Small custom widgets
# ---------------------------------------------------------------------------
class RadBadge(QLabel):
    def __init__(self, px=17, color=TEAL, parent=None):
        super().__init__(parent)
        self.setFixedSize(px + 4, px + 4)
        self.setPixmap(rad_pixmap(px, color))
        self.setAlignment(Qt.AlignCenter)


class ToggleSwitch(QAbstractButton):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setFixedSize(34, 18)
        self.setCursor(Qt.PointingHandCursor)

    def sizeHint(self):
        return QSize(34, 18)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        on = self.isChecked()
        enabled = self.isEnabled()
        if on and enabled:
            track = QColor(TEAL); track.setAlpha(80); border = QColor(TEAL)
        else:
            track = QColor(INPUT_BG); border = QColor(BORDER)
        p.setBrush(track)
        p.setPen(QPen(border, 1))
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        d = r.height() - 4
        x = (r.right() - d - 2) if on else (r.left() + 2)
        knob = QColor(TEAL if (on and enabled) else "#4a4636")
        p.setBrush(knob)
        p.setPen(Qt.NoPen)
        p.drawEllipse(QRectF(x, r.top() + 2, d, d))
        p.end()


class Dot(QLabel):
    def __init__(self, color=TEAL, px=7, parent=None):
        super().__init__(parent)
        self.setFixedSize(px + 2, px + 2)
        self._color = color
        self._px = px

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(self._color))
        c = self.rect().center()
        p.drawEllipse(QPointF(c.x() + 0.5, c.y() + 0.5), self._px / 2, self._px / 2)
        p.end()


class Diamond(QLabel):
    def __init__(self, color=TEAL, px=7, parent=None):
        super().__init__(parent)
        self.setFixedSize(px + 4, px + 4)
        self._color = color
        self._px = px

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(self._color))
        c = self.rect().center()
        s = self._px / 2
        poly = QPolygonF([QPointF(c.x(), c.y() - s), QPointF(c.x() + s, c.y()),
                          QPointF(c.x(), c.y() + s), QPointF(c.x() - s, c.y())])
        p.drawPolygon(poly)
        p.end()


class Hazard(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(5)

    def paintEvent(self, _):
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QColor(CANVAS))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(RUST))
        p.setOpacity(0.5)
        x = -h
        while x < w + h:
            poly = QPolygonF([QPointF(x, h), QPointF(x + 8, h),
                              QPointF(x + 8 + h, 0), QPointF(x + h, 0)])
            p.drawPolygon(poly)
            x += 16
        p.end()


class Telem(QFrame):
    def __init__(self, caption, accent=TEAL_DK, parent=None):
        super().__init__(parent)
        self.setObjectName("telem")
        self.setStyleSheet(
            "#telem{background:%s;border:1px solid %s;border-top:2px solid %s;border-radius:2px;}"
            % (INPUT_BG, BORDER, accent))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 6, 14, 6)
        lay.setSpacing(1)
        cap = QLabel(caption)
        cap.setStyleSheet("color:%s;font-size:8px;letter-spacing:1px;font-family:%s;" % (DIM, FONT_HEAD))
        self.val = QLabel("--")
        self.val.setStyleSheet("color:%s;font-size:16px;font-family:%s;" % (INK, FONT_MONO))
        cap.setAlignment(Qt.AlignHCenter)
        self.val.setAlignment(Qt.AlignHCenter)
        lay.addWidget(cap)
        lay.addWidget(self.val)

    def set_value(self, txt, color=INK):
        self.val.setText(txt)
        self.val.setStyleSheet("color:%s;font-size:16px;font-family:%s;" % (color, FONT_MONO))


class CheatRow(QWidget):
    toggled = Signal(str, bool)

    def __init__(self, cid, label, parent=None):
        super().__init__(parent)
        self.cid = cid
        self.found = None
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 6, 0, 6)
        lay.setSpacing(8)
        self.dot = Dot(TEAL, 7)
        self.name = QLabel(label)
        self.name.setStyleSheet("color:%s;font-size:12px;font-family:%s;" % (INK, FONT_LABEL))
        self.badge = QLabel("SCAN")
        self.badge.setAlignment(Qt.AlignCenter)
        self._set_badge("scan")
        self.sw = ToggleSwitch()
        self.sw.setEnabled(False)
        self.sw.toggled.connect(lambda on: self.toggled.emit(self.cid, on))
        lay.addWidget(self.dot)
        lay.addWidget(self.name)
        lay.addStretch(1)
        lay.addWidget(self.badge)
        lay.addWidget(self.sw)

    def _set_badge(self, kind):
        if kind == "ready":
            txt, fg, bg = "READY", SUCCESS, "rgba(143,174,92,0.12)"
        elif kind == "n/f":
            txt, fg, bg = "N/F", DANGER_LT, "rgba(184,80,60,0.12)"
        else:
            txt, fg, bg = "SCAN", MUTED, "rgba(141,135,112,0.10)"
        self.badge.setText(txt)
        self.badge.setStyleSheet(
            "color:%s;background:%s;font-size:8px;font-weight:600;letter-spacing:1px;"
            "padding:2px 6px;border-radius:3px;font-family:%s;" % (fg, bg, FONT_HEAD))

    def set_found(self, ok):
        self.found = bool(ok)
        self._set_badge("ready" if ok else "n/f")
        self.sw.setEnabled(bool(ok))
        self.dot._color = TEAL if ok else DIM
        self.name.setStyleSheet("color:%s;font-size:12px;font-family:%s;" % (INK if ok else DIM, FONT_LABEL))
        self.dot.update()

    def set_checked_silent(self, on):
        self.sw.blockSignals(True)
        self.sw.setChecked(on)
        self.sw.blockSignals(False)

    def set_selected(self, on):
        if on:
            self.setStyleSheet("background: rgba(74,217,196,0.14); border-left: 2px solid %s;" % TEAL)
        else:
            self.setStyleSheet("")


class HotChip(QPushButton):
    rebind = Signal(str)
    clear = Signal(str)

    def __init__(self, aid, label, key, parent=None):
        super().__init__(parent)
        self.aid = aid
        self.label = label
        self.setCursor(Qt.PointingHandCursor)
        self.setFlat(True)
        self.set_key(key)
        self.clicked.connect(lambda: self.rebind.emit(self.aid))

    def set_key(self, key):
        shown = key.upper() if key else "--"
        self.setText("%s   %s" % (self.label, shown))
        bound = bool(key)
        self.setStyleSheet(
            "QPushButton{background:%s;border:1px solid %s;border-radius:2px;color:%s;"
            "font-size:10.5px;text-align:left;padding:5px 10px;font-family:%s;}"
            "QPushButton:hover{border:1px solid %s;}"
            % (INPUT_BG, BORDER if bound else BORDER_DIM, TEXT if bound else MUTED, FONT_LABEL, TEAL_DK))

    def contextMenuEvent(self, e):
        m = QMenu(self)
        m.addAction("Clear key").triggered.connect(lambda: self.clear.emit(self.aid))
        m.exec(e.globalPos())


# ---------------------------------------------------------------------------
# Frida worker thread
# ---------------------------------------------------------------------------
class FridaWorker(QThread):
    status = Signal(str, str)
    position = Signal(dict)
    attached = Signal()

    def __init__(self, win):
        super().__init__()
        self.win = win
        self._stop = False

    def _sleep(self, secs):
        end = time.time() + secs
        while time.time() < end and not self._stop:
            time.sleep(0.05)

    def run(self):
        while not self._stop and not self.win.attached:
            try:
                session = frida.attach(PROC)
                script = session.create_script(AGENT_JS)
                script.on("message", self.win._on_msg)
                script.load()
                with self.win.ex_lock:
                    self.win.session = session
                    self.win.script = script
                    self.win.exports = script.exports_sync
                self.win.attached = True
                self.status.emit("Attached to %s." % PROC, SUCCESS)
                self.attached.emit()
            except frida.ProcessNotFoundError:
                self.status.emit("Waiting for Metro Exodus to start...", RUST)
                self._sleep(2)
            except Exception as e:
                self.status.emit("Attach error: %s (retrying)" % e, DANGER)
                self._sleep(2)
        while not self._stop and self.win.attached:
            p = self.win.call("getpos")
            if p:
                self.position.emit(p)
            self._sleep(0.08)

    def stop(self):
        self._stop = True


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------
COMBOS = {"__godmode": ["infhealth", "infmask"]}
NOCLIP_IDS = ["noclip1", "noclip2"]
STEALTH_IDS = ["stealth1", "stealth2"]
COUNTER_IDS = ["medkits", "throwables"]


class Trainer(QMainWindow):
    flash = Signal(str, str)
    do_tp = Signal(float, float, float)
    toggle_row = Signal(str)
    sig_marked = Signal()
    sig_overlay_toggle = Signal()
    sig_nav = Signal(str)

    def __init__(self, selftest=False, overlay=False):
        super().__init__()
        self.selftest = selftest
        self.overlay = overlay
        self.session = self.script = self.exports = None
        self.attached = False
        self.ex_lock = threading.Lock()
        self.live = None
        self.marked = None
        self.undo = None
        self.pending = {"x": 0.0, "y": 0.0, "z": 0.0}
        self.safe_teleport = True
        self._jump_hook = None   # keyboard on_press_key handle for Super Jump
        self._fly_timer = None   # QTimer polling Space/Ctrl to feed fly vertical velocity
        self._wp_has_mark = False
        self.rows = {}          # cid -> CheatRow
        self.row_kind = {}      # cid -> kind
        self.chips = {}
        self._nav_items = []    # overlay keyboard-nav order: list of ("row"|"btn", widget)
        self._nav_idx = 0
        self._nav_handles = []
        self.waypoints = self._load_wp()
        self.hotkeys = self._load_hotkeys()
        self._drag = None

        self.setWindowTitle("Metro Exodus Trainer")
        self.setWindowIcon(rad_icon(64, TEAL))
        self.setWindowFlag(Qt.FramelessWindowHint, True)
        if overlay:
            # in-game overlay: always-on-top, no taskbar entry, translucent, compact
            self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
            self.setWindowFlag(Qt.Tool, True)
            self.setWindowOpacity(0.94)
            self.setMinimumSize(300, 300)
            self.resize(330, 720)
            self._build_overlay()
        else:
            self.setMinimumSize(1040, 560)   # panels scroll, so it fits smaller screens too
            self.resize(1180, 940)
            self._build()
        self.setStyleSheet(self._qss())
        self.flash.connect(self.set_status)
        self.do_tp.connect(self._do_tp)
        self.toggle_row.connect(self._flip_row)
        self.sig_marked.connect(self._on_marked)
        self.sig_overlay_toggle.connect(self._toggle_overlay_visible)
        self.sig_nav.connect(self._on_nav)

        self.worker = FridaWorker(self)
        self.worker.status.connect(self.set_status)
        self.worker.position.connect(self._on_position)
        self.worker.attached.connect(lambda: QTimer.singleShot(400, self._refresh_cheats))
        if not selftest:
            self.worker.start()
            self._register_hotkeys()

    # ---------------- persistence ----------------
    def _load_wp(self):
        try:
            return json.loads(WAYPOINTS.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save_wp(self):
        try:
            WAYPOINTS.write_text(json.dumps(self.waypoints, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _load_hotkeys(self):
        d = {"mark": "f1", "goto": "f2", "back": "f3", "up": "f4", "noclip": "f5", "godmode": "f6", "overlay": "insert"}
        try:
            data = json.loads(HOTKEYS_FILE.read_text(encoding="utf-8"))
            for k, v in data.items():
                if isinstance(v, str) and k in d:
                    d[k] = v
        except Exception:
            pass
        return d

    def _save_hotkeys(self):
        try:
            HOTKEYS_FILE.write_text(json.dumps(self.hotkeys, indent=2), encoding="utf-8")
        except Exception:
            pass

    # ---------------- exports helper (thread-safe) ----------------
    def call(self, fn, *args):
        with self.ex_lock:
            ex = self.exports
        if not ex:
            return None
        try:
            with self.ex_lock:
                return getattr(ex, fn)(*args)
        except Exception:
            return None

    # ---------------- UI construction ----------------
    def _build(self):
        root = QWidget()
        root.setObjectName("card")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._title_bar())
        outer.addWidget(self._header())
        outer.addWidget(Hazard())
        outer.addWidget(self._body(), 1)
        outer.addWidget(self._footer())

    # ---------------- compact in-game overlay ----------------
    def _build_overlay(self):
        root = QWidget()
        root.setObjectName("card")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # draggable title bar with hide/close
        bar = QFrame(); bar.setObjectName("titlebar"); bar.setFixedHeight(30)
        bar.installEventFilter(self); self._titlebar = bar
        tl = QHBoxLayout(bar); tl.setContentsMargins(10, 0, 6, 0); tl.setSpacing(7)
        tl.addWidget(RadBadge(14, TEAL))
        cap = QLabel("TRAINER")
        cap.setStyleSheet("color:%s;font-size:11px;letter-spacing:1.5px;font-family:%s;" % (TEAL, FONT_HEAD))
        tl.addWidget(cap); tl.addStretch(1)
        for txt, name, slot in (("–", "winbtn", self.hide), ("✕", "winclose", self.close)):
            b = QPushButton(txt); b.setObjectName(name); b.setFixedSize(28, 22)
            b.setCursor(Qt.PointingHandCursor); b.clicked.connect(slot); tl.addWidget(b)
        outer.addWidget(bar)
        outer.addWidget(Hazard())

        scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._ov_scroll = scroll
        body = QWidget(); body.setObjectName("body")
        lay = QVBoxLayout(body); lay.setContentsMargins(12, 8, 12, 8); lay.setSpacing(6)

        self.ov_pos = QLabel("X -   Y -   Z -")
        self.ov_pos.setStyleSheet("color:%s;font-size:11px;font-family:%s;" % (INK, FONT_MONO))
        lay.addWidget(self.ov_pos)
        self.status_lbl = QLabel("attaching...")
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setStyleSheet("color:%s;font-size:9.5px;font-family:%s;" % (RUST, FONT_MONO))
        lay.addWidget(self.status_lbl)
        lay.addWidget(self._hline())

        nav_btns = []   # buttons that keyboard-nav can reach, in order

        lay.addWidget(self._subhead("QUICK"))
        qa = QGridLayout(); qa.setSpacing(4)
        for i, (lbl, cb) in enumerate((("Mark", self._hk_mark), ("Go", self._hk_goto),
                                       ("Back", self._hk_undo), ("Unstuck", self._hk_up))):
            b = QPushButton(lbl); b.setObjectName("secSm"); b.clicked.connect(cb)
            qa.addWidget(b, i // 2, i % 2); nav_btns.append(b)
        qw = QWidget(); qw.setLayout(qa); lay.addWidget(qw)

        lay.addWidget(self._subhead("MOVE"))
        pad = QGridLayout(); pad.setSpacing(4)
        def dbtn(txt, ax, d):
            b = QPushButton(txt); b.setObjectName("secSm")
            b.clicked.connect(lambda _=False, a=ax, dd=d: self._nudge(a, dd)); return b
        self.go_btn = QPushButton("MOVE"); self.go_btn.setObjectName("primarySm"); self.go_btn.clicked.connect(self._apply_move)
        bup = dbtn("Up", "y", +1); bfwd = dbtn("Fwd", "z", +1); bdown = dbtn("Down", "y", -1)
        bleft = dbtn("Left", "x", -1); bright = dbtn("Right", "x", +1); bback = dbtn("Back", "z", -1)
        pad.addWidget(bup, 0, 0); pad.addWidget(bfwd, 0, 1); pad.addWidget(bdown, 0, 2)
        pad.addWidget(bleft, 1, 0); pad.addWidget(self.go_btn, 1, 1); pad.addWidget(bright, 1, 2)
        pad.addWidget(bback, 2, 1)
        nav_btns += [bfwd, bback, bleft, bright, bup, bdown, self.go_btn]
        pw = QWidget(); pw.setLayout(pad); lay.addWidget(pw)
        sr = QHBoxLayout(); sr.setSpacing(5)
        sl = QLabel("step"); sl.setStyleSheet("color:%s;font-size:9.5px;font-family:%s;" % (DIM, FONT_LABEL)); sr.addWidget(sl)
        self.amt_edit = QLineEdit("8"); self.amt_edit.setObjectName("mono"); self.amt_edit.setFixedSize(44, 22); sr.addWidget(self.amt_edit)
        sr.addStretch(1)
        self.pending_lbl = QLabel("0"); self.pending_lbl.setStyleSheet("color:%s;font-size:10px;font-family:%s;" % (TEXT, FONT_MONO)); sr.addWidget(self.pending_lbl)
        srw = QWidget(); srw.setLayout(sr); lay.addWidget(srw)
        lay.addWidget(self._hline())

        lay.addWidget(self._subhead("DISPLAY"))
        dr = QHBoxLayout(); dr.setSpacing(4)
        for lbl, mode in (("Bordless", "borderless"), ("Window", "windowed"), ("Restore", "restore")):
            b = QPushButton(lbl); b.setObjectName("secSm")
            b.clicked.connect(lambda _=False, mm=mode: self._display(mm))
            dr.addWidget(b); nav_btns.append(b)
        drw = QWidget(); drw.setLayout(dr); lay.addWidget(drw)
        lay.addWidget(self._hline())

        lay.addWidget(self._subhead("CHEATS"))
        ov_rows = [("__safetp", "Safe Teleport", "safetp"), ("__superspeed", "Super Speed x3", "superspeed"),
                   ("__superjump", "Super Jump (Space)", "superjump"),
                   ("__fly", "Fly (Space/Ctrl)", "fly"),
                   ("noclip", "NoClip", "noclip"),
                   ("__godmode", "God Mode", "combo"), ("infhealth", "Infinite Health", "dmggod"),
                   ("__ohk", "One-Hit-Kill", "dmgohk"),
                   ("infmask", "Inf Mask + Repair", "mask"),
                   ("__stealth", "Always Stealth", "stealth"),
                   ("inffilter", "Inf Gas Filter", "float"), ("infmasktime", "Inf Mask Time", "float"),
                   ("infbattery", "Inf Battery", "float"), ("infair", "Inf Air Pressure", "float"),
                   ("ammo", "Infinite Ammo", "infammo"),
                   ("nooverheat", "No Overheat", "patch"), ("nospread", "No Spread", "patch"),
                   ("nosway", "No Sway", "patch"), ("noreload", "No Reload", "patch"),
                   ("medkits", "Inf Medkits", "counter"),
                   ("throwables", "Inf Throwables", "counter"),
                   ("__todfreeze", "Freeze Time of Day", "todfreeze")]
        for cid, label, kind in ov_rows:
            lay.addWidget(self._make_row(cid, label, kind))
        # unified keyboard-nav order: buttons first, then cheat toggles
        self._nav_items = [("btn", b) for b in nav_btns] + \
                          [("row", self.rows[cid]) for cid, _, _ in ov_rows]
        self.rows["__safetp"].set_found(True)
        self.rows["__safetp"].set_checked_silent(True)
        lay.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        foot = QFrame(); foot.setObjectName("footer")
        fl = QVBoxLayout(foot); fl.setContentsMargins(10, 8, 10, 8); fl.setSpacing(5)
        crow = QHBoxLayout(); crow.setSpacing(6)
        self.cmd_edit = QLineEdit(); self.cmd_edit.setObjectName("mono"); self.cmd_edit.setFixedHeight(26)
        self.cmd_edit.setPlaceholderText("up 10 | tp 100 5 -200 | mark")
        self.cmd_edit.returnPressed.connect(self._run_cmd)
        run = QPushButton("RUN"); run.setObjectName("primarySm"); run.setFixedSize(48, 26); run.clicked.connect(self._run_cmd)
        crow.addWidget(self.cmd_edit, 1); crow.addWidget(run)
        crw = QWidget(); crw.setLayout(crow); fl.addWidget(crw)
        hint = QLabel("↑↓ select · → toggle/press · %s hide (no mouse)"
                      % self.hotkeys.get("overlay", "insert").upper())
        hint.setStyleSheet("color:%s;font-size:9px;font-style:italic;font-family:%s;" % (DIM, FONT_LABEL))
        fl.addWidget(hint)
        outer.addWidget(foot)
        QTimer.singleShot(0, self._position_overlay)

    def _position_overlay(self):
        try:
            scr = QApplication.primaryScreen().availableGeometry()
            self.move(scr.right() - self.width() - 24, scr.top() + 40)
        except Exception:
            pass

    def _title_bar(self):
        bar = QFrame()
        bar.setObjectName("titlebar")
        bar.setFixedHeight(36)
        bar.installEventFilter(self)
        self._titlebar = bar
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(14, 0, 10, 0)
        lay.setSpacing(9)
        lay.addWidget(RadBadge(17, TEAL))
        t = QLabel("Metro Exodus Trainer")
        t.setStyleSheet("color:%s;font-size:12px;font-family:%s;letter-spacing:0.4px;" % (MUTED, FONT_LABEL))
        lay.addWidget(t)
        lay.addStretch(1)
        for txt, name, slot in (("–", "winbtn", self.showMinimized),
                                ("□", "winbtn", self._toggle_max),
                                ("✕", "winclose", self.close)):
            b = QPushButton(txt)
            b.setObjectName(name)
            b.setFixedSize(34, 26)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(slot)
            lay.addWidget(b)
        return bar

    def _header(self):
        w = QFrame()
        w.setObjectName("header")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(26, 16, 26, 14)
        lay.setSpacing(18)
        left = QVBoxLayout()
        left.setSpacing(2)
        title = QLabel("METRO EXODUS TRAINER")
        title.setStyleSheet("color:%s;font-family:%s;font-size:32px;letter-spacing:2px;" % (TEAL, FONT_HEAD))
        self.status_lbl = QLabel("attaching to game...")
        self.status_lbl.setStyleSheet("color:%s;font-family:%s;font-size:12px;" % (RUST, FONT_MONO))
        left.addWidget(title)
        left.addWidget(self.status_lbl)
        lw = QWidget(); lw.setLayout(left)
        lay.addWidget(lw)
        lay.addStretch(1)
        self.tel_x = Telem("POS X", TEAL_DK)
        self.tel_y = Telem("POS Y", TEAL_DK)
        self.tel_z = Telem("POS Z", TEAL_DK)
        self.tel_m = Telem("MARKED", "#6b3a30")
        for t in (self.tel_x, self.tel_y, self.tel_z, self.tel_m):
            lay.addWidget(t)
        self.tel_m.set_value("none", DIM)
        return w

    def _panel(self, caption):
        p = QFrame()
        p.setObjectName("panel")
        outer = QVBoxLayout(p)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(0)
        head = QHBoxLayout()
        head.setSpacing(7)
        head.addWidget(Diamond(TEAL, 7))
        cap = QLabel(caption)
        cap.setStyleSheet("color:%s;font-size:12.5px;letter-spacing:1.5px;font-weight:600;font-family:%s;" % (TEAL, FONT_HEAD))
        head.addWidget(cap)
        head.addStretch(1)
        hw = QWidget(); hw.setLayout(head)
        outer.addWidget(hw)
        # scrollable content so nothing is ever clipped when the window is short
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea{background:transparent;} QScrollArea>QWidget>QWidget{background:transparent;}")
        content = QWidget(); content.setStyleSheet("background:transparent;")
        lay = QVBoxLayout(content)
        lay.setContentsMargins(0, 8, 6, 0)
        lay.setSpacing(0)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)
        return p, lay

    def _subhead(self, text):
        l = QLabel(text)
        l.setStyleSheet("color:%s;font-size:10px;letter-spacing:1.5px;font-weight:600;font-family:%s;" % (MUTED, FONT_HEAD))
        return l

    def _italic(self, text):
        l = QLabel(text)
        l.setWordWrap(True)
        l.setStyleSheet("color:%s;font-size:9.5px;font-style:italic;font-family:%s;" % (DIM, FONT_LABEL))
        return l

    def _body(self):
        w = QFrame()
        w.setObjectName("body")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(15)
        lay.addWidget(self._move_panel(), 1)
        lay.addWidget(self._survival_panel(), 1)
        lay.addWidget(self._weapon_panel(), 1)
        return w

    def _make_row(self, cid, label, kind):
        row = CheatRow(cid, label)
        row.toggled.connect(self._on_cheat)
        self.rows[cid] = row
        self.row_kind[cid] = kind
        return row

    # ---- LOCATION & MOVEMENT ----
    def _move_panel(self):
        panel, lay = self._panel("LOCATION & MOVEMENT")
        lay.addSpacing(8)

        # movement toggles
        lay.addWidget(self._make_row("__safetp", "Safe Teleport (keep health on landing)", "safetp"))
        lay.addWidget(self._make_row("noclip", "NoClip (experimental - may axis-lock)", "noclip"))
        lay.addWidget(self._make_row("__superspeed", "Super Speed (works walking - no stamina)", "superspeed"))
        self.rows["__safetp"].set_found(True)
        self.rows["__safetp"].set_checked_silent(True)   # default ON
        self.rows["__superspeed"].set_found(True)
        ssr = QHBoxLayout(); ssr.setSpacing(6)
        ssl = QLabel("speed x"); ssl.setStyleSheet("color:%s;font-size:10px;font-family:%s;" % (MUTED, FONT_LABEL))
        ssr.addWidget(ssl)
        self.speed_edit = QLineEdit("3"); self.speed_edit.setObjectName("mono"); self.speed_edit.setFixedSize(48, 22)
        self.speed_edit.editingFinished.connect(self._speed_mult_changed)
        ssr.addWidget(self.speed_edit); ssr.addStretch(1)
        ssrw = QWidget(); ssrw.setLayout(ssr); lay.addWidget(ssrw)
        lay.addWidget(self._make_row("__superjump", "Super Jump (press Space - pair w/ God Mode)", "superjump"))
        self.rows["__superjump"].set_found(True)
        sjr = QHBoxLayout(); sjr.setSpacing(6)
        sjl = QLabel("jump x"); sjl.setStyleSheet("color:%s;font-size:10px;font-family:%s;" % (MUTED, FONT_LABEL))
        sjr.addWidget(sjl)
        self.jump_edit = QLineEdit("3"); self.jump_edit.setObjectName("mono"); self.jump_edit.setFixedSize(48, 22)
        self.jump_edit.editingFinished.connect(self._jump_mult_changed)
        sjr.addWidget(self.jump_edit); sjr.addStretch(1)
        sjrw = QWidget(); sjrw.setLayout(sjr); lay.addWidget(sjrw)
        lay.addWidget(self._make_row("__fly", "Fly (Space=up, L-Ctrl=down, WASD=move)", "fly"))
        self.rows["__fly"].set_found(True)
        flr = QHBoxLayout(); flr.setSpacing(6)
        fll = QLabel("fly speed"); fll.setStyleSheet("color:%s;font-size:10px;font-family:%s;" % (MUTED, FONT_LABEL))
        flr.addWidget(fll)
        self.fly_edit = QLineEdit("7"); self.fly_edit.setObjectName("mono"); self.fly_edit.setFixedSize(48, 22)
        flr.addWidget(self.fly_edit); flr.addStretch(1)
        flrw = QWidget(); flrw.setLayout(flr); lay.addWidget(flrw)
        lay.addWidget(self._rowline())
        lay.addSpacing(8)

        # directional builder
        lay.addWidget(self._subhead("DIRECTIONAL MOVE  —  stack, then GO"))
        lay.addSpacing(8)
        pad = QGridLayout(); pad.setSpacing(5)
        def dbtn(txt, ax, d):
            b = QPushButton(txt); b.setObjectName("secSm")
            b.clicked.connect(lambda _=False, a=ax, dd=d: self._nudge(a, dd))
            return b
        self.go_btn = QPushButton("MOVE"); self.go_btn.setObjectName("primarySm")
        self.go_btn.clicked.connect(self._apply_move)
        pad.addWidget(dbtn("Forward", "z", +1), 0, 1)
        pad.addWidget(dbtn("Left", "x", -1), 1, 0)
        pad.addWidget(self.go_btn, 1, 1)
        pad.addWidget(dbtn("Right", "x", +1), 1, 2)
        pad.addWidget(dbtn("Back", "z", -1), 2, 1)
        gw = QWidget(); gw.setLayout(pad)
        lay.addWidget(gw)
        lay.addSpacing(5)
        ud = QHBoxLayout(); ud.setSpacing(5)
        ub = dbtn("Up", "y", +1); db = dbtn("Down", "y", -1)
        rb = QPushButton("Reset"); rb.setObjectName("secSm"); rb.clicked.connect(self._reset_move)
        ud.addWidget(ub); ud.addWidget(db); ud.addWidget(rb)
        udw = QWidget(); udw.setLayout(ud)
        lay.addWidget(udw)
        lay.addSpacing(6)
        sr = QHBoxLayout(); sr.setSpacing(6)
        sr.addWidget(self._italic("step (m)"))
        self.amt_edit = QLineEdit("8"); self.amt_edit.setObjectName("mono"); self.amt_edit.setFixedSize(48, 22)
        sr.addWidget(self.amt_edit); sr.addStretch(1)
        self.pending_lbl = QLabel("pending: 0")
        self.pending_lbl.setStyleSheet("color:%s;font-size:10.5px;font-family:%s;" % (TEXT, FONT_MONO))
        sr.addWidget(self.pending_lbl)
        srw = QWidget(); srw.setLayout(sr)
        lay.addWidget(srw)
        lay.addSpacing(10)
        lay.addWidget(self._hline())
        lay.addSpacing(8)

        # mark + waypoints in ONE place. Your marked spot shows as a pinned
        # "* marked" row at the top of the list, so there's a single Teleport
        # button (not two competing sets). Quick mark/return stays on hotkeys.
        lay.addWidget(self._subhead("MARK & WAYPOINTS"))
        lay.addWidget(self._italic("quick: F1 mark - F2 go to marked - F3 undo (also in console)"))
        lay.addSpacing(6)
        self.wp_list = QListWidget(); self.wp_list.setObjectName("wplist")
        self.wp_list.setMaximumHeight(140)
        self.wp_list.itemDoubleClicked.connect(lambda *_: self._wp_go())
        lay.addWidget(self.wp_list, 1)
        lay.addSpacing(6)
        wb = QHBoxLayout(); wb.setSpacing(6)
        bsave = QPushButton("Save spot"); bsave.setObjectName("secSm"); bsave.clicked.connect(self._wp_save)
        btp = QPushButton("Teleport"); btp.setObjectName("goodSm"); btp.clicked.connect(self._wp_go)
        bdel = QPushButton("Delete"); bdel.setObjectName("badSm"); bdel.clicked.connect(self._wp_del)
        for b in (bsave, btp, bdel):
            wb.addWidget(b)
        wbw = QWidget(); wbw.setLayout(wb)
        lay.addWidget(wbw)
        self._refresh_wp()
        return panel

    # ---- SURVIVAL ----
    def _survival_panel(self):
        panel, lay = self._panel("SURVIVAL SYSTEMS")
        lay.addWidget(self._italic("god mode = health + mask locked (safe code patch)"))
        lay.addSpacing(8)
        lay.addWidget(self._make_row("__godmode", "God Mode (you only - enemies still die)", "combo"))
        lay.addWidget(self._rowline())
        lay.addWidget(self._make_row("infhealth", "Infinite Health", "dmggod"))
        lay.addWidget(self._rowline())
        lay.addWidget(self._make_row("__ohk", "One-Hit-Kill (enemies)", "dmgohk"))
        ohr = QHBoxLayout(); ohr.setSpacing(6)
        ohl = QLabel("dmg x"); ohl.setStyleSheet("color:%s;font-size:10px;font-family:%s;" % (MUTED, FONT_LABEL))
        ohr.addWidget(ohl)
        self.ohk_edit = QLineEdit("100"); self.ohk_edit.setObjectName("mono"); self.ohk_edit.setFixedSize(52, 22)
        ohr.addWidget(self.ohk_edit); ohr.addStretch(1)
        ohrw = QWidget(); ohrw.setLayout(ohr); lay.addWidget(ohrw)
        lay.addWidget(self._rowline())
        lay.addWidget(self._make_row("infmask", "Infinite Mask + Repair (equip to fix)", "mask"))
        lay.addSpacing(12)
        lay.addWidget(self._subhead("GAS MASK / POWER  —  keep topped up"))
        lay.addSpacing(4)
        lay.addWidget(self._make_row("inffilter", "Infinite Gas Filter", "float"))
        lay.addWidget(self._rowline())
        lay.addWidget(self._make_row("infmasktime", "Infinite Mask Filter Time", "float"))
        lay.addWidget(self._rowline())
        lay.addWidget(self._make_row("infbattery", "Infinite Battery / Charge", "float"))
        lay.addWidget(self._rowline())
        lay.addWidget(self._make_row("infair", "Infinite Air Pressure", "float"))
        lay.addSpacing(12)
        lay.addWidget(self._subhead("SUPPLIES  —  keep topped up"))
        lay.addSpacing(4)
        lay.addWidget(self._make_row("medkits", "Infinite Medkits", "counter"))
        lay.addWidget(self._rowline())
        lay.addWidget(self._make_row("throwables", "Infinite Throwables", "counter"))
        lay.addStretch(1)
        lay.addWidget(self._italic("Test ONE at a time. Turning a toggle OFF restores the game. "
                                   "A greyed toggle = the pattern didn't match your build."))
        return panel

    # ---- WEAPONS ----
    def _weapon_panel(self):
        panel, lay = self._panel("WEAPON SYSTEMS")
        lay.addWidget(self._italic("infinite ammo is type-checked & safe (real ammo only)"))
        lay.addSpacing(8)
        lay.addWidget(self._make_row("ammo", "Infinite Ammo", "infammo"))
        # ammo amount + Set now + live current readout
        ar = QHBoxLayout(); ar.setSpacing(6)
        amtl = QLabel("amount"); amtl.setStyleSheet("color:%s;font-size:10px;font-family:%s;" % (MUTED, FONT_LABEL))
        ar.addWidget(amtl)
        self.ammo_amt_edit = QLineEdit("999"); self.ammo_amt_edit.setObjectName("mono"); self.ammo_amt_edit.setFixedSize(56, 24)
        self.ammo_amt_edit.editingFinished.connect(self._ammo_amount_changed)
        ar.addWidget(self.ammo_amt_edit)
        setb = QPushButton("Set now"); setb.setObjectName("secSm"); setb.clicked.connect(self._ammo_set_now)
        ar.addWidget(setb); ar.addStretch(1)
        self.ammo_cur_lbl = QLabel("current: --")
        self.ammo_cur_lbl.setStyleSheet("color:%s;font-size:11px;font-family:%s;" % (TEXT, FONT_MONO))
        ar.addWidget(self.ammo_cur_lbl)
        arw = QWidget(); arw.setLayout(ar)
        lay.addWidget(arw)
        lay.addWidget(self._rowline())
        lay.addWidget(self._make_row("noreload", "No Reload  (magazine guns)", "patch"))
        lay.addWidget(self._rowline())
        lay.addWidget(self._make_row("nooverheat", "No Overheat", "patch"))
        lay.addWidget(self._rowline())
        lay.addWidget(self._make_row("norecoil", "No Recoil", "patch"))
        lay.addWidget(self._rowline())
        lay.addWidget(self._make_row("nospread", "No Spread", "patch"))
        lay.addWidget(self._rowline())
        lay.addWidget(self._make_row("nosway", "No Sway", "patch"))
        lay.addSpacing(12)
        lay.addWidget(self._subhead("WORLD"))
        lay.addSpacing(4)
        lay.addWidget(self._make_row("__stealth", "Always Stealth (AI can't detect)", "stealth"))
        lay.addSpacing(6)
        fr = QHBoxLayout(); fr.setSpacing(6)
        fl = QLabel("FOV"); fl.setStyleSheet("color:%s;font-size:11px;font-family:%s;" % (INK, FONT_LABEL))
        fr.addWidget(fl)
        self.fov_edit = QLineEdit("80"); self.fov_edit.setObjectName("mono"); self.fov_edit.setFixedSize(52, 24)
        fr.addWidget(self.fov_edit)
        fset = QPushButton("Set FOV"); fset.setObjectName("secSm"); fset.clicked.connect(self._fov_set)
        fr.addWidget(fset)
        freset = QPushButton("80"); freset.setObjectName("secSm"); freset.clicked.connect(lambda: self._fov_set(80))
        fr.addWidget(freset); fr.addStretch(1)
        frw = QWidget(); frw.setLayout(fr); lay.addWidget(frw)
        lay.addSpacing(8)
        dl = QLabel("DISPLAY MODE  (Metro has no borderless - this adds it)")
        dl.setStyleSheet("color:%s;font-size:9.5px;font-style:italic;font-family:%s;" % (DIM, FONT_LABEL))
        lay.addWidget(dl)
        dr = QHBoxLayout(); dr.setSpacing(6)
        for lbl, mode in (("Borderless", "borderless"), ("Windowed", "windowed"), ("Restore", "restore")):
            b = QPushButton(lbl); b.setObjectName("secSm"); b.clicked.connect(lambda _=False, mm=mode: self._display(mm))
            dr.addWidget(b)
        drw = QWidget(); drw.setLayout(dr); lay.addWidget(drw)
        lay.addSpacing(10)
        rsl = QLabel("RE-SCAN  (some cheats' code is encrypted until you use that system)")
        rsl.setStyleSheet("color:%s;font-size:9.5px;font-style:italic;font-family:%s;" % (DIM, FONT_LABEL))
        lay.addWidget(rsl)
        rsb = QPushButton("Re-scan cheats (arm after using a system)"); rsb.setObjectName("secSm")
        rsb.clicked.connect(self._deep_rescan)
        lay.addWidget(rsb)
        lay.addSpacing(10)
        tl = QLabel("TIME OF DAY  (nudge to day/night, then freeze)")
        tl.setStyleSheet("color:%s;font-size:9.5px;font-style:italic;font-family:%s;" % (DIM, FONT_LABEL))
        lay.addWidget(tl)
        lay.addWidget(self._make_row("__todfreeze", "Freeze Time of Day", "todfreeze"))
        tr = QHBoxLayout(); tr.setSpacing(6)
        for lbl, delta in (("<< Night", -8000), ("- Time", -1500), ("+ Time", 1500), ("Day >>", 8000)):
            b = QPushButton(lbl); b.setObjectName("secSm")
            b.clicked.connect(lambda _=False, d=delta: self._tod_nudge(d))
            tr.addWidget(b)
        trw = QWidget(); trw.setLayout(tr); lay.addWidget(trw)
        lay.addStretch(1)
        lay.addWidget(self._italic("Fire/reload once so Ammo locks on. No Reload works on magazine "
                                   "weapons — the crossbow re-cocks by design. Greyed = pattern "
                                   "didn't match your build (tell Claude to retarget it live)."))
        return panel

    # ---- footer ----
    def _footer(self):
        w = QFrame()
        w.setObjectName("footer")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(22, 14, 22, 16)
        lay.setSpacing(20)
        left = QVBoxLayout(); left.setSpacing(6)
        htop = QHBoxLayout()
        hcap = QLabel("HOTKEYS")
        hcap.setStyleSheet("color:%s;font-size:11.5px;letter-spacing:1.5px;font-weight:600;font-family:%s;" % (TEAL, FONT_HEAD))
        htop.addWidget(hcap); htop.addStretch(1)
        hint = QLabel("click a chip to rebind · right-click to clear")
        hint.setStyleSheet("color:%s;font-size:9.5px;font-style:italic;font-family:%s;" % (DIM, FONT_LABEL))
        htop.addWidget(hint)
        htw = QWidget(); htw.setLayout(htop)
        left.addWidget(htw)
        self.hk_active = QLabel("")
        self.hk_active.setStyleSheet("color:%s;font-size:9.5px;font-family:%s;" % (SUCCESS, FONT_MONO))
        left.addWidget(self.hk_active)
        self.chip_grid = QGridLayout(); self.chip_grid.setSpacing(6)
        cgw = QWidget(); cgw.setLayout(self.chip_grid)
        left.addWidget(cgw)
        left.addStretch(1)
        lw = QWidget(); lw.setLayout(left)
        lay.addWidget(lw, 3)

        div = QFrame(); div.setFixedWidth(1); div.setStyleSheet("background:%s;" % BORDER_DIM)
        lay.addWidget(div)

        right = QVBoxLayout(); right.setSpacing(9)
        right.addStretch(1)
        ccap = QLabel("COMMAND CONSOLE")
        ccap.setStyleSheet("color:%s;font-size:11.5px;letter-spacing:1.5px;font-weight:600;font-family:%s;" % (TEAL, FONT_HEAD))
        right.addWidget(ccap)
        crow = QHBoxLayout(); crow.setSpacing(8)
        self.cmd_edit = QLineEdit(); self.cmd_edit.setObjectName("mono"); self.cmd_edit.setFixedHeight(30)
        self.cmd_edit.setPlaceholderText("fwd 15 | up 5 | left 3 | go | tp 100 5 -200 | mark | back | noclip | godmode")
        self.cmd_edit.returnPressed.connect(self._run_cmd)
        run = QPushButton("RUN"); run.setObjectName("primary"); run.setFixedSize(64, 30)
        run.clicked.connect(self._run_cmd)
        crow.addWidget(self.cmd_edit, 1); crow.addWidget(run)
        crw = QWidget(); crw.setLayout(crow)
        right.addWidget(crw)
        rw = QWidget(); rw.setLayout(right)
        lay.addWidget(rw, 2)
        self._refresh_chips()
        return w

    def _hline(self):
        ln = QFrame(); ln.setFixedHeight(1); ln.setStyleSheet("background:%s;" % BORDER_DIM)
        return ln

    def _rowline(self):
        ln = QFrame(); ln.setFixedHeight(1); ln.setStyleSheet("background:#241f14;")
        return ln

    # ---------------- QSS ----------------
    def _qss(self):
        return """
        QWidget { color: %(ink)s; font-family: %(label)s; }
        #card { background: %(card)s; border: 1px solid #000; }
        #titlebar { background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #211d15, stop:1 #1c1912);
                    border-bottom: 1px solid %(border)s; }
        #header { background: %(card)s; }
        #body { background: %(canvas)s; }
        #footer { background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #1c1912, stop:1 #191510);
                  border-top: 2px solid %(border)s; }
        #panel { background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #201c14, stop:1 #1b1810);
                 border: 1px solid %(border)s; border-radius: 3px; }
        QLabel { background: transparent; }
        QPushButton#winbtn, QPushButton#winclose {
            background: transparent; border: none; color: %(dim)s; font-size: 13px; border-radius: 2px;
        }
        QPushButton#winbtn:hover { background: %(border_dim)s; color: %(ink)s; }
        QPushButton#winclose:hover { background: #7a2f26; color: #ffffff; }
        QLineEdit {
            background: %(input)s; border: 1px solid %(border)s; border-radius: 2px;
            color: %(ink)s; padding: 3px 8px; font-family: %(mono)s; selection-background-color: %(teal_dk)s;
        }
        QLineEdit:focus { border: 1px solid %(teal_dk)s; }
        QPushButton#primary, QPushButton#primarySm {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #5eeadb, stop:1 #3fc2b3);
            color: #0d2420; border: none; border-bottom: 2px solid #226158; border-radius: 2px;
            font-weight: 700; letter-spacing: 1px; font-family: %(head)s;
        }
        QPushButton#primary { font-size: 13px; }
        QPushButton#primarySm { font-size: 12px; padding: 8px 12px; }
        QPushButton#primary:hover, QPushButton#primarySm:hover {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #71f2e5, stop:1 #46cebd);
        }
        QPushButton#secSm {
            background: #1c1810; color: %(text)s; border: 1px solid %(border)s;
            border-bottom: 2px solid #0d0b07; border-radius: 2px; font-size: 11px; padding: 7px 10px;
        }
        QPushButton#secSm:hover { border: 1px solid %(teal_dk)s; color: %(ink)s; }
        QPushButton#secSm[navfocus="true"], QPushButton#primarySm[navfocus="true"] { border: 2px solid #5eeadb; color: %(ink)s; }
        QPushButton#goodSm {
            background: rgba(143,174,92,0.10); color: %(success)s; border: 1px solid #3f6b3a;
            border-radius: 2px; font-size: 11px; padding: 7px 10px;
        }
        QPushButton#goodSm:hover { background: rgba(143,174,92,0.20); }
        QPushButton#badSm {
            background: rgba(184,80,60,0.10); color: %(danger_lt)s; border: 1px solid #6b3a30;
            border-radius: 2px; font-size: 11px; padding: 7px 10px;
        }
        QPushButton#badSm:hover { background: rgba(184,80,60,0.20); }
        QListWidget#wplist {
            background: %(input)s; border: 1px solid %(border)s; border-radius: 2px;
            color: %(text)s; font-family: %(mono)s; font-size: 11px; padding: 4px;
        }
        QListWidget#wplist::item { padding: 3px 4px; }
        QListWidget#wplist::item:selected { background: %(teal_dk)s; color: #06110f; }
        QScrollBar:vertical { background: %(input)s; width: 9px; margin: 0; }
        QScrollBar::handle:vertical { background: %(border)s; border-radius: 4px; min-height: 20px; }
        QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
        QMenu { background: #201c14; color: %(ink)s; border: 1px solid %(border)s; }
        QMenu::item:selected { background: %(teal_dk)s; color: #06110f; }
        """ % {
            "ink": INK, "text": TEXT, "muted": MUTED, "dim": DIM, "canvas": CANVAS,
            "card": CARD, "border": BORDER, "border_dim": BORDER_DIM, "input": INPUT_BG,
            "teal_dk": TEAL_DK, "success": SUCCESS, "danger_lt": DANGER_LT,
            "head": FONT_HEAD, "label": FONT_LABEL, "mono": FONT_MONO,
        }

    # ---------------- window chrome ----------------
    def _toggle_max(self):
        self.showNormal() if self.isMaximized() else self.showMaximized()

    def eventFilter(self, obj, ev):
        if obj is getattr(self, "_titlebar", None):
            t = ev.type()
            if t == QEvent.MouseButtonPress and ev.button() == Qt.LeftButton:
                self._drag = ev.globalPosition().toPoint() - self.frameGeometry().topLeft()
                return True
            if t == QEvent.MouseMove and self._drag is not None and (ev.buttons() & Qt.LeftButton):
                if not self.isMaximized():
                    self.move(ev.globalPosition().toPoint() - self._drag)
                return True
            if t == QEvent.MouseButtonRelease:
                self._drag = None
            if t == QEvent.MouseButtonDblClick:
                self._toggle_max(); return True
        return super().eventFilter(obj, ev)

    # ---------------- status / signals ----------------
    def set_status(self, text, color=RUST):
        if isinstance(text, str) and text.startswith("__rebind__"):
            try:
                _, _, aid, key = text.split("__", 3)
            except ValueError:
                return
            self._apply_rebind(aid, key)
            return
        self.status_lbl.setText(text)
        self.status_lbl.setStyleSheet("color:%s;font-family:%s;font-size:12px;" % (color or RUST, FONT_MONO))

    def _on_msg(self, message, data):
        if message.get("type") == "send":
            payload = message.get("payload") or {}
            if isinstance(payload, dict) and payload.get("type") == "log":
                self.flash.emit("hook: " + str(payload.get("text")), MUTED)

    def _on_position(self, p):
        self.live = p
        if hasattr(self, "ov_pos"):
            self.ov_pos.setText("X %.1f   Y %.1f   Z %.1f" % (p["x"], p["y"], p["z"]))
        if hasattr(self, "tel_x"):
            self.tel_x.set_value("%.3f" % p["x"])
            self.tel_y.set_value("%.3f" % p["y"])
            self.tel_z.set_value("%.3f" % p["z"])
        cur = self.call("ammocur")
        if hasattr(self, "ammo_cur_lbl"):
            self.ammo_cur_lbl.setText("current: %d" % cur if cur is not None else "current: --")

    def _ammo_amt(self):
        try:
            return max(0, min(int(float(self.ammo_amt_edit.text())), 9999))
        except (ValueError, AttributeError):
            return 999

    def _speed_mult(self):
        try:
            return max(1.0, min(float(self.speed_edit.text()), 20.0))
        except (ValueError, AttributeError):
            return 3.0

    def _speed_mult_changed(self):
        if self.exports and self.rows.get("__superspeed") and self.rows["__superspeed"].sw.isChecked():
            self.call("speedmult", self._speed_mult())

    def _jump_mult(self):
        try:
            return max(1.0, min(float(self.jump_edit.text()), 10.0))
        except (ValueError, AttributeError):
            return 3.0

    def _jump_mult_changed(self):
        if self.exports and self.rows.get("__superjump") and self.rows["__superjump"].sw.isChecked():
            self.call("jumppower", self._jump_mult())

    def _fly_speed(self):
        try:
            return max(2.0, min(float(self.fly_edit.text()), 20.0))
        except (ValueError, AttributeError):
            return 7.0

    def _ohk_mult(self):
        try:
            return max(2.0, min(float(self.ohk_edit.text()), 100000.0))
        except (ValueError, AttributeError):
            return 100.0

    def _deep_rescan(self):
        # Full-exec scan for cheats whose anti-tamper code has decrypted since attach.
        # ~1-3s pause (heavy scan) - deliberately manual so it never hitches unprompted.
        if not self.exports:
            self.set_status("Not attached yet.", DANGER); return
        self.set_status("Re-scanning memory for newly-decrypted cheats (brief pause)...", TEAL)
        QApplication.processEvents()
        self.call("rescan")
        self._refresh_cheats()
        self.set_status("Re-scan done - systems you've used since attach are now armed", SUCCESS)

    def _tod_nudge(self, delta):
        if not self.exports:
            self.set_status("Not attached yet.", DANGER); return
        if self.call("todadd", delta):
            self.set_status("Time of Day %+d" % delta, TEAL)
        else:
            self.set_status("Time of Day: not found in this build", DANGER)

    def _fly_poll(self):
        """Feed vertical velocity from Space (up) / Left-Ctrl (down); else hover."""
        if not HAVE_KB:
            return
        spd = self._fly_speed()
        try:
            up = keyboard.is_pressed("space")
            dn = keyboard.is_pressed("left ctrl") or keyboard.is_pressed("ctrl")
        except Exception:
            up = dn = False
        self.call("flyvy", spd if up else (-spd if dn else 0.0))

    def _set_fly(self, on):
        if on:
            self.call("flyset", True)
            if self._fly_timer is None:
                self._fly_timer = QTimer(self)
                self._fly_timer.setInterval(20)
                self._fly_timer.timeout.connect(self._fly_poll)
            self._fly_timer.start()
        else:
            if self._fly_timer is not None:
                self._fly_timer.stop()
            self.call("flyset", False)

    def _hook_jump_key(self, on):
        """Register/tear down the raw jump-key (Space) listener that fires jumpkick.
        on_press_key catches Space even while W/forward is held (add_hotkey won't)."""
        if not HAVE_KB:
            return
        if self._jump_hook is not None:
            try:
                keyboard.unhook_key(self._jump_hook)
            except Exception:
                pass
            self._jump_hook = None
        if on:
            try:
                self._jump_hook = keyboard.on_press_key(
                    "space", lambda e: self.call("jumpkick"))
            except Exception:
                self._jump_hook = None

    def _ammo_amount_changed(self):
        self.call("ammoamount", self._ammo_amt())

    def _ammo_set_now(self):
        if not self.exports:
            return
        r = self.call("ammoset", self._ammo_amt())
        msg = {"ok": "set to %d" % self._ammo_amt(), "no_ptr": "fire/reload once first",
               "not_found": "ammo pattern not found"}.get(r, str(r))
        col = SUCCESS if r == "ok" else RUST
        self.set_status("ammo: " + msg, col)

    def _fov_set(self, v=None):
        if not self.exports:
            self.set_status("Not attached yet.", DANGER); return
        if not self.call("fovfound"):
            self.set_status("FOV: pattern not found in this build", DANGER); return
        if v is None:
            try:
                v = float(self.fov_edit.text())
            except (ValueError, AttributeError):
                v = 80.0
        v = max(50.0, min(float(v), 140.0))
        if hasattr(self, "fov_edit"):
            self.fov_edit.setText("%g" % v)
        ok = self.call("fovset", v)
        self.set_status("FOV set to %g" % v if ok else "FOV set failed", SUCCESS if ok else DANGER)

    # ---------------- display-mode switch (Win32, no Frida) ----------------
    def _display(self, mode):
        if not HAVE_DISPLAY:
            self.set_status("display switch unavailable", DANGER); return
        fn = {"borderless": metro_display.set_borderless,
              "windowed": metro_display.set_windowed,
              "restore": metro_display.restore}.get(mode)
        try:
            r = fn() if fn else "?"
        except Exception as e:
            r = "err:%s" % e
        msg = {"ok": "display -> %s" % mode, "no_window": "game window not found (is Metro running?)",
               "no_original": "nothing to restore"}.get(r, str(r))
        self.set_status(msg, SUCCESS if r == "ok" else RUST)

    def _refresh_cheats(self):
        patches = self.call("patchlist") or {}
        counters = self.call("counterlist") or {}
        floats = self.call("floatlist") or {}
        for cid, row in self.rows.items():
            kind = self.row_kind.get(cid)
            if kind == "patch":
                row.set_found(patches.get(cid, False))
            elif kind == "counter":
                row.set_found(counters.get(cid, False))
            elif kind == "float":
                row.set_found(floats.get(cid, False))
            elif kind == "dmggod" or kind == "dmgohk":
                row.set_found(bool(self.call("dmgfound")))
            elif kind == "mask":
                row.set_found(bool(self.call("maskfound")))
            elif kind == "todfreeze":
                row.set_found(bool(self.call("todfound")))
            elif kind == "combo":
                members = COMBOS[cid]
                found = any(patches.get(m, False) for m in members if m not in ("infhealth", "infmask"))
                if "infhealth" in members:
                    found = found or bool(self.call("dmgfound"))
                if "infmask" in members:
                    found = found or bool(self.call("maskfound"))
                row.set_found(found)
            elif kind == "noclip":
                row.set_found(any(patches.get(m, False) for m in NOCLIP_IDS))
            elif kind == "stealth":
                row.set_found(any(patches.get(m, False) for m in STEALTH_IDS))
            elif kind == "infammo":
                row.set_found(bool(self.call("ammofound")))
            elif kind in ("safetp", "superspeed", "superjump", "fly"):
                row.set_found(True)

    # ---------------- cheat dispatch ----------------
    def _on_cheat(self, cid, on):
        kind = self.row_kind.get(cid)
        if kind == "safetp":
            self.safe_teleport = on
            self.set_status("Safe Teleport %s" % ("ON" if on else "OFF"), SUCCESS if on else MUTED)
            return
        if kind == "superspeed":
            if not self.exports:
                self.rows[cid].set_checked_silent(False)
                self.set_status("Not attached yet.", DANGER); return
            self.call("speedmult", self._speed_mult())
            self.call("speedset", on)
            self.set_status("Super Speed %s (x%g)" % ("ON" if on else "OFF", self._speed_mult()),
                            SUCCESS if on else MUTED)
            return
        if kind == "superjump":
            if not self.exports:
                self.rows[cid].set_checked_silent(False)
                self.set_status("Not attached yet.", DANGER); return
            self.call("jumppower", self._jump_mult())
            self._hook_jump_key(on)
            self.set_status(
                ("Super Jump ON (x%g) - press Space; pair with God Mode for big drops"
                 % self._jump_mult()) if on else "Super Jump OFF",
                SUCCESS if on else MUTED)
            return
        if kind == "fly":
            if not self.exports:
                self.rows[cid].set_checked_silent(False)
                self.set_status("Not attached yet.", DANGER); return
            self._set_fly(on)
            self.set_status(
                "Fly ON - Space=up, L-Ctrl=down, release=hover, WASD=move" if on else "Fly OFF",
                SUCCESS if on else MUTED)
            return
        if not self.exports:
            self.rows[cid].set_checked_silent(False)
            self.set_status("Not attached yet.", DANGER)
            return
        if kind == "patch":
            ok = self.call("patchset", cid, on)
        elif kind == "dmggod":
            ok = self.call("dmggod", on)
        elif kind == "dmgohk":
            self.call("dmgmult", self._ohk_mult())
            ok = self.call("dmgohk", on)
        elif kind == "todfreeze":
            ok = self.call("todfreeze", on)
        elif kind == "mask":
            ok = self.call("maskset", on)
        elif kind == "counter":
            ok = self.call("counterinf", cid, on)
        elif kind == "float":
            ok = self.call("floatinf", cid, on)
        elif kind == "infammo":
            self.call("ammoamount", self._ammo_amt())
            ok = self.call("ammoinf", on)
        elif kind == "combo":
            ok = False
            for m in COMBOS[cid]:
                if m == "infhealth":
                    r = self.call("dmggod", on)
                elif m == "infmask":
                    r = self.call("maskset", on)
                else:
                    r = self.call("patchset", m, on)
                if r:
                    ok = True
                if m in self.rows:
                    self.rows[m].set_checked_silent(on)
        elif kind in ("noclip", "stealth"):
            ids = NOCLIP_IDS if kind == "noclip" else STEALTH_IDS
            ok = False
            for m in ids:
                if self.call("patchset", m, on):
                    ok = True
        else:
            ok = False
        if on and not ok:
            self.rows[cid].set_checked_silent(False)
            self.set_status("%s: pattern not found in this build" % cid, DANGER)
        else:
            self.set_status("%s %s" % (cid.strip("_"), "ON" if on else "OFF"), SUCCESS if on else MUTED)

    def _flip_row(self, cid):
        row = self.rows.get(cid)
        if row and row.sw.isEnabled():
            row.sw.setChecked(not row.sw.isChecked())

    def _set_noclip(self, on):
        got = False
        for m in NOCLIP_IDS:
            if self.call("patchset", m, on):
                got = True
        return got

    # ---------------- directional move ----------------
    def _amt(self):
        try:
            return float(self.amt_edit.text())
        except (ValueError, AttributeError):
            return 8.0

    def _nudge(self, axis, direction):
        self.pending[axis] += direction * self._amt()
        self._show_pending()

    def _reset_move(self):
        self.pending = {"x": 0.0, "y": 0.0, "z": 0.0}
        self._show_pending()

    def _show_pending(self):
        parts = []
        for lbl, ax in (("F/B", "z"), ("L/R", "x"), ("U/D", "y")):
            v = self.pending[ax]
            if abs(v) > 1e-6:
                parts.append("%s%+.0f" % (lbl, v))
        self.pending_lbl.setText("pending: " + (" ".join(parts) if parts else "0"))

    def _apply_move(self):
        p = self._cur()
        if not p:
            self.flash.emit("no position yet - move in-game first", RUST); return
        self._tp(p["x"] + self.pending["x"], p["y"] + self.pending["y"], p["z"] + self.pending["z"])
        self._reset_move()

    # ---------------- teleport core (always main thread via do_tp) ----------------
    def _cur(self):
        p = self.call("getpos")
        return p or self.live

    def _tp(self, x, y, z):
        self.do_tp.emit(float(x), float(y), float(z))

    def _do_tp(self, x, y, z):
        if not self.exports:
            self.set_status("not attached", DANGER); return
        if self.safe_teleport:
            self._safe_prep()
        r = self.call("setpos", x, y, z)
        self.set_status("teleport %s" % r, SUCCESS if r == "ok" else RUST)

    def _safe_prep(self):
        # Keep you alive on landing (Infinite Health) - that's ALL.
        # We deliberately do NOT auto-enable NoClip here: writing your coords
        # while the collision write is NOP'd makes the physics engine eject you
        # (the "flung across the map / into the sky" bug). NoClip stays manual.
        if self.call("dmggod", True):
            if "infhealth" in self.rows:
                self.rows["infhealth"].set_checked_silent(True)

    def _move(self, dx, dy, dz):
        p = self._cur()
        if p:
            self._tp(p["x"] + dx, p["y"] + dy, p["z"] + dz)
        else:
            self.flash.emit("no position yet - move in-game first", RUST)

    # ---------------- waypoints ----------------
    def _on_marked(self):
        if hasattr(self, "tel_m"):
            self.tel_m.set_value("set", SUCCESS)
        if hasattr(self, "wp_list"):
            self._refresh_wp()
            if self._wp_has_mark:
                self.wp_list.setCurrentRow(0)

    def _refresh_wp(self):
        if not hasattr(self, "wp_list"):
            return
        self.wp_list.clear()
        self._wp_has_mark = self.marked is not None
        if self.marked:
            m = self.marked
            self.wp_list.addItem("★ marked   (%.1f, %.1f, %.1f)" % (m["x"], m["y"], m["z"]))
        for name, p in self.waypoints.items():
            self.wp_list.addItem("%s   (%.1f, %.1f, %.1f)" % (name, p["x"], p["y"], p["z"]))

    def _wp_names(self):
        return list(self.waypoints.keys())

    def _selected_point(self):
        row = self.wp_list.currentRow()
        if row < 0:
            return None
        if self._wp_has_mark:
            if row == 0:
                return dict(self.marked)
            row -= 1
        names = self._wp_names()
        return self.waypoints[names[row]] if 0 <= row < len(names) else None

    def _wp_save(self):
        p = self._cur()
        if not p:
            QMessageBox.information(self, "No position", "Get in-game first."); return
        name, ok = QInputDialog.getText(self, "Waypoint name", "Name this spot:")
        if not ok or not name:
            return
        self.waypoints[name] = {"x": p["x"], "y": p["y"], "z": p["z"]}
        self._save_wp(); self._refresh_wp()

    def _wp_go(self):
        p = self._selected_point()
        if not p:
            self.flash.emit("select a spot in the list first", RUST); return
        cur = self._cur()
        if cur:
            self.undo = {"x": cur["x"], "y": cur["y"], "z": cur["z"]}
        self._tp(p["x"], p["y"], p["z"])

    def _wp_del(self):
        row = self.wp_list.currentRow()
        if row < 0:
            return
        if self._wp_has_mark and row == 0:
            self.marked = None
            self.tel_m.set_value("none", DIM)
            self._refresh_wp(); return
        idx = row - 1 if self._wp_has_mark else row
        names = self._wp_names()
        if 0 <= idx < len(names):
            del self.waypoints[names[idx]]
            self._save_wp(); self._refresh_wp()

    # ---------------- hotkeys ----------------
    def _actions(self):
        return [("mark", "Mark spot", self._hk_mark), ("goto", "Go to marked", self._hk_goto),
                ("back", "Undo teleport", self._hk_undo), ("up", "Unstuck +10", self._hk_up),
                ("noclip", "Toggle NoClip", self._hk_noclip), ("godmode", "Toggle God Mode", self._hk_godmode),
                ("overlay", "Show/Hide window", self._hk_overlay)]

    def _register_hotkeys(self):
        has_lbl = hasattr(self, "hk_active")
        if not HAVE_KB:
            if has_lbl:
                self.hk_active.setText("keyboard module missing - hotkeys off")
                self.hk_active.setStyleSheet("color:%s;font-size:9.5px;font-family:%s;" % (DANGER, FONT_MONO))
            return
        try:
            keyboard.remove_all_hotkeys()
        except Exception:
            pass
        cbmap = {a[0]: a[2] for a in self._actions()}
        active = []
        for aid, key in self.hotkeys.items():
            key = (key or "").strip()
            if key and aid in cbmap:
                try:
                    keyboard.add_hotkey(key, cbmap[aid]); active.append("%s=%s" % (key.upper(), aid))
                except Exception:
                    pass
        if has_lbl:
            self.hk_active.setText("Active: " + (" ".join(active) if active else "none set"))

    def _refresh_chips(self):
        for i in reversed(range(self.chip_grid.count())):
            item = self.chip_grid.itemAt(i)
            if item and item.widget():
                item.widget().deleteLater()
            self.chip_grid.removeItem(item)
        self.chips.clear()
        for idx, (aid, label, _cb) in enumerate(self._actions()):
            chip = HotChip(aid, label, self.hotkeys.get(aid, ""))
            chip.rebind.connect(self._rebind)
            chip.clear.connect(self._clear_key)
            self.chips[aid] = chip
            self.chip_grid.addWidget(chip, idx // 3, idx % 3)

    def _rebind(self, aid):
        if not HAVE_KB:
            return
        self.set_status("Press a key/combo for '%s' (Esc = cancel)..." % aid, TEAL)

        def cap():
            try:
                key = keyboard.read_hotkey(suppress=False)
            except Exception:
                key = ""
            self.flash.emit("__rebind__%s__%s" % (aid, key or ""), "")
        threading.Thread(target=cap, daemon=True).start()

    def _clear_key(self, aid):
        self.hotkeys[aid] = ""
        self._save_hotkeys(); self._register_hotkeys()
        if aid in self.chips:
            self.chips[aid].set_key("")

    def _apply_rebind(self, aid, key):
        if key and key != "esc":
            self.hotkeys[aid] = key
            self._save_hotkeys(); self._register_hotkeys()
            if aid in self.chips:
                self.chips[aid].set_key(key)
        else:
            self._register_hotkeys()

    # ---------------- hotkey / console actions ----------------
    def _hk_mark(self):
        p = self._cur()
        if p:
            self.marked = {"x": p["x"], "y": p["y"], "z": p["z"]}
            self.flash.emit("marked (%.1f, %.1f, %.1f)" % (p["x"], p["y"], p["z"]), SUCCESS)
            self.sig_marked.emit()
        else:
            self.flash.emit("no position yet", RUST)

    def _hk_goto(self):
        if not self.marked:
            self.flash.emit("nothing marked", RUST); return
        cur = self._cur()
        if cur:
            self.undo = {"x": cur["x"], "y": cur["y"], "z": cur["z"]}
        self._tp(self.marked["x"], self.marked["y"], self.marked["z"])

    def _hk_undo(self):
        if not self.undo:
            self.flash.emit("no undo point", RUST); return
        self._tp(self.undo["x"], self.undo["y"], self.undo["z"])

    def _hk_up(self):
        p = self._cur()
        if p:
            self._tp(p["x"], p["y"] + 10.0, p["z"])

    def _hk_noclip(self):
        self.toggle_row.emit("noclip")

    def _hk_godmode(self):
        self.toggle_row.emit("__godmode")

    def _hk_overlay(self):
        self.sig_overlay_toggle.emit()

    def _toggle_overlay_visible(self):
        if self.isVisible():
            self.hide()
        else:
            self.show()
            self.raise_()
            self.activateWindow()

    # ---- keyboard navigation of the overlay (no mouse needed) ----
    def showEvent(self, e):
        super().showEvent(e)
        if self.overlay:
            self._enter_nav()

    def hideEvent(self, e):
        super().hideEvent(e)
        if self.overlay:
            self._exit_nav()

    def _enter_nav(self):
        if self.selftest or not HAVE_KB or not self._nav_items or self._nav_handles:
            return
        # ↑/↓ move selection; → activates (toggle a cheat or press a button)
        for key, direction in (("down", "next"), ("up", "prev"), ("right", "activate")):
            try:
                h = keyboard.add_hotkey(key, lambda d=direction: self.sig_nav.emit(d), suppress=True)
                self._nav_handles.append(h)
            except Exception:
                pass
        self._nav_idx = 0
        self._highlight_nav()

    def _exit_nav(self):
        for h in self._nav_handles:
            try:
                keyboard.remove_hotkey(h)
            except Exception:
                pass
        self._nav_handles = []
        for kind, w in self._nav_items:
            self._set_item_focus(kind, w, False)

    def _set_item_focus(self, kind, w, on):
        if kind == "row":
            w.set_selected(on)
        else:
            w.setProperty("navfocus", "true" if on else "false")
            w.style().unpolish(w); w.style().polish(w)

    def _highlight_nav(self):
        for i, (kind, w) in enumerate(self._nav_items):
            self._set_item_focus(kind, w, i == self._nav_idx)
        if 0 <= self._nav_idx < len(self._nav_items) and hasattr(self, "_ov_scroll"):
            self._ov_scroll.ensureWidgetVisible(self._nav_items[self._nav_idx][1], 0, 40)

    def _on_nav(self, direction):
        if not self._nav_items:
            return
        if direction == "next":
            self._nav_idx = (self._nav_idx + 1) % len(self._nav_items)
            self._highlight_nav()
        elif direction == "prev":
            self._nav_idx = (self._nav_idx - 1) % len(self._nav_items)
            self._highlight_nav()
        elif direction == "activate":
            kind, w = self._nav_items[self._nav_idx]
            if kind == "row":
                if w.sw.isEnabled():
                    w.sw.setChecked(not w.sw.isChecked())
            else:
                w.click()

    def _run_cmd(self):
        s = self.cmd_edit.text().strip().lower()
        self.cmd_edit.clear()
        if not s:
            return
        parts = s.split()
        c = parts[0]
        nums = []
        for t in parts[1:]:
            try:
                nums.append(float(t))
            except ValueError:
                pass
        one = nums[0] if nums else self._amt()
        if c == "mark":
            self._hk_mark()
        elif c in ("go", "goto"):
            self._hk_goto()
        elif c == "back":
            self._hk_undo()
        elif c == "unstuck":
            self._move(0, 12, 0)
        elif c in ("fwd", "forward"):
            self._move(0, 0, one)
        elif c in ("bwd", "back", "backward"):
            self._move(0, 0, -one)
        elif c == "left":
            self._move(-one, 0, 0)
        elif c == "right":
            self._move(one, 0, 0)
        elif c == "up":
            self._move(0, one, 0)
        elif c == "down":
            self._move(0, -one, 0)
        elif c in ("tp", "teleport") and len(nums) >= 3:
            self._tp(nums[0], nums[1], nums[2])
        elif c == "noclip":
            self._flip_row("noclip")
        elif c == "godmode":
            self._flip_row("__godmode")
        else:
            self.set_status("unknown command: " + s, RUST)

    # ---------------- shutdown ----------------
    def closeEvent(self, e):
        try:
            if self._fly_timer is not None:
                self._fly_timer.stop()
        except Exception:
            pass
        try:
            if HAVE_KB:
                keyboard.remove_all_hotkeys()
                if self._jump_hook is not None:
                    keyboard.unhook_key(self._jump_hook)   # on_press_key isn't cleared by remove_all_hotkeys
                    self._jump_hook = None
        except Exception:
            pass
        try:
            self.worker.stop()
            self.worker.wait(800)
        except Exception:
            pass
        try:
            if self.script:
                self.script.unload()
            if self.session:
                self.session.detach()
        except Exception:
            pass
        super().closeEvent(e)


def main():
    selftest = "--selftest" in sys.argv
    overlay = "--overlay" in sys.argv
    app = QApplication(sys.argv)
    app.setFont(QFont("Segoe UI", 9))
    win = Trainer(selftest=selftest, overlay=overlay)
    win.show()
    if selftest:
        QTimer.singleShot(700, app.quit)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
