"""Small Win32 helpers via ctypes (no keyboard hooks, no input injection)."""
import ctypes, threading, sys
from ctypes import wintypes
from common import log

IS_WIN = sys.platform == "win32"
if IS_WIN:
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

MOD = {"alt": 0x1, "ctrl": 0x2, "control": 0x2, "shift": 0x4, "win": 0x8}
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_APP = 0x8000
VK_NAMES = {"esc": 0x1B, "escape": 0x1B, "space": 0x20, "tab": 0x09, "home": 0x24, "end": 0x23, "insert": 0x2D,
            "delete": 0x2E, "pageup": 0x21, "pagedown": 0x22, "`": 0xC0, "oem3": 0xC0}


def parse_hotkey(s):
    mods, vk = 0, None
    for part in [p.strip().lower() for p in s.replace(" ", "").split("+") if p.strip()]:
        if part in MOD:
            mods |= MOD[part]
        elif part in VK_NAMES:
            vk = VK_NAMES[part]
        elif len(part) == 1 and part.isalnum():
            vk = ord(part.upper())
        elif part.startswith("f") and part[1:].isdigit():
            vk = 0x6F + int(part[1:])
    if vk is None:
        raise ValueError("Hotkey không hợp lệ: %s" % s)
    return mods, vk


class HotkeyThread(threading.Thread):
    """RegisterHotKey-based global hotkeys. Callbacks receive the hotkey name (run on this thread)."""
    def __init__(self, hotkeys, callback):
        super().__init__(daemon=True, name="Hotkeys")
        self.hotkeys = dict(hotkeys)  # name -> "Ctrl+Alt+D"
        self.callback = callback
        self.tid = None
        self.ids = {}
        self.ready = threading.Event()
        self.failed = []

    def run(self):
        if not IS_WIN:
            self.ready.set(); return
        self.tid = kernel32.GetCurrentThreadId()
        for i, (name, combo) in enumerate(self.hotkeys.items(), start=1):
            if not (combo or "").strip():
                continue   # disabled (e.g. "evaluate": Ctrl+C itself is never registered, PoE 2 must always receive it)
            try:
                mods, vk = parse_hotkey(combo)
                if user32.RegisterHotKey(None, i, mods | MOD_NOREPEAT, vk):
                    self.ids[i] = name
                else:
                    self.failed.append(combo)
                    log.warning("Không đăng ký được hotkey %s (%s) — có thể app khác đang dùng", combo, name)
            except ValueError as e:
                self.failed.append(combo); log.warning(str(e))
        log.info("Hotkeys: %s", ", ".join("%s=%s" % (n, self.hotkeys[n]) for n in self.ids.values()))
        self.ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            if msg.message == WM_HOTKEY:
                name = self.ids.get(msg.wParam)
                if name:
                    try:
                        self.callback(name)
                    except Exception as e:
                        log.exception("hotkey cb: %s", e)
            elif msg.message == WM_APP + 1:  # toggle temporary Esc hotkey
                if msg.wParam:
                    if user32.RegisterHotKey(None, 99, MOD_NOREPEAT, 0x1B):
                        self.ids[99] = "esc"
                else:
                    user32.UnregisterHotKey(None, 99)
                    self.ids.pop(99, None)
            elif msg.message == WM_APP + 2:
                break
        for i in list(self.ids):
            user32.UnregisterHotKey(None, i)

    def set_esc(self, on):
        if IS_WIN and self.tid:
            user32.PostThreadMessageW(self.tid, WM_APP + 1, 1 if on else 0, 0)

    def stop(self):
        if IS_WIN and self.tid:
            user32.PostThreadMessageW(self.tid, WM_APP + 2, 0, 0)


def clipboard_seq():
    return user32.GetClipboardSequenceNumber() if IS_WIN else 0


def foreground_title():
    if not IS_WIN:
        return ""
    hwnd = user32.GetForegroundWindow()
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def game_focused():
    t = foreground_title()
    return t.startswith("Path of Exile 2") or t == "Path of Exile"


def make_overlay_window(tk_window):
    """Tool window, no taskbar, never steals focus from the game."""
    if not IS_WIN:
        return
    GWL_EXSTYLE = -20
    WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE, WS_EX_TOPMOST, WS_EX_APPWINDOW = 0x80, 0x08000000, 0x8, 0x40000
    tk_window.update_idletasks()
    hwnd = user32.GetParent(tk_window.winfo_id()) or tk_window.winfo_id()
    style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    style = (style | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST) & ~WS_EX_APPWINDOW
    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
    return hwnd


def set_dpi_aware():
    if not IS_WIN:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


def single_instance(name="PoE2Companion_SingleInstance"):
    if not IS_WIN:
        return True
    global _mutex
    _mutex = kernel32.CreateMutexW(None, False, name)
    return kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS
