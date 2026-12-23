"""Local dashboard on 127.0.0.1:7920 (stdlib http.server, no external deps)."""
import json, os, threading, time, copy
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from common import log, ring, VERSION, ROOT
from presets import STATS, PRESET_PROFILES, ALL_WEAPON_CLASSES

HTML_PATH = os.path.join(ROOT, "app", "dashboard.html")


def start_server(app, port):
    class H(BaseHTTPRequestHandler):
        server_version = "PoE2Companion/" + VERSION

        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            data = body if isinstance(body, bytes) else (json.dumps(body, ensure_ascii=False, default=str).encode("utf-8")
                                                          if not isinstance(body, str) else body.encode("utf-8"))
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if not n:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))

        def _local_only(self):
            host = (self.headers.get("Host") or "").split(":")[0]
            return host in ("127.0.0.1", "localhost")

        def do_GET(self):
            if not self._local_only():
                return self._send(403, {"error": "forbidden"})
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            try:
                if u.path in ("/", "/index.html"):
                    with open(HTML_PATH, encoding="utf-8") as f:
                        return self._send(200, f.read(), "text/html; charset=utf-8")
                if u.path == "/api/state":
                    return self._send(200, state(app))
                if u.path == "/api/config":
                    cfg = dict(app.store.config)
                    cfg["github_token"] = ("***" + str(cfg.get("github_token"))[-4:]) if cfg.get("github_token") else ""
                    return self._send(200, {"config": cfg, "stats": {k: v[0] for k, v in STATS.items()},
                                            "presets": list(PRESET_PROFILES), "weapon_classes": ALL_WEAPON_CLASSES})
                if u.path == "/api/prices":
                    return self._send(200, {"summary": app.prices.summary(),
                                            "rows": app.prices.search(q.get("q", ""), q.get("group", ""), int(q.get("limit", 400)))})
                if u.path == "/api/filters":
                    import filtergen
                    sel = filtergen.selected_ingame_filter(app.store.config)
                    return self._send(200, {"files": filtergen.list_filters(app.store.config), "ingame": sel,
                                            "base_resolved": filtergen.resolve_base(app.store.config, app.store.state.get("last_base_filter")),
                                            "dir": filtergen.filter_dir(app.store.config), "status": app.filter_status})
                if u.path == "/api/filter/preview":
                    import filtergen
                    txt, st = filtergen.build_rules(app.prices, app.store.config, app.prices.filter_base_sets()[0])
                    return self._send(200, {"text": txt, "stats": st})
                if u.path == "/api/guide":
                    return self._send(200, {"data": app.guide.data, "done": app.store.state.get("rewards_done", {}),
                                            "zone": app.zone_state, "session": app.map_session,
                                            "unknown_zones": app.store.state.get("unknown_zones", [])[-30:],
                                            "history": app.zone_history[-20:]})
                if u.path == "/api/debug/threads":
                    import sys, traceback, threading as th
                    names = {t.ident: t.name for t in th.enumerate()}
                    out = {names.get(i, str(i)): "".join(traceback.format_stack(f)[-6:]) for i, f in sys._current_frames().items()}
                    return self._send(200, out)
                if u.path == "/api/flipping":
                    return self._send(200, app.flipper.payload())
                if u.path == "/api/filter/theme":
                    import filtergen
                    return self._send(200, filtergen.theme_info(app.store.config, app.store.state.get("last_base_filter")))
                if u.path == "/api/update/status":
                    return self._send(200, app.updater.status())
                if u.path == "/api/datasync":
                    return self._send(200, app.datasync.status())
                if u.path in ("/api/expedition", "/api/runeshape"):
                    return self._send(200, app.runeshape.status() if app.runeshape else {"enabled": False, "state": "off"})
                if u.path == "/api/last_eval":
                    return self._send(200, {"eval": app.last_eval})
                return self._send(404, {"error": "not found"})
            except Exception as e:
                log.exception("GET %s", u.path)
                return self._send(500, {"error": str(e)})

        def do_POST(self):
            if not self._local_only():
                return self._send(403, {"error": "forbidden"})
            # another web page must not drive the app (it could repoint the updater): same origin + JSON only
            origin = self.headers.get("Origin")
            if origin and origin != "http://" + self.headers["Host"]:
                return self._send(403, {"error": "forbidden"})
            if self.headers.get_content_type() != "application/json":
                return self._send(415, {"error": "Content-Type must be application/json"})
            u = urlparse(self.path)
            try:
                b = self._body()
                if u.path == "/api/config":
                    allowed = {"league", "client_txt", "filter_dir", "base_filter", "filter_auto_update", "filter_interval_min",
                               "price_interval_min", "runeshape_rpc",
                               "thresholds", "filter_waystone_min_tier", "filter_min_trades", "waystone_avoid", "hotkeys", "guide_width",
                               "style_filter", "flip", "flip_league", "flip_watchlist", "unique_ref_league"}
                    patch = {k: v for k, v in b.items() if k in allowed}
                    if isinstance(patch.get("hotkeys"), dict):
                        patch["hotkeys"].pop("evaluate", None)      # v1.4.0: Ctrl+D price check removed
                    if "runeshape_rpc" in patch:
                        patch["runeshape_rpc"] = bool(patch["runeshape_rpc"])
                    app.store.update_config(patch)
                    if "runeshape_rpc" in patch and app.runeshape:
                        app.runeshape.wake()
                    if b.get("runeshape_league") and app.runeshape:
                        app.runeshape.set_league(str(b["runeshape_league"]).strip())
                    if "client_txt" in patch:
                        app._detected = None
                    log.info("Đã lưu cài đặt: %s", ", ".join(patch))
                    return self._send(200, {"ok": True, "config": {**app.store.config, "github_token": "***" if app.store.config.get("github_token") else ""}})
                if u.path == "/api/update/check":
                    return self._send(200, app.updater.check())
                if u.path == "/api/update/apply":
                    r = app.updater.apply(force=bool(b.get("force")))
                    r["status"] = app.updater.status()
                    return self._send(200, r)
                if u.path == "/api/update/config":
                    ok_keys = {"auto_check_update", "auto_apply_update", "update_check_interval_h", "update_repo", "update_branch",
                               "github_token", "league_auto_switch", "league_check_interval_h", "gold_fees_auto_update",
                               "gold_fees_interval_h"}
                    patch = {k: v for k, v in b.items() if k in ok_keys}
                    if patch.get("github_token", None) is not None and str(patch["github_token"]).startswith("***"):
                        patch.pop("github_token")      # masked echo from the UI = unchanged
                    app.store.update_config(patch)
                    log.info("Đã lưu cài đặt cập nhật: %s", ", ".join(k for k in patch if k != "github_token") + (" github_token" if "github_token" in patch else ""))
                    return self._send(200, {"ok": True, "status": app.updater.status()})
                if u.path == "/api/datasync/run":
                    app.datasync.run_all()
                    return self._send(200, {"ok": True, "started": True})
                if u.path == "/api/profile/save":
                    key = b.get("key") or "custom"
                    prof = b["profile"]
                    prof["weights"] = {k: float(v) for k, v in prof.get("weights", {}).items() if k in STATS and float(v) > 0}
                    prof["minimums"] = {k: float(v) for k, v in prof.get("minimums", {}).items() if k in STATS and v not in ("", None)}
                    prof["wear_score"] = float(prof.get("wear_score", 45))
                    profs = copy.deepcopy(app.store.config["profiles"])
                    profs[key] = prof
                    app.store.config["profiles"] = profs
                    app.store.config["active_profile"] = key
                    app.store.save_config()
                    log.info("Đã lưu build profile '%s'", prof.get("name"))
                    return self._send(200, {"ok": True})
                if u.path == "/api/profile/activate":
                    if b.get("key") in app.store.config["profiles"]:
                        app.store.config["active_profile"] = b["key"]
                        app.store.save_config()
                        log.info("Profile đang dùng: %s", app.store.profile()["name"])
                    return self._send(200, {"ok": True})
                if u.path == "/api/profile/reset":
                    k = b.get("key")
                    if k in PRESET_PROFILES:
                        app.store.config["profiles"][k] = copy.deepcopy(PRESET_PROFILES[k])
                        app.store.save_config()
                    return self._send(200, {"ok": True})
                if u.path == "/api/profile/delete":
                    k = b.get("key")
                    if k in app.store.config["profiles"] and k not in PRESET_PROFILES:
                        del app.store.config["profiles"][k]
                        if app.store.config["active_profile"] == k:
                            app.store.config["active_profile"] = next(iter(PRESET_PROFILES))
                        app.store.save_config()
                    return self._send(200, {"ok": True})
                if u.path == "/api/evaluate":
                    res = app.evaluate_text(b.get("text", ""), show=bool(b.get("show")))
                    return self._send(200, {"eval": res})
                if u.path == "/api/equip":
                    return self._send(200, {"ok": app.set_equipped_from_last(), "equipped": app.store.state.get("equipped")})
                if u.path == "/api/equip/clear":
                    app.store.state["equipped"] = {}
                    app.store.save_state()
                    return self._send(200, {"ok": True})
                if u.path == "/api/prices/refresh":
                    app.refresh_prices(then_filter=bool(b.get("filter", False)))
                    return self._send(200, {"ok": True, "started": True})
                if u.path == "/api/filter/generate":
                    return self._send(200, app.generate_filter())
                if u.path == "/api/flipping/refresh":
                    app.refresh_flipping()
                    return self._send(200, {"ok": True, "started": True})
                if u.path == "/api/flipping/recalc":
                    app.flipper.store.update_config({"flip": b.get("flip", {})}) if b.get("flip") else None
                    if app.flipper.snaps:
                        res = app.flipper.analyze(app.flipper.league())
                        with app.flipper.lock:
                            app.flipper.result = res
                    return self._send(200, app.flipper.payload())
                if u.path == "/api/flipping/watch":
                    wl = list(app.store.config.get("flip_watchlist") or [])
                    if b.get("remove") is not None:
                        i = int(b["remove"])
                        if 0 <= i < len(wl):
                            wl.pop(i)
                    elif b.get("name"):
                        wl.append({"name": str(b["name"]).strip(), "target": float(b.get("target") or 0),
                                   "unit": "div" if b.get("unit") == "div" else "ex", "dir": ">=" if b.get("dir") == ">=" else "<="})
                    app.store.config["flip_watchlist"] = wl
                    app.store.save_config()
                    app.flipper.check_watchlist()
                    return self._send(200, {"ok": True, "watchlist": app.flipper.watchlist()})
                if u.path == "/api/guide/toggle":
                    app.toggle_reward(b["id"], b.get("value"))
                    return self._send(200, {"ok": True})
                if u.path == "/api/guide/reset_rewards":
                    app.store.state["rewards_done"] = {}
                    app.store.save_state()
                    app.ui(app.hud.render)
                    return self._send(200, {"ok": True})
                if u.path == "/api/overlay/guide":
                    app.ui(app.hud.toggle)
                    return self._send(200, {"ok": True})
                if u.path == "/api/session/reset":
                    app.reset_session()
                    return self._send(200, {"ok": True})
                if u.path == "/api/zone/simulate":
                    # testing helper: feed a fake Client.txt line through the real parser
                    app.watcher.process_line(b.get("line", ""))
                    return self._send(200, {"ok": True, "zone": app.zone_state})
                if u.path == "/api/guide/reload":
                    app.guide.reload()
                    app.ui(app.hud.render)
                    return self._send(200, {"ok": True})
                if u.path == "/api/quit":
                    app.ui(app.quit)
                    return self._send(200, {"ok": True})
                return self._send(404, {"error": "not found"})
            except Exception as e:
                log.exception("POST %s", u.path)
                return self._send(500, {"error": str(e)})

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True, name="WebServer").start()
    log.info("Dashboard: http://127.0.0.1:%d", port)
    return srv


