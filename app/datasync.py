"""Background data auto-update for PoE2 Companion.

 * League auto-detect (GGG trade2 /data/leagues + poe.ninja) at startup and every league_check_interval_h (6h).
   When league is "auto" prices/filter follow the newest temporary league; an explicit league that has ended is
   switched back to "auto" (config league_auto_switch).
 * Prices are refreshed by the scheduler every price_interval_min (30 min); the loot filter is regenerated only when prices
   moved meaningfully (tier crossings / league / Divine rate) or when filter_interval_min elapsed.
 * Gold fees (Currency Exchange) are re-read from poe2db every gold_fees_interval_h (24h) into user/cache/gold_fees.json
   (data/gold_fees.json stays untouched, so code updates never conflict); a failed fetch keeps the existing data.
"""
import html as _html, json, os, re, time, threading, urllib.request
from common import CACHE_DIR, USER_AGENT, log

FEES_URL = "https://poe2db.tw/us/Currency_Exchange"
FEES_CACHE = os.path.join(CACHE_DIR, "gold_fees.json")
_SKIP = ("HC", "Hardcore", "SSF", "Ruthless", "Standard", "Early Access", "Event", "Solo", "Private")


def temp_leagues(names):
    """Softcore trade-league names that look like the current temporary league (newest first as listed by the source)."""
    out = []
    for n in names or []:
        n = str(n or "").strip()
        if n and not any(s in n for s in _SKIP) and n not in out:
            out.append(n)
    return out


def parse_fees(page):
    out = {}
    for name, v in re.findall(r'<a class="item_currency[^"]*"[^>]*>([^<]+)</a>\s*<span>(\d+)</span>', page):
        name = _html.unescape(name).strip()
        if name and int(v) > 0:
            out[name] = int(v)
    return out


