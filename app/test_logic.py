"""Offline tests for the parts where a mistake costs money, data or safety. Run: python app/test_logic.py"""
import gzip, http.client, json, os, pathlib, sys, tempfile, time, types, unittest, urllib.error

if "POE2C_USER_DIR" not in os.environ:      # must be set before importing common: never touch the real user/ folder
    os.environ["POE2C_USER_DIR"] = tempfile.mkdtemp(prefix="poe2c_test_")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import datasync, main, overlay, prices, winutil, zones  # noqa: E402,F401  (a module that cannot be imported must fail here)
import common, flipping, gemprice, runeshape, selftest, updater, web  # noqa: E402
from flipping import CHAOS, DIV, EX  # noqa: E402

ITEM = "Metadata/Items/Test/Item"


def market(x, base, vol_x, vwap, lo, hi):
    return {"market_pair": [x, base], "volume_traded": {x: vol_x, base: vol_x * vwap},
            "lowest_ratio": {x: 1, base: lo}, "highest_ratio": {x: 1, base: hi}, "lowest_stock": {}, "highest_stock": {}}


class Prices:
    data = {"league": "L", "wanted_league": "L", "divine_ex": 300}

    def lookup_item(self, name):
        return None
    lookup_unique = lookup_item


class Flip(unittest.TestCase):
    def setUp(self):
        self.store = common.Store()
        self.f = flipping.Flipper(self.store, Prices())
        self.f.names = {EX: "Exalted Orb", DIV: "Divine Orb", CHAOS: "Chaos Orb", ITEM: "Test Item"}
        self.f.fees_raw = {"Exalted Orb": 10, "Test Item": 100}

    def snaps(self, bands):
        """bands: (lo, hi) per hour, oldest first."""
        self.f.snaps = {3600 * i: {"id": 3600 * i, "complete": True,
                                   "markets": {ITEM + "|" + EX: market(ITEM, EX, 1000, 33, lo, hi)}}
                        for i, (lo, hi) in enumerate(bands, 1)}
        return self.f.analyze("L")["spread"]

    def test_exec_prices_ignore_wicks(self):
        c = {"wick_pct": 6, "queue_ticks": 1}
        self.assertEqual(flipping._exec_prices(33, 10, 90, c)[:2], (32, 34))       # 31.02 -> 31 + 1 ; 34.98 -> 35 - 1
        self.assertEqual(flipping._exec_prices(33, 32.9, 33.1, c)[:2], (None, None))

    def test_spread_whole_units_and_profit(self):
        s, = self.snaps([(30, 36)] * 7)
        self.assertEqual((s["buy"], s["sell"], s["qty"], s["pay_base"], s["got_base"]), (32, 34, 3, 96, 102))
        self.assertEqual(s["gold"], 3 * 100 + 102 * 10)
        self.assertAlmostEqual(s["net_ex"], 6 - 0.96)       # 1% slippage on 96 Ex
        self.assertEqual((s["touch"], s["touch_of"]), (6, 6))

    def test_spread_needs_prices_that_traded_before(self):
        self.assertEqual(self.snaps([(32.5, 33.5)] * 6 + [(30, 36)]), [])
        self.assertEqual(self.snaps([(32.5, 33.5)] * 4 + [(30, 36)] * 3), [])      # only 2 of 6 hours
        self.assertEqual(self.snaps([(32.5, 33.5)] * 3 + [(30, 36)] * 4)[0]["touch"], 3)

    def test_due_right_after_the_hour(self):
        h = 1000 * 3600
        self.f.result = {"hour": h - 3600, "league": "L", "error": None}
        self.f.last_try = h + 20
        self.assertFalse(self.f.due(h + 3600 + 5))       # not published yet
        self.assertTrue(self.f.due(h + 3600 + 11))
        self.f.last_try = h + 3600 + 11
        self.assertFalse(self.f.due(h + 3600 + 30))      # published late: next try after a minute
        self.assertTrue(self.f.due(h + 3600 + 75))
        self.f.result["hour"] = h
        self.assertFalse(self.f.due(h + 3600 + 75))
        self.f.result["league"] = "old"
        self.assertTrue(self.f.due(h + 3600 + 75))

    def test_refresh_downloads_each_hour_once(self):
        calls = []

        def get(url, timeout=40):
            calls.append(url)
            return {"markets": [dict(market(ITEM, EX, 1000, 33, 30, 36), market_id=ITEM + "|" + EX, league="L")]}
        self.store.config["flip"] = {"history_h": 5}
        real, flipping._get = flipping._get, get
        try:
            self.assertTrue(self.f.refresh())
            self.assertEqual(len(calls), 6)
            self.assertFalse(self.f.due())
            self.assertTrue(self.f.refresh())
            self.assertEqual(len(calls), 6)
        finally:
            flipping._get = real

    def test_old_cache_format_is_converted(self):
        p = self.f._cache_path("L", 3600)
        with open(p[:-3], "w", encoding="utf-8") as f:
            json.dump({"id": 3600, "markets": {}}, f)
        for _ in range(2):      # first from .json, then from .json.gz
            self.assertEqual(self.f._load_hour("L", 3600, time.time())["id"], 3600)
            self.assertFalse(os.path.exists(p[:-3]))
            with gzip.open(p, "rt", encoding="utf-8") as f:
                self.assertEqual(json.load(f)["id"], 3600)
        os.remove(p)

    def test_old_cache_files_are_dropped(self):
        paths = [os.path.join(flipping.CX_DIR, n) for n in ("L_1.json", "L_2.json")]
        for p, age_h in zip(paths, (100, 10)):
            open(p, "w").close()
            os.utime(p, (time.time() - age_h * 3600,) * 2)
        self.f._prune_cache()
        self.assertEqual([os.path.exists(p) for p in paths], [False, True])


