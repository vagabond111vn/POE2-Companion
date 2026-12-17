"""Live market prices for PoE 2 from poe.ninja (exchange) + poe2scout (currency & uniques), cached locally."""
import json, os, time, threading, urllib.request, urllib.parse, urllib.error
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
TRADE = "https://www.pathofexile.com/api/trade2"
REF_LEAGUES = ["Fate of the Vaal", "Rise of the Abyssal", "Dawn of the Hunt", "Runes of Aldur", "Forbidden Rites"]
REF_MAX_DIV = 1000        # ignore previous-league reference prices above this many Divine
MIN_QTY_OK = 5          # bulk listing count below which a poe.ninja price is considered unreliable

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
        # v1.4.0: the trade2 live price check (Ctrl+D popup) was removed; trade2 is only used for league detection
        self._trade_lock = threading.Lock()
        self._trade_next = 0.0    # earliest time of next trade2 request (rate limit)
        self._trade_block = 0.0   # 429 back-off deadline
        # v1.3.7: proactive rate limiting from GGG headers + local request history per policy
        self._rl_rules = {}       # policy -> [(max, period, penalty)]
        self._rl_hist = {}        # policy -> [request timestamps]
        self._rl_seen = {}        # policy -> (hits reported by server, time reported)
        self._ref_cache = None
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

    # ------------------------------------------------------------ trade2 HTTP (league detection only since v1.4.0)
    def live_blocked_for(self):
        return max(0.0, self._trade_block - time.time())

    def _trade_league(self):
        return self.data.get("wanted_league") or self.data.get("league")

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

    # ------------------------------------------------------------ trade2 helpers (v1.3: listings, stats, exchange)
    # ---- unique roll ranges: a normal Ctrl+C has no "(min-max)" text, but every trade2 listing of a unique carries the
    # (min,max) magnitudes of each mod, so we harvest them from the listings we fetch anyway and cache them on disk.
    ROLLS_TTL_S = 14 * 86400

    # ------------------------------------------------------------ generic live search with cache (price-check popup)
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
                    "trade_blocked_s": int(self.live_blocked_for()),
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
