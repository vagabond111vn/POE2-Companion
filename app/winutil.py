"""Small Win32 helpers via ctypes (no keyboard hooks, no input injection)."""
import ctypes, threading, sys, time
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
        self.eval_id = None
        self.eval_combo = None
        self.eval_registered = False
        self.eval_warned = False
        # v1.3.4: game-only hotkeys (evaluate = Ctrl+D, hideout = F5): name -> {id, combo, registered, warned}
        self.game_only = {}

    def run(self):
        if not IS_WIN:
            self.ready.set(); return
        self.tid = kernel32.GetCurrentThreadId()
        for i, (name, combo) in enumerate(self.hotkeys.items(), start=1):
            if not (combo or "").strip():
                continue   # disabled
            try:
                mods, vk = parse_hotkey(combo)
                if name in ("evaluate", "hideout"):
                    # v1.3.2 / v1.3.4: game-only hotkeys (Ctrl+D price check, F5 hideout) are registered ONLY while PoE 2
                    # is the foreground window, so Chrome / VS Code / Explorer keep their own Ctrl+D / F5.
                    # Registration happens in the message loop below.
                    self.game_only[name] = {"id": i, "combo": (mods, vk), "registered": False, "warned": False}
                    if name == "evaluate":
                        self.eval_id, self.eval_combo = i, (mods, vk)
                    continue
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
            elif msg.message == WM_APP + 3:  # register / unregister the game-only hotkeys (Ctrl+D, F5)
                for name, g in self.game_only.items():
                    if msg.wParam and not g["registered"]:
                        mods, vk = g["combo"]
                        if user32.RegisterHotKey(None, g["id"], mods | MOD_NOREPEAT, vk):
                            self.ids[g["id"]] = name
                            g["registered"] = True
                        elif not g["warned"]:
                            g["warned"] = True
                            log.warning("Không đăng ký được hotkey %s (%s) — app khác đang giữ phím này?",
                                        self.hotkeys.get(name), name)
                    elif not msg.wParam and g["registered"]:
                        user32.UnregisterHotKey(None, g["id"])
                        self.ids.pop(g["id"], None)
                        g["registered"] = False
                ev = self.game_only.get("evaluate")
                self.eval_registered = bool(ev and ev["registered"])
            elif msg.message == WM_APP + 2:
                break
        for i in list(self.ids):
            user32.UnregisterHotKey(None, i)

    def set_esc(self, on):
        if IS_WIN and self.tid:
            user32.PostThreadMessageW(self.tid, WM_APP + 1, 1 if on else 0, 0)

    def set_eval(self, on):
        """Register (on=True) or release the game-only hotkeys (Ctrl+D price check, F5 hideout). Called by the focus poll."""
        if IS_WIN and self.tid and self.game_only:
            want = bool(on)
            if any(g["registered"] != want for g in self.game_only.values()):
                user32.PostThreadMessageW(self.tid, WM_APP + 3, 1 if want else 0, 0)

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


# ------------------------------------------------------------------ v1.3.2: send Ctrl+C to the game (price check on Ctrl+D)
VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN, VK_C, VK_D = 0x10, 0x11, 0x12, 0x5B, 0x5C, 0x43, 0x44
KEYEVENTF_KEYUP = 0x0002
INPUT_KEYBOARD = 1
INJECT_TAG = 0x50324343   # marks our own injected events


def _key_down(vk):
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def send_copy():
    """Press Ctrl+C for the user (PoE 2 copies the hovered item). Only keys that are NOT physically held are
    pressed/released by us, so a Ctrl the user is still holding is never released ("stuck Ctrl").
    Returns False if Alt / Win / Shift are held (would turn Ctrl+C into another shortcut)."""
    if not IS_WIN:
        return False
    if _key_down(VK_MENU) or _key_down(VK_LWIN) or _key_down(VK_RWIN) or _key_down(VK_SHIFT):
        return False
    ULONG_PTR = ctypes.c_size_t

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class _U(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]

    def ev(vk, up=False):
        i = INPUT()
        i.type = INPUT_KEYBOARD
        i.ki = KEYBDINPUT(vk, user32.MapVirtualKeyW(vk, 0), KEYEVENTF_KEYUP if up else 0, 0, INJECT_TAG)
        return i

    seq = []
    if _key_down(VK_D):
        seq.append(ev(VK_D, True))          # the hotkey swallowed D's key-down; release it so the game never sees Ctrl+D
    ctrl_held = _key_down(VK_CONTROL)
    if not ctrl_held:
        seq.append(ev(VK_CONTROL))
    seq += [ev(VK_C), ev(VK_C, True)]
    if not ctrl_held:
        seq.append(ev(VK_CONTROL, True))
    arr = (INPUT * len(seq))(*seq)
    sent = user32.SendInput(len(seq), arr, ctypes.sizeof(INPUT))
    if sent != len(seq):
        log.warning("SendInput Ctrl+C: chỉ gửi được %s/%s sự kiện", sent, len(seq))
    return sent == len(seq)


# ------------------------------------------------------------------ v1.3.4: F5 -> /hideout
VK_RETURN, VK_F5 = 0x0D, 0x74
KEYEVENTF_UNICODE = 0x0004


def send_chat_command(cmd="/hideout"):
    """Open PoE 2 chat (Enter), type `cmd` with KEYEVENTF_UNICODE (layout / Unikey / EVKey independent, clipboard
    untouched) and send it (Enter). Returns False (nothing sent) if Ctrl / Alt / Shift / Win is held."""
    if not IS_WIN:
        return False
    ULONG_PTR = ctypes.c_size_t

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class _U(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]

    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]

    def vk_ev(vk, up=False):
        i = INPUT()
        i.type = INPUT_KEYBOARD
        i.ki = KEYBDINPUT(vk, user32.MapVirtualKeyW(vk, 0), KEYEVENTF_KEYUP if up else 0, 0, INJECT_TAG)
        return i

    def uni_ev(ch, up=False):
        i = INPUT()
        i.type = INPUT_KEYBOARD
        flags = KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0)
        i.ki = KEYBDINPUT(0, ord(ch), flags, 0, INJECT_TAG)
        return i

    def send(seq):
        arr = (INPUT * len(seq))(*seq)
        n = user32.SendInput(len(seq), arr, ctypes.sizeof(INPUT))
        if n != len(seq):
            log.warning("SendInput: chỉ gửi được %s/%s sự kiện (err %s)", n, len(seq), ctypes.GetLastError())
        return n == len(seq)

    mods = (VK_CONTROL, VK_MENU, VK_SHIFT, VK_LWIN, VK_RWIN)
    # F5 may still be physically down (the hotkey swallowed its key-down): wait briefly for the release
    t_end = time.monotonic() + 0.4
    while _key_down(VK_F5) and time.monotonic() < t_end:
        time.sleep(0.01)
    # modifiers held would turn Enter / characters into shortcuts: wait briefly, otherwise abort
    t_end = time.monotonic() + 0.4
    while any(_key_down(m) for m in mods) and time.monotonic() < t_end:
        time.sleep(0.01)
    if any(_key_down(m) for m in mods):
        return False
    if not game_focused():
        return False
    ok = send([vk_ev(VK_RETURN), vk_ev(VK_RETURN, True)])
    time.sleep(0.035)
    seq = []
    for ch in cmd:
        seq += [uni_ev(ch), uni_ev(ch, True)]
    ok = send(seq) and ok
    time.sleep(0.025)
    ok = send([vk_ev(VK_RETURN), vk_ev(VK_RETURN, True)]) and ok
    return ok