class Zones(unittest.TestCase):
    def setUp(self):
        self.guide = zones.Guide()
        self.events = []
        self.w = zones.ClientWatcher(lambda: None, lambda *a, **k: self.events.append(a))

    def enter(self, zone, gen=None):
        if gen:
            self.w.process_line('x Generating level %d area "%s" with seed %d' % gen)
        self.w.process_line("x [SCENE] Set Source [%s]" % zone)

    def test_map_screens_are_not_zones(self):
        self.enter("Canal Hideout", (65, "HideoutCanal", 1))
        for z in ("Atlas", "Canal Hideout", "Act 5", "Canal Hideout"):
            self.enter(z)
        self.assertEqual([e[0] for e in self.events], ["Canal Hideout"])

    def test_going_back_to_an_open_area_keeps_its_id(self):
        self.enter("The Cisterns", (55, "G5_3_1", 7))
        self.enter("The Hideaway", (60, "G5_town", 1))
        self.enter("The Cisterns")
        self.assertEqual(self.events[-1], ("The Cisterns", "G5_3_1", 55, "7"))

    def test_classify(self):
        got = [zones.classify(z, i, lv, self.guide) for z, i, lv in (
            ("The Ardura Caravan", "G2_town", 32), ("The Hideaway", "G5_town", 60), ("The Ziggurat Refuge", "G_Endgame_Town", 65),
            ("Brand New Zone", "G5_99", 58), ("Bandit Caravan", "Conquerors_Caravan", 20), ("The Trial of Chaos", "G3_10", 80),
            ("Slash", "MapSlash", 72), ("Canal Hideout", "HideoutCanal", 65), ("Somewhere", None, None))]
        self.assertEqual(got, ["town"] * 3 + ["campaign"] * 2 + ["map"] * 2 + ["hideout", "unknown"])
        self.assertEqual((zones.act_of("G5_99"), zones.act_of("MapSlash")), ("Act 5", None))


