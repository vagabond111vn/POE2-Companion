"""Client.txt tailer + zone guide lookup."""
import os, re, json, threading, glob
from common import DATA_DIR, log

ENTER_RE = re.compile(r"\] : You have entered (.+?)\.?\s*$")
SCENE_RE = re.compile(r"\[SCENE\] Set Source \[(.+?)\]\s*$")
GEN_RE = re.compile(r'Generating level (\d+) area "([^"]+)"(?: with seed (\d+))?')

SCREEN_RE = re.compile(r"^(?:Atlas|Act \d+)$")      # world map / atlas screens: logged like a zone, but the player has not moved
ACT_RE = re.compile(r"^G(\d+)_", re.I)              # campaign area ids: G1_2, G5_town, ...

CANDIDATES = [
    r"C:\Program Files (x86)\Grinding Gear Games\Path of Exile 2\logs\Client.txt",
    r"C:\Program Files\Grinding Gear Games\Path of Exile 2\logs\Client.txt",
    r"C:\Program Files (x86)\Steam\steamapps\common\Path of Exile 2\logs\Client.txt",
]


def _steam_libraries():
    libs = []
    try:
        import winreg
        for hive, key in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                          (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam")):
            try:
                with winreg.OpenKey(hive, key) as k:
                    for name in ("SteamPath", "InstallPath"):
                        try:
                            libs.append(winreg.QueryValueEx(k, name)[0])
                        except OSError:
                            pass
            except OSError:
                pass
    except ImportError:
        pass
    out = []
    for lib in libs:
        vdf = os.path.join(lib, "steamapps", "libraryfolders.vdf")
        out.append(lib)
        try:
            with open(vdf, encoding="utf-8", errors="ignore") as f:
                out += [p.replace("\\\\", "\\") for p in re.findall(r'"path"\s+"([^"]+)"', f.read())]
        except OSError:
            pass
    return list(dict.fromkeys(out))


def detect_client_txt():
    found = []
    for c in CANDIDATES:
        if os.path.isfile(c):
            found.append(c)
    for lib in _steam_libraries():
        c = os.path.join(lib, "steamapps", "common", "Path of Exile 2", "logs", "Client.txt")
        if os.path.isfile(c):
            found.append(c)
    for drive in "CDEFGH":
        for pat in (r"%s:\Games\*\logs\Client.txt", r"%s:\*\Path of Exile 2\logs\Client.txt",
                    r"%s:\*\*\Path of Exile 2\logs\Client.txt", r"%s:\SteamLibrary\steamapps\common\Path of Exile 2\logs\Client.txt"):
            for c in glob.glob(pat % drive):
                d = os.path.dirname(os.path.dirname(c))
                # PoE2 install has PathOfExile.exe next to logs; skip PoE1 by folder name heuristics
                if os.path.isfile(os.path.join(d, "PathOfExile.exe")) or os.path.isfile(os.path.join(d, "PathOfExile_x64.exe")):
                    if "poe2" in d.lower().replace(" ", "") or "exile 2" in d.lower() or "exile2" in d.lower():
                        found.append(c)
    found = list(dict.fromkeys(found))
    found.sort(key=lambda p: -os.path.getmtime(p))
    return found


class Guide:
    def __init__(self):
        self.reload()

    def reload(self):
        with open(os.path.join(DATA_DIR, "zones.json"), encoding="utf-8") as f:
            self.data = json.load(f)
        self.by_name = {}
        self.towns = set()
        for a in self.data["acts"]:
            if a.get("town"):
                self.towns.add(a["town"].lower())
            for z in a["zones"]:
                self.by_name[z["name"].lower()] = (a, z)

    def lookup(self, zone):
        k = (zone or "").lower().strip()
        if k in self.by_name:
            return self.by_name[k]
        if k.startswith("the ") and k[4:] in self.by_name:
            return self.by_name[k[4:]]
        if ("the " + k) in self.by_name:
            return self.by_name["the " + k]
        return None

    def all_rewards(self):
        out = []
        for a in self.data["acts"]:
            for z in a["zones"]:
                for r in z["rewards"]:
                    out.append({"act": a["act"], "zone": z["name"], **r})
        return out


def classify(zone, area_id, level, guide):
    """-> 'campaign' | 'town' | 'hideout' | 'map' | 'unknown'"""
    aid = (area_id or "")
    zl = (zone or "").lower()
    if "hideout" in zl or aid.lower().startswith("hideout"):
        return "hideout"
    if aid.lower().endswith("_town"):
        return "town"
    if aid.lower().startswith("map") or aid.lower().startswith("g_endgame") or "tower" in aid.lower():
        return "map"
    if aid and level and level >= 65:
        return "map"        # endgame version of a campaign area (e.g. The Trial of Chaos, id G3_10, level 80)
    hit = guide.lookup(zone)
    if hit:
        a, z = hit
        return "town" if z["name"].lower() == (a.get("town") or "").lower() else "campaign"
    if zl in guide.towns:
        return "town"
    if level and level >= 65:
        return "map"
    return "campaign" if aid else "unknown"


def act_of(area_id):
    m = ACT_RE.match(area_id or "")
    return "Act " + m.group(1) if m else None


class ClientWatcher(threading.Thread):
    """Tails Client.txt; calls on_zone(zone, area_id, level, seed) when the player changes area."""
    def __init__(self, get_path, on_zone):
        super().__init__(daemon=True, name="ClientWatcher")
        self.get_path = get_path
        self.on_zone = on_zone
        self.path = None
        self.pos = 0
        self.stop_evt = threading.Event()
        self.status = "init"
        self.pending_gen = None
        self.last_zone = None
        self.gens = {}          # zone name -> (level, area id, seed): going back to an open instance logs no "Generating level"
        self.lines_seen = 0

    def _open_at_end(self, path):
        self.path = path
        try:
            self.pos = os.path.getsize(path)
            self._prime_last_zone()
            self.status = "watching"
            log.info("Đang theo dõi Client.txt: %s", path)
        except OSError as e:
            self.status = "error: %s" % e

    def _prime_last_zone(self):
        """Read the tail once to know the current zone on startup."""
        try:
            with open(self.path, "rb") as f:
                f.seek(max(0, self.pos - 400_000))
                tail = f.read().decode("utf-8", errors="ignore").splitlines()
            last = None
            gen = None
            for l in tail:
                g = GEN_RE.search(l)
                if g:
                    gen = (int(g.group(1)), g.group(2), g.group(3)); continue
                z = self._zone_from_line(l)
                if z:
                    if last and z == last[0] and gen is None:
                        continue
                    last = (z, self._gen_for(z, gen))
                    gen = None
            if last:
                z, gen = last
                self.last_zone = z
                self.on_zone(z, gen[1] if gen else None, gen[0] if gen else None, gen[2] if gen else None, initial=True)
        except Exception as e:
            log.warning("Không đọc được tail Client.txt: %s", e)

    @staticmethod
    def _zone_from_line(l):
        m = SCENE_RE.search(l)
        if m:
            z = m.group(1).strip()
            return None if z in ("(null)", "(unknown)", "") or SCREEN_RE.match(z) else z
        m = ENTER_RE.search(l)
        if m:
            return m.group(1).strip()
        return None

    def _gen_for(self, zone, gen):
        if gen:
            self.gens[zone] = gen
        return gen or self.gens.get(zone)

    def process_line(self, l):
        self.lines_seen += 1
        g = GEN_RE.search(l)
        if g:
            self.pending_gen = (int(g.group(1)), g.group(2), g.group(3))
            return
        z = self._zone_from_line(l)
        if z:
            gen = self.pending_gen
            self.pending_gen = None
            if z == self.last_zone and gen is None:
                return  # duplicate ("You have entered" + SCENE for the same load)
            self.last_zone = z
            gen = self._gen_for(z, gen)
            self.on_zone(z, gen[1] if gen else None, gen[0] if gen else None, gen[2] if gen else None)

    def run(self):
        buf = b""
        while not self.stop_evt.is_set():
            path = self.get_path()
            if not path or not os.path.isfile(path):
                self.status = "không tìm thấy Client.txt"
                self.stop_evt.wait(5)
                continue
            if path != self.path:
                self._open_at_end(path)
                buf = b""
            try:
                size = os.path.getsize(path)
                if size < self.pos:  # truncated / rotated
                    self.pos = 0
                if size > self.pos:
                    with open(path, "rb") as f:
                        f.seek(self.pos)
                        chunk = f.read(size - self.pos)
                    self.pos = size
                    buf += chunk
                    *lines, buf = buf.split(b"\n")
                    for raw in lines:
                        self.process_line(raw.decode("utf-8", errors="ignore").rstrip("\r"))
            except Exception as e:
                self.status = "error: %s" % e
                log.warning("Client.txt watcher: %s", e)
                self.stop_evt.wait(3)
            self.stop_evt.wait(0.4)
