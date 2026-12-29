"""Local dashboard on 127.0.0.1:7920 (stdlib http.server, no external deps)."""
import json, os, threading, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from common import check_limits, log, ring, VERSION, ROOT
from winutil import check_hotkeys

MAX_BODY = 1_000_000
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
            if not 0 < n <= MAX_BODY:
                raise ValueError("Dữ liệu gửi lên quá lớn")
            b = json.loads(self.rfile.read(n).decode("utf-8"))
            if not isinstance(b, dict):
                raise ValueError("Dữ liệu gửi lên không hợp lệ")
            return b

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
                    return self._send(200, {"config": cfg})
                if u.path == "/api/prices":
                    return self._send(200, {"summary": app.prices.summary(),
                                            "rows": app.prices.search(q.get("q", ""), q.get("group", ""), int(q.get("limit", 400)))})
                if u.path == "/api/guide":
                    return self._send(200, {"data": app.guide.data, "done": app.store.state.get("rewards_done", {}),
                                            "zone": app.zone_state, "session": app.session_info(),
                                            "unknown_zones": app.store.state.get("unknown_zones", [])[-30:],
                                            "history": app.zone_history[-20:]})
                if u.path == "/api/debug/threads":
                    import sys, traceback, threading as th
                    names = {t.ident: t.name for t in th.enumerate()}
                    out = {names.get(i, str(i)): "".join(traceback.format_stack(f)[-6:]) for i, f in sys._current_frames().items()}
                    return self._send(200, out)
                if u.path == "/api/flipping":
                    return self._send(200, app.flipper.payload())
                if u.path == "/api/update/status":
                    return self._send(200, app.updater.status())
                if u.path == "/api/datasync":
                    return self._send(200, app.datasync.status())
                if u.path == "/api/runeshape":
                    return self._send(200, app.runeshape.status() if app.runeshape else {"enabled": False, "state": "off"})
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
                    allowed = {"league", "client_txt", "price_interval_min", "runeshape_overlay", "runeshape_text_pct", "waystone_avoid", "hotkeys", "guide_width",
                               "flip", "flip_league", "flip_watchlist", "unique_ref_league"}
                    patch = {k: v for k, v in b.items() if k in allowed}
                    if "runeshape_overlay" in patch:
                        patch["runeshape_overlay"] = bool(patch["runeshape_overlay"])
                    check_limits(patch)
                    keys = {**app.store.config["hotkeys"], **patch.get("hotkeys", {})}
                    new_keys = keys != app.store.config["hotkeys"]
                    if new_keys:
                        check_hotkeys(keys)
                    app.store.update_config(patch)
                    if new_keys and app.hotkeys:
                        app.hotkeys.change(app.store.config["hotkeys"])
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
                    check_limits(patch)
                    app.store.update_config(patch)
                    log.info("Đã lưu cài đặt cập nhật: %s", ", ".join(k for k in patch if k != "github_token") + (" github_token" if "github_token" in patch else ""))
                    return self._send(200, {"ok": True, "status": app.updater.status()})
                if u.path == "/api/datasync/run":
                    app.datasync.run_all()
                    return self._send(200, {"ok": True, "started": True})
                if u.path == "/api/prices/refresh":
                    app.refresh_prices()
                    return self._send(200, {"ok": True, "started": True})
                if u.path == "/api/flipping/refresh":
                    app.refresh_flipping()
                    return self._send(200, {"ok": True, "started": True})
                if u.path == "/api/flipping/recalc":
                    if b.get("flip"):
                        check_limits({"flip": b["flip"]})
                        app.store.update_config({"flip": b["flip"]})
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
            except (ValueError, KeyError) as e:      # bad input, not a fault of the app: tell the user, no traceback
                msg = "Thiếu dữ liệu: %s" % e if isinstance(e, KeyError) else str(e)
                log.warning("POST %s: %s", u.path, msg)
                return self._send(400, {"ok": False, "error": msg})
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
        "zone": app.zone_state,
        "session": app.session_info(),
        "client_txt": app.client_txt_path(), "watcher": w.status if w else "off",
        "watcher_lines": w.lines_seen if w else 0,
        "hotkeys": app.store.config["hotkeys"],
        "hotkeys_failed": hk.conflicts() if hk else [], "hotkeys_registered": hk.registered() if hk else [],
        "runeshape": app.runeshape.status() if app.runeshape else {"enabled": False, "state": "off"},
        "guide_visible": bool(app.hud and app.hud.visible),
        "update": {k: v for k, v in app.updater.status().items() if k in ("current", "latest", "available", "checked_at", "error", "phase", "mode", "notes", "auto_apply")},
        "datasync": app.datasync.status(),
        "flip": {k: app.flipper.result.get(k) for k in ("updated", "hour", "div_ex", "error", "league")},
        "flip_alerts": [w for w in app.flipper.watchlist() if w["hit"]],
        "logs": ring.tail(80),
    }
