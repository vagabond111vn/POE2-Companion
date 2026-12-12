"""Stat catalog (keys, Vietnamese labels, 'good roll' reference values) and build presets."""

# key: (label, reference value considered a strong roll)
STATS = {
    "life": ("Maximum Life", 100), "life_pct": ("% Maximum Life", 8), "mana": ("Maximum Mana", 80),
    "es_flat": ("+ Energy Shield", 50), "es_pct": ("% Energy Shield", 80),
    "armour_flat": ("+ Armour", 100), "armour_pct": ("% Armour", 80),
    "evasion_flat": ("+ Evasion", 100), "evasion_pct": ("% Evasion", 80),
    "spirit": ("Spirit", 40),
    "fire_res": ("Fire Resistance", 35), "cold_res": ("Cold Resistance", 35),
    "lightning_res": ("Lightning Resistance", 35), "chaos_res": ("Chaos Resistance", 23),
    "str": ("Strength", 30), "dex": ("Dexterity", 30), "int": ("Intelligence", 30),
    "move_speed": ("Movement Speed", 30),
    "phys_pct": ("% Physical Damage", 150), "flat_phys": ("Adds Physical (avg)", 15),
    "flat_ele": ("Adds Elemental to Attacks (avg)", 25),
    "spell_dmg": ("% Spell Damage", 80), "lightning_dmg": ("% Lightning Damage", 60),
    "cold_dmg": ("% Cold Damage", 60), "fire_dmg": ("% Fire Damage", 60), "chaos_dmg": ("% Chaos Damage", 60),
    "ele_dmg": ("% Elemental Damage", 60), "proj_dmg": ("% Projectile Damage", 50),
    "attack_dmg": ("% Attack Damage", 50), "melee_dmg": ("% Melee Damage", 50),
    "crit_chance": ("% Critical Hit Chance", 40), "crit_dmg": ("% Critical Damage Bonus", 30),
    "attack_speed": ("% Attack Speed", 15), "cast_speed": ("% Cast Speed", 20),
    "skill_all": ("+Level all Skills", 1), "skill_spell": ("+Level Spell Skills", 2),
    "skill_minion": ("+Level Minion Skills", 2), "skill_proj": ("+Level Projectile Skills", 2),
    "skill_melee": ("+Level Melee Skills", 2), "skill_lightning": ("+Level Lightning Skills", 2),
    "skill_cold": ("+Level Cold Skills", 2), "skill_fire": ("+Level Fire Skills", 2),
    "skill_chaos": ("+Level Chaos Skills", 2), "skill_phys": ("+Level Physical Skills", 2),
    "minion_dmg": ("Minion Damage", 50), "minion_life": ("Minion Life", 40),
    "minion_speed": ("Minion Attack/Cast Speed", 20),
    "life_regen": ("Life Regeneration", 15), "mana_regen": ("% Mana Regeneration", 40),
    "life_leech": ("Life Leech", 8), "mana_leech": ("Mana Leech", 6),
    "life_on_kill": ("Life on Kill", 30), "mana_on_kill": ("Mana on Kill", 15),
    "rarity": ("% Item Rarity", 20), "proj_speed": ("% Projectile Speed", 30),
    "accuracy": ("Accuracy", 200), "stun_threshold": ("Stun Threshold", 100), "block": ("% Block", 10),
    "es_recharge": ("% ES Recharge", 30), "ailment_threshold": ("Ailment Threshold", 100),
    "reservation_eff": ("% Reservation Efficiency", 12), "charm_slots": ("Charm Slots", 1),
    "weapon_dps": ("Weapon DPS (tổng)", 300),
}

ALL_WEAPON_CLASSES = ["Bows", "Crossbows", "Quivers", "Wands", "Staves", "Sceptres", "Foci", "Quarterstaves",
                      "Spears", "One Hand Maces", "Two Hand Maces", "Talismans", "Shields", "Bucklers",
                      "One Hand Swords", "Two Hand Swords", "One Hand Axes", "Two Hand Axes", "Daggers",
                      "Claws", "Flails", "Traps"]


def _p(name, desc, classes, weights, minimums=None, wear=45):
    return {"name": name, "desc": desc, "weapon_classes": classes, "weights": weights,
            "minimums": minimums or {}, "wear_score": wear}


