"""Live market prices for PoE 2 from poe.ninja (exchange) + poe2scout (currency & uniques), cached locally."""
import json, os, re, time, threading, urllib.request, urllib.parse, urllib.error, statistics
from common import CACHE_DIR, USER_AGENT, log

SCOUT = "https://api.poe2scout.com"
NINJA = "https://poe.ninja/poe2/api/economy"
REPOE_BASES = "https://repoe-fork.github.io/poe2/base_items.min.json"
CACHE_PATH = os.path.join(CACHE_DIR, "prices.json")
BASES_PATH = os.path.join(CACHE_DIR, "base_names.json")
TRADE2_ITEMS = "https://www.pathofexile.com/api/trade2/data/items"
TRADE2_ITEMS_PATH = os.path.join(CACHE_DIR, "trade2_items.json")

# poe.ninja exchange overview "type" values verified live (12 Dec 2026)
NINJA_TYPES = {"Currency": "currency", "Fragments": "fragments", "Runes": "runes", "Essences": "essences",
               "SoulCores": "soulcores", "Ritual": "omens", "Expedition": "expedition", "Breach": "catalysts",
               "Abyss": "abyss", "UncutGems": "gems", "LineageSupportGems": "gems", "Delirium": "delirium",
               "Idols": "idols"}
# poe2scout currency category ApiIds (from /Items/Categories) mapped to our groups
SCOUT_CUR = {"currency": "currency", "fragments": "fragments", "runes": "runes", "essences": "essences",
             "ultimatum": "soulcores", "expedition": "expedition", "ritual": "omens", "vaultkeys": "fragments",
             "breach": "catalysts", "abyss": "abyss", "uncutgems": "gems", "lineagesupportgems": "gems",
             "delirium": "delirium", "incursion": "currency", "idol": "idols", "verisium": "currency", "vaal": "currency"}
SCOUT_UNIQ = ["accessory", "armour", "flask", "jewel", "map", "weapon", "sanctum"]

# ---- Unique pricing (modelled on Exiled Exchange 2: bulk snapshot for instant lookup + live trade2 search)
NINJA_STASH = NINJA + "/stash/current/item/overview"
# poe.ninja stash "type" values, taken from Exiled Exchange 2's namespaceMap.json (UNIQUE namespace)
NINJA_UNIQ = {"UniqueWeapons": "weapon", "UniqueArmours": "armour", "UniqueAccessories": "accessory",
              "UniqueFlasks": "flask", "UniqueCharms": "charm", "UniqueJewels": "jewel",
              "UniqueTablets": "tablet", "UniqueSanctumRelics": "sanctum"}
REF_PATH = os.path.join(CACHE_DIR, "unique_ref.json")      # previous-league snapshot (prices in Divine)
STATS_PATH = os.path.join(CACHE_DIR, "trade2_stats.json")       # GGG /api/trade2/data/stats (mod filters), refreshed every 7 days
STATIC_PATH = os.path.join(CACHE_DIR, "trade2_static.json")     # GGG /api/trade2/data/static (currency exchange ids)
ROLLS_PATH = os.path.join(CACHE_DIR, "unique_rolls.json")     # unique mod roll ranges (min,max) harvested from trade2 listings
LIVE_PATH = os.path.join(CACHE_DIR, "unique_live.json")    # live trade2 price-check cache
TRADE = "https://www.pathofexile.com/api/trade2"
TRADE_WEB = "https://www.pathofexile.com/trade2/search/poe2/"
REF_LEAGUES = ["Fate of the Vaal", "Rise of the Abyssal", "Dawn of the Hunt", "Runes of Aldur", "Forbidden Rites"]
REF_MAX_DIV = 1000        # ignore previous-league reference prices above this many Divine
MIN_QTY_OK = 5          # bulk listing count below which a poe.ninja price is considered unreliable
LIVE_TTL_S = 20 * 60    # live price-check cache lifetime
LIVE_ERR_TTL_S = 90
# trade2 currency ids -> exchange item names (for converting listing prices to Exalted)
TRADE_CUR = {"mirror": "Mirror of Kalandra", "annul": "Orb of Annulment", "regal": "Regal Orb", "vaal": "Vaal Orb",
             "alch": "Orb of Alchemy", "aug": "Orb of Augmentation", "transmute": "Orb of Transmutation",
             "chance": "Orb of Chance", "fracturing-orb": "Fracturing Orb", "artificers": "Artificer's Orb",
             "greater-exalted-orb": "Greater Exalted Orb", "perfect-exalted-orb": "Perfect Exalted Orb",
             "greater-chaos-orb": "Greater Chaos Orb", "perfect-chaos-orb": "Perfect Chaos Orb",
             "greater-regal-orb": "Greater Regal Orb", "perfect-regal-orb": "Perfect Regal Orb",
             "whetstone": "Blacksmith's Whetstone", "scrap": "Armourer's Scrap", "bauble": "Glassblower's Bauble",
             "gcp": "Gemcutter's Prism", "chisel": "Cartographer's Chisel"}

GROUP_LABEL = {"currency": "Currency", "fragments": "Fragments/Keys", "runes": "Runes", "essences": "Essences",
               "soulcores": "Soul Cores", "omens": "Omens", "expedition": "Expedition", "catalysts": "Catalysts (Breach)",
               "abyss": "Abyss", "gems": "Uncut/Lineage Gems", "delirium": "Delirium", "idols": "Idols",
               "unique": "Uniques"}


def http_json(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))



def _trade2_types(d):
    """Exact base-type names ('type') from GGG /api/trade2/data/items."""
    out = set()
    for g in (d or {}).get("result", []):
        for e in g.get("entries", []):
            t = e.get("type")
            if t and not t.startswith("[DNT]"):
                out.add(t)
    return out


