"""Generate PoE2Companion_Dynamic.filter = dynamic price-tier rules + (untouched copy of) a base filter."""
import os, re, time, configparser
from common import default_filter_dir, log

OUT_NAME = "PoE2Companion_Dynamic.filter"
MARK_BEGIN = "# ===== PoE2Companion dynamic price tiers BEGIN ====="
MARK_END = "# ===== PoE2Companion dynamic price tiers END ====="

# ---------------------------------------------------------------------------------------------------------
# FilterBlade / NeverSink tier language. Learned from Hiep's "Test_*.filter" (NeverSink 1.0.0a.2026.345.22,
# downloaded from FilterBlade 12 Dec 2026). Every NeverSink block header ends with a theme id ("!apex_stier",
# "!currency_a", ...); all 7 strictness files (Soft .. Uber Plus Strict) share identical theme styles.
# At generation time the themes are RE-READ from the chosen FilterBlade file (so a re-download / custom style
# on FilterBlade carries over automatically); these values are only the fallback.
# ---------------------------------------------------------------------------------------------------------
THEME_DEFAULTS = {
    # S-tier: Divine Orb, Mirror, Perfect Jeweller's, top omens, T1 uniques (white bg, red text, sound 6, red beam, red star)
    "apex_stier": ["SetFontSize 45", "SetTextColor 255 0 0 255", "SetBorderColor 255 0 0 255", "SetBackgroundColor 255 255 255 255",
                   "PlayAlertSound 6 300", "PlayEffect Red", "MinimapIcon 0 Red Star"],
    "currency_a": ["SetFontSize 45", "SetTextColor 255 255 255 255", "SetBorderColor 255 255 255 255", "SetBackgroundColor 245 105 90 255",
                   "PlayAlertSound 1 300", "PlayEffect Red", "MinimapIcon 0 Red Circle"],
    "currency_b": ["SetFontSize 42", "SetTextColor 0 0 0 255", "SetBorderColor 0 0 0 255", "SetBackgroundColor 245 105 90 255",
                   "PlayAlertSound 2 300", "PlayEffect Yellow", "MinimapIcon 1 Yellow Circle"],
    "currency_c": ["SetFontSize 42", "SetTextColor 0 0 0 255", "SetBorderColor 0 0 0 255", "SetBackgroundColor 245 139 87 255",
                   "PlayAlertSound 2 300", "PlayEffect White", "MinimapIcon 1 Yellow Circle"],
    "fragments_a": ["SetFontSize 45", "SetTextColor 255 255 255 255", "SetBorderColor 255 255 255 255", "SetBackgroundColor 220 0 255 255",
                    "PlayAlertSound 1 300", "PlayEffect Red", "MinimapIcon 0 Red Hexagon"],
    "fragments_b": ["SetFontSize 42", "SetTextColor 0 0 0 255", "SetBorderColor 0 0 0 255", "SetBackgroundColor 220 0 255 255",
                    "PlayAlertSound 2 300", "PlayEffect Purple", "MinimapIcon 1 Yellow Hexagon"],
    "fragments_c": ["SetFontSize 42", "SetTextColor 0 0 0 255", "SetBorderColor 0 0 0 255", "SetBackgroundColor 180 75 225 255",
                    "PlayAlertSound 2 300", "PlayEffect Purple Temp", "MinimapIcon 1 White Hexagon"],
    "uniques_a": ["SetFontSize 45", "SetTextColor 255 255 255 255", "SetBorderColor 255 255 255 255", "SetBackgroundColor 188 96 37 255",
                  "PlayAlertSound 1 300", "PlayEffect Red", "MinimapIcon 0 Yellow Star"],
    "uniques_x": ["SetFontSize 42", "SetTextColor 0 0 0 255", "SetBorderColor 0 0 0 255", "SetBackgroundColor 188 96 37 255",
                  "PlayAlertSound 3 300", "PlayEffect Blue", "MinimapIcon 1 Blue Star"],
    "uniques_b": ["SetFontSize 42", "SetTextColor 188 96 37 255", "SetBorderColor 188 96 37 255", "SetBackgroundColor 53 13 13 255",
                  "PlayAlertSound 3 300", "PlayEffect Brown", "MinimapIcon 1 Brown Star"],
    "maps_specialb": ["SetFontSize 42", "SetTextColor 145 30 220 255", "SetBorderColor 145 30 220 255", "SetBackgroundColor 235 220 245 255",
                      "PlayAlertSound 5 300", "PlayEffect Red", "MinimapIcon 0 Purple Square"],
    "maps_regularhighest": ["SetFontSize 42", "SetTextColor 0 0 0 255", "SetBorderColor 0 0 0 255", "SetBackgroundColor 235 235 235 255",
                            "PlayAlertSound 5 300", "PlayEffect Yellow", "MinimapIcon 1 Red Square"],
    "maps_regularhigh": ["SetFontSize 40", "SetTextColor 0 0 0 255", "SetBorderColor 200 200 200 255", "SetBackgroundColor 200 200 200 255",
                         "PlayAlertSound 4 300", "PlayEffect Yellow Temp", "MinimapIcon 1 Yellow Square"],
}
# our price tier -> NeverSink theme id (per item group)
TIER_THEME = {
    "divine": {"default": "apex_stier", "fragments": "apex_stier"},
    "high": {"default": "currency_a", "fragments": "fragments_a"},
    "mid": {"default": "currency_b", "fragments": "fragments_b"},
}
UNIQUE_THEME = {"uniq_divine": "apex_stier", "uniq_high": "uniques_a", "uniq_maybe": "uniques_x"}
TIER_LABEL = {"divine": "S / DIVINE-TIER", "high": "A / HIGH-EXALT", "mid": "B / MID"}
STYLE_KW = ("SetFontSize", "SetTextColor", "SetBorderColor", "SetBackgroundColor", "PlayAlertSound", "PlayEffect", "MinimapIcon")
_theme_cache = {}


