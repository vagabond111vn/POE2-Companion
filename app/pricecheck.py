"""Exiled-Exchange-2 style price check model for the Ctrl+C popup (v1.3).

One PriceCheck object per copied item: parsed item facts, instant bulk price (poe.ninja / poe2scout cache),
trade2 mod filters (matched against GGG /api/trade2/data/stats) and the live listings (trade2 search / exchange).
No build scoring here - the popup is a pure price check.
"""
import copy, json, math, re, threading, time, urllib.parse

from common import log
from itemparser import parse_item, CURRENCY_CLASSES, _RULES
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
# extra market weights (on top of presets.MARKET_WEIGHTS) used only to pick which mods to pre-check on rares
EXTRA_WEIGHTS = {"flat_phys": 2.0, "flat_ele": 2.0, "lightning_dmg": 1.2, "cold_dmg": 1.2, "fire_dmg": 1.2, "ele_dmg": 1.2,
                 "attack_dmg": 1.0, "melee_dmg": 1.0, "proj_dmg": 1.0, "armour_pct": 1.0, "evasion_pct": 1.0,
                 "life_leech": 1.0, "str": 0.8, "dex": 0.8, "int": 0.8, "mana": 0.6, "life_regen": 0.8, "block": 0.8}
CLASS_DISPLAY = {"Quarterstaves": "Quarterstaff"}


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
        if self.mode in ("unique", "rare", "waystone"):
            try:
                self._build_mods()
            except Exception as e:
                log.warning("price-check mods: %s", e)
        self.bulk = self._bulk()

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
        if cls in CATEGORY:
            return "rare"
        return "other"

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
        # Rare / Magic: pre-check the few mods that matter most on the market (Exiled Exchange 2 does the same)
        if self.mode == "rare" and self.rar in ("Rare", "Magic"):
            cand = sorted([r for r in rows if r["kind"] == "explicit" and r["stat_id"] and r["weight"] >= 1.0],
                          key=lambda r: -r["weight"])
            for r in cand[:MAX_CHECKED]:
                r["checked"] = True
        self.mods = rows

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

    def cycle_corrupted(self):
        with self.lock:
            self.opts["corrupted"] = {"no": "yes", "yes": "any", "any": "no"}[self.opts["corrupted"]]
            self.changed = True

    def toggle_opt(self, key):
        with self.lock:
            self.opts[key] = not self.opts[key]
            self.changed = True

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

    def run_live_sync(self, force=False):
        with self.lock:
            self.busy = True
            self.changed = False
        self._run(force)

    def _run(self, force):
        pr = self.prices
        try:
            if self.mode == "currency":
                want, have = self._exchange_ids()
                if not want:
                    res = {"t": time.time(), "unsupported": True, "listings": [], "n": 0, "total": 0}
                else:
                    key = "ex|%s|%s|%s" % (pr._trade_league(), want, have)
                    res = pr.live_search(key, lambda lg: pr.exchange_search(lg, want, have), force)
            else:
                body = self.build_body()
                key = "q|%s|%s" % (pr._trade_league(), json.dumps(body, sort_keys=True))
                res = pr.live_search(key, lambda lg: pr.trade_search(lg, copy.deepcopy(body)), force)
        except Exception as e:
            log.exception("price-check live: %s", e)
            res = {"t": time.time(), "error": str(e), "listings": [], "n": 0, "total": 0}
        with self.lock:
            self.live = res
            self.busy = False
        log.info("Price-check %s (%s): %s", self.item["name"], self.mode,
                 ("lỗi: " + res["error"]) if res.get("error") else "%s listing, ước tính %s" % (
                     res.get("total"), ("%.1f Ex" % res["est"]) if res.get("est") else "-"))
        self._notify()

    # ------------------------------------------------------------------ view model for the popup / API
    def view(self):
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
        return {"header": self.header(), "strip": self.stats_strip(), "mode": self.mode, "view": self.view(),
                "opts": dict(self.opts), "trade_url": self.trade_url(),
                "mods": [{k: m[k] for k in ("i", "text", "kind", "stat_id", "value", "min", "checked", "weight")}
                         for m in self.mods],
                "matched_mods": sum(1 for m in self.mods if m["stat_id"]), "bulk": self.bulk}
