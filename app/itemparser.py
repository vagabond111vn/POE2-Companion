"""Parser for PoE 2 item clipboard text (Ctrl+C and advanced Ctrl+Alt+C)."""
import re

SEP = "--------"
RANGE_RE = re.compile(r"(?<=\d)\((-?[\d.]+)-(-?[\d.]+)\)")  # "+42(40-49)" -> "+42"
TAG_RE = re.compile(r"\s*\((implicit|rune|enchant|crafted|desecrated|fractured|augmented|unmet|scourge|veiled)\)\s*$", re.I)
NUM = r"([+-]?\d+(?:\.\d+)?)"

PROP_KEYS = {
    "Quality", "Physical Damage", "Elemental Damage", "Fire Damage", "Cold Damage", "Lightning Damage",
    "Chaos Damage", "Critical Hit Chance", "Attacks per Second", "Reload Time", "Armour", "Evasion Rating",
    "Energy Shield", "Block chance", "Spirit", "Stack Size", "Waystone Tier", "Map Tier", "Level", "Limited to",
    "Radius", "Charm Slots", "Lasts", "Consumes", "Currently has", "Recovers", "Area Level", "Item Quantity",
    "Item Rarity", "Monster Pack Size", "Revives Available", "Cost", "Reservation", "Cast Time", "Cooldown Time",
    "Experience", "Uses", "Magic Monsters", "Rare Monsters", "Waystone Drop Chance", "Ward", "Deflection Rating",
}
CURRENCY_CLASSES = {"Stackable Currency", "Omen", "Socketable", "Distilled Emotion", "Essence", "Catalyst",
                    "Delirium Instill", "Map Fragments", "Expedition Logbook", "Uncut Skill Gems",
                    "Uncut Support Gems", "Uncut Spirit Gems", "Vault Keys", "Pinnacle Keys", "Soul Cores",
                    "Runes", "Idols", "Incubators", "Inscribed Ultimatum", "Tablet", "Relics", "Trial Coins",
                    "Breachstones", "Abyssal Bones"}


def _num_range(s):
    m = re.match(r"\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)", s)
    return (float(m.group(1)), float(m.group(2))) if m else None


def _clean(line):
    line = RANGE_RE.sub("", line.strip())
    return line


def looks_like_item(text):
    if not text or len(text) > 12000:
        return False
    head = text.lstrip()[:200]
    return head.startswith("Item Class:") or (head.startswith("Rarity:") and SEP in text)


