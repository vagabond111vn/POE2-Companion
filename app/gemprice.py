"""Asking prices of cut skill / support gems from GGG's trade site: no price site lists them.

The gems a Runeshape list can offer are looked up when the app starts and then every hour, slowly one after the other (GGG
limits the number of requests, and the player wants to use the trade site too). These are prices sellers ask for, not prices
somebody paid.
"""
import json, os, re, statistics, threading, time, urllib.parse
from common import CACHE_DIR, log

PATH = os.path.join(CACHE_DIR, "gem_prices.json")
WEB = "https://www.pathofexile.com/trade2/search/poe2/"
PACE_S = 12                 # two requests per gem: about 50 gems in 10 to 15 minutes
FRESH_S = 600               # a restart does not repeat what is younger than this
IDLE_S = 20
RETRY_S, TRIES = 30, 4
# Every gem seen in the lists so far. Skills are offered both with and without "Level 20". New ones are added when met in the game.
SKILLS = ("Animus Exchange", "Animus Splinters", "Bitter Dead", "Conductive Runes", "Detonate Living", "Eternal March", "Explosive Transmutation",
          "Fragments Of The Past", "Frostflame Nova", "Grim Pillars", "Hollow Shell", "Leylines", "Powered by Verisium", "Rain of Blades",
          "Remnants of Kalguur", "Repulsion", "Runic Reprieve", "Skyfall", "Triskelion Cascade", "Verisium Manifestations", "Voltaic Barrier",
          "Wardbound Minions")
SUPPORTS = ("Concussive Runes", "Fist Of Kalguur", "Healing Runes", "Runeforged Blades", "Runic Extraction", "Runic Infusion", "Scouring Flame")
CURRENCY = {"exalted": "Exalted Orb", "divine": "Divine Orb", "chaos": "Chaos Orb", "annul": "Orb of Annulment", "regal": "Regal Orb",
            "alch": "Orb of Alchemy", "vaal": "Vaal Orb", "mirror": "Mirror of Kalandra", "aug": "Orb of Augmentation",
            "transmute": "Orb of Transmutation", "chance": "Orb of Chance"}


def estimate(prices):
    """Typical price of the cheapest offers, without single bait offers far below the rest."""
    p = sorted(prices)
    for _ in range(2):
        if len(p) >= 4 and p[0] < 0.4 * statistics.median(p[1:6]):
            p.pop(0)
    return statistics.median(p[:5]) if p else None


def gem_level(item):
    for prop in item.get("properties") or []:
        if re.sub(r"\[(?:[^\]|]*\|)?([^\]]*)\]", r"\1", str(prop.get("name"))) == "Level":
            m = re.match(r"\d+", str(((prop.get("values") or [[""]])[0] or [""])[0]))
            return int(m.group()) if m else None
    return None


