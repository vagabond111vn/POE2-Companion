"""Market prices beside the rows of the in-game "Runeshape Combinations" list.

Every 0.4 s while PoE 2 is in front: take a picture of the place where the list opens -> if the parchment rows are there,
read them with the OCR built into Windows -> look the names up in the prices the app already has -> write the result to the
right of the list. All prices are fetched in the background, also those of cut gems (gemprice.py). Nothing to install or adjust; nothing is sent to the game.
"""
import difflib, re, sys, threading
from common import log
from gemprice import GemPrices
import winutil

IS_WIN = sys.platform == "win32"
POLL_S = 0.4
# Where the list is, in units of the game's client height, x from the left edge of the interface. Measured at 3440x1361.
ROWS = (0.046, 0.135, 0.506, 0.645)     # left, top, right, bottom
TEXT_RIGHT = 0.496                      # every row's text ends here
ROW_H = 0.0437
LABEL_X = 0.512
MAX_ASPECT = 2.4                        # on wider windows the game puts black bars at both sides

GEM = re.compile(r"^(?:skill|support)(?: level (\d+))? (.+)$")
RANDOM = re.compile(r"^(?:rare )?unique \w|^random ")
QTY = re.compile(r"(?:^|\s)([\dlio]{1,3}) ?x (.+)$")


def ui_left(w, h):
    return max(0.0, (w - MAX_ASPECT * h) / 2)


def rows_rect(w, h):
    left = ui_left(w, h)
    return tuple(int(v) for v in (left + ROWS[0] * h, ROWS[1] * h, left + ROWS[2] * h, ROWS[3] * h))


def small(img):
    """Tiny picture of the right half of the rows (text, no runes): enough to see whether the list is open or has changed."""
    w, h = img.size
    return img.crop((int(w * 0.45), 0, int(w * 0.97), h)).convert("RGB").resize((40, 90), 4)     # 4 = BOX (average)


def looks_open(thumb):
    px = thumb.tobytes()
    hit = sum(1 for r, g, b in zip(px[0::3], px[1::3], px[2::3]) if r > 125 and r >= g >= b and 8 < r - b < 75)
    return hit > 0.045 * len(px) / 3     # one row covers about 7 %


def same(a, b):
    """False as soon as the text of a single row differs."""
    return sum(1 for i, j in zip(a.tobytes(), b.tobytes()) if abs(i - j) > 10) < 6


def norm(s):
    s = s.lower().replace("\u2019", "'").replace("\u2018", "'").replace("`", "'").replace("×", "x")
    s = re.sub(r"[^a-z0-9' ]+", " ", s)
    s = re.sub(r"\blevel ([\dlioz]+)", lambda m: "level " + _digits(m.group(1)), s)
    return re.sub(r"\s+", " ", s).strip()


def _digits(s):
    return s.translate(str.maketrans("lioz", "1102"))


def closest(text, names):
    """The one name that `text` is a slightly misread copy of, or None."""
    for k in difflib.get_close_matches(text, names, n=1, cutoff=0.88):
        if re.findall(r"level \d+", text) == re.findall(r"level \d+", k):     # Level 19 is not Level 20
            return k


class Names:
    """Finds what an OCR line stands for."""

    def __init__(self, items, gems=()):
        self.items = {norm(n): n for n in items}
        self.gems = {norm(n): n for n in gems}

    def find(self, text):
        """{"kind", "name", "qty", "level"} or None when the line is not a reward at all.
        kind: item (has a market price) | gem | pile (of Verisium) | random | unknown"""
        t, qty = norm(text), 1
        m = QTY.search(t)
        if m:
            qty, t = int(_digits(m.group(1))) or 1, m.group(2)
        hit = lambda kind, name=None, level=None: {"kind": kind, "name": name, "qty": qty, "level": level}
        words, tails = t.split(), [t]
        if not m:       # the rune pictures left of the text can be read as stray letters: also try without those
            while len(words) > 1 and len(words[0]) <= 3:
                words.pop(0)
                tails.append(" ".join(words))
        for s in tails:
            if s in self.items:
                return hit("item", self.items[s])
        for s in tails:
            g = GEM.match(s)
            if g:
                k = g.group(2) if g.group(2) in self.gems else closest(g.group(2), self.gems)
                return hit("gem", self.gems.get(k), int(g.group(1)) if g.group(1) else None)
            if s == "verisium pile":
                return hit("pile", "Verisium")
            if RANDOM.search(s):
                return hit("random")
        for s in tails:
            k = closest(s, self.items)
            if k:
                return hit("item", self.items[k])
        return hit("unknown") if m else None


