"""Offline tests for the parts where a mistake costs money, data or safety. Run: python app/test_logic.py"""
import http.client, os, pathlib, shutil, subprocess, sys, tempfile, time, types, unittest

if "POE2C_USER_DIR" not in os.environ:      # must be set before importing common: never touch the real user/ folder
    os.environ["POE2C_USER_DIR"] = tempfile.mkdtemp(prefix="poe2c_test_")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import datasync, filtergen, main, overlay, prices, zones  # noqa: E402,F401  (a module that cannot be imported must fail here)
import common, evaluator, flipping, itemparser, runeshape, selftest, updater, web  # noqa: E402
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

    def test_old_cache_files_are_dropped(self):
        paths = [os.path.join(flipping.CX_DIR, n) for n in ("L_1.json", "L_2.json")]
        for p, age_h in zip(paths, (100, 10)):
            open(p, "w").close()
            os.utime(p, (time.time() - age_h * 3600,) * 2)
        self.f._prune_cache()
        self.assertEqual([os.path.exists(p) for p in paths], [False, True])


class Items(unittest.TestCase):
    def test_weapon_dps(self):
        d = itemparser.parse_item(selftest.SAMPLES["rare_bow"])["dps"]
        self.assertAlmostEqual(d["pdps"], (112 + 210) / 2 * 1.21, delta=0.1)
        self.assertAlmostEqual(d["edps"], (8 + 142) / 2 * 1.21, delta=0.1)

    def test_verdicts(self):
        store = types.SimpleNamespace(config=common.DEFAULT_CONFIG, state={},
                                      profile=lambda: common.DEFAULT_CONFIG["profiles"]["lightning_cold_caster"])
        got = {k: evaluator.evaluate(selftest.SAMPLES[k], store, Prices())["verdict_kind"]
               for k in ("rare_wand", "trash_ring", "waystone")}
        self.assertEqual(got, {"rare_wand": "wear", "trash_ring": "trash", "waystone": "danger"})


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


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class Processes(unittest.TestCase):
    def setUp(self):
        self.saved = runeshape.EXE
        runeshape.EXE = "poe2c_test_ping.exe"      # not the real name: a running Companion closes those

    def tearDown(self):
        runeshape.EXE = self.saved

    def test_finds_a_running_exe(self):
        exe = shutil.copy(os.path.join(os.environ["SystemRoot"], "System32", "ping.exe"), os.path.join(common.USER_DIR, runeshape.EXE))
        p = subprocess.Popen([exe, "-n", "30", "127.0.0.1"], stdout=subprocess.DEVNULL, creationflags=runeshape.NOWIN)
        try:
            found = dict(runeshape._procs())
            self.assertEqual(os.path.normcase(os.path.realpath(found[p.pid])), os.path.normcase(os.path.realpath(exe)))
        finally:
            p.kill()
            p.wait()


if __name__ == "__main__":
    unittest.main()
