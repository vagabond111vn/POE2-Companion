"""Small Win32 helpers via ctypes (no keyboard hooks, no input injection)."""
import ctypes, os, threading, sys, time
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


GAME_ONLY = ("hideout",)     # registered only while PoE 2 is in front; sends a single chat command
HOTKEY_LABEL = {"hideout": "Về Hideout", "guide": "Zone Guide", "refresh": "Cập nhật giá"}


def parse_hotkey(s):
    mods, vk = 0, None
    for part in [p.strip().lower() for p in s.replace(" ", "").split("+") if p.strip()]:
        if part in MOD:
            mods |= MOD[part]
        elif part in VK_NAMES:
            vk = VK_NAMES[part]
        elif len(part) == 1 and part.isalnum():
            vk = ord(part.upper())
        elif part.startswith("f") and part[1:].isdigit() and 1 <= int(part[1:]) <= 24:
            vk = 0x6F + int(part[1:])
        else:
            raise ValueError("Hotkey không hợp lệ: %s (không hiểu '%s')" % (s, part))
    if vk is None:
        raise ValueError("Hotkey không hợp lệ: %s" % s)
    return mods, vk


def check_hotkeys(hotkeys):
    """Raise ValueError (message for the user) for a combo that cannot work or would swallow normal typing."""
    seen = {}
    for name, combo in hotkeys.items():
        if name not in HOTKEY_LABEL or not str(combo or "").strip():
            continue
        key = mods, vk = parse_hotkey(str(combo))
        if not (mods & ~MOD["shift"]) and not 0x70 <= vk <= 0x87:
            raise ValueError("%s: '%s' cần thêm Ctrl/Alt hoặc dùng phím F1-F24, nếu không sẽ chiếm phím gõ chữ" % (HOTKEY_LABEL[name], combo))
        if key in seen:
            raise ValueError("%s và %s đang dùng chung phím %s" % (HOTKEY_LABEL[seen[key]], HOTKEY_LABEL[name], combo))
        seen[key] = name