def text_rows(words, h):
    """OCR words [(text, x0, y0, x1, y1)] -> [(text, centre y, right edge)] from top to bottom."""
    rows = []
    for w in sorted(words, key=lambda w: w[2] + w[4]):
        y = (w[2] + w[4]) / 2
        if rows and abs(y - rows[-1][0]) < ROW_H * h * 0.4:
            rows[-1][1].append(w)
        else:
            rows.append([y, [w]])
    out = []
    for _, ws in rows:
        ws.sort(key=lambda w: w[1])
        last = ws[-1]
        out.append((" ".join(w[0] for w in ws), (last[2] + last[4]) / 2, last[3]))
    return out


def read_rows(words, names, w, h):
    """words in client coordinates -> [{"text", "y", + what Names.find gives}]; [] when this is not the Runeshape list."""
    right, out = ui_left(w, h) + TEXT_RIGHT * h, []
    for text, y, x1 in text_rows(words, h):
        hit = names.find(text) if abs(x1 - right) <= 0.015 * h else None
        if hit:
            out.append({"text": text, "y": y, **hit})
    return out if any(r["kind"] != "unknown" for r in out) else []


class Ocr:
    """Windows' own text recognition (Windows.Media.Ocr)."""

    def __init__(self):
        from winrt.windows.globalization import Language
        from winrt.windows.media.ocr import OcrEngine
        en = Language("en-US")
        self.engine = (OcrEngine.try_create_from_language(en) if OcrEngine.is_language_supported(en)
                       else OcrEngine.try_create_from_user_profile_languages())
        if not self.engine:
            raise RuntimeError("Windows chưa có gói nhận dạng chữ (OCR). Cài tiếng Anh trong Settings → Time & language → Language")

    def words(self, img, scale, dx, dy):
        from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
        g = img.convert("L").resize((round(img.width * scale), round(img.height * scale)), 1)     # 1 = LANCZOS
        res = self.engine.recognize_async(SoftwareBitmap.create_copy_from_buffer(g.tobytes(), BitmapPixelFormat.GRAY8, g.width, g.height)).get()
        out = []
        for line in res.lines:
            for w in line.words:
                r = w.bounding_rect
                out.append((w.text, r.x / scale + dx, r.y / scale + dy, (r.x + r.width) / scale + dx, (r.y + r.height) / scale + dy))
        return out


