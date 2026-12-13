"""Tkinter overlays: Exiled-Exchange-2 style price-check popup + zone guide HUD (dark, topmost, non-activating)."""
import tkinter as tk
import time, webbrowser
from winutil import make_overlay_window

BG = "#0e1117"; BG2 = "#161b22"; BG3 = "#1c222d"; FG = "#e6edf3"; MUTED = "#8b949e"; BORDER = "#2b3342"
GOLD = "#f2c14e"; CYAN = "#56d4dd"; GREEN = "#3fb950"; BLUE = "#58a6ff"; AMBER = "#e3b341"; RED = "#f85149"
KIND_COLOR = {"wear": "#3fb950", "sell": "#e3b341", "craft": "#a371f7", "trash": "#8b949e", "danger": "#f85149",
              "info": "#58a6ff"}
RARITY_COLOR = {"Unique": "#af6025", "Rare": "#e5c07b", "Magic": "#8888ff", "Normal": "#c8c8c8", "Currency": "#d4b886",
                "Gem": "#1ba29b"}
FONT = "Segoe UI"
POPUP_W = 520


class EvalPopup:
    """Price-check popup (v1.3). Auto-dismisses when the user moves away from the item it was shown for.

    Stays open while the cursor is within MOVE_PX of the item (x0, y0) OR inside the popup box (+BOX_MARGIN),
    so the user can scroll / tick mods / click buttons. Click outside, Esc or losing PoE 2 focus closes it.
    The inactivity timeout is paused while the popup is hovered or a live search is running.
    """
    POLL_MS = 90
    MOVE_PX = 90          # cursor distance from the item anchor that counts as "left the item"
    BOX_MARGIN = 16       # margin around the popup bounding box that still counts as "inside"
    CLICK_GRACE_S = 0.25  # ignore mouse clicks right after showing
    REQUERY_MS = 1500     # auto re-query delay after ticking a mod / chip

    def __init__(self, root, on_shown=None, on_hidden=None, ui=None):
        self.root = root
        self.win = None
        self.after_id = None
        self.poll_id = None
        self.anim_id = None
        self.req_id = None
        self.hwnd = None
        self.origin = None
        self.t0 = 0.0
        self.deadline = 0.0
        self.timeout = 25.0
        self.pc = None
        self.pos = None
        self.on_shown = on_shown
        self.on_hidden = on_hidden
        self.ui = ui or (lambda fn, *a: fn(*a))

    # ------------------------------------------------------------------ lifecycle
    def _cancel_timers(self):
        for attr in ("after_id", "poll_id", "anim_id", "req_id"):
            aid = getattr(self, attr, None)
            if aid:
                try:
                    self.root.after_cancel(aid)
                except Exception:
                    pass
                setattr(self, attr, None)

    def hide(self, *_):
        self._cancel_timers()
        if self.pc is not None:
            self.pc.on_update = None
            self.pc = None
        if self.win:
            try:
                self.win.destroy()
            except Exception:
                pass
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
            inside = False
            if pos and self.origin:
                cx, cy = pos
                x0, y0 = self.origin
                near_item = abs(cx - x0) <= self.MOVE_PX and abs(cy - y0) <= self.MOVE_PX
                inside = self._inside_popup(cx, cy)
                if not near_item and not inside:
                    self.hide(); return
                if clicked and not in_grace and not inside:
                    self.hide(); return
            elif clicked and not in_grace:
                self.hide(); return
            # inactivity timeout: paused while hovered or while a live search runs
            if inside or (self.pc is not None and self.pc.busy):
                self.deadline = max(self.deadline, now + min(self.timeout, 12.0))
            elif self.timeout and now > self.deadline:
                self.hide(); return
        except Exception as e:
            try:
                from common import log
                log.warning("price popup poll: %s", e)
            except Exception:
                pass
        if self.win:
            self.poll_id = self.root.after(self.POLL_MS, self._poll_dismiss)

    # ------------------------------------------------------------------ widgets
    def _lbl(self, parent, text, fg=FG, bg=BG, size=10, bold=False, **kw):
        return tk.Label(parent, text=text, fg=fg, bg=bg, font=(FONT, size, "bold" if bold else "normal"), **kw)

    def _pill(self, parent, text, kind="n", bg=None):
        fg, b = {"n": (MUTED, BG3), "red": ("#ff7b72", "#3d1418"), "amber": (AMBER, "#3a2f12"),
                 "green": ("#7ee787", "#12301c"), "blue": ("#79c0ff", "#10263f"), "mute": (MUTED, BG3)}.get(kind, (MUTED, BG3))
        return tk.Label(parent, text=text, fg=fg, bg=bg or b, font=(FONT, 8, "bold"), padx=7, pady=1)

    def _btn(self, parent, text, cmd, primary=False, bg=BG):
        base, hov = ((GOLD, "#ffd479") if primary else (BG3, "#2a3342"))
        b = tk.Label(parent, text=text, fg="#1a1305" if primary else FG, bg=base, font=(FONT, 9, "bold"), padx=11, pady=4,
                     cursor="hand2")
        b.bind("<Enter>", lambda e: b.config(bg=hov))
        b.bind("<Leave>", lambda e: b.config(bg=base))
        b.bind("<Button-1>", lambda e: cmd())
        return b

    def _window(self, accent):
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
        tk.Frame(body, bg=BG, width=POPUP_W, height=1).pack()
        return w, body

    def _place(self, w):
        w.update_idletasks()
        self.hwnd = make_overlay_window(w)
        ww, wh = w.winfo_reqwidth(), w.winfo_reqheight()
        px, py = w.winfo_pointerxy()
        sw, sh = w.winfo_screenwidth(), w.winfo_screenheight()
        x = px + 28 if px + 28 + ww < sw else px - ww - 28
        y = min(max(10, py - wh // 3), sh - wh - 10)
        self.pos = [max(0, x), y]
        w.geometry("+%d+%d" % tuple(self.pos))
        self.origin = self._cursor() or (px, py)
        self.t0 = time.monotonic()
        self.deadline = self.t0 + self.timeout
        self._click_since(reset=True)
        if self.on_shown:
            self.on_shown()
        self.poll_id = self.root.after(self.POLL_MS, self._poll_dismiss)

    def _fit(self):
        """Keep the popup fully on screen after its content height changed."""
        w = self.win
        if not w or not self.pos:
            return
        try:
            w.update_idletasks()
            wh = w.winfo_reqheight()
            sh = w.winfo_screenheight()
            if self.pos[1] + wh > sh - 10:
                self.pos[1] = max(10, sh - wh - 10)
            w.geometry("+%d+%d" % tuple(self.pos))
        except Exception:
            pass

    # ------------------------------------------------------------------ simple message popup
    def show_message(self, title, lines, timeout_s=6, accent=BLUE):
        self.hide()
        self.timeout = float(timeout_s)
        w, body = self._window(accent)
        self._lbl(body, title, fg=FG, size=12, bold=True, anchor="w", justify="left", wraplength=POPUP_W).pack(fill="x")
        for l in lines:
            self._lbl(body, l, fg=MUTED, size=9, anchor="w", justify="left", wraplength=POPUP_W).pack(fill="x", pady=(4, 0))
        self._place(w)

    # ------------------------------------------------------------------ price check popup
    def show(self, pc, timeout_s=25):
        """pc: pricecheck.PriceCheck. Builds the popup instantly (bulk price) and live-updates it as trade2 answers."""
        if not hasattr(pc, "view"):     # legacy dict payloads
            return self.show_message(pc.get("title", ""), pc.get("lines", []), timeout_s)
        self.hide()
        self.pc = pc
        self.timeout = float(timeout_s or 25)
        self.mod_vars = []
        hdr = pc.header()
        w, body = self._window(RARITY_COLOR.get(hdr["rarity"], "#c8c8c8"))
        self.body = body
        pc.on_update = lambda: self.ui(self.update, pc)
        # header
        top = tk.Frame(body, bg=BG)
        top.pack(fill="x")
        close = tk.Label(top, text="×", fg=MUTED, bg=BG, font=(FONT, 15), cursor="hand2", padx=4)
        close.pack(side="right", anchor="n")
        close.bind("<Button-1>", lambda e: self.hide())
        close.bind("<Enter>", lambda e: close.config(fg=FG))
        close.bind("<Leave>", lambda e: close.config(fg=MUTED))
        col = RARITY_COLOR.get(hdr["rarity"], FG)
        self._lbl(top, hdr["name"], fg=col, size=14, bold=True, anchor="w", justify="left",
                  wraplength=POPUP_W - 40).pack(fill="x")
        if hdr["sub"]:
            self._lbl(top, hdr["sub"], fg=MUTED, size=9, anchor="w").pack(fill="x")
        if hdr["pills"]:
            pr = tk.Frame(body, bg=BG)
            pr.pack(fill="x", pady=(6, 0))
            for text, kind in hdr["pills"]:
                self._pill(pr, text, kind).pack(side="left", padx=(0, 5))
        # stats strip
        strip = pc.stats_strip()
        if strip:
            card = tk.Frame(body, bg=BG2, padx=10, pady=5, highlightthickness=1, highlightbackground=BORDER)
            card.pack(fill="x", pady=(8, 0))
            for k, v in strip:
                cell = tk.Frame(card, bg=BG2)
                cell.pack(side="left", padx=(0, 16))
                self._lbl(cell, k, fg=MUTED, bg=BG2, size=8, anchor="w").pack(anchor="w")
                self._lbl(cell, v, fg=GOLD if k == "DPS" else FG, bg=BG2, size=11, bold=True).pack(anchor="w")
        # hero + table (dynamic)
        self.hero = tk.Frame(body, bg=BG2, padx=12, pady=9, highlightthickness=1, highlightbackground=BORDER)
        self.hero.pack(fill="x", pady=(8, 0))
        self.table = tk.Frame(body, bg=BG2, highlightthickness=1, highlightbackground=BORDER)
        self.table.pack(fill="x", pady=(6, 0))
        # filter chips + mods (static)
        self.chips = tk.Frame(body, bg=BG)
        self.chips.pack(fill="x", pady=(8, 0))
        self.mods_slot = tk.Frame(body, bg=BG)
        self.mods_slot.pack(fill="x")
        if pc.mods:
            self._build_mods(self.mods_slot)
        self.actions = tk.Frame(body, bg=BG)
        self.actions.pack(fill="x", pady=(9, 0))
        self._lbl(body, "Ctrl+D trên item để soi giá  ·  rê chuột ra / Esc / click ngoài để đóng", fg="#5b6573", size=8,
                  anchor="w").pack(fill="x", pady=(7, 0))
        self._render_all()
        self._place(w)
        self._anim()

    def update(self, pc=None):
        """Called on the UI thread whenever the live result changed."""
        if not self.win or (pc is not None and pc is not self.pc) or self.pc is None:
            return
        if self.pc.mods_dirty:      # Unique roll ranges just arrived: near-max mods were auto-ticked
            self.pc.mods_dirty = False
            self._build_mods(self.mods_slot)
        self._render_all()
        self._fit()
        if self.pc.busy and not self.anim_id:
            self._anim()

    def _render_all(self):
        self._render_hero()
        self._render_table()
        self._render_chips()
        self._render_actions()

    @staticmethod
    def _clear(fr):
        for ch in fr.winfo_children():
            ch.destroy()

    def _render_hero(self):
        pc = self.pc
        v = pc.view()
        self._clear(self.hero)
        row = tk.Frame(self.hero, bg=BG2)
        row.pack(fill="x")
        left = tk.Frame(row, bg=BG2)
        left.pack(side="left", fill="y")
        main = v["main"]
        col = GOLD if v["source"] == "live" else (CYAN if "Div" in main else FG)
        if main == "—":
            col = MUTED
        if v.get("cx"):
            self._lbl(left, "Giá mỗi cái (Currency Exchange)", fg=MUTED, bg=BG2, size=8, anchor="w").pack(anchor="w")
            col = GOLD if main != "—" else MUTED
        self._lbl(left, main, fg=col, bg=BG2, size=26, bold=True, anchor="w").pack(anchor="w")
        if v.get("cx"):
            if v.get("conv"):
                self._lbl(left, v["conv"], fg=MUTED, bg=BG2, size=11, anchor="w").pack(anchor="w")
            elif v["sub"]:
                self._lbl(left, "≈ " + v["sub"], fg=MUTED, bg=BG2, size=11, anchor="w").pack(anchor="w")
            for ln in v.get("lines") or []:
                self._lbl(left, ln, fg=CYAN, bg=BG2, size=10, anchor="w").pack(anchor="w")
        elif v["sub"]:
            self._lbl(left, "≈ " + v["sub"], fg=MUTED, bg=BG2, size=11, anchor="w").pack(anchor="w")
        if v.get("stack"):
            s = v["stack"]
            self._lbl(left, "Stack ×%d = %s  (%s)" % (s["n"], s["main"], s["sub"]) if s["sub"] else "Stack ×%d = %s" % (s["n"], s["main"]),
                      fg=FG, bg=BG2, size=10, bold=True, anchor="w").pack(anchor="w", pady=(3, 0))
        right = tk.Frame(row, bg=BG2)
        right.pack(side="right", fill="y", anchor="n")
        self.src_pill = None
        if v.get("cx"):
            self.src_pill = self._pill(right, v.get("badge") or "Currency Exchange", "amber" if v["main"] == "—" else "green")
        elif v["pending"]:
            self.src_pill = self._pill(right, "Đang soi live", "mute")
        elif v["error"]:
            self.src_pill = self._pill(right, "Live lỗi", "red")
        else:
            txt, kind = {"live": ("Live Trade2", "green"), "ninja": ("poe.ninja", "blue"), "ref": ("Tham khảo", "amber")
                         }.get(v["source"], ("Chưa có giá", "mute"))
            self.src_pill = self._pill(right, txt, kind)
        self.src_pill.pack(anchor="e")
        if v.get("cx"):
            if v.get("info"):
                self._lbl(right, v["info"], fg=MUTED, bg=BG2, size=8, justify="right", wraplength=230).pack(anchor="e", pady=(5, 0))
        elif v["listings_total"] is not None:
            self._lbl(right, "%s đang bán" % "{:,}".format(v["listings_total"]), fg=FG, bg=BG2, size=11, bold=True).pack(anchor="e", pady=(5, 0))
        if v["range"]:
            self._lbl(right, v["range"], fg=MUTED, bg=BG2, size=9).pack(anchor="e")
        if v.get("live_low"):
            from pricecheck import split_price
            self._lbl(right, "Live rẻ nhất %s" % split_price(pc.prices, v["live_low"])[0], fg=MUTED, bg=BG2, size=9).pack(anchor="e")
        extra = v["note"] or (("⚠ " + v["error"]) if v["error"] else "")
        if extra:
            self._lbl(self.hero, extra, fg=RED if v["error"] else MUTED, bg=BG2, size=8, anchor="w", justify="left",
                      wraplength=POPUP_W - 30).pack(anchor="w", fill="x", pady=(4, 0))

    def _render_table(self):
        pc = self.pc
        v = pc.view()
        self._clear(self.table)
        rows = v["rows"]
        if v.get("cx") and not rows:
            self.table.config(highlightthickness=0)
            return
        if not rows:
            self.table.config(highlightthickness=0)
            if v["pending"] or v["error"] or v["listings_total"] == 0:
                self.table.config(highlightthickness=1)
                msg = "Đang lấy listing từ trade2…" if v["pending"] else ("Không có listing khớp." if v["listings_total"] == 0 else "Chưa lấy được listing.")
                self._lbl(self.table, msg, fg=MUTED, bg=BG2, size=9, pady=7).pack()
            return
        self.table.config(highlightthickness=1)
        grid = tk.Frame(self.table, bg=BG2)
        grid.pack(fill="x")
        widths = (170, 150, 70, 110)
        for c, wd in enumerate(widths):
            grid.columnconfigure(c, minsize=wd, weight=1 if c == 1 else 0)
        for c, t in enumerate(("Giá", "iLvl / Trạng thái", "Đăng", "Loại")):
            self._lbl(grid, t.upper(), fg="#6e7681", bg=BG2, size=7, bold=True, anchor="w").grid(row=0, column=c, sticky="w", padx=(10 if c == 0 else 4, 4), pady=(5, 2))
        for i, r in enumerate(rows[:9], start=1):
            bg = BG2 if i % 2 else BG3
            cell0 = tk.Frame(grid, bg=bg)
            cell0.grid(row=i, column=0, sticky="nsew")
            pcol = CYAN if r["price_currency"] in ("divine", "mirror") else GOLD
            self._lbl(cell0, r["price_text"], fg=pcol, bg=bg, size=10, bold=True, anchor="w").pack(side="left", padx=(10, 4), pady=3)
            if r["ex_text"]:
                self._lbl(cell0, r["ex_text"], fg=MUTED, bg=bg, size=8).pack(side="left")
            st = tk.Frame(grid, bg=bg)
            st.grid(row=i, column=1, sticky="nsew")
            self._lbl(st, r["state"], fg=FG, bg=bg, size=9, anchor="w").pack(side="left", padx=4)
            if r.get("corrupted"):
                self._lbl(st, "Corrupted", fg="#ff7b72", bg=bg, size=8, bold=True).pack(side="left", padx=2)
            self._lbl(grid, r["indexed"], fg=MUTED, bg=bg, size=9, anchor="w").grid(row=i, column=2, sticky="nsew", padx=4)
            self._lbl(grid, r["kind"], fg=GREEN if r["kind"].startswith("⚡") else MUTED, bg=bg, size=9, bold=r["kind"].startswith("⚡"),
                      anchor="w").grid(row=i, column=3, sticky="nsew", padx=4)

    def _chip(self, text, on, cmd):
        fg, bg = (GOLD, "#3a2f12") if on else (MUTED, BG3)
        c = tk.Label(self.chips, text=text, fg=fg, bg=bg, font=(FONT, 8, "bold"), padx=8, pady=2, cursor="hand2")
        c.bind("<Button-1>", lambda e: cmd())
        c.pack(side="left", padx=(0, 6))

    def _render_chips(self):
        pc = self.pc
        self._clear(self.chips)
        if pc.mode in ("currency",) or getattr(pc, "cx_active", False):
            return
        o = pc.opts
        self._chip("Corrupted: %s" % {"no": "Không", "yes": "Có", "any": "Bất kỳ"}[o["corrupted"]], o["corrupted"] != "any",
                   lambda: self._opt("corrupted"))
        if pc.mode == "normal":
            # v1.3.7: fixed criteria, shown but not toggleable
            for t in ("Base: %s" % pc.normal_base(), "Rarity: Normal"):
                c = tk.Label(self.chips, text=t, fg=GOLD, bg="#3a2f12", font=(FONT, 8, "bold"), padx=8, pady=2)
                c.pack(side="left", padx=(0, 6))
        if pc.mode in ("rare", "waystone", "other", "normal") and o["ilvl_min"]:
            self._chip("iLvl ≥ %d" % o["ilvl_min"], o["ilvl_on"], lambda: self._opt("ilvl_on"))
        if pc.mode == "rare":
            self._chip("Base: %s" % pc.item["base"], o["base_on"], lambda: self._opt("base_on"))

    def _opt(self, key):
        if not self.pc:
            return
        if key == "corrupted":
            self.pc.cycle_corrupted()
        else:
            self.pc.toggle_opt(key)
        self._render_chips()
        self._render_actions()
        self._schedule_requery()

    def _render_actions(self):
        pc = self.pc
        self._clear(self.actions)
        busy = pc.busy
        if getattr(pc, "cx_active", False):
            self._btn(self.actions, "🔎 Search Trade", self._cx_trade).pack(side="left", padx=(0, 6))
            self._btn(self.actions, "Mở Trade ↗", self._open_trade).pack(side="left")
            return
        if pc.mods or pc.mode != "currency":
            n = pc.checked_count()
            label = "⟳ Đang tìm…" if busy else ("🔎 Tìm theo mod (%d)%s" % (n, " •" if pc.changed else "") if pc.mods else "🔎 Tìm lại")
            b = self._btn(self.actions, label, lambda: self._search(False), primary=pc.changed and not busy)
            b.pack(side="left", padx=(0, 6))
        self._btn(self.actions, "Làm mới", lambda: self._search(True)).pack(side="left", padx=(0, 6))
        self._btn(self.actions, "Mở Trade ↗", self._open_trade).pack(side="left")

    def _cx_trade(self):
        pc = self.pc
        if not pc:
            return
        pc.request_trade()
        self._render_all()
        self._fit()

    def _search(self, force):
        pc = self.pc
        if not pc:
            return
        if self.req_id:
            try:
                self.root.after_cancel(self.req_id)
            except Exception:
                pass
            self.req_id = None
        if pc.busy:
            self._schedule_requery()
            return
        pc.start_live(force=force)

    def _schedule_requery(self):
        if self.req_id:
            try:
                self.root.after_cancel(self.req_id)
            except Exception:
                pass
        self.req_id = self.root.after(self.REQUERY_MS, self._requery)

    def _requery(self):
        self.req_id = None
        pc = self.pc
        if not pc or not self.win:
            return
        if pc.busy:
            self.req_id = self.root.after(800, self._requery)
        elif pc.changed:
            # v1.3.7: while GGG rate-limits us, don't auto-fire (it would only extend the lockout); keep the "changed" mark
            try:
                if pc.prices.live_blocked_for() > 0:
                    return
            except Exception:
                pass
            pc.start_live(force=False)

    def _open_trade(self):
        pc = self.pc
        if not pc:
            return
        try:
            webbrowser.open(pc.trade_url())
        except Exception as e:
            from common import log
            log.warning("open trade: %s", e)

    def _anim(self):
        self.anim_id = None
        pc = self.pc
        if not self.win or not pc or not pc.busy:
            return
        n = int(time.monotonic() * 2.5) % 4
        try:
            if self.src_pill is not None and self.src_pill.winfo_exists():
                self.src_pill.config(text="Đang soi live" + "." * n)
        except Exception:
            pass
        self.anim_id = self.root.after(350, self._anim)

    # ------------------------------------------------------------------ mod filter list
    def _build_mods(self, body):
        pc = self.pc
        self._clear(body)
        self.mod_vars = []
        card = tk.Frame(body, bg=BG2, highlightthickness=1, highlightbackground=BORDER)
        card.pack(fill="x", pady=(8, 0))
        head = tk.Frame(card, bg=BG2)
        head.pack(fill="x", padx=10, pady=(5, 2))
        self._lbl(head, "LỌC THEO MOD", fg="#6e7681", bg=BG2, size=7, bold=True).pack(side="left")
        self._lbl(head, "tick mod để lọc · Unique: roll cao tự tick", fg="#5b6573", bg=BG2, size=8).pack(side="right")
        holder = tk.Frame(card, bg=BG2)
        holder.pack(fill="x", padx=2, pady=(0, 4))
        canvas = tk.Canvas(holder, bg=BG2, highlightthickness=0, bd=0, width=POPUP_W - 10, height=10)
        inner = tk.Frame(canvas, bg=BG2)
        canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.pack(fill="x")
        for m in pc.mods:
            row = tk.Frame(inner, bg=BG2)
            row.pack(fill="x", anchor="w")
            tag = {"implicit": "  (implicit)", "rune": "  (rune)", "enchant": "  (enchant)"}.get(m["kind"], "")
            if m["stat_id"]:
                var = tk.BooleanVar(value=bool(m["checked"]))
                self.mod_vars.append(var)
                cb = tk.Checkbutton(row, text=m["text"] + tag, variable=var, fg=FG if m["kind"] == "explicit" else MUTED,
                                    bg=BG2, selectcolor=BG, activebackground=BG2, activeforeground=GOLD, anchor="w",
                                    justify="left", font=(FONT, 9), bd=0, highlightthickness=0, cursor="hand2",
                                    wraplength=POPUP_W - 90,
                                    command=lambda i=m["i"], v=var: self._mod_toggled(i, v))
                cb.pack(side="left", padx=(6, 0))
                rl = m.get("roll")
                if rl:
                    txt, col = (("MAX", GOLD) if rl["max"] else
                                ("%d%%" % rl["pct"], "#7ee787" if rl["near"] else "#6e7681"))
                    self._lbl(row, txt, fg=col, bg=BG2, size=8, bold=bool(rl["near"])).pack(side="right", padx=(0, 8))
                if m["min"] is not None:
                    self._lbl(row, "≥ %g" % m["min"], fg=MUTED, bg=BG2, size=8).pack(side="right", padx=8)
            else:
                self._lbl(row, "·  " + m["text"] + tag, fg="#5b6573", bg=BG2, size=9, anchor="w", justify="left",
                          wraplength=POPUP_W - 60).pack(side="left", padx=(10, 0), pady=1)
        inner.update_idletasks()
        h = inner.winfo_reqheight()
        canvas.config(scrollregion=(0, 0, POPUP_W - 10, h), height=min(h, 150))

        def wheel(e):
            if h > 150:
                canvas.yview_scroll(int(-e.delta / 120) or (-1 if e.delta > 0 else 1), "units")
        for wd in [canvas, inner] + list(inner.winfo_children()) + [c for r in inner.winfo_children() for c in r.winfo_children()]:
            wd.bind("<MouseWheel>", wheel)

    def _mod_toggled(self, i, var):
        if not self.pc:
            return
        self.pc.toggle_mod(i, var.get())
        self._render_actions()
        self._schedule_requery()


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
