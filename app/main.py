"""PoE2 Companion — entry point. ToS-safe: Client.txt tail, public APIs, a picture of the screen for the Runeshape
Combinations prices; no input is sent to the game except F5 -> /hideout."""
import os, sys, time, queue, threading, webbrowser, traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if "--selftest" in sys.argv:      # before importing common: the self-test must not touch the real user/ folder
    import tempfile
    os.environ["POE2C_USER_DIR"] = tempfile.mkdtemp(prefix="poe2c_selftest_")
from common import Store, log, VERSION, ROOT  # noqa: E402
import winutil  # noqa: E402

PORT = 7920
URL = "http://127.0.0.1:%d" % PORT


class App:
    def __init__(self, headless=False):
        from prices import PriceBook
        from zones import Guide
        self.headless = headless
        self.store = Store()
        self.prices = PriceBook(self.store)
        from flipping import Flipper
        self.flipper = Flipper(self.store, self.prices, notify=self.notify)
        self.guide = Guide()
        from datasync import DataSync
        from updater import Updater
        self.datasync = DataSync(self)
        self.updater = Updater(self.store, notify=self.notify, on_restart=self.restart_for_update,
                               is_busy=winutil.game_running)
        self.ui_q = queue.Queue()
        self.zone_state = {"zone": None, "area_id": None, "level": None, "kind": "unknown", "since": time.time()}
        self.map_session = self._new_session()
        self.session_checks = set()
        self.zone_history = []
        self.root = None
        self.hud = None
        self.hotkeys = None
        self.watcher = None
        self.tray = None
        self.runeshape = None
        self._stop = threading.Event()
        self._chat_last = 0.0

    # ------------------------------------------------------------------ helpers
    def ui(self, fn, *a):
        self.ui_q.put((fn, a))

    def client_txt_path(self):
        p = self.store.config.get("client_txt")
        if p and os.path.isfile(p):
            return p
        if not getattr(self, "_detected", None) or not os.path.isfile(self._detected):
            from zones import detect_client_txt
            found = detect_client_txt()
            self._detected = found[0] if found else None
        return self._detected

    # ------------------------------------------------------------------ zone handling
    @staticmethod
    def _new_session():
        # runs: "area|seed" -> {"name", "level", "sec"}; current = run being timed (or paused in the hideout)
        return {"start": time.time(), "count": 0, "count_done": 0, "total_time": 0.0, "runs": {}, "current": None,
                "current_start": None}

    def session_info(self):
        """Map session for the dashboard."""
        s = self.map_session
        runs = [{"name": r["name"], "level": r["level"], "sec": round(self._run_sec(k)), "running": k == s["current"] and bool(s["current_start"])}
                for k, r in list(s["runs"].items())[-20:]]
        return {"start": s["start"], "count": s["count"], "count_done": s["count_done"], "total_time": round(s["total_time"]),
                "avg": round(s["total_time"] / s["count_done"]) if s["count_done"] else 0, "runs": runs[::-1]}

    def _run_sec(self, key):
        s = self.map_session
        r = s["runs"].get(key)
        if not r:
            return 0
        return r["sec"] + (time.time() - s["current_start"] if key == s["current"] and s["current_start"] else 0)

    def on_zone(self, zone, area_id, level, seed, initial=False):
        from zones import act_of, classify
        kind = classify(zone, area_id, level, self.guide)
        now = time.time()
        hit = self.guide.lookup(zone)
        # map session accounting: the clock runs only inside the map, and goes on when the player returns through a portal
        s = self.map_session
        if not initial:
            self._pause_map(now)
            if kind == "map":
                key = "%s|%s" % (area_id or zone, seed or "")
                if key not in s["runs"]:
                    s["runs"][key] = {"name": zone, "level": level, "sec": 0.0}
                    s["count"] += 1
                s["current"], s["current_start"] = key, now
        self.zone_state = {"zone": zone, "area_id": area_id, "level": level, "kind": kind, "since": now,
                           "act": hit[0]["act"] if hit else act_of(area_id)}
        if not hit and kind in ("campaign", "unknown") and zone not in self.store.state.setdefault("unknown_zones", []):
            self.store.state["unknown_zones"].append(zone)
            self.store.save_state()
        self.zone_history.append({"t": now, "zone": zone, "kind": kind, "level": level, "area_id": area_id})
        self.zone_history = self.zone_history[-50:]
        log.info("Zone: %s (%s, lvl %s, id %s)%s", zone, kind, level, area_id, " [khởi động]" if initial else "")
        if self.hud:
            self.ui(self.hud.render)

    def _pause_map(self, now):
        s = self.map_session
        if s["current_start"]:
            dur = now - s["current_start"]
            if dur < 3 * 3600:          # longer = the PC was asleep or the player was away
                s["runs"][s["current"]]["sec"] += dur
            s["current_start"] = None
        done = [r["sec"] for r in s["runs"].values() if r["sec"] > 5]
        s["count_done"], s["total_time"] = len(done), sum(done)

    def map_timer_text(self):
        s = self.map_session
        if s["current_start"]:
            sec = int(self._run_sec(s["current"]))
            return "⏱ %s · map #%d" % ("%d:%02d" % divmod(sec, 60), s["count"])
        return "⏱ —"

    def reset_session(self):
        self.map_session = self._new_session()
        self.session_checks.clear()
        if self.hud:
            self.ui(self.hud.render)

    def toggle_reward(self, rid, value=None):
        d = self.store.state.setdefault("rewards_done", {})
        d[rid] = (not d.get(rid)) if value is None else bool(value)
        self.store.save_state()
        if self.hud:
            self.ui(self.hud.render)

    def toggle_session_check(self, i):
        if i in self.session_checks:
            self.session_checks.discard(i)
        else:
            self.session_checks.add(i)
        if self.hud:
            self.ui(self.hud.render)

    # ------------------------------------------------------------------ prices
    def refresh_prices(self):
        def work():
            if self.prices.refresh():
                self.flipper.check_watchlist()
        threading.Thread(target=work, daemon=True, name="PriceRefresh").start()

    def notify(self, title, msg):
        try:
            if self.tray:
                self.tray.notify(msg, title)
        except Exception as e:
            log.warning("notify: %s", e)

    def restart_for_update(self):
        """Called by the updater after new code is installed: start a detached relauncher, then exit this process."""
        try:
            self.updater.spawn_relauncher()
        except Exception as e:
            log.error("Không tạo được relauncher: %s — hãy mở lại PoE2Companion.vbs", e)
        self.ui(self.quit)
        t = threading.Timer(12.0, lambda: os._exit(0))   # safety net if the Tk loop does not stop
        t.daemon = True
        t.start()

    def refresh_flipping(self):
        threading.Thread(target=self.flipper.refresh, daemon=True, name="FlipRefresh").start()

    def scheduler(self):
        fails = retry_at = 0
        first = True        # new prices at every start, unless the app was only just restarted
        while not self._stop.is_set():
            try:
                cfg = self.store.config
                age_min = (time.time() - (self.prices.data.get("updated") or 0)) / 60
                interval = float(cfg.get("price_interval_min", 60))
                if self.prices.data.get("warning"):
                    interval = min(interval, 10)  # waiting for a brand-new league's data -> re-check every 10 min
                if first:
                    interval = min(interval, 10)
                if age_min >= interval and not self.prices.busy and time.time() >= retry_at:
                    ok = self.prices.refresh()
                    # both price sites down: wait longer each time (1, 2, 4 ... 15 min) instead of asking every minute
                    fails = 0 if ok else fails + 1
                    first = first and not ok
                    retry_at = 0 if ok else time.time() + min(15, 2 ** (fails - 1)) * 60 - 5
                    if ok:
                        self.flipper.check_watchlist()     # items that are not on the Currency Exchange (uniques)
                else:
                    first = first and age_min >= interval
                self.datasync.tick()
            except Exception as e:
                log.exception("scheduler: %s", e)
            self._stop.wait(60)

    def flip_loop(self):
        """Own thread: the scheduler can be busy for a minute with prices while a new exchange hour is already out."""
        while not self._stop.wait(5):
            try:
                if self.prices.data.get("league") and self.flipper.due():
                    self.flipper.refresh()
            except Exception as e:
                log.exception("flip_loop: %s", e)

    # ------------------------------------------------------------------ hotkeys / clipboard
    def on_hotkey(self, name):  # hotkey thread
        if name == "hideout":
            self.chat_hotkey(name, "/hideout")
        elif name == "guide":
            self.ui(self.hud.toggle)
        elif name == "refresh":
            log.info("Hotkey: cập nhật giá")
            self.refresh_prices()

    def chat_hotkey(self, name, cmd):
        """One key press while PoE 2 is focused = one chat command (Enter, cmd, Enter). Runs on the hotkey thread."""
        combo = self.store.config["hotkeys"].get(name) or ""
        try:
            if not winutil.game_focused():
                return False
            if time.time() - self._chat_last < 0.8:
                return False    # debounce: holding / double-tapping the key must not spam chat
            self._chat_last = time.time()
            if winutil.send_chat_command(cmd, winutil.parse_hotkey(combo)[1]):
                log.info("%s: đã gửi %s", combo, cmd)
                return True
            log.info("%s: bỏ qua %s (đang giữ Ctrl/Alt/Shift/Win hoặc PoE 2 không còn focus)", combo, cmd)
        except Exception as e:
            log.exception("%s %s: %s", combo, cmd, e)
        return False

    def start_hotkeys(self):
        self.hotkeys = winutil.HotkeyThread(self.store.config["hotkeys"], self.on_hotkey, on_conflict=lambda combo: self.notify(
            "Phím %s chưa dùng được" % combo, "App khác đang giữ phím này. Tắt app đó hoặc đổi phím trong Dashboard → Cài đặt."))
        self.hotkeys.start()

    def _poll_focus(self):
        try:
            focused = winutil.game_focused()
            if self.hotkeys:
                # game-only hotkey (F5 -> /hideout) exists only while PoE 2 is in front; elsewhere F5 stays untouched
                self.hotkeys.set_game_hotkeys(focused)
            if self.hud:
                self.hud.set_focus_visible(focused)
        except Exception as e:
            log.warning("focus: %s", e)
        if not self._stop.is_set():
            self.root.after(200, self._poll_focus)

    def _pump(self):
        try:
            while True:
                fn, a = self.ui_q.get_nowait()
                try:
                    fn(*a)
                except Exception:
                    log.exception("UI task lỗi")
        except queue.Empty:
            pass
        if not self._stop.is_set():
            self.root.after(50, self._pump)

    # ------------------------------------------------------------------ tray
    def start_tray(self):
        try:
            import pystray
            from PIL import Image
        except Exception as e:
            log.warning("Không có pystray/Pillow — bỏ qua tray icon: %s", e)
            return
        ico = os.path.join(ROOT, "assets", "icon.png")
        try:
            img = Image.open(ico)
        except Exception:
            img = Image.new("RGB", (64, 64), (200, 140, 30))
        M = pystray.MenuItem
        menu = pystray.Menu(
            M("Mở Dashboard", lambda: webbrowser.open(URL), default=True),
            M(lambda item: "Bật/tắt Zone Guide (%s)" % self.store.config["hotkeys"]["guide"], lambda: self.ui(self.hud.toggle)),
            M(lambda item: "%s trong game: về Hideout (/hideout)" % (self.store.config["hotkeys"].get("hideout") or "F5"), lambda: None, enabled=False),
            M("Cập nhật giá ngay", self.refresh_prices),
            M(lambda item: "⬆ Cập nhật lên v%s & khởi động lại" % (self.updater.info.get("latest") or "?"),
              lambda: self.updater.apply(), visible=lambda item: bool(self.updater.info.get("available"))),
            M("Kiểm tra bản cập nhật", lambda: threading.Thread(target=self.updater.check, daemon=True).start()),
            M("Hiện giá Runeshape", lambda: self.store.update_config({"runeshape_overlay": not self.store.config["runeshape_overlay"]}),
              checked=lambda item: self.store.config["runeshape_overlay"]),
            pystray.Menu.SEPARATOR,
            M("Thoát", lambda: self.ui(self.quit)),
        )
        hk_ = self.store.config["hotkeys"]
        self.tray = pystray.Icon("PoE2Companion", img, "PoE2 Companion — %s về Hideout" % (hk_.get("hideout") or "F5"), menu)
        self.tray.run_detached()

    def quit(self):
        log.info("Thoát PoE2 Companion")
        self._stop.set()
        try:
            self.updater.stop()
        except Exception:
            pass
        try:
            if self.hud and self.hud.win:
                self.hud._save_pos()
        except Exception:
            pass
        if self.hotkeys:
            self.hotkeys.stop()
        if self.watcher:
            self.watcher.stop_evt.set()
        if self.runeshape:
            self.runeshape.stop()
        if self.tray:
            try:
                self.tray.stop()
            except Exception:
                pass
        if self.root:
            self.root.quit()

    # ------------------------------------------------------------------ run
    def run(self):
        import tkinter as tk
        from overlay import GuideHUD, RuneshapeLabels
        from runeshape import Runeshape
        from zones import ClientWatcher
        import web
        winutil.set_dpi_aware()
        self.server = web.start_server(self, PORT)
        threading.Thread(target=self.scheduler, daemon=True, name="Scheduler").start()
        threading.Thread(target=self.flip_loop, daemon=True, name="FlipLoop").start()
        self.updater.start(first_delay=15)
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("PoE2 Companion")
        self.hud = GuideHUD(self.root, self)
        self.watcher = ClientWatcher(self.client_txt_path, self.on_zone)
        self.watcher.start()
        self.start_hotkeys()
        self.runeshape = Runeshape(self, RuneshapeLabels(self.root))
        self.runeshape.start()
        self.start_tray()
        if self.store.config.get("guide_visible", True):
            self.hud.show()
        self.root.after(50, self._pump)
        self.root.after(200, self._poll_focus)
        log.info("PoE2 Companion %s sẵn sàng — dashboard %s", VERSION, URL)
        self.root.mainloop()


def main():
    if "--selftest" in sys.argv:
        import selftest
        sys.exit(selftest.run())
    if not winutil.single_instance():
        webbrowser.open(URL)
        return
    app = App()
    try:
        app.run()
    except Exception:
        log.error("Crash: %s", traceback.format_exc())
        raise


if __name__ == "__main__":
    main()
