"""Currency & Flipping — GGG public Currency Exchange (hourly snapshots) + poe.ninja/poe2scout cross-check,
PoE 2 exchange Gold-fee calculator and flip suggester (spread + triangular). Read-only public data, no game interaction.

Verified live 12 Dec 2026 (GET https://web.poecdn.com/api/currency-exchange/poe2/<unix_hour>):
  {"next_change_id": <unix_hour+3600>, "markets": [{"league", "market_id": "A|B", "market_pair": [A, B],
    "volume_traded": {A: n, B: m}, "lowest_stock": {..}, "highest_stock": {..}, "lowest_ratio": {A: a, B: b}, "highest_ratio": {..}}]}
  * the base URL without an id returns an old empty page -> we request explicit hour ids.
  * an hour is published once, seconds after it closes (checked 23 Dec 2026); the running hour and later ids return 404.
    So deals cannot be fresher than the last closed hour, and due() asks for it as soon as it exists.
  * A, B are item metadata paths (e.g. Metadata/Items/Currency/CurrencyAddModToRare = Exalted Orb) -> names via RePoE.
  * volume_traded is both sides of all fills in the hour -> vol_B/vol_A = hourly VWAP of A in B.
  * lowest/highest_ratio = min/max market ratio seen in the hour (integer ratios like 1:40), NOT a live order book.
v1.3.9: the public API has NO bid/ask depth and lags 1-2 hours, so spread prices are built from a wick-clamped
  hourly band (outlier min/max fills are clamped to +-wick_pct around the VWAP), the BUY is placed ABOVE the likely
  competing bid (band floor + queue_ticks) and the SELL BELOW the likely ask (band ceiling - queue_ticks), and
  markets whose VWAP drifted >max_drift_pct vs the previous hours (price moving -> hourly data stale) are dropped.
"""
import gzip, json, os, re, time, math, threading, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
from common import CACHE_DIR, DATA_DIR, USER_AGENT, log

CX = "https://web.poecdn.com/api/currency-exchange/poe2"
REPOE_BASES = "https://repoe-fork.github.io/poe2/base_items.min.json"
CX_DIR = os.path.join(CACHE_DIR, "cx")
NAMES_PATH = os.path.join(CACHE_DIR, "cx_names.json")
FEES_PATH = os.path.join(DATA_DIR, "gold_fees.json")
FEES_CACHE = os.path.join(CACHE_DIR, "gold_fees.json")   # refreshed copy written by datasync (never in git)
os.makedirs(CX_DIR, exist_ok=True)

EX = "Metadata/Items/Currency/CurrencyAddModToRare"
DIV = "Metadata/Items/Currency/CurrencyModValues"
CHAOS = "Metadata/Items/Currency/CurrencyRerollRare"
BASES = (EX, DIV, CHAOS)
PUBLISH_DELAY = 10      # seconds after an hour closes before we ask for it
TOUCH_H = 6             # previous hours checked for "both of our prices were traded"
BASE_SHORT = {EX: "Ex", DIV: "Div", CHAOS: "Chaos"}

DEFAULT_FLIP = {"capital": 100, "capital_unit": "ex", "min_units": 20, "min_vol_ex": 50, "slippage_pct": 1.0,
                "gold_value_ex_per10k": 0, "history_h": 24, "take_pct": 10, "min_margin_pct": 1.0,
                "fee_mult": 1.0, "fee_overrides": {}, "max_range_pct": 100,
                "wick_pct": 6, "queue_ticks": 1, "max_drift_pct": 8, "leg_buffer_pct": 1.5}


def _get(url, timeout=40):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json",
                                               "Accept-Encoding": "gzip"})     # 3.3 MB -> 0.2 MB per hour
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        return json.loads(body.decode("utf-8"))


def _slug(s):
    return re.sub(r"[^A-Za-z0-9]+", "_", s or "league").strip("_")


def _short(mid):
    return mid.rsplit("/", 1)[-1]


