"""v1.3.5: PoE 2 Currency Exchange index (item prices for the Expedition overlay, flipping and the price list).

Source: GGG's official public Currency Exchange hourly history
  GET https://web.poecdn.com/api/currency-exchange/poe2/<unix_hour>
  market = {league, market_pair: [A, B], volume_traded: {A, B}, lowest_ratio, highest_ratio, lowest_stock, highest_stock}
  A/B are item metadata paths -> names through the RePoE PoE2 base item export.
  VWAP of A in units of B for the hour = volume_traded[B] / volume_traded[A].
Completed hours are cached in user/cache/cx/ (same files the Currency & Flipping tab writes).

Every item that appears in any market of the league is a Currency Exchange item ("listed"). Its price (in Exalted) is
built from the most recent hours that actually had trades:
  * direct: markets against Exalted / Divine / Chaos -> Exalted value (Divine/Chaos converted with that hour's VWAP)
  * otherwise one hop through another item that has a direct price in the same hour
  * per hour the candidates are combined with a volume-weighted median, ignoring pairs with < 5% of the top pair volume
  * across hours: newest hours within 6 h; if their combined volume is thin (< 5 units) the last traded hours are used,
    marked stale when the newest trade is older than 24 h.
Fallback when GGG data is unavailable: poe.ninja / poe2scout exchange prices already cached by PriceBook.
"""
import json, os, re, time, threading, urllib.request, urllib.error
from common import CACHE_DIR, USER_AGENT, log

CX = "https://web.poecdn.com/api/currency-exchange/poe2"
REPOE_BASES = "https://repoe-fork.github.io/poe2/base_items.min.json"
CX_DIR = os.path.join(CACHE_DIR, "cx")
NAMES_PATH = os.path.join(CACHE_DIR, "cx_names.json")
INDEX_PATH = os.path.join(CACHE_DIR, "cx_index.json")
EX = "Metadata/Items/Currency/CurrencyAddModToRare"
DIV = "Metadata/Items/Currency/CurrencyModValues"
CHAOS = "Metadata/Items/Currency/CurrencyRerollRare"
BASES = (EX, DIV, CHAOS)
HISTORY_H = 48          # hours of GGG history kept in memory / scanned for listed items
RECENT_H = 6            # "current" window
THIN_UNITS = 5          # below this combined volume the recent window is considered thin
STALE_H = 24
REFRESH_MIN = 10
os.makedirs(CX_DIR, exist_ok=True)


def _get(url, timeout=40):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _slug(s):
    return re.sub(r"[^A-Za-z0-9]+", "_", s or "league").strip("_")


def wmedian(pairs):
    pairs = sorted((v, w) for v, w in pairs if v and v > 0 and w and w > 0)
    if not pairs:
        return None
    tot = sum(w for _, w in pairs)
    acc = 0.0
    for v, w in pairs:
        acc += w
        if acc >= tot / 2.0:
            return v
    return pairs[-1][0]


def _vwap(m, x, y):
    """(price of x in units of y, volume of x) from the hour's traded volumes, or (None, 0)."""
    v = m.get("volume_traded") or {}
    vx, vy = float(v.get(x) or 0), float(v.get(y) or 0)
    if vx > 0 and vy > 0:
        return vy / vx, vx
    return None, 0.0


def _combine(cands):
    """cands: [(price_ex, vol_x)] -> (price, total volume) volume-weighted median after dropping tiny pairs."""
    cands = [c for c in cands if c[0] and c[0] > 0 and c[1] > 0]
    if not cands:
        return None
    mx = max(w for _, w in cands)
    cands = [c for c in cands if c[1] >= 0.05 * mx]
    return wmedian(cands), sum(w for _, w in cands)


def price_hour(mk):
    """mk: {market_id: market} of one hour -> {metadata id: (price_ex, volume_x, hop)}"""
    def find(a, b):
        return mk.get("%s|%s" % (a, b)) or mk.get("%s|%s" % (b, a))
    base = {EX: (1.0, 1e12)}
    for b in (DIV, CHAOS):
        m = find(b, EX)
        if m:
            r, vx = _vwap(m, b, EX)
            if r:
                base[b] = (r, vx)
    if CHAOS not in base and DIV in base:
        m = find(CHAOS, DIV)
        if m:
            r, vx = _vwap(m, CHAOS, DIV)
            if r:
                base[CHAOS] = (r * base[DIV][0], vx)
    adj = {}
    for m in mk.values():
        a, b = m["market_pair"]
        adj.setdefault(a, []).append((b, m))
        adj.setdefault(b, []).append((a, m))
    out = {x: (p, w if w < 1e11 else 0.0, 0) for x, (p, w) in base.items()}
    if EX in out:
        m = find(EX, DIV) or find(EX, CHAOS)
        if m:
            out[EX] = (1.0, float((m.get("volume_traded") or {}).get(EX) or 0), 0)
    direct = {}
    for x, lst in adj.items():
        if x in BASES:
            continue
        c = _combine([(_vwap(m, x, y)[0] * base[y][0], _vwap(m, x, y)[1]) for y, m in lst if y in base and _vwap(m, x, y)[0]])
        if c:
            direct[x] = c
    for x, (p, w) in direct.items():
        out[x] = (p, w, 1)
    for x, lst in adj.items():
        if x in out:
            continue
        c = _combine([(_vwap(m, x, y)[0] * direct[y][0], _vwap(m, x, y)[1]) for y, m in lst if y in direct and _vwap(m, x, y)[0]])
        if c:
            out[x] = (c[0], c[1], 2)
    return out