def parse_themes(path):
    """Extract {theme_id: [style lines]} from a NeverSink/FilterBlade filter (first Show block per theme)."""
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        return {}
    if key in _theme_cache:
        return _theme_cache[key]
    out = {}
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        txt = f.read()
    for blk in re.split(r"\n(?=(?:Show|Hide|Minimal)\b)", txt):
        lines = blk.strip().splitlines()
        if not lines or not lines[0].startswith("Show"):
            continue
        m = re.search(r"!(\S+)\s*$", lines[0])
        if not m or m.group(1) in out:
            continue
        sty = []
        for l in lines[1:]:
            st = l.split("#")[0].strip()
            if st.split()[:1] and st.split()[0] in STYLE_KW:
                sty.append(st)
        if sty:
            out[m.group(1)] = sty
    _theme_cache[key] = out
    return out


def find_style_source(cfg, base_path=None):
    """FilterBlade file whose tier colours/sounds we copy: config 'style_filter', else base filter if it is a
    NeverSink file, else newest Test_*.filter / NeverSink file in the filter folder."""
    want = cfg.get("style_filter") or "auto"
    if want not in ("auto", "") and os.path.isfile(want):
        return want
    cands = []
    if base_path:
        cands.append(base_path)
    d = filter_dir(cfg)
    try:
        files = [os.path.join(d, n) for n in os.listdir(d) if n.lower().endswith(".filter") and n != OUT_NAME]
        files.sort(key=lambda p: (not os.path.basename(p).startswith("Test_"), -os.path.getmtime(p)))
        cands += files
    except OSError:
        pass
    for p in cands:
        try:
            with open(p, encoding="utf-8-sig", errors="ignore") as f:
                head = f.read(4000)
            if "NeverSink" in head or "FilterBlade" in head:
                return p
        except OSError:
            continue
    return None


def get_theme(cfg, base_path=None):
    src = find_style_source(cfg, base_path)
    learned = parse_themes(src) if src else {}
    theme = {k: learned.get(k, v) for k, v in THEME_DEFAULTS.items()}
    used = sorted(k for k in THEME_DEFAULTS if k in learned)
    return theme, src, used


def theme_info(cfg, remembered=None):
    base = resolve_base(cfg, remembered)
    theme, src, used = get_theme(cfg, base)
    rows = []
    for tier, lab in (("divine", "S-tier (≥ Divine)"), ("high", "A-tier (High Exalt)"), ("mid", "B-tier (Mid)")):
        for grp, tid in TIER_THEME[tier].items():
            rows.append({"tier": lab + (" · Fragments/Splinters" if grp == "fragments" else " · Currency/Omen/Rune/Soul Core/Essence"),
                         "theme": tid, "style": theme[tid]})
    for k, lab in (("uniq_divine", "Unique T1 (mọi unique trên base ≥ Divine)"), ("uniq_high", "Unique T2 (≥ High Exalt)"),
                   ("uniq_maybe", "Unique multi-base (có thể giá trị)")):
        rows.append({"tier": lab, "theme": UNIQUE_THEME[k], "style": theme[UNIQUE_THEME[k]]})
    for k, lab in (("maps_specialb", "Waystone T16"), ("maps_regularhighest", "Waystone T15"), ("maps_regularhigh", "Waystone ≥ ngưỡng (dưới T15)")):
        rows.append({"tier": lab, "theme": k, "style": theme[k]})
    return {"source": src, "learned": used, "rows": rows}


