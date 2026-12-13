"""Exiled-Exchange-2 style price check model for the Ctrl+C popup (v1.3).

One PriceCheck object per copied item: parsed item facts, instant bulk price (poe.ninja / poe2scout cache),
trade2 mod filters (matched against GGG /api/trade2/data/stats) and the live listings (trade2 search / exchange).
No build scoring here - the popup is a pure price check.
"""
import copy, json, math, os, re, threading, time, urllib.parse

from common import log
from itemparser import parse_item, CURRENCY_CLASSES, _RULES, RANGE_RE, TAG_RE
from presets import MARKET_WEIGHTS
from prices import _n, TRADE_WEB

# item class -> trade2 "category" option id
CATEGORY = {
    "Boots": "armour.boots", "Gloves": "armour.gloves", "Helmets": "armour.helmet", "Body Armours": "armour.chest",
    "Shields": "armour.shield", "Bucklers": "armour.buckler", "Foci": "armour.focus", "Quivers": "armour.quiver",
    "Rings": "accessory.ring", "Amulets": "accessory.amulet", "Belts": "accessory.belt", "Jewels": "jewel",
    "Charms": "flask.charm", "Life Flasks": "flask.life", "Mana Flasks": "flask.mana",
    "Bows": "weapon.bow", "Crossbows": "weapon.crossbow", "Wands": "weapon.wand", "Staves": "weapon.staff",
    "Sceptres": "weapon.sceptre", "Quarterstaves": "weapon.warstaff", "Spears": "weapon.spear",
    "One Hand Maces": "weapon.onemace", "Two Hand Maces": "weapon.twomace", "One Hand Swords": "weapon.onesword",
    "Two Hand Swords": "weapon.twosword", "One Hand Axes": "weapon.oneaxe", "Two Hand Axes": "weapon.twoaxe",
    "Daggers": "weapon.dagger", "Claws": "weapon.claw", "Flails": "weapon.flail", "Talismans": "weapon.talisman",
    "Traps": "weapon.trap", "Waystones": "map.waystone",
}
# classes whose flat/% defence & attack-speed mods are "local" on the trade site
LOCAL_CLASSES = {"Boots", "Gloves", "Helmets", "Body Armours", "Shields", "Bucklers", "Foci", "Bows", "Crossbows",
                 "Wands", "Staves", "Sceptres", "Quarterstaves", "Spears", "One Hand Maces", "Two Hand Maces",
                 "One Hand Swords", "Two Hand Swords", "One Hand Axes", "Two Hand Axes", "Daggers", "Claws", "Flails",
                 "Talismans", "Quivers"}
CUR_LABEL = {"exalted": "Ex", "divine": "Div", "chaos": "Chaos", "mirror": "Mirror", "annul": "Annul", "regal": "Regal",
             "vaal": "Vaal", "alch": "Alch", "aug": "Aug", "transmute": "Transmute", "chance": "Chance", "gcp": "GCP",
             "wisdom": "Wisdom"}
MAX_CHECKED = 4
NEAR_MAX = 0.85        # Unique mod roll ratio (val-min)/(max-min) from which the mod is auto-checked
# extra market weights (on top of presets.MARKET_WEIGHTS) used only to pick which mods to pre-check on rares
EXTRA_WEIGHTS = {"flat_phys": 2.0, "flat_ele": 2.0, "lightning_dmg": 1.2, "cold_dmg": 1.2, "fire_dmg": 1.2, "ele_dmg": 1.2,
                 "attack_dmg": 1.0, "melee_dmg": 1.0, "proj_dmg": 1.0, "armour_pct": 1.0, "evasion_pct": 1.0,
                 "life_leech": 1.0, "str": 0.8, "dex": 0.8, "int": 0.8, "mana": 0.6, "life_regen": 0.8, "block": 0.8}
CLASS_DISPLAY = {"Quarterstaves": "Quarterstaff"}
# v1.3.7: Normal items
NORMAL_PREFIXES = ("Superior", "Exceptional", "Expert", "Overqualified", "Overqualitied")
NORMAL_EXTRA_CLASSES = {"Flasks", "Charms", "Jewels", "Life Flasks", "Mana Flasks"}
# v1.3.5: item classes that can never be Currency Exchange goods (equipment, jewels, waystones, tablets, charms...)
NON_CX_CLASSES = set(CATEGORY) | {"Tablet", "Tablets", "Precursor Tablets", "Relics", "Sanctum Relics", "Jewels", "Charms"}
NON_CX_RARITIES = {"Rare", "Unique", "Magic", "Normal"}