def parse_item(text):
    if not looks_like_item(text):
        return None
    lines = [l.rstrip() for l in text.replace("\r", "").split("\n")]
    sections, cur = [], []
    for l in lines:
        if l.strip() == SEP:
            if cur:
                sections.append(cur)
            cur = []
        elif l.strip():
            cur.append(l.strip())
    if cur:
        sections.append(cur)
    if not sections:
        return None

    it = {"item_class": "", "rarity": "", "name": "", "base": "", "ilvl": 0, "quality": 0, "props": {},
          "requirements": {}, "sockets": "", "mods": [], "implicits": [], "runes": [], "enchants": [],
          "corrupted": False, "unidentified": False, "mirrored": False, "stack": None, "note": "",
          "prefixes": None, "suffixes": None, "mod_tiers": [], "waystone_tier": None, "dps": {}, "raw": text}

    head = sections[0]
    names = []
    for l in head:
        if l.startswith("Item Class:"):
            it["item_class"] = l.split(":", 1)[1].strip()
        elif l.startswith("Rarity:"):
            it["rarity"] = l.split(":", 1)[1].strip()
        else:
            names.append(l)
    if names:
        it["name"] = names[0]
        it["base"] = names[1] if len(names) > 1 else names[0]

    adv_prefix = adv_suffix = 0
    adv_seen = False
    pending_adv = None
    for sec in sections[1:]:
        if sec[0].startswith("Requirements:") or sec[0].startswith("Requires"):
            for l in sec:
                txt = l
                if txt.startswith("Requires"):
                    txt = re.sub(r"^Requires:?\s*", "", txt)
                    for part in txt.split(","):
                        part = TAG_RE.sub("", part.strip())
                        m = re.match(r"Level\s+(\d+)", part)
                        if m:
                            it["requirements"]["Level"] = int(m.group(1)); continue
                        m = re.match(r"(\d+)\s+(Str|Dex|Int)", part)
                        if m:
                            it["requirements"][m.group(2)] = int(m.group(1))
                elif ":" in txt:
                    k, v = txt.split(":", 1)
                    m = re.search(r"\d+", v)
                    if m:
                        it["requirements"][k.strip()] = int(m.group(0))
            continue
        all_props = True
        for l in sec:
            if l.startswith("Item Level:"):
                it["ilvl"] = int(re.search(r"\d+", l).group(0)); continue
            if l.startswith("Sockets:"):
                it["sockets"] = l.split(":", 1)[1].strip(); continue
            if l == "Corrupted":
                it["corrupted"] = True; continue
            if l == "Unidentified":
                it["unidentified"] = True; continue
            if l == "Mirrored":
                it["mirrored"] = True; continue
            if l.startswith("Note:"):
                it["note"] = l[5:].strip(); continue
            if l.startswith("{"):
                adv_seen = True
                low = l.lower()
                if "prefix modifier" in low:
                    adv_prefix += 1
                elif "suffix modifier" in low:
                    adv_suffix += 1
                tm = re.search(r"Tier:\s*(\d+)", l)
                pending_adv = int(tm.group(1)) if tm else None
                all_props = False
                continue
            if ":" in l and l.split(":", 1)[0].strip() in PROP_KEYS:
                k, v = l.split(":", 1)
                v = TAG_RE.sub("", v.strip())
                it["props"][k.strip()] = v
                continue
            all_props = False
            # modifier line
            tagm = TAG_RE.search(l)
            tag = tagm.group(1).lower() if tagm else ""
            clean = TAG_RE.sub("", _clean(l))
            if not re.search(r"\d", clean) and not tag and it["rarity"] == "Unique":
                continue  # flavour text
            if tag == "implicit":
                it["implicits"].append(clean)
            elif tag == "rune":
                it["runes"].append(clean)
            elif tag == "enchant":
                it["enchants"].append(clean)
            else:
                it["mods"].append(clean)
                if pending_adv is not None:
                    it["mod_tiers"].append((clean, pending_adv))
            pending_adv = None
    if adv_seen:
        it["prefixes"], it["suffixes"] = adv_prefix, adv_suffix

    p = it["props"]
    if "Quality" in p:
        m = re.search(r"\d+", p["Quality"])
        it["quality"] = int(m.group(0)) if m else 0
    if "Stack Size" in p:
        m = re.match(r"([\d,.]+)\s*/\s*([\d,.]+)", p["Stack Size"])
        if m:
            it["stack"] = int(m.group(1).replace(",", "").replace(".", ""))
    if "Waystone Tier" in p:
        it["waystone_tier"] = int(re.search(r"\d+", p["Waystone Tier"]).group(0))
    else:
        m = re.search(r"\(Tier (\d+)\)", it["base"])
        if m and "Waystone" in it["base"]:
            it["waystone_tier"] = int(m.group(1))

    # weapon dps
    aps = None
    if "Attacks per Second" in p:
        m = re.search(r"\d+(?:\.\d+)?", p["Attacks per Second"])
        aps = float(m.group(0)) if m else None
    if aps:
        phys = _num_range(p.get("Physical Damage", "")) or (0, 0)
        ele_avg = 0.0
        ele_parts = []
        if "Elemental Damage" in p:
            ele_parts += [re.sub(r"\((?:fire|cold|lightning)\)", "", s) for s in p["Elemental Damage"].split(",")]
        for k in ("Fire Damage", "Cold Damage", "Lightning Damage"):
            if k in p:
                ele_parts.append(re.sub(r"\((?:fire|cold|lightning)\)", "", p[k]))
        for s in ele_parts:
            r = _num_range(s)
            if r:
                ele_avg += (r[0] + r[1]) / 2
        chaos = _num_range(p.get("Chaos Damage", "")) or (0, 0)
        pd = (phys[0] + phys[1]) / 2 * aps
        ed = ele_avg * aps
        cd = (chaos[0] + chaos[1]) / 2 * aps
        it["dps"] = {"aps": aps, "pdps": round(pd, 1), "edps": round(ed, 1), "cdps": round(cd, 1),
                     "total": round(pd + ed + cd, 1)}
        if "Critical Hit Chance" in p:
            m = re.search(r"\d+(?:\.\d+)?", p["Critical Hit Chance"])
            if m:
                it["dps"]["crit"] = float(m.group(0))
    return it