def filter_dir(cfg):
    return cfg.get("filter_dir") or default_filter_dir()


def list_filters(cfg):
    d = filter_dir(cfg)
    out = []
    try:
        for n in sorted(os.listdir(d)):
            if n.lower().endswith(".filter"):
                p = os.path.join(d, n)
                out.append({"name": n, "path": p, "size": os.path.getsize(p), "mtime": os.path.getmtime(p),
                            "ours": n == OUT_NAME})
    except FileNotFoundError:
        pass
    sel = selected_ingame_filter(cfg)
    if sel and os.path.isfile(sel["path"]):
        out.append({"name": "[Online] " + sel["label"], "path": sel["path"], "size": os.path.getsize(sel["path"]),
                    "mtime": os.path.getmtime(sel["path"]), "ours": False, "online": True})
    return out


def selected_ingame_filter(cfg):
    """Read which filter the game currently uses (poe2_production_Config.ini -> item_filter)."""
    d = filter_dir(cfg)
    ini = os.path.join(d, "poe2_production_Config.ini")
    try:
        with open(ini, encoding="utf-8", errors="ignore") as f:
            txt = f.read()
        m = re.search(r"^item_filter=(.*)$", txt, re.M)
        if not m or not m.group(1).strip():
            return None
        val = m.group(1).strip()
        local = os.path.join(d, val if val.lower().endswith(".filter") else val + ".filter")
        if os.path.isfile(local):
            return {"label": os.path.basename(local), "path": local, "id": val}
        online = os.path.join(d, "OnlineFilters", val)
        if os.path.isfile(online):
            label = val
            with open(online, encoding="utf-8", errors="ignore") as f:
                for _ in range(6):
                    l = f.readline()
                    if l.startswith("#name:"):
                        label = "%s (%s)" % (l[6:].strip(), val)
            return {"label": label, "path": online, "id": val}
    except FileNotFoundError:
        return None
    return None


def resolve_base(cfg, remembered=None):
    b = cfg.get("base_filter", "auto")
    if b == "auto":
        sel = selected_ingame_filter(cfg)
        if sel and os.path.basename(sel["path"]) != OUT_NAME:
            return sel["path"]
        # game already uses our dynamic filter -> keep using the last real base we saw
        if remembered and os.path.isfile(remembered) and os.path.basename(remembered) != OUT_NAME:
            return remembered
        return None
    if b and os.path.isfile(b) and os.path.basename(b) != OUT_NAME:
        return b
    return None


def _q(names):
    return " ".join('"%s"' % n.replace('"', "") for n in names)


def _chunks(lst, n=60):
    for i in range(0, len(lst), n):
        yield lst[i:i + n]