class PriceBook:
    def __init__(self, store):
        self.store = store
        self.lock = threading.RLock()
        self.data = {"league": None, "updated": 0, "divine_ex": None, "chaos_ex": None, "items": {},
                     "uniques": {}, "uniq2": {}, "sources": [], "warning": "", "fallback_from": None}
        self.live = {}            # "name|base|c" -> live trade2 price-check result
        self.live_lock = threading.Lock()
        self.live_q = {}          # price-check popup cache (query key -> result)
        self._stats_lock = threading.Lock()
        self._rolls_lock = threading.Lock()
        self._rolls = {}
        try:
            with open(ROLLS_PATH, encoding="utf-8") as f:
                self._rolls = json.load(f)
        except Exception:
            pass
        self._trade_lock = threading.Lock()
        self._trade_next = 0.0    # earliest time of next trade2 request (rate limit)
        self._trade_block = 0.0   # 429 back-off deadline
        # v1.3.7: proactive rate limiting from GGG headers + local request history per policy
        self._rl_rules = {}       # policy -> [(max, period, penalty)]
        self._rl_hist = {}        # policy -> [request timestamps]
        self._rl_seen = {}        # policy -> (hits reported by server, time reported)
        self._inflight = {}       # live_search key -> threading.Event (dedupe identical concurrent queries)
        self._ref_cache = None
        try:
            with open(LIVE_PATH, encoding="utf-8") as f:
                self.live = json.load(f)
        except Exception:
            pass
        self.base_names = set()
        self.trade2_types = set()
        self.repoe_fresh = False  # True once RePoE base names were (re)downloaded successfully this run / cache is recent
        self.busy = False
        self.cx = None            # v1.3.5: cxindex.CurrencyExchangeIndex (GGG Currency Exchange), attached by main
        self.detected_league = None   # newest temp league seen on GGG trade2 (set by datasync.check_league)
        try:
            with open(CACHE_PATH, encoding="utf-8") as f:
                self.data.update(json.load(f))
            log.info("Đã nạp cache giá: %s (%d items, %d uniques)", self.data.get("league"),
                     len(self.data["items"]), len(self.data["uniques"]))
        except FileNotFoundError:
            pass
        except Exception as e:
            log.warning("Cache giá lỗi: %s", e)
        try:
            with open(BASES_PATH, encoding="utf-8") as f:
                self.base_names = set(json.load(f))
        except Exception:
            pass

    # ------------------------------------------------------------ league
    def ninja_leagues(self):
        return [l["name"] for l in http_json(NINJA + "/leagues")]

    def scout_leagues(self):
        return [l["Value"] for l in http_json(SCOUT + "/poe2/Leagues")]

    def ninja_exchange(self, league, typ):
        q = urllib.parse.urlencode({"league": league, "type": typ})
        return http_json("%s/exchange/current/overview?%s" % (NINJA, q))

    def resolve_league(self):
        """Returns (league_used, configured_or_new_league, warning)."""
        want = (self.store.config.get("league") or "auto").strip()
        ninja = []
        try:
            ninja = self.ninja_leagues()
        except Exception as e:
            log.warning("poe.ninja leagues lỗi: %s", e)
        if want.lower() == "auto":
            cands = [l for l in ninja if not l.startswith("HC ") and l not in ("Standard", "Hardcore")
                     and "Early Access" not in l]
            want = self.detected_league or (cands[0] if cands else None)
        if want:
            try:
                d = self.ninja_exchange(want, "Currency")
                if d.get("lines"):
                    return want, want, ""
            except Exception as e:
                log.warning("poe.ninja %s lỗi: %s", want, e)
            try:
                if want in self.scout_leagues():
                    return want, want, ""
            except Exception as e:
                log.warning("poe2scout leagues lỗi: %s", e)
        # fallback: poe2scout's default league
        try:
            realms = http_json(SCOUT + "/Realms")
            fb = next(r["DefaultLeagueValue"] for r in realms if r.get("GameApiId") == "poe2")
        except Exception:
            fb = "Standard"
        warn = ("League '%s' chưa có dữ liệu giá (league mới vừa mở?). Đang tạm dùng giá của '%s'; "
                "app sẽ tự chuyển khi có dữ liệu." % (want, fb)) if want and want != fb else ""
        return fb, want, warn

    # ------------------------------------------------------------ refresh
    def refresh(self):
        if self.busy:
            return False
        self.busy = True
        t0 = time.time()
        try:
            league, wanted, warn = self.resolve_league()
            items, uniques, sources = {}, {}, []
            divine_ex = chaos_ex = None
            # ---- poe2scout (Exalted-denominated)
            try:
                scout_leagues = self.scout_leagues()
            except Exception as e:
                scout_leagues = []
                log.warning("poe2scout không phản hồi: %s", e)
            if league in scout_leagues:
                enc = urllib.parse.quote(league)
                n_c = 0
                for cat, grp in SCOUT_CUR.items():
                    try:
                        d = http_json("%s/poe2/Leagues/%s/Currencies/ByCategory?category=%s&perPage=250" % (SCOUT, enc, cat))
                    except urllib.error.HTTPError as e:
                        if e.code != 404:
                            log.warning("poe2scout %s: %s", cat, e)
                        continue
                    except Exception as e:
                        log.warning("poe2scout %s: %s", cat, e); continue
                    for it in d.get("Items", []):
                        p = it.get("CurrentPrice")
                        if p is None:
                            continue
                        q = it.get("CurrentQuantity") or 0
                        items[it["Text"]] = {"name": it["Text"], "ex": float(p), "qty": q, "units": q,
                                             "group": grp, "src": "poe2scout", "icon": it.get("IconUrl")}
                        n_c += 1
                    time.sleep(0.25)
                if "Divine Orb" in items:
                    divine_ex = items["Divine Orb"]["ex"]
                if "Chaos Orb" in items:
                    chaos_ex = items["Chaos Orb"]["ex"]
                sources.append("poe2scout (%d currency-like)" % n_c)
            # ---- poe.ninja exchange (preferred for exchange items; hourly)
            n_n = 0
            for typ, grp in NINJA_TYPES.items():
                try:
                    d = self.ninja_exchange(league, typ)
                except Exception as e:
                    log.warning("poe.ninja %s: %s", typ, e); continue
                core = d.get("core") or {}
                primary = core.get("primary")
                rates = core.get("rates") or {}
                if primary == "exalted":
                    to_ex = 1.0
                elif rates.get("exalted"):
                    to_ex = float(rates["exalted"])
                else:
                    continue
                if primary == "divine":
                    divine_ex = to_ex
                    if rates.get("chaos"):
                        chaos_ex = to_ex / float(rates["chaos"])
                names = {i["id"]: i for i in d.get("items", [])}
                for ln in d.get("lines", []):
                    meta = names.get(ln["id"])
                    if not meta or ln.get("primaryValue") is None:
                        continue
                    pv = float(ln["primaryValue"])
                    ex = pv * to_ex
                    vol = float(ln.get("volumePrimaryValue") or 0)
                    units = (vol / pv) if pv > 0 else 0
                    prev = items.get(meta["name"])
                    items[meta["name"]] = {"name": meta["name"], "ex": ex, "qty": round(vol, 1), "units": round(units, 1),
                                           "group": grp, "src": "poe.ninja",
                                           "icon": ("https://web.poecdn.com" + meta["image"]) if meta.get("image", "").startswith("/") else meta.get("image"),
                                           "scout_ex": prev["ex"] if prev else None}
                    n_n += 1
                time.sleep(0.25)
            if n_n:
                sources.append("poe.ninja (%d exchange items)" % n_n)
            if divine_ex is None and "Divine Orb" in items:
                divine_ex = items["Divine Orb"]["ex"]
            if chaos_ex is None and "Chaos Orb" in items:
                chaos_ex = items["Chaos Orb"]["ex"]
            uniq2 = {}
            try:
                uniq2, uniques, usrc = self._collect_uniques(league, divine_ex, scout_leagues)
                sources += usrc
            except Exception as e:
                log.exception("Giá unique lỗi: %s", e)
                with self.lock:  # keep the previous unique snapshot rather than wiping it
                    uniq2, uniques = self.data.get("uniq2", {}), self.data.get("uniques", {})
            if not items and not uniques:
                raise RuntimeError("Không lấy được giá nào (cả poe.ninja và poe2scout)")
            with self.lock:
                self.data = {"league": league, "wanted_league": wanted, "updated": time.time(), "divine_ex": divine_ex,
                             "chaos_ex": chaos_ex, "items": items, "uniques": uniques, "uniq2": uniq2, "sources": sources, "warning": warn}
            tmp = CACHE_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False)
            os.replace(tmp, CACHE_PATH)
            log.info("Giá cập nhật: league=%s, %d items, %d uniques, 1 Div=%.1f Ex (%s) trong %.1fs",
                     league, len(items), len(uniques), divine_ex or 0, "; ".join(sources), time.time() - t0)
            if warn:
                log.warning(warn)
            return True
        except Exception as e:
            log.error("Cập nhật giá thất bại: %s", e)
            return False
        finally:
            self.busy = False

    # ------------------------------------------------------------ uniques: bulk snapshot
    # (same idea as Exiled Exchange 2: one bulk snapshot per league for instant lookups by (name, baseType),
    #  poe.ninja = primary, poe2scout = secondary, previous league = fallback while a new league is still empty)
    def _ninja_unique_rows(self, league):
        rows = []
        for typ, cat in NINJA_UNIQ.items():
            try:
                d = http_json("%s?%s" % (NINJA_STASH, urllib.parse.urlencode({"league": league, "type": typ})), timeout=45)
            except Exception as e:
                log.warning("poe.ninja uniques %s/%s: %s", league, typ, e)
                continue
            core = d.get("core") or {}
            prim, rates = core.get("primary"), core.get("rates") or {}
            for ln in d.get("lines") or []:
                pv = ln.get("primaryValue")
                if pv is None or not ln.get("name"):
                    continue
                rows.append({"name": ln["name"], "base": ln.get("baseType") or "", "cat": cat, "pv": float(pv),
                             "prim": prim, "rates": rates, "qty": int(ln.get("listingCount") or 0),
                             "corrupted": bool(ln.get("corrupted")), "icon": ln.get("icon")})
            time.sleep(0.25)
        return rows

    def _scout_unique_rows(self, league):
        rows = []
        enc = urllib.parse.quote(league)
        for cat in SCOUT_UNIQ:
            try:
                d = http_json("%s/poe2/Leagues/%s/Uniques/ByCategory?category=%s&perPage=250" % (SCOUT, enc, cat), timeout=30)
            except Exception as e:
                log.warning("poe2scout uniques %s/%s: %s", league, cat, e)
                continue
            for it in d.get("Items", []):
                p = it.get("CurrentPrice")
                if p is None or not it.get("Name"):
                    continue
                rows.append({"name": it["Name"], "base": it.get("Type") or "", "cat": cat, "pv": float(p), "prim": "exalted",
                             "rates": {}, "qty": int(it.get("CurrentQuantity") or 0), "corrupted": False,
                             "icon": it.get("IconUrl")})
            time.sleep(0.25)
        return rows

    @staticmethod
    def _row_ex(r, divine_ex):
        if r["prim"] == "exalted":
            return r["pv"]
        if r["prim"] == "divine":
            k = r["rates"].get("exalted") or divine_ex
            return r["pv"] * k if k else None
        return None

    @staticmethod
    def _row_div(r, divine_ex):
        if r["prim"] == "divine":
            return r["pv"]
        if r["prim"] == "exalted" and divine_ex:
            return r["pv"] / divine_ex
        return None

    def _scout_divine(self, league):
        try:
            for l in http_json(SCOUT + "/poe2/Leagues"):
                if l.get("Value") == league:
                    return float(l.get("DivinePrice") or 0) or None
        except Exception:
            pass
        return None

    def _load_ref(self, current, scout_leagues):
        """Previous-league unique snapshot (prices stored in Divine). Used only while the new league has too few listings."""
        cfg = str(self.store.config.get("unique_ref_league") or "auto")
        order = [cfg] if cfg.lower() != "auto" else list(REF_LEAGUES)
        order = [l for l in order if l != current]
        ref = self._ref_cache
        if ref is None:
            try:
                with open(REF_PATH, encoding="utf-8") as f:
                    ref = json.load(f)
            except Exception:
                ref = None
        if ref and ref.get("league") in order and ref.get("for") == current and time.time() - ref.get("updated", 0) < 24 * 3600:
            self._ref_cache = ref
            return ref
        for lg in order:
            rows = self._ninja_unique_rows(lg)
            src = "poe.ninja"
            if len(rows) < 30 and lg in scout_leagues:
                rows = self._scout_unique_rows(lg)
                src = "poe2scout"
            if len(rows) < 30:
                continue
            sdiv = None
            out = {}
            for r in rows:
                div = self._row_div(r, None)
                if div is None:
                    sdiv = sdiv or self._scout_divine(lg)
                    div = self._row_div(r, sdiv)
                if div is None or div > REF_MAX_DIV or r["qty"] < 2:
                    continue   # absurd old-league outliers (price-fixers / 1-listing joke prices) are useless as a reference
                key = "%s|%s" % (r["name"], r["base"])
                rec = out.setdefault(key, {"name": r["name"], "base": r["base"], "cat": r["cat"], "icon": r.get("icon"), "v": {}})
                c = "1" if r["corrupted"] else "0"
                old = rec["v"].get(c)
                if old is None or r["qty"] > old["qty"]:
                    rec["v"][c] = {"div": div, "qty": r["qty"]}
            ref = {"league": lg, "for": current, "updated": time.time(), "src": src, "rows": out}
            tmp = REF_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(ref, f, ensure_ascii=False)
            os.replace(tmp, REF_PATH)
            self._ref_cache = ref
            log.info("Đã nạp giá unique league cũ '%s' (%d unique, %s) làm giá tham khảo", lg, len(out), src)
            return ref
        return None

    def _collect_uniques(self, league, divine_ex, scout_leagues):
        uq, srcs = {}, []

        def slot(r):
            rec = uq.setdefault("%s|%s" % (r["name"], r["base"]),
                                {"name": r["name"], "base": r["base"], "cat": r["cat"], "icon": r.get("icon"), "v": {}})
            if not rec.get("icon") and r.get("icon"):
                rec["icon"] = r["icon"]
            return rec["v"].setdefault("1" if r["corrupted"] else "0", {})

        for src, rows in (("poe.ninja", self._ninja_unique_rows(league)),
                          ("poe2scout", self._scout_unique_rows(league) if league in scout_leagues else [])):
            n = 0
            for r in rows:
                ex = self._row_ex(r, divine_ex)
                if ex is None:
                    continue
                v = slot(r)
                if "cur" not in v or r["qty"] > v["cur"]["qty"]:
                    v["cur"] = {"ex": ex, "qty": r["qty"], "src": src}
                    n += 1
            if rows:
                srcs.append("%s uniques (%d dòng)" % (src, n))
        ref = None
        try:
            n_good = sum(1 for rec in uq.values() for v in rec["v"].values() if v.get("cur", {}).get("qty", 0) >= MIN_QTY_OK)
            if n_good < 400:
                ref = self._load_ref(league, scout_leagues)
        except Exception as e:
            log.warning("Không nạp được giá league cũ: %s", e)
        if ref:
            for key, rr in ref["rows"].items():
                rec = uq.setdefault(key, {"name": rr["name"], "base": rr["base"], "cat": rr["cat"], "icon": rr.get("icon"), "v": {}})
                for c, x in rr["v"].items():
                    rec["v"].setdefault(c, {})["ref"] = {"div": x["div"], "qty": x["qty"], "league": ref["league"]}
            srcs.append("giá tham khảo league cũ %s (%d unique)" % (ref["league"], len(ref["rows"])))
        # legacy name-keyed table (loot filter, flipping): effective price of the uncorrupted (else corrupted) variant
        legacy = {}
        for rec in uq.values():
            v = rec["v"].get("0") or rec["v"].get("1")
            e = self._effective(v, divine_ex) if v else None
            if not e:
                continue
            k = rec["name"] if rec["name"] not in legacy else "%s (%s)" % (rec["name"], rec["base"])
            legacy[k] = {"name": rec["name"], "base": rec["base"], "ex": e["ex"], "qty": e["qty"], "cat": rec["cat"],
                         "src": e["src"], "icon": rec.get("icon"), "conf": e["conf"]}
        return uq, legacy, srcs

    @staticmethod
    def _effective(v, divine_ex):
        """Pick the best bulk estimate: this league (if enough listings) > previous league converted via Divine > thin data."""
        cur, ref = v.get("cur"), v.get("ref")
        ref_ex = ref["div"] * divine_ex if (ref and divine_ex) else None
        if cur and cur["qty"] >= MIN_QTY_OK:
            e = {"ex": cur["ex"], "qty": cur["qty"], "src": cur["src"], "conf": "ok"}
        elif ref_ex is not None:
            e = {"ex": ref_ex, "qty": ref["qty"], "src": "ref:" + ref["league"], "conf": "ref"}
        elif cur:
            e = {"ex": cur["ex"], "qty": cur["qty"], "src": cur["src"], "conf": "low"}
        else:
            return None
        e["cur"] = cur
        e["ref_ex"] = ref_ex
        e["ref_league"] = ref["league"] if ref else None
        return e

    def lookup_unique(self, name, base=None, corrupted=None):
        """O(1) lookup by (name, baseType) so Ctrl+C stays instant; same-name uniques on different bases are kept apart."""
        with self.lock:
            uq = self.data.get("uniq2") or {}
            div = self.data.get("divine_ex")
            rec = uq.get("%s|%s" % (name, base)) if base else None
            if rec is None:
                same = [r for r in uq.values() if r["name"] == name]
                rec = same[0] if same else None
            if rec is None:
                return self.data["uniques"].get(name)
            want = "1" if corrupted else "0"
            v = rec["v"].get(want)
            fallback = False
            if v is None or not self._effective(v, div):
                other = rec["v"].get("0" if want == "1" else "1")
                if other is None:
                    return None
                v, fallback = other, True
            e = self._effective(v, div)
            if not e:
                return None
            other_v = rec["v"].get("0" if want == "1" else "1")
            oe = self._effective(other_v, div) if other_v and not fallback else None
            e.update({"name": rec["name"], "base": rec["base"], "cat": rec["cat"], "icon": rec.get("icon"),
                      "corrupted": (want == "1") != fallback, "variant_fallback": fallback,
                      "other_variant_ex": oe["ex"] if oe else None})
            return e

    def uniques_by_base(self, base):
        out = []
        with self.lock:
            div = self.data.get("divine_ex")
            for rec in (self.data.get("uniq2") or {}).values():
                if rec["base"] != base:
                    continue
                e = self._effective(rec["v"].get("0") or rec["v"].get("1") or {}, div)
                if e:
                    out.append({"name": rec["name"], "base": base, "ex": e["ex"], "qty": e["qty"], "src": e["src"], "conf": e["conf"]})
        out.sort(key=lambda u: -u["ex"])
        return out

    # ------------------------------------------------------------ uniques: live trade2 price check
    def live_blocked_for(self):
        return max(0.0, self._trade_block - time.time())

    def _trade_league(self):
        return self.data.get("wanted_league") or self.data.get("league")

    @staticmethod
    def _live_key(name, base, corrupted):
        return "%s|%s|%d" % (name, base or "", 1 if corrupted else 0)

    def live_cached(self, name, base, corrupted=False):
        with self.live_lock:
            r = self.live.get(self._live_key(name, base, corrupted))
        if not r:
            return None
        ttl = LIVE_ERR_TTL_S if r.get("error") else LIVE_TTL_S
        if time.time() - r.get("t", 0) > ttl or r.get("league") != self._trade_league():
            return None
        return r

    @staticmethod
    def _rl_policy(path):
        p = path.split("?", 1)[0].lstrip("/")
        return p.split("/", 1)[0] or "trade"

    def _rl_wait(self, policy):
        """Seconds to wait before the next request of this policy so that every GGG rule keeps >= 1 slot of headroom.
        Uses the server-reported hit count per rule (covers other apps on the same IP) decayed by the time since."""
        now = time.time()
        wait = max(0.0, self._trade_next - now)
        for mx, per, _pen, hits, t_seen in self._rl_rules.get(policy) or []:
            cap = max(1, mx - 1)
            age = now - t_seen
            if hits >= cap and age < per:
                # conservative: hits decay over the window; wait until the window has had time to free a slot
                wait = max(wait, per - age + 0.3 if per <= 60 else min(per - age, 60) + 0.3)
        # local history: protects the very first requests before any header was seen and bursts within one window
        hist = [t for t in self._rl_hist.get(policy, []) if now - t < 3600]
        self._rl_hist[policy] = hist
        if len([t for t in hist if now - t < 10]) >= 4:
            recent = sorted(t for t in hist if now - t < 10)
            wait = max(wait, recent[-4] + 10 - now + 0.3)
        return wait

    def _rl_update(self, policy, h):
        now = time.time()
        try:
            rules_h = h.get("X-Rate-Limit-Ip") or h.get("X-Rate-Limit-Account") or ""
            state_h = h.get("X-Rate-Limit-Ip-State") or h.get("X-Rate-Limit-Account-State") or ""
            rules = []
            for rl in [x for x in rules_h.split(",") if x.strip()]:
                mx, per, pen = [int(float(x)) for x in rl.split(":")[:3]]
                rules.append([mx, per, pen])
            states = []
            for st in [x for x in state_h.split(",") if x.strip()]:
                parts = [int(float(x)) for x in st.split(":")]
                states.append((parts[0] if parts else 0, parts[2] if len(parts) >= 3 else 0))
            if rules:
                out = []
                for i, (mx, per, pen) in enumerate(rules):
                    hits, restr = states[i] if i < len(states) else (0, 0)
                    out.append((mx, per, pen, hits, now))
                    if restr > 0:
                        self._trade_block = max(self._trade_block, now + restr)
                        log.warning("trade2 %s: server báo đang bị hạn chế %ds", policy, restr)
                self._rl_rules[policy] = out
        except Exception as e:
            log.debug("rate-limit headers: %s", e)

    def _trade_http(self, path, body=None):
        policy = self._rl_policy(path)
        with self._trade_lock:
            now = time.time()
            if now < self._trade_block:
                left = int(self._trade_block - now + 1)
                raise RuntimeError("Trade API đang giới hạn tốc độ, thử lại sau ~%ds" % left)
            wait = self._rl_wait(policy)
            if wait > 8:
                # v1.3.7: don't burn the last slot / don't queue long waits -> tell the user instead of risking a 429 lockout
                raise RuntimeError("Trade API sắp chạm giới hạn tốc độ, thử lại sau ~%ds" % int(wait + 1))
            if wait > 0:
                time.sleep(wait)
            hdr = {"User-Agent": USER_AGENT, "Accept": "application/json"}
            data = None
            if body is not None:
                data = json.dumps(body).encode("utf-8")
                hdr["Content-Type"] = "application/json"
            req = urllib.request.Request(TRADE + path, data=data, headers=hdr)
            self._rl_hist.setdefault(policy, []).append(time.time())
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    h = r.headers
                    out = json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                self._rl_update(policy, e.headers or {})
                if e.code == 429:
                    ra = float(e.headers.get("Retry-After") or 60)
                    self._trade_block = max(self._trade_block, time.time() + ra)
                    raise RuntimeError("Trade API giới hạn tốc độ (429), thử lại sau %ds" % int(ra))
                if e.code in (401, 403):
                    raise RuntimeError("Trade API từ chối (HTTP %d — Cloudflare/chặn)" % e.code)
                raise RuntimeError("Trade API lỗi HTTP %d" % e.code)
            self._rl_update(policy, h)
            self._trade_next = time.time() + 1.0
            return out

    def _listing_ex(self, price):
        try:
            amt = float(price.get("amount") or 0)
        except Exception:
            return None
        cur = price.get("currency")
        if amt <= 0 or not cur:
            return None
        if cur == "exalted":
            u = 1.0
        elif cur == "divine":
            u = self.data.get("divine_ex")
        elif cur == "chaos":
            u = self.data.get("chaos_ex")
        else:
            nm = TRADE_CUR.get(cur)
            it = self.data["items"].get(nm) if nm else None
            u = it["ex"] if it else None
        return amt * u if u else None

    @staticmethod
    def price_stats(exs):
        """Exiled-Exchange-2 style summary of ascending-sorted listing prices, with lowball/price-fixer removal."""
        p = sorted(x for x in exs if x and x > 0)
        if not p:
            return None
        dropped = 0
        while len(p) >= 4 and dropped < 3:
            ref = statistics.median(p[1:min(len(p), 6)])
            if p[0] < 0.4 * ref:
                p.pop(0)
                dropped += 1
            else:
                break
        top = p[:10]
        return {"low": p[0], "est": statistics.median(p[:min(5, len(p))]), "med": statistics.median(top), "high": top[-1],
                "n": len(p), "dropped": dropped, "prices": [round(x, 2) for x in top]}

    # ------------------------------------------------------------ trade2 helpers (v1.3: listings, stats, exchange)
    @staticmethod
    def parse_age(ts):
        """ISO timestamp -> (relative age string like '5m' / '2h' / '3d', epoch seconds)."""
        try:
            import datetime as _dt
            s = str(ts).replace("Z", "+00:00")
            t = _dt.datetime.fromisoformat(s).timestamp()
        except Exception:
            return "?", 0
        d = max(0, time.time() - t)
        if d < 60:
            return "<1m", t
        if d < 3600:
            return "%dm" % (d // 60), t
        if d < 86400:
            return "%dh" % (d // 3600), t
        if d < 86400 * 14:
            return "%dd" % (d // 86400), t
        if d < 86400 * 60:
            return "%dw" % (d // (86400 * 7)), t
        return "%dmo" % (d // (86400 * 30)), t

    def _mk_listing(self, r, status):
        li = r.get("listing") or {}
        it = r.get("item") or {}
        pr = li.get("price") or {}
        ex = self._listing_ex(pr)
        age, ts = self.parse_age(li.get("indexed"))
        acc = li.get("account") or {}
        try:
            amt = float(pr.get("amount") or 0)
        except Exception:
            amt = 0
        return {"price_amount": amt, "price_currency": pr.get("currency") or "?", "price_ex": ex, "indexed": age,
                "indexed_ts": ts, "ilvl": it.get("ilvl"), "corrupted": bool(it.get("corrupted")),
                "instant": bool(status == "securable" or "fee" in li), "account": acc.get("name") or "",
                "online": bool(acc.get("online")), "whisper": li.get("whisper") or ""}

    def trade_search(self, league, body, statuses=("securable", "available"), want=8, stop_at=3):
        """Run a trade2 item search (cheapest first) and return deduplicated listings (one per account) + stats."""
        enc = urllib.parse.quote(league)
        best = None
        # v1.3.7: one status only -> at most 1 search + 1 fetch per price check (no fallback search on the 2nd status)
        for status in tuple(statuses)[:1]:
            body["query"]["status"] = {"option": status}
            s = self._trade_http("/search/poe2/" + enc, body)
            total = int(s.get("total") or 0)
            res = {"status": status, "total": total, "n": 0, "listings": [],
                   "url": TRADE_WEB + enc + "/" + str(s.get("id"))}
            ids = (s.get("result") or [])[:10]
            if ids:
                f = self._trade_http("/fetch/%s?query=%s&realm=poe2" % (",".join(ids), s["id"]))
                for r in (f.get("result") or [])[:3]:
                    if r and (r.get("item") or {}).get("rarity") == "Unique":
                        self.harvest_rolls(r["item"])
                        break
                rows = [self._mk_listing(r, status) for r in (f.get("result") or []) if r]
                rows = [x for x in rows if x["price_ex"]]
                rows.sort(key=lambda x: x["price_ex"])
                seen, dedup = set(), []
                for x in rows:
                    k = x["account"] or id(x)
                    if k in seen:
                        continue
                    seen.add(k)
                    dedup.append(x)
                st = self.price_stats([x["price_ex"] for x in dedup])
                if st:
                    res.update(st)
                res["listings"] = dedup[:max(want, 1)]
                res["n"] = res.get("n", 0) if st else 0
            if best is None or res["n"] > best["n"]:
                best = res
            if res["n"] >= stop_at:
                break
        return best

    # ---- unique roll ranges: a normal Ctrl+C has no "(min-max)" text, but every trade2 listing of a unique carries the
    # (min,max) magnitudes of each mod, so we harvest them from the listings we fetch anyway and cache them on disk.
    ROLLS_TTL_S = 14 * 86400

    @staticmethod
    def _plain_desc(desc):
        return re.sub(r"\[([^\]|]*\|)?([^\]]*)\]", r"\2", desc or "")

    def harvest_rolls(self, it):
        try:
            name, base = it.get("name"), it.get("baseType") or it.get("typeLine")
            if not name or not base or it.get("rarity") != "Unique":
                return
            key = "%s|%s" % (name, base)
            with self._rolls_lock:
                cur = self._rolls.get(key)
                if cur and time.time() - cur.get("t", 0) < self.ROLLS_TTL_S:
                    return
                mods = {}
                for grp in ("implicitMods", "explicitMods"):
                    for m in it.get(grp) or []:
                        h = (m.get("hash") or "").replace("stat.", "", 1)
                        mags = []
                        for mm in (m.get("mods") or [])[:1]:
                            for g in mm.get("magnitudes") or []:
                                mags.append([float(g["min"]), float(g["max"])])
                        if h and mags:
                            mods[h] = {"r": mags, "t": self.norm_mod(self._plain_desc(m.get("description")))}
                if mods:
                    self._rolls[key] = {"t": time.time(), "mods": mods}
                    tmp = ROLLS_PATH + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as f:
                        json.dump(self._rolls, f, ensure_ascii=False)
                    os.replace(tmp, ROLLS_PATH)
        except Exception as e:
            log.warning("harvest rolls: %s", e)

    def unique_rolls(self, name, base):
        with self._rolls_lock:
            return (self._rolls.get("%s|%s" % (name, base)) or {}).get("mods")

    def trade_static_ids(self):
        """currency / stackable item name -> trade2 exchange id (cached 7 days in user/cache/trade2_static.json)."""
        m = getattr(self, "_static_ids", None)
        if m:
            return m
        d = self._cached_json(STATIC_PATH, "/data/static", 7)
        m = {}
        for g in d.get("result") or []:
            for e in g.get("entries") or []:
                if e.get("id") and e.get("text"):
                    m[e["text"]] = e["id"]
        self._static_ids = m
        return m

    def _cached_json(self, path, api_path, ttl_days):
        try:
            if time.time() - os.path.getmtime(path) < ttl_days * 86400:
                with open(path, encoding="utf-8") as f:
                    return json.load(f)
        except Exception:
            pass
        try:
            d = self._trade_http(api_path)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False)
            os.replace(tmp, path)
            return d
        except Exception as e:
            log.warning("trade2 %s: %s", api_path, e)
            try:
                with open(path, encoding="utf-8") as f:
                    return json.load(f)     # stale cache is better than nothing
            except Exception:
                return {}

    @staticmethod
    def norm_mod(text):
        t = re.sub(r"[+-]?\d+(?:\.\d+)?", "#", text or "")
        return re.sub(r"\s+", " ", t).strip().lower()

    def trade_stat_index(self):
        """normalized stat text -> {group: [(id, local?)]} from GGG /data/stats (cached 7 days)."""
        idx = getattr(self, "_stat_idx", None)
        if idx is not None:
            return idx
        with self._stats_lock:
            idx = getattr(self, "_stat_idx", None)
            if idx is not None:
                return idx
            d = self._cached_json(STATS_PATH, "/data/stats", 7)
            idx = {}
            for g in d.get("result") or []:
                grp = g.get("id")
                for e in g.get("entries") or []:
                    txt = e.get("text") or ""
                    local = "(local)" in txt.lower()
                    base = self.norm_mod(re.sub(r"\s*\(local\)\s*$", "", txt, flags=re.I))
                    idx.setdefault(base, {}).setdefault(grp, []).append((e["id"], local))
            self._stat_idx = idx
            log.info("trade2 stats: %d dòng mod đã nạp", len(idx))
            return idx

    def match_stat(self, text, kind="explicit", prefer_local=False):
        """Map one item mod line to a trade2 stat id (or None)."""
        idx = self.trade_stat_index()
        groups = {"explicit": ["explicit", "fractured", "desecrated", "crafted"], "implicit": ["implicit", "explicit"],
                  "rune": ["rune", "explicit"], "enchant": ["enchant"]}.get(kind, ["explicit"])
        for cand, negate in ((self.norm_mod(text), False), (self.norm_mod(text).replace(" reduced ", " increased "), True),
                             (self.norm_mod(text).replace(" less ", " more "), True)):
            ent = idx.get(cand)
            if not ent:
                continue
            for g in groups:
                opts = ent.get(g)
                if opts:
                    pick = next((o for o in opts if o[1] == bool(prefer_local)), opts[0])
                    return pick[0], negate
        return None, False

    def exchange_search(self, league, want_id, have_id, n=10):
        """Currency exchange listings (cheapest first): price of ONE want_id unit paid in have_id."""
        enc = urllib.parse.quote(league)
        body = {"query": {"status": {"option": "online"}, "have": [have_id], "want": [want_id]},
                "sort": {"have": "asc"}, "engine": "new"}
        s = self._trade_http("/exchange/poe2/" + enc, body)
        rows = []
        for r in (s.get("result") or {}).values():
            li = (r or {}).get("listing") or {}
            for o in li.get("offers") or []:
                try:
                    pay, get = o["exchange"], o["item"]
                    unit = float(pay["amount"]) / float(get["amount"])
                except Exception:
                    continue
                age, ts = self.parse_age(li.get("indexed"))
                acc = li.get("account") or {}
                on = acc.get("online") or {}
                rows.append({"price_amount": round(unit, 4), "price_currency": have_id, "indexed": age, "indexed_ts": ts,
                             "price_ex": None, "stock": get.get("stock"), "account": acc.get("name") or "",
                             "online": bool(on), "afk": on.get("status") == "afk", "ilvl": None, "corrupted": False,
                             "instant": False, "whisper": li.get("whisper") or "", "pay": pay["amount"], "get": get["amount"]})
        u = 1.0 if have_id == "exalted" else (self.data.get("divine_ex") if have_id == "divine" else
                                              (self.data.get("chaos_ex") if have_id == "chaos" else None))
        for x in rows:
            x["price_ex"] = x["price_amount"] * u if u else None
        rows.sort(key=lambda x: (x["price_ex"] or 1e18))
        seen, dedup = set(), []
        for x in rows:
            if x["account"] in seen:
                continue
            seen.add(x["account"])
            dedup.append(x)
        res = {"status": "exchange", "total": int(s.get("total") or len(rows)), "listings": dedup[:n],
               "url": TRADE_WEB.replace("/search/", "/exchange/") + enc + "?q=" + urllib.parse.quote(
                   json.dumps({"query": {"status": {"option": "online"}, "have": [have_id], "want": [want_id]}}, separators=(",", ":"))),
               "n": 0}
        st = self.price_stats([x["price_ex"] for x in dedup])
        if st:
            res.update(st)
        return res

    # ------------------------------------------------------------ generic live search with cache (price-check popup)
    def _live_q_path(self):
        return os.path.join(CACHE_DIR, "pricecheck_live.json")

    def _load_live_q(self):
        if getattr(self, "_live_q_loaded", False):
            return
        self._live_q_loaded = True
        try:
            with open(self._live_q_path(), encoding="utf-8") as f:
                d = json.load(f)
            now = time.time()
            for k, v in (d or {}).items():
                if isinstance(v, dict) and now - v.get("t", 0) < LIVE_TTL_S and k not in self.live_q:
                    self.live_q[k] = v
        except Exception:
            pass

    def _save_live_q(self):
        try:
            now = time.time()
            d = {k: v for k, v in self.live_q.items() if not v.get("error") and now - v.get("t", 0) < LIVE_TTL_S}
            tmp = self._live_q_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False)
            os.replace(tmp, self._live_q_path())
        except Exception as e:
            log.debug("save pricecheck cache: %s", e)

    def live_search(self, key, runner, force=False):
        """runner(league) -> result dict. Cached for LIVE_TTL_S (persisted across restarts; errors are not cached
        except briefly). Identical concurrent queries share one request. Blocking: call from a worker."""
        league = self._trade_league()
        with self.live_lock:
            self._load_live_q()
            c = self.live_q.get(key)
            ev = self._inflight.get(key)
        if c and not force and c.get("league") == league and not c.get("error") and time.time() - c["t"] < LIVE_TTL_S:
            return dict(c, cached=True)
        if ev is not None and not force:
            ev.wait(30)
            with self.live_lock:
                c = self.live_q.get(key)
            if c and c.get("league") == league:
                return dict(c, cached=True)
        mine = threading.Event()
        with self.live_lock:
            self._inflight[key] = mine
        res = {"t": time.time(), "league": league}
        try:
            if not league:
                raise RuntimeError("Chưa biết league")
            res.update(runner(league))
        except Exception as e:
            res["error"] = str(e)
            log.warning("Live trade2 (%s): %s", key[:60], e)
        finally:
            with self.live_lock:
                if self._inflight.get(key) is mine:
                    self._inflight.pop(key, None)
            mine.set()
        with self.live_lock:
            if res.get("error"):
                # keep a previous good result if we have one; never cache failures as the answer
                old = self.live_q.get(key)
                if old and not old.get("error") and time.time() - old.get("t", 0) < LIVE_TTL_S:
                    return dict(old, cached=True, stale_error=res["error"])
            else:
                self.live_q[key] = res
            now = time.time()
            self.live_q = {k: v for k, v in self.live_q.items() if v.get("t", 0) > now - 3600}
            self._save_live_q()
        return res

    def _live_query(self, name, base, status, corrupted):
        q = {"status": {"option": status}, "name": name, "stats": [{"type": "and", "filters": []}],
             "filters": {"trade_filters": {"filters": {"collapse": {"option": "true"}}}}}
        if base:
            q["type"] = base
        if corrupted is not None:
            q["filters"]["misc_filters"] = {"filters": {"corrupted": {"option": "true" if corrupted else "false"}}}
        return {"query": q, "sort": {"price": "asc"}}

    def _live_search(self, league, name, base, corrupted):
        body = self._live_query(name, base, "securable", bool(corrupted))
        return self.trade_search(league, body)

    def live_unique(self, name, base, corrupted=False, force=False):
        """Blocking live price check on pathofexile.com/api/trade2 (call from a worker thread). Cached for 20 min."""
        if not force:
            c = self.live_cached(name, base, corrupted)
            if c:
                return c
        league = self._trade_league()
        res = {"t": time.time(), "league": league, "name": name, "base": base, "corrupted": bool(corrupted)}
        try:
            if not league:
                raise RuntimeError("Chưa biết league")
            res.update(self._live_search(league, name, base, corrupted))
        except Exception as e:
            res["error"] = str(e)
            log.warning("Live trade2 '%s': %s", name, e)
        with self.live_lock:
            self.live[self._live_key(name, base, corrupted)] = res
            now = time.time()
            self.live = {k: v for k, v in self.live.items()
                         if v.get("t", 0) > now - (LIVE_ERR_TTL_S if v.get("error") else 2 * 3600)}
            try:
                tmp = LIVE_PATH + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.live, f, ensure_ascii=False)
                os.replace(tmp, LIVE_PATH)
            except Exception:
                pass
        if not res.get("error"):
            log.info("Live trade2 %s (%s): %s listing, rẻ nhất %.1f Ex, ước tính %.1f Ex", name, base, res.get("total"),
                     res.get("low") or 0, res.get("est") or 0)
        return res

    def ensure_trade2_types(self, max_age_days=7):
        """v1.3.3: official live PoE 2 base types from GGG trade2 (cached trade2_items.json, refresh every 7 days).
        Returns the set of valid 'type' names, or an empty set if neither download nor cache is available."""
        fresh = False
        try:
            fresh = time.time() - os.path.getmtime(TRADE2_ITEMS_PATH) < max_age_days * 86400
        except OSError:
            pass
        if fresh and not self.trade2_types:
            try:
                with open(TRADE2_ITEMS_PATH, encoding="utf-8") as f:
                    self.trade2_types = _trade2_types(json.load(f))
            except Exception:
                self.trade2_types = set()
        if fresh and self.trade2_types:
            return self.trade2_types
        try:
            d = http_json(TRADE2_ITEMS, timeout=40)
            types = _trade2_types(d)
            if len(types) < 500:
                raise RuntimeError("danh sách trade2 items quá ngắn (%d)" % len(types))
            tmp = TRADE2_ITEMS_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False)
            os.replace(tmp, TRADE2_ITEMS_PATH)
            self.trade2_types = types
            log.info("Đã tải %d base type từ GGG trade2 /data/items", len(types))
            return types
        except Exception as e:
            log.warning("Không tải được trade2 /data/items: %s", e)
        if not self.trade2_types:
            try:
                with open(TRADE2_ITEMS_PATH, encoding="utf-8") as f:
                    self.trade2_types = _trade2_types(json.load(f))
                log.info("Dùng cache trade2_items.json cũ (%d base type)", len(self.trade2_types))
            except Exception:
                pass
        return self.trade2_types

    def ensure_base_names(self, max_age_h=24, force=False):
        """Valid in-game base type names (RePoE PoE2 export). v1.3.3: refreshed daily and freshness tracked,
        because a stale cache still listed bases removed from the game (e.g. 'Armoured Cap')."""
        try:
            if not force and self.base_names and time.time() - os.path.getmtime(BASES_PATH) < max_age_h * 3600:
                self.repoe_fresh = True
                return self.base_names
        except OSError:
            pass
        try:
            d = http_json(REPOE_BASES, timeout=60)
            names = sorted({v["name"] for v in d.values() if v.get("release_state") == "released" and v.get("name")})
            with open(BASES_PATH, "w", encoding="utf-8") as f:
                json.dump(names, f)
            self.base_names = set(names)
            self.repoe_fresh = True
            log.info("Đã tải %d base type hợp lệ từ RePoE", len(names))
        except Exception as e:
            try:
                self.repoe_fresh = bool(self.base_names) and time.time() - os.path.getmtime(BASES_PATH) < max_age_h * 3600
            except OSError:
                self.repoe_fresh = False
            log.warning("Không tải được base names RePoE: %s (dùng cache cũ: %d, còn mới: %s)", e, len(self.base_names), self.repoe_fresh)
        return self.base_names

    def filter_base_sets(self):
        """(valid_dynamic, base_known) for filter generation.
        valid_dynamic: exact GGG trade2 'type' names; dynamic BaseType rules may only use these.
        base_known: trade2 types + fresh RePoE names (RePoE also knows Gold, keys, lineage gems, unique-only bases
        that trade2 does not list) -- used to sanitize the copied base filter. None if RePoE is stale/unavailable
        (then the base filter copy is left untouched rather than risk dropping valid names)."""
        t2 = self.ensure_trade2_types()
        rep = self.ensure_base_names(force=True)  # always re-download: a cached copy can predate a patch that removed bases
        valid = set(t2) if t2 else set(rep)
        if not t2:
            log.warning("Filter: không có danh sách trade2 items — kiểm tra BaseType bằng RePoE (%d tên)", len(rep))
        known = None
        if rep and self.repoe_fresh:
            known = set(t2) | set(rep)
        elif not t2 and rep:
            known = set(rep)
        return valid, known

    # ------------------------------------------------------------ lookup
    def fmt(self, ex):
        if ex is None:
            return "?"
        d = self.data.get("divine_ex")
        if d and ex >= d * 0.95:
            return "%.1f Div (~%s Ex)" % (ex / d, _n(ex))
        return "%s Ex" % _n(ex)

    def fmt2(self, ex):
        """Always show Exalted, and Divine when it is meaningful (>= 0.1 Div)."""
        if ex is None:
            return "?"
        d = self.data.get("divine_ex")
        if d and ex >= d * 0.1:
            return "%s Ex ≈ %.2f Div" % (_n(ex), ex / d)
        return "%s Ex" % _n(ex)

    def lookup_item(self, name):
        with self.lock:
            return self.data["items"].get(name)

    def cx_lookup(self, *names):
        """v1.3.5: Currency Exchange record for an item name (GGG CX index, poe.ninja/poe2scout fallback), or None."""
        if self.cx is not None:
            try:
                return self.cx.lookup(*names)
            except Exception as e:
                log.warning("cx lookup: %s", e)
        for n in names:
            p = self.lookup_item(n) if n else None
            if p and p.get("ex"):
                return {"name": n, "listed": True, "ex": float(p["ex"]), "src": p.get("src") or "poe.ninja", "hour": None,
                        "index_updated": self.data.get("updated"), "vol": p.get("units", 0) or 0, "conf": "ok",
                        "stale": False, "fallback": True, "divine_ex": self.data.get("divine_ex"),
                        "chaos_ex": self.data.get("chaos_ex"), "league": self.data.get("league")}
        return None

    def summary(self):
        with self.lock:
            d = self.data
            return {"league": d.get("league"), "wanted_league": d.get("wanted_league"), "updated": d.get("updated"),
                    "divine_ex": d.get("divine_ex"), "chaos_ex": d.get("chaos_ex"), "n_items": len(d["items"]),
                    "n_uniques": len(d["uniques"]), "sources": d.get("sources", []), "warning": d.get("warning", ""),
                    "busy": self.busy,
                    "n_unique_live_league": sum(1 for r in (d.get("uniq2") or {}).values() for v in r["v"].values()
                                                if (v.get("cur") or {}).get("qty", 0) >= MIN_QTY_OK),
                    "unique_ref_league": next((v["ref"]["league"] for r in (d.get("uniq2") or {}).values()
                                               for v in r["v"].values() if v.get("ref")), None),
                    "live_cached": len(self.live), "trade_blocked_s": int(self.live_blocked_for()),
                    "cx": self.cx.summary() if self.cx is not None else None}

    def search(self, q="", group="", limit=300):
        q = (q or "").lower()
        with self.lock:
            rows = []
            for v in self.data["items"].values():
                if group and group != v["group"]:
                    continue
                if q and q not in v["name"].lower():
                    continue
                rows.append({"name": v["name"], "ex": v["ex"], "qty": v.get("units", v["qty"]), "group": GROUP_LABEL.get(v["group"], v["group"]),
                             "src": v["src"], "icon": v.get("icon")})
            if not group or group == "unique":
                div = self.data.get("divine_ex")
                for rec in (self.data.get("uniq2") or {}).values():
                    if q and q not in rec["name"].lower() and q not in rec["base"].lower():
                        continue
                    for c, v in rec["v"].items():
                        e = self._effective(v, div)
                        if not e:
                            continue
                        tag = {"ok": "", "ref": " · tham khảo league cũ", "low": " · ít listing"}[e["conf"]]
                        rows.append({"name": "%s (%s)%s" % (rec["name"], rec["base"], " [Corrupted]" if c == "1" else ""),
                                     "ex": e["ex"], "qty": e["qty"], "group": "Unique " + rec["cat"],
                                     "src": e["src"] + tag, "icon": rec.get("icon")})
        rows.sort(key=lambda r: -r["ex"])
        for r in rows:
            r["fmt"] = self.fmt(r["ex"])
        return rows[:limit]


def _n(x):
    if x >= 100:
        return "{:,.0f}".format(x)
    if x >= 10:
        return "%.0f" % x
    if x >= 1:
        return "%.1f" % x
    return "%.2f" % x
