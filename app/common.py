"""Shared paths, logging, config & state persistence for PoE2 Companion."""
import json, math, os, threading, logging, copy, time
from logging.handlers import RotatingFileHandler

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
USER_DIR = os.environ.get("POE2C_USER_DIR") or os.path.join(ROOT, "user")   # the env var isolates the tests
CACHE_DIR = os.path.join(USER_DIR, "cache")
LOG_DIR = os.path.join(USER_DIR, "logs")
for d in (USER_DIR, CACHE_DIR, LOG_DIR):
    os.makedirs(d, exist_ok=True)

CONFIG_PATH = os.path.join(USER_DIR, "config.json")
STATE_PATH = os.path.join(USER_DIR, "state.json")
VERSION = "1.7.1"
USER_AGENT = "PoE2Companion/%s (personal desktop tool)" % VERSION

# ---------- logging (file + in-memory ring for the dashboard) ----------
class RingHandler(logging.Handler):
    def __init__(self, size=300):
        super().__init__()
        self.size = size
        self.records = []
        self._ring_lock = threading.Lock()
    def emit(self, record):
        line = "%s [%s] %s" % (time.strftime("%H:%M:%S", time.localtime(record.created)), record.levelname, record.getMessage())
        with self._ring_lock:
            self.records.append(line)
            if len(self.records) > self.size:
                self.records = self.records[-self.size:]
    def tail(self, n=120):
        with self._ring_lock:
            return list(self.records[-n:])

ring = RingHandler()
log = logging.getLogger("poe2c")
log.setLevel(logging.INFO)
_fh = RotatingFileHandler(os.path.join(LOG_DIR, "app.log"), maxBytes=1_000_000, backupCount=2, encoding="utf-8")
_fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(threadName)s: %(message)s"))
log.addHandler(_fh)
log.addHandler(ring)


DEFAULT_CONFIG = {
    "league": "auto",                 # "auto" or exact league name
    "league_auto_switch": True,       # explicit league that has ended -> switch back to "auto"
    "league_check_interval_h": 6,     # league auto-detect (GGG trade2 + poe.ninja)
    "gold_fees_auto_update": True,    # refresh Currency Exchange gold fees from poe2db
    "gold_fees_interval_h": 24,
    # ---- app auto-update (GitHub)
    "auto_check_update": True,        # check GitHub 15s after start and every update_check_interval_h
    "auto_apply_update": True,        # True = download, test, backup, install, restart (not while the game runs); False = only notify + banner
    "update_check_interval_h": 6,
    "update_repo": "vagabond111vn/POE2-Companion",
    "update_branch": "main",
    "github_token": "",               # optional fine-grained PAT (Contents: read) for a PRIVATE repo; stays in user/config.json only
    "client_txt": "",                 # "" = auto-detect
    "price_interval_min": 1440,       # once a day
    "runeshape_overlay": True,        # prices beside the in-game "Runeshape Combinations" list
    "runeshape_text_pct": 100,        # size of those prices
    "unique_ref_league": "auto",      # previous league used as price reference while the new league has no unique data
    "guide_visible": True,
    "guide_collapsed": False,
    "guide_pos": [None, None],
    "guide_width": 380,
    # v1.4.0: the Ctrl+D price check was removed; F5 is registered only while PoE 2 is focused
    "hotkeys": {"hideout": "F5", "guide": "Ctrl+Alt+Z", "refresh": "Ctrl+Alt+R"},
    "flip": {},                       # Currency & Flipping settings (see flipping.DEFAULT_FLIP)
    "flip_league": "auto",
    "flip_watchlist": [],
    "waystone_avoid": [
        "reduced Maximum Resistances", "Monsters have #% chance to Poison", "Players are Cursed with",
        "Monsters' skills Chain", "reduced Recovery Rate", "Monsters fire # additional Projectiles",
        "less effect of Curses", "Monsters gain #% of their Physical Damage as Extra",
    ],
}

_lock = threading.RLock()


def _deep_merge(base, override):
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _atomic_write_json(path, obj):
    for left in (4, 3, 2, 1, 0):
        try:
            text = json.dumps(obj, ensure_ascii=False, indent=2)
            break
        except RuntimeError:        # another thread added a key while we were reading the dict
            if not left:
                raise
            time.sleep(0.01)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


# setting -> (label, min, max). An emptied number box arrives as 0, which would e.g. re-download prices every minute.
LIMITS = {
    "price_interval_min": ("Chu kỳ giá (phút)", 10, 1440),
    "runeshape_text_pct": ("Cỡ chữ giá Runeshape (%)", 50, 150),
    "guide_width": ("Độ rộng HUD", 240, 900), "update_check_interval_h": ("Chu kỳ kiểm tra cập nhật (giờ)", 1, 720),
    "league_check_interval_h": ("Chu kỳ kiểm tra league (giờ)", 1, 720), "gold_fees_interval_h": ("Chu kỳ Gold fee (giờ)", 1, 720),
    "flip": {"capital": ("Vốn", 0.01, 1e9), "min_units": ("Số món tối thiểu", 0, 1e9), "min_vol_ex": ("KL tối thiểu", 0, 1e9),
             "slippage_pct": ("Trượt giá", 0, 50), "gold_value_ex_per10k": ("Giá trị 10k Gold", 0, 1e6),
             "history_h": ("Số giờ lịch sử", 1, 72), "take_pct": ("% KL chiếm tối đa", 0.1, 100),
             "min_margin_pct": ("Lời tối thiểu", 0, 1000), "fee_mult": ("Hệ số Gold", 0, 100),
             "max_range_pct": ("Biên độ tối đa", 1, 1e5), "wick_pct": ("Kẹp wick", 0.1, 100),
             "queue_ticks": ("Số bậc chen hàng", 0, 100), "max_drift_pct": ("Lệch xu hướng", 0.1, 1000),
             "leg_buffer_pct": ("Đệm mỗi chân", 0, 50)},
}