def build_rules(prices, cfg, valid_bases, theme=None, style_src=None):
    if theme is None:
        theme, style_src, _ = get_theme(cfg, resolve_base(cfg))
    th = cfg.get("thresholds", {})
    d = prices.data
    div = d.get("divine_ex") or 0
    t_div = float(th.get("divine_tier_div", 1.0)) * div if div else 1e18
    t_high = float(th.get("high_ex", 25))
    t_mid = float(th.get("mid_ex", 4))
    tiers = {"divine": [], "high": [], "mid": []}
    tgroup = {}
    skipped = illiquid = 0
    bad_names, bad_unique_bases = set(), set()
    min_units = float(cfg.get("filter_min_trades", 3))
    for it in d.get("items", {}).values():
        name = it["name"]
        if valid_bases and name not in valid_bases:
            skipped += 1
            bad_names.add(name)
            continue
        if (it.get("units", it.get("qty", 0)) or 0) < min_units:
            illiquid += 1
            continue  # too few trades -> price unreliable (typical in a dead/brand-new league)
        ex = it["ex"]
        tgroup[name] = "fragments" if it.get("group") in ("fragments",) else "default"
        if ex >= t_div:
            tiers["divine"].append(name)
        elif ex >= t_high:
            tiers["high"].append(name)
        elif ex >= t_mid:
            tiers["mid"].append(name)
    # uniques by base type: min price -> guaranteed tier, max price -> "maybe" highlight
    by_base = {}
    for u in d.get("uniques", {}).values():
        if (u.get("qty") or 0) < min_units or (div and u["ex"] > 2000 * div):
            continue  # ignore illiquid / obviously broken outliers
        b = u.get("base")
        if b and valid_bases and b not in valid_bases:
            bad_unique_bases.add(b)
            continue
        if not b:
            continue
        by_base.setdefault(b, []).append(u["ex"])
    u_div, u_high, u_maybe = [], [], []
    for b, ps in by_base.items():
        lo, hi = min(ps), max(ps)
        if lo >= t_div:
            u_div.append(b)
        elif lo >= t_high:
            u_high.append(b)
        elif hi >= t_high:
            u_maybe.append(b)
    for k in tiers:
        tiers[k].sort()
    blocks = [MARK_BEGIN,
              "# Generated %s | League: %s | 1 Divine = %s Ex | Sources: %s" % (
                  time.strftime("%Y-%m-%d %H:%M"), d.get("league"), round(div, 1) if div else "?", "; ".join(d.get("sources", []))),
              "# Tiers: Divine >= %.0f Ex, High >= %.0f Ex, Mid >= %.0f Ex. Edit thresholds in the dashboard." % (
                  t_div if div else 0, t_high, t_mid), ""]
    blocks.append("# Style: FilterBlade/NeverSink tier themes learned from %s" % (os.path.basename(style_src) if style_src else "built-in defaults"))
    blocks.append("")
    count = 0
    for tier in ("divine", "high", "mid"):
        for grp in ("default", "fragments"):
            names = [n for n in tiers[tier] if tgroup.get(n, "default") == grp]
            tid = TIER_THEME[tier][grp]
            for chunk in _chunks(names):
                blocks += ["# %s %s (%d) — theme !%s" % (TIER_LABEL[tier], "fragments" if grp == "fragments" else "currency-like", len(chunk), tid),
                           "Show", "    BaseType == " + _q(chunk)]
                blocks += ["    " + st for st in theme[tid]] + [""]
                count += len(chunk)
    for label, lst, sty in (("S / T1 uniques (every unique on these bases >= Divine)", u_div, "uniq_divine"),
                            ("A / T2 uniques (every unique on these bases >= High Exalt)", u_high, "uniq_high"),
                            ("Multi-base uniques (at least one unique >= High)", u_maybe, "uniq_maybe")):
        tid = UNIQUE_THEME[sty]
        for chunk in _chunks(sorted(lst)):
            blocks += ["# %s — theme !%s" % (label, tid), "Show", "    Rarity Unique", "    BaseType == " + _q(chunk)]
            blocks += ["    " + st for st in theme[tid]] + [""]
            count += len(chunk)
    wmin = int(cfg.get("filter_waystone_min_tier", 15) or 0)
    if wmin:
        ws = [(16, None, "maps_specialb")]
        if wmin <= 15:
            ws.append((15, 15, "maps_regularhighest"))
        if wmin <= 14:
            ws.append((wmin, 14, "maps_regularhigh"))
        for lo, hi, tid in ws:
            blocks += ["# Waystones T%d%s — theme !%s" % (lo, ("-%d" % hi) if hi and hi != lo else ("+" if not hi else ""), tid),
                       "Show", '    Class == "Waystones"', "    WaystoneTier >= %d" % lo] + (["    WaystoneTier <= %d" % hi] if hi else [])
            blocks += ["    " + st for st in theme[tid]] + [""]
    blocks.append(MARK_END)
    stats = {"divine": len(tiers["divine"]), "high": len(tiers["high"]), "mid": len(tiers["mid"]),
             "u_div": len(u_div), "u_high": len(u_high), "u_maybe": len(u_maybe), "skipped_invalid": skipped, "skipped_illiquid": illiquid,
             "invalid_bases": sorted(bad_names | bad_unique_bases),
             "rules": count, "style_source": style_src}
    return "\n".join(blocks) + "\n", stats


# ---------------------------------------------------------------------------------------------------------
# v1.3.3: BaseType validation.
# ---------------------------------------------------------------------------------------------------------
_BT_EXACT = re.compile(r"^(\s*BaseType\s*(?:==|=)\s*)(.*)$", re.I)
_QUOTED = re.compile(r'"([^"]*)"')


