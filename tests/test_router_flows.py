import io
import json
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

import core.security as S
import handlers.router_parts.updates as UPD
from api.qbittorrent import QBittorrentError
from core.auth import AuthManager
from core.magnet import build_magnet, short_magnet
from tests.helpers import bare_router, bencode, callback, consume, press, tmpdir

H = "0123456789abcdef0123456789abcdef01234567"


class _NoPanels:
    def __init__(self):
        self.hits = []

    def install(self, r):
        """Replace the button handlers of these kinds with a recording fake."""
        for kind in ("up", "us", "pf", "bk", "sv", "op", "om"):
            setattr(r, f"_cb_{kind}", lambda ctx: self.hits.append(":".join(ctx.parts)))


def _gate_router():
    d = tmpdir()
    cfg = d / "config.json"
    cfg.write_text(json.dumps({"telegram": {"bot_token": "1:a", "admin_ids": [7]}, "qbittorrent": {"url": "http://x"}}))
    r = bare_router(cfg)
    r._auth = AuthManager([7], [8])
    r.stub = _NoPanels()
    r.stub.install(r)
    r._pin = S.PinGuard("", 5, 3, 15)
    return r, cfg


class PinGateTests(unittest.TestCase):
    def test_full_pin_flow(self):
        r, cfg = _gate_router()
        say = lambda text: r._consume_pending_input(100, 7, 55, text)
        r.handle_update({"callback_query": callback("up:go")})
        self.assertEqual(r.stub.hits, ["up:go"])  # passes straight through without a PIN
        r.handle_update({"callback_query": callback("up:go", chat_type="supergroup")})
        self.assertEqual(r.stub.hits, ["up:go"])  # group chats are ignored
        r._handle_settings_callback("c", 100, 5, 7, ["cf", "pin", "set"])
        say("1234")                         # 4-digit PINs are no longer accepted for new PINs
        self.assertIn("6–12", r.updates[-1][1])
        say("432165")
        self.assertTrue(json.loads(cfg.read_text())["security"]["pin_hash"].startswith("pbkdf2"))
        r._pin._unlocked_until.clear()
        r.handle_update({"callback_query": callback("up:rbok")})
        self.assertEqual(r._pending_inputs[100]["field"], "pin")
        say("000000")
        self.assertIn("Kalan deneme", r.updates[-1][1])
        say("432165")
        self.assertEqual(r.stub.hits, ["up:go", "up:rbok"])  # the action runs again after the correct PIN
        r.handle_update({"callback_query": callback("sv:ac:restart:1")})
        self.assertEqual(r.stub.hits[-1], "sv:ac:restart:1")  # not asked again within the grace period
        r._pin._unlocked_until.clear()
        r.handle_update({"callback_query": callback("op:up")})
        for wrong in ("1", "2", "3"):
            say(wrong)
        self.assertIn("dakika", r.updates[-1][1])
        self.assertTrue(any("pin | locked" in ln for ln in r._audit.tail(20)))


class WatchdogInputTests(unittest.TestCase):
    def test_invalid_command_rejected(self):
        d = tmpdir()
        cfg = d / "config.json"; cfg.write_text("{}")
        r = bare_router(cfg)
        r._watchdog_restart_cmd = "/opt/etc/init.d/S89qbittorrent restart"
        r._qbt = type("Q", (), {"get_connection_info": lambda s: {"url": "u", "username": "a", "has_password": True, "verify_ssl": False}})()

        def put(v):
            r._pending_inputs[1] = {"user_id": 7, "field": "wd", "msg_id": 3, "meta": {}, "created_at": time.monotonic()}
            r._consume_pending_input(1, 7, 9, v)

        put("/opt/etc/init.d/S89qbittorrent restart; reboot")
        self.assertIn("Geçersiz watchdog", r.sent_msgs[-1][0])
        self.assertEqual(r._watchdog_restart_cmd, "/opt/etc/init.d/S89qbittorrent restart")
        put("off")
        self.assertEqual(r._watchdog_restart_cmd, "")