class Flipper:
    def __init__(self, store, prices, notify=None):
        self.store, self.prices, self.notify = store, prices, notify
        self.lock = threading.RLock()
        self.busy = False
        self.last_try = 0
        self.snaps_league = None
        self.snaps = {}          # hour id -> {"id", "complete", "markets": {market_id: market}}
        self.names = {}
        self.result = {"updated": 0, "error": None}
        self.fired = set(store.state.get("flip_fired", []))
        try:
            with open(NAMES_PATH, encoding="utf-8") as f:
                self.names = json.load(f)
        except Exception:
            pass
        self.fees_raw = {}
        self.reload_fees()

    def reload_fees(self):
        fees = {}
        for p in (FEES_PATH, FEES_CACHE):
            try:
                with open(p, encoding="utf-8") as f:
                    fees.update(json.load(f))
            except FileNotFoundError:
                pass
            except Exception as e:
                log.warning("Không đọc được %s: %s", os.path.basename(p), e)
        if fees:
            self.fees_raw = fees

    # ------------------------------------------------------------------ config / names / fees
    def cfg(self):
        c = dict(DEFAULT_FLIP)
        c.update(self.store.config.get("flip") or {})
        return c

    def league(self):
        want = (self.store.config.get("flip_league") or "").strip()
        if want and want.lower() != "auto":
            return want
        d = self.prices.data
        return d.get("wanted_league") or d.get("league") or "Standard"

    def name(self, mid):
        return self.names.get(mid) or _short(mid)

    def ensure_names(self, ids):
        missing = [i for i in ids if i not in self.names]
        if not missing and self.names:
            return
        try:
            d = _get(REPOE_BASES, timeout=90)
            self.names = {k: v["name"] for k, v in d.items() if v.get("name")}
            with open(NAMES_PATH, "w", encoding="utf-8") as f:
                json.dump(self.names, f, ensure_ascii=False)
            log.info("Currency Exchange: nạp %d tên item từ RePoE", len(self.names))
        except Exception as e:
            log.warning("RePoE names lỗi: %s", e)

    def fee(self, mid):
        """Gold per unit RECEIVED (the 'I Want' side). Returns (gold_per_unit, source)."""
        c = self.cfg()
        n = self.name(mid)
        ov = (c.get("fee_overrides") or {}).get(n)
        if ov not in (None, ""):
            return float(ov), "bạn chỉnh"
        mult = float(c.get("fee_mult") or 1.0)
        if n in self.fees_raw:
            return self.fees_raw[n] * mult, "poe2db"
        # estimate from items sharing the last word (e.g. '... Rune', '... Catalyst'), else 100
        last = n.split()[-1] if n else ""
        sim = sorted(v for k, v in self.fees_raw.items() if k.split()[-1:] == [last])
        est = sim[len(sim) // 2] if sim else 100
        return est * mult, "ước tính"

    # ------------------------------------------------------------------ snapshots
    def _cache_path(self, league, hid):
        return os.path.join(CX_DIR, "%s_%d.json.gz" % (_slug(league), hid))

    def _load_hour(self, league, hid, now):
        complete = hid + 3600 <= now
        p = self._cache_path(league, hid)
        if league == self.snaps_league and hid in self.snaps:
            return self.snaps[hid]
        if complete:
            for path, opener in ((p, gzip.open), (p[:-3], open)):       # plain .json: written before v1.5.0
                try:
                    with opener(path, "rt", encoding="utf-8") as f:
                        snap = json.load(f)
                except (OSError, ValueError, EOFError):
                    continue
                if path != p:
                    age = os.path.getmtime(path)
                    self._save_hour(p, snap)
                    os.utime(p, (age, age))
                    os.remove(path)
                return snap
        try:
            d = _get("%s/%d" % (CX, hid))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise
        mk = {m["market_id"]: {k: m[k] for k in ("market_pair", "volume_traded", "lowest_ratio", "highest_ratio",
                                                  "lowest_stock", "highest_stock")}
              for m in d.get("markets", []) if m.get("league") == league}
        snap = {"id": hid, "next": d.get("next_change_id"), "complete": complete, "markets": mk, "fetched": now,
                "leagues": sorted({m.get("league") for m in d.get("markets", [])})}
        if complete:
            self._save_hour(p, snap)
        return snap

    @staticmethod
    def _save_hour(path, snap):
        tmp = path + ".tmp"
        with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=5) as f:
            json.dump(snap, f, ensure_ascii=False)
        os.replace(tmp, path)

    def _prune_cache(self):
        """Drop hour files older than the history in use (at least 72 h)."""
        limit = time.time() - max(72, int(self.cfg()["history_h"]) + 1) * 3600
        for n in os.listdir(CX_DIR):
            p = os.path.join(CX_DIR, n)
            try:
                if os.path.getmtime(p) < limit:
                    os.remove(p)
            except OSError as e:
                log.warning("Không xoá được cache %s: %s", n, e)

    @staticmethod
    def newest_hour(now):
        """Id of the last closed hour that should be published by now."""
        return int((now - PUBLISH_DELAY) // 3600) * 3600 - 3600

    def due(self, now=None):
        """True when a newer hour should be out (or the league changed). Retries every minute just after the hour, else every 5."""
        now = now or time.time()
        r = self.result
        if not r.get("error") and r.get("hour", 0) >= self.newest_hour(now) and r.get("league") == self.league():
            return False
        return now - self.last_try >= (60 if now % 3600 < 600 else 300)

    def refresh(self):
        with self.lock:
            if self.busy:
                return False
            self.busy = True
        t0 = self.last_try = time.time()
        try:
            c = self.cfg()
            league = self.league()
            now = time.time()
            newest = self.newest_hour(now)

            def load(hid):
                try:
                    return self._load_hour(league, hid, now)
                except Exception as e:
                    log.warning("Currency Exchange giờ %d lỗi: %s", hid, e)
            snaps, leagues = {}, set()
            hours = [newest - k * 3600 for k in range(int(c["history_h"]) + 1)]
            with ThreadPoolExecutor(4) as ex:
                for hid, s in zip(hours, ex.map(load, hours)):
                    if s:
                        leagues.update(s.get("leagues", []))
                        if s["markets"]:
                            snaps[hid] = s
            if not snaps:
                raise RuntimeError("GGG Currency Exchange chưa có dữ liệu cho league '%s' (league có: %s)" % (league, ", ".join(sorted(leagues)) or "?"))
            ids = {i for s in snaps.values() for m in s["markets"].values() for i in m["market_pair"]}
            self.ensure_names(ids)
            with self.lock:
                self.snaps, self.snaps_league = snaps, league
            res = self.analyze(league)
            res["fetch_s"] = round(time.time() - t0, 1)
            with self.lock:
                self.result = res
            self.check_watchlist()
            self._prune_cache()
            log.info("Currency & Flipping: %s, %d giờ dữ liệu, %d cặp, %d kèo spread, %d kèo vòng (%.1fs)", league, len(snaps),
                     res["n_markets"], len(res["spread"]), len(res["cycles"]), time.time() - t0)
            return True
        except Exception as e:
            log.error("Currency & Flipping lỗi: %s", e)
            with self.lock:
                self.result = dict(self.result, error=str(e), updated=self.result.get("updated", 0))
            return False
        finally:
            self.busy = False

    # ------------------------------------------------------------------ pricing helpers
    @staticmethod
    def _px(m, x):
        """(vwap, lo, hi, vol_x, vol_other, other) price of x in units of the other side of market m."""
        a, b = m["market_pair"]
        y = b if x == a else a
        v = m["volume_traded"]
        vx, vy = float(v.get(x) or 0), float(v.get(y) or 0)
        ps = []
        for key in ("lowest_ratio", "highest_ratio"):
            r = m.get(key) or {}
            rx, ry = float(r.get(x) or 0), float(r.get(y) or 0)
            if rx > 0 and ry > 0:
                ps.append(ry / rx)
        lo, hi = (min(ps), max(ps)) if ps else (None, None)
        vwap = vy / vx if vx > 0 and vy > 0 else ((lo * hi) ** 0.5 if lo else None)
        return vwap, lo, hi, vx, vy, y

    @staticmethod
    def _mk(snap, a, b):
        mk = snap["markets"]
        return mk.get("%s|%s" % (a, b)) or mk.get("%s|%s" % (b, a))

    def _drift(self, snap, a, b, x, c):
        """(drift_fraction, n_prev_hours) of x's VWAP in this market vs the volume-weighted VWAP of the previous <=3 hours."""
        cur = self._mk(snap, a, b)
        if not cur:
            return None, 0
        v0 = self._px(cur, x)[0]
        num = den = 0.0
        n = 0
        for k in (1, 2, 3):
            s2 = self.snaps.get(snap["id"] - k * 3600)
            m2 = s2 and self._mk(s2, a, b)
            if not m2:
                continue
            v2, _, _, vx2, vy2, _ = self._px(m2, x)
            if v2 and vx2 >= max(1.0, float(c["min_units"]) / 4):
                num += v2 * vx2
                den += vx2
                n += 1
        if not v0 or not den:
            return None, 0
        return v0 / (num / den) - 1, n

    def _base_rates(self, snap):
        """Ex value of Div/Chaos in this snapshot (VWAP of base|Ex)."""
        r = {EX: 1.0}
        for b in (DIV, CHAOS):
            m = self._mk(snap, b, EX)
            if m:
                p = self._px(m, b)[0]
                if p:
                    r[b] = p
        return r

    def _price_ex(self, snap, x, br):
        if x == EX:
            return 1.0, None
        best = None
        for b in BASES:
            if b == x or b not in br:
                continue
            m = self._mk(snap, x, b)
            if not m:
                continue
            vwap, lo, hi, vx, vy, _ = self._px(m, x)
            if not vwap:
                continue
            cand = (vwap * br[b], {"base": b, "vol_x": vx, "vol_ex": vy * br[b], "lo_ex": lo * br[b] if lo else None,
                                   "hi_ex": hi * br[b] if hi else None})
            if best is None or cand[1]["vol_ex"] > best[1]["vol_ex"]:
                best = cand
        return best if best else (None, None)

    # ------------------------------------------------------------------ analysis
    def analyze(self, league):
        c = self.cfg()
        ids = sorted(self.snaps)
        latest = ids[-1]
        complete = [i for i in ids if self.snaps[i]["complete"]]
        prim_id = complete[-1] if complete else latest
        prim = self.snaps[prim_id]
        live = self.snaps[latest]
        br = self._base_rates(prim)
        br_live = self._base_rates(live)
        div_ex = br.get(DIV)
        hist_br = {i: self._base_rates(self.snaps[i]) for i in ids}
        items = {i for m in prim["markets"].values() for i in m["market_pair"]}
        items |= {i for m in live["markets"].values() for i in m["market_pair"]}
        rows = []
        for x in items:
            p, meta = self._price_ex(prim, x, br)
            pl, ml = self._price_ex(live, x, br_live)
            if p is None and pl is None:
                continue
            series = []
            for i in ids:
                v, _ = self._price_ex(self.snaps[i], x, hist_br[i])
                series.append([i, round(v, 5) if v else None])
            ref = p if p is not None else pl

            def chg(h):
                tgt = prim_id - h * 3600
                old = next((v for i, v in series if i == tgt and v), None)
                return round((ref / old - 1) * 100, 1) if old and ref else None
            first = next((v for i, v in series if v), None)
            chg_all = round((ref / first - 1) * 100, 1) if first and ref else None
            nm = self.name(x)
            ninja = self.prices.lookup_item(nm)
            fee, fsrc = self.fee(x)
            rows.append({"id": x, "name": nm, "ex": p, "ex_live": pl, "div": (p / div_ex) if (p and div_ex) else None,
                         "vol_units": round(meta["vol_x"], 1) if meta else 0, "vol_ex": round(meta["vol_ex"], 1) if meta else 0,
                         "lo_ex": meta["lo_ex"] if meta else None, "hi_ex": meta["hi_ex"] if meta else None,
                         "via": BASE_SHORT.get(meta["base"]) if meta else None,
                         "chg1": chg(1), "chg6": chg(6), "chg24": chg(24), "chg_all": chg_all, "spark": series,
                         "ninja_ex": ninja["ex"] if ninja else None, "gold": fee, "gold_src": fsrc,
                         "icon": ninja.get("icon") if ninja else None})
        rows.sort(key=lambda r: -(r["vol_ex"] or 0))
        spread = self.find_spreads(prim, br, c)
        cycles = self.find_cycles(prim, br, c)
        n_fee_est = sum(1 for r in rows if r["gold_src"] == "ước tính")
        return {"updated": time.time(), "error": None, "league": league, "hour": prim_id, "hour_live": latest,
                "hours": len(ids), "first_hour": ids[0], "n_markets": len(prim["markets"]), "div_ex": div_ex,
                "chaos_ex": br.get(CHAOS), "div_ex_live": br_live.get(DIV),
                "ninja_div_ex": self.prices.data.get("divine_ex"), "rates": rows, "spread": spread, "cycles": cycles,
                "n_fee_est": n_fee_est, "fees_source": "poe2db.tw/us/Currency_Exchange (bảng Gold/1 món theo dữ liệu game)",
                "sources": ["GGG Currency Exchange API (web.poecdn.com, %d giờ)" % len(ids),
                            "poe.ninja/poe2scout (đối chiếu)"]}

    def _liq(self, vol_ex):
        return "Cao" if vol_ex >= 500 else ("Trung bình" if vol_ex >= 100 else "Thấp")

    def _money(self, c, br):
        cap = float(c["capital"] or 0)
        return cap * (br.get(DIV) or 0) if c.get("capital_unit") == "div" else cap

    def _finish(self, s, c, br, cap_ex, gold):
        gross = s["gross_ex"]
        net = gross - cap_ex * float(c["slippage_pct"]) / 100 - gold / 10000 * float(c["gold_value_ex_per10k"] or 0)
        s.update({"capital_ex": round(cap_ex, 2), "capital_div": round(cap_ex / br[DIV], 3) if br.get(DIV) else None,
                  "gold": round(gold), "gross_ex": round(gross, 2), "net_ex": round(net, 2),
                  "net_div": round(net / br[DIV], 3) if br.get(DIV) else None,
                  "net_pct": round(net / cap_ex * 100, 2) if cap_ex else 0,
                  "per10k": round(net / gold * 10000, 2) if gold else None})
        return s

    def find_spreads(self, snap, br, c):
        out = []
        user_cap = self._money(c, br)
        for mid, m in snap["markets"].items():
            a, b = m["market_pair"]
            base = next((z for z in BASES if z in (a, b)), None)
            if not base or base not in br:
                continue
            x = b if a == base else a
            if x == EX or (x in BASES and BASES.index(x) < BASES.index(base)):
                continue
            vwap, lo, hi, vx, vb, _ = self._px(m, x)
            if not (vwap and lo and hi) or hi <= lo:
                continue
            vol_ex = vb * br[base]
            if vx < c["min_units"] or vol_ex < c["min_vol_ex"]:
                continue
            rng = (hi / lo - 1) * 100
            if rng > float(c["max_range_pct"]):
                continue  # range dominated by a few off-price fills -> not a real, repeatable spread
            drift, nprev = self._drift(snap, a, b, x, c)
            if drift is not None and abs(drift) * 100 > float(c["max_drift_pct"]):
                continue  # price is moving fast: the hourly VWAP no longer says where the live order book is
            buy, sell, lo_c, hi_c = _exec_prices(vwap, lo, hi, c)
            if buy is None or sell <= buy:
                continue
            max_buy = round(_floor_tick(sell / (1 + (float(c["min_margin_pct"]) + float(c["slippage_pct"])) / 100), _tick(sell)), 6)
            # hours before this one in which the market traded at both our buy and our sell price. In a 38-hour backtest,
            # ranking by this made both prices trade again in the next 2 h for 99% of the top 12 (93% without it).
            touch = seen = 0
            for k in range(1, TOUCH_H + 1):
                s2 = self.snaps.get(snap["id"] - k * 3600)
                if not s2:
                    continue
                seen += 1
                m2 = self._mk(s2, a, b)
                _, l2, h2, _, _, _ = self._px(m2, x) if m2 else (None,) * 6
                if l2 and l2 <= buy and h2 >= sell:
                    touch += 1
            if touch < 1 or touch * 2 < seen:
                continue  # not a repeatable edge
            budget_ex = min(user_cap, vol_ex * float(c["take_pct"]) / 100)
            # v1.3.8: whole units only. Pay ceil(qty*buy) base, receive floor(qty*sell) base; both integers >= 1.
            budget_b = _fl(budget_ex / br[base])          # whole base-currency units we can spend
            if budget_b < 1:
                continue
            best = None
            fee_x, fee_b = self.fee(x)[0], self.fee(base)[0]
            slip, gv = float(c["slippage_pct"]), float(c["gold_value_ex_per10k"] or 0)
            for q in _scan(_fl(budget_b / buy)):
                pay = _ce(q * buy)
                if pay > budget_b:
                    continue
                got = _fl(q * sell)
                if pay < 1 or got - pay < 1:
                    continue
                cst = pay * br[base]
                gld = q * fee_x + got * fee_b
                nt = (got - pay) * br[base] - cst * slip / 100 - gld / 10000 * gv
                if best is None or nt > best[0]:
                    best = (nt, q, pay, got, cst, gld)
            if best is None:
                continue
            _, qty, pay_base, got_base, cap_ex, gold = best
            g1, g2 = qty * fee_x, got_base * fee_b
            s = {"type": "spread", "item": self.name(x), "item_id": x, "base": BASE_SHORT[base], "base_id": base,
                 "pay_base": pay_base, "got_base": int(got_base), "profit_base": int(got_base - pay_base),
                 "lo": lo, "hi": hi, "lo_c": lo_c, "hi_c": hi_c, "vwap": vwap, "buy": buy, "sell": sell, "max_buy": max_buy,
                 "drift_pct": round(drift * 100, 1) if drift is not None else None, "range_pct": round(rng, 1),
                 "margin_pct": round((sell / buy - 1) * 100, 2), "qty": qty, "vol_units": vx, "vol_ex": round(vol_ex, 1),
                 "liq": self._liq(vol_ex), "touch": touch, "touch_of": seen, "gross_ex": (got_base - pay_base) * br[base],
                 "gold_buy": round(g1), "gold_sell": round(g2),
                 "stock_lo": (m.get("lowest_stock") or {}).get(x), "stock_hi": (m.get("highest_stock") or {}).get(x)}
            self._finish(s, c, br, cap_ex, g1 + g2)
            if s["net_pct"] < float(c["min_margin_pct"]):
                continue
            risk = []
            if rng > 60:
                risk.append("Biên độ giờ %.0f%% khá rộng (có lệnh khớp lệch giá/wick): giá mua-bán đã kẹp về ±%g%% quanh giá TB, không dùng đỉnh/đáy wick." % (rng, float(c["wick_pct"])))
            if drift is None:
                risk.append("Chưa đủ dữ liệu 3 giờ trước để kiểm tra xu hướng giá.")
            elif abs(drift) * 100 > float(c["max_drift_pct"]) / 2:
                risk.append("Giá TB đang trôi %+.1f%% so với 3 giờ trước: sổ lệnh live có thể đã lệch so với dữ liệu giờ." % (drift * 100))
            if lo < 1 or hi < 3:
                risk.append("Tỷ lệ là số nguyên nhỏ (vd 1:1 ↔ 1:3) → giá thật có thể nhảy bậc, cần lệnh số lượng lớn để đặt tỷ lệ lẻ.")
            if s["liq"] == "Thấp":
                risk.append("Khối lượng thấp: lệnh có thể treo lâu / khớp một phần.")
            s["risk"] = risk
            bn, xn = BASE_SHORT[base], self.name(x)
            s["steps"] = [
                "TRƯỚC KHI ĐẶT: mở Currency Exchange với I Want = %s, I Have = %s và xem MARKET RATIO (giá mua cao nhất đang có trong sổ lệnh thật). Giá đặt mua của anh phải ≥ giá đó + 1 bậc (đứng trên hàng chờ), và chỉ vào kèo nếu giá đặt ≤ %s %s/món; cao hơn thì hết lời → bỏ qua." % (
                    bn, xn, _f(max_buy), bn),
                "Đặt lệnh chờ mua: I Want = %s, I Have = %s — mua %d %s, trả %d %s (≈ 1 %s = %s %s: nhỉnh hơn đáy thực tế của giờ %s %s một bậc để đứng trên hàng chờ, TB giờ %s)." % (
                    xn, bn, qty, xn, pay_base, bn, xn, _f(buy), bn, _f(lo_c), bn, _f(vwap)),
                "Khi khớp, đặt lệnh bán: I Want = %s, I Have = %s — bán %d %s lấy %d %s (≈ 1 %s = %s %s, thấp hơn mức cao thực tế của giờ %s %s một bậc)." % (
                    bn, xn, qty, xn, got_base, bn, xn, _f(sell), bn, _f(hi_c), bn),
                "Lặp lại khi giá còn nằm trong biên độ %s–%s %s/món; huỷ lệnh nếu giá TB đi ra ngoài." % (_f(lo_c), _f(hi_c), bn)]
            out.append(s)
        out.sort(key=lambda s: -(s["touch"] / s["touch_of"]) * (s["per10k"] or 0))
        for i, s in enumerate(out):
            s["rank"] = i + 1
        return out[:25]

    def find_cycles(self, snap, br, c):
        out = []
        user_cap = self._money(c, br)
        items = {i for m in snap["markets"].values() for i in m["market_pair"]} - {EX}
        for x in items:
            for B in (DIV, CHAOS):
                if x == B or B not in br or (x == DIV and B == CHAOS):
                    continue
                m1, m2, m3 = self._mk(snap, x, EX), self._mk(snap, x, B), self._mk(snap, B, EX)
                if not (m1 and m2 and m3):
                    continue
                p1 = self._px(m1, x)   # x in Ex
                p2 = self._px(m2, x)   # x in B
                p3 = self._px(m3, B)   # B in Ex
                if not (p1[0] and p2[0] and p3[0]):
                    continue
                legs_vol = [p1[4], p2[4] * br[B], p3[4]]
                legs_units = [p1[3], p2[3], p3[3]]
                if min(legs_vol) < c["min_vol_ex"] or min(legs_units) < c["min_units"]:
                    continue
                dr = [self._drift(snap, x, EX, x, c)[0], self._drift(snap, x, B, x, c)[0], self._drift(snap, B, EX, B, c)[0]]
                if any(v is not None and abs(v) * 100 > float(c["max_drift_pct"]) for v in dr):
                    continue  # a leg is moving fast -> hourly VWAPs of the 3 legs are not simultaneous prices
                lb = float(c["leg_buffer_pct"]) / 100
                f1 = p2[0] * (1 - lb) * p3[0] * (1 - lb) / (p1[0] * (1 + lb))       # Ex -> x -> B -> Ex
                f2 = p1[0] * (1 - lb) / (p2[0] * (1 + lb) * p3[0] * (1 + lb))       # Ex -> B -> x -> Ex
                for fac, d in ((f1, 1), (f2, 2)):
                    if fac - 1 <= float(c["min_margin_pct"]) / 100:
                        continue
                    if d == 1:
                        worst = (p2[1] * p3[1] / p1[2]) if (p1[2] and p2[1] and p3[1]) else None
                    else:
                        worst = (p1[1] / (p2[2] * p3[2])) if (p1[1] and p2[2] and p3[2]) else None
                    budget_ex = min(user_cap, min(legs_vol) * float(c["take_pct"]) / 100)
                    budget = _fl(budget_ex)               # v1.3.8: whole Ex only
                    xn, bn = self.name(x), BASE_SHORT[B]
                    # v1.3.8: every leg trades whole units: pay ceil(...), receive floor(...), each >= 1.
                    slip, gv = float(c["slippage_pct"]), float(c["gold_value_ex_per10k"] or 0)
                    fx, fb, fe = self.fee(x)[0], self.fee(B)[0], self.fee(EX)[0]
                    best = None
                    if d == 1:       # effective prices incl. leg buffer (pay more / receive less on every leg)
                        e1, e2, e3 = p1[0] * (1 + lb), p2[0] * (1 - lb), p3[0] * (1 - lb)
                    else:
                        e1, e2, e3 = p1[0] * (1 - lb), p2[0] * (1 + lb), p3[0] * (1 + lb)
                    if budget >= 1:
                        if d == 1:   # Ex -> X -> B -> Ex ; search whole number of X
                            for qx in _scan(_fl(budget / e1)):
                                cost = _ce(qx * e1)
                                if cost > budget or cost < 1:
                                    continue
                                qb = _fl(qx * e2)
                                if qb < 1:
                                    continue
                                back = _fl(qb * e3)
                                if back - cost < 1:
                                    continue
                                gld = qx * fx + qb * fb + back * fe
                                nt = (back - cost) - cost * slip / 100 - gld / 10000 * gv
                                if best is None or nt > best[0]:
                                    best = (nt, qx, qb, cost, back, gld)
                        else:        # Ex -> B -> X -> Ex ; search whole amount of B bought on leg 1
                            for qb in _scan(_fl(budget / e3)):
                                cost = _ce(qb * e3)
                                if cost > budget or cost < 1:
                                    continue
                                qx = _fl(qb / e2)
                                if qx < 1:
                                    continue
                                back = _fl(qx * e1)
                                if back - cost < 1:
                                    continue
                                gld = qb * fb + qx * fx + back * fe
                                nt = (back - cost) - cost * slip / 100 - gld / 10000 * gv
                                if best is None or nt > best[0]:
                                    best = (nt, qx, qb, cost, back, gld)
                    if best is None:
                        continue
                    _, qx, qb, cost, back, gold = best
                    qx, qb, cost, back = int(qx), int(qb), int(cost), int(back)
                    cap_ex = cost
                    if d == 1:
                        route = "Ex → %s → %s → Ex" % (xn, bn)
                        steps = ["Mua %d %s bằng %d Ex (1 %s ≈ %s Ex; TB giờ %s + đệm %g%% để đứng trên hàng chờ)." % (qx, xn, cost, xn, _f(e1), _f(p1[0]), lb * 100),
                                 "Bán %d %s lấy %d %s (1 %s ≈ %s %s, đã trừ đệm)." % (qx, xn, qb, bn, xn, _f(e2), bn),
                                 "Đổi %d %s về %d Ex (1 %s ≈ %s Ex, đã trừ đệm)." % (qb, bn, back, bn, _f(e3))]
                    else:
                        route = "Ex → %s → %s → Ex" % (bn, xn)
                        steps = ["Đổi %d Ex lấy %d %s (1 %s ≈ %s Ex, đã cộng đệm)." % (cost, qb, bn, bn, _f(e3)),
                                 "Dùng %d %s mua %d %s (1 %s ≈ %s %s, đã cộng đệm)." % (qb, bn, qx, xn, xn, _f(e2), bn),
                                 "Bán %d %s lấy %d Ex (1 %s ≈ %s Ex, đã trừ đệm)." % (qx, xn, back, xn, _f(e1))]
                    vmin = min(legs_vol)
                    pers = 0
                    for k in (1, 2, 3):
                        s2 = self.snaps.get(snap["id"] - k * 3600)
                        if not s2:
                            continue
                        q = [self._mk(s2, x, EX), self._mk(s2, x, B), self._mk(s2, B, EX)]
                        if all(q):
                            a1, a2, a3 = self._px(q[0], x)[0], self._px(q[1], x)[0], self._px(q[2], B)[0]
                            if a1 and a2 and a3:
                                f_old = (a2 * a3 / a1) if d == 1 else (a1 / (a2 * a3))
                                if f_old - 1 > float(c["min_margin_pct"]) / 100:
                                    pers += 1
                    s = {"type": "cycle", "route": route, "item": xn, "item_id": x, "via": bn, "dir": d,
                         "qty": qx, "mid_qty": qb, "cost": cost, "back": back, "profit": back - cost,
                         "factor": round(fac, 4), "margin_pct": round((fac - 1) * 100, 2),
                         "worst_pct": round((worst - 1) * 100, 1) if worst else None, "vol_ex": round(vmin, 1),
                         "liq": self._liq(vmin), "gross_ex": back - cost, "steps": steps, "persist": pers,
                         "legs": [{"pair": "%s/Ex" % xn, "vwap": p1[0], "lo": p1[1], "hi": p1[2], "vol_ex": round(p1[4], 1)},
                                  {"pair": "%s/%s" % (xn, bn), "vwap": p2[0], "lo": p2[1], "hi": p2[2], "vol_ex": round(p2[4] * br[B], 1)},
                                  {"pair": "%s/Ex" % bn, "vwap": p3[0], "lo": p3[1], "hi": p3[2], "vol_ex": round(p3[4], 1)}]}
                    self._finish(s, c, br, cap_ex, gold)
                    if s["net_pct"] < float(c["min_margin_pct"]):
                        continue
                    risk = ["Tính theo giá TB (VWAP) cùng 1 giờ trừ đệm %g%%/chân: cần đặt lệnh chờ ở gần giá TB cả 3 chân; nếu khớp ngay theo giá xấu nhất trong giờ thì lời/lỗ ≈ %s%%." % (lb * 100, s["worst_pct"] if s["worst_pct"] is not None else "?")]
                    if s["liq"] == "Thấp":
                        risk.append("Một chân có khối lượng thấp — dễ kẹt hàng giữa chừng.")
                    if s["margin_pct"] > 30:
                        risk.append("Lệch giá >30%% giữa 2 thị trường là bất thường — thường do thị trường %s mỏng/giá cũ; vào số nhỏ để thử." % bn)
                    if pers == 0:
                        risk.append("Chênh lệch chỉ có trong giờ này, chưa thấy ở 3 giờ trước.")
                    s["risk"] = risk
                    out.append(s)
        out.sort(key=lambda s: (-(s["persist"] > 0), s["margin_pct"] > 30, -(s["per10k"] or 0)))
        for i, s in enumerate(out):
            s["rank"] = i + 1
        return out[:25]

    # ------------------------------------------------------------------ watchlist
    def current_price_ex(self, name):
        for r in self.result.get("rates", []):
            if r["name"].lower() == name.lower():
                return (r["ex"] if r["ex"] is not None else r["ex_live"]), "Currency Exchange"
        it = self.prices.lookup_item(name) or self.prices.lookup_unique(name)
        return (it["ex"], it.get("src")) if it else (None, None)

    def watchlist(self):
        div = self.result.get("div_ex") or self.prices.data.get("divine_ex")
        out = []
        for i, w in enumerate(self.store.config.get("flip_watchlist") or []):
            ex, src = self.current_price_ex(w.get("name", ""))
            tgt = float(w.get("target") or 0)
            unit = w.get("unit", "ex")
            cur = (ex / div if (ex is not None and div) else None) if unit == "div" else ex
            op = w.get("dir", "<=")
            hit = cur is not None and tgt > 0 and (cur <= tgt if op == "<=" else cur >= tgt)
            out.append(dict(w, idx=i, current=cur, current_ex=ex, src=src, hit=hit))
        return out

    def check_watchlist(self):
        fired = set()
        for w in self.watchlist():
            key = "%s|%s|%s|%s" % (w.get("name"), w.get("dir"), w.get("target"), w.get("unit"))
            if w["hit"]:
                fired.add(key)
                if key not in self.fired:
                    msg = "🔔 %s đạt mục tiêu: %s %s (mục tiêu %s %s)" % (w["name"], _f(w["current"]), w.get("unit", "ex").capitalize(),
                                                                       w.get("dir"), w.get("target"))
                    log.warning(msg)
                    if self.notify:
                        try:
                            self.notify("PoE2 Companion — Watchlist", msg)
                        except Exception:
                            pass
        self.fired = fired
        self.store.state["flip_fired"] = sorted(fired)
        self.store.save_state()

    def payload(self):
        with self.lock:
            r = dict(self.result)
        r["busy"] = self.busy
        r["config"] = self.cfg()
        r["next_at"] = self.newest_hour(time.time()) + 7200 + PUBLISH_DELAY     # when the next hour is expected
        r["watchlist"] = self.watchlist()
        return r


# v1.3.8: Currency Exchange only trades whole units -> every leg uses integer quantities.
_EPS = 1e-9
_MAX_SCAN = 20000


def _fl(x):
    return int(math.floor(x + _EPS))


def _ce(x):
    return int(math.ceil(x - _EPS))


def _tick(p):
    """Smallest sensible price step (base units per item): 1 for prices >= 10, else one decade below the leading digit."""
    p = abs(float(p))
    if p >= 10 or p <= 0:
        return 1.0
    return 10.0 ** (math.floor(math.log10(p)) - 1)


def _ceil_tick(x, t):
    return math.ceil(x / t - _EPS) * t


def _floor_tick(x, t):
    return math.floor(x / t + _EPS) * t


def _exec_prices(vwap, lo, hi, c):
    """v1.3.9 executable limit prices from an hourly band (price of x in base units).
    1. clamp the raw min/max fills of the hour to +-wick_pct around the VWAP (outlier wicks are not tradable depth);
    2. BUY = clamped floor rounded down to a price tick + queue_ticks (must sit ABOVE the likely competing bid, never below it);
    3. SELL = clamped ceiling rounded up - queue_ticks (undercut the likely ask); both kept inside [floor..VWAP..ceiling].
    Returns (buy, sell, lo_clamped, hi_clamped) or (None,)*4 when the band is too tight to leave a spread."""
    w = float(c.get("wick_pct", 10)) / 100
    q = max(0, int(c.get("queue_ticks", 1)))
    lo_c, hi_c = max(lo, vwap * (1 - w)), min(hi, vwap * (1 + w))
    lo_c, hi_c = min(lo_c, vwap), max(hi_c, vwap)
    t = _tick(vwap)
    buy = min(_floor_tick(lo_c, t) + q * t, vwap)
    sell = max(_ceil_tick(hi_c, t) - q * t, vwap)
    if buy <= 0 or sell <= buy:
        return None, None, lo_c, hi_c
    return round(buy, 6), round(sell, 6), lo_c, hi_c


def _scan(n_max):
    """Candidate integer quantities 1..n_max (sampled evenly when n_max is huge)."""
    if n_max <= _MAX_SCAN:
        return range(1, n_max + 1)
    step = n_max / float(_MAX_SCAN)
    vals = sorted({max(1, int(k * step)) for k in range(1, _MAX_SCAN + 1)} | {n_max})
    return vals


def _f(x):
    if x is None:
        return "?"
    x = float(x)
    if abs(x) >= 100:
        return "{:,.0f}".format(x)
    if abs(x) >= 10:
        return "%.1f" % x
    if abs(x) >= 1:
        return "%.2f" % x
    return "%.3f" % x
