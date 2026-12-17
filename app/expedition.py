"""v1.4.0: Expedition "Runeshape Combinations" automatic price overlay.

When the player clicks a Verisium Remnant, PoE 2 opens the Runeshape Combinations list (one row per recipe: reward +
the runes it inscribes). This module notices that list on screen and shows the market price of every reward next to
its row, with the best pick highlighted - no hotkey, nothing to press.

How (ToS-safe, read-only):
  * only while PoE 2 is the foreground window and the feature is on (config "expedition_overlay");
  * the game window is screenshotted (PIL.ImageGrab) and read with the built-in Windows OCR engine
    (Windows.Media.Ocr through a persistent, hidden PowerShell helper - no extra install); our own overlay window is
    excluded from screen capture so it never feeds back into the OCR;
  * a scan runs shortly after a left click in game (that is how a Remnant is opened; max one full-window scan per
    FULL_MIN_GAP_S) plus a slow idle full scan; once the list was found, its learned position is checked first (small
    crop) and, while the list is open, only that region is re-read every expedition_poll_ms;
  * reward rows are matched (fuzzy, OCR-error tolerant) against the full Runeshape reward list + every priced item, then
    priced from the Currency Exchange index / poe.ninja / poe2scout snapshot already cached by PriceBook
    (no extra web requests, no trade2 calls). Nothing is ever sent to the game.
"""
import difflib, json, os, queue, re, subprocess, sys, threading, time, unicodedata
from common import CACHE_DIR, log

IS_WIN = sys.platform == "win32"
OCR_TIMEOUT_S = 6.0
OCR_SCALE = 1.5
FULL_MIN_GAP_S = 2.0        # at most one click-triggered full-window OCR per 2 s
IDLE_SCAN_S = 6.0           # background full scan while PoE 2 is focused and no list is open
CLICK_DELAYS = (0.45, 1.1)  # after a left click: scans of the learned list position (+ one full scan)
MISS_CLOSE = 2              # consecutive scans without the list -> overlay hidden
MATCH_CUTOFF = 0.82
HEADER_WORDS = ("runeshape combinations", "runeshape combination", "runeshapes")
LAST_PNG = os.path.join(CACHE_DIR, "exp_last_panel.png")
SCAN_PNG = os.path.join(CACHE_DIR, "exp_scan.png")
_scan_seq = 0
PS1_PATH = os.path.join(CACHE_DIR, "ocr_win.ps1")
# rewards that have no single market price
UNPRICEABLE = {"rare unique item": "Unique ngẫu nhiên", "very rare unique item": "Unique hiếm ngẫu nhiên",
               "random currency": "Currency ngẫu nhiên"}
GENERIC_UNIQUES = tuple("Unique " + c for c in (
    "Body Armour", "Boots", "Gloves", "Helmet", "Amulet", "Belt", "Bow", "Crossbow", "Focus", "Jewellery",
    "One Hand Mace", "Quarterstaff", "Quiver", "Ring", "Sceptre", "Shield", "Spear", "Staff", "Sword",
    "Talisman", "Two Hand Mace", "Wand"))
UNPRICEABLE.update({n.lower(): "Unique ngẫu nhiên" for n in GENERIC_UNIQUES})

