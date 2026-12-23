"""Self-updater for PoE2 Companion (code + data files) via GitHub.

Two modes, chosen automatically:
  * git mode  - ROOT is a git clone and git is on PATH: git fetch + git merge --ff-only
  * zip mode  - standalone install (no git): GitHub API (contents + zipball) with an optional github_token from
                user/config.json, so PRIVATE repos work too.
Only tracked code is ever replaced (app/, data/, assets/, version.json, requirements.txt, launchers).
user/ (config.json, state.json, cache/, logs/, backups/) is NEVER touched. Before every update app/, data/ and the
launchers are copied to user/backups/update_<timestamp>/ (last 5 kept).
"""
import base64, hashlib, io, json, os, re, shutil, subprocess, sys, tempfile, threading, time, urllib.error
import urllib.parse, urllib.request, zipfile
from common import ROOT, USER_DIR, VERSION, USER_AGENT, log

DEFAULT_REPO = "vagabond111vn/POE2-Companion"
DEFAULT_BRANCH = "main"
API = "https://api.github.com"
META_PATH = os.path.join(USER_DIR, "update_meta.json")
BACKUP_DIR = os.path.join(USER_DIR, "backups")
STAGE_DIR = os.path.join(USER_DIR, "tmp_update")
KEEP_BACKUPS = 5
CODE_ITEMS = ("app", "data", "assets", "version.json", "requirements.txt", "PoE2Companion.vbs", "Setup.bat",
              "SelfTest.bat", "Start-Debug.bat", "README.md", "README.txt")
CODE_DIRS = ("app", "data", "assets")
MAX_ZIP = 60 * 1024 * 1024
NOFLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class UpdateError(Exception):
    pass


