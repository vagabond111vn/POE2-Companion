"""Tkinter overlays: notice popup, Expedition Runeshape price tags (v1.4.0) + zone guide HUD (dark, topmost, non-activating)."""
import tkinter as tk
import time
from winutil import make_overlay_window

BG = "#0e1117"; BG2 = "#161b22"; BG3 = "#1c222d"; FG = "#e6edf3"; MUTED = "#8b949e"; BORDER = "#2b3342"
GOLD = "#f2c14e"; CYAN = "#56d4dd"; GREEN = "#3fb950"; BLUE = "#58a6ff"; AMBER = "#e3b341"; RED = "#f85149"
KIND_COLOR = {"wear": "#3fb950", "sell": "#e3b341", "craft": "#a371f7", "trash": "#8b949e", "danger": "#f85149",
              "info": "#58a6ff"}
RARITY_COLOR = {"Unique": "#af6025", "Rare": "#e5c07b", "Magic": "#8888ff", "Normal": "#c8c8c8", "Currency": "#d4b886",
                "Gem": "#1ba29b"}
FONT = "Segoe UI"
POPUP_W = 520


class MessagePopup:
    """Small non-activating notice popup (e.g. 'saved as equipped'). v1.4.0: replaces the removed Ctrl+D price-check popup."""
    POLL_MS = 120

    def __init__(self, root):
        self.root = root
        self.win = None
        self.after_id = None

    def hide(self, *_):
        if self.after_id:
            try:
                self.root.after_cancel(self.after_id)
            except Exception:
                pass
            self.after_id = None
        if self.win:
            try:
                self.win.destroy()
            except Exception:
                pass
            self.win = None

    def show_message(self, title, lines, timeout_s=6, accent=BLUE):
        self.hide()
        w = tk.Toplevel(self.root)
        self.win = w
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.attributes("-alpha", 0.97)
        w.configure(bg=BORDER)
        wrap = tk.Frame(w, bg=BG)
        wrap.pack(fill="both", expand=True, padx=1, pady=1)
        tk.Frame(wrap, bg=accent, height=3).pack(fill="x")
        body = tk.Frame(wrap, bg=BG, padx=12, pady=10)
        body.pack(fill="both", expand=True)
        tk.Label(body, text=title, fg=FG, bg=BG, font=(FONT, 12, "bold"), anchor="w", justify="left",
                 wraplength=POPUP_W).pack(fill="x")
        for l in lines:
            tk.Label(body, text=l, fg=MUTED, bg=BG, font=(FONT, 9), anchor="w", justify="left",
                     wraplength=POPUP_W).pack(fill="x", pady=(4, 0))
        w.update_idletasks()
        make_overlay_window(w)
        ww, wh = w.winfo_reqwidth(), w.winfo_reqheight()
        px, py = w.winfo_pointerxy()
        sw, sh = w.winfo_screenwidth(), w.winfo_screenheight()
        x = px + 28 if px + 28 + ww < sw else px - ww - 28
        y = min(max(10, py - wh // 3), sh - wh - 10)
        w.geometry("+%d+%d" % (max(0, x), y))
        self.after_id = self.root.after(int(timeout_s * 1000), self.hide)


class ExpeditionOverlay:
    """v1.4.0: price tags painted next to the in-game Runeshape Combinations list (see expedition.py).

    One borderless, click-through, non-activating window covering a column beside the list. It is excluded from screen
    capture (SetWindowDisplayAffinity) so the OCR never reads our own labels. Best pick = gold tag + star."""
    KEY = "#010203"          # transparent colour key
    COL_W = 230

    def __init__(self, root):
        self.root = root
        self.win = None
        self.cv = None
        self.hwnd = None
        self._shown = False
        self.last = None
        self._sig = None

    @property
    def visible(self):
        return self._shown

    def _ensure(self):
        if self.win:
            return
        w = tk.Toplevel(self.root)
        self.win = w
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.configure(bg=self.KEY)
        try:
            w.attributes("-transparentcolor", self.KEY)
        except Exception:
            pass
        self.cv = tk.Canvas(w, bg=self.KEY, highlightthickness=0, bd=0)
        self.cv.pack(fill="both", expand=True)
        w.geometry("10x10+-3000+-3000")
        w.update_idletasks()
        self.hwnd = make_overlay_window(w)
        try:
            import ctypes
            u = ctypes.windll.user32
            GWL_EXSTYLE, WS_EX_LAYERED, WS_EX_TRANSPARENT = -20, 0x80000, 0x20
            u.SetWindowLongW(self.hwnd, GWL_EXSTYLE, u.GetWindowLongW(self.hwnd, GWL_EXSTYLE) | WS_EX_LAYERED | WS_EX_TRANSPARENT)
        except Exception:
            pass

    def hide(self):
        self._sig = None
        if self.win and self._shown:
            try:
                import ctypes
                ctypes.windll.user32.ShowWindow(self.hwnd, 0)
            except Exception:
                self.win.withdraw()
        self._shown = False

    @staticmethod
    def _fmt(ex, div):
        if ex is None:
            return "?"
        if div and ex >= div * 0.95:
            return "%.1f Div" % (ex / div)
        if ex >= 100:
            return "%.0f Ex" % ex
        if ex >= 10:
            return "%.0f Ex" % ex
        return ("%.1f Ex" % ex) if ex >= 1 else ("%.2f Ex" % ex)

    def show(self, p, prices=None, thresholds=None):
        """p: panel dict from expedition.parse_panel (screen coordinates)."""
        self._ensure()
        rows = p.get("rows") or []
        sig = (tuple(p["bbox"]), tuple((r["name"], r["qty"], int(r["b"][1]), r.get("total_ex")) for r in rows))
        if sig == self._sig and self._shown:
            return
        self._sig = sig
        self.last = p
        div = None
        try:
            div = prices.data.get("divine_ex") if prices else None
        except Exception:
            pass
        th = thresholds or {"high_ex": 25, "mid_ex": 4}
        gl, gt, gr, gb = p.get("game") or (0, 0, self.win.winfo_screenwidth(), self.win.winfo_screenheight())
        x0, y0, x1, y1 = p["bbox"]
        hy0, hy1 = p["header"][1], p["header"][3]
        col_w = self.COL_W
        right_ok = x1 + 14 + col_w <= gr
        wx = x1 + 14 if right_ok else max(gl, x0 - 14 - col_w)
        top = max(gt, hy0 - 6)
        bottom = min(gb, (max([r["b"][3] for r in rows]) if rows else hy1) + 30)
        wh = max(60, bottom - top)
        cv = self.cv
        cv.delete("all")
        cv.configure(width=col_w, height=wh)
        best = next((r for r in rows if r.get("best")), None)
        # header chip
        head = "Giá Expedition · %d lựa chọn" % len(rows)
        if best:
            head = "★ %s%s = %s" % (best["name"], (" x%d" % best["qty"]) if best["qty"] > 1 else "", self._fmt(best["total_ex"], div))
        self._tag(cv, 0, max(0, (hy0 + hy1) / 2.0 - top), head, GOLD if best else MUTED, BG2, bold=True, width=col_w)
        for r in rows:
            yc = (r["b"][1] + r["b"][3]) / 2.0 - top
            tot = r.get("total_ex")
            if r.get("note"):
                txt, fg = r["note"], MUTED
            elif tot is None:
                txt, fg = "chưa có giá", MUTED
            else:
                txt = self._fmt(tot, div)
                if r["qty"] > 1 and r.get("unit_ex") is not None:
                    txt += "  (%s/cái)" % self._fmt(r["unit_ex"], div)
                fg = GREEN if tot >= th.get("high_ex", 25) else (FG if tot >= th.get("mid_ex", 4) else MUTED)
            if r.get("best"):
                txt, fg = "★ " + txt, GOLD
            self._tag(cv, 0 if right_ok else None, yc, txt, fg, BG, bold=bool(r.get("best")), width=col_w,
                      border=GOLD if r.get("best") else BORDER, left=right_ok)
        self.win.geometry("%dx%d+%d+%d" % (col_w, wh, wx, top))
        self._place = (int(wx), int(top), int(col_w), int(wh))
        if not self._shown:
            try:
                import ctypes
                ctypes.windll.user32.ShowWindow(self.hwnd, 8)     # SW_SHOWNA: show without activating
            except Exception:
                self.win.deiconify()
            self._shown = True
        try:
            import ctypes
            x, y, w_, h_ = self._place
            ctypes.windll.user32.SetWindowPos(self.hwnd, -1, x, y, w_, h_, 0x0010 | 0x0040)
        except Exception:
            pass

    def _tag(self, cv, x, yc, text, fg, bg, bold=False, width=230, border=BORDER, left=True):
        f = (FONT, 10, "bold" if bold else "normal")
        tid = cv.create_text(0, 0, text=text, fill=fg, font=f, anchor="w")
        bx0, by0, bx1, by1 = cv.bbox(tid)
        tw, th = bx1 - bx0, by1 - by0
        pad = 6
        bw = min(width - 2, tw + pad * 2)
        x0 = 1 if left else width - 1 - bw
        y0 = max(0, yc - th / 2.0 - 3)
        rect = cv.create_rectangle(x0, y0, x0 + bw, y0 + th + 6, fill=bg, outline=border)
        cv.coords(tid, x0 + pad, y0 + 3 + th / 2.0)
        cv.tag_raise(tid, rect)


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
