"""PoE2 Companion — entry point. ToS-safe: Client.txt tail, .filter write, public APIs, read-only screen OCR of the
Runeshape Combinations panel (v1.4.0, no input is sent to the game except F5 -> /hideout)."""
import os, sys, time, queue, threading, webbrowser, traceback

GREEN_ACCENT = "#3fb950"

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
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
        from cxindex import CurrencyExchangeIndex
        self.cx = CurrencyExchangeIndex(self.prices)
        self.prices.cx = self.cx
        self.guide = Guide()
        from datasync import DataSync
        from updater import Updater
        self.datasync = DataSync(self)
        self.updater = Updater(self.store, notify=self.notify, on_restart=self.restart_for_update,
                               is_busy=lambda: bool(winutil.game_focused()))
        self.filter_reason = ""
        self.ui_q = queue.Queue()
        self.zone_state = {"zone": None, "area_id": None, "level": None, "kind": "unknown", "since": time.time()}
        self.map_session = {"start": time.time(), "count": 0, "count_done": 0, "total_time": 0.0, "seen": [],
                            "current_start": None, "history": []}
        self.session_checks = set()
        self.last_eval = None
        self.last_eval_text = None
        self.filter_status = self.store.state.get("filter_status") or {}
        self.zone_history = []
        self.root = None
        self.popup = None
        self.hud = None
        self.hotkeys = None
        self.watcher = None
        self.tray = None
        self.expedition = None      # v1.4.0: Runeshape Combinations price overlay (expedition.RuneshapeWatcher)
        self.exp_overlay = None
        self._stop = threading.Event()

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
    def on_zone(self, zone, area_id, level, seed, initial=False):
        from zones import classify
        kind = classify(zone, area_id, level, self.guide)
        now = time.time()
        prev = self.zone_state
        hit = self.guide.lookup(zone)
        # map session accounting
        s = self.map_session
        if prev.get("kind") == "map" and s.get("current_start") and kind != "map":
            pass  # still counting until a new map starts; leaving to hideout pauses below
        if kind == "map" and not initial:
            key = "%s|%s" % (area_id or zone, seed or "")
            if key not in s["seen"]:
                if s.get("current_start"):
                    self._close_map(now)
                s["seen"].append(key)
                s["count"] += 1
                s["current_start"] = now
                s["current_name"] = zone
        elif kind in ("hideout", "town") and s.get("current_start") and not initial:
            self._close_map(now)
        self.zone_state = {"zone": zone, "area_id": area_id, "level": level, "kind": kind, "since": now,
                           "act": hit[0]["act"] if hit else None}
        # evalfix 20261212: remember the character's current (non-town) zone level for level-aware item scoring
        if level and kind not in ("town", "hideout"):
            try:
                if int(level) != self.store.state.get("progress_level") or zone != self.store.state.get("progress_zone"):
                    self.store.state["progress_level"] = int(level)
                    self.store.state["progress_zone"] = zone
                    self.store.save_state()
            except Exception:
                pass
        if not hit and kind in ("campaign", "unknown") and zone not in self.store.state.setdefault("unknown_zones", []):
            self.store.state["unknown_zones"].append(zone)
            self.store.save_state()
        self.zone_history.append({"t": now, "zone": zone, "kind": kind, "level": level, "area_id": area_id})
        self.zone_history = self.zone_history[-50:]
        log.info("Zone: %s (%s, lvl %s, id %s)%s", zone, kind, level, area_id, " [khởi động]" if initial else "")
        if self.hud:
            self.ui(self.hud.render)

    def _close_map(self, now):
        s = self.map_session
        dur = now - s["current_start"]
        if 5 < dur < 3 * 3600:
            s["count_done"] += 1
            s["total_time"] += dur
            s["history"].append({"name": s.get("current_name"), "sec": round(dur)})
            s["history"] = s["history"][-30:]
        s["current_start"] = None

    def map_timer_text(self):
        s = self.map_session
        if s.get("current_start"):
            sec = int(time.time() - s["current_start"])
            return "⏱ %s · map #%d" % ("%d:%02d" % divmod(sec, 60), s["count"])
        return "⏱ —"

    def reset_session(self):
        self.map_session = {"start": time.time(), "count": 0, "count_done": 0, "total_time": 0.0, "seen": [],
                            "current_start": None, "history": []}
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

    # ------------------------------------------------------------------ evaluation
    def evaluate_text(self, text, show=True):
        """Build-score evaluator for the dashboard 'Dan text item' box (last_eval). v1.4.0: the Ctrl+D price-check popup
        was removed, so nothing is shown in game ('show' is kept for API compatibility and ignored)."""
        from evaluator import evaluate
        try:
            res = evaluate(text, self.store, self.prices)
        except Exception as e:
            log.exception("Lỗi chấm item: %s", e)
            res = {"title": "Lỗi đọc item", "verdict": "Lỗi", "verdict_kind": "danger", "lines": [str(e)], "tags": [],
                   "item": {}, "profile": ""}
        if res is None:
            return None
        res["time"] = time.time()
        self.last_eval, self.last_eval_text = res, text
        return res

    def set_equipped_from_last(self):
        r = self.last_eval
        if not r or r.get("score") is None:
            return False
        cls = r["item"].get("item_class")
        self.store.state.setdefault("equipped", {})[cls] = {"name": r["title"], "score": r.get("_score_raw", r["score"]),
                                                            "time": time.time(), "profile": r.get("profile")}
        self.store.save_state()
        log.info("Đã lưu '%s' làm đồ đang mặc cho slot %s", r["title"], cls)
        if self.popup:
            self.ui(self.popup.show_message, "Đã lưu '%s' làm đồ đang mặc" % r["title"],
                    ["Slot: %s · %s điểm." % (cls, r["score"])], 4, GREEN_ACCENT)
        return True

    # ------------------------------------------------------------------ prices / filter
    def refresh_prices(self, then_filter=True):
        def work():
            threading.Thread(target=self.cx.refresh, daemon=True, name="CxRefresh").start()
            ok = self.prices.refresh()
            if ok and then_filter:
                self.generate_filter()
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

    def generate_filter(self):
        import filtergen
        try:
            bases, base_known = self.prices.filter_base_sets()
            st = filtergen.generate(self.prices, self.store.config, bases, self.store.state.get("last_base_filter"), base_known)
            if st.get("base"):
                self.store.state["last_base_filter"] = st["base"]
            st["errors"] = filtergen.validate_syntax(st["path"])
            st["ok"] = not st["errors"]
            st["reason"] = self.filter_reason or "thủ công"
            self.filter_reason = ""
            try:
                self.datasync.take_snapshot()
            except Exception:
                pass
            self.filter_status = st
        except Exception as e:
            log.error("Tạo filter thất bại: %s", e)
            self.filter_status = {"ok": False, "error": str(e), "time": time.time()}
        self.store.state["filter_status"] = self.filter_status
        self.store.save_state()
        return self.filter_status

    def scheduler(self):
        self.prices.ensure_base_names()
        try:
            self.cx.refresh()      # v1.3.5: Currency Exchange index on startup
        except Exception as e:
            log.warning("cx startup: %s", e)
        while not self._stop.is_set():
            try:
                cfg = self.store.config
                age_min = (time.time() - (self.prices.data.get("updated") or 0)) / 60
                f_age = (time.time() - (self.filter_status.get("time") or 0)) / 60
                interval = float(cfg.get("price_interval_min", 60))
                if self.prices.data.get("warning"):
                    interval = min(interval, 10)  # waiting for a brand-new league's data -> re-check every 10 min
                if age_min >= interval and not self.prices.busy:
                    ok = self.prices.refresh()
                    if ok and cfg.get("filter_auto_update"):
                        need, why = self.datasync.filter_needed(f_age)
                        if need:
                            self.filter_reason = why
                            self.generate_filter()
                        else:
                            log.info("Giá đã cập nhật — bỏ qua tạo lại filter: %s", why)
                elif cfg.get("filter_auto_update") and f_age >= float(cfg.get("filter_interval_min", 90)) and self.prices.data.get("items"):
                    self.filter_reason = "định kỳ"
                    self.generate_filter()
                self.datasync.tick()
                if self.cx.due():  # v1.3.5: GGG Currency Exchange publishes hourly; re-check every 10 min
                    self.cx.refresh()
                fl_age = (time.time() - (self.flipper.result.get("updated") or 0)) / 60
                fl_try = (time.time() - self.flipper.last_try) / 60
                if fl_age >= float(self.flipper.cfg().get("interval_min", 15)) and fl_try >= 5 and not self.flipper.busy and self.prices.data.get("league"):
                    self.flipper.refresh()
            except Exception as e:
                log.exception("scheduler: %s", e)
            self._stop.wait(60)

    # ------------------------------------------------------------------ hotkeys / clipboard
    def on_hotkey(self, name):  # hotkey thread
        if name == "hideout":
            self.hideout_hotkey()
        elif name == "guide":
            self.ui(self.hud.toggle)
        elif name == "equip":
            self.set_equipped_from_last()
        elif name == "refresh":
            log.info("Hotkey: cập nhật giá + filter")
            self.refresh_prices(True)

    def hideout_hotkey(self):
        """F5 while PoE 2 is focused: send Enter, /hideout, Enter to the game chat. Runs on the hotkey thread."""
        try:
            if not winutil.game_focused():
                return
            if time.time() - getattr(self, "_ho_last", 0) < 0.8:
                return          # debounce: holding / double-tapping F5 must not spam chat
            self._ho_last = time.time()
            if winutil.send_chat_command("/hideout"):
                log.info("F5: đã gửi /hideout")
            else:
                log.info("F5: bỏ qua /hideout (đang giữ Ctrl/Alt/Shift/Win hoặc PoE 2 không còn focus)")
        except Exception as e:
            log.exception("F5 hideout: %s", e)

    def _poll_focus(self):
        try:
            focused = winutil.game_focused()
            if self.hotkeys:
                # game-only hotkey (F5 -> /hideout) exists only while PoE 2 is in front; elsewhere F5 stays untouched
                self.hotkeys.set_game_hotkeys(focused)
            if self.hud:
                self.hud.set_focus_visible(focused)
            if not focused and self.popup and self.popup.win:
                self.popup.hide()
            if not focused and self.exp_overlay and self.exp_overlay.visible:
                self.exp_overlay.hide()     # v1.4.0: Runeshape price overlay disappears with the game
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
            M("Bật/tắt Zone Guide (%s)" % self.store.config["hotkeys"]["guide"], lambda: self.ui(self.hud.toggle)),
            M("%s trong game: về Hideout (/hideout)" % (self.store.config["hotkeys"].get("hideout") or "F5"), lambda: None, enabled=False),
            M("Cập nhật giá + filter ngay", lambda: self.refresh_prices(True)),
            M(lambda item: "⬆ Cập nhật lên v%s & khởi động lại" % (self.updater.info.get("latest") or "?"),
              lambda: self.updater.apply(), visible=lambda item: bool(self.updater.info.get("available"))),
            M("Kiểm tra bản cập nhật", lambda: threading.Thread(target=self.updater.check, daemon=True).start()),
            M("Tự hiện giá Expedition (Runeshape Combinations)",
              lambda: self.store.update_config({"expedition_overlay": not self.store.config.get("expedition_overlay", True)}),
              checked=lambda item: bool(self.store.config.get("expedition_overlay", True))),
            pystray.Menu.SEPARATOR,
            M("Thoát", lambda: self.ui(self.quit)),
        )
        hk_ = self.store.config["hotkeys"]
        self.tray = pystray.Icon("PoE2Companion", img, ("PoE2 Companion — %s về Hideout · tự hiện giá Expedition" % (hk_.get("hideout") or "F5"))[:127], menu)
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
        if self.expedition:
            self.expedition.stop()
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
        from overlay import MessagePopup, GuideHUD, ExpeditionOverlay
        from expedition import RuneshapeWatcher
        from zones import ClientWatcher
        import web
        winutil.set_dpi_aware()
        self.server = web.start_server(self, PORT)
        threading.Thread(target=self.scheduler, daemon=True, name="Scheduler").start()
        self.updater.start(first_delay=15)
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("PoE2 Companion")
        self.popup = MessagePopup(self.root)
        self.exp_overlay = ExpeditionOverlay(self.root)
        self.hud = GuideHUD(self.root, self)
        self.watcher = ClientWatcher(self.client_txt_path, self.on_zone)
        self.watcher.start()
        self.hotkeys = winutil.HotkeyThread(self.store.config["hotkeys"], self.on_hotkey)
        self.hotkeys.start()
        self.expedition = RuneshapeWatcher(self, on_show=lambda p: self.ui(self.exp_overlay.show, p, self.prices, self.store.config.get("thresholds")),
                                           on_hide=lambda: self.ui(self.exp_overlay.hide))
        self.expedition.start()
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