class Runeshape:
    def __init__(self, app, labels):
        self.app, self.labels = app, labels
        self.state, self.error, self.rows = "waiting", None, []
        self.gems = GemPrices(app.prices)
        self._stop = threading.Event()
        self._names = (None, None)
        self._ocr = None

    def enabled(self):
        return bool(self.app.store.config.get("runeshape_overlay", True))

    def start(self):
        if IS_WIN:
            self.gems.start(lambda: max(3600, 60 * self.app.store.config["price_interval_min"]) if self.enabled() else None)
            threading.Thread(target=self._loop, daemon=True, name="Runeshape").start()
        else:
            self.state = "unsupported"

    def stop(self):
        self._stop.set()
        self.gems.stop()

    def status(self):
        return {"enabled": self.enabled(), "gems": [dict(g, label="~" + self.fmt(g["ex"]) if g["ex"] else "chưa ai rao" if g["t"] else "chưa có giá")
                                                    for g in self.gems.rows()], "state": self.state if self.enabled() else "off", "error": self.error,
                "rows": [{k: r.get(k) for k in ("text", "label", "ex", "url")} for r in self.rows]}

    def names(self):
        p = self.app.prices
        if not p.gems:
            p.ensure_trade2_types()
        key = (p.data.get("league"), p.data.get("updated"), len(p.gems))
        if self._names[0] != key:
            self._names = (key, Names(list(p.data["items"]), p.gems))
        return self._names[1]

    def fmt(self, ex):
        d = self.app.prices.data.get("divine_ex")
        if d and ex >= 0.95 * d:
            return "%.1f Div" % (ex / d)
        return "%g Ex" % (round(ex) if ex >= 100 else round(ex, 1) if ex >= 1 else round(ex, 2 if ex >= 0.1 else 3))

    def priced(self, rows):
        """Adds "ex" (value of the row or None), "label" (what the player sees) and "best"."""
        out = []
        for r in rows:
            r = dict(r, ex=None, url=None, sure=True)
            it = self.app.prices.lookup_item(r["name"]) if r["kind"] in ("item", "pile") else None
            if r["kind"] == "item" and it and it.get("ex"):
                r["ex"] = it["ex"] * r["qty"]
                r["label"] = self.fmt(r["ex"])
            elif r["kind"] == "pile" and it and it.get("ex"):
                r["label"] = self.fmt(it["ex"]) + "/cái"
            elif r["kind"] == "gem":
                g = self.gems.get(r["name"], r["level"]) if r["name"] else None
                if not g:
                    r["label"] = "chưa có giá"
                else:
                    r["url"] = g["url"]
                    if g["ex"]:
                        r["ex"], r["sure"] = g["ex"] * r["qty"], g["n"] >= 3      # one or two dreamers are not a price
                        r["label"] = "~%s" % self.fmt(r["ex"])
                    else:
                        r["label"] = "chưa ai rao"
            else:
                r["label"] = "ngẫu nhiên" if r["kind"] == "random" else "chưa có giá"
            out.append(r)
        top = max((r["ex"] for r in out if r["ex"] and r["sure"]), default=None)
        for r in out:
            r["best"] = bool(top) and r["ex"] == top and r["sure"]
        return out

    def words(self, img, h, dx, dy):
        return self._ocr.words(img, max(1.0, 2000 / h), dx, dy)      # small text is read badly

    def _hide(self):
        if self.state == "open":
            self.app.ui(self.labels.hide)
        self.state = "waiting"

    def _loop(self):
        import ctypes
        from PIL import ImageGrab
        ctypes.windll.ole32.CoInitializeEx(None, 0)      # this thread uses the Windows OCR objects
        seen, pause, found = None, POLL_S, []
        while not self._stop.wait(pause):
            pause = POLL_S
            try:
                rect = winutil.game_client_rect() if self.enabled() and winutil.game_focused() else None
                if not rect:
                    self._hide()
                    seen = None
                    continue
                self._ocr = self._ocr or Ocr()
                x, y, w, h = rect
                x0, y0, x1, y1 = rows_rect(w, h)
                img = ImageGrab.grab(bbox=(x + x0, y + y0, x + x1, y + y1), all_screens=True)
                thumb = small(img)
                if not looks_open(thumb):
                    self._hide()
                    seen = None
                    continue
                key = (rect, self.names())
                if not (seen and seen[0] == key and same(seen[1], thumb)):
                    found = read_rows(self.words(img, h, x0, y0), key[1], w, h)
                    seen, shown = (key, thumb), None
                    self.error = None
                if not found:
                    self._hide()
                    pause = 1.2         # bright ground, not the list: no need to look at every frame
                    continue
                if shown != self.gems.version:      # new list, or the price of one of its gems has arrived
                    shown = self.gems.version
                    rows = self.priced(found)
                    if [r["label"] for r in rows] != [r["label"] for r in self.rows]:
                        log.info("Runeshape: %s", " | ".join("%s = %s" % (r["text"], r["label"]) for r in rows))
                    self.rows, self.state = rows, "open"
                    self.app.ui(self.labels.show, rows, (x + int(ui_left(w, h) + LABEL_X * h), y, h),
                                self.app.store.config["runeshape_text_pct"])
            except Exception as e:
                if str(e) != self.error:
                    log.exception("Runeshape: %s", e)
                self._hide()
                self.error, seen, pause = str(e), None, 5
