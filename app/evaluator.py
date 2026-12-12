"""Build-aware item evaluation -> Vietnamese verdict.

v1.2 (2026-12-12): level-aware scoring for campaign/leveling items.
 - reference rolls ("good roll") scale with the stage level (item level / current zone level)
 - the score denominator only counts stats that can actually roll on that slot
 - weapons are scored mainly by level-appropriate DPS/pDPS (+ crit, +levels, leech...)
 - two-hand builds need a real two-hander
"""
import re
from itemparser import parse_item, extract_stats, CURRENCY_CLASSES
from presets import STATS, MARKET_WEIGHTS
from prices import _n

EQUIP_CLASSES = {"Body Armours", "Helmets", "Gloves", "Boots", "Shields", "Bucklers", "Foci", "Quivers", "Rings",
                 "Amulets", "Belts", "Bows", "Crossbows", "Wands", "Staves", "Sceptres", "Quarterstaves", "Spears",
                 "One Hand Maces", "Two Hand Maces", "Talismans", "One Hand Swords", "Two Hand Swords",
                 "One Hand Axes", "Two Hand Axes", "Daggers", "Claws", "Flails", "Jewels", "Charms",
                 "Life Flasks", "Mana Flasks", "Traps"}
WEAPON_CLASSES = {"Bows", "Crossbows", "Wands", "Staves", "Sceptres", "Quarterstaves", "Spears", "One Hand Maces",
                  "Two Hand Maces", "Talismans", "One Hand Swords", "Two Hand Swords", "One Hand Axes",
                  "Two Hand Axes", "Daggers", "Claws", "Flails", "Quivers", "Foci", "Shields", "Bucklers", "Traps"}
TWO_HAND_CLASSES = {"Two Hand Maces", "Two Hand Swords", "Two Hand Axes", "Quarterstaves", "Staves", "Spears",
                    "Talismans", "Bows", "Crossbows"}
ONE_HAND_MELEE = {"One Hand Maces", "One Hand Swords", "One Hand Axes", "Flails", "Daggers", "Claws", "Sceptres"}
CASTER_WEAPONS = {"Wands", "Staves", "Sceptres"}
OFFHAND = {"Shields", "Bucklers", "Foci", "Quivers"}

# stats that can never help an attack build when they are the *only* damage mods (used for "off-build" hint)
SPELL_ONLY = {"spell_dmg", "cast_speed", "skill_spell", "skill_minion", "minion_dmg", "minion_life", "minion_speed"}

RES = ["fire_res", "cold_res", "lightning_res", "chaos_res"]
ATTR = ["str", "dex", "int"]
ARMOUR_DEF = ["armour_flat", "armour_pct", "evasion_flat", "evasion_pct", "es_flat", "es_pct"]
GLOBAL_OFF = ["life", "life_pct", "mana", "accuracy", "attack_speed", "crit_chance", "crit_dmg", "phys_pct",
              "flat_phys", "flat_ele", "lightning_dmg", "cold_dmg", "fire_dmg", "ele_dmg", "attack_dmg", "melee_dmg",
              "skill_melee", "skill_all", "skill_phys", "skill_lightning", "life_leech", "mana_leech", "life_on_kill",
              "mana_on_kill", "stun_threshold", "ailment_threshold", "life_regen", "spirit", "rarity", "spell_dmg",
              "cast_speed", "skill_spell", "skill_minion"]

SLOT_STATS = {
    "Boots": set(["move_speed"] + ARMOUR_DEF + RES + ATTR + ["life", "mana", "life_regen", "stun_threshold", "rarity"]),
    "Gloves": set(ARMOUR_DEF + RES + ATTR + GLOBAL_OFF),
    "Helmets": set(ARMOUR_DEF + RES + ATTR + GLOBAL_OFF),
    "Body Armours": set(ARMOUR_DEF + RES + ATTR + GLOBAL_OFF + ["spirit"]),
    "Rings": set(RES + ATTR + GLOBAL_OFF),
    "Amulets": set(RES + ATTR + GLOBAL_OFF + ARMOUR_DEF),
    "Belts": set(RES + ATTR + ["life", "life_pct", "mana", "stun_threshold", "charm_slots", "life_regen", "armour_flat",
                               "armour_pct", "str", "rarity", "mana_regen"]),
    "Jewels": set(GLOBAL_OFF + RES + ATTR),
    "Charms": set(GLOBAL_OFF + RES + ATTR),
}
for c in OFFHAND:
    SLOT_STATS[c] = set(ARMOUR_DEF + RES + ATTR + ["life", "block", "stun_threshold", "spirit", "life_regen"])