def vparse(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v or "0"))[:4]) or (0,)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def read_local_version():
    try:
        with open(os.path.join(ROOT, "version.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"version": VERSION}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class Updater:
    def __init__(self, store, notify=None, on_restart=None, is_busy=None):
        self.store = store
        self.notify = notify or (lambda t, m: None)
        self.on_restart = on_restart          # called after a successful apply (must restart the process)
        self.is_busy = is_busy or (lambda: False)   # game running -> defer auto-apply
        self._lock = threading.RLock()
        self.phase = "idle"                   # idle | checking | applying | restarting
        self.info = {"checked_at": 0, "error": None, "latest": None, "available": False, "notes": "", "released_at": "",
                     "latest_sha": None, "behind": None, "min_python": None}
        self.last_apply = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self.meta = self._load_meta()
        self._baseline()

    # ------------------------------------------------------------------ meta / config
    def _load_meta(self):
        try:
            with open(META_PATH, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _save_meta(self):
        os.makedirs(USER_DIR, exist_ok=True)
        tmp = META_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.meta, f, ensure_ascii=False, indent=1)
        os.replace(tmp, META_PATH)

    def _baseline(self):
        """First run: remember the shipped hashes of data/ files, so later updates can tell user-edited files apart."""
        if "data_hashes" in self.meta:
            return
        hs = {}
        d = os.path.join(ROOT, "data")
        if os.path.isdir(d):
            for fn in os.listdir(d):
                p = os.path.join(d, fn)
                if os.path.isfile(p):
                    hs["data/" + fn] = _sha256(p)
        self.meta["data_hashes"] = hs
        self.meta.setdefault("req_hash", _sha256(os.path.join(ROOT, "requirements.txt")) if os.path.isfile(os.path.join(ROOT, "requirements.txt")) else "")
        self._save_meta()

    def cfg(self, k, d=None):
        return self.store.config.get(k, d)

    def repo(self):
        return (self.cfg("update_repo") or DEFAULT_REPO).strip().strip("/")

    def branch(self):
        return (self.cfg("update_branch") or DEFAULT_BRANCH).strip()

    def token(self):
        return (self.cfg("github_token") or os.environ.get("POE2C_GITHUB_TOKEN") or "").strip()

    def api(self):
        return (self.cfg("update_api_base") or API).rstrip("/")

    def mode(self):
        if os.path.isdir(os.path.join(ROOT, ".git")) and shutil.which("git"):
            return "git"
        return "zip"

    # ------------------------------------------------------------------ http / git helpers
    def _http(self, url, token=None, accept="application/vnd.github+json", follow=True, timeout=30):
        hdr = {"User-Agent": USER_AGENT, "Accept": accept, "X-GitHub-Api-Version": "2022-11-28"}
        if token:
            hdr["Authorization"] = "Bearer " + token
        req = urllib.request.Request(url, headers=hdr)
        opener = urllib.request.build_opener() if follow else urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(req, timeout=timeout) as r:
                return r.status, dict(r.headers), r.read(MAX_ZIP + 1)
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers or {}), e.read(65536)

    def _explain(self, code, body=b""):
        has = bool(self.token())
        msg = ""
        try:
            msg = json.loads(body.decode("utf-8", "replace")).get("message", "")
        except Exception:
            pass
        if code == 404:
            return ("Không thấy repo '%s' (nhánh %s) — repo private cần github_token có quyền Contents:read, hoặc repo chưa được tạo."
                    % (self.repo(), self.branch())) if not has else \
                   ("Token không truy cập được '%s' (nhánh %s): kiểm tra tên repo / quyền Contents:read của token." % (self.repo(), self.branch()))
        if code == 401:
            return "github_token sai hoặc đã hết hạn (HTTP 401)."
        if code == 403:
            return "GitHub từ chối (HTTP 403%s) — hết rate-limit hoặc token thiếu quyền." % (": " + msg if msg else "")
        return "GitHub trả HTTP %d %s" % (code, msg)

    def _git(self, args, timeout=120, auth=True):
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
        tok = self.token()
        if auth and tok:
            b = base64.b64encode(("x-access-token:" + tok).encode()).decode()
            env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.extraheader", GIT_CONFIG_VALUE_0="Authorization: Basic " + b)
        p = subprocess.run(["git", "-C", ROOT] + list(args), capture_output=True, text=True, timeout=timeout, env=env,
                           creationflags=NOFLAGS)
        return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()

    # ------------------------------------------------------------------ check
    def _check_api(self):
        repo, br, tok = self.repo(), self.branch(), self.token()
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            raise UpdateError("update_repo không hợp lệ: '%s' (dạng owner/repo)" % repo)
        st, _, body = self._http("%s/repos/%s/contents/version.json?ref=%s" % (self.api(), repo, urllib.parse.quote(br)), tok,
                                 accept="application/vnd.github.raw+json")
        if st in (403, 429) and not tok:      # 60 anonymous API calls/hour per IP, shared behind a VPN or NAT; raw is not counted
            code, _, raw = self._http("https://raw.githubusercontent.com/%s/%s/version.json" % (repo, urllib.parse.quote(br)), accept="*/*")
            if code == 200:
                st, body = code, raw
        if st != 200:
            raise UpdateError(self._explain(st, body))
        try:
            remote = json.loads(body.decode("utf-8"))
        except Exception:
            raise UpdateError("version.json trên GitHub không đọc được")
        sha = None
        st, _, b2 = self._http("%s/repos/%s/commits/%s" % (self.api(), repo, urllib.parse.quote(br)), tok, accept="application/vnd.github.sha")
        if st == 200:
            sha = b2.decode().strip()[:40]
        remote["_sha"] = sha
        return remote

    def _check_git(self):
        rc, out, err = self._git(["fetch", "--quiet", "origin", self.branch()], timeout=90)
        if rc:
            raise UpdateError("git fetch lỗi: %s" % (err or out)[:300])
        rb = "origin/" + self.branch()
        rc, out, err = self._git(["show", "%s:version.json" % rb])
        if rc:
            raise UpdateError("Không có version.json trên %s: %s" % (rb, err[:200]))
        remote = json.loads(out)
        _, sha, _ = self._git(["rev-parse", rb])
        rc, n, _ = self._git(["rev-list", "--count", "HEAD..%s" % rb])
        remote["_sha"] = sha[:40]
        remote["_behind"] = int(n) if rc == 0 and n.isdigit() else None
        return remote

    def check(self):
        with self._lock:
            if self.phase in ("checking", "applying", "restarting"):
                return self.status()
            self.phase = "checking"
        info = {"checked_at": time.time(), "error": None, "latest": None, "available": False, "notes": "", "released_at": "",
                "latest_sha": None, "behind": None, "min_python": None}
        try:
            mode = self.mode()
            remote = self._check_git() if mode == "git" else self._check_api()
            latest = str(remote.get("version") or "")
            behind = remote.get("_behind")
            newer = vparse(latest) > vparse(VERSION) or (mode == "git" and (behind or 0) > 0)
            info.update(latest=latest, available=bool(newer), notes=str(remote.get("notes") or ""),
                        released_at=str(remote.get("released_at") or ""), latest_sha=remote.get("_sha"), behind=behind,
                        min_python=remote.get("min_python"))
            if newer and remote.get("min_python") and vparse(sys.version.split()[0]) < vparse(remote["min_python"]):
                info["error"] = "Bản %s cần Python >= %s (đang dùng %s)" % (latest, remote["min_python"], sys.version.split()[0])
                info["available"] = False
            log.info("Kiểm tra cập nhật (%s): hiện tại %s, GitHub %s%s", mode, VERSION, latest, " → CÓ BẢN MỚI" if info["available"] else "")
        except UpdateError as e:
            info["error"] = str(e)
            log.warning("Kiểm tra cập nhật: %s", e)
        except Exception as e:
            info["error"] = "Lỗi mạng/không rõ: %s" % e
            log.warning("Kiểm tra cập nhật lỗi: %s", e)
        with self._lock:
            # a failed check keeps the previous "available" knowledge but reports the error
            if info["error"] and self.info.get("latest"):
                info.update(latest=self.info["latest"], available=self.info["available"], notes=self.info["notes"],
                            released_at=self.info["released_at"], latest_sha=self.info["latest_sha"])
            self.info = info
            self.phase = "idle"
        self._maybe_notify()
        return self.status()

    def _maybe_notify(self):
        i = self.info
        if i.get("available") and self.meta.get("notified") != i.get("latest"):
            self.meta["notified"] = i.get("latest")
            self._save_meta()
            try:
                self.notify("PoE2 Companion %s" % i["latest"], "Có bản cập nhật mới. Mở Dashboard hoặc tray → 'Cập nhật & khởi động lại'.")
            except Exception:
                pass

    # ------------------------------------------------------------------ apply
    def apply(self, force=False):
        with self._lock:
            if self.phase in ("applying", "restarting"):
                return {"ok": False, "error": "Đang cập nhật rồi"}
            if not force and not self.info.get("available"):
                return {"ok": False, "error": "Chưa có bản mới (bấm 'Kiểm tra bản mới' trước)"}
            self.phase = "applying"
        threading.Thread(target=self._apply_worker, args=(force,), daemon=True, name="UpdateApply").start()
        return {"ok": True, "started": True}

    def _apply_worker(self, force):
        t0 = time.time()
        res = {"time": t0, "from": VERSION, "ok": False}
        try:
            old_req = self.meta.get("req_hash", "")
            bdir = self.backup()
            res["backup"] = bdir
            mode = self.mode()
            if mode == "git":
                self._apply_git()   # never fall back to zip: it would overwrite local work and leave git behind forever
            else:
                self._apply_zip()
            new = read_local_version()
            res.update(ok=True, to=new.get("version"), mode=mode, seconds=round(time.time() - t0, 1))
            self._pip_if_needed(old_req)
            self.meta["last_update"] = {"time": t0, "from": VERSION, "to": new.get("version"), "mode": mode}
            self._save_meta()
            log.info("Cập nhật xong %s → %s (%s) trong %.1fs. Khởi động lại…", VERSION, new.get("version"), mode, time.time() - t0)
            self.last_apply = res
            self.phase = "restarting"
            if self.on_restart:
                self.on_restart()
        except Exception as e:
            log.error("Cập nhật thất bại: %s (bản cũ vẫn nguyên / có backup ở %s)", e, res.get("backup"))
            res["error"] = str(e)
            self.last_apply = res
            self.phase = "idle"

    def backup(self):
        ts = time.strftime("update_%Y%m%d_%H%M%S")
        dst = os.path.join(BACKUP_DIR, ts)
        os.makedirs(dst, exist_ok=True)
        for item in CODE_ITEMS:
            src = os.path.join(ROOT, item)
            if os.path.isdir(src):
                shutil.copytree(src, os.path.join(dst, item), ignore=shutil.ignore_patterns("__pycache__", "*.pyc"), dirs_exist_ok=True)
            elif os.path.isfile(src):
                shutil.copy2(src, os.path.join(dst, item))
        for fn in ("config.json", "state.json"):   # safety copy of user settings (never modified by the update)
            p = os.path.join(USER_DIR, fn)
            if os.path.isfile(p):
                shutil.copy2(p, os.path.join(dst, "user_" + fn))
        olds = sorted(d for d in os.listdir(BACKUP_DIR) if d.startswith("update_"))
        for d in olds[:-KEEP_BACKUPS]:
            shutil.rmtree(os.path.join(BACKUP_DIR, d), ignore_errors=True)
        log.info("Backup trước khi cập nhật: %s", dst)
        return dst

    def _apply_git(self):
        rc, out, err = self._git(["fetch", "--quiet", "origin", self.branch()], timeout=120)
        if rc:
            raise UpdateError("git fetch: %s" % (err or out)[:300])
        self._staged(lambda stage: self._extract(self._git_zip(stage), stage))
        rc, out, err = self._git(["merge", "--ff-only", "origin/" + self.branch()], timeout=120, auth=False)
        if rc:
            raise UpdateError("git merge --ff-only không được (repo có sửa đổi hoặc commit riêng? hãy commit/stash rồi thử lại): %s" % (err or out)[:300])

    def _git_zip(self, stage):
        p = os.path.join(stage, "src.zip")
        rc, out, err = self._git(["archive", "--format=zip", "-o", p, "origin/" + self.branch()], auth=False)
        if rc:
            raise UpdateError("git archive: %s" % (err or out)[:300])
        with open(p, "rb") as f:
            return f.read()

    def _download_zip(self):
        repo, br, tok = self.repo(), self.branch(), self.token()
        url = "%s/repos/%s/zipball/%s" % (self.api(), repo, urllib.parse.quote(br))
        st, hdr, body = self._http(url, tok, follow=False, timeout=60)
        if st in (301, 302, 303, 307, 308):
            loc = hdr.get("Location") or hdr.get("location")
            st, hdr, body = self._http(loc, None, accept="*/*", follow=True, timeout=120)   # signed URL: no Authorization header
        if st != 200:
            raise UpdateError(self._explain(st, body))
        if len(body) > MAX_ZIP:
            raise UpdateError("Gói zip quá lớn")
        return body

    def _apply_zip(self):
        def fill(stage):
            self._extract(self._download_zip(), stage, strip_top=True)
        self._staged(fill, self._install_stage)

    def _extract(self, data, stage, strip_top=False):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = [n for n in z.namelist() if not n.endswith("/")]
            top = names[0].split("/", 1)[0] + "/" if names and strip_top else ""
            for n in names:
                rel = n[len(top):] if n.startswith(top) else n
                parts = rel.split("/")
                if not rel or rel.startswith("/") or ".." in parts or parts[0] not in CODE_ITEMS:
                    continue
                if "__pycache__" in parts or rel.endswith(".pyc"):
                    continue
                out = os.path.normpath(os.path.join(stage, rel))
                if not out.startswith(os.path.normpath(stage) + os.sep):
                    raise UpdateError("Zip có đường dẫn nguy hiểm: " + n)
                os.makedirs(os.path.dirname(out), exist_ok=True)
                with z.open(n) as src, open(out, "wb") as dst:
                    shutil.copyfileobj(src, dst)

    def _staged(self, fill, install=None):
        """Put the new version in a temp folder, check it there, then install it: a broken release must not reach the app."""
        os.makedirs(STAGE_DIR, exist_ok=True)
        stage = tempfile.mkdtemp(prefix="stage_", dir=STAGE_DIR)
        try:
            fill(stage)
            if not os.path.isfile(os.path.join(stage, "version.json")) or not os.path.isdir(os.path.join(stage, "app")):
                raise UpdateError("Gói tải về thiếu app/ hoặc version.json")
            for fn in os.listdir(os.path.join(stage, "app")):     # never install code that does not even compile
                if fn.endswith(".py"):
                    try:
                        with open(os.path.join(stage, "app", fn), "rb") as f:
                            compile(f.read(), fn, "exec")
                    except SyntaxError as e:
                        raise UpdateError("Bản tải về lỗi cú pháp (%s dòng %s) — huỷ cập nhật" % (fn, e.lineno))
            self._run_tests(stage)
            if install:
                install(stage)
        finally:
            shutil.rmtree(stage, ignore_errors=True)

    @staticmethod
    def _run_tests(stage):
        """Run the new version's own offline tests (about a second) on a temporary user folder."""
        t = os.path.join(stage, "app", "test_logic.py")
        if not os.path.isfile(t):
            return
        p = subprocess.run([sys.executable, "-B", "-X", "utf8", t], capture_output=True, timeout=180, creationflags=NOFLAGS,
                           env=dict(os.environ, POE2C_USER_DIR=os.path.join(stage, "user")))
        if p.returncode:
            raise UpdateError("Bản mới không qua được test — huỷ cập nhật: %s" % p.stderr.decode("utf-8", "replace")[-300:])

    def _copy_atomic(self, src, dst):
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = dst + ".upd_tmp"
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)

    def _install_stage(self, stage):
        hashes = self.meta.setdefault("data_hashes", {})
        kept = []
        for d in CODE_DIRS:
            sdir = os.path.join(stage, d)
            if not os.path.isdir(sdir):
                continue
            new_files = set()
            for base, _, files in os.walk(sdir):
                for fn in files:
                    sp = os.path.join(base, fn)
                    rel = os.path.relpath(sp, stage).replace("\\", "/")
                    new_files.add(rel)
                    dp = os.path.join(ROOT, rel)
                    if d == "data":
                        # user-edited data file (e.g. their zones.json) → keep theirs, drop upstream next to it
                        if os.path.isfile(dp) and rel in hashes and _sha256(dp) != hashes[rel] and _sha256(dp) != _sha256(sp):
                            shutil.copy2(sp, dp + ".upstream")
                            kept.append(rel)
                            hashes[rel] = _sha256(sp)
                            continue
                        hashes[rel] = _sha256(sp)
                    self._copy_atomic(sp, dp)
            if d == "app":   # drop code files that no longer exist upstream
                for fn in os.listdir(os.path.join(ROOT, "app")):
                    if ("app/" + fn) not in new_files and fn.endswith((".py", ".html")):
                        try:
                            os.remove(os.path.join(ROOT, "app", fn))
                        except OSError:
                            pass
        for item in CODE_ITEMS:
            if item in CODE_DIRS or item == "version.json":
                continue
            sp = os.path.join(stage, item)
            if os.path.isfile(sp):
                self._copy_atomic(sp, os.path.join(ROOT, item))
        self._copy_atomic(os.path.join(stage, "version.json"), os.path.join(ROOT, "version.json"))   # last = commit point
        if kept:
            log.warning("Giữ bản chỉnh sửa của bạn cho: %s (bản mới lưu cạnh nó dạng .upstream)", ", ".join(kept))
        self._save_meta()

    def _pip_if_needed(self, old_hash):
        rp = os.path.join(ROOT, "requirements.txt")
        if not os.path.isfile(rp):
            return
        nh = _sha256(rp)
        if nh == old_hash:
            return
        log.info("requirements.txt đổi → pip install -r requirements.txt")
        try:
            p = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q", "-r", rp],
                               capture_output=True, text=True, timeout=600, creationflags=NOFLAGS)
            if p.returncode:
                log.warning("pip install lỗi: %s", (p.stderr or p.stdout)[-300:])
            else:
                self.meta["req_hash"] = nh
        except Exception as e:
            log.warning("pip install lỗi: %s", e)

    # ------------------------------------------------------------------ relaunch (called by the app)
    @staticmethod
    def spawn_relauncher(delay_s=15):   # ping -n 15 = 14 s, longer than the 12 s forced exit in restart_for_update
        """Detached helper: waits for this process to exit (single-instance mutex), then starts PoE2Companion.vbs."""
        os.makedirs(STAGE_DIR, exist_ok=True)
        cmd = os.path.join(STAGE_DIR, "relaunch.cmd")
        vbs = os.path.join(ROOT, "PoE2Companion.vbs")
        with open(cmd, "w", encoding="mbcs" if os.name == "nt" else "utf-8", errors="replace") as f:
            f.write('@echo off\r\nping -n %d 127.0.0.1 >nul\r\nwscript.exe "%s"\r\n' % (delay_s, vbs))
        flags = 0
        if os.name == "nt":
            flags = 0x00000008 | 0x00000200 | NOFLAGS   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
        subprocess.Popen(["cmd.exe", "/c", cmd], creationflags=flags, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # ------------------------------------------------------------------ status / background loop
    def status(self):
        i = self.info
        tok = bool(self.token())
        interval = float(self.cfg("update_check_interval_h", 6)) * 3600
        return {"current": VERSION, "latest": i.get("latest"), "available": bool(i.get("available")),
                "checked_at": i.get("checked_at"), "error": i.get("error"), "notes": i.get("notes"),
                "released_at": i.get("released_at"), "latest_sha": i.get("latest_sha"), "behind": i.get("behind"),
                "mode": self.mode(), "git": bool(shutil.which("git")), "repo": self.repo(), "branch": self.branch(),
                "has_token": tok, "phase": self.phase, "last_apply": self.last_apply, "last_update": self.meta.get("last_update"),
                "auto_check": bool(self.cfg("auto_check_update", True)), "auto_apply": bool(self.cfg("auto_apply_update", True)),
                "interval_h": interval / 3600, "next_check_at": (i.get("checked_at") or 0) + interval if i.get("checked_at") else None,
                "local": read_local_version()}

    def start(self, first_delay=15):
        threading.Thread(target=self._loop, args=(first_delay,), daemon=True, name="Updater").start()

    def stop(self):
        self._stop.set()
        self._wake.set()

    def _loop(self, first_delay):
        if self._stop.wait(first_delay):
            return
        while not self._stop.is_set():
            try:
                if self.cfg("auto_check_update", True):
                    st = self.check()
                    if st["available"] and self.cfg("auto_apply_update", True) and self.phase == "idle":
                        if self.is_busy():
                            log.info("Có bản mới %s nhưng game đang mở → hoãn tự cập nhật (thử lại sau 10 phút)", st["latest"])
                            if self._stop.wait(600):
                                return
                            continue
                        self.apply()
            except Exception as e:
                log.exception("Updater loop: %s", e)
            self._stop.wait(max(900.0, float(self.cfg("update_check_interval_h", 6)) * 3600))