# --------------------------- stat extraction ---------------------------
def _avg(a, b):
    return (float(a) + float(b)) / 2

ELE = ("Fire", "Cold", "Lightning")
_RULES = []  # (compiled regex, handler(match, stats))


def rule(pattern):
    def deco(fn):
        _RULES.append((re.compile(pattern, re.I), fn))
        return fn
    return deco


def _add(st, k, v):
    st[k] = st.get(k, 0) + v


@rule(r"^\+?(\d+) to maximum Life$")
def _(m, st): _add(st, "life", int(m.group(1)))
@rule(r"^(\d+)% increased maximum Life$")
def _(m, st): _add(st, "life_pct", int(m.group(1)))
@rule(r"^\+?(\d+) to maximum Mana$")
def _(m, st): _add(st, "mana", int(m.group(1)))
@rule(r"^\+?(\d+) to maximum Energy Shield$")
def _(m, st): _add(st, "es_flat", int(m.group(1)))
@rule(r"^(\d+)% increased (?:maximum )?Energy Shield$")
def _(m, st): _add(st, "es_pct", int(m.group(1)))
@rule(r"^\+?(\d+) to Armour$")
def _(m, st): _add(st, "armour_flat", int(m.group(1)))
@rule(r"^(\d+)% increased Armour$")
def _(m, st): _add(st, "armour_pct", int(m.group(1)))
@rule(r"^\+?(\d+) to Evasion Rating$")
def _(m, st): _add(st, "evasion_flat", int(m.group(1)))
@rule(r"^(\d+)% increased Evasion Rating$")
def _(m, st): _add(st, "evasion_pct", int(m.group(1)))
@rule(r"^(\d+)% increased (Armour and Evasion|Armour and Energy Shield|Evasion and Energy Shield|Armour, Evasion and Energy Shield)$")
def _(m, st):
    v = int(m.group(1)); s = m.group(2)
    if "Armour" in s: _add(st, "armour_pct", v)
    if "Evasion" in s: _add(st, "evasion_pct", v)
    if "Energy Shield" in s: _add(st, "es_pct", v)
@rule(r"^\+?(\d+) to Spirit$")
def _(m, st): _add(st, "spirit", int(m.group(1)))
@rule(r"^\+(\d+)% to (Fire|Cold|Lightning|Chaos) Resistance$")
def _(m, st): _add(st, m.group(2).lower() + "_res", int(m.group(1)))
@rule(r"^\+(\d+)% to all Elemental Resistances$")
def _(m, st):
    for e in ELE: _add(st, e.lower() + "_res", int(m.group(1)))
@rule(r"^\+(\d+)% to (Fire|Cold|Lightning) and (Fire|Cold|Lightning|Chaos) Resistances$")
def _(m, st):
    _add(st, m.group(2).lower() + "_res", int(m.group(1))); _add(st, m.group(3).lower() + "_res", int(m.group(1)))
@rule(r"^\+(\d+) to (Strength|Dexterity|Intelligence)$")
def _(m, st): _add(st, m.group(2)[:3].lower(), int(m.group(1)))
@rule(r"^\+(\d+) to (Strength|Dexterity|Intelligence) and (Strength|Dexterity|Intelligence)$")
def _(m, st):
    _add(st, m.group(2)[:3].lower(), int(m.group(1))); _add(st, m.group(3)[:3].lower(), int(m.group(1)))
@rule(r"^\+(\d+) to all Attributes$")
def _(m, st):
    for k in ("str", "dex", "int"): _add(st, k, int(m.group(1)))