# All Runeshape Combination rewards (PoE 2 1.0: game8 + poe2db lists, 13 Dec 2026). Quantity is parsed separately.
REWARDS = GENERIC_UNIQUES + (
    "Adaptive Alloy",
    "Adept Rune",
    "Aldur's Legacy",
    "Aldur's Saga",
    "Ancient Rune of Animosity",
    "Ancient Rune of Control",
    "Ancient Rune of Decay",
    "Ancient Rune of Detonation",
    "Ancient Rune of Discovery",
    "Ancient Rune of Dueling",
    "Ancient Rune of Prowess",
    "Ancient Rune of Retaliation",
    "Ancient Rune of Shattering",
    "Ancient Rune of Splinters",
    "Ancient Rune of the Horde",
    "Ancient Rune of the Titan",
    "Animus Exchange (Level 20)",
    "Animus Splinters (Level 20)",
    "Arcanist's Etcher",
    "Armourer's Scrap",
    "Artificer's Orb",
    "Astrid's Creativity",
    "Betrayal of Aldur",
    "Bitter Dead (Level 20)",
    "Blacksmith's Whetstone",
    "Blazing Flux",
    "Body Rune",
    "Breath of Aldur",
    "Cadigan's Epiphany",
    "Celestial Alloy",
    "Chaos Orb",
    "Charging Rune",
    "Chilling Flux",
    "Conductive Runes (Level 20)",
    "Countess Seske's Rune of Archery",
    "Courtesan Mannan's Rune of Cruelty",
    "Crackling Flux",
    "Craiceann's Rune of Recovery",
    "Craiceann's Rune of Warding",
    "Cyclonic Alloy",
    "Desert Rune",
    "Detonate Living (Level 20)",
    "Divine Orb",
    "Eternal March (Level 20)",
    "Exalted Orb",
    "Expansive Alloy",
    "Explosive Transmutation (Level 20)",
    "Farrul's Rune of Grace",
    "Farrul's Rune of the Chase",
    "Farrul's Rune of the Hunt",
    "Fenumus' Rune of Agony",
    "Fenumus' Rune of Draining",
    "Fenumus' Rune of Spinning",
    "Fragments Of The Past (Level 20)",
    "Frostflame Nova (Level 20)",
    "Gemcutter's Prism",
    "Glacial Rune",
    "Glassblower's Bauble",
    "Greater Adept Rune",
    "Greater Body Rune",
    "Greater Chaos Orb",
    "Greater Charging Rune",
    "Greater Desert Rune",
    "Greater Exalted Orb",
    "Greater Glacial Rune",
    "Greater Inspiration Rune",
    "Greater Iron Rune",
    "Greater Jeweller's Orb",
    "Greater Mind Rune",
    "Greater Orb of Augmentation",
    "Greater Orb of Transmutation",
    "Greater Rebirth Rune",
    "Greater Regal Orb",
    "Greater Resolve Rune",
    "Greater Robust Rune",
    "Greater Stone Rune",
    "Greater Storm Rune",
    "Greater Vision Rune",
    "Greater Ward Rune",
    "Grim Pillars (Level 20)",
    "Hedgewitch Assandra's Rune of Wisdom",
    "Hinekora's Lock",
    "Hollow Shell (Level 20)",
    "Inspiration Rune",
    "Ire of Aldur",
    "Iron Rune",
    "Katla's Gloom",
    "Kolr's Hunt",
    "Krillson's Bay Key",
    "Lady Hestra's Rune of Winter",
    "Lesser Adept Rune",
    "Lesser Body Rune",
    "Lesser Charging Rune",
    "Lesser Desert Rune",
    "Lesser Glacial Rune",
    "Lesser Inspiration Rune",
    "Lesser Iron Rune",
    "Lesser Jeweller's Orb",
    "Lesser Mind Rune",
    "Lesser Rebirth Rune",
    "Lesser Resolve Rune",
    "Lesser Robust Rune",
    "Lesser Stone Rune",
    "Lesser Storm Rune",
    "Lesser Vision Rune",
    "Lesser Ward Rune",
    "Leylines (Level 20)",
    "Masterwork Rune",
    "Medved's Boon",
    "Medved's Saga",
    "Medved's Tending",
    "Mind Rune",
    "Mirror of Kalandra",
    "Mystic Alloy",
    "Olroth's Boon",
    "Olroth's Saga",
    "Orb of Alchemy",
    "Orb of Annulment",
    "Orb of Augmentation",
    "Orb of Chance",
    "Orb of Transmutation",
    "Passion of Aldur",
    "Perfect Chaos Orb",
    "Perfect Exalted Orb",
    "Perfect Flux",
    "Perfect Jeweller's Orb",
    "Perfect Orb of Augmentation",
    "Perfect Orb of Transmutation",
    "Perfect Regal Orb",
    "Powered by Verisium (Level 20)",
    "Prismatic Alloy",
    "Protective Alloy",
    "Rain of Blades (Level 20)",
    "Random Currency",
    "Rare Unique Item",
    "Rebirth Rune",
    "Regal Orb",
    "Remnants of Kalguur (Level 20)",
    "Repulsion (Level 20)",
    "Resolve Rune",
    "Robust Rune",
    "Rune of Accumulation",
    "Rune of Acrobatics",
    "Rune of Confrontation",
    "Rune of Consistency",
    "Rune of Culmination",
    "Rune of Vital Flame",
    "Rune of Vitality",
    "Rune of the Blossom",
    "Rune of the Hunt",
    "Rune of the Prism",
    "Runic Alloy",
    "Runic Reprieve (Level 20)",
    "Saqawal's Rune of Erosion",
    "Saqawal's Rune of Memory",
    "Saqawal's Rune of the Sky",
    "Serle's Triumph",
    "Skyfall (Level 20)",
    "Sovereign Alloy",
    "Stone Rune",
    "Storm Rune",
    "Thane Girt's Rune of Wildness",
    "Thane Grannell's Rune of Mastery",
    "Thane Leld's Rune of Spring",
    "Thane Myrk's Rune of Summer",
    "Thaumaturgic Flux (Level 10)",
    "Thaumaturgic Flux (Level 11)",
    "Thaumaturgic Flux (Level 12)",
    "Thaumaturgic Flux (Level 13)",
    "Thaumaturgic Flux (Level 14)",
    "Thaumaturgic Flux (Level 15)",
    "Thaumaturgic Flux (Level 16)",
    "Thaumaturgic Flux (Level 17)",
    "Thaumaturgic Flux (Level 18)",
    "Thaumaturgic Flux (Level 19)",
    "Thaumaturgic Flux (Level 20)",
    "Thaumaturgic Flux (Level 5)",
    "Thaumaturgic Flux (Level 6)",
    "Thaumaturgic Flux (Level 7)",
    "Thaumaturgic Flux (Level 8)",
    "Thaumaturgic Flux (Level 9)",
    "The Greatwolf's Rune of Claws",
    "The Greatwolf's Rune of Willpower",
    "The Runebinder's Alloy",
    "The Runefather's Alloy",
    "Thrud's Might",
    "Transcendent Alloy",
    "Triskelion Cascade (Level 20)",
    "Uhtred's Boon",
    "Uhtred's Saga",
    "Uhtred's Sidereus",
    "Uncut Skill Gem (Level 19)",
    "Uncut Skill Gem (Level 20)",
    "Uncut Spirit Gem (Level 19)",
    "Uncut Spirit Gem (Level 20)",
    "Verisium Manifestations (Level 20)",
    "Very Rare Unique item",
    "Vision Rune",
    "Void Flux",
    "Voltaic Barrier (Level 20)",
    "Vorana's Boon",
    "Vorana's Carnage",
    "Vorana's Saga",
    "Wardbound Minions (Level 20)",
    "Warding Rune of Armature",
    "Warding Rune of Bodyguards",
    "Warding Rune of Courage",
    "Warding Rune of Desperation",
    "Warding Rune of Disintegration",
    "Warding Rune of Equinox",
    "Warding Rune of Hollowing",
    "Warding Rune of Obsession",
    "Warding Rune of Protection",
    "Warding Rune of Reinforcement",
)


