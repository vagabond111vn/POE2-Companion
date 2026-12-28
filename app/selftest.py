"""Self-test: python main.py --selftest  (offline logic tests, prices, Client.txt watcher).
Runs on a temporary user/ folder (see main.py)."""
import json, logging, os, shutil, sys, tempfile, time, unittest

def run():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from main import App
    import common
    import test_logic
    print("== 0. LOGIC (offline)")
    ok = unittest.TextTestRunner(stream=sys.stdout).run(unittest.defaultTestLoader.loadTestsFromModule(test_logic)).wasSuccessful()
    app = App(headless=True)
    print("== 1. PRICE SYNC")
    r = app.prices.refresh()
    s = app.prices.summary()
    print(json.dumps(s, ensure_ascii=False, indent=1))
    if not r or s["n_items"] < 50:
        print("FAIL: price sync"); ok = False
    for n in ("Divine Orb", "Chaos Orb", "Exalted Orb", "Omen of Putrefaction"):
        p = app.prices.lookup_item(n)
        print("  %-24s %s" % (n, app.prices.fmt(p["ex"]) + " [" + p["src"] + "]" if p else "MISSING"))
    print("  top uniques:", [(u["name"], app.prices.fmt(u["ex"])) for u in sorted(app.prices.data["uniques"].values(), key=lambda u: -u["ex"])[:3]])

    print("\n== 2. CLIENT.TXT WATCHER")
    from zones import ClientWatcher
    tmpd = tempfile.mkdtemp(dir=common.USER_DIR)
    log_path = os.path.join(tmpd, "Client.txt")
    open(log_path, "w", encoding="utf-8").write("2026/12/12 00:00:00 1 a [INFO Client 1] boot\n")
    events = []
    w = ClientWatcher(lambda: log_path, lambda *a, **k: (events.append(a[:3]), app.on_zone(*a, **k)))
    w.start()
    time.sleep(1.0)
    lines = [
        '2026/12/12 02:10:00 1 2caa22f9 [DEBUG Client 1] Generating level 4 area "G1_2" with seed 123',
        "2026/12/12 02:10:00 1 7fbd1225 [INFO Client 1] [SCENE] Set Source [Clearfell]",
        "2026/12/12 02:20:00 1 abc [INFO Client 1] : You have entered Freythorn.",
        '2026/12/12 02:30:00 1 2caa22f9 [DEBUG Client 1] Generating level 65 area "HideoutCanal" with seed 1',
        "2026/12/12 02:30:00 1 7fbd1225 [INFO Client 1] [SCENE] Set Source [Canal Hideout]",
        '2026/12/12 02:31:00 1 2caa22f9 [DEBUG Client 1] Generating level 79 area "MapCrypt" with seed 777',
        "2026/12/12 02:31:00 1 7fbd1225 [INFO Client 1] [SCENE] Set Source [Crypt]",
        '2026/12/12 02:35:00 1 2caa22f9 [DEBUG Client 1] Generating level 65 area "HideoutCanal" with seed 1',
        "2026/12/12 02:35:00 1 7fbd1225 [INFO Client 1] [SCENE] Set Source [Canal Hideout]",
    ]
    with open(log_path, "a", encoding="utf-8") as f:
        for l in lines:
            f.write(l + "\n"); f.flush(); time.sleep(0.15)
    time.sleep(1.5)
    w.stop_evt.set()
    for e in events:
        z = app.guide.lookup(e[0])
        print("  zone=%-16s id=%-13s lvl=%-3s guide=%s" % (e[0], e[1], e[2],
              ("%s, %d reward(s): %s" % (z[0]["act"], len(z[1]["rewards"]), "; ".join(r["text"][:40] for r in z[1]["rewards"]))) if z else "-"))
    print("  map session:", {k: v for k, v in app.map_session.items() if k in ("count", "count_done")})
    if [e[0] for e in events] != ["Clearfell", "Freythorn", "Canal Hideout", "Crypt", "Canal Hideout"]:
        print("FAIL: watcher events", events); ok = False
    from zones import detect_client_txt
    print("  auto-detected Client.txt:", detect_client_txt())
    logging.shutdown()
    shutil.rmtree(common.USER_DIR, ignore_errors=True)
    print("\nRESULT:", "ALL OK" if ok else "SOME FAILURES")
    return 0 if ok else 1