class UpdateTests(unittest.TestCase):
    def test_latest_version_uses_highest_tag(self):
        def fake(release, tags):
            def urlopen(req, timeout=10, context=None):
                if "releases/latest" in req.full_url:
                    if release is None:
                        raise urllib.error.HTTPError(req.full_url, 404, "nf", None, None)
                    body = {"tag_name": release}
                else:
                    body = [{"name": t} for t in tags]

                class C(io.BytesIO):
                    def __enter__(s): return s
                    def __exit__(s, *a): pass
                return C(json.dumps(body).encode())
            return urlopen

        r = bare_router()
        r._app_version = "2.7.0"; r._github_repo = "x/y"
        for rel, tags, exp in [("v2.6.0", ["v2.7.0", "v2.6.0"], "v2.7.0"), ("v2.6.0", ["v2.9.0", "v2.10.0", "x;rm"], "v2.10.0"), (None, ["v2.7.1"], "v2.7.1")]:
            with mock.patch.object(urllib.request, "urlopen", fake(rel, tags)):
                self.assertEqual(r._fetch_latest_github_version()[0], exp)

    def test_rollback_report_and_failure_watch(self):
        d = tmpdir()
        r = bare_router()

        class St(dict):
            def get(s, k, default=None): return dict.get(s, k, default)
            def set(s, k, v, durable=False): s[k] = v
        r._state = St(); r._app_version = "2.7.1"
        with mock.patch.object(UPD, "_UPDATE_RESULT_FILE", d / ".update_result.json"):
            r._state.set("pending_update_report", {"chat_id": 1, "from_version": "2.7.1", "started_at": time.time()})
            (d / ".update_result.json").write_text(json.dumps({"status": "rolled_back", "error": "v2.7.3 failed"}))
            r.send_pending_update_report(qbt_ver="5.0")
            self.assertIn("geri alındı", r.sent_msgs[-1][0])
            # v2.41.6 (A4): update report keyboard is now one row [Update · Home] with a direct up:ck button.
            self.assertIn("up:ck", json.dumps(r.sent_msgs[-1][1]))
            r._state.set("pending_update_report", {"chat_id": 1})
            (d / ".update_result.json").write_text(json.dumps({"status": "failed", "error": "Tag not found"}))
            with mock.patch.object(UPD.time, "sleep", lambda s: None):
                r._watch_update_result(1)
            self.assertIn("Tag not found", r.sent_msgs[-1][0])
            self.assertIsNone(r._state.get("pending_update_report"))


class NotificationAndMagnetTests(unittest.TestCase):
    def _router(self):
        r = bare_router()
        r._auth = AuthManager([7], [])
        magnet = build_magnet(H, "My Show", ["udp://t.example:80/announce"])
        r._find_by_short_hash = lambda sh: {"hash": H, "name": "My/Show:1080p", "magnet_uri": magnet}

        class Q:
            mode = "ok"
            def export_torrent(s, h):
                if s.mode != "ok":
                    raise QBittorrentError(f"qBittorrent API error {s.mode} on /api/v2/torrents/export")
                return b"d4:infod4:name1:aee"
        r._qbt = Q()
        return r, magnet

    def test_nw_opens_new_message(self):
        r, _ = self._router()
        seen = {}
        r._handle_disk_guard_callback = lambda cb_id, chat, mid, uid, parts: seen.update(mid=mid, parts=parts)
        r._handle_callback(callback("nw:dk:m", msg_id=42))
        self.assertNotEqual(seen["mid"], 42)
        self.assertEqual(seen["parts"], ["dk", "m"])

    def test_magnet_and_export(self):
        r, magnet = self._router()
        r._handle_callback(callback("mx:abc"))
        text, markup = r.sent_msgs[-1]
        self.assertIn("<code>magnet:?", text)
        self.assertEqual(markup["inline_keyboard"][0][0]["copy_text"]["text"], magnet)
        r._handle_callback(callback("tx:abc"))
        self.assertEqual(r._tg.docs[-1]["filename"], "My_Show_1080p.torrent")
        r._qbt.mode = "409"; r._handle_callback(callback("tx:abc"))
        self.assertIn("meta verisi", r._tg.calls[-1][1])
        r._qbt.mode = "404"; r._handle_callback(callback("tx:abc"))
        self.assertIn("4.5", r._tg.calls[-1][1])

    def test_short_magnet_limit(self):
        self.assertLessEqual(len(short_magnet(H, "X" * 500)), 256)
        r, _ = self._router()
        long_m = build_magnet(H, "N", [f"udp://tracker{i}.example.org:1337/announce" for i in range(20)])
        r._send_magnet_message(1, "N", H, long_m)
        btn = r.sent_msgs[-1][1]["inline_keyboard"][0][0]
        self.assertLessEqual(len(btn["copy_text"]["text"]), 256)

    def test_torrent_trackers_parsed(self):
        from core.bencode import parse_torrent_bytes
        data = bencode({"announce": "udp://a.example:80", "announce-list": [["udp://a.example:80"], ["http://b.x/ann"]],
                        "info": {"length": 5, "name": "abc", "piece length": 16384, "pieces": b"x" * 20}})
        self.assertEqual(parse_torrent_bytes(data)["trackers"], ["udp://a.example:80", "http://b.x/ann"])