class MapSession(unittest.TestCase):
    def test_clock_pauses_in_hideout_and_goes_on_in_the_same_map(self):
        app = main.App(headless=True)
        real, now = main.time, [1000.0]
        main.time = types.SimpleNamespace(time=lambda: now[0])
        try:
            app.reset_session()
            for wait, zone, area, seed in ((0, "Slash", "MapSlash", 1), (100, "Hideout", "HideoutCanal", 9), (500, "Slash", "MapSlash", 1),
                                           (60, "Hideout", "HideoutCanal", 9), (10, "Oasis", "MapOasis", 2), (40, "Hideout", "HideoutCanal", 9)):
                now[0] += wait
                app.on_zone(zone, area, 72, seed)
            s = app.session_info()
        finally:
            main.time = real
        self.assertEqual([(r["name"], r["sec"]) for r in s["runs"]], [("Oasis", 40), ("Slash", 160)])
        self.assertEqual((s["count"], s["count_done"], s["avg"]), (2, 2, 100))


class Hotkeys(unittest.TestCase):
    def test_bad_combos_are_refused(self):
        winutil.check_hotkeys({"hideout": "F5", "refresh": "", "guide": "Ctrl+Alt+Z", "evaluate": "x"})
        for bad in ({"guide": "Z"}, {"guide": "Shift+Z"}, {"guide": "Ctl+Z"}, {"guide": "F25"}, {"hideout": "F5", "refresh": "f5"}):
            with self.assertRaises(ValueError):
                winutil.check_hotkeys(bad)

    def test_only_the_game_gets_the_chat_keys(self):
        for title, exe, want in (("Path of Exile 2", "pathofexile.exe", True), ("Path of Exile 2", "pathofexilesteam.exe", True),
                                 ("Path of Exile 2", "", True), ("Path of Exile 2", "renamed.exe", True), ("Path of Exile 2 on GeForce NOW", "geforcenow.exe", True),
                                 ("Path of Exile 2 - Google Chrome", "chrome.exe", False), ("Path of Exile 2", "explorer.exe", False),
                                 ("Path of Exile 2 Wiki", "", False), ("Notes", "pathofexile.exe", False)):
            self.assertEqual(winutil.is_game_window(title, exe), want, (title, exe))

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_window_lookup(self):
        self.assertIn(winutil.game_focused(), (True, False))
        self.assertIn(winutil.game_running(), (True, False))


class PriceData(unittest.TestCase):
    def book(self, **data):
        b = prices.PriceBook(common.Store())
        b.data.update(data)
        return b

    def test_failed_category_keeps_recent_prices(self):
        b = self.book()
        b._failed = {("poe2scout", "ritual")}
        old = {"updated": time.time() - 3600, "items": {n: {"name": n, "ex": 5, "src": "poe2scout", "cat": c, **x} for n, c, x in (
            ("Omen", "ritual", {}), ("Ancient Omen", "ritual", {"kept": time.time() - (prices.KEEP_H + 1) * 3600}), ("Rune", "runes", {}))}}
        items = {}
        self.assertEqual(b._keep_failed_items(items, old), 1)
        self.assertEqual((list(items), items["Omen"]["kept"]), (["Omen"], old["updated"]))

    def test_renamed_unique_bases(self):
        b = self.book()
        b.trade2_types = {"Irradiated Tablet"}
        b.unique_types = {"The Grand Project": ["Irradiated Tablet"], "Thunderstep": ["Runemastered Studded Boots", "Studded Boots"]}
        b.ensure_trade2_types = lambda: None
        row = lambda n, base, pv: {"name": n, "base": base, "cat": "x", "pv": pv, "prim": "exalted", "rates": {}, "qty": 500, "corrupted": False}
        b._ninja_unique_rows = lambda lg: [row("The Grand Project", "Irradiated Tablet", 3000)]
        b._scout_unique_rows = lambda lg: [row("The Grand Project", "Precursor Tablet", 3400), row("Thunderstep", "Steeltoe Boots", 1)]
        b._load_ref = lambda *a: None
        uq, _, _ = b._collect_uniques("L", 300, ["L"])
        self.assertEqual({k: r["v"]["0"]["cur"]["ex"] for k, r in uq.items()},
                         {"The Grand Project|Irradiated Tablet": 3000, "Thunderstep|Studded Boots": 1})

    def test_retry(self):
        calls, answers = [], []

        def urlopen(req, timeout=0):
            calls.append(1)
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a
        ok = lambda: __import__("contextlib").nullcontext(types.SimpleNamespace(read=lambda: b"[1]"))
        err = lambda code: urllib.error.HTTPError("u", code, "", {}, None)
        real, waits = prices.urllib.request.urlopen, prices.RETRY_WAIT
        prices.urllib.request.urlopen, prices.RETRY_WAIT = urlopen, (0, 0)
        prices._down.clear()
        try:
            answers[:] = [ConnectionResetError(), http.client.RemoteDisconnected(), ok()]
            self.assertEqual((prices.http_json("http://h/x"), len(calls)), ([1], 3))
            for code in (404, 429):         # asking again would not help / would make a rate limit worse
                calls.clear()
                answers[:] = [err(code)]
                self.assertRaises(urllib.error.HTTPError, prices.http_json, "http://h/x")
                self.assertEqual(len(calls), 1)
            calls.clear()
            answers[:] = [err(503)] * 7     # 3 + 3 tries, then the host counts as down: 1 try
            for _ in range(3):
                self.assertRaises(urllib.error.HTTPError, prices.http_json, "http://h/x")
            self.assertEqual(len(calls), 7)
        finally:
            prices.urllib.request.urlopen, prices.RETRY_WAIT = real, waits
            prices._down.clear()