PRESET_PROFILES = {
    "lightning_cold_caster": _p(
        "Caster Lightning/Cold", "Stormweaver / Chronomancer: spell level, spell dmg, cast speed, ES + Life",
        ["Wands", "Staves", "Sceptres", "Foci"],
        {"skill_spell": 3, "skill_lightning": 3, "skill_cold": 3, "skill_all": 3, "spell_dmg": 2.5,
         "lightning_dmg": 2, "cold_dmg": 2, "ele_dmg": 1.5, "cast_speed": 2, "crit_chance": 1.5, "crit_dmg": 1.2,
         "es_flat": 1.5, "es_pct": 1.5, "life": 1.5, "mana": 1, "int": 1, "fire_res": 1.2, "cold_res": 1.2,
         "lightning_res": 1.2, "chaos_res": 0.6, "move_speed": 2, "spirit": 1, "mana_regen": 1, "mana_on_kill": 0.6},
        {"move_speed": 20, "life": 40}),
    "minion_spirit": _p(
        "Minion / Spirit", "Infernalist / Lich / Necro: +minion levels, Spirit, minion dmg/life, tanky",
        ["Sceptres", "Wands", "Staves", "Foci", "Shields"],
        {"skill_minion": 3, "skill_all": 3, "spirit": 3, "minion_dmg": 2.5, "minion_life": 2, "minion_speed": 1.5,
         "reservation_eff": 2, "life": 2, "es_flat": 1, "es_pct": 1, "fire_res": 1.2, "cold_res": 1.2,
         "lightning_res": 1.2, "chaos_res": 0.6, "move_speed": 2, "int": 1, "str": 0.5},
        {"move_speed": 20}),
    "melee_phys": _p(
        "Melee / Phys", "Warrior / Titan / Monk / Spear: weapon DPS, phys, attack speed, Life + Armour",
        ["One Hand Maces", "Two Hand Maces", "Quarterstaves", "Spears", "Talismans", "One Hand Swords",
         "Two Hand Swords", "One Hand Axes", "Two Hand Axes", "Flails", "Shields", "Bucklers"],
        {"weapon_dps": 3, "skill_melee": 3, "skill_phys": 2, "skill_all": 3, "phys_pct": 2.5, "flat_phys": 2.5,
         "melee_dmg": 1.5, "attack_dmg": 1.2, "attack_speed": 2, "crit_chance": 1.5, "crit_dmg": 1.5, "str": 1,
         "life": 2.5, "armour_flat": 1.5, "armour_pct": 1.5, "fire_res": 1.2, "cold_res": 1.2, "lightning_res": 1.2,
         "chaos_res": 0.6, "life_leech": 1, "life_on_kill": 0.6, "move_speed": 2, "accuracy": 0.8, "stun_threshold": 0.6},
        {"move_speed": 20, "life": 50}),
    "cyclone_2h_phys_lightning": dict(_p(
        "Cyclone 2H Phys/Lightning",
        "Cyclone vũ khí 2 tay, damage Phys + Lightning: weapon DPS (Phys + Lightning), attack speed, crit, +level Melee, Life, kháng, MS",
        ["Two Hand Maces", "Two Hand Swords", "Two Hand Axes", "Quarterstaves"],
        {"weapon_dps": 3, "skill_melee": 3, "skill_all": 3, "phys_pct": 2.2, "flat_phys": 2.2, "flat_ele": 2.2,
         "lightning_dmg": 2.0, "ele_dmg": 1.6, "attack_dmg": 1.4, "melee_dmg": 1.6, "attack_speed": 2.2,
         "crit_chance": 1.6, "crit_dmg": 1.6, "accuracy": 0.8, "life_leech": 1.0, "mana_leech": 0.6,
         "life_on_kill": 0.6, "life": 2.5, "life_pct": 1.5, "armour_flat": 1.2, "armour_pct": 1.2,
         "evasion_flat": 0.8, "evasion_pct": 0.8, "fire_res": 1.3, "cold_res": 1.3, "lightning_res": 1.3,
         "chaos_res": 0.6, "str": 1.0, "dex": 0.8, "int": 0.4, "move_speed": 2.2, "stun_threshold": 0.5},
        {"move_speed": 20, "life": 50}), two_hand=True, pdps_share=True, consider_score=28),
    "bow_deadeye": _p(
        "Bow / Deadeye", "Deadeye / Pathfinder: projectile levels, bow DPS, crit, Evasion + Life",
        ["Bows", "Quivers", "Crossbows"],
        {"weapon_dps": 3, "skill_proj": 3, "skill_all": 3, "flat_phys": 2, "flat_ele": 2, "phys_pct": 2,
         "proj_dmg": 1.5, "attack_dmg": 1.2, "attack_speed": 2, "crit_chance": 2, "crit_dmg": 2, "proj_speed": 1,
         "lightning_dmg": 1, "cold_dmg": 1, "dex": 1, "evasion_flat": 1.5, "evasion_pct": 1.5, "life": 2,
         "fire_res": 1.2, "cold_res": 1.2, "lightning_res": 1.2, "chaos_res": 0.6, "move_speed": 2.5,
         "accuracy": 1, "life_leech": 0.8},
        {"move_speed": 25}),
    "tank_es": _p(
        "Tank / ES", "Defence trước: ES, Life, Armour/Evasion, kháng max, chaos res, block",
        ALL_WEAPON_CLASSES,
        {"es_flat": 3, "es_pct": 3, "life": 2.5, "life_pct": 2, "armour_flat": 2, "armour_pct": 2,
         "evasion_flat": 1.5, "evasion_pct": 1.5, "fire_res": 2.5, "cold_res": 2.5, "lightning_res": 2.5,
         "chaos_res": 1.5, "block": 1.5, "stun_threshold": 1, "ailment_threshold": 1, "life_regen": 1.5,
         "es_recharge": 1, "spirit": 1, "move_speed": 1.5, "str": 0.5, "int": 0.5},
        {"move_speed": 20}, wear=50),
}

# Broad "would someone pay for this?" profile used for the Sell verdict on rares
MARKET_WEIGHTS = {
    "weapon_dps": 3, "skill_all": 3, "skill_spell": 2.5, "skill_minion": 2.5, "skill_proj": 2.5, "skill_melee": 2.5,
    "skill_lightning": 2, "skill_cold": 2, "skill_fire": 2, "spirit": 2, "move_speed": 2.5, "life": 1.5,
    "es_pct": 1.5, "es_flat": 1.2, "fire_res": 1, "cold_res": 1, "lightning_res": 1, "chaos_res": 1,
    "crit_dmg": 1.2, "crit_chance": 1.2, "attack_speed": 1.5, "cast_speed": 1.5, "spell_dmg": 1.5,
    "phys_pct": 1.5, "rarity": 1, "minion_dmg": 1, "reservation_eff": 1.2, "life_pct": 1.5,
}