class DataSync:
    def __init__(self, app):
        self.app = app
        self.store = app.store
        self.lock = threading.Lock()
        self.busy = set()
        self.started = time.time()
        st = self.store.state.setdefault("datasync", {})
        self.st = st
        self.snap = None            # price snapshot at the last filter generation
        self.last_league_try = 0
        self.last_fees_try = 0

    def cfg(self, k, d=None):
        return self.store.config.get(k, d)

    # ------------------------------------------------------------------ scheduler hook (called every ~60s)
    def tick(self):
        now = time.time()
        if now - self.started < 20:          # let the dashboard come up first
            return
        lg_every = float(self.cfg("league_check_interval_h", 6)) * 3600
        if now - self.last_league_try >= (lg_every if self.st.get("league", {}).get("checked") else 0) and now - self.last_league_try >= 300:
            self.last_league_try = now
            self._spawn("league", self.check_league)
        if self.cfg("gold_fees_auto_update", True):
            fe_every = float(self.cfg("gold_fees_interval_h", 24)) * 3600
            last = self.st.get("gold_fees", {}).get("updated") or 0
            if now - last >= fe_every and now - self.last_fees_try >= 3600:
                self.last_fees_try = now
                self._spawn("fees", self.refresh_gold_fees)

    def _spawn(self, key, fn):
        with self.lock:
            if key in self.busy:
                return False
            self.busy.add(key)

        def run():
            try:
                fn()
            except Exception as e:
                log.exception("DataSync %s: %s", key, e)
            finally:
                with self.lock:
                    self.busy.discard(key)
        threading.Thread(target=run, daemon=True, name="DataSync-" + key).start()
        return True

    def run_all(self):
        """Manual 'sync now' button: league + gold fees + prices (+filter)."""
        self.last_league_try = time.time()
        self._spawn("league", self.check_league)
        self._spawn("fees", self.refresh_gold_fees)
        self.app.refresh_prices(True)

    # ------------------------------------------------------------------ league
    def check_league(self):
        prices = self.app.prices
        trade, ninja = [], []
        try:
            d = prices._trade_http("/data/leagues")
            trade = [x.get("id") or x.get("text") for x in (d.get("result") or []) if (x.get("realm") in (None, "poe2"))]
        except Exception as e:
            log.warning("League check (trade2): %s", e)
        try:
            ninja = prices.ninja_leagues()
        except Exception as e:
            log.warning("League check (poe.ninja): %s", e)
        t_trade, t_ninja = temp_leagues(trade), temp_leagues(ninja)
        cur = (t_trade[0] if t_trade else (t_ninja[0] if t_ninja else None))
        info = self.st.setdefault("league", {})
        info["checked"] = time.time()
        info["source"] = "trade2" if t_trade else ("poe.ninja" if t_ninja else None)
        if not cur:
            info["error"] = "Không lấy được danh sách league (trade2 / poe.ninja)"
            self._persist()
            return None
        info["error"] = None
        info["all"] = (trade or ninja)[:12]
        prev = info.get("current")
        info["current"] = cur
        prices.detected_league = cur
        if prev and prev != cur:
            info["previous"], info["changed_at"] = prev, time.time()
            log.info("🆕 League mới phát hiện: %s (trước đó %s) → cập nhật giá + filter", cur, prev)
            self.app.notify("League mới: %s" % cur, "Đang tải giá và tạo lại loot filter cho league mới.")
            if (self.cfg("league") or "auto").lower() == "auto":
                self.app.refresh_prices(True)
        # an explicit league that no longer exists (ended) → follow the new one
        want = (self.cfg("league") or "auto").strip()
        known = {*trade, *ninja}
        if want.lower() != "auto" and len(known) >= 2 and want not in known and self.cfg("league_auto_switch", True):
            log.warning("League '%s' đã kết thúc / không còn trong danh sách → chuyển league về 'auto' (%s)", want, cur)
            self.store.update_config({"league": "auto"})
            self.app.notify("League đã kết thúc", "'%s' không còn → tự chuyển sang %s." % (want, cur))
            self.app.refresh_prices(True)
        self._persist()
        log.info("League hiện tại: %s (nguồn %s)", cur, info["source"])
        return cur

    # ------------------------------------------------------------------ gold fees
    def refresh_gold_fees(self):
        fl = self.app.flipper
        info = self.st.setdefault("gold_fees", {})
        info["tried"] = time.time()
        try:
            req = urllib.request.Request(FEES_URL, headers={"User-Agent": USER_AGENT, "Accept": "text/html"})
            with urllib.request.urlopen(req, timeout=40) as r:
                page = r.read().decode("utf-8", "replace")
            new = parse_fees(page)
            cur = dict(fl.fees_raw)
            if len(new) < max(60, int(len(cur) * 0.25)):
                raise RuntimeError("poe2db trả quá ít dòng phí (%d, đang có %d) — giữ dữ liệu cũ" % (len(new), len(cur)))
            changed = sum(1 for k, v in new.items() if cur.get(k) != v)
            cur.update(new)
            tmp = FEES_CACHE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cur, f, ensure_ascii=False, indent=0)
            os.replace(tmp, FEES_CACHE)
            fl.reload_fees()
            info.update(updated=time.time(), count=len(cur), changed=changed, error=None)
            log.info("Gold fee (poe2db): %d dòng, %d thay đổi", len(new), changed)
        except Exception as e:
            info["error"] = str(e)
            log.warning("Cập nhật gold fee lỗi (giữ dữ liệu cũ): %s", e)
        self._persist()

    # ------------------------------------------------------------------ filter regeneration policy
    def _tier(self, ex, d):
        th = self.cfg("thresholds") or {}
        div = (d or 0) * float(th.get("divine_tier_div", 1.0)) if d else 1e18
        return 3 if ex >= div else 2 if ex >= float(th.get("high_ex", 25)) else 1 if ex >= float(th.get("mid_ex", 4)) else 0

    def take_snapshot(self):
        p = self.app.prices.data
        d = p.get("divine_ex")
        self.snap = {"league": p.get("league"), "divine": d,
                     "tiers": {k: self._tier(v["ex"], d) for k, v in (p.get("items") or {}).items() if v.get("ex") is not None}}

    def filter_needed(self, f_age_min):
        """(bool, reason) — should the loot filter be regenerated after a price refresh?"""
        p = self.app.prices.data
        s = self.snap
        if not s:
            return True, "lần đầu"
        if p.get("league") != s["league"]:
            return True, "league đổi"
        d0, d1 = s.get("divine"), p.get("divine_ex")
        if d0 and d1 and abs(d1 - d0) / d0 >= 0.10:
            return True, "Divine đổi %.0f%%" % (100 * (d1 - d0) / d0)
        cross = new = 0
        for k, v in (p.get("items") or {}).items():
            if v.get("ex") is None:
                continue
            t = self._tier(v["ex"], d1)
            if k in s["tiers"]:
                cross += (t != s["tiers"][k])
            elif t >= 1:
                new += 1
        tiered = max(1, sum(1 for t in s["tiers"].values() if t >= 1))
        if cross + new >= max(2, int(0.03 * tiered)):
            return True, "%d item đổi tier" % (cross + new)
        if f_age_min >= float(self.cfg("filter_interval_min", 90)):
            return True, "định kỳ"
        return False, "giá chưa đổi đáng kể (%d item đổi tier)" % cross

    # ------------------------------------------------------------------ status
    def _persist(self):
        try:
            self.store.save_state()
        except Exception:
            pass

    def status(self):
        p = self.app.prices.data
        fs = self.app.filter_status or {}
        lg = self.st.get("league", {})
        gf = self.st.get("gold_fees", {})
        return {"league": {"current": lg.get("current"), "previous": lg.get("previous"), "checked": lg.get("checked"),
                           "changed_at": lg.get("changed_at"), "source": lg.get("source"), "error": lg.get("error"),
                           "using": p.get("league"), "wanted": p.get("wanted_league")},
                "prices": {"updated": p.get("updated"), "interval_min": self.cfg("price_interval_min", 30)},
                "filter": {"time": fs.get("time"), "ok": fs.get("ok"), "reason": fs.get("reason"), "rules": fs.get("rules")},
                "gold_fees": {"updated": gf.get("updated"), "count": gf.get("count"), "error": gf.get("error"), "changed": gf.get("changed"),
                              "interval_h": self.cfg("gold_fees_interval_h", 24)},
                "busy": sorted(self.busy)}