class Limits(unittest.TestCase):
    def test_numbers(self):
        common.check_limits({"price_interval_min": 30, "league": "x", "flip": {"capital": 1, "fee_overrides": {}}})
        for bad in ({"price_interval_min": 0}, {"price_interval_min": None}, {"flip": {"slippage_pct": float("nan")}},
                    {"flip": {"capital": "9"}}, {"flip": 3}):
            with self.assertRaises(ValueError):
                common.check_limits(bad)

    def test_default_config_is_within_limits(self):
        common.check_limits(common.DEFAULT_CONFIG)
        common.check_limits({"flip": flipping.DEFAULT_FLIP})


PANEL = [("1x Thaumaturgic Flux (Level 19)", 178), ("Skill Level 20: Bitter Dead", 238), ("ix Warding Rune 0f Equinox", 297),
         ("3x Greater Chaos Orb", 357), ("Verisium Pile", 416), ("1x Rune Nobody Has Priced", 476)]


class Runeshape(unittest.TestCase):
    W, H = 3440, 1361
    PRICES = {"Thaumaturgic Flux (Level 19)": 2, "Thaumaturgic Flux (Level 20)": 14, "Warding Rune of Equinox": 5, "Greater Chaos Orb": 20,
              "Chaos Orb": 8}

    def words(self, rows, right=762, dy=37):
        out = []
        for text, y in rows:
            x = right
            for w in reversed(text.split()):
                out.append((w, x - 11 * len(w), y + dy - 10, x, y + dy + 10))
                x -= 11 * len(w) + 8
        return out

    GEMS = ["Bitter Dead", "Grim Pillars", "Scouring Flame"]

    def read(self, words):
        return runeshape.read_rows(words, runeshape.Names(self.PRICES, self.GEMS), self.W, self.H)

    def test_rows(self):
        got = [(r["kind"], r["name"], r["qty"], r["level"]) for r in self.read(self.words(PANEL))]
        self.assertEqual(got, [("item", "Thaumaturgic Flux (Level 19)", 1, None), ("gem", "Bitter Dead", 1, 20), ("item", "Warding Rune of Equinox", 1, None),
                               ("item", "Greater Chaos Orb", 3, None), ("pile", "Verisium", 1, None), ("unknown", None, 1, None)])

    def test_other_screens_are_ignored(self):
        self.assertEqual(self.read(self.words([("1x Greater Chaos Orb", 178)], right=600)), [])      # not where the list is
        self.assertEqual(self.read(self.words([("Life 2150/2150", 178), ("hello there", 300)])), [])

    def test_a_near_miss_is_not_priced(self):
        n = runeshape.Names(self.PRICES, self.GEMS)
        find = lambda text: tuple(n.find(text)[k] for k in ("kind", "name", "level"))
        for text in ("1x Thaumaturgic Flux (Level 18)", "1x Lesser Chaos Orb"):
            self.assertEqual(find(text), ("unknown", None, None), text)
        self.assertEqual(find("1x Grcater Chaos Orb"), ("item", "Greater Chaos Orb", None))      # and not the plain Chaos Orb
        self.assertEqual(find("6 Kx Skill: Bitter Dcad"), ("gem", "Bitter Dead", None))          # rune pictures read as letters
        self.assertEqual(find("Support: Scouring Flame"), ("gem", "Scouring Flame", None))
        self.assertEqual(find("Rare Unique Item")[0], "random")
        self.assertIsNone(n.find("NTAINED NON-UNIQUE ARMOUR AND WEAPONS WILL ONLY R"))
        self.assertEqual(find("Skill Level 2O: Grim Pillars"), ("gem", "Grim Pillars", 20))

    def test_labels(self):
        p = types.SimpleNamespace(data={"divine_ex": 300}, lookup_item=lambda n: {"ex": {"Verisium": 0.022}.get(n) or self.PRICES[n]})
        r = runeshape.Runeshape(types.SimpleNamespace(prices=p), None)
        gem = {("Bitter Dead", 20): {"ex": 600, "n": 9, "url": "u"}, ("Grim Pillars", None): {"ex": 9000, "n": 1, "url": "u"},
               ("Scouring Flame", None): {"ex": None, "n": 0, "url": "u"}, ("X", None): None}
        r.gems = types.SimpleNamespace(get=lambda n, lv: gem[n, lv])
        row = lambda kind, name, qty=1, level=None: {"kind": kind, "name": name, "qty": qty, "level": level, "text": "", "y": 0}
        got = r.priced([row("item", "Greater Chaos Orb", 3), row("gem", "Bitter Dead", 1, 20), row("gem", "Grim Pillars"), row("gem", "Scouring Flame"),
                        row("gem", "X"), row("pile", "Verisium"), row("random", None), row("unknown", None)])
        self.assertEqual([x["label"] for x in got], ["60 Ex", "~2.0 Div", "~30.0 Div", "chưa ai rao", "chưa có giá", "0.022 Ex/cái",
                                                     "ngẫu nhiên", "chưa có giá"])
        self.assertEqual([x["best"] for x in got], [False, True] + [False] * 6)      # a single seller's 30 Div does not count

    def test_place(self):
        self.assertEqual(runeshape.rows_rect(2560, 1440)[0], 66)        # 16:9: no black bars
        self.assertAlmostEqual(runeshape.ui_left(3440, 1361), 87, delta=1)

    def test_open_check(self):
        from PIL import Image
        img = Image.new("RGB", (626, 694), (100, 90, 73))
        self.assertFalse(runeshape.looks_open(runeshape.small(img)))
        img.paste((177, 166, 146), (0, 10, 626, 58))
        a = runeshape.small(img)
        self.assertTrue(runeshape.looks_open(a))
        self.assertTrue(runeshape.same(a, runeshape.small(img)))
        img.paste((60, 50, 40), (400, 30, 600, 40))
        self.assertFalse(runeshape.same(a, runeshape.small(img)))


