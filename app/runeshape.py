import os, sys, json, time, shutil, zipfile, threading, subprocess, tempfile, urllib.request
from common import log, ROOT

EXE = "RuneshapePriceChecker.exe"
REPO = "Barragek0/RuneshapePriceChecker"
APPID = "{B4E5C7D2-8F1A-4A3E-9B6C-1D5E2F7A8C9B}_is1"
RPC_DIR = os.path.join(ROOT, "tools", "rpc")
RPC_EXE = os.path.join(RPC_DIR, EXE)
CFG = os.path.join(RPC_DIR, "config", "appsettings.json")
NOWIN = 0x08000000
ARGS = ["--App:Headless=true", "--App:SuppressActivation=true", "--App:SuppressAlreadyRunningWarning=true"]
WANT = {("App", "OpenWithPoE2"): False, ("App", "BringToForeground"): False, ("App", "AutoApplyUpdate"): False,
        ("App", "ForceUpdateAvailable"): False, ("Update", "AutoUpdate"): False}


def _standalone_dirs():
    dirs = []
    try:
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\" + APPID) as k:
                    dirs.append(winreg.QueryValueEx(k, "InstallLocation")[0])
            except OSError:
                pass
    except ImportError:
        pass
    for base in (os.environ.get("LOCALAPPDATA"), os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if base:
            dirs.append(os.path.join(base, "RuneshapePriceChecker"))
    out = []
    for d in dirs:
        d = os.path.normpath(d) if d else ""
        if d and os.path.normcase(d) != os.path.normcase(RPC_DIR) and os.path.isdir(d) and d not in out:
            out.append(d)
    return out


def _uninstaller():
    """Uninstall command the standalone app registered for itself, or None."""
    try:
        import winreg
    except ImportError:
        return None
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\" + APPID) as k:
                return winreg.QueryValueEx(k, "UninstallString")[0].strip('"') or None
        except OSError:
            pass
    return None


def offer_uninstall():
    """Ask before removing the user's own copy; only its registered uninstaller deletes files."""
    un = _uninstaller()
    if not un or not os.path.isfile(un):
        return
    import ctypes
    # MB_YESNO | MB_ICONQUESTION | MB_DEFBUTTON2 | MB_TOPMOST ; 6 = IDYES
    if ctypes.windll.user32.MessageBoxW(None, "Companion đã có bản RuneshapePriceChecker riêng trong tools\\rpc.\n\n"
                                        "Gỡ bản cài riêng trên máy?\n" + un, "PoE2 Companion", 0x4 | 0x20 | 0x100 | 0x40000) != 6:
        return
    try:
        subprocess.run([un, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], timeout=300, creationflags=NOWIN)
        log.info("Da go ban cai rieng RuneshapePriceChecker: %s", un)
    except Exception as e:
        log.warning("Go ban cai rieng RuneshapePriceChecker loi: %s", e)


def _procs():
    """[(pid, exe path)] of every running EXE. Win32 calls, not PowerShell: this runs every 2 s while the game is on."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = wintypes.HANDLE
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    pids, used = (wintypes.DWORD * 8192)(), wintypes.DWORD()
    if not k.K32EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(used)):
        return []
    res = []
    for pid in pids[:used.value // ctypes.sizeof(wintypes.DWORD)]:
        h = k.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            continue
        buf, n = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) and os.path.basename(buf.value).lower() == EXE.lower():
            res.append((pid, buf.value))
        k.CloseHandle(h)
    return res


def _ours(path):
    return os.path.normcase(os.path.normpath(path or "")).startswith(os.path.normcase(RPC_DIR) + os.sep)


def file_version(path):
    try:
        import ctypes
        from ctypes import wintypes
        v = ctypes.windll.version
        size = v.GetFileVersionInfoSizeW(path, None)
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        v.GetFileVersionInfoW(path, 0, size, buf)
        ptr, ln = ctypes.c_void_p(), wintypes.UINT()
        if not v.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(ln)):
            return None
        ffi = ctypes.cast(ptr, ctypes.POINTER(wintypes.DWORD * 4)).contents
        ms, ls = ffi[2], ffi[3]
        return "%d.%d.%d" % (ms >> 16, ms & 0xFFFF, ls >> 16)
    except Exception:
        return None


def read_cfg():
    try:
        with open(CFG, encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return {}


def write_cfg(c):
    tmp = CFG + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(c, f, indent=2, ensure_ascii=False)
    os.replace(tmp, CFG)


def tune_cfg(league=None):
    c = read_cfg()
    if not c:
        return False
    changed = False
    for (sec, key), val in WANT.items():
        s = c.setdefault(sec, {})
        if s.get(key) != val:
            s[key] = val
            changed = True
    if league and (c.get("Pricing") or {}).get("League") != league:
        c.setdefault("Pricing", {})["League"] = league
        changed = True
    ch = c.setdefault("Changelog", {})
    if ch.get("Shown") is not True:
        ch["Shown"] = True
        changed = True
    if changed:
        write_cfg(c)
    return changed


def hide_dashboard(pids):
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb(h, _):
            pid = wintypes.DWORD()
            u.GetWindowThreadProcessId(h, ctypes.byref(pid))
            if pid.value in pids and u.IsWindowVisible(h):
                cls, title = ctypes.create_unicode_buffer(128), ctypes.create_unicode_buffer(128)
                u.GetClassNameW(h, cls, 128)
                u.GetWindowTextW(h, title, 128)
                if cls.value.startswith("HwndWrapper") and title.value == "RuneshapePriceChecker":
                    found.append(h)
            return True
        u.EnumWindows(cb, 0)
        for h in found:
            u.ShowWindow(h, 0)
        return len(found)
    except Exception:
        return 0


def _kill(pid):
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=NOWIN, timeout=20)

LOG_DIR = os.path.join(RPC_DIR, "logs")


def currency_state():
    try:
        logs = sorted((os.path.join(LOG_DIR, f) for f in os.listdir(LOG_DIR) if f.endswith(".txt")), key=os.path.getmtime)
        if not logs:
            return None
        with open(logs[-1], encoding="utf-8", errors="ignore") as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    state, fails, start = None, 0, 0
    for i, ln in enumerate(lines):
        if "Pricing cache refreshed" in ln:
            window = "\n".join(lines[start:i])
            start = i + 1
            if "type currency" in window:
                state, fails = "ok", 0
            elif "failed to parse currency" in window or "fetching currency" in window:
                state, fails = "missing", fails + 1
    return (state, fails, os.path.getmtime(logs[-1])) if state else None


class RuneshapeManager:
    def __init__(self, app):
        self.app = app
        self.proc = None
        self.job = None
        self.state = "idle"
        self.error = None
        self.hidden = 0
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._fail_at = 0
        self._cur_retry_at = 0
        self._cur_retries = 0
        self._lock = threading.Lock()
        self._asked = False

    def enabled(self):
        return bool(self.app.store.config.get("runeshape_rpc", True))

    def start(self):
        if sys.platform != "win32":
            self.state = "unsupported"
            return
        threading.Thread(target=self._loop, daemon=True, name="RuneshapeRPC").start()

    def wake(self):
        self._wake.set()

    def _kill_ours(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except Exception:
                pass
        for pid, path in _procs():
            if _ours(path):
                _kill(pid)
        self.proc = None

    def stop(self):
        self._stop.set()
        self._wake.set()
        self._kill_ours()
        log.info("Runeshape overlay (tools/rpc) da dong cung Companion")

    def _loop(self):
        while not self._stop.is_set():
            try:
                with self._lock:
                    self._tick()
            except Exception as e:
                self.state, self.error = "error", str(e)
                log.warning("Runeshape overlay: %s", e)
            for _ in range(10):
                if self._stop.is_set() or self._wake.wait(2):
                    break
                if self.enabled():
                    self.hidden += hide_dashboard({p for p, path in _procs() if _ours(path)})
            self._wake.clear()

    def _league(self):
        try:
            return self.app.prices.data.get("league") or None
        except Exception:
            return None

    def _tick(self):
        procs = _procs()
        for pid, path in procs:
            if not _ours(path):
                _kill(pid)
                log.info("Da dong RuneshapePriceChecker ban cai rieng (pid %s)", pid)
        if not self.enabled():
            if any(_ours(path) for _, path in procs):
                self._kill_ours()
            self.state = "off"
            return
        if not os.path.isfile(RPC_EXE):
            if time.time() - self._fail_at < 1800:
                self.state = "not_installed"
                return
            self.state = "installing"
            if not self._setup():
                self._fail_at = time.time()
                self.state = "not_installed"
                return
        if not self._asked:      # once per run, outside this thread so the overlay does not wait for the answer
            self._asked = True
            if not self.app.store.config.get("rpc_keep_standalone"):
                threading.Thread(target=self._ask_uninstall, daemon=True, name="RpcUninstallAsk").start()
        if any(_ours(path) for _, path in _procs()):
            self.state, self.error = "running", None
            self._check_currency()
            return
        tune_cfg(self._league())
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        self.proc = subprocess.Popen([RPC_EXE] + ARGS, cwd=RPC_DIR, startupinfo=si, creationflags=NOWIN, close_fds=True)
        self._assign_job(self.proc)
        log.info("Da mo Runeshape overlay (an) tu %s", RPC_EXE)
        time.sleep(4)
        self.hidden += hide_dashboard({self.proc.pid})
        self.state = "running" if self.proc.poll() is None else "starting"

    def _check_currency(self):
        cs = currency_state()
        if not cs:
            return
        state, fails, _ = cs
        if state == "ok":
            self._cur_retries = 0
            return
        if self._cur_retries >= 6 or time.time() - self._cur_retry_at < 90:
            return
        self._cur_retry_at = time.time()
        self._cur_retries += 1
        log.warning("Runeshape overlay: poe2scout currency loi (%s lan), khoi dong lai RPC de tai lai gia currency", fails)
        self._kill_ours()

    def _assign_job(self, proc):
        try:
            import ctypes
            k = ctypes.windll.kernel32
            if not self.job:
                self.job = k.CreateJobObjectW(None, None)

                class BASIC(ctypes.Structure):
                    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                                ("LimitFlags", ctypes.c_uint32), ("MinimumWorkingSetSize", ctypes.c_size_t),
                                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", ctypes.c_uint32),
                                ("Affinity", ctypes.c_size_t), ("PriorityClass", ctypes.c_uint32),
                                ("SchedulingClass", ctypes.c_uint32)]

                class IO(ctypes.Structure):
                    _fields_ = [(n, ctypes.c_uint64) for n in ("a", "b", "c", "d", "e", "f")]

                class EXT(ctypes.Structure):
                    _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                                ("PeakJobMemoryUsed", ctypes.c_size_t)]
                info = EXT()
                info.BasicLimitInformation.LimitFlags = 0x2000
                k.SetInformationJobObject(self.job, 9, ctypes.byref(info), ctypes.sizeof(info))
            k.AssignProcessToJobObject(self.job, int(proc._handle))
        except Exception as e:
            log.warning("Runeshape job object: %s", e)

    def _setup(self):
        try:
            os.makedirs(RPC_DIR, exist_ok=True)
            for d in _standalone_dirs():
                # only a folder of its own: a copy installed straight into D:\Games would drag everything along
                if os.path.basename(d).lower() == EXE[:-4].lower() and os.path.isfile(os.path.join(d, EXE)):
                    for name in os.listdir(d):
                        if name.lower().startswith("unins"):
                            continue
                        s, t = os.path.join(d, name), os.path.join(RPC_DIR, name)
                        if os.path.isdir(s):
                            shutil.copytree(s, t, dirs_exist_ok=True)
                        else:
                            shutil.copy2(s, t)
                    log.info("Da chep RuneshapePriceChecker tu %s sang %s", d, RPC_DIR)
                    return os.path.isfile(RPC_EXE)
            req = urllib.request.Request("https://api.github.com/repos/%s/releases/latest" % REPO,
                                         headers={"User-Agent": "PoE2Companion", "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                rel = json.load(r)
            url = next((a["browser_download_url"] for a in rel.get("assets", []) if a["name"].lower().endswith(".zip")), None)
            if not url:
                raise RuntimeError("khong thay file zip trong release")
            dst = os.path.join(tempfile.gettempdir(), "RuneshapePriceChecker.zip")
            log.info("Dang tai RuneshapePriceChecker %s", rel.get("tag_name"))
            urllib.request.urlretrieve(url, dst)
            with zipfile.ZipFile(dst) as z:
                names = z.namelist()
                top = {n.split("/")[0] for n in names if "/" in n}
                strip = len(top) == 1 and not any(n == EXE for n in names)
                for n in names:
                    rel_n = n.split("/", 1)[1] if strip and "/" in n else n
                    if not rel_n or n.endswith("/"):
                        continue
                    t = os.path.join(RPC_DIR, *rel_n.split("/"))
                    os.makedirs(os.path.dirname(t), exist_ok=True)
                    with z.open(n) as src, open(t, "wb") as out:
                        shutil.copyfileobj(src, out)
            os.remove(dst)
            return os.path.isfile(RPC_EXE)
        except Exception as e:
            self.error = "setup: %s" % e
            log.warning("Chuan bi Runeshape overlay loi: %s", e)
            return False

    def _ask_uninstall(self):
        offer_uninstall()
        if _uninstaller():       # declined (or failed): do not ask again at every start
            self.app.store.update_config({"rpc_keep_standalone": True})

    def set_league(self, league):
        with self._lock:
            if league and tune_cfg(league):
                self._kill_ours()
        self.wake()

    def status(self):
        win = sys.platform == "win32"
        ok = os.path.isfile(RPC_EXE)
        ps = [pid for pid, path in _procs() if _ours(path)] if win else []
        c = read_cfg()
        return {"enabled": self.enabled(), "state": self.state, "installed": ok, "path": RPC_DIR if ok else None,
                "running": bool(ps), "pids": ps, "version": file_version(RPC_EXE) if ok else None,
                "league": (c.get("Pricing") or {}).get("League"), "dashboard_hidden": self.hidden,
                "standalone_left": [d for d in _standalone_dirs()] if win else [], "error": self.error}


def ensure_installed():
    m = RuneshapeManager(type("A", (), {"store": None})())
    if not os.path.isfile(RPC_EXE):
        m._setup()
    if os.path.isfile(RPC_EXE):
        tune_cfg()
        offer_uninstall()
    print("Runeshape overlay:", RPC_EXE if os.path.isfile(RPC_EXE) else "chua co")


if __name__ == "__main__":
    ensure_installed()