def check_limits(patch, limits=LIMITS):
    """Raise ValueError (message for the user) when a number in a settings patch is missing or out of range."""
    for k, v in patch.items():
        lim = limits.get(k)
        if isinstance(lim, dict):
            if not isinstance(v, dict):
                raise ValueError("%s không hợp lệ" % k)
            check_limits(v, lim)
        elif lim:
            label, lo, hi = lim
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
                raise ValueError("%s phải là số từ %g đến %g" % (label, lo, hi))


def _keep_bad(path):
    """Set an unreadable file aside, so saving defaults does not destroy what the user had in it."""
    os.replace(path, path + ".bad")
    log.warning("Đã giữ file lỗi ở %s.bad", path)


class Store:
    """Thread-safe JSON-backed config + state."""
    def __init__(self):
        self.config = copy.deepcopy(DEFAULT_CONFIG)
        self.state = {"rewards_done": {}, "unknown_zones": []}
        try:
            with open(CONFIG_PATH, encoding="utf-8-sig") as f:
                saved = json.load(f)
            self.config = _deep_merge(DEFAULT_CONFIG, saved)
            if not saved.get("price_daily_default") and saved.get("price_interval_min") in (30, 60):
                self.config["price_interval_min"] = 1440    # v1.7.1: the old defaults become the new one (once a day), once
            self._migrate()
            # v1.6.0: the overlay is built in; loot filter, build profiles and item scoring are gone
            if "runeshape_rpc" in self.config:
                self.config["runeshape_overlay"] = bool(self.config.pop("runeshape_rpc"))
            for k in ("equip", "reload_filter"):
                self.config["hotkeys"].pop(k, None)
        except FileNotFoundError:
            pass
        except Exception as e:
            log.warning("config.json lỗi, dùng mặc định: %s", e)
            _keep_bad(CONFIG_PATH)
        # v1.4.6: auto-update is on by default. Older configs saved the old default (off), so switch them once;
        # a user who turns it off later keeps it off.
        if not self.config.get("auto_update_default"):
            self.config["auto_apply_update"] = self.config["auto_update_default"] = True
        self.config["price_daily_default"] = True       # from now on 30 or 60 is the user's own choice
        try:
            with open(STATE_PATH, encoding="utf-8-sig") as f:
                self.state.update(json.load(f))
        except FileNotFoundError:
            pass
        except Exception as e:
            log.warning("state.json lỗi: %s", e)
            _keep_bad(STATE_PATH)
        self.save_config()

    def _migrate(self):
        """v1.3.0: price check is triggered by plain Ctrl+C only (no Ctrl+Alt+C / Ctrl+Alt+D hotkey needed)."""
        c = self.config
        if c.get("cfg_migrated") not in ("1.3.0", "1.3.2", "1.3.4", "1.4.0"):
            hk = c.setdefault("hotkeys", {})
            if (hk.get("evaluate") or "") in ("", "Ctrl+Alt+D", "Ctrl+Alt+C"):
                hk["evaluate"] = ""
            c["auto_eval_on_copy"] = True
            if c.get("overlay_timeout_s") in (None, 14):
                c["overlay_timeout_s"] = 25
            c["cfg_migrated"] = "1.3.0"
            log.info("Config migrate -> 1.3.0 (Ctrl+C price check, hotkey Soi do tat)")
        if c.get("cfg_migrated") not in ("1.3.2", "1.3.4", "1.4.0"):
            # v1.3.2: price check moves from auto-Ctrl+C to the Ctrl+D hotkey
            c.setdefault("hotkeys", {})["evaluate"] = "Ctrl+D"
            c["auto_eval_on_copy"] = False
            c["cfg_migrated"] = "1.3.2"
            log.info("Config migrate -> 1.3.2 (soi gia bang Ctrl+D)")
        if c.get("cfg_migrated") == "1.3.2":
            # v1.3.4: F5 -> /hideout (registered only while PoE 2 is focused). Only fills the missing key.
            hk = c.setdefault("hotkeys", {})
            if not (hk.get("hideout") or "").strip():
                hk["hideout"] = "F5"
            c["cfg_migrated"] = "1.3.4"
            log.info("Config migrate -> 1.3.4 (F5 ve Hideout)")
        if c.get("cfg_migrated") == "1.3.4":
            # v1.4.0: Ctrl+D price check (and the legacy Ctrl+C auto price check / live trade2 popup) removed
            c.setdefault("hotkeys", {}).pop("evaluate", None)
            for k in ("auto_eval_on_copy", "only_when_game_focused", "overlay_timeout_s", "live_trade"):
                c.pop(k, None)
            c["cfg_migrated"] = "1.4.0"
            log.info("Config migrate -> 1.4.0 (bo Ctrl+D soi gia, them overlay gia Expedition)")

    def save_config(self):
        with _lock:
            _atomic_write_json(CONFIG_PATH, self.config)

    def save_state(self):
        with _lock:
            _atomic_write_json(STATE_PATH, self.state)

    def update_config(self, patch):
        with _lock:
            self.config = _deep_merge(self.config, patch)
            self.save_config()
        return self.config