class Gems(unittest.TestCase):
    def setUp(self):
        self.calls, self.fail, self.empty = [], 0, False
        self.g = gemprice.GemPrices(types.SimpleNamespace(data={"league": "My League"}, live_blocked_for=lambda: 0, _trade_http=self.http,
                                                          lookup_item=lambda n: {"Divine Orb": {"ex": 300}}.get(n)))
        self.saved = {k: getattr(gemprice, k) for k in ("SKILLS", "SUPPORTS", "PACE_S", "RETRY_S", "IDLE_S")}
        for k, v in {"SKILLS": ("Grim Pillars",), "SUPPORTS": ("Scouring Flame",), "PACE_S": 0, "RETRY_S": 0, "IDLE_S": 0.01}.items():
            setattr(gemprice, k, v)

    def tearDown(self):
        self.g.stop()
        if self.g._thread:
            self.g._thread.join(5)       # it may still be writing the file
        for k, v in self.saved.items():
            setattr(gemprice, k, v)
        if os.path.exists(gemprice.PATH):
            os.remove(gemprice.PATH)

    def http(self, path, body=None):
        self.calls.append((path, body))
        if self.fail:
            self.fail -= 1
            raise RuntimeError("429")
        if body:
            return {"id": "q1", "total": 7, "result": [] if self.empty else ["a", "b"]}
        offer = lambda amount, cur, level: {"listing": {"price": {"amount": amount, "currency": cur}},
                                            "item": {"properties": [{"name": "[Skill]"}, {"name": "[GemLevel|Level]", "values": [["%d (Max)" % level, 0]]}]}}
        return {"result": [offer(1, "exalted", 20), offer(90, "exalted", 20), offer(100, "exalted", 20), offer(110, "exalted", 20), offer(1, "divine", 20),
                           offer(5, "exalted", 19), offer(3, "strange", 20), None]}

    def until(self, ok):
        end = time.time() + 5
        while not ok() and time.time() < end:
            time.sleep(0.01)
        self.assertTrue(ok())

    def test_all_gems_are_fetched_without_opening_the_list(self):
        self.fail = 2
        self.g.start(lambda: 3600)
        self.until(lambda: self.g.version == 3)
        r = self.g.get("Grim Pillars", 20)
        self.assertEqual((r["ex"], r["n"], r["url"]), (105, 7, gemprice.WEB + "My%20League/q1"))     # bait offer, wrong level, unknown currency dropped
        self.assertEqual([c[1]["query"]["filters"]["misc_filters"]["filters"].get("gem_level") for c in self.calls if c[1]][-2:],
                         [{"min": 20, "max": 20}, None])
        self.assertEqual(len(self.calls), 2 + 3 * 2)                                 # 2 refused + (search + fetch) for each gem
        time.sleep(0.1)
        self.assertEqual(len(self.calls), 8)                                         # nothing more within the hour
        again = gemprice.GemPrices(self.g.prices)
        self.assertEqual(again.get("Grim Pillars", 20)["ex"], 105)                   # also after a restart
        self.assertIsNone(again.due(3600))                                           # a restart does not ask again
        for g in again.data.values():
            g["t"] -= 3700
        self.assertEqual(again.due(3600)[1:], ("Grim Pillars", None))                # but old prices are renewed

    def test_reading_never_asks_but_a_new_gem_joins_the_list(self):
        self.assertIsNone(self.g.get("Bitter Dead", 20))
        self.assertEqual(self.calls, [])
        self.assertIn(("Bitter Dead", 20), self.g.known())
        self.g.start(lambda: 3600)
        self.until(lambda: self.g.get("Bitter Dead", 20))

    def test_nobody_sells(self):
        self.empty = True
        self.g.start(lambda: 3600)
        self.until(lambda: self.g.get("Grim Pillars"))
        self.assertIsNone(self.g.get("Grim Pillars")["ex"])

    def test_gives_up_for_a_while(self):
        self.fail = 99
        self.g.start(lambda: 3600)
        self.until(lambda: len(self.g._tried) == 3)
        time.sleep(0.1)
        self.assertEqual(len(self.calls), 3 * gemprice.TRIES)

    def test_off(self):
        self.g.start(lambda: None)
        time.sleep(0.1)
        self.assertEqual(self.calls, [])