class CurrencyExchangeIndex:
    def __init__(self, prices):
        self.prices = prices
        self.lock = threading.RLock()
        self.busy = False
        self.last_try = 0.0
        self.names = {}
        self.snaps = {}            # hour -> markets (league filtered)
        self.data = {"league": None, "updated": 0, "hour": None, "items": {}, "listed": {}, "divine_ex": None,
                     "chaos_ex": None, "source": "", "error": ""}
        try:
            with open(NAMES_PATH, encoding="utf-8") as f:
                self.names = json.load(f)
        except Exception:
            pass
        try:
            with open(INDEX_PATH, encoding="utf-8") as f:
                d = json.load(f)
            if d.get("items") is not None:
                self.data.update(d)
                log.info("Đã nạp cache Currency Exchange: %s (%d item, %d có giá)", d.get("league"),
                         len(d.get("listed") or {}), len(d.get("items") or {}))
        except FileNotFoundError:
            pass
        except Exception as e:
            log.warning("Cache Currency Exchange lỗi: %s", e)

    # ------------------------------------------------------------ league
    def league(self):
        d = self.prices.data
        return d.get("wanted_league") or d.get("league") or "Standard"

    # ------------------------------------------------------------ names
    def _ensure_names(self, ids):
        if all(i in self.names for i in ids) and self.names:
            return
        try:
            d = _get(REPOE_BASES, timeout=90)
            nm = {k: v["name"] for k, v in d.items() if v.get("name")}
            if len(nm) > 500:
                self.names = nm
                with open(NAMES_PATH, "w", encoding="utf-8") as f:
                    json.dump(nm, f, ensure_ascii=False)
        except Exception as e:
            log.warning("Currency Exchange: không tải được tên item RePoE: %s", e)

    def _name(self, mid):
        return self.names.get(mid)

    # ------------------------------------------------------------ hours
    def _hour_path(self, league, hid):
        return os.path.join(CX_DIR, "%s_%d.json" % (_slug(league), hid))

    def _load_hour(self, league, hid, now):
        complete = hid + 3600 <= now - 300
        p = self._hour_path(league, hid)
        if complete and os.path.isfile(p):
            try:
                with open(p, encoding="utf-8") as f:
                    s = json.load(f)
                return s.get("markets") or {}
            except Exception:
                pass
        try:
            d = _get("%s/%d" % (CX, hid))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise
        mk = {m["market_id"]: {k: m.get(k) for k in ("market_pair", "volume_traded", "lowest_ratio", "highest_ratio",
                                                     "lowest_stock", "highest_stock")}
              for m in d.get("markets", []) if m.get("league") == league}
        if complete and mk:
            try:
                tmp = p + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump({"id": hid, "next": d.get("next_change_id"), "complete": True, "markets": mk,
                               "fetched": now}, f, ensure_ascii=False)
                os.replace(tmp, p)
            except Exception:
                pass
        return mk

    # ------------------------------------------------------------ refresh
    def due(self):
        return not self.busy and time.time() - self.last_try >= REFRESH_MIN * 60

    def refresh(self):
        if self.busy:
            return False
        self.busy = True
        self.last_try = time.time()
        t0 = time.time()
        try:
            league = self.league()
            now = time.time()
            cur = int(now // 3600) * 3600
            snaps = {}
            errors = 0
            miss_streak = 0
            for k in range(HISTORY_H + 1):
                hid = cur - k * 3600
                try:
                    mk = self._load_hour(league, hid, now)
                except Exception as e:
                    errors += 1
                    log.warning("Currency Exchange giờ %d lỗi: %s", hid, e)
                    mk = None
                    if errors >= 4 and not snaps:
                        break
                if mk:
                    snaps[hid] = mk
                    miss_streak = 0
                else:
                    miss_streak += 1
                    if snaps and miss_streak >= 3:
                        break          # before league start
                    if not snaps and miss_streak >= 6:
                        break
            if not snaps:
                raise RuntimeError("GGG Currency Exchange chưa có dữ liệu cho league '%s'" % league)
            ids = {i for mk in snaps.values() for m in mk.values() for i in m["market_pair"]}
            self._ensure_names(ids)
            data = self.build(league, snaps)
            with self.lock:
                self.snaps = snaps
                self.data = data
            tmp = INDEX_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, INDEX_PATH)
            log.info("Currency Exchange (GGG): %s, %d giờ, %d item trên sàn, %d có giá, 1 Div=%s Ex (%.1fs)", league,
                     len(snaps), len(data["listed"]), len(data["items"]),
                     ("%.1f" % data["divine_ex"]) if data.get("divine_ex") else "?", time.time() - t0)
            return True
        except Exception as e:
            with self.lock:
                self.data["error"] = str(e)
            log.warning("Currency Exchange index: %s (dùng cache cũ / poe.ninja)", e)
            return False
        finally:
            self.busy = False

    def build(self, league, snaps):
        hours = sorted(snaps)
        newest = hours[-1]
        ph = {h: price_hour(snaps[h]) for h in hours}
        listed = {}
        for h in hours:
            for m in snaps[h].values():
                for i in m["market_pair"]:
                    listed[i] = max(listed.get(i, 0), h)
        items = {}
        for mid, last_seen in listed.items():
            name = self._name(mid)
            if not name:
                continue
            pts = [(h, ph[h][mid][0], ph[h][mid][1], ph[h][mid][2]) for h in hours if mid in ph[h]]
            rec = {"name": name, "id": mid, "listed_hour": last_seen}
            if pts:
                last_trade = pts[-1][0]
                recent = [p for p in pts if p[0] > newest - RECENT_H * 3600]
                vol_recent = sum(p[2] for p in recent)
                if recent and (vol_recent >= THIN_UNITS or len(pts) == len(recent)):
                    use, window = recent, "recent"
                else:
                    use, window = pts[-RECENT_H:], "older"
                price = wmedian([(p[1], p[2]) for p in use])
                if price:
                    vol = sum(p[2] for p in use)
                    rec.update(ex=price, vol=round(vol, 1), hour=last_trade, hours_used=len(use),
                               hop=min(p[3] for p in use), window=window,
                               stale=bool(last_trade + 3600 < time.time() - STALE_H * 3600),
                               conf="low" if vol < 3 else "ok", src="GGG Currency Exchange")
                    # hour-by-hour series (last 24 h) for the change %
                    old = [p for p in pts if p[0] <= last_trade - 24 * 3600]
                    if old and old[-1][1]:
                        rec["change_24h"] = round((price / old[-1][1] - 1) * 100, 1)
            items[name] = rec
        def base_px(mid):
            r = items.get(self._name(mid) or "")
            return r.get("ex") if r else None
        return {"league": league, "updated": time.time(), "hour": newest, "items": items,
                "listed": {self._name(i): h for i, h in listed.items() if self._name(i)},
                "divine_ex": base_px(DIV), "chaos_ex": base_px(CHAOS), "source": "GGG Currency Exchange", "error": ""}

    # ------------------------------------------------------------ lookup
    def lookup(self, *names):
        """-> dict for a Currency Exchange item, or None if the item is not on the Currency Exchange.
        Keys: name, listed (bool), ex (unit price or None), src, hour, vol, stale, conf, divine_ex, chaos_ex, league."""
        names = [n for n in names if n]
        if not names:
            return None
        with self.lock:
            d = self.data
            league = self.league()
            fresh_league = d.get("league") == league
            items = d.get("items") or {} if fresh_league else {}
            listed = d.get("listed") or {} if fresh_league else {}
            for n in names:
                if n in listed or n in items:
                    rec = dict(items.get(n) or {"name": n})
                    rec["listed"] = True
                    rec["divine_ex"] = d.get("divine_ex")
                    rec["chaos_ex"] = d.get("chaos_ex")
                    rec["index_updated"] = d.get("updated")
                    rec["league"] = league
                    if rec.get("ex"):
                        return rec
                    break
            else:
                rec = None
        # fallback: poe.ninja / poe2scout exchange prices already cached by PriceBook
        for n in names:
            p = self.prices.lookup_item(n)
            if p and p.get("ex"):
                src = p.get("src") or "poe.ninja"
                units = p.get("units", p.get("qty", 0)) or 0
                return {"name": n, "listed": True, "ex": float(p["ex"]), "src": src, "hour": None,
                        "index_updated": self.prices.data.get("updated"), "vol": units,
                        "conf": "ok" if units >= 3 else "low", "stale": False, "fallback": True,
                        "divine_ex": self.prices.data.get("divine_ex"), "chaos_ex": self.prices.data.get("chaos_ex"),
                        "league": self.prices.data.get("league")}
        if rec is not None:
            rec.update(ex=None, src="GGG Currency Exchange")
            return rec
        return None

    def summary(self):
        with self.lock:
            d = self.data
            return {"league": d.get("league"), "updated": d.get("updated"), "hour": d.get("hour"),
                    "n_listed": len(d.get("listed") or {}), "n_priced": sum(1 for v in (d.get("items") or {}).values() if v.get("ex")),
                    "divine_ex": d.get("divine_ex"), "chaos_ex": d.get("chaos_ex"), "source": d.get("source"),
                    "error": d.get("error", ""), "busy": self.busy}
