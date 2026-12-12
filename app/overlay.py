"""Tkinter overlays: item evaluation popup + zone guide HUD (dark, topmost, non-activating)."""
import tkinter as tk
import time
from winutil import make_overlay_window

BG = "#0f1115"; BG2 = "#171a21"; FG = "#e6e6e6"; MUTED = "#8b949e"; BORDER = "#2d333b"
KIND_COLOR = {"wear": "#3fb950", "sell": "#e3b341", "craft": "#a371f7", "trash": "#8b949e", "danger": "#f85149",
              "info": "#58a6ff"}
RARITY_COLOR = {"Unique": "#d9822b", "Rare": "#ffff77", "Magic": "#8888ff", "Normal": "#c8c8c8", "Currency": "#cbb98a",
                "Gem": "#1ba29b"}
FONT = "Segoe UI"


class EvalPopup:
    """Item evaluation popup. Auto-dismisses when the user moves away from the item it was shown for.

    The window is NOT click-through (clicks on it close it), so it stays open while the cursor is
    near the original item position (x0, y0) OR inside the popup's own bounding box.
    """
    POLL_MS = 90          # dismiss poll interval
    MOVE_PX = 80          # cursor distance from (x0, y0) that counts as "left the item"
    BOX_MARGIN = 12       # margin around the popup bounding box
    CLICK_GRACE_S = 0.2   # ignore mouse clicks right after showing

    def __init__(self, root, on_shown=None, on_hidden=None):
        self.root = root
        self.win = None
        self.after_id = None
        self.poll_id = None
        self.hwnd = None
        self.origin = None
        self.t0 = 0.0
        self.on_shown = on_shown
        self.on_hidden = on_hidden

    def _cancel_timers(self):
        for attr in ("after_id", "poll_id"):
            aid = getattr(self, attr, None)
            if aid:
                try:
                    self.root.after_cancel(aid)
                except Exception:
                    pass
                setattr(self, attr, None)

    def hide(self, *_):
        self._cancel_timers()
        if self.win:
            self.win.destroy()
            self.win = None
            self.hwnd = None
            if self.on_hidden:
                self.on_hidden()

    @staticmethod
    def _cursor():
        try:
            import ctypes
            from ctypes import wintypes
            pt = wintypes.POINT()
            if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
                return pt.x, pt.y
        except Exception:
            pass
        return None

    @staticmethod
    def _key_down(vk):
        try:
            import ctypes
            return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)
        except Exception:
            return False

    @staticmethod
    def _click_since(reset=False):
        """True if left/right button is down or was pressed since the previous check."""
        try:
            import ctypes
            u = ctypes.windll.user32
            hit = False
            for vk in (0x01, 0x02):
                st = u.GetAsyncKeyState(vk)
                if st & 0x8000 or (st & 0x0001 and not reset):
                    hit = True
            return hit
        except Exception:
            return False

    def _is_click_through(self):
        try:
            import ctypes
            if self.hwnd:
                return bool(ctypes.windll.user32.GetWindowLongW(self.hwnd, -20) & 0x20)  # WS_EX_TRANSPARENT
        except Exception:
            pass
        return False

    def _inside_popup(self, cx, cy):
        w = self.win
        try:
            x, y = w.winfo_rootx(), w.winfo_rooty()
            ww, wh = w.winfo_width(), w.winfo_height()
        except Exception:
            return False
        m = self.BOX_MARGIN
        return (x - m) <= cx <= (x + ww + m) and (y - m) <= cy <= (y + wh + m)

    def _poll_dismiss(self):
        self.poll_id = None
        if not self.win:
            return
        try:
            from winutil import game_focused
            if not game_focused():
                self.hide(); return
            if self._key_down(0x1B):  # Esc
                self.hide(); return
            now = time.monotonic()
            in_grace = (now - self.t0) < self.CLICK_GRACE_S
            clicked = self._click_since(reset=in_grace)
            pos = self._cursor()
            if pos and self.origin:
                cx, cy = pos
                x0, y0 = self.origin
                near_item = abs(cx - x0) <= self.MOVE_PX and abs(cy - y0) <= self.MOVE_PX
                inside = (not self._is_click_through()) and self._inside_popup(cx, cy)
                if not near_item and not inside:
                    self.hide(); return
                if clicked and not in_grace and not inside:
                    self.hide(); return
            elif clicked and not in_grace:
                self.hide(); return
        except Exception as e:
            try:
                from common import log
                log.warning("eval popup poll: %s", e)
            except Exception:
                pass
        if self.win:
            self.poll_id = self.root.after(self.POLL_MS, self._poll_dismiss)

    def show(self, res, timeout_s=14):
        self.hide()
        w = tk.Toplevel(self.root)
        self.win = w
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.attributes("-alpha", 0.95)
        w.configure(bg=BORDER)
        kind_col = KIND_COLOR.get(res.get("verdict_kind"), "#58a6ff")
        outer = tk.Frame(w, bg=BG, padx=14, pady=10, highlightthickness=2, highlightbackground=kind_col)
        outer.pack(fill="both", expand=True)
        rar = res.get("item", {}).get("rarity", "")
        tk.Label(outer, text=res.get("title", ""), fg=RARITY_COLOR.get(rar, FG), bg=BG, font=(FONT, 13, "bold"),
                 anchor="w", justify="left", wraplength=470).pack(fill="x")
        if res.get("subtitle"):
            tk.Label(outer, text=res["subtitle"], fg=MUTED, bg=BG, font=(FONT, 9), anchor="w").pack(fill="x")
        vb = tk.Frame(outer, bg=kind_col, padx=10, pady=5)
        vb.pack(fill="x", pady=(8, 6))
        tk.Label(vb, text=res.get("verdict", "?"), fg="#0b0d10", bg=kind_col, font=(FONT, 15, "bold"), anchor="w").pack(fill="x")
        if res.get("tags"):
            tk.Label(outer, text="  ·  ".join(res["tags"]), fg="#c9d1d9", bg=BG, font=(FONT, 9, "bold"), anchor="w",
                     justify="left", wraplength=470).pack(fill="x", pady=(0, 4))
        for line in res.get("lines", [])[:12]:
            col = "#ffa198" if line.startswith("⚠") else FG
            tk.Label(outer, text=line, fg=col, bg=BG, font=(FONT, 10), anchor="w", justify="left",
                     wraplength=470).pack(fill="x")
        tk.Label(outer, text="Profile: %s   ·   Rê chuột đi / Esc / click để đóng" % res.get("profile", ""), fg=MUTED,
                 bg=BG, font=(FONT, 8), anchor="w").pack(fill="x", pady=(8, 0))
        for widget in [w, outer] + list(outer.winfo_children()):
            widget.bind("<Button-1>", self.hide)
        w.update_idletasks()
        self.hwnd = make_overlay_window(w)
        ww, wh = w.winfo_reqwidth(), w.winfo_reqheight()
        px, py = w.winfo_pointerxy()
        sw, sh = w.winfo_screenwidth(), w.winfo_screenheight()
        x = px + 28 if px + 28 + ww < sw else px - ww - 28
        y = min(max(10, py - wh // 3), sh - wh - 10)
        w.geometry("+%d+%d" % (max(0, x), y))
        # remember where the item was when Ctrl+C happened
        self.origin = self._cursor() or (px, py)
        self.t0 = time.monotonic()
        self._click_since(reset=True)  # clear stale "pressed since last check" bits
        if self.on_shown:
            self.on_shown()
        if timeout_s:
            self.after_id = self.root.after(int(timeout_s * 1000), self.hide)
        self.poll_id = self.root.after(self.POLL_MS, self._poll_dismiss)


class GuideHUD:
    """Compact zone guide anchored to the right edge of the (ultrawide) screen; draggable & collapsible."""
    def __init__(self, root, app):
        self.root = root
        self.app = app
        self.win = None
        self.body = None
        self.collapsed = bool(app.store.config.get("guide_collapsed"))
        self._drag = None
        self.timer_after = None
        self.hwnd = None
        self._shown = False

    @property
    def visible(self):
        return self.win is not None

    def toggle(self):
        if self.win:
            self.hide()
        else:
            self.show()

    def hide(self):
        if self.win:
            self._save_pos()
            self.win.destroy()
            self.win = None
            self.hwnd = None
            self._shown = False
        self.app.store.update_config({"guide_visible": False})

    def show(self):
        if self.win:
            self.render(); return
        w = tk.Toplevel(self.root)
        self.win = w
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.attributes("-alpha", 0.92)
        w.configure(bg=BORDER)
        self.frame = tk.Frame(w, bg=BG, highlightthickness=1, highlightbackground=BORDER)
        self.frame.pack(fill="both", expand=True)
        head = tk.Frame(self.frame, bg=BG2)
        head.pack(fill="x")
        self.title_lbl = tk.Label(head, text="PoE2 Companion", fg="#e3b341", bg=BG2, font=(FONT, 10, "bold"), padx=8, pady=4, anchor="w")
        self.title_lbl.pack(side="left", fill="x", expand=True)
        b_close = tk.Label(head, text=" × ", fg=MUTED, bg=BG2, font=(FONT, 11, "bold"), cursor="hand2")
        b_close.pack(side="right")
        b_close.bind("<Button-1>", lambda e: self.hide())
        self.b_col = tk.Label(head, text=" ▸ " if self.collapsed else " ▾ ", fg=MUTED, bg=BG2, font=(FONT, 11, "bold"), cursor="hand2")
        self.b_col.pack(side="right")
        self.b_col.bind("<Button-1>", lambda e: self.set_collapsed(not self.collapsed))
        for wd in (head, self.title_lbl):
            wd.bind("<ButtonPress-1>", self._start_drag)
            wd.bind("<B1-Motion>", self._on_drag)
            wd.bind("<ButtonRelease-1>", lambda e: self._save_pos())
        self.body = tk.Frame(self.frame, bg=BG, padx=10, pady=6)
        if not self.collapsed:
            self.body.pack(fill="both", expand=True)
        cfg = self.app.store.config
        width = int(cfg.get("guide_width", 380))
        x, y = (cfg.get("guide_pos") or [None, None])[:2]
        sw = w.winfo_screenwidth()
        if x is None or x > sw - 50:
            x, y = sw - width - 16, 140
        self.width = width
        self.pos = [int(x), int(y)]
        w.geometry("+%d+%d" % tuple(self.pos))
        self.render()
        hwnd = make_overlay_window(w)
        self.hwnd = hwnd
        from winutil import game_focused
        focused = game_focused()
        self._shown = bool(focused)
        try:
            import ctypes
            ctypes.windll.user32.ShowWindow(hwnd, 4 if focused else 0)
        except Exception:
            pass
        w.update_idletasks()
        from common import log
        log.info("Zone HUD sẵn sàng tại %s (hwnd %s, visible=%s)", w.geometry(), hwnd, self._shown)
        self.app.store.update_config({"guide_visible": True})
        self._tick()

    def set_focus_visible(self, focused):
        if not self.win or not self.hwnd:
            return
        want = bool(focused)
        if want == self._shown:
            return
        self._shown = want
        try:
            import ctypes
            ctypes.windll.user32.ShowWindow(self.hwnd, 4 if want else 0)
        except Exception:
            pass

    def set_collapsed(self, c):
        self.collapsed = c
        if not self.win:
            return
        self.b_col.configure(text=" ▸ " if c else " ▾ ")
        if c:
            self.body.pack_forget()
            self.render()
        else:
            self.body.pack(fill="both", expand=True)
            self.render()
        self.app.store.update_config({"guide_collapsed": c})

    def _fit(self):
        if not self.win:
            return
        self.win.update_idletasks()
        h = self.frame.winfo_reqheight() + 2
        x, y = self.win.winfo_x(), self.win.winfo_y()
        if not self.win.winfo_viewable():
            x, y = self.pos
        self.win.geometry("%dx%d+%d+%d" % (self.width, h, x, y))

    def _start_drag(self, e):
        self._drag = (e.x_root - self.win.winfo_x(), e.y_root - self.win.winfo_y())

    def _on_drag(self, e):
        if self._drag:
            self.win.geometry("+%d+%d" % (e.x_root - self._drag[0], e.y_root - self._drag[1]))

    def _save_pos(self):
        if self.win and self._shown:
            x, y = self.win.winfo_x(), self.win.winfo_y()
            if x > -10000 and y > -10000:
                self.app.store.update_config({"guide_pos": [x, y]})

    def _tick(self):
        # refresh the map timer once per second while in a map
        if not self.win:
            return
        z = self.app.zone_state
        if z.get("kind") == "map" and hasattr(self, "timer_lbl") and self.timer_lbl.winfo_exists():
            self.timer_lbl.configure(text=self.app.map_timer_text())
        self.timer_after = self.root.after(1000, self._tick)

    # ------------------------------------------------------------ rendering
    def _lbl(self, text, fg=FG, size=10, bold=False, pady=0, wrap=None):
        l = tk.Label(self.body, text=text, fg=fg, bg=BG, font=(FONT, size, "bold" if bold else "normal"), anchor="w",
                     justify="left", wraplength=wrap or (self.width - 30))
        l.pack(fill="x", pady=pady)
        return l

    def _check(self, rid, text, done, zone=None):
        row = tk.Frame(self.body, bg=BG, cursor="hand2")
        row.pack(fill="x", pady=1)
        box = tk.Label(row, text="☑" if done else "☐", fg="#3fb950" if done else "#e3b341", bg=BG, font=(FONT, 12))
        box.pack(side="left", anchor="n")
        txt = (zone + ": " if zone else "") + text
        t = tk.Label(row, text=txt, fg=MUTED if done else FG, bg=BG, font=(FONT, 9, "overstrike" if done else "normal"),
                     anchor="w", justify="left", wraplength=self.width - 60)
        t.pack(side="left", fill="x", expand=True)
        for wd in (row, box, t):
            wd.bind("<Button-1>", lambda e, r=rid: self.app.toggle_reward(r))

    def _session_check(self, idx, text):
        done = idx in self.app.session_checks
        row = tk.Frame(self.body, bg=BG, cursor="hand2")
        row.pack(fill="x", pady=1)
        box = tk.Label(row, text="☑" if done else "☐", fg="#3fb950" if done else "#58a6ff", bg=BG, font=(FONT, 11))
        box.pack(side="left", anchor="n")
        t = tk.Label(row, text=text, fg=MUTED if done else FG, bg=BG, font=(FONT, 9), anchor="w", justify="left",
                     wraplength=self.width - 60)
        t.pack(side="left", fill="x", expand=True)
        for wd in (row, box, t):
            wd.bind("<Button-1>", lambda e, i=idx: self.app.toggle_session_check(i))

    def render(self):
        if not self.win:
            return
        try:
            self._render()
        finally:
            self._fit()

    def _render(self):
        for c in self.body.winfo_children():
            c.destroy()
        z = self.app.zone_state
        guide = self.app.guide
        kind = z.get("kind", "unknown")
        zone = z.get("zone") or "Chưa vào game"
        lvl = z.get("level")
        done = self.app.store.state.get("rewards_done", {})
        hit = guide.lookup(zone)
        act = hit[0]["act"] if hit else z.get("act") or ""
        self.title_lbl.configure(text="PoE2 Companion · %s" % ({"hideout": "Hideout", "map": "Atlas / Map"}.get(kind) or act or "Zone Guide"))
        if self.collapsed:
            self.title_lbl.configure(text="%s · %s" % (zone, act or kind))
            self._fit()
            return
        self._lbl(zone, fg="#ffffff", size=13, bold=True)
        sub = []
        if act:
            sub.append(act + (" · " + hit[0]["region"] if hit and hit[0].get("region") else ""))
        if lvl:
            sub.append("Area Level %s" % lvl)
        if sub:
            self._lbl(" · ".join(sub), fg=MUTED, size=9)

        if kind in ("hideout", "town") and (kind == "hideout" or not hit):
            self._render_atlas(hideout=True)
            return
        if kind == "map":
            self._render_atlas(hideout=False)
            return
        if hit:
            a, zd = hit
            if zd.get("boss"):
                self._lbl("Boss: " + zd["boss"], fg="#ffa198", size=10, bold=True, pady=(6, 0))
            self._nav_block(zd)
            if zd["rewards"]:
                self._lbl("THƯỞNG VĨNH VIỄN Ở ĐÂY", fg="#e3b341", size=9, bold=True, pady=(8, 2))
                for r in zd["rewards"]:
                    self._check(r["id"], r["text"], done.get(r["id"]))
            if zd.get("tips"):
                self._lbl("TIPS", fg="#58a6ff", size=9, bold=True, pady=(8, 2))
                for t in zd["tips"]:
                    self._lbl("• " + t, size=9)
            missing = [(z2["name"], r) for z2 in a["zones"] for r in z2["rewards"]
                       if not done.get(r["id"]) and z2["name"] != zd["name"]]
            total = sum(len(z2["rewards"]) for z2 in a["zones"])
            got = total - len(missing) - len([r for r in zd["rewards"] if not done.get(r["id"])])
            self._lbl("%s: %d/%d thưởng vĩnh viễn" % (a["act"], got, total), fg="#3fb950", size=9, bold=True, pady=(8, 2))
            for zn, r in missing[:6]:
                self._check(r["id"], r["text"].split(" — ")[0], False, zone=zn)
        else:
            self._lbl("Zone chưa có trong dữ liệu guide (Act 5/6 của 1.0 hoặc zone mới).", fg=MUTED, size=9, pady=(6, 0))
            self._lbl("Có thể thêm vào data/zones.json. Mở màn Passive Skill trong game để xem bonus campaign còn thiếu.",
                      fg=MUTED, size=9)
            all_r = guide.all_rewards()
            miss = [r for r in all_r if not done.get(r["id"])]
            self._lbl("Tổng thưởng campaign: %d/%d" % (len(all_r) - len(miss), len(all_r)), fg="#3fb950", size=9,
                      bold=True, pady=(8, 2))
            for r in miss[:5]:
                self._check(r["id"], r["text"].split(" — ")[0], False, zone=r["zone"])

    def _nav_block(self, zd):
        """Compact 'find boss & layout' block: layout / boss tell / trick (1 line each)."""
        rows = [("➤", "#7ee0f0", zd.get("layout")), ("◎", "#ffb454", zd.get("boss_tell")),
                ("⚡", "#7ee787", zd.get("trick"))]
        rows = [r for r in rows if r[2]]
        if not rows:
            return
        try:
            self._lbl("🧭 TÌM BOSS & LAYOUT", fg="#39d0d8", size=9, bold=True, pady=(7, 1))
        except tk.TclError:
            self._lbl("◆ TÌM BOSS & LAYOUT", fg="#39d0d8", size=9, bold=True, pady=(7, 1))
        for icon, color, text in rows:
            row = tk.Frame(self.body, bg=BG)
            row.pack(fill="x", pady=0)
            tk.Label(row, text=icon, fg=color, bg=BG, font=(FONT, 9, "bold"), width=2, anchor="n").pack(side="left", anchor="n")
            tk.Label(row, text=text, fg=color if icon != "➤" else "#d6f6fb", bg=BG, font=(FONT, 9), anchor="w",
                     justify="left", wraplength=self.width - 52).pack(side="left", fill="x", expand=True)

    def _map_trick(self, data):
        tricks = data.get("map_tricks") or []
        if not tricks:
            return
        s = self.app.map_session
        t = tricks[int(s.get("count", 0) or 0) % len(tricks)]
        self._lbl("🧭 MẸO TÌM BOSS MAP", fg="#39d0d8", size=9, bold=True, pady=(6, 1))
        self._lbl("⚡ " + t, fg="#ffb454", size=9)

    def _render_atlas(self, hideout):
        s = self.app.map_session
        data = self.app.guide.data
        if hideout:
            self._lbl("ATLAS & MAP PREP", fg="#e3b341", size=9, bold=True, pady=(8, 2))
            for i, t in enumerate(data.get("hideout_checklist", [])):
                self._session_check(i, t)
        else:
            self.timer_lbl = self._lbl(self.app.map_timer_text(), fg="#58a6ff", size=11, bold=True, pady=(6, 2))
            for t in data.get("map_tips", []):
                self._lbl("• " + t, size=9)
            try:
                self._map_trick(data)
            except tk.TclError:
                pass
        avg = (s["total_time"] / s["count_done"]) if s.get("count_done") else 0
        self._lbl("Phiên này: %d map · TB %s/map · %s" % (
            s["count"], _mmss(avg), _mmss(time.time() - s["start"])), fg="#3fb950", size=10, bold=True, pady=(8, 2))
        avoid = self.app.store.config.get("waystone_avoid", [])
        if hideout and avoid:
            self._lbl("Mod Waystone tránh: " + "; ".join(avoid[:5]), fg=MUTED, size=8)


def _mmss(sec):
    sec = int(sec or 0)
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    return "%d:%02d:%02d" % (h, m, s) if h else "%d:%02d" % (m, s)
