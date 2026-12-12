"""PoE2 Companion — entry point. ToS-safe: clipboard read after user's Ctrl+C, Client.txt tail, .filter write, public APIs."""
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
        self.last_pc = None
        self.filter_status = self.store.state.get("filter_status") or {}
        self.zone_history = []
        self.root = None
        self.popup = None
        self.hud = None
        self.hotkeys = None
        self.watcher = None
        self.tray = None
        self._clip_seq = None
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
        """Ctrl+C price check: builds the popup (instant bulk price) and starts the live trade2 search.
        The build-score evaluator still runs for the dashboard (last_eval), but it is NOT shown in the popup."""
        from evaluator import evaluate
        try:
            res = evaluate(text, self.store, self.prices)
        except Exception as e:
            log.exception("Lỗi chấm item: %s", e)
            res = {"title": "Lỗi đọc item", "verdict": "Lỗi", "verdict_kind": "danger", "lines": [str(e)], "tags": [],
                   "item": {}, "profile": ""}
        if res is None:
            return None
        res.pop("live_query", None)
        res["time"] = time.time()
        self.last_eval, self.last_eval_text = res, text
        shown = bool(show and self.popup and winutil.game_focused())
        if shown:
            try:
                from pricecheck import PriceCheck
                pc = PriceCheck(text, self.store, self.prices)
                self.last_pc = pc
                log.info("Soi giá: %s (%s)", pc.item["name"], pc.mode)
                self.ui(self.popup.show, pc, self.store.config.get("overlay_timeout_s", 25))
                if self.store.config.get("live_trade", True):
                    pc.start_live()
            except Exception as e:
                log.exception("Lỗi price-check: %s", e)
        return res

    def pricecheck_sync(self, text, live=True, force=False):
        """For the dashboard / tests: run a full price check without any overlay and return its snapshot."""
        from pricecheck import PriceCheck
        pc = PriceCheck(text, self.store, self.prices)
        if live:
            pc.run_live_sync(force=force)
        return pc.snapshot()

    def evaluate_clipboard(self, force=False):
        """Called on main thread. Reads the clipboard ONCE (item text was copied by Ctrl+C, sent by the Ctrl+D hotkey)."""
        try:
            text = self.root.clipboard_get()
        except Exception:
            text = ""
        from itemparser import looks_like_item
        if not looks_like_item(text):
            if force and self.popup:
                self.popup.show_message("Clipboard không phải item PoE 2",
                                        ["Rê chuột vào item trong game rồi bấm Ctrl+D — popup giá sẽ tự hiện."], 5)
            return
        threading.Thread(target=self.evaluate_text, args=(text,), daemon=True).start()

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
        if name == "evaluate":
            self.price_check_hotkey()
        elif name == "hideout":
            self.hideout_hotkey()
        elif name == "guide":
            self.ui(self.hud.toggle)
        elif name == "equip":
            self.set_equipped_from_last()
        elif name == "refresh":
            log.info("Hotkey: cập nhật giá + filter")
            self.refresh_prices(True)
        elif name == "esc":
            self.ui(self.popup.hide)

    def price_check_hotkey(self):
        """Ctrl+D while PoE 2 is focused: remember the clipboard, send Ctrl+C to the game, wait for the item text
        (up to ~400 ms), then show the price-check popup. Runs on the hotkey thread."""
        try:
            if not winutil.game_focused():
                return
            if time.time() - getattr(self, "_pc_last", 0) < 0.35:
                return          # key repeat / double tap
            self._pc_last = time.time()
            seq0 = winutil.clipboard_seq()
            if not winutil.send_copy():
                log.info("Ctrl+D: bỏ qua (đang giữ Alt/Shift/Win)")
                return
            deadline = time.time() + 0.4
            while time.time() < deadline and winutil.clipboard_seq() == seq0:
                time.sleep(0.02)
            changed = winutil.clipboard_seq() != seq0
            log.info("Ctrl+D: đã gửi Ctrl+C, clipboard %s", "đã đổi" if changed else "không đổi (không có item dưới chuột?)")
            self.ui(self.evaluate_clipboard, True)
        except Exception as e:
            log.exception("Ctrl+D price check: %s", e)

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

    def _prewarm_trade(self):
        """Download GGG trade2 stat/static data (cached 7 days) so the first Ctrl+C is instant."""
        time.sleep(4)
        try:
            self.prices.trade_stat_index()
            self.prices.trade_static_ids()
        except Exception as e:
            log.warning("prewarm trade2: %s", e)

    def _poll_clipboard(self):
        try:
            if self.store.config.get("auto_eval_on_copy"):
                seq = winutil.clipboard_seq()
                if self._clip_seq is None:
                    self._clip_seq = seq
                elif seq != self._clip_seq:
                    self._clip_seq = seq
                    if not self.store.config.get("only_when_game_focused") or winutil.game_focused():
                        self.evaluate_clipboard(False)
        except Exception as e:
            log.warning("clipboard: %s", e)
        self.root.after(250, self._poll_clipboard)

    def _poll_focus(self):
        try:
            focused = winutil.game_focused()
            if self.hotkeys:
                # price-check hotkey (Ctrl+D) exists only while PoE 2 is in front; elsewhere Ctrl+D stays untouched
                self.hotkeys.set_eval(focused or not self.store.config.get("only_when_game_focused", True))
            if self.hud:
                self.hud.set_focus_visible(focused)
            if not focused and self.popup and self.popup.win:
                self.popup.hide()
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
            M("Soi giá item trong clipboard (%s trong game)" % (self.store.config["hotkeys"].get("evaluate") or "Ctrl+D"), lambda: self.ui(self.evaluate_clipboard, True)),
            M("%s trong game: về Hideout (/hideout)" % (self.store.config["hotkeys"].get("hideout") or "F5"), lambda: None, enabled=False),
            M("Cập nhật giá + filter ngay", lambda: self.refresh_prices(True)),
            M(lambda item: "⬆ Cập nhật lên v%s & khởi động lại" % (self.updater.info.get("latest") or "?"),
              lambda: self.updater.apply(), visible=lambda item: bool(self.updater.info.get("available"))),
            M("Kiểm tra bản cập nhật", lambda: threading.Thread(target=self.updater.check, daemon=True).start()),
            M("Tự soi giá khi Ctrl+C (không dùng Ctrl+D)", lambda: self.store.update_config({"auto_eval_on_copy": not self.store.config.get("auto_eval_on_copy")}),
              checked=lambda item: bool(self.store.config.get("auto_eval_on_copy"))),
            pystray.Menu.SEPARATOR,
            M("Thoát", lambda: self.ui(self.quit)),
        )
        hk_ = self.store.config["hotkeys"]
        self.tray = pystray.Icon("PoE2Companion", img, ("PoE2 Companion — %s soi giá · %s về Hideout" % (hk_.get("evaluate") or "Ctrl+D", hk_.get("hideout") or "F5"))[:127], menu)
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
        from overlay import EvalPopup, GuideHUD
        from zones import ClientWatcher
        import web
        winutil.set_dpi_aware()
        self.server = web.start_server(self, PORT)
        threading.Thread(target=self.scheduler, daemon=True, name="Scheduler").start()
        self.updater.start(first_delay=15)
        threading.Thread(target=self._prewarm_trade, daemon=True, name="TradeWarm").start()
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("PoE2 Companion")
        self.popup = EvalPopup(self.root, on_shown=lambda: self.hotkeys and self.hotkeys.set_esc(True),
                               on_hidden=lambda: self.hotkeys and self.hotkeys.set_esc(False), ui=self.ui)
        self.hud = GuideHUD(self.root, self)
        self.watcher = ClientWatcher(self.client_txt_path, self.on_zone)
        self.watcher.start()
        self.hotkeys = winutil.HotkeyThread(self.store.config["hotkeys"], self.on_hotkey)
        self.hotkeys.start()
        self.start_tray()
        if self.store.config.get("guide_visible", True):
            self.hud.show()
        self.root.after(50, self._pump)
        self.root.after(200, self._poll_focus)
        self.root.after(500, self._poll_clipboard)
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