class Scheduler(unittest.TestCase):
    def runs(self, age_h, **data):
        """Number of price downloads in the first round after a start with prices of this age."""
        calls, stop = [], types.SimpleNamespace(n=0)
        stop.is_set = lambda: stop.n > 0
        stop.wait = lambda s: setattr(stop, "n", 1)
        app = types.SimpleNamespace(_stop=stop, store=common.Store(), datasync=types.SimpleNamespace(tick=lambda: None),
                                    flipper=types.SimpleNamespace(check_watchlist=lambda: None),
                                    prices=types.SimpleNamespace(data=dict(data, updated=time.time() - age_h * 3600), busy=False,
                                                                 refresh=lambda: calls.append(1) or True))
        main.App.scheduler(app)
        os.remove(common.CONFIG_PATH)
        return len(calls)

    def test_prices_once_a_day_even_after_a_restart(self):
        self.assertEqual([self.runs(h) for h in (1, 23, 25)], [0, 0, 1])
        self.assertEqual(self.runs(1, warning="new league"), 1)      # no data for a new league yet: keep looking


class Config(unittest.TestCase):
    def test_broken_config_is_kept(self):
        broken = '{"league": "Mine",}'
        with open(common.CONFIG_PATH, "w", encoding="utf-8") as f:
            f.write(broken)
        self.assertEqual(common.Store().config["league"], "auto")
        with open(common.CONFIG_PATH + ".bad", encoding="utf-8") as f:
            self.assertEqual(f.read(), broken)

    def test_auto_update_is_switched_on_once(self):
        def load(text):
            with open(common.CONFIG_PATH, "w", encoding="utf-8") as f:
                f.write(text)
            return common.Store()
        s = load('{"auto_apply_update": false}')            # saved by an older version
        self.assertTrue(s.config["auto_apply_update"])
        s.update_config({"auto_apply_update": False})       # the user's own choice
        self.assertFalse(common.Store().config["auto_apply_update"])
        os.remove(common.CONFIG_PATH)

    def test_old_overlay_setting_is_kept(self):
        with open(common.CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump({"runeshape_rpc": False, "hotkeys": {"equip": "Ctrl+Alt+E"}}, f)
        c = common.Store().config
        self.assertEqual((c["runeshape_overlay"], "equip" in c["hotkeys"]), (False, False))

    def test_old_price_interval_changes_once(self):
        for saved, now in (({"price_interval_min": 30}, 1440), ({"price_interval_min": 60, "runeshape_text_pct": 100}, 1440),
                           ({"price_interval_min": 20}, 20), ({"price_interval_min": 60, "price_daily_default": True}, 60)):
            with open(common.CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(saved, f)
            self.assertEqual(common.Store().config["price_interval_min"], now)
        os.remove(common.CONFIG_PATH)

    def test_bom_is_accepted(self):
        with open(common.CONFIG_PATH, "w", encoding="utf-8-sig") as f:
            f.write('{"league": "Mine"}')
        self.assertEqual(common.Store().config["league"], "Mine")
        os.remove(common.CONFIG_PATH)


class Web(unittest.TestCase):
    def test_other_sites_cannot_post(self):
        app = types.SimpleNamespace(store=common.Store(), updater=types.SimpleNamespace(status=dict))
        srv = web.start_server(app, 0)
        port = srv.server_address[1]

        def post(headers):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c.request("POST", "/api/update/config", '{"update_repo": "evil/x"}', headers)
            code = c.getresponse().status
            c.close()
            return code
        js = {"Content-Type": "application/json"}
        try:
            for origin in ("https://evil.example", "null", "http://127.0.0.1:1"):
                self.assertEqual(post(dict(js, Origin=origin)), 403)
            self.assertEqual(post({"Content-Type": "text/plain"}), 415)
            self.assertNotEqual(app.store.config["update_repo"], "evil/x")
            self.assertEqual(post(dict(js, Origin="http://127.0.0.1:%d" % port)), 200)
            self.assertEqual(post(js), 200)
        finally:
            srv.shutdown()
            srv.server_close()


class Settings(unittest.TestCase):
    def setUp(self):
        self.started = []
        self.app = types.SimpleNamespace(store=common.Store(), runeshape=None,
                                         hotkeys=types.SimpleNamespace(change=self.started.append))
        self.srv = web.start_server(self.app, 0)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        os.remove(common.CONFIG_PATH)

    def post(self, path, body):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        c.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        r = c.getresponse()
        out = r.status, json.loads(r.read())
        c.close()
        return out

    def test_bad_values_are_refused_and_not_saved(self):
        for body in ({"price_interval_min": 0}, {"hotkeys": {"guide": "Z"}}):
            code, r = self.post("/api/config", body)
            self.assertEqual((code, r["ok"]), (400, False))
        self.assertEqual(self.app.store.config["hotkeys"]["guide"], "Ctrl+Alt+Z")
        self.assertEqual(self.app.store.config["price_interval_min"], 1440)

    def test_hotkeys_apply_at_once(self):
        self.assertEqual(self.post("/api/config", {"hotkeys": {"refresh": "F6"}})[0], 200)
        self.assertEqual(self.post("/api/config", {"hotkeys": {"refresh": "F6"}, "price_interval_min": 60})[0], 200)
        self.assertEqual([k["refresh"] for k in self.started], ["F6"])     # unchanged keys are not registered again


class Update(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(dir=common.USER_DIR)
        self.saved = updater.ROOT
        updater.ROOT = self.root
        self.restarts = []
        self.u = updater.Updater(common.Store(), on_restart=lambda: self.restarts.append(1))

    def tearDown(self):
        updater.ROOT = self.saved

    def write(self, base, rel, text):
        p = os.path.join(base, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        return p

    def test_failed_merge_keeps_local_work(self):
        self.write(self.root, "app/x.py", "mine")

        def fail():
            raise updater.UpdateError("diverged")
        self.u.mode, self.u._apply_git = lambda: "git", fail
        self.u._apply_zip = lambda: self.fail("must not overwrite a git checkout")
        self.u._apply_worker(True)
        self.assertEqual((self.u.last_apply["ok"], self.u.phase, self.restarts), (False, "idle", []))

    def test_check_works_when_the_api_limit_is_used_up(self):
        self.u._http = lambda url, *a, **k: (200, {}, b'{"version": "9.0.0"}') if "raw.githubusercontent" in url else (403, {}, b"{}")
        self.assertEqual(self.u._check_api()["version"], "9.0.0")

    def test_broken_release_is_not_installed(self):
        for body, ok in (("import sys; sys.exit(1)", False), ("", True)):
            installed = []

            def fill(stage):
                self.write(stage, "version.json", "{}")
                self.write(stage, "app/test_logic.py", body)
            try:
                self.u._staged(fill, installed.append)
            except updater.UpdateError:
                pass
            self.assertEqual(bool(installed), ok)

    def test_zip_install_keeps_edited_data(self):
        stage = tempfile.mkdtemp(dir=common.USER_DIR)
        edited, plain = self.write(self.root, "data/zones.json", "old"), self.write(self.root, "data/fees.json", "old")
        self.u.meta["data_hashes"] = {"data/zones.json": updater._sha256(edited), "data/fees.json": updater._sha256(plain)}
        self.write(self.root, "data/zones.json", "mine")
        gone = self.write(self.root, "app/gone.py", "")
        for rel in ("data/zones.json", "data/fees.json", "app/x.py", "version.json"):
            self.write(stage, rel, "new")
        self.u._install_stage(stage)
        read = lambda p: pathlib.Path(p).read_text(encoding="utf-8")
        self.assertEqual((read(edited), read(edited + ".upstream"), read(plain)), ("mine", "new", "new"))
        self.assertFalse(os.path.exists(gone))


if __name__ == "__main__":
    unittest.main()