def _split_comment(line):
    """Split a filter line into (code, comment) -- '#' inside quotes is not a comment."""
    inq = False
    for i, ch in enumerate(line):
        if ch == '"':
            inq = not inq
        elif ch == "#" and not inq:
            return line[:i], line[i:]
    return line, ""


def sanitize_basetypes(text, known, where="base filter"):
    """Remove exact-match BaseType (== / =) names that are not in `known` from a copied base filter.
    Partial matches (BaseType "abc" without ==) are substring matches and are left alone.
    If a block loses its only condition, it is disabled (commented out) instead of matching everything.
    Returns (new_text, removed_names_sorted, disabled_blocks)."""
    if not known:
        return text, [], 0
    lines = text.split("\n")
    removed = set()
    disabled = 0
    # block ranges: a block starts at a Show/Hide/Minimal line
    starts = [i for i, l in enumerate(lines) if re.match(r"\s*(Show|Hide|Minimal)\b", l)]
    block_of = {}
    for bi, st in enumerate(starts):
        en = starts[bi + 1] if bi + 1 < len(starts) else len(lines)
        for k in range(st, en):
            block_of[k] = (st, en)
    touched = set()
    for i, raw in enumerate(lines):
        code, comment = _split_comment(raw.rstrip("\r"))
        m = _BT_EXACT.match(code)
        if not m:
            continue
        names = _QUOTED.findall(m.group(2))
        bad = [n for n in names if n not in known]
        if not bad:
            continue
        removed.update(bad)
        keep = [n for n in names if n in known]
        nl = "\r" if raw.endswith("\r") else ""
        if keep:
            lines[i] = m.group(1) + " ".join('"%s"' % n for n in keep) + (" " + comment if comment else "") + nl
        else:
            lines[i] = "#" + code + (" " + comment if comment else "") + "  # PoE2Companion: bo BaseType khong con ton tai" + nl
            if i in block_of:
                touched.add(block_of[i])
    for st, en in sorted(touched):
        conds = 0
        for k in range(st + 1, en):
            code = _split_comment(lines[k].rstrip("\r"))[0].strip()
            if code and not code.split()[0].startswith("Set") and not code.split()[0].startswith("Play") \
                    and not code.split()[0].startswith("MinimapIcon") and code.split()[0] != "DisableDropSound" \
                    and code.split()[0] not in ("CustomAlertSound", "EnableDropSound"):
                conds += 1
        if conds == 0:
            for k in range(st, en):
                if lines[k].strip() and not lines[k].lstrip().startswith("#"):
                    lines[k] = "#" + lines[k]
            disabled += 1
    if removed:
        log.warning("Filter: %s — bỏ %d BaseType không hợp lệ: %s%s", where, len(removed), ", ".join(sorted(removed)[:30]),
                    (" (vô hiệu %d block)" % disabled) if disabled else "")
    return "\n".join(lines), sorted(removed), disabled


def check_basetypes(text, valid, known=None):
    """Verify every exact BaseType name in the final output. Dynamic section: must be in `valid` (trade2 types).
    Base copy: must be in `known` (trade2 + RePoE) when available. Returns list of (line_no, name, section)."""
    bad = []
    in_dyn = False
    for i, raw in enumerate(text.split("\n"), 1):
        if MARK_BEGIN in raw:
            in_dyn = True
        code = _split_comment(raw.rstrip("\r"))[0]
        m = _BT_EXACT.match(code)
        if m:
            allowed = valid if in_dyn else known
            if allowed:
                for n in _QUOTED.findall(m.group(2)):
                    if n not in allowed:
                        bad.append((i, n, "dynamic" if in_dyn else "base"))
        if MARK_END in raw:
            in_dyn = False
    return bad