class HotkeyThread(threading.Thread):
    """RegisterHotKey-based global hotkeys. Callbacks receive the hotkey name (run on this thread)."""
    def __init__(self, hotkeys, callback, on_conflict=None):
        super().__init__(daemon=True, name="Hotkeys")
        self.hotkeys = dict(hotkeys)  # name -> "Ctrl+Alt+D"
        self.callback = callback
        self.on_conflict = on_conflict      # called once with the combo when another app keeps holding a game-only key
        self._retry_at = 0.0
        self.tid = None
        self.ids = {}
        self.ready = threading.Event()
        self.failed = []
        # v1.3.4: game-only hotkeys (hideout = F5): name -> {id, combo, registered, fails}
        # v1.4.0: the Ctrl+D price-check hotkey ("evaluate") was removed and is never registered.
        self.game_only = {}

    def run(self):
        if not IS_WIN:
            self.ready.set(); return
        self.tid = kernel32.GetCurrentThreadId()
        self._register_all()
        self.ready.set()
        self._message_loop()
        self._release_all()

    def _release_all(self):
        for i in list(self.ids):
            user32.UnregisterHotKey(None, i)

    def _register_all(self):
        self._release_all()
        self.ids, self.failed, self.game_only = {}, [], {}
        for i, (name, combo) in enumerate(self.hotkeys.items(), start=1):
            if name == "evaluate" or not (combo or "").strip():
                continue   # disabled / v1.4.0: Ctrl+D price check removed
            try:
                mods, vk = parse_hotkey(combo)
                if name in GAME_ONLY:
                    # v1.3.4: game-only hotkey (F5 hideout) is registered ONLY while PoE 2 is the foreground window,
                    # so Chrome / VS Code / Explorer keep their own F5. Registration happens in the message loop below.
                    self.game_only[name] = {"id": i, "combo": (mods, vk), "registered": False, "fails": 0}
                    continue
                if user32.RegisterHotKey(None, i, mods | MOD_NOREPEAT, vk):
                    self.ids[i] = name
                else:
                    self.failed.append(combo)
                    log.warning("Không đăng ký được hotkey %s (%s) — có thể app khác đang dùng", combo, name)
            except ValueError as e:
                self.failed.append(combo); log.warning(str(e))
        log.info("Hotkeys: %s", ", ".join("%s=%s" % (n, self.hotkeys[n]) for n in self.ids.values()))

    def _message_loop(self):
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            if msg.message == WM_HOTKEY:
                name = self.ids.get(msg.wParam)
                if name:
                    try:
                        self.callback(name)
                    except Exception as e:
                        log.exception("hotkey cb: %s", e)
            elif msg.message == WM_APP + 3:  # register / unregister the game-only hotkeys (F5)
                for name, g in self.game_only.items():
                    if msg.wParam and not g["registered"]:
                        mods, vk = g["combo"]
                        if user32.RegisterHotKey(None, g["id"], mods | MOD_NOREPEAT, vk):
                            self.ids[g["id"]] = name
                            g["registered"] = True
                            if g["fails"]:
                                log.info("Hotkey %s (%s) đã dùng được sau %d lần thử", self.hotkeys.get(name), name, g["fails"] + 1)
                                g["fails"] = 0
                        else:
                            g["fails"] += 1
                            if g["fails"] == 3:     # a single failure is often another app letting go of the key a moment later
                                log.warning("Không đăng ký được hotkey %s (%s) — app khác đang giữ phím này; vẫn thử lại mỗi 2 giây",
                                            self.hotkeys.get(name), name)
                                if self.on_conflict:
                                    self.on_conflict(self.hotkeys.get(name))
                    elif not msg.wParam and g["registered"]:
                        user32.UnregisterHotKey(None, g["id"])
                        self.ids.pop(g["id"], None)
                        g["registered"] = False
            elif msg.message == WM_APP + 4:  # changed on the dashboard
                self._register_all()
            elif msg.message == WM_APP + 2:
                break

    def change(self, hotkeys):
        """Use other combos from now on (no restart). Hotkeys belong to a thread, so this one swaps them itself."""
        self.hotkeys = dict(hotkeys)
        if IS_WIN and self.tid:
            user32.PostThreadMessageW(self.tid, WM_APP + 4, 0, 0)

    def registered(self):
        """Names of the hotkeys currently registered with Windows (dashboard / diagnostics)."""
        return sorted(set(self.ids.values()))

    def conflicts(self):
        """Combos that do not work right now: refused at start, or a game-only key held by another app."""
        return self.failed + [self.hotkeys[n] for n, g in list(self.game_only.items()) if g["fails"] >= 3 and not g["registered"]]

    def set_game_hotkeys(self, on):
        """Register (on=True) or release the game-only hotkeys. Called by the focus poll every 0.2 s; a key that another
        app holds is retried every 2 s."""
        if IS_WIN and self.tid and self.game_only:
            want = bool(on)
            todo = [g for g in self.game_only.values() if g["registered"] != want]
            now = time.monotonic()
            if todo and not (want and all(g["fails"] for g in todo) and now < self._retry_at):
                self._retry_at = now + 2
                user32.PostThreadMessageW(self.tid, WM_APP + 3, 1 if want else 0, 0)

    def stop(self):
        if IS_WIN and self.tid:
            user32.PostThreadMessageW(self.tid, WM_APP + 2, 0, 0)


GAME_TITLES = ("Path of Exile 2", "Path of Exile")
if IS_WIN:      # private DLL objects: argtypes set here do not leak into the other users of ctypes.windll
    _u, _k = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    _u.GetForegroundWindow.restype = wintypes.HWND
    _u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _u.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    _u.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _u.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    _u.FindWindowExW.restype = wintypes.HWND
    _k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k.OpenProcess.restype = wintypes.HANDLE
    _k.CloseHandle.argtypes = [wintypes.HANDLE]
    _k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
NOT_GAME = {"explorer.exe", "steam.exe", "steamwebhelper.exe", "chrome.exe", "msedge.exe", "firefox.exe", "opera.exe", "brave.exe",
            "applicationframehost.exe", "discord.exe", "notepad.exe", "obs64.exe"}
_exe_cache = {}