def state(app):
    w = app.watcher
    hk = app.hotkeys
    return {
        "version": VERSION, "time": time.time(),
        "prices": app.prices.summary(),
        "filter": app.filter_status,
        "zone": app.zone_state,
        "session": {k: v for k, v in app.map_session.items() if k != "seen"},
        "client_txt": app.client_txt_path(), "watcher": w.status if w else "off",
        "watcher_lines": w.lines_seen if w else 0,
        "hotkeys": {k: v for k, v in (app.store.config.get("hotkeys") or {}).items() if k != "evaluate"},
        "hotkeys_failed": hk.failed if hk else [], "hotkeys_registered": hk.registered() if hk else [],
        "profile": app.store.profile()["name"], "active_profile": app.store.config.get("active_profile"),
        "runeshape": app.runeshape.status() if app.runeshape else {"enabled": bool(app.store.config.get("runeshape_rpc", True)), "state": "off"},
        "guide_visible": bool(app.hud and app.hud.visible),
        "last_eval": app.last_eval, "equipped": app.store.state.get("equipped", {}),
        "update": {k: v for k, v in app.updater.status().items() if k in ("current", "latest", "available", "checked_at", "error", "phase", "mode", "notes", "auto_apply")},
        "datasync": app.datasync.status(),
        "flip": {k: app.flipper.result.get(k) for k in ("updated", "hour", "div_ex", "error", "league")},
        "flip_alerts": [w for w in app.flipper.watchlist() if w["hit"]],
        "logs": ring.tail(80),
    }
