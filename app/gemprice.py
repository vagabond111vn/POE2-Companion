"""Asking prices of cut skill / support gems from GGG's trade site: no price site lists them.

Only gems that showed up in a Runeshape list are looked up, one after the other (GGG limits the number of requests), and
remembered for a few hours. These are prices sellers ask for, not prices somebody paid.
"""
import json, os, re, statistics, threading, time, urllib.parse
from common import CACHE_DIR, log

PATH = os.path.join(CACHE_DIR, "gem_prices.json")
WEB = "https://www.pathofexile.com/trade2/search/poe2/"
KEEP_S = 4 * 3600
RETRY_S, TRIES = 20, 6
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
    def __init__(self, prices):
        self.prices = prices
        self.version = 0            # goes up when a price arrives
        self._todo, self._failed = [], {}
        self._wake, self._stop, self._thread = threading.Event(), threading.Event(), None
        try:
            with open(PATH, encoding="utf-8") as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            self.data = {}

    def _key(self, name, level):
        return "%s|%s|%s" % (self.prices.data.get("league"), name, level or "")

    def get(self, name, level=None):
        """{"ex", "n", "url", "t"} (ex None = nobody sells one), "wait" while it is looked up, or "error"."""
        k, now = self._key(name, level), time.time()
        have = self.data.get(k)
        if have and now - have["t"] < KEEP_S:
            return have
        if now - self._failed.get(k, 0) < 600:
            return have or "error"
        job = (k, name, level)
        if job not in self._todo:
            self._todo.append(job)
            if not self._thread:
                self._thread = threading.Thread(target=self._run, daemon=True, name="GemPrices")
                self._thread.start()
            self._wake.set()
        return have or "wait"

    def stop(self):
        self._stop.set()
        self._wake.set()

    def _run(self):
        while not self._stop.is_set():
            if not self._todo:
                self._wake.wait()
                self._wake.clear()
                continue
            k, name, level = job = self._todo[0]
            for left in range(TRIES - 1, -1, -1):
                try:
                    self.data[k] = self.search(name, level)
                    self._save()
                    log.info("Giá gem %s%s: %s", name, " (Level %d)" % level if level else "",
                             "%.1f Ex, %d người rao" % (self.data[k]["ex"], self.data[k]["n"]) if self.data[k]["ex"] else "chưa ai rao")
                    break
                except Exception as e:      # mostly GGG's rate limit
                    if not left:
                        self._failed[k] = time.time()
                        log.warning("Giá gem %s: %s", name, e)
                    elif self._stop.wait(max(RETRY_S, self.prices.live_blocked_for())):
                        return
            self._todo.remove(job)
            self.version += 1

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
        old = time.time() - 7 * 86400
        self.data = {k: v for k, v in self.data.items() if v["t"] > old}
        with open(PATH + ".tmp", "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False)
        os.replace(PATH + ".tmp", PATH)