def is_game_window(title, exe):
    """The title alone is not enough: a browser tab or an Explorer folder can be called 'Path of Exile 2' too, and F5
    would then type into it. `exe` is the lower-case file name of the window's process ('' if Windows does not tell)."""
    if title in GAME_TITLES:
        return exe not in NOT_GAME
    return title.startswith("Path of Exile 2") and exe.startswith(("pathofexile", "geforcenow"))


def _window_exe(hwnd):
    pid = wintypes.DWORD()
    _u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    key = (hwnd, pid.value)
    if key not in _exe_cache:
        name = ""
        h = _k.OpenProcess(0x1000, False, pid.value)   # PROCESS_QUERY_LIMITED_INFORMATION
        if h:
            buf, n = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
            if _k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                name = os.path.basename(buf.value).lower()
            _k.CloseHandle(h)
        if len(_exe_cache) > 50:
            _exe_cache.clear()
        _exe_cache[key] = name
    return _exe_cache[key]


def _is_game(hwnd):
    if not hwnd:
        return False
    buf = ctypes.create_unicode_buffer(256)
    _u.GetWindowTextW(hwnd, buf, 256)
    return buf.value.startswith("Path of Exile") and is_game_window(buf.value, _window_exe(hwnd))


def game_focused():
    return IS_WIN and _is_game(_u.GetForegroundWindow())


def game_client_rect():
    """(x, y, width, height) of the foreground window's contents on the screen, or None while it is minimised."""
    hwnd, rc, pt = _u.GetForegroundWindow(), wintypes.RECT(), wintypes.POINT(0, 0)
    if not hwnd or not _u.GetClientRect(hwnd, ctypes.byref(rc)) or not _u.ClientToScreen(hwnd, ctypes.byref(pt)):
        return None
    return (pt.x, pt.y, rc.right, rc.bottom) if rc.right >= 640 and rc.bottom >= 480 else None


def game_running():
    """The game is open, focused or not."""
    if not IS_WIN:
        return False
    if game_focused():
        return True
    for title in GAME_TITLES:
        hwnd = _u.FindWindowExW(None, None, None, title)
        while hwnd:
            if _is_game(hwnd):
                return True
            hwnd = _u.FindWindowExW(None, hwnd, None, title)
    return False


def make_overlay_window(tk_window, click_through=False):
    """Tool window, no taskbar, never steals focus from the game."""
    if not IS_WIN:
        return
    GWL_EXSTYLE = -20
    WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE, WS_EX_TOPMOST, WS_EX_APPWINDOW = 0x80, 0x08000000, 0x8, 0x40000
    tk_window.update_idletasks()
    hwnd = user32.GetParent(tk_window.winfo_id()) or tk_window.winfo_id()
    style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    style = (style | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST) & ~WS_EX_APPWINDOW
    if click_through:
        style |= 0x20 | 0x80000      # WS_EX_TRANSPARENT | WS_EX_LAYERED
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


# ------------------------------------------------------------------ SendInput structs (F5 -> /hideout)
VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN = 0x10, 0x11, 0x12, 0x5B, 0x5C
KEYEVENTF_KEYUP = 0x0002
INPUT_KEYBOARD = 1
INJECT_TAG = 0x50324343   # marks our own injected events

# v1.3.6: ONE shared SendInput struct set (module level) so user32.SendInput.argtypes never changes between calls.
if IS_WIN:
    ULONG_PTR = ctypes.c_size_t

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT



def _key_down(vk):
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


# ------------------------------------------------------------------ v1.3.4: F5 -> /hideout
VK_RETURN, VK_F5 = 0x0D, 0x74
KEYEVENTF_UNICODE = 0x0004


def send_chat_command(cmd="/hideout", vk=VK_F5):
    """Open PoE 2 chat (Enter), type `cmd` with KEYEVENTF_UNICODE (layout / Unikey / EVKey independent, clipboard
    untouched) and send it (Enter). Returns False (nothing sent) if Ctrl / Alt / Shift / Win is held."""
    if not IS_WIN:
        return False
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
    # the hotkey may still be physically down (Windows swallowed its key-down): wait briefly for the release
    t_end = time.monotonic() + 0.4
    while _key_down(vk) and time.monotonic() < t_end:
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