for c in WEAPON_CLASSES - OFFHAND:
    # local weapon mods are folded into weapon DPS; the rest are global mods that can roll on weapons
    SLOT_STATS[c] = set(["weapon_dps", "crit_dmg", "skill_melee", "skill_all", "skill_phys", "skill_lightning",
                         "life_leech", "mana_leech", "life_on_kill", "mana_on_kill", "lightning_dmg", "ele_dmg",
                         "attack_dmg", "melee_dmg", "phys_pct", "attack_speed", "accuracy", "str", "dex", "int",
                         "spell_dmg", "cast_speed", "skill_spell", "life", "mana"])


# ------------------------------------------------------------------ level scaling
def _interp(points, x):
    if x <= points[0][0]:
        return points[0][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return points[-1][1]


# fraction of an endgame "good roll" that is a good roll at this stage level
AFFIX_CURVE = [(1, 0.22), (10, 0.30), (20, 0.40), (30, 0.50), (40, 0.60), (50, 0.70), (60, 0.80), (70, 0.92), (78, 1.0)]
# good (solid rare) DPS for a two-handed weapon at this item level; one-handers ~62%
DPS_2H_CURVE = [(1, 12), (5, 18), (10, 30), (15, 40), (20, 52), (25, 64), (30, 78), (40, 110), (50, 145),
                (60, 190), (68, 240), (75, 300), (80, 340), (84, 380)]


def stage_level(item, store):
    """Level the item is judged against: its own item level, but never below the character's current
    zone level (a lvl 5 item found in a lvl 20 zone is judged as a lvl 20 item)."""
    ilvl = int(item.get("ilvl") or 0)
    prog = 0
    try:
        prog = int((store.state or {}).get("progress_level") or 0)
    except Exception:
        prog = 0
    lvl = max(ilvl, prog)
    if lvl <= 0:
        lvl = 80  # unknown -> endgame standards
    return max(1, min(lvl, 84))


def affix_factor(stage):
    return _interp(AFFIX_CURVE, stage)


def expected_weapon_dps(stage, cls):
    d = _interp(DPS_2H_CURVE, stage)
    if cls in TWO_HAND_CLASSES:
        return d
    if cls in ("Wands",):
        return d * 0.55
    return d * 0.62


def scaled_refs(stage):
    f = affix_factor(stage)
    refs = {}
    for k, (_, ref) in STATS.items():
        if k.startswith("skill_") or k in ("charm_slots", "block", "weapon_dps"):
            refs[k] = ref  # +1 level / charm slot / block are not level-scaled
        elif k == "move_speed":
            refs[k] = max(10.0, ref * (0.45 + 0.55 * f))
        else:
            refs[k] = max(ref * f, 0.01)
    return refs


def score_stats(stats, weights, top_n=4, refs=None, slot=None):
    contrib = []
    for k, v in stats.items():
        w = float(weights.get(k, 0) or 0)
        if w <= 0 or k not in STATS:
            continue
        ref = (refs or {}).get(k) or STATS[k][1]
        c = w * min(float(v) / ref, 1.5)
        contrib.append((c, k, v))
    contrib.sort(reverse=True)
    pool = [float(w) for k, w in weights.items() if w and (slot is None or k in slot)]
    if len(pool) < 2:  # slot unknown / tiny pool -> fall back to global top weights
        pool = [float(x) for x in weights.values() if x]
    best = sorted(pool, reverse=True)[:top_n]
    # a slot where the build only cares about 1-2 stats should not be punished: pad with the smallest
    denom = sum(best) or 1
    raw = sum(c for c, _, _ in contrib)
    return min(100.0, 100.0 * raw / denom), contrib


def _fmt_stat(k, v):
    label = STATS.get(k, (k, 1))[0]
    v = round(v, 1) if isinstance(v, float) else v
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return "%s %s" % (v, label)


def _weapon_usable(cls, prof):
    wc = prof.get("weapon_classes") or []
    if cls not in WEAPON_CLASSES or not wc or cls in OFFHAND:
        if cls in OFFHAND and wc:
            return cls in wc
        return True
    if cls not in wc:
        return False
    if prof.get("two_hand") and cls in ONE_HAND_MELEE:
        return False
    return True


def _score_weapon(item, stats, prof, stage, refs):
    cls = item["item_class"]
    d = item.get("dps") or {}
    total = float(d.get("total") or 0)
    weights = prof["weights"]
    exp = expected_weapon_dps(stage, cls)
    pdps_share = prof.get("pdps_share")
    if pdps_share:
        eff = float(d.get("pdps") or 0) + float(d.get("edps") or 0) + 0.5 * float(d.get("cdps") or 0)
    else:
        eff = total
    ratio = eff / exp if exp else 0
    dps_score = 100.0 * min(ratio / 1.15, 1.2)  # at ~1.15x the "solid" level DPS -> 100
    # extra global mods on the weapon (crit dmg, +melee levels, leech, attributes...)
    extra = {k: v for k, v in stats.items() if k != "weapon_dps"}
    bonus = 0.0
    contrib = []
    for k, v in extra.items():
        w = float(weights.get(k, 0) or 0)
        if w <= 0 or k not in STATS:
            continue
        ref = refs.get(k) or STATS[k][1]
        c = w * min(float(v) / ref, 1.5)
        bonus += c * 3.0
        contrib.append((c, k, v))
    if d.get("crit") and float(weights.get("crit_chance", 0) or 0) > 0:
        base_crit = 5.0 if cls not in ("Daggers", "Claws") else 8.0
        if d["crit"] > base_crit + 0.5:
            bonus += min((d["crit"] - base_crit) * 1.2, 8.0)
    contrib.append((ratio * 3.0, "weapon_dps", round(total, 1)))
    contrib.sort(reverse=True)
    return min(100.0, dps_score + min(bonus, 25.0)), contrib, ratio, exp


def evaluate(text, store, prices):
    item = parse_item(text)
    if not item:
        return None
    cfg = store.config
    prof = store.profile()
    th = cfg.get("thresholds", {})
    sell_ex = float(th.get("sell_ex", 3))
    res = {"title": item["name"], "subtitle": "", "verdict": "", "verdict_kind": "info", "tags": [], "lines": [],
           "price": None, "score": None, "item": {k: item[k] for k in ("item_class", "rarity", "name", "base", "ilvl",
           "quality", "corrupted", "unidentified", "dps", "waystone_tier", "stack", "props")}, "profile": prof["name"]}
    cls, rar = item["item_class"], item["rarity"]
    res["subtitle"] = " · ".join(x for x in [rar, item["base"] if item["base"] != item["name"] else "", cls,
                                              ("iLvl %d" % item["ilvl"]) if item["ilvl"] else ""] if x)

    # ---------------- Currency-like / stackables / gems
    if rar in ("Currency",) or cls in CURRENCY_CLASSES or cls.endswith("Currency"):
        p = prices.lookup_item(item["name"]) or prices.lookup_item(item["base"])
        stack = item["stack"] or 1
        if p:
            each = p["ex"]
            total = each * stack
            res["price"] = {"each_ex": each, "total_ex": total, "fmt": prices.fmt(each), "total_fmt": prices.fmt(total),
                            "src": p["src"], "qty": p["qty"]}
            if total >= sell_ex:
                res["verdict"], res["verdict_kind"] = "Bán / Giữ (~%s)" % prices.fmt(total), "sell"
            else:
                res["verdict"], res["verdict_kind"] = "Giá thấp (~%s)" % prices.fmt(total), "trash"
            units = p.get("units", p.get("qty", 0)) or 0
            res["lines"].append("Giá 1 cái: %s · nguồn %s%s" % (prices.fmt(each), p["src"],
                                " · ⚠ ít giao dịch, giá có thể ảo" if units < 3 else ""))
            if stack > 1:
                res["lines"].append("Cả stack %d: ~%s" % (stack, prices.fmt(total)))
        else:
            res["verdict"], res["verdict_kind"] = "Chưa có giá", "info"
            res["lines"].append("Không thấy '%s' trong dữ liệu giá league %s." % (item["name"], prices.data.get("league")))
        return res

    # ---------------- Waystones / tablets
    if cls == "Waystones" or item["waystone_tier"]:
        return _eval_waystone(item, res, cfg)

    stage = stage_level(item, store)
    refs = scaled_refs(stage)
    leveling = stage < 68
    if leveling:
        res["tags"].append("Chuẩn level ~%d" % stage)

    # ---------------- Unique (bulk snapshot + live trade2 check, see prices.py)
    if rar == "Unique":
        return _eval_unique(item, res, prof, stage, refs, cfg, prices)

    # ---------------- Rare / Magic / Normal equipment
    if cls not in EQUIP_CLASSES:
        res["verdict"] = "Không phải trang bị"
        res["lines"].append("Loại '%s' chưa hỗ trợ chấm điểm." % cls)
        p = prices.lookup_item(item["name"]) or prices.lookup_item(item["base"])
        if p:
            res["price"] = {"each_ex": p["ex"], "fmt": prices.fmt(p["ex"]), "src": p["src"], "qty": p["qty"]}
            res["verdict"], res["verdict_kind"] = "~%s" % prices.fmt(p["ex"]), ("sell" if p["ex"] >= sell_ex else "info")
        return res
    if item["unidentified"]:
        res["verdict"], res["verdict_kind"] = "Identify trước đã", "info"
        if item["ilvl"] >= 75:
            res["tags"].append("iLvl %d — base cao" % item["ilvl"])
        return res

    stats, matched, unmatched = extract_stats(item)
    slot = SLOT_STATS.get(cls)
    is_weapon = cls in WEAPON_CLASSES and cls not in OFFHAND and bool(item.get("dps"))
    ratio = exp = None
    if is_weapon:
        score, contrib, ratio, exp = _score_weapon(item, stats, prof, stage, refs)
    else:
        score, contrib = score_stats(stats, prof["weights"], refs=refs, slot=slot)
    mscore, _ = score_stats(stats, MARKET_WEIGHTS, top_n=4)
    res["score"] = round(score)
    usable = _weapon_usable(cls, prof)
    n_mods = len(item["mods"])

    # compare with saved equipped item of same class
    eq = store.state.get("equipped", {}).get(cls)
    delta = None
    if eq:
        delta = score - float(eq.get("score", 0))
        res["lines"].append("So với đồ đang mặc (%s, %d điểm): %+d điểm" % (eq.get("name", "?"), eq.get("score", 0), round(delta)))

    # minimum checks (level-scaled while leveling)
    warns = []
    f = affix_factor(stage) if leveling else 1.0
    for k, mn in (prof.get("minimums") or {}).items():
        if k in stats and stats[k] < float(mn) * f:
            warns.append("%s thấp (%s < %s)" % (STATS.get(k, (k,))[0], round(stats[k], 1), round(float(mn) * f, 1)))
    if cls == "Boots" and prof["weights"].get("move_speed") and "move_speed" not in stats:
        warns.append("Boots không có Movement Speed")

    # craft potential
    craft = False
    if rar in ("Normal", "Magic") and item["ilvl"] >= 75:
        craft = True
    if rar == "Rare" and item["prefixes"] is not None and (item["prefixes"] < 3 or item["suffixes"] < 3) and mscore >= 35:
        craft = True
    if rar == "Rare" and item["prefixes"] is None and n_mods <= 4 and len([c for c in contrib if c[0] >= 1.2]) >= 2:
        craft = True
    if rar == "Magic" and len([c for c in contrib if c[0] >= 1.5]) >= 1 and item["ilvl"] >= 65:
        craft = True
    open_affix = (item["prefixes"] is not None and (item["prefixes"] < 3 or item["suffixes"] < 3)) or \
                 (item["prefixes"] is None and n_mods < 6)
    if leveling and rar in ("Rare", "Magic") and open_affix and score >= 25 and usable and not (is_weapon and ratio is not None and ratio < 0.55):
        craft = True  # campaign: a decent base with free affixes is worth keeping/crafting

    wear_line = float(prof.get("wear_score", 45))
    consider_line = float(prof.get("consider_score", 28))
    if leveling:
        wear_line = min(wear_line, 42.0)
    if is_weapon and ratio is not None:
        res["lines"].append("DPS so với chuẩn level %d (%s): %.0f%% của mức ~%.0f DPS%s" % (
            stage, "2 tay" if cls in TWO_HAND_CLASSES else "1 tay", ratio * 100, exp,
            " (tính Phys + nguyên tố)" if prof.get("pdps_share") else ""))
    useful = [c for c in contrib if c[0] > 0 and c[1] != "weapon_dps"]
    spell_only = bool(stats) and set(k for k in stats if k in SPELL_ONLY) and not [
        c for c in useful if c[1] not in SPELL_ONLY]

    wear_ok = usable and ((delta > 5) if delta is not None else score >= wear_line)
    if wear_ok:
        res["verdict"], res["verdict_kind"] = "DÙNG / GIỮ — Mặc / Nâng cấp", "wear"
    elif mscore >= 60 and rar == "Rare" and not leveling:
        res["verdict"], res["verdict_kind"] = "Bán (rare ngon — check trade2)", "sell"
    elif usable and score >= consider_line:
        res["verdict"], res["verdict_kind"] = ("CÂN NHẮC / CRAFT" if craft and not item["corrupted"]
                                              else "CÂN NHẮC — dùng tạm / so với đồ đang mặc"), "craft"
    elif craft and not item["corrupted"] and usable and score >= consider_line * 0.8:
        res["verdict"], res["verdict_kind"] = "CÂN NHẮC / CRAFT", "craft"
    else:
        res["verdict"], res["verdict_kind"] = "Phi shop", "trash"

    if res["verdict_kind"] != "sell" and mscore >= 60 and rar == "Rare":
        res["tags"].append("Giá trị thị trường cao (%d)" % mscore)
    if craft and res["verdict_kind"] != "craft" and not item["corrupted"]:
        res["tags"].append("Tiềm năng Craft")
    if not usable:
        if prof.get("two_hand") and cls in ONE_HAND_MELEE and cls in (prof.get("weapon_classes") or []):
            res["tags"].append("Vũ khí 1 tay — build đang dùng vũ khí 2 tay")
        else:
            res["tags"].append("Loại vũ khí không thuộc build")
        if res["verdict_kind"] == "trash":
            res["lines"].append("Không dùng cho build %s." % prof["name"])
    elif spell_only:
        res["tags"].append("Mod thiên về spell/minion — lệch build")
    if item["prefixes"] is not None:
        res["tags"].append("Prefix %d/3 · Suffix %d/3" % (item["prefixes"], item["suffixes"]))
    res["tags"].append("Build %d/100 · Market %d/100" % (score, mscore))
    for w in warns:
        res["lines"].append("⚠ " + w)
    _add_highlights(res, item, contrib)
    if unmatched and len(unmatched) <= 4:
        res["lines"].append("Mod khác: " + "; ".join(unmatched[:4]))
    res["_score_raw"] = score
    res["_stage"] = stage
    return res


def _add_highlights(res, item, contrib):
    d = item.get("dps")
    if d:
        res["lines"].insert(0, "DPS: %.0f (Phys %.0f · Ele %.0f%s) · APS %.2f%s" % (
            d["total"], d["pdps"], d["edps"], (" · Chaos %.0f" % d["cdps"]) if d.get("cdps") else "", d["aps"],
            (" · Crit %.2f%%" % d["crit"]) if d.get("crit") else ""))
    p = item["props"]
    defs = [("Armour", "Armour"), ("Evasion Rating", "Evasion"), ("Energy Shield", "ES"), ("Spirit", "Spirit"),
            ("Block chance", "Block")]
    dl = ["%s %s" % (lab, re.sub(r"[^\d.%]", "", p[k])) for k, lab in defs if k in p]
    if dl:
        res["lines"].insert(0, "Defence: " + " · ".join(dl))
    good = [c for c in contrib if c[0] > 0][:5]
    if good:
        res["lines"].append("Hợp build: " + ", ".join(_fmt_stat(k, v) for _, k, v in good))


def _eval_waystone(item, res, cfg):
    tier = item["waystone_tier"]
    avoid = [a.lower() for a in cfg.get("waystone_avoid", [])]
    bad = []
    for m in item["mods"] + item["implicits"]:
        norm = re.sub(r"[+-]?\d+(?:\.\d+)?", "#", m).lower()
        for a in avoid:
            if a and (a in norm or a in m.lower()):
                bad.append(m); break
    p = item["props"]
    info = []
    for k in ("Item Quantity", "Item Rarity", "Monster Pack Size", "Magic Monsters", "Rare Monsters", "Waystone Drop Chance", "Revives Available"):
        if k in p:
            info.append("%s %s" % (k, p[k]))
    res["lines"].append("Tier %s · %d mod%s" % (tier or "?", len(item["mods"]), " · Corrupted" if item["corrupted"] else ""))
    if info:
        res["lines"].append(" · ".join(info))
    if bad:
        res["verdict"], res["verdict_kind"] = "Cẩn thận: mod nguy hiểm", "danger"
        for b in bad:
            res["lines"].append("⚠ " + b)
    else:
        res["verdict"], res["verdict_kind"] = "Chạy được", "wear"
    if tier and tier >= 15:
        res["tags"].append("Waystone tier cao")
    return res


def _eval_unique(item, res, prof, stage, refs, cfg, prices):
    cls = item["item_class"]
    th = cfg.get("thresholds", {})
    sell_ex = float(th.get("sell_ex", 3))
    high_ex = float(th.get("high_ex", 25))
    div = prices.data.get("divine_ex") or 0
    lines = res["lines"]
    if item["unidentified"]:
        # name unknown until identified -> list uniques of this base
        cands = prices.uniques_by_base(item["base"])
        if cands:
            lines.append("Chưa identify — các unique cùng base:")
            for u in cands[:5]:
                lines.append("• %s: ~%s%s" % (u["name"], prices.fmt2(u["ex"]), "" if u["conf"] == "ok" else " (tham khảo)"))
            hi = cands[0]["ex"]
            res["verdict"], res["verdict_kind"] = (("Identify ngay! (tối đa ~%s)" % prices.fmt2(hi), "sell") if hi >= sell_ex
                                                   else ("Unique rẻ", "trash"))
        else:
            res["verdict"] = "Unique chưa identify"
        return res

    name, base, corr = item["name"], item["base"], bool(item["corrupted"])
    u = prices.lookup_unique(name, base, corr)
    stats, matched, _ = extract_stats(item)
    if cls in WEAPON_CLASSES and cls not in OFFHAND and item.get("dps"):
        score, contrib, _, _ = _score_weapon(item, stats, prof, stage, refs)
    else:
        score, contrib = score_stats(stats, prof["weights"], refs=refs, slot=SLOT_STATS.get(cls))
    res["score"] = round(score)
    wear = score >= prof.get("wear_score", 45)

    live_on = cfg.get("live_trade", True)
    live = prices.live_cached(name, base, corr) if live_on else None
    est, src, qty, conf = None, "", 0, ""
    price = {}
    # ---- bulk snapshot line
    if u:
        est, src, qty, conf = u["ex"], u["src"], u.get("qty") or 0, u.get("conf", "ok")
        price = {"bulk_ex": u["ex"], "bulk_src": u["src"], "bulk_qty": qty, "conf": conf}
        vtag = " [Corrupted]" if u.get("corrupted") else ""
        if conf == "ok":
            lines.append("Giá bulk%s: %s · %s · %d listing" % (vtag, prices.fmt2(u["ex"]), u["src"], qty))
        elif conf == "ref":
            cur = u.get("cur")
            lines.append("Giá tham khảo từ league cũ (%s): ~%s — league mới chưa đủ dữ liệu bulk%s" % (
                u.get("ref_league"), prices.fmt2(u["ex"]),
                (" (poe.ninja league này: %s, chỉ %d listing)" % (prices.fmt2(cur["ex"]), cur["qty"])) if cur else ""))
        else:
            lines.append("Giá bulk: %s · %s · ⚠ chỉ %d listing, có thể ảo" % (prices.fmt2(u["ex"]), u["src"], qty))
        if u.get("variant_fallback"):
            lines.append("⚠ Không có giá bản %s — đang dùng bản %s." % (
                "Corrupted" if corr else "Uncorrupted", "Uncorrupted" if corr else "Corrupted"))
        elif u.get("other_variant_ex") and corr:
            lines.append("Bản Uncorrupted: ~%s" % prices.fmt2(u["other_variant_ex"]))
        elif u.get("other_variant_ex"):
            lines.append("Bản Corrupted: ~%s" % prices.fmt2(u["other_variant_ex"]))
    else:
        lines.append("⚠ Chưa có giá bulk cho '%s' (%s) — league %s còn mới." % (name, base, prices.data.get("league")))

    # ---- live trade2 (Exiled-Exchange-2 style: cheapest listings, lowball/price-fixer removed)
    if live and not live.get("error"):
        if live.get("n"):
            est, src, conf = live["est"], "live trade", "live"
            qty = live.get("total") or live["n"]
            price.update({"live_low_ex": live["low"], "live_est_ex": live["est"], "live_med_ex": live["med"],
                          "listings": live.get("total"), "trade_url": live.get("url")})
            lines.insert(0, "Live trade: rẻ nhất %s · giá ~%s (trung vị %d listing rẻ nhất) · %s đang bán%s" % (
                prices.fmt2(live["low"]), prices.fmt2(live["est"]), min(5, live["n"]), live.get("total"),
                (" · bỏ %d giá thấp bất thường" % live["dropped"]) if live.get("dropped") else ""))
            if live["n"] >= 2:
                lines.insert(1, "Dải giá 10 rẻ nhất: %s → %s (trung vị %s)" % (_n(live["low"]), _n(live["high"]), _n(live["med"])))
        else:
            price["trade_url"] = live.get("url")
            lines.insert(0, "Live trade: 0 listing đang bán (%s) — hiếm / chưa ai bán, giá bulk chỉ để tham khảo" % live.get("status"))
        if live.get("url"):
            res["trade_url"] = live["url"]
    elif live and live.get("error"):
        lines.insert(0, "⚠ Live trade lỗi: %s (dùng giá bulk)" % live["error"])
    elif live_on and prices.live_blocked_for() > 0:
        lines.insert(0, "⚠ Live trade tạm bị giới hạn tốc độ (~%ds), dùng giá bulk" % prices.live_blocked_for())
    elif live_on:
        res["live_query"] = {"name": name, "base": base, "corrupted": corr}
        lines.insert(0, "⏳ Đang check giá live trade2… (vài giây, popup tự cập nhật)")

    if est is not None:
        price.update({"each_ex": est, "fmt": prices.fmt2(est), "src": src, "qty": qty})
        res["price"] = price
        if est >= sell_ex:
            lines.append("Lưu ý: Roll cao / Corrupted / nhiều socket có thể chênh giá — nên check roll trước khi bán.")
    if corr:
        res["tags"].append("Corrupted")
    if wear:
        res["tags"].append("Hợp build (%d/100)" % score)

    # ---- verdict
    soft = est is not None and conf in ("ref", "low")   # no live price and bulk data is only a reference / thin
    tail = " · tham khảo" if soft else ""
    if soft and est >= sell_ex:
        res["verdict"], res["verdict_kind"] = "Có thể đáng tiền — check trade (tham khảo ~%s)" % prices.fmt2(est), "info"
        if wear:
            res["verdict"] = "Mặc thử / check trade (tham khảo ~%s)" % prices.fmt2(est)
    elif est is not None and (est >= high_ex or (div and est >= div * 0.8)):
        res["verdict"], res["verdict_kind"] = "GIỮ / BÁN ĐẮT (~%s)" % prices.fmt2(est), "sell"
        if wear:
            res["verdict"] = "Mặc thử / BÁN ĐẮT (~%s)" % prices.fmt2(est)
    elif est is not None and est >= sell_ex:
        res["verdict"], res["verdict_kind"] = "BÁN ĐƯỢC (~%s)" % prices.fmt2(est), "sell"
        if wear:
            res["verdict"] = "Mặc thử / BÁN ĐƯỢC (~%s)" % prices.fmt2(est)
    elif wear:
        res["verdict"], res["verdict_kind"] = "DÙNG / GIỮ — Mặc / Nâng cấp", "wear"
    elif est is not None:
        res["verdict"], res["verdict_kind"] = "GIÁ RẺ / CHANCE SHARD (~%s)%s" % (prices.fmt2(est), tail), "trash"
    else:
        res["verdict"], res["verdict_kind"] = "Unique chưa có giá — soi trade", "info"
    _add_highlights(res, item, contrib)
    return res
