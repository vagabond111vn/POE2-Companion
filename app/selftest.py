"""Self-test: python main.py --selftest  (offline logic tests, prices, parser/scorer, filter, Client.txt watcher).
Runs on a temporary user/ folder (see main.py) and on a copy of the game's filter folder."""
import glob, hashlib, json, logging, os, shutil, sys, tempfile, time, unittest

SAMPLES = {
"rare_wand": """Item Class: Wands
Rarity: Rare
Doom Song
Attuned Wand
--------
Requires: Level 78, 135 Int
--------
Item Level: 81
--------
Grants Skill: Level 19 Mana Drain
--------
+4 to Level of all Spell Skills
112% increased Spell Damage
+3 to Level of all Lightning Spell Skills
24% increased Cast Speed
Gain 12 Mana per enemy killed
+38 to Intelligence""",
"rare_boots": """Item Class: Boots
Rarity: Rare
Gale Stride
Stormweave Boots
--------
Quality: +20% (augmented)
Evasion Rating: 312 (augmented)
Energy Shield: 98 (augmented)
--------
Requirements:
Level: 65
Dex: 59
Int: 59
--------
Sockets: S S
--------
Item Level: 82
--------
+18% to Lightning Resistance (rune)
--------
30% increased Movement Speed
+89 to maximum Life
+41% to Fire Resistance
+37% to Cold Resistance
+24% to Chaos Resistance
+35 to maximum Energy Shield""",
"rare_bow": """Item Class: Bows
Rarity: Rare
Kraken Fletch
Dualstring Bow
--------
Quality: +20% (augmented)
Physical Damage: 112-210 (augmented)
Lightning Damage: 8-142 (augmented)
Critical Hit Chance: 5.00%
Attacks per Second: 1.21 (augmented)
--------
Requires: Level 76, 168 Dex
--------
Item Level: 80
--------
Bow Attacks fire an additional Arrow (implicit)
--------
151% increased Physical Damage
Adds 21 to 38 Physical Damage
Adds 8 to 142 Lightning Damage
11% increased Attack Speed
+3 to Level of all Projectile Skills
+28% to Critical Damage Bonus""",
"magic_body": """Item Class: Body Armours
Rarity: Magic
Vile Robe of the Whelpling
--------
Energy Shield: 210
--------
Requires: Level 80, 196 Int
--------
Item Level: 84
--------
+68 to maximum Energy Shield""",
"trash_ring": """Item Class: Rings
Rarity: Rare
Grim Loop
Iron Ring
--------
Requires: Level 12
--------
Item Level: 23
--------
Adds 1 to 4 Physical Damage to Attacks (implicit)
--------
+8 to Strength
+12 to Accuracy Rating
+6% to Fire Resistance""",
"unique": """Item Class: Sceptres
Rarity: Unique
Palm of the Dreamer
Shrine Sceptre
--------
Requires: Level 70, 61 Str, 61 Int
--------
Item Level: 82
--------
Grants Skill: Level 20 Purity of Fire
--------
+100 to Spirit
--------
Allies in your Presence deal 50% increased Damage
--------
A dream of better days.""",
"currency": """Item Class: Stackable Currency
Rarity: Currency
Divine Orb
--------
Stack Size: 7/20
--------
Randomises the numeric values of the random modifiers on an item
--------
Right click this item then left click a magic, rare or unique item to apply it.""",
"omen": """Item Class: Omen
Rarity: Currency
Omen of Putrefaction
--------
Stack Size: 1/10
--------
While this item is active in your inventory your next Vaal Orb will corrupt the item""",
"waystone": """Item Class: Waystones
Rarity: Rare
Grim Hollow
Waystone (Tier 15)
--------
Waystone Tier: 15
Item Quantity: +62% (augmented)
Item Rarity: +38% (augmented)
Monster Pack Size: +21% (augmented)
Revives Available: 0
--------
Item Level: 79
--------
Players have 12% reduced Maximum Resistances
Monsters have 30% increased Area of Effect
Monsters deal 40% of Damage as Extra Cold
Monsters have 25% chance to Poison on Hit""",
}


def run():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from main import App
    import filtergen
    import common
    import test_logic
    print("== 0. LOGIC (offline)")
    ok = unittest.TextTestRunner(stream=sys.stdout).run(unittest.defaultTestLoader.loadTestsFromModule(test_logic)).wasSuccessful()
    app = App(headless=True)
    print("== 1. PRICE SYNC")
    t = time.time()
    r = app.prices.refresh()
    s = app.prices.summary()
    print(json.dumps(s, ensure_ascii=False, indent=1))
    if not r or s["n_items"] < 50:
        print("FAIL: price sync"); ok = False
    for n in ("Divine Orb", "Chaos Orb", "Exalted Orb", "Omen of Putrefaction"):
        p = app.prices.lookup_item(n)
        print("  %-24s %s" % (n, app.prices.fmt(p["ex"]) + " [" + p["src"] + "]" if p else "MISSING"))
    print("  top uniques:", [(u["name"], app.prices.fmt(u["ex"])) for u in sorted(app.prices.data["uniques"].values(), key=lambda u: -u["ex"])[:3]])

    print("\n== 2. ITEM PARSER + BUILD SCORER")
    for prof in ("lightning_cold_caster", "bow_deadeye"):
        app.store.config["active_profile"] = prof
        print("-- profile:", app.store.profile()["name"])
        for k, txt in SAMPLES.items():
            res = app.evaluate_text(txt, show=False)
            if not res:
                print("  %-12s PARSE FAIL" % k); ok = False; continue
            print("  %-12s → %-34s score=%s | %s" % (k, res["verdict"], res.get("score"), " / ".join(res["lines"][:2])))
    app.store.config["active_profile"] = "lightning_cold_caster"

    print("\n== 3. LOOT FILTER")
    real = common.default_filter_dir()
    fdir = os.path.join(common.USER_DIR, "filters")
    os.makedirs(fdir)
    app.store.config["filter_dir"] = fdir
    for p in glob.glob(os.path.join(real, "*.filter")) + glob.glob(os.path.join(real, "poe2_production_Config.ini")):
        shutil.copy2(p, fdir)
    if os.path.isdir(os.path.join(real, "OnlineFilters")):
        shutil.copytree(os.path.join(real, "OnlineFilters"), os.path.join(fdir, "OnlineFilters"))
    before = {}
    for n in os.listdir(fdir):
        p = os.path.join(fdir, n)
        if n.endswith(".filter") and n != filtergen.OUT_NAME:
            before[n] = hashlib.md5(open(p, "rb").read()).hexdigest()
    online = os.path.join(fdir, "OnlineFilters")
    if os.path.isdir(online):
        for n in os.listdir(online):
            before["OnlineFilters/" + n] = hashlib.md5(open(os.path.join(online, n), "rb").read()).hexdigest()
    st = app.generate_filter()
    print(json.dumps({k: v for k, v in st.items()}, ensure_ascii=False, default=str, indent=1))
    if not st.get("ok"):
        print("FAIL: filter"); ok = False
    changed = []
    for n, h in before.items():
        p = os.path.join(fdir, n.replace("/", os.sep))
        if hashlib.md5(open(p, "rb").read()).hexdigest() != h:
            changed.append(n)
    print("  existing filters checked: %d, modified: %s" % (len(before), changed or "none"))
    if changed:
        ok = False

    print("\n== 4. CLIENT.TXT WATCHER")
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