OCR_PS1 = r'''# PoE2 Companion v1.4.0 - Windows.Media.Ocr helper (read-only). stdin: one image path per line; stdout: one JSON line each.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
function Out-J($o) { [Console]::Out.WriteLine(($o | ConvertTo-Json -Compress -Depth 5)); [Console]::Out.Flush() }
try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
    $null = [Windows.Storage.FileAccessMode, Windows.Storage, ContentType = WindowsRuntime]
    $null = [Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime]
    $null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
    $null = [Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType = WindowsRuntime]
    $null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
    $null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics, ContentType = WindowsRuntime]
    $null = [Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]
    $asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
    function Await($op, [Type]$t) { $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $null = $task.Wait(-1); $task.Result }
    $lang = New-Object Windows.Globalization.Language 'en-US'
    $engine = $null
    if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($lang)) { $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang) }
    if ($null -eq $engine) { $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }
    if ($null -eq $engine) { throw 'no Windows OCR language installed' }
    $avail = @([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | ForEach-Object { $_.LanguageTag })
    Out-J @{ ready = $true; lang = $engine.RecognizerLanguage.LanguageTag; avail = $avail }
} catch {
    Out-J @{ ready = $false; error = $_.Exception.Message }
    exit 1
}
while ($true) {
    $p = [Console]::In.ReadLine()
    if ($null -eq $p -or $p -eq 'quit') { break }
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $stream = $null
    try {
        $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($p)) ([Windows.Storage.StorageFile])
        $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bmp = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $res = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
        $out = New-Object System.Collections.ArrayList
        foreach ($l in $res.Lines) {
            $x0 = 1e9; $y0 = 1e9; $x1 = -1; $y1 = -1
            foreach ($w in $l.Words) {
                $r = $w.BoundingRect
                if ($r.X -lt $x0) { $x0 = $r.X }; if ($r.Y -lt $y0) { $y0 = $r.Y }
                if ($r.X + $r.Width -gt $x1) { $x1 = $r.X + $r.Width }; if ($r.Y + $r.Height -gt $y1) { $y1 = $r.Y + $r.Height }
            }
            $null = $out.Add(@{ t = $l.Text; b = @([int]$x0, [int]$y0, [int]$x1, [int]$y1) })
        }
        $bmp.Dispose()
        Out-J @{ ok = $true; ms = $sw.ElapsedMilliseconds; lines = @($out) }
    } catch {
        Out-J @{ ok = $false; ms = $sw.ElapsedMilliseconds; error = $_.Exception.Message }
    } finally {
        if ($stream) { $stream.Dispose() }
    }
}
'''