class PanelTests(unittest.TestCase):
    def test_backup_ui_encrypted_flow(self):
        d = tmpdir()
        cfg = d / "config.json"
        cfg.write_text(json.dumps({"telegram": {"bot_token": "111:SECRET_TOKEN", "admin_ids": [7]}, "qbittorrent": {"url": "http://x", "password": "PW_SECRET"}}))
        r = bare_router(cfg)
        r._app_version = "2.14.1"
        r._run_bg = lambda fn, *a, **k: fn(*a)
        v = r
        press(v, "bk:fe")
        consume(v, "bk:pw", "my-secret-pass", r._pending_inputs[100]["meta"])
        doc = r._tg.docs[-1]
        self.assertIn("encrypted", doc["filename"])
        self.assertNotIn(b"SECRET_TOKEN", doc["content"])
        r._pending_inputs.clear()
        v.handle_json_backup_document(100, 7, doc["filename"], doc["content"])
        pend = r._pending_inputs[100]
        consume(v, "bk:dec", "wrong-pass", pend["meta"], msg_id=pend["msg_id"])
        self.assertIn("Kalan deneme", r.updates[-1][1])
        consume(v, "bk:dec", "my-secret-pass", r._pending_inputs[100]["meta"], msg_id=pend["msg_id"])
        self.assertTrue(r.updates[-1][2]["inline_keyboard"][0][0]["callback_data"].startswith("bk:ib:"))

    def test_rss_preview_requires_confirm(self):
        saved = {}
        items = {"F": {"url": "http://a", "articles": [{"title": "A 1080p"}, {"title": "B 720p"}]}}

        class Q:
            def get_rss_items(s, with_data=False): return items
            def get_rss_rules(s): return dict(saved)
            def set_rss_rule(s, n, dfn): saved[n] = dfn
        r = bare_router(); r._qbt = Q()
        v = r
        consume(v, "rs:rule", "Dizi | 1080p", {"uid": 7}, chat_id=1, msg_id=2)
        text, markup = r.updates[-1][1], r.updates[-1][2]
        self.assertIn("Önizlemesi", text)
        self.assertFalse(saved, "onaydan once kaydedilmemeli")
        ok = markup["inline_keyboard"][0][0]["callback_data"]
        v._handle_rss_callback("c", 1, 2, 7, ok.split(":"))
        self.assertIn("Dizi", saved)

    def test_profile_ssl_toggle(self):
        d = tmpdir(); cfg = d / "config.json"
        cfg.write_text(json.dumps({"qbittorrent": {"url": "https://nas:8080"}, "servers": {"active": "nas", "profiles": [
            {"name": "nas", "url": "https://nas:8080", "username": "u", "password": "p", "verify_ssl": False}]}}))

        class Q:
            ssl = False; fail = False
            def get_connection_info(s): return {"url": "https://nas:8080", "username": "u", "has_password": True, "verify_ssl": s.ssl}
            def test_and_update_credentials(s, verify_ssl=None, **k):
                if s.fail: raise QBittorrentError("CERTIFICATE_VERIFY_FAILED")
                s.ssl = verify_ssl; return "5.0"
        r = bare_router(cfg); r._cfg.update(json.loads(cfg.read_text())); r._qbt = Q(); r._default_save_path = ""; r._secrets = []
        v = r
        r._qbt.fail = True
        press(v, "pf:ssl:0", chat_id=1, msg_id=2)
        self.assertFalse(json.loads(cfg.read_text())["servers"]["profiles"][0]["verify_ssl"])
        r._qbt.fail = False
        press(v, "pf:ssl:0", chat_id=1, msg_id=2)
        self.assertTrue(json.loads(cfg.read_text())["qbittorrent"]["verify_ssl"])


if __name__ == "__main__":
    unittest.main()
