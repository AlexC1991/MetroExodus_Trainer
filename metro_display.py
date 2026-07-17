#!/usr/bin/env python3
"""
Display-mode switcher for a game window that lacks one (e.g. Metro Exodus).

Pure Win32 (ctypes) window-style manipulation - no Frida, no game cooperation.
Cycles the target window between:
  borderless  - WS_POPUP, covers the whole monitor (fixes alt-tab killing the game)
  windowed    - WS_OVERLAPPEDWINDOW, a movable/resizable window
  restore     - put back whatever style/rect it had originally

Works when the game is in NON-exclusive fullscreen (Metro's r_fullscreen off).
True exclusive-fullscreen would also need a DXGI swapchain nudge (not needed here).

CLI:  python metro_display.py borderless|windowed|restore|info  [ProcessName.exe]
"""
from __future__ import annotations
import ctypes
import ctypes.wintypes as wt

u = ctypes.windll.user32
u.SetWindowLongPtrW.restype = ctypes.c_void_p
u.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]
u.GetWindowLongPtrW.restype = ctypes.c_void_p
u.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]

GWL_STYLE = -16
GWL_EXSTYLE = -20
WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_EX_TOPMOST = 0x00000008
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040
SWP_NOOWNERZORDER = 0x0200
HWND_TOP = 0
SM_CXSCREEN, SM_CYSCREEN = 0, 1

# remember the original window state so "restore" can undo cleanly
_ORIG = {}   # hwnd -> (style, exstyle, (l, t, r, b))


def screen_size():
    return u.GetSystemMetrics(SM_CXSCREEN), u.GetSystemMetrics(SM_CYSCREEN)


def _pid_of(procname):
    import subprocess
    out = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq " + procname, "/FO", "CSV", "/NH"],
        capture_output=True, text=True).stdout
    if procname.lower() not in out.lower():
        return None
    try:
        return int(out.split('","')[1].strip('"'))
    except Exception:
        return None


def find_window(procname="MetroExodus.exe"):
    """Return the HWND of the biggest visible top-level window owned by procname."""
    pid = _pid_of(procname)
    if not pid:
        return None
    best = [0, 0]  # hwnd, area

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def cb(hwnd, _l):
        p = wt.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if p.value == pid and u.IsWindowVisible(hwnd):
            r = wt.RECT()
            u.GetWindowRect(hwnd, ctypes.byref(r))
            area = (r.right - r.left) * (r.bottom - r.top)
            if area > best[1]:
                best[0], best[1] = hwnd, area
        return True

    u.EnumWindows(cb, 0)
    return best[0] or None


def _remember(hwnd):
    if hwnd in _ORIG:
        return
    style = int(u.GetWindowLongPtrW(hwnd, GWL_STYLE))
    ex = int(u.GetWindowLongPtrW(hwnd, GWL_EXSTYLE))
    r = wt.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(r))
    _ORIG[hwnd] = (style, ex, (r.left, r.top, r.right, r.bottom))


def _apply(hwnd, style, x, y, w, h):
    u.SetWindowLongPtrW(hwnd, GWL_STYLE, ctypes.c_void_p(style & 0xFFFFFFFF))
    u.SetWindowPos(hwnd, HWND_TOP, x, y, w, h,
                   SWP_FRAMECHANGED | SWP_SHOWWINDOW | SWP_NOOWNERZORDER)


def set_borderless(procname="MetroExodus.exe"):
    hwnd = find_window(procname)
    if not hwnd:
        return "no_window"
    _remember(hwnd)
    sw, sh = screen_size()
    _apply(hwnd, WS_POPUP | WS_VISIBLE, 0, 0, sw, sh)
    return "ok"


def set_windowed(procname="MetroExodus.exe", w=1600, h=900):
    hwnd = find_window(procname)
    if not hwnd:
        return "no_window"
    _remember(hwnd)
    sw, sh = screen_size()
    x, y = max(0, (sw - w) // 2), max(0, (sh - h) // 2)
    _apply(hwnd, WS_OVERLAPPEDWINDOW | WS_VISIBLE, x, y, w, h)
    return "ok"


def restore(procname="MetroExodus.exe"):
    hwnd = find_window(procname)
    if not hwnd:
        return "no_window"
    o = _ORIG.get(hwnd)
    if not o:
        return "no_original"
    style, ex, (l, t, r, b) = o
    u.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ctypes.c_void_p(ex & 0xFFFFFFFF))
    _apply(hwnd, style, l, t, r - l, b - t)
    return "ok"


def info(procname="MetroExodus.exe"):
    hwnd = find_window(procname)
    if not hwnd:
        return {"window": None, "screen": screen_size()}
    style = int(u.GetWindowLongPtrW(hwnd, GWL_STYLE)) & 0xFFFFFFFF
    r = wt.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(r))
    return {"hwnd": hwnd, "rect": (r.left, r.top, r.right, r.bottom),
            "style": "0x%08x" % style, "popup": bool(style & WS_POPUP),
            "screen": screen_size()}


if __name__ == "__main__":
    import sys
    mode = sys.argv[1] if len(sys.argv) > 1 else "info"
    proc = sys.argv[2] if len(sys.argv) > 2 else "MetroExodus.exe"
    fn = {"borderless": set_borderless, "windowed": set_windowed,
          "restore": restore, "info": info}.get(mode)
    print(mode, "->", fn(proc) if fn else "unknown mode")