# ------------------------------------------------------------------ text helpers
def norm(s):
    s = (s or "").replace("\u2019", "'").replace("\u2018", "'").replace("\u0060", "'").lower()
    s = "".join(ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch))
    s = re.sub(r"[^a-z0-9' ()]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _num(tok):
    """OCR-tolerant integer: 'l0' -> 10, 'O' -> 0, 'S' -> 5."""
    t = tok.strip().lower().translate(str.maketrans({"l": "1", "i": "1", "|": "1", "o": "0", "s": "5", "z": "2", "b": "8"}))
    return int(t) if t.isdigit() and 0 < int(t) <= 99 else None


QTY_PATTERNS = (
    re.compile(r"^\s*([0-9lioszb|]{1,2})\s*[x×*]\s+(.+)$", re.I),          # 10x Divine Orb / 3 x Chaos Orb
    re.compile(r"^(.+?)\s+[x×*]\s*([0-9lioszb|]{1,2})\s*$", re.I),          # Divine Orb x10
    re.compile(r"^(.+?)\s*\(\s*([0-9lioszb|]{1,2})\s*\)\s*$", re.I),        # Divine Orb (10)  (not "(Level 20)")
    re.compile(r"^\s*([0-9]{1,2})\s+(.+)$"),                                # 10 Divine Orb
)


def split_qty(text):
    t = re.sub(r"\s+", " ", (text or "").strip())
    for i, rx in enumerate(QTY_PATTERNS):
        m = rx.match(t)
        if not m:
            continue
        a, b = m.group(1), m.group(2)
        q_tok, name = (a, b) if i in (0, 3) else (b, a)
        if re.search(r"level\s*$", name, re.I):
            continue
        q = _num(q_tok)
        if q:
            return q, name.strip()
    return 1, t


class Matcher:
    """Fuzzy reward-name matcher: Runeshape reward list + all priced item names (OCR noise tolerant)."""
    def __init__(self, extra=()):
        self.names = {}
        for n in list(REWARDS) + [x for x in extra if x]:
            self.names.setdefault(norm(n), n)
        self.keys = list(self.names)
        self._cache = {}

    def match(self, text):
        k = norm(text)
        if len(k) < 4:
            return None, 0.0
        if k in self._cache:
            return self._cache[k]
        if k in self.names:
            r = (self.names[k], 1.0)
        else:
            best = difflib.get_close_matches(k, self.keys, n=1, cutoff=MATCH_CUTOFF)
            r = (self.names[best[0]], round(difflib.SequenceMatcher(None, k, best[0]).ratio(), 3)) if best else (None, 0.0)
        if len(self._cache) > 4000:
            self._cache.clear()
        self._cache[k] = r
        return r


def is_header(text):
    k = norm(text)
    words = k.split()
    if not words or len(k) > 36 or len(words) > 4:
        return False
    if difflib.SequenceMatcher(None, words[0], "runeshape").ratio() >= 0.75:
        return True
    if len(words) >= 2 and words[0] == "rune" and difflib.SequenceMatcher(None, words[1], "shape").ratio() >= 0.75:
        return True
    return any(difflib.SequenceMatcher(None, k, h).ratio() >= 0.72 for h in HEADER_WORDS)


def price_reward(prices, name, qty):
    """Unit + total price (Exalted) of a reward from the cached market snapshot (no network)."""
    out = {"unit_ex": None, "total_ex": None, "src": None, "note": UNPRICEABLE.get(norm(name))}
    if out["note"] or prices is None:
        return out
    rec = None
    try:
        rec = prices.cx_lookup(name)
    except Exception:
        rec = None
    if rec and rec.get("ex"):
        out.update(unit_ex=float(rec["ex"]), src=rec.get("src") or "cx", stale=bool(rec.get("stale")))
    else:
        it = prices.lookup_item(name)
        if it and it.get("ex"):
            out.update(unit_ex=float(it["ex"]), src=it.get("src"))
        else:
            u = prices.lookup_unique(name)
            if u and u.get("ex"):
                out.update(unit_ex=float(u["ex"]), src=u.get("src"), conf=u.get("conf"))
    if out["unit_ex"] is not None:
        out["total_ex"] = out["unit_ex"] * qty
    return out


def parse_panel(lines, matcher, prices=None):
    """lines: [{"t": text, "b": [x0,y0,x1,y1]}] in one coordinate space -> panel dict or None (no header).
    The header 'Runeshape Combinations' anchors the list; reward rows are lines below it that match a reward name."""
    heads = [l for l in lines if is_header(l["t"])]
    if not heads:
        return None
    h = min(heads, key=lambda l: l["b"][1])
    hx0, hy0, hx1, hy1 = h["b"]
    hw, hh = max(40, hx1 - hx0), max(10, hy1 - hy0)
    cx = (hx0 + hx1) / 2.0
    span = max(700, hw * 3.2)
    rows, seen_y = [], []
    for l in sorted(lines, key=lambda l: (l["b"][1], l["b"][0])):
        if l is h:
            continue
        x0, y0, x1, y1 = l["b"]
        if y0 < hy1 - 2 or abs((x0 + x1) / 2.0 - cx) > span:
            continue
        qty, raw_name = split_qty(l["t"])
        name, score = matcher.match(raw_name)
        if not name:
            continue
        yc = (y0 + y1) / 2.0
        if any(abs(yc - s) < hh * 0.6 for s in seen_y):
            continue                        # same visual row read twice
        seen_y.append(yc)
        r = {"raw": l["t"], "qty": qty, "name": name, "score": score, "b": [x0, y0, x1, y1]}
        r.update(price_reward(prices, name, qty))
        rows.append(r)
    rows = _aligned(rows, hh)
    x_right = max([hx1] + [r["b"][2] for r in rows])
    x_left = min([hx0] + [r["b"][0] for r in rows])
    y_bot = max([hy1] + [r["b"][3] for r in rows])
    priced = [r for r in rows if r["total_ex"] is not None]
    best = max(priced, key=lambda r: r["total_ex"]) if priced else None
    for r in rows:
        r["best"] = r is best
    return {"header": [hx0, hy0, hx1, hy1], "header_text": h["t"], "rows": rows,
            "bbox": [x_left, hy0, x_right, y_bot], "best": best["name"] if best else None,
            "best_ex": best["total_ex"] if best else None}


def _aligned(rows, hh):
    """Keep only the rows of the list itself: reward names share a left edge (or a centre) in one column.
    Drops stray matches such as item labels on the ground behind the panel."""
    if len(rows) < 3:
        return rows
    tol = max(40, hh * 2.5)

    def med(v):
        v = sorted(v)
        return v[len(v) // 2]
    mx0 = med([r["b"][0] for r in rows])
    mcx = med([(r["b"][0] + r["b"][2]) / 2.0 for r in rows])
    left = [r for r in rows if abs(r["b"][0] - mx0) <= tol]
    cent = [r for r in rows if abs((r["b"][0] + r["b"][2]) / 2.0 - mcx) <= tol]
    mx1 = med([r["b"][2] for r in rows])
    right = [r for r in rows if abs(r["b"][2] - mx1) <= tol]
    if len(right) >= max(len(left), len(cent)):
        keep = right
    else:
        keep = left if len(left) >= max(3, 0.75 * len(cent)) else cent
    keep.sort(key=lambda r: r["b"][1])
    # a list is contiguous: cut at a vertical gap much larger than the typical row pitch
    if len(keep) >= 3:
        gaps = sorted(b["b"][1] - a["b"][1] for a, b in zip(keep, keep[1:]))
        pitch = gaps[len(gaps) // 2]
        out = [keep[0]]
        for a, b in zip(keep, keep[1:]):
            if b["b"][1] - a["b"][1] > max(pitch * 2.6, hh * 6):
                break
            out.append(b)
        keep = out
    return keep


# ------------------------------------------------------------------ Windows OCR helper process
class WinOcr:
    def __init__(self):
        self.p = None
        self.q = queue.Queue()
        self.lang = None
        self.avail = []
        self.error = None
        self.lock = threading.Lock()
        self.ms_hist = []

    def _start(self):
        with open(PS1_PATH, "w", encoding="utf-8-sig") as f:
            f.write(OCR_PS1)
        self.q = queue.Queue()
        self.p = subprocess.Popen(
            ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", PS1_PATH],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=0x08000000 if IS_WIN else 0)
        q, out = self.q, self.p.stdout

        def reader():
            for raw in iter(out.readline, b""):
                q.put(raw.decode("utf-8", "replace").lstrip("\ufeff").strip())
            q.put(None)
        threading.Thread(target=reader, daemon=True, name="OcrReader").start()
        first = self._get(25.0)
        if not first or not first.get("ready"):
            self.error = (first or {}).get("error") or "OCR helper không khởi động được"
            self.close()
            raise RuntimeError(self.error)
        self.lang, self.avail, self.error = first.get("lang"), first.get("avail") or [], None
        log.info("Expedition OCR sẵn sàng (Windows OCR %s)", self.lang)

    def _get(self, timeout):
        end = time.time() + timeout
        while True:
            try:
                s = self.q.get(timeout=max(0.05, end - time.time()))
            except queue.Empty:
                return None
            if s is None:
                return None
            if s.startswith("{"):
                try:
                    return json.loads(s)
                except Exception:
                    pass
            if time.time() > end:
                return None

    def recognize(self, png_path, scale=1.0):
        with self.lock:
            if self.p is None or self.p.poll() is not None:
                self._start()
            try:
                self.p.stdin.write((png_path + "\n").encode("utf-8"))
                self.p.stdin.flush()
            except Exception:
                self.close()
                raise RuntimeError("OCR helper đã thoát")
            r = self._get(OCR_TIMEOUT_S)
            if r is None:
                self.close()
                raise RuntimeError("OCR timeout")
            if not r.get("ok"):
                raise RuntimeError(r.get("error") or "OCR lỗi")
            self.ms_hist = (self.ms_hist + [r.get("ms", 0)])[-20:]
            lines = r.get("lines") or []
            if isinstance(lines, dict):
                lines = [lines]
            lines = [l for l in lines if l.get("t") and l.get("b")]
            if scale != 1.0:
                for l in lines:
                    l["b"] = [int(round(v / scale)) for v in l["b"]]
            return lines

    def close(self):
        p, self.p = self.p, None
        if p:
            try:
                p.stdin.write(b"quit\n"); p.stdin.flush()
            except Exception:
                pass
            try:
                p.kill()
            except Exception:
                pass


RPC_PROFILES = ((900, 43, 128, 414, 447), (1080, 52, 154, 497, 536), (1440, 69, 205, 663, 715), (2160, 104, 308, 994, 1072))
PANEL_RIGHT_H = 0.60
PANEL_BOTTOM_H = 0.62


def rpc_profile(cw, ch):
    pts = RPC_PROFILES
    lo = max([p for p in pts if p[0] <= ch], default=pts[0])
    up = min([p for p in pts if p[0] >= ch], default=pts[-1])
    t = 0.0 if up[0] == lo[0] else (ch - lo[0]) / (up[0] - lo[0])
    return [lo[i] + (up[i] - lo[i]) * t for i in range(1, 5)]


def panel_region(rect):
    l, t, r, b = rect
    cw, ch = r - l, b - t
    ox, oy, w, h = rpc_profile(cw, ch)
    x0, y0 = int(ox), int(oy)
    x1 = max(int(ox + w), int(ch * PANEL_RIGHT_H))
    y1 = max(int(oy + h), int(ch * PANEL_BOTTOM_H))
    x1, y1 = min(cw, x1), min(ch, y1)
    return (x0, y0, x1, y1, int(w), int(h))


def panel_open_check(rgb, w, h):
    sx0, sx1, sy1 = int(w * 0.30), int(w * 0.98), int(h * 0.26)
    strip = rgb.crop((sx0, 0, max(sx0 + 1, sx1), max(1, sy1)))
    px = strip.tobytes()
    n = len(px) // 3
    if not n:
        return False, 0, 0
    total, black = 0, 0
    for i in range(0, n * 3, 3):
        sm = px[i] + px[i + 1] + px[i + 2]
        total += sm
        if sm < 20:
            black += 1
    avg = total // (3 * n)
    return avg > 120 and black >= 60, avg, black


def grab_rgb(rect):
    from PIL import ImageGrab
    return ImageGrab.grab(bbox=rect, all_screens=True).convert("RGB")


def parse_rows(lines, matcher, prices=None, region=None):
    rows, seen_y = [], []
    for l in sorted(lines, key=lambda l: (l["b"][1], l["b"][0])):
        if is_header(l["t"]):
            continue
        qty, raw_name = split_qty(l["t"])
        name, score = matcher.match(raw_name)
        if not name:
            continue
        x0, y0, x1, y1 = l["b"]
        yc = (y0 + y1) / 2.0
        if any(abs(yc - s) < 12 for s in seen_y):
            continue
        seen_y.append(yc)
        r = {"raw": l["t"], "qty": qty, "name": name, "score": score, "b": [x0, y0, x1, y1]}
        r.update(price_reward(prices, name, qty))
        rows.append(r)
    priced = [r for r in rows if r["total_ex"] is not None]
    best = max(priced, key=lambda r: r["total_ex"]) if priced else None
    for r in rows:
        r["best"] = r is best
    return rows, best


# ------------------------------------------------------------------ screen helpers (Windows)
def save_png(img, path):
    tmp = "%s.%d.tmp.png" % (path[:-4], threading.get_ident())
    for i in range(6):
        try:
            img.save(tmp, format="PNG")
            os.replace(tmp, path)
            return path
        except OSError:
            time.sleep(0.05 * (i + 1))
    img.save(path, format="PNG")
    return path


def save_scan(img):
    global _scan_seq
    _scan_seq = (_scan_seq + 1) % 4
    return save_png(img, os.path.join(CACHE_DIR, "exp_scan_%d.png" % _scan_seq))


def game_client_rect():
    """Screen rect (l, t, r, b) of the foreground PoE 2 window's client area, or None."""
    if not IS_WIN:
        return None
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    hwnd = u.GetForegroundWindow()
    rc = wintypes.RECT()
    if not hwnd or not u.GetClientRect(hwnd, ctypes.byref(rc)):
        return None
    pt = wintypes.POINT(0, 0)
    u.ClientToScreen(hwnd, ctypes.byref(pt))
    w, h = rc.right - rc.left, rc.bottom - rc.top
    if w < 400 or h < 300:
        return None
    return (pt.x, pt.y, pt.x + w, pt.y + h)


def grab(rect):
    from PIL import Image, ImageGrab, ImageOps
    img = ImageGrab.grab(bbox=rect, all_screens=True).convert("L")
    # PoE UI = light text on dark panels; Windows OCR reads dark-on-light more reliably
    return ImageOps.invert(ImageOps.autocontrast(img, cutoff=1))


class _Mouse:
    def __init__(self):
        self.prev = False

    def clicked(self):
        if not IS_WIN:
            return False
        import ctypes
        st = ctypes.windll.user32.GetAsyncKeyState(0x01)
        down = bool(st & 0x8000)
        hit = (down and not self.prev) or bool(st & 0x0001)
        self.prev = down
        return hit


# ------------------------------------------------------------------ watcher thread
class RuneshapeWatcher:
    def __init__(self, app, on_show, on_hide):
        self.app = app
        self.on_show, self.on_hide = on_show, on_hide
        self.stop_evt = threading.Event()
        self.wake_evt = threading.Event()
        self.ocr = WinOcr()
        self.state = "idle"
        self.panel = None           # last parsed panel (screen coords)
        self.shown = False
        self.misses = 0
        self.last_full = 0.0
        self.last_scan = 0.0
        self.scans = 0
        self.full_scans = 0
        self.opens = 0
        self.error = None
        self.last_found = None
        self.pending = []           # monotonic times of click-triggered scans
        self.mouse = _Mouse()
        self._matcher = None
        self._matcher_t = 0
        self.thread = None
        self._bright = self._dark = 0
        self._open = False
        self.panel_avg = self.panel_black = 0

    # -------------------------------------------------- public
    def start(self):
        if not IS_WIN:
            self.state = "unsupported"
            return
        self.thread = threading.Thread(target=self._run, daemon=True, name="Runeshape")
        self.thread.start()

    def stop(self):
        self.stop_evt.set()
        self.wake_evt.set()
        self.ocr.close()

    def wake(self):
        self.wake_evt.set()

    def enabled(self):
        return bool(self.app.store.config.get("expedition_overlay", True))

    def status(self, full=False):
        ms = self.ocr.ms_hist
        s = {"enabled": self.enabled(), "state": self.state, "error": self.error or self.ocr.error,
             "ocr_lang": self.ocr.lang, "ocr_ms_avg": round(sum(ms) / len(ms)) if ms else None,
             "scans": self.scans, "full_scans": self.full_scans, "opens": self.opens,
             "last_found": self.last_found, "learned_pos": self.app.store.config.get("expedition_header_rel")}
        s["panel_avg"], s["panel_black"], s["panel_open"] = self.panel_avg, self.panel_black, self._open
        if self.panel:
            s["best"], s["best_ex"], s["n_rows"] = self.panel.get("best"), self.panel.get("best_ex"), len(self.panel["rows"])
        if full:
            s["ocr_avail"] = self.ocr.avail
            s["rows"] = [{k: r.get(k) for k in ("raw", "qty", "name", "score", "unit_ex", "total_ex", "src", "note", "best")}
                         for r in (self.panel or {}).get("rows", [])]
        return s

    # -------------------------------------------------- internals
    def matcher(self):
        if self._matcher is None or time.time() - self._matcher_t > 1800:
            extra = []
            try:
                with self.app.prices.lock:
                    extra = list(self.app.prices.data.get("items", {}).keys())
            except Exception:
                pass
            self._matcher, self._matcher_t = Matcher(extra), time.time()
        return self._matcher

    def _scan(self, rect, sub=None):
        """OCR the game client rect (or a sub-rect in client coords) -> panel in screen coords, or None."""
        l, t, r, b = rect
        if sub:
            sx0, sy0, sx1, sy1 = [int(v) for v in sub]
            sx0, sy0 = max(0, sx0), max(0, sy0)
            sx1, sy1 = min(r - l, sx1), min(b - t, sy1)
            if sx1 - sx0 < 60 or sy1 - sy0 < 30:
                return None
            box = (l + sx0, t + sy0, l + sx1, t + sy1)
        else:
            box = rect
        img = grab(box)
        if OCR_SCALE != 1.0:
            from PIL import Image
            img = img.resize((int(img.width * OCR_SCALE), int(img.height * OCR_SCALE)), Image.LANCZOS)
        scan_png = save_scan(img)
        lines = self.ocr.recognize(scan_png, OCR_SCALE)
        self.scans += 1
        self.last_scan = time.monotonic()
        if not sub:
            self.full_scans += 1
            self.last_full = self.last_scan
        p = parse_panel(lines, self.matcher(), self.app.prices)
        if not p:
            return None
        ox, oy = box[0], box[1]

        def sh(bb):
            return [bb[0] + ox, bb[1] + oy, bb[2] + ox, bb[3] + oy]
        p["header"], p["bbox"] = sh(p["header"]), sh(p["bbox"])
        for row in p["rows"]:
            row["b"] = sh(row["b"])
        p["game"] = list(rect)
        if not self.shown:
            try:
                save_png(img, LAST_PNG)          # for tuning / support: what the list looked like when first detected
            except Exception:
                pass
        return p

    def _scan_region(self, rect):
        rx0, ry0, rx1, ry1, pw, ph = panel_region(rect)
        l, t = rect[0], rect[1]
        box = (l + rx0, t + ry0, l + rx1, t + ry1)
        rgb = grab_rgb(box)
        raw, avg, black = panel_open_check(rgb.crop((0, 0, min(pw, rgb.width), min(ph, rgb.height))), pw, ph)
        if raw:
            self._bright, self._dark = self._bright + 1, 0
        else:
            self._dark, self._bright = self._dark + 1, 0
        if not self._open and self._bright >= 2:
            self._open = True
        elif self._open and self._dark >= 3:
            self._open = False
        self.panel_avg, self.panel_black = avg, black
        if not self._open:
            return None
        from PIL import Image, ImageOps
        img = ImageOps.invert(ImageOps.autocontrast(rgb.convert("L"), cutoff=1))
        if OCR_SCALE != 1.0:
            img = img.resize((int(img.width * OCR_SCALE), int(img.height * OCR_SCALE)), Image.LANCZOS)
        lines = self.ocr.recognize(save_scan(img), OCR_SCALE)
        self.scans += 1
        self.last_scan = time.monotonic()
        rows, best = parse_rows(lines, self.matcher(), self.app.prices)
        if not rows:
            return None
        for r in rows:
            r["b"] = [r["b"][0] + box[0], r["b"][1] + box[1], r["b"][2] + box[0], r["b"][3] + box[1]]
        top = min(r["b"][1] for r in rows)
        bot = max(r["b"][3] for r in rows)
        return {"header": [box[0], top, box[2], top + 20], "header_text": "region", "rows": rows,
                "bbox": [box[0], top, box[2], bot], "best": best["name"] if best else None,
                "best_ex": best["total_ex"] if best else None, "game": list(rect), "region": list(box)}

    def _learned_sub(self, rect):
        """Crop (client coords) around the last place the list header was seen, if any."""
        rel = self.app.store.config.get("expedition_header_rel")
        if not rel:
            return None
        w, h = rect[2] - rect[0], rect[3] - rect[1]
        x0, y0, x1, y1 = rel[0] * w, rel[1] * h, rel[2] * w, rel[3] * h
        hw = max(200, x1 - x0)
        return (x0 - hw * 1.6, y0 - 60, x1 + hw * 1.6, y1 + h * 0.62)

    def _open_sub(self, rect):
        p = self.panel
        l, t = rect[0], rect[1]
        x0, y0, x1, y1 = p["bbox"]
        hw = max(200, p["header"][2] - p["header"][0])
        h = rect[3] - rect[1]
        return (x0 - l - hw * 0.8, y0 - t - 60, x1 - l + hw * 0.8, max(y1 - t + 260, y0 - t + h * 0.55))

    def _found(self, p, rect):
        first = not self.shown
        self.panel, self.misses, self.state = p, 0, "open"
        self.last_found = time.time()
        w, h = rect[2] - rect[0], rect[3] - rect[1]
        hx0, hy0, hx1, hy1 = p["header"]
        rel = [round((hx0 - rect[0]) / w, 4), round((hy0 - rect[1]) / h, 4), round((hx1 - rect[0]) / w, 4), round((hy1 - rect[1]) / h, 4)]
        if rel != self.app.store.config.get("expedition_header_rel"):
            self.app.store.update_config({"expedition_header_rel": rel})
        if first:
            self.opens += 1
            log.info("Expedition: thấy Runeshape Combinations (%d dòng, best %s ~%s Ex)", len(p["rows"]), p.get("best"),
                     "%.1f" % p["best_ex"] if p.get("best_ex") else "?")
        self.shown = True
        self.on_show(p)

    def _miss(self):
        if not self.shown:
            return
        self.misses += 1
        if self.misses >= MISS_CLOSE:
            self.shown, self.panel, self.state = False, None, "watching"
            self.on_hide()

    def _hide_now(self, state):
        if self.shown:
            self.shown, self.panel = False, None
            self.on_hide()
        self.state = state

    def _run(self):
        from winutil import game_focused
        while not self.stop_evt.is_set():
            try:
                if not self.enabled():
                    self._hide_now("off")
                    self.wake_evt.wait(2.0)
                    self.wake_evt.clear()
                    continue
                if not game_focused():
                    self._hide_now("idle")
                    self.pending = []
                    self.stop_evt.wait(0.5)
                    continue
                rect = game_client_rect()
                if not rect:
                    self.stop_evt.wait(0.5)
                    continue
                now = time.monotonic()
                poll = max(0.2, float(self.app.store.config.get("expedition_poll_ms", 450)) / 1000.0)
                if now - self.last_scan >= poll:
                    p = self._scan_region(rect)
                    self.last_scan = time.monotonic()
                    if p:
                        self._found(p, rect)
                    elif self.shown:
                        self.misses += 1
                        if not self._open or self.misses >= 4:
                            self.shown, self.panel, self.state = False, None, "watching"
                            self.on_hide()
                    elif self.state != "open":
                        self.state = "watching"
                self.error = None
            except Exception as e:
                msg = str(e)
                if msg != self.error:
                    log.warning("Expedition overlay: %s", msg)
                self.error = msg
                self.state = "error"
                self.stop_evt.wait(5.0)
                continue
            self.stop_evt.wait(0.06)


# ------------------------------------------------------------------ selftest (no screen, no OCR)
SAMPLE_OCR = [
    "RUNESHAPE COMBINATIONS", "Divine Orb x3", "10x Chaos Orb", "Perfect Exalted 0rb", "Thaumaturgic Flux (Level 20)",
    "Farrul's Rune of the Chase", "Greater Regal Orb x3", "Orb of Annulment x2", "Celestial Alloy",
    "Uncut Skill Gem (Level 20)", "Mirror of Kalandra", "Rare Unique Item", "Saqawal\u2019s Rune of Erosion",
    "Inscribe 7 runes", "Orb of Chance x3",
]


def selftest_rows(app):
    lines = [{"t": t, "b": [800, 200 + 40 * i, 800 + 12 * len(t), 228 + 40 * i]} for i, t in enumerate(SAMPLE_OCR)]
    extra = list((getattr(app.prices, "data", {}) or {}).get("items", {}).keys())
    p = parse_panel(lines, Matcher(extra), app.prices)
    return p["rows"] if p else []