@rule(r"^(\d+)% increased Movement Speed$")
def _(m, st): _add(st, "move_speed", int(m.group(1)))
@rule(r"^(\d+)% increased Physical Damage$")
def _(m, st): _add(st, "phys_pct", int(m.group(1)))
@rule(r"^(?:Adds|Gain) (\d+) to (\d+) Physical Damage(?: to Attacks)?$")
def _(m, st): _add(st, "flat_phys", _avg(m.group(1), m.group(2)))
@rule(r"^Adds (\d+) to (\d+) (Fire|Cold|Lightning) Damage(?: to Attacks)?$")
def _(m, st): _add(st, "flat_ele", _avg(m.group(1), m.group(2)))
@rule(r"^(\d+)% increased Spell Damage$")
def _(m, st): _add(st, "spell_dmg", int(m.group(1)))
@rule(r"^(\d+)% increased (Fire|Cold|Lightning|Chaos|Elemental|Projectile|Attack|Melee) Damage$")
def _(m, st):
    _add(st, {"Fire": "fire_dmg", "Cold": "cold_dmg", "Lightning": "lightning_dmg", "Chaos": "chaos_dmg",
              "Elemental": "ele_dmg", "Projectile": "proj_dmg", "Attack": "attack_dmg", "Melee": "melee_dmg"}[m.group(2).title()],
         int(m.group(1)))
@rule(r"^(\d+)% increased Critical (?:Hit|Strike) Chance(?: for (?:Spells|Attacks))?$")
def _(m, st): _add(st, "crit_chance", int(m.group(1)))
@rule(r"^(\d+)% increased Critical (?:Damage Bonus|Strike Multiplier)(?: for (?:Spells|Attacks))?$")
def _(m, st): _add(st, "crit_dmg", int(m.group(1)))
# evalfix 20261212: PoE2 wording "+11% to Critical Damage Bonus"
@rule(r"^\+?(\d+(?:\.\d+)?)% to Critical Damage Bonus$")
def _(m, st): _add(st, "crit_dmg", float(m.group(1)))
# evalfix 20261212: "Gain X% of Damage as Extra Lightning Damage" (attack builds converting phys->lightning)
@rule(r"^Gain (\d+)% of Damage as Extra (Fire|Cold|Lightning|Chaos) Damage$")
def _(m, st): _add(st, "flat_ele" if m.group(2) != "Chaos" else "chaos_dmg", float(m.group(1)) * 0.6)
@rule(r"^(\d+)% increased (?:Melee )?Attack Speed$")
def _(m, st): _add(st, "attack_speed", int(m.group(1)))
@rule(r"^(\d+)% increased Damage with (?:Hits against|Two Handed|Two-Handed).*$")
def _(m, st): _add(st, "attack_dmg", int(m.group(1)))
@rule(r"^(\d+)% increased (?:Global )?Accuracy Rating$")
def _(m, st): _add(st, "accuracy", int(m.group(1)) * 2)
@rule(r"^\+(\d+(?:\.\d+)?)% to Critical Hit Chance$")
def _(m, st): _add(st, "crit_chance", float(m.group(1)) * 10)
@rule(r"^(\d+)% increased Attack Speed$")
def _(m, st): _add(st, "attack_speed", int(m.group(1)))
@rule(r"^(\d+)% increased Cast Speed$")
def _(m, st): _add(st, "cast_speed", int(m.group(1)))
@rule(r"^\+(\d+) to Level of all (Spell|Minion|Projectile|Melee|Lightning|Cold|Fire|Chaos|Physical)(?: Spell)? Skills$")
def _(m, st):
    _add(st, {"Spell": "skill_spell", "Minion": "skill_minion", "Projectile": "skill_proj", "Melee": "skill_melee",
              "Lightning": "skill_lightning", "Cold": "skill_cold", "Fire": "skill_fire", "Chaos": "skill_chaos",
              "Physical": "skill_phys"}[m.group(2).title()], int(m.group(1)))