def generate(prices, cfg, valid_bases, remembered_base=None, base_known=None):
    out_dir = filter_dir(cfg)
    if not os.path.isdir(out_dir):
        raise RuntimeError("Không thấy thư mục filter: %s" % out_dir)
    if not prices.data.get("items"):
        raise RuntimeError("Chưa có dữ liệu giá — bấm 'Cập nhật giá' trước")
    base_path = resolve_base(cfg, remembered_base)
    theme, style_src, used = get_theme(cfg, base_path)
    if not valid_bases:
        raise RuntimeError("Chưa có danh sách base type hợp lệ (trade2/RePoE) — không tạo filter để tránh BaseType sai")
    rules, stats = build_rules(prices, cfg, valid_bases, theme, style_src)
    stats["themes_learned"] = len(used)
    if stats.get("invalid_bases"):
        log.warning("Filter: bỏ %d BaseType không có trong danh sách trade2 của GGG: %s", len(stats["invalid_bases"]),
                    ", ".join(stats["invalid_bases"]))
    base_txt = ""
    if base_path:
        with open(base_path, encoding="utf-8-sig", errors="replace") as f:
            base_txt = f.read()
        # if base is an old copy of ours, strip previous dynamic block
        if MARK_BEGIN in base_txt and MARK_END in base_txt:
            a = base_txt.index(MARK_BEGIN)
            b = base_txt.index(MARK_END) + len(MARK_END)
            base_txt = base_txt[:a] + base_txt[b:]
        base_txt, base_removed, base_disabled = sanitize_basetypes(base_txt, base_known, os.path.basename(base_path))
        stats["base_removed"] = base_removed
        stats["base_disabled_blocks"] = base_disabled
    header = ("# PoE2Companion_Dynamic.filter — tự sinh bởi PoE2 Companion. ĐỪNG sửa tay (sẽ bị ghi đè).\n"
              "# Base filter: %s (file gốc KHÔNG bị sửa)\n\n" % (base_path or "(không có — chỉ có rule giá; item khác hiện theo mặc định)"))
    content = header + rules + "\n" + base_txt
    out = os.path.join(out_dir, OUT_NAME)
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\r\n") as f:
        f.write(content)
    os.replace(tmp, out)
    stats["remaining_invalid"] = check_basetypes(content, valid_bases, base_known)
    if stats["remaining_invalid"]:
        log.warning("Filter: vẫn còn BaseType không hợp lệ: %s", stats["remaining_invalid"][:20])
    stats.update({"path": out, "base": base_path, "bytes": len(content.encode("utf-8")), "time": time.time()})
    log.info("Filter đã ghi: %s (%d rule giá, base=%s)", out, stats["rules"], base_path)
    return stats


_COLORS = {"Red", "Green", "Blue", "Brown", "White", "Yellow", "Cyan", "Grey", "Orange", "Pink", "Purple"}
_SHAPES = {"Circle", "Diamond", "Hexagon", "Square", "Star", "Triangle", "Cross", "Moon", "Raindrop", "Kite", "Pentagon", "UpsideDownHouse"}


def validate_syntax(path):
    """Syntax check of our generated block: keywords, quotes, colour ranges, sound ids/volume, beam & minimap values."""
    ok_kw = {"Show", "Hide", "Minimal", "Continue", "BaseType", "Class", "Rarity", "SetFontSize", "SetTextColor", "SetBorderColor",
             "SetBackgroundColor", "PlayAlertSound", "PlayEffect", "MinimapIcon", "WaystoneTier", "StackSize", "AreaLevel"}
    errors = []
    with open(path, encoding="utf-8") as f:
        txt = f.read()
    a, b = txt.index(MARK_BEGIN), txt.index(MARK_END)
    for i, line in enumerate(txt[a:b].splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split()
        kw = parts[0]
        if kw not in ok_kw:
            errors.append("line %d: unknown keyword %s" % (i, kw))
        if s.count('"') % 2:
            errors.append("line %d: unbalanced quotes" % i)
        try:
            if kw in ("SetTextColor", "SetBorderColor", "SetBackgroundColor"):
                v = [int(x) for x in parts[1:]]
                if len(v) not in (3, 4) or any(not 0 <= x <= 255 for x in v):
                    errors.append("line %d: bad colour %s" % (i, s))
            elif kw == "SetFontSize":
                if not 1 <= int(parts[1]) <= 45:
                    errors.append("line %d: font size out of range" % i)
            elif kw == "PlayAlertSound":
                if not 1 <= int(parts[1]) <= 16 or (len(parts) > 2 and not 0 <= int(parts[2]) <= 300):
                    errors.append("line %d: bad alert sound %s" % (i, s))
            elif kw == "PlayEffect":
                if parts[1] not in _COLORS or (len(parts) > 2 and parts[2] != "Temp"):
                    errors.append("line %d: bad beam %s" % (i, s))
            elif kw == "MinimapIcon":
                if int(parts[1]) not in (0, 1, 2) or parts[2] not in _COLORS or parts[3] not in _SHAPES:
                    errors.append("line %d: bad minimap icon %s" % (i, s))
        except (ValueError, IndexError):
            errors.append("line %d: malformed %s" % (i, s))
    return errors