class GemPrices:
    """Keeps the prices of all listed gems up to date in the background. Opening the in-game list only reads them."""

    def __init__(self, prices):
        self.prices = prices
        self.version = 0            # goes up when a price arrives
        self._tried, self._stop, self._thread = {}, threading.Event(), None
        self._lock = threading.Lock()
        try:
            with open(PATH, encoding="utf-8") as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            self.data = {}

    def _key(self, name, level):
        return "%s|%s|%s" % (self.prices.data.get("league"), name, level or "")

    def known(self):
        """[(name, level)]: the built-in list + gems met in the game that are not on it."""
        spelling = {n.lower(): n for n in getattr(self.prices, "gems", None) or ()}
        with self._lock:
            met = [k.split("|")[1:] for k in self.data]
        out = [(n, lv) for n in SKILLS for lv in (None, 20)] + [(n, None) for n in SUPPORTS] + [(n, int(lv) if lv else None) for n, lv in met]
        return list(dict.fromkeys((spelling.get(n.lower(), n), lv) for n, lv in out))

    def get(self, name, level=None):
        """{"ex", "n", "url", "t"} (ex None = nobody sells one) or None = no price yet. Never asks the trade site."""
        k = self._key(name, level)
        with self._lock:
            have = self.data.get(k)
            if not have:            # a gem that is not on the list: from now on it is
                self.data[k] = {"t": 0, "ex": None, "n": 0, "url": None}
        return have if have and have["t"] else None

    def rows(self):
        """All gems with their price for the dashboard, dearest first."""
        out = [{"name": n + (" (Level %d)" % lv if lv else ""), **(self.data.get(self._key(n, lv)) or {"t": 0, "ex": None, "n": 0, "url": None})}
               for n, lv in self.known()]
        return sorted(out, key=lambda r: (-(r["ex"] or 0), r["name"]))

    def due(self, every_s, start):
        """The gem that has waited longest for a new price, or None. A restart refreshes what is older than FRESH_S."""
        now, best = time.time(), None
        for name, level in self.known():
            k = self._key(name, level)
            t = (self.data.get(k) or {"t": 0})["t"]
            if t < max(now - every_s, start - FRESH_S) and now - self._tried.get(k, 0) > 600 and (not best or t < best[0]):
                best = (t, k, name, level)
        return best and best[1:]

    def start(self, every_s):
        """every_s() -> seconds between two updates of the same gem, or None while the feature is off."""
        self._thread = threading.Thread(target=self._run, args=(every_s,), daemon=True, name="GemPrices")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _run(self, every_s):
        start, done, fails = time.time(), 0, 0
        while not self._stop.is_set():
            every = every_s()
            job = self.due(every, start) if every and self.prices.data.get("league") else None
            if not job:
                if done:
                    log.info("Giá gem Runeshape: đã cập nhật %d gem", done)
                    done = 0
                self._stop.wait(IDLE_S)
                continue
            k, name, level = job
            try:
                r = self.search(name, level)
                with self._lock:
                    self.data[k] = r
                self._save()
                self.version += 1
                done, fails, pause = done + 1, 0, PACE_S
            except Exception as e:      # mostly GGG's rate limit
                fails, pause = fails + 1, max(RETRY_S, self.prices.live_blocked_for())
                if fails >= TRIES:      # leave this one for later
                    self._tried[k], fails = time.time(), 0
                    log.warning("Giá gem %s: %s", name, e)
            self._stop.wait(pause)

    def search(self, name, level):
        league = self.prices.data.get("league")
        misc = {"corrupted": {"option": "false"}}
        if level:
            misc["gem_level"] = {"min": level, "max": level}
        for status in ("securable", "available"):       # instant buyout first, else offers of players who are online
            q = {"query": {"status": {"option": status}, "type": name, "stats": [{"type": "and", "filters": []}],
                           "filters": {"misc_filters": {"filters": misc}, "trade_filters": {"filters": {"collapse": {"option": "true"}}}}},
                 "sort": {"price": "asc"}}
            s = self.prices._trade_http("/search/poe2/" + urllib.parse.quote(league), q)
            ids = (s.get("result") or [])[:10]
            if ids:
                break
        out = {"t": time.time(), "ex": None, "n": 0, "url": WEB + urllib.parse.quote(league) + "/" + str(s.get("id") or "")}
        if ids:
            f = self.prices._trade_http("/fetch/%s?query=%s&realm=poe2" % (",".join(ids), s["id"]))
            offers = [self._ex(r, level) for r in f.get("result") or [] if r]
            offers = [x for x in offers if x]
            if not offers:
                raise RuntimeError("không đọc được giá rao")
            out.update(ex=estimate(offers), n=int(s.get("total") or len(offers)))
        return out

    def _ex(self, r, level):
        if level and gem_level(r.get("item") or {}) not in (None, level):
            return None
        p = (r.get("listing") or {}).get("price") or {}
        cur = CURRENCY.get(p.get("currency"))
        it = {"ex": 1} if cur == "Exalted Orb" else self.prices.lookup_item(cur) if cur else None
        try:
            return float(p["amount"]) * it["ex"] if it and it.get("ex") else None
        except (KeyError, TypeError, ValueError):
            return None

    def _save(self):
        with self._lock:
            text = json.dumps(self.data, ensure_ascii=False)
        with open(PATH + ".tmp", "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(PATH + ".tmp", PATH)