@rule(r"^\+(\d+) to Level of all Skills$")
def _(m, st): _add(st, "skill_all", int(m.group(1)))
@rule(r"^Minions deal (\d+)% increased Damage$")
def _(m, st): _add(st, "minion_dmg", int(m.group(1)))
@rule(r"^Minions have (\d+)% increased maximum Life$")
def _(m, st): _add(st, "minion_life", int(m.group(1)))
@rule(r"^Minions have (\d+)% increased (?:Attack and Cast Speed|Attack Speed|Cast Speed)$")
def _(m, st): _add(st, "minion_speed", int(m.group(1)))
@rule(r"^(\d+(?:\.\d+)?) Life Regeneration per second$")
def _(m, st): _add(st, "life_regen", float(m.group(1)))
@rule(r"^(\d+)% increased Mana Regeneration Rate$")
def _(m, st): _add(st, "mana_regen", int(m.group(1)))
@rule(r"^Leeches? (\d+(?:\.\d+)?)% of Physical (?:Attack )?Damage as Life$")
def _(m, st): _add(st, "life_leech", float(m.group(1)))
@rule(r"^Leeches? (\d+(?:\.\d+)?)% of Physical (?:Attack )?Damage as Mana$")
def _(m, st): _add(st, "mana_leech", float(m.group(1)))
@rule(r"^Gain (\d+) Life per enemy killed$")
def _(m, st): _add(st, "life_on_kill", int(m.group(1)))
@rule(r"^Gain (\d+) Mana per enemy killed$")
def _(m, st): _add(st, "mana_on_kill", int(m.group(1)))
@rule(r"^(\d+)% increased Rarity of Items found$")
def _(m, st): _add(st, "rarity", int(m.group(1)))
@rule(r"^(\d+)% increased Projectile Speed$")
def _(m, st): _add(st, "proj_speed", int(m.group(1)))
@rule(r"^\+(\d+) to Accuracy Rating$")
def _(m, st): _add(st, "accuracy", int(m.group(1)))
@rule(r"^(\d+)% increased Stun Threshold$|^\+(\d+) to Stun Threshold$")
def _(m, st): _add(st, "stun_threshold", int(m.group(1) or m.group(2)))
@rule(r"^(\d+)% increased Elemental Ailment Threshold$|^\+(\d+) to Elemental Ailment Threshold$")
def _(m, st): _add(st, "ailment_threshold", int(m.group(1) or m.group(2)))
@rule(r"^\+?(\d+)% (?:increased )?(?:to )?Block chance$|^(\d+)% increased Block chance$")
def _(m, st): _add(st, "block", int(m.group(1) or m.group(2)))
@rule(r"^(\d+)% (?:faster start of Energy Shield Recharge|increased Energy Shield Recharge Rate)$")
def _(m, st): _add(st, "es_recharge", int(m.group(1)))
@rule(r"^(\d+)% increased Reservation Efficiency of (?:Skills|Minion Skills|Herald Skills)$")
def _(m, st): _add(st, "reservation_eff", int(m.group(1)))
@rule(r"^\+(\d+) Charm Slots?$")
def _(m, st): _add(st, "charm_slots", int(m.group(1)))


LOCAL_WEAPON_KEYS = {"phys_pct", "flat_phys", "flat_ele", "attack_speed", "crit_chance", "accuracy"}
LOCAL_ARMOUR_CLASSES = {"Body Armours", "Helmets", "Gloves", "Boots", "Shields", "Bucklers", "Foci"}


def extract_stats(item):
    stats, matched, unmatched = {}, [], []
    for line in item["implicits"] + item["runes"] + item["enchants"] + item["mods"]:
        hit = False
        for rx, fn in _RULES:
            m = rx.match(line)
            if m:
                before = dict(stats)
                fn(m, stats)
                keys = [k for k in stats if stats[k] != before.get(k)]
                matched.append((line, keys))
                hit = True
                break
        if not hit:
            unmatched.append(line)
    if item.get("dps"):
        # weapon local mods are already inside DPS; score via weapon_dps instead
        for k in LOCAL_WEAPON_KEYS:
            stats.pop(k, None)
        stats["weapon_dps"] = item["dps"]["total"]
    return stats, matched, unmatched