def cur_label(c):
    return CUR_LABEL.get(c) or (c or "?").replace("-", " ").title()


def _num_int(v):
    m = re.search(r"-?\d+(?:\.\d+)?", str(v or ""))
    return float(m.group(0)) if m else None


def split_price(prices, ex):
    """(main, sub) strings: '4.4 Ex' / '0.11 Div'  or  '98.5 Div' / '3,840 Ex'."""
    if not ex:
        return "—", ""
    d = prices.data.get("divine_ex")
    if d and ex >= d * 0.95:
        q = ex / d
        return "%s Div" % ("%.2f" % q if q < 10 else _n(q)), "%s Ex" % _n(ex)
    return "%s Ex" % _n(ex), ("%.2f Div" % (ex / d)) if d and ex >= d * 0.02 else ""


class PriceCheck:
    def __init__(self, text, store, prices, on_update=None):
        it = parse_item(text)
        if not it:
            raise ValueError("not an item")
        self.text, self.item, self.store, self.prices = text, it, store, prices
        self.on_update = on_update
        self.lock = threading.RLock()
        self.busy = False
        self.live = None
        self.changed = False
        self.created = time.time()
        self.cls, self.rar = it["item_class"], it["rarity"]
        self.mode = self._detect_mode()
        self.opts = {"corrupted": "yes" if it["corrupted"] else "no", "ilvl_on": False, "base_on": False,
                     "ilvl_min": int(it["ilvl"] or 0)}
        self.mods = []
        self.rolls_applied = False
        self.mods_dirty = False
        self.user_touched = False
        if self.mode in ("unique", "rare", "waystone", "normal"):
            try:
                self._build_mods()
                if self.mode == "unique":
                    self._apply_rolls()
            except Exception as e:
                log.warning("price-check mods: %s", e)
        self.bulk = self._bulk()
        # v1.3.5: Currency Exchange items show the Currency Exchange price; no automatic trade2 search
        self.cx = self._cx_match()
        self.trade_requested = False

    # ------------------------------------------------------------------ analysis
    def _detect_mode(self):
        it, cls, rar = self.item, self.cls, self.rar
        if rar == "Currency" or cls in CURRENCY_CLASSES or cls.endswith("Currency"):
            return "currency"
        if rar == "Gem" or "Gems" in cls:
            return "gem"
        if cls == "Waystones" or it["waystone_tier"]:
            return "waystone"
        if rar == "Unique":
            return "unique"
        # v1.3.7: Normal (white) equipment / jewellery / flasks / charms / jewels -> exact base + rarity Normal
        if rar == "Normal" and (cls in CATEGORY or cls in NORMAL_EXTRA_CLASSES):
            return "normal"
        if cls in CATEGORY:
            return "rare"
        return "other"

    def normal_base(self):
        """Clean GGG trade2 base type of a Normal item: clipboard shows quality prefixes ("Superior Heavy Belt",
        "Exceptional Fierce Greathelm") that trade2 rejects as 'Unknown item base type'."""
        b = (self.item["base"] or self.item["name"] or "").strip()
        known = set()
        try:
            known = set(self.prices.trade2_types or ())
            if not known:
                # v1.3.7: trade2_types is only filled when the filter generator runs; read the cached list (no request)
                import json as _json
                from common import CACHE_DIR
                with open(os.path.join(CACHE_DIR, "trade2_items.json"), encoding="utf-8") as f:
                    d = _json.load(f)
                def walk(x):
                    if isinstance(x, dict):
                        if isinstance(x.get("type"), str):
                            known.add(x["type"])
                        for v in x.values():
                            walk(v)
                    elif isinstance(x, list):
                        for v in x:
                            walk(v)
                walk(d)
        except Exception:
            pass
        if b in known:
            return b
        for pre in NORMAL_PREFIXES:
            if b.startswith(pre + " "):
                rest = b[len(pre) + 1:].strip()
                if rest and (not known or rest in known):
                    return rest
        # unknown leading word (future quality tier names): drop words until the remainder is a known base
        parts = b.split(" ")
        for i in range(1, len(parts)):
            cand = " ".join(parts[i:])
            if known and cand in known:
                return cand
        return b

    def _values(self, text):
        nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", text)]
        if not nums:
            return None
        if len(nums) == 2 and re.search(r"\d\s+to\s+\d", text):
            return (nums[0] + nums[1]) / 2.0
        return nums[0]

    @staticmethod
    def _weight(line):
        w = 0.0
        for rx, fn in _RULES:
            m = rx.match(line)
            if m:
                st = {}
                try:
                    fn(m, st)
                except Exception:
                    break
                w = max([MARKET_WEIGHTS.get(k, EXTRA_WEIGHTS.get(k, 0)) for k in st] or [0])
                break
        return w

    def _build_mods(self):
        it, pr = self.item, self.prices
        local = self.cls in LOCAL_CLASSES
        rows = []
        for kind, lines in (("implicit", it["implicits"]), ("explicit", it["mods"]), ("rune", it["runes"]),
                            ("enchant", it["enchants"])):
            for line in lines:
                sid, neg = pr.match_stat(line, kind, prefer_local=local)
                v = self._values(line)
                row = {"text": line, "kind": kind, "stat_id": sid, "negate": neg, "value": v, "checked": False,
                       "weight": self._weight(line) if kind == "explicit" else 0.0}
                if v is None:
                    row["min"] = None
                elif v >= 0 and not neg:
                    row["min"] = int(math.floor(v * 0.8)) if abs(v) >= 4 or float(v).is_integer() else round(v * 0.8, 2)
                    if v >= 1:
                        row["min"] = max(1, row["min"])
                else:
                    row["min"] = round(-abs(v) * 0.8, 2) if neg else round(v * 1.2, 2)
                rows.append(row)
        for i, r in enumerate(rows):
            r["i"] = i
        # Normal items: implicit mods are listed for information only (never pre-checked)
        if self.mode == "normal":
            self.mods = rows
            return
        # Rare / Magic: pre-check the few mods that matter most on the market (Exiled Exchange 2 does the same)
        if self.mode == "rare" and self.rar in ("Rare", "Magic"):
            cand = sorted([r for r in rows if r["kind"] == "explicit" and r["stat_id"] and r["weight"] >= 1.0],
                          key=lambda r: -r["weight"])
            for r in cand[:MAX_CHECKED]:
                r["checked"] = True
        self.mods = rows

    # ------------------------------------------------------------------ unique roll quality
    def _inline_ranges(self):
        """Roll ranges present in the clipboard text itself (Ctrl+Alt+C copies): cleaned mod line -> [(min, max), ...]."""
        out = {}
        for raw in self.text.replace("\r", "").split("\n"):
            rs = re.findall(r"(?<=\d)\((-?[\d.]+)-(-?[\d.]+)\)", raw)
            if not rs:
                continue
            clean = TAG_RE.sub("", RANGE_RE.sub("", raw.strip()))
            try:
                out[clean] = [(float(a), float(b)) for a, b in rs]
            except ValueError:
                pass
        return out

    def _apply_rolls(self):
        """For Uniques: find each variable mod's (min,max) roll range - from the text if present (Ctrl+Alt+C), else from the
        trade2-harvested cache - then auto-check mods rolled in the top 15% and give them a high-roll min filter."""
        it, pr = self.item, self.prices
        inline = self._inline_ranges()
        cached = pr.unique_rolls(it["name"], it["base"]) or {}
        found = False
        for m in self.mods:
            if m["kind"] not in ("implicit", "explicit"):
                continue
            rng = inline.get(m["text"])
            if not rng and cached:
                ent = cached.get(m["stat_id"] or "")
                if not ent and m["stat_id"]:
                    suf = m["stat_id"].split(".", 1)[-1]
                    ent = next((e for k, e in cached.items() if k.split(".", 1)[-1] == suf), None)
                if not ent:
                    nt = pr.norm_mod(m["text"])
                    ent = next((e for e in cached.values() if e.get("t") == nt), None)
                rng = [tuple(x) for x in ent["r"]] if ent else None
            nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", m["text"])]
            if not rng or len(nums) != len(rng) or m["value"] is None:
                continue
            found = True
            var = [(v, lo, hi) for v, (lo, hi) in zip(nums, rng) if hi > lo]
            if not var:
                m["roll"] = None          # fixed mod: nothing to roll
                continue
            ratio = max(0.0, min(1.0, sum((v - lo) / (hi - lo) for v, lo, hi in var) / len(var)))
            lo_a = sum(lo for _, lo, _ in var) / len(var)
            hi_a = sum(hi for _, _, hi in var) / len(var)
            val = m["value"]
            downside = m["negate"] or hi_a <= 0      # "reduced"/negative ranges: info only, never auto-checked
            m["roll"] = {"pct": int(round(ratio * 100)), "max": ratio >= 0.999, "lo": lo_a, "hi": hi_a,
                         "near": bool(ratio >= NEAR_MAX and not downside)}
            ints = all(float(x).is_integer() for x in (lo_a * 2, hi_a * 2)) and float(val).is_integer()
            if m["roll"]["near"]:
                floor_v = lo_a + NEAR_MAX * (hi_a - lo_a)
                mn = max(lo_a, min(val, math.floor(floor_v + 1e-9) if ints else math.floor(floor_v * 10 + 1e-9) / 10.0))
                m["min"] = int(mn) if ints else mn
                if m["stat_id"]:
                    m["checked"] = True
            elif not downside and val > 0 and m["min"] is not None:
                m["min"] = max(lo_a if not ints else int(lo_a), m["min"])
        self.rolls_applied = found
        return any(m.get("roll", {}) and m["roll"].get("near") and m["stat_id"] for m in self.mods)

    def _cx_names(self):
        it = self.item
        names = [it["name"]]
        if it["base"] and it["base"] != it["name"]:
            names.append(it["base"])
        if it["name"].startswith("Uncut ") and "Gem" in it["name"] and "(Level" not in it["name"]:
            lvl = _num_int((it.get("props") or {}).get("Level"))
            if lvl:
                names.insert(0, "%s (Level %d)" % (it["name"], int(lvl)))
        return names

    def _cx_match(self):
        """Currency Exchange record if this item is traded on the in-game Currency Exchange, else None.
        Equipment / jewels / waystones (Rare, Unique, Magic, Normal gear) never match."""
        it = self.item
        if it["rarity"] in ("Rare", "Unique") or self.cls in NON_CX_CLASSES or self.mode in ("rare", "unique", "waystone"):
            return None
        exchange_like = (it["rarity"] in ("Currency", "Gem") or self.cls in CURRENCY_CLASSES or self.cls.endswith("Currency")
                         or "Gem" in self.cls)
        if not exchange_like:
            return None
        try:
            rec = self.prices.cx_lookup(*self._cx_names())
        except Exception as e:
            log.warning("cx match: %s", e)
            return None
        return rec or None

    @property
    def cx_active(self):
        return bool(self.cx) and not self.trade_requested

    def _bulk(self):
        it, pr = self.item, self.prices
        try:
            if self.mode in ("currency", "gem"):
                p = pr.lookup_item(it["name"]) or pr.lookup_item(it["base"])
                if p:
                    units = p.get("units", p.get("qty", 0)) or 0
                    return {"each_ex": p["ex"], "src": p["src"], "qty": p["qty"], "conf": "ok" if units >= 3 else "low"}
            elif self.mode == "unique" and not it["unidentified"]:
                u = pr.lookup_unique(it["name"], it["base"], it["corrupted"])
                if u:
                    return {"each_ex": u["ex"], "src": u["src"], "qty": u.get("qty") or 0, "conf": u.get("conf", "ok"),
                            "ref_league": u.get("ref_league")}
        except Exception as e:
            log.warning("bulk price: %s", e)
        return None

    # ------------------------------------------------------------------ filters
    def toggle_mod(self, i, on):
        with self.lock:
            for m in self.mods:
                if m["i"] == i and m["stat_id"]:
                    m["checked"] = bool(on)
            self.changed = True
            self.user_touched = True

    def cycle_corrupted(self):
        with self.lock:
            self.opts["corrupted"] = {"no": "yes", "yes": "any", "any": "no"}[self.opts["corrupted"]]
            self.changed = True
            self.user_touched = True

    def toggle_opt(self, key):
        with self.lock:
            self.opts[key] = not self.opts[key]
            self.changed = True
            self.user_touched = True

    def checked_count(self):
        return sum(1 for m in self.mods if m["checked"] and m["stat_id"])

    def build_body(self):
        it, o = self.item, self.opts
        flt = []
        for m in self.mods:
            if not (m["checked"] and m["stat_id"]):
                continue
            f = {"id": m["stat_id"], "disabled": False}
            if m["min"] is not None:
                f["value"] = {"max": m["min"]} if m["negate"] else {"min": m["min"]}
            flt.append(f)
        q = {"status": {"option": "securable"}, "stats": [{"type": "and", "filters": flt}], "filters": {}}
        f = q["filters"]
        f["trade_filters"] = {"filters": {"collapse": {"option": "true"}}}
        if self.mode == "unique":
            if not it["unidentified"]:
                q["name"] = it["name"]
            q["type"] = it["base"]
        elif self.mode == "normal":
            # v1.3.7: exact base type + rarity Normal (no broad category / nonunique search)
            q["type"] = self.normal_base()
            tf = {"rarity": {"option": "normal"}}
            if o["ilvl_on"] and o["ilvl_min"]:
                tf["ilvl"] = {"min": o["ilvl_min"]}
            f["type_filters"] = {"filters": tf}
        elif self.mode in ("rare", "waystone", "other"):
            cat = CATEGORY.get(self.cls)
            tf = {}
            if cat:
                tf["category"] = {"option": cat}
            if self.mode == "rare":
                tf["rarity"] = {"option": "nonunique"}
            if o["ilvl_on"] and o["ilvl_min"]:
                tf["ilvl"] = {"min": o["ilvl_min"]}
            if tf:
                f["type_filters"] = {"filters": tf}
            if o["base_on"] or not cat:
                q["type"] = it["base"]
            if self.mode == "waystone" and it["waystone_tier"]:
                f["map_filters"] = {"filters": {"map_tier": {"min": it["waystone_tier"]}}}
        else:   # gems & other non-stackable base types
            q["type"] = it["base"] if it["base"] else it["name"]
        if o["corrupted"] != "any" and self.mode not in ("currency",):
            f["misc_filters"] = {"filters": {"corrupted": {"option": "true" if o["corrupted"] == "yes" else "false"}}}
        return {"query": q, "sort": {"price": "asc"}}

    def trade_url(self):
        with self.lock:
            lv = self.live
        if lv and lv.get("url") and not lv.get("error"):
            return lv["url"]
        league = self.prices._trade_league() or ""
        base = TRADE_WEB + urllib.parse.quote(league)
        if self.mode == "currency":
            want, have = self._exchange_ids()
            if want:
                return (base.replace("/search/", "/exchange/") + "?q=" + urllib.parse.quote(json.dumps(
                    {"query": {"status": {"option": "online"}, "have": [have], "want": [want]}}, separators=(",", ":"))))
        return base + "?q=" + urllib.parse.quote(json.dumps(self.build_body(), separators=(",", ":")))

    # ------------------------------------------------------------------ live
    def _exchange_ids(self):
        ids = self.prices.trade_static_ids()
        want = ids.get(self.item["name"]) or ids.get(self.item["base"])
        if not want:
            return None, None
        return want, ("divine" if want == "exalted" else "exalted")

    def start_live(self, force=False):
        if self.cx_active:
            return False          # v1.3.5: Currency Exchange price is used instead of a trade2 search
        with self.lock:
            if self.busy:
                return False
            self.busy = True
            self.changed = False
        threading.Thread(target=self._run, args=(force,), daemon=True, name="PriceCheckLive").start()
        self._notify()
        return True

    def _notify(self):
        if self.on_update:
            try:
                self.on_update()
            except Exception:
                pass

    def request_trade(self, force=False):
        """Popup button 'Search Trade': run the normal live trade2 search for a Currency Exchange item."""
        self.trade_requested = True
        return self.start_live(force=force)

    def run_live_sync(self, force=False):
        if self.cx_active:
            return
        with self.lock:
            self.busy = True
            self.changed = False
        self._run(force)

    def _query(self, force):
        pr = self.prices
        try:
            if self.mode == "currency":
                want, have = self._exchange_ids()
                if not want:
                    return {"t": time.time(), "unsupported": True, "listings": [], "n": 0, "total": 0}
                key = "ex|%s|%s|%s" % (pr._trade_league(), want, have)
                return pr.live_search(key, lambda lg: pr.exchange_search(lg, want, have), force)
            body = self.build_body()
            key = "q|%s|%s" % (pr._trade_league(), json.dumps(body, sort_keys=True))
            return pr.live_search(key, lambda lg: pr.trade_search(lg, copy.deepcopy(body)), force)
        except Exception as e:
            log.exception("price-check live: %s", e)
            return {"t": time.time(), "error": str(e), "listings": [], "n": 0, "total": 0}

    def _run(self, force):
        res = self._query(force)
        with self.lock:
            self.live = res
        # Unique whose roll ranges were unknown until this search harvested them: tick the near-max mods and re-search
        if (self.mode == "unique" and not self.rolls_applied and not self.user_touched and not res.get("error")
                and self.item["ilvl"] is not None):
            try:
                if self._apply_rolls() and self.checked_count():
                    # v1.3.7: tick the near-max mods but do NOT fire a second search automatically (saves 1 search + 1 fetch);
                    # the popup marks the criteria as changed so the user can press search when they want the filtered price.
                    log.info("Price-check %s: roll cao -> tự tích %d mod (không tự tìm lại)", self.item["name"], self.checked_count())
                    with self.lock:
                        self.mods_dirty = True
                        self.changed = True
                    self._notify()
            except Exception as e:
                log.warning("apply rolls: %s", e)
        with self.lock:
            self.busy = False
        log.info("Price-check %s (%s): %s", self.item["name"], self.mode,
                 ("lỗi: " + res["error"]) if res.get("error") else "%s listing, ước tính %s" % (
                     res.get("total"), ("%.1f Ex" % res["est"]) if res.get("est") else "-"))
        self._notify()

    # ------------------------------------------------------------------ view model for the popup / API
    def view(self):
        if self.cx_active:
            return self._cx_view()
        v = self._view()
        if self.cx and self.trade_requested:
            v["cx_ref"] = self._cx_view()
        return v

    def _cx_view(self):
        """v1.3.5 view for Currency Exchange items: unit price in Ex / Chaos / Div, stack total, source + freshness."""
        pr, it, cx = self.prices, self.item, self.cx
        ex = cx.get("ex")
        div = cx.get("divine_ex") or pr.data.get("divine_ex")
        chaos = cx.get("chaos_ex") or pr.data.get("chaos_ex")
        v = {"cx": True, "est_ex": ex, "low_ex": None, "high_ex": None, "listings_total": None, "source": "cx",
             "pending": False, "error": None, "note": "", "stack": None, "live_low": None, "rows": [], "range": "",
             "status": "cx", "lines": []}
        def fmt_pair(x):
            """(main, sub) using the Currency Exchange Divine rate (falls back to the price cache rate)."""
            if not x:
                return "—", ""
            if div and x >= div * 0.95 and it["name"] != "Divine Orb":
                q = x / div
                return "%s Div" % ("%.2f" % q if q < 10 else _n(q)), "%s Ex" % _n(x)
            return "%s Ex" % _n(x), ("%.2f Div" % (x / div)) if div and x >= div * 0.02 and it["name"] != "Divine Orb" else ""
        if ex:
            v["main"], v["sub"] = fmt_pair(ex)
            parts = []
            if chaos and it["name"] != "Chaos Orb":
                parts.append("%s Chaos" % _n(ex / chaos))
            if div and ex < div * 0.95:
                parts.append("%s Div" % (("%.3f" % (ex / div)) if ex / div < 0.1 else ("%.2f" % (ex / div))))
            v["conv"] = "≈ " + " · ".join(parts) if parts else ""
            # low value currency: also show how many units one Exalted / Divine buys
            if ex < 1:
                v["lines"].append("1 Ex = %s %s" % (_n(1.0 / ex), it["name"]))
            if div and ex < div * 0.05 and it["name"] != "Divine Orb":
                v["lines"].append("1 Div = %s %s" % (_n(div / ex), it["name"]))
            if it["name"] == "Divine Orb" and ex:
                v["lines"].append("1 Div = %s Ex" % _n(ex))
            n = it.get("stack")
            if n and n > 1:
                tot = ex * n
                m, s_ = fmt_pair(tot)
                v["stack"] = {"n": n, "total_ex": tot, "main": m, "sub": s_}
        else:
            v["main"], v["sub"], v["conv"] = "—", "", ""
            v["note"] = "Item có trên Currency Exchange nhưng chưa có giao dịch gần đây"
        src = cx.get("src") or "GGG Currency Exchange"
        src_short = "GGG" if src.startswith("GGG") else src
        fresh = ""
        h = cx.get("hour")
        if h:
            fresh = "giờ %s" % time.strftime("%H:%M", time.localtime(h))
            age_h = (time.time() - (h + 3600)) / 3600.0
            if age_h >= 1:
                fresh += " (%s trước)" % (("%dh" % int(age_h)) if age_h < 48 else ("%dd" % int(age_h // 24)))
        elif cx.get("index_updated"):
            fresh = "cập nhật %s" % time.strftime("%H:%M", time.localtime(cx["index_updated"]))
        v["badge"] = "Currency Exchange • %s" % src_short
        v["fresh"] = fresh
        info = []
        if fresh:
            info.append(fresh)
        if cx.get("vol"):
            info.append("KL %s" % _n(float(cx["vol"])))
        if cx.get("change_24h") is not None:
            info.append("24h %+.1f%%" % cx["change_24h"])
        if cx.get("league"):
            info.append(cx["league"])
        v["info"] = " · ".join(info)
        if cx.get("stale"):
            v["note"] = "Giao dịch gần nhất đã cũ (>24h) — giá chỉ tham khảo"
        elif ex and cx.get("conf") == "low":
            v["note"] = "Ít giao dịch — giá có thể lệch"
        if cx.get("fallback"):
            v["note"] = (v["note"] + " · " if v["note"] else "") + "Dữ liệu GGG Currency Exchange chưa có — dùng giá %s" % src
        v["cx_src"] = src
        return v

    def _view(self):
        pr = self.prices
        with self.lock:
            lv, bulk, busy = self.live, self.bulk, self.busy
        it = self.item
        v = {"est_ex": None, "low_ex": None, "high_ex": None, "listings_total": None, "source": "none", "pending": busy,
             "error": (lv or {}).get("error"), "note": "", "stack": None, "live_low": None}
        live_ok = bool(lv) and not lv.get("error") and lv.get("n")
        if self.mode == "currency" and it["name"] == "Exalted Orb":
            bulk = {"each_ex": 1.0, "src": "poe.ninja", "qty": 0, "conf": "ok"}
        if self.mode in ("currency", "gem") and bulk:
            v.update(est_ex=bulk["each_ex"], source="ninja" if bulk["conf"] == "ok" else "ref")
            if live_ok:
                v["live_low"] = lv["low"]
                v["listings_total"] = lv.get("total")
                v["low_ex"], v["high_ex"] = lv["low"], lv["high"]
        elif live_ok:
            v.update(est_ex=lv["est"], low_ex=lv["low"], high_ex=lv["high"], listings_total=lv.get("total"), source="live")
        elif bulk:
            v.update(est_ex=bulk["each_ex"], source="ninja" if bulk["conf"] == "ok" else "ref")
            if lv and not lv.get("error"):
                v["listings_total"] = lv.get("total", 0)
                v["note"] = "Không có listing khớp bộ lọc — giá bulk chỉ để tham khảo"
        elif lv and not lv.get("error") and not lv.get("unsupported"):
            v["listings_total"] = lv.get("total", 0)
            v["note"] = "Không có listing khớp bộ lọc — thử bỏ bớt mod"
        if lv and lv.get("unsupported"):
            v["note"] = "Không có giá live cho loại item này"
        if self.mode == "unique" and it["unidentified"]:
            v["note"] = "Chưa identify — đang tìm theo base type"
        if v["est_ex"] and self.mode in ("currency", "gem") and it.get("stack") and it["stack"] > 1:
            v["stack"] = {"n": it["stack"], "total_ex": v["est_ex"] * it["stack"]}
        v["main"], v["sub"] = split_price(pr, v["est_ex"])
        if v["stack"]:
            v["stack"]["main"], v["stack"]["sub"] = split_price(pr, v["stack"]["total_ex"])
        if v["low_ex"] and v["high_ex"] and v["high_ex"] > v["low_ex"] * 1.0001:
            v["range"] = "%s – %s" % (split_price(pr, v["low_ex"])[0], split_price(pr, v["high_ex"])[0])
        else:
            v["range"] = ""
        rows = []
        for x in (lv or {}).get("listings") or []:
            r = dict(x)
            if lv.get("status") == "exchange" and it["name"] == "Exalted Orb" and x["price_amount"]:
                r["price_text"] = "%g Ex / Div" % round(1.0 / x["price_amount"], 1)
                tag = "Online" if x.get("online") and not x.get("afk") else ("AFK" if x.get("afk") else "Offline")
                r["state"] = "stock %s · %s" % (x.get("stock") if x.get("stock") is not None else "?", tag)
                r["kind"] = "Whisper"
                r["ex_text"] = ""
                rows.append(r)
                continue
            if lv.get("status") == "exchange":
                r["price_text"] = "%s %s" % (("%g" % round(x["price_amount"], 2)), cur_label(x["price_currency"]))
                tag = "Online" if x.get("online") and not x.get("afk") else ("AFK" if x.get("afk") else "Offline")
                r["state"] = "stock %s · %s" % (x.get("stock") if x.get("stock") is not None else "?", tag)
                r["kind"] = "Whisper"
            else:
                r["price_text"] = "%s %s" % (("%g" % round(x["price_amount"], 2)), cur_label(x["price_currency"]))
                r["state"] = ("iLvl %s" % x["ilvl"]) if x.get("ilvl") else "—"
                r["kind"] = "⚡ Mua ngay" if x.get("instant") else "Whisper"
            ex = x.get("price_ex")
            r["ex_text"] = "" if (x["price_currency"] == "exalted" or not ex) else "≈ %s Ex" % _n(ex)
            rows.append(r)
        v["rows"] = rows
        v["status"] = (lv or {}).get("status")
        return v

    def header(self):
        it = self.item
        pills = []
        if it["ilvl"]:
            pills.append(("iLvl %d" % it["ilvl"], "n"))
        if it["sockets"]:
            n = len(it["sockets"].split())
            pills.append(("%d socket%s" % (n, "s" if n > 1 else ""), "n"))
        if it["quality"]:
            pills.append(("Quality +%d%%" % it["quality"], "n"))
        if it["waystone_tier"]:
            pills.append(("Tier %d" % it["waystone_tier"], "n"))
        if it.get("stack") and it["stack"] > 1:
            pills.append(("Stack ×%d" % it["stack"], "n"))
        if it["corrupted"]:
            pills.append(("Corrupted", "red"))
        if it["mirrored"]:
            pills.append(("Mirrored", "red"))
        if it["unidentified"]:
            pills.append(("Chưa identify", "amber"))
        name, base = it["name"], it["base"]
        sub = base if base and base != name else CLASS_DISPLAY.get(self.cls, self.cls)
        return {"name": name, "sub": sub, "rarity": self.rar, "pills": pills}

    def stats_strip(self):
        it = self.item
        out = []
        d = it.get("dps") or {}
        if d:
            out = [("pDPS", "%.0f" % d["pdps"]), ("eDPS", "%.0f" % d["edps"]), ("DPS", "%.0f" % d["total"]),
                   ("APS", "%.2f" % d["aps"])]
            if d.get("crit"):
                out.append(("Crit", "%.2f%%" % d["crit"]))
            return out
        p = it["props"]
        for k, lab in (("Armour", "Armour"), ("Evasion Rating", "Eva"), ("Energy Shield", "ES")):
            if k in p and _num_int(p[k]) is not None:
                out.append((lab, "%d" % _num_int(p[k])))
        return out

    def snapshot(self):
        return {"header": self.header(), "strip": self.stats_strip(), "mode": self.mode, "cx": self.cx,
                "cx_active": self.cx_active, "view": self.view(),
                "opts": dict(self.opts), "trade_url": self.trade_url(),
                "mods": [dict({k: m[k] for k in ("i", "text", "kind", "stat_id", "value", "min", "checked", "weight")}, roll=m.get("roll"))
                         for m in self.mods],
                "matched_mods": sum(1 for m in self.mods if m["stat_id"]), "bulk": self.bulk}
