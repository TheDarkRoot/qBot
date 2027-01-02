"""Telegram Mini App: the Settings section, over the real HTTP server and with the real automation services."""

from __future__ import annotations

import json
import threading
import time
from typing import Any
from unittest import mock

from api.qbittorrent import QBittorrentAuthError
from core import push, user_prefs
from core.auth import Role
from core.automation import AutomationService
from core.heartbeat import Heartbeat
from core.notifier import CompletionNotifier
from core.state import StateStore
from handlers.miniapp.prefs import RULES
from monitor.backup_ops import build_encrypted_backup, build_full_bot_backup
from tests import test_miniapp as shared
from tests.test_miniapp import ADMIN, OPERATOR, STRANGER, USER

Json = dict[str, Any]


class SettingsBase(shared.MiniAppTests):
    PIN = "482913"

    def setUp(self) -> None:
        super().setUp()
        r, tg = self.router, self.router._tg
        ev = threading.Event()
        sec = r._cfg_section
        self.auto = AutomationService(self.qbt, tg, r._tr, [ADMIN], ev, state=self.state, disk_guard_cfg=sec("disk_guard"), watchlist_cfg=sec("watchlist"),
                                      auto_backup_cfg=sec("auto_backup"), config_path=self.base / "config.json", default_save_path=str(self.base))
        r._automation = self.auto
        r._notifier = CompletionNotifier(self.qbt, tg, r._tr, [ADMIN], ev, state=self.state)
        r._heartbeat = Heartbeat(sec("heartbeat"), ev, lambda: True)
        for call in ("set_my_commands", "set_chat_menu_button"):
            setattr(tg, call, mock.MagicMock())
        self.addCleanup(lambda: push.CHANNEL.configure({}))
        self.token = self.login()

    def ok(self, name: str, body: Any = None) -> Json:
        code, data = self.api(name, body, self.token)
        self.assertEqual(code, 200, (name, body, data))
        return data

    def refused(self, name: str, body: Any, code: int, error: str, field: str = "") -> None:
        got, data = self.api(name, body, self.token)
        self.assertEqual((got, data.get("error"), data.get("field", "")), (code, error, field), (name, body))

    def unlock(self) -> None:
        self.ok("pin", {"pin": self.PIN})

    def saved(self, section: str) -> Json:
        return dict(json.loads((self.base / "config.json").read_text(encoding="utf-8")).get(section) or {})

    def job(self) -> Json:
        for _ in range(200):
            j = self.ok("backup")["job"]
            if not j["running"]:
                return dict(j)
            time.sleep(0.05)
        raise AssertionError("the job did not end")


for _name in [n for n in dir(shared.MiniAppTests) if n.startswith("test_")]:   # they ran in test_miniapp already
    setattr(SettingsBase, _name, None)


class RoleTests(SettingsBase):
    def test_only_admins_see_settings_and_everyone_has_an_own_page(self) -> None:
        for uid in (OPERATOR, USER):
            token = self.login(uid)
            for name in ("prefs", "people", "secure", "servers", "audit", "general", "about", "backup"):
                self.assertEqual(self.api(name, None, token)[0], 403, name)
            for name in ("prefs", "prefdo", "service", "watch", "watchpick", "catrules", "people", "person", "commands", "pinoff", "qbtconn", "qbtrestart",
                         "watchdog", "webset", "audit", "servers", "general", "backup", "backupfile", "backupunlock", "backuprestore", "autobackup"):
                self.assertEqual(self.api(name, {}, token)[0], 403, name)
            code, me = self.api("me", None, token)
            self.assertEqual((code, me["id"], me["today"]), (200, uid, 0))
            self.assertEqual(self.api("me", {"notify": False}, token)[0], 200)
            self.assertFalse(user_prefs.notify_done(self.state, uid))
            self.assertEqual(self.api("me", {"lang": "de"}, token)[0], 200)
            self.assertEqual(self.router._tr.user_language(uid), "de")
            self.assertEqual(self.api("me", {"lang": "xx"}, token)[0], 400)
        self.assertEqual(self.router._tr.language, "tr")   # a user's choice is not the bot's default
        self.ok("me", {"lang": "en"})
        self.assertEqual((self.router._tr.language, self.state.get("language")), ("en", "en"))
        self.assertNotIn("today", self.ok("me"))


class PrefTests(SettingsBase):
    def test_every_value_is_checked_saved_and_live(self) -> None:
        shown = self.ok("prefs")
        for name, rules in RULES.items():
            for key in rules:
                self.assertIn(key, shown[name], name)
                self.assertTrue(rules[key](shown[name][key]), (name, key, shown[name][key]))   # the defaults are valid themselves
        self.ok("prefs", {"s": "disk_guard", "v": {"min_free_gb": 7.5, "enabled": True}})
        self.assertEqual(self.saved("disk_guard")["min_free_gb"], 7.5)
        self.assertEqual(self.auto.get_disk_guard_config()["min_free_gb"], 7.5)
        self.ok("prefs", {"s": "quiet_hours", "v": {"enabled": True, "start": "00:00", "end": "07:45"}})
        self.assertEqual(self.auto.get_quiet_config()["end"], "07:45")
        self.ok("prefs", {"s": "smart_rules", "v": {"action": "pause"}})
        for sec, bad in (("disk_guard", {"min_free_gb": 0}), ("disk_guard", {"min_free_gb": True}), ("digest", {"time": "24:00"}), ("digest", {"weekday": 7}),
                         ("monitor", {"temp_warn_celsius": 20}), ("smart_rules", {"action": "delete"}), ("watchlist", {"interval_h": 2}),
                         ("auto_tasks", {"smart_day_of_month": 31}), ("quiet_hours", {"start": 5})):
            self.refused("prefs", {"s": sec, "v": bad}, 400, "field", next(iter(bad)))
        for body in ({"s": "telegram", "v": {"admin_ids": [USER]}}, {"s": "security", "v": {}}, {"s": "push", "v": {"url": "http://x"}},
                     {"s": "disk_guard", "v": {"path": "/"}}, {"s": "disk_guard", "v": []}, {}):
            self.refused("prefs", body, 400, "bad_request")

    def test_turning_the_disk_guard_off_resumes(self) -> None:
        with mock.patch.object(self.auto, "resume_disk_guard_now", return_value=3):
            self.assertEqual(self.ok("prefs", {"s": "disk_guard", "v": {"enabled": False}})["resumed"], 3)

    def test_restarting_qbittorrent_by_itself_needs_the_pin(self) -> None:
        body = {"s": "oom_guardian", "v": {"auto_restart_qbt": True}}
        self.refused("prefs", body, 423, "pin")
        self.ok("prefs", {"s": "oom_guardian", "v": {"enabled": True}})
        self.unlock()
        self.ok("prefs", body)
        self.assertTrue(self.auto.get_oom_config()["auto_restart_qbt"])

    def test_outside_services(self) -> None:
        self.refused("prefs", {"s": "heartbeat", "v": {"enabled": True}}, 400, "need_setup")
        self.refused("prefs", {"s": "media_server", "v": {"enabled": True}}, 400, "need_setup")
        self.refused("service", {"s": "heartbeat", "url": "ftp://x"}, 400, "field", "url")
        self.ok("service", {"s": "heartbeat", "url": "https://hc-ping.com/secret-id"})
        self.assertIn("https://hc-ping.com/secret-id", self.router._secrets)
        self.assertEqual(self.ok("prefs")["heartbeat"]["host"], "hc-ping.com")
        self.assertNotIn("secret-id", json.dumps(self.ok("prefs")))
        self.refused("service", {"s": "media_server", "kind": "plex", "url": "http://nas:32400"}, 400, "field", "token")
        self.ok("service", {"s": "media_server", "kind": "plex", "url": "http://nas:32400", "token": "plex-token-1"})
        self.ok("service", {"s": "media_server", "kind": "plex", "url": "http://nas2:32400"})   # the key stays
        self.assertEqual((self.saved("media_server")["token"], self.saved("media_server")["url"]), ("plex-token-1", "http://nas2:32400"))
        self.refused("service", {"s": "media_server", "kind": "emby", "url": "http://nas:8096"}, 400, "field", "token")   # another kind needs its own
        self.assertNotIn("plex-token-1", json.dumps(self.ok("prefs")))
        self.refused("service", {"s": "push", "kind": "gotify", "url": "https://g.example"}, 400, "field", "token")
        self.ok("service", {"s": "push", "kind": "gotify", "url": "https://g.example", "token": "gotify-token"})
        self.ok("service", {"s": "push", "kind": "ntfy", "url": "https://ntfy.sh/x"})
        self.assertEqual(self.saved("push")["token"], "")   # the Gotify key does not go to ntfy
        self.ok("service", {"s": "push", "clear": True})
        self.assertFalse(self.ok("prefs")["push"]["ready"])
        self.refused("service", {"s": "telegram", "url": "http://x"}, 400, "bad_request")

    def test_buttons(self) -> None:
        with mock.patch("handlers.miniapp.prefs.get_public_ip", return_value=("203.0.113.9", "x")):
            self.assertEqual(self.ok("prefdo", {"a": "ip"})["ip"], "203.0.113.9")
        with mock.patch("handlers.miniapp.prefs.get_public_ip", return_value=(None, "timeout")):
            self.refused("prefdo", {"a": "ip"}, 502, "failed")
        self.assertIn("qBot", self.ok("prefdo", {"a": "digest"})["text"])
        self.assertNotIn("<b>", self.ok("prefdo", {"a": "digest"})["text"])
        self.assertEqual(self.ok("prefdo", {"a": "recover"})["count"], 0)
        with mock.patch.object(self.router._heartbeat, "ping_now", return_value=(False, "HTTP 404")):
            self.refused("prefdo", {"a": "heartbeat"}, 502, "failed")
        with mock.patch.object(push.CHANNEL, "send_now", return_value=(True, "")):
            self.ok("prefdo", {"a": "push"})
        self.refused("prefdo", {"a": "reboot"}, 400, "bad_request")

    def test_cleanup_offer_needs_the_pin_and_works_once(self) -> None:
        h = self.qbt.torrents[0]["hash"]
        self.state.set("disk_cleanup_offer", {"id": "ab", "at": time.time(), "hashes": [h], "bytes": 5})
        self.assertEqual(len(self.ok("prefs")["disk_guard"]["offer"]["names"]), 1)
        self.refused("prefdo", {"a": "cleanup", "id": "ab", "ok": True}, 423, "pin")
        self.unlock()
        self.refused("prefdo", {"a": "cleanup", "id": "zz", "ok": True}, 404, "no_record")
        with mock.patch.object(self.qbt, "delete_torrents", create=True) as delete:
            self.assertEqual(self.ok("prefdo", {"a": "cleanup", "id": "ab", "ok": True})["count"], 1)
            delete.assert_called_once_with([h], delete_files=True)
        self.refused("prefdo", {"a": "cleanup", "id": "ab", "ok": True}, 404, "no_record")
        self.assertIsNone(self.ok("prefs")["disk_guard"]["offer"])

    def test_watch_list(self) -> None:
        self.refused("watch", {"items": [{"q": "a"}]}, 400, "field", "q")
        self.refused("watch", {"items": [{"q": "ubuntu"}, {"q": "Ubuntu"}]}, 400, "field", "q")
        self.refused("watch", {}, 400, "field", "q")
        self.ok("watch", {"items": [{"q": "ubuntu", "min_seeders": 2}]})
        self.assertTrue(self.auto.get_watchlist_config()["enabled"])
        n = [0]

        def search(q: str, **_k: Any) -> Json:
            n[0] += 1
            return {"results": [{"title": f"Ubuntu {n[0]}", "magnet": "magnet:?xt=urn:btih:" + f"{n[0]:040x}", "info_hash": f"{n[0]:040x}", "seeders": 5, "size": 9}]}
        with mock.patch("core.automation_parts.watchlist.search_torrents", search), mock.patch.object(self.auto, "_send_watch_alert") as alert:
            for want in (0, 1):   # the first look only notes what there is
                self.ok("prefdo", {"a": "watch"})
                for _ in range(100):
                    w = self.ok("prefs")["watchlist"]
                    if not w["busy"]:
                        break
                    time.sleep(0.02)
                self.assertEqual(w["result"], want)
            alert.assert_not_called()
        self.assertEqual([h["n"] for h in w["hits"]], ["Ubuntu 2"])
        self.assertEqual(self.ok("watchpick", {"id": w["hits"][0]["id"]})["name"], "Ubuntu 2")
        self.refused("watchpick", {"id": "999"}, 404, "search_gone")

    def test_category_rules(self) -> None:
        self.refused("catrules", {"category": "yok", "move_to": "/x"}, 400, "bad_category")
        self.refused("catrules", {"category": "film", "move_to": "x"}, 400, "field", "move_to")
        self.refused("catrules", {"category": "film", "move_to": ""}, 400, "field", "nothing")
        self.ok("catrules", {"category": "film", "move_to": "/mnt/film", "first": True})
        self.ok("catrules", {"category": "film", "move_to": "/mnt/b", "delete_after_seed": True})
        rules = self.ok("prefs")["category_rules"]
        self.assertTrue(rules["enabled"])
        self.assertEqual([(r["category"], r["move_to"], r["delete_files"]) for r in rules["rules"]], [("film", "/mnt/b", False)])
        self.ok("catrules", {"category": "film", "remove": True})
        self.assertEqual(self.ok("prefs")["category_rules"]["rules"], [])


class PeopleTests(SettingsBase):
    def test_access_changes_need_the_pin_and_are_kept(self) -> None:
        for act in ("add", "remove", "operator", "user"):
            self.refused("person", {"a": act, "id": STRANGER}, 423, "pin")
        self.assertEqual(self.auth.get_role(STRANGER), Role.UNAUTHORIZED)
        self.unlock()
        self.ok("person", {"a": "add", "id": STRANGER})
        self.assertIn(STRANGER, self.saved("telegram")["user_ids"])
        self.refused("person", {"a": "add", "id": STRANGER}, 409, "person_known")
        self.refused("person", {"a": "add", "id": ADMIN}, 409, "person_known")
        self.ok("person", {"a": "operator", "id": STRANGER})
        self.assertEqual(self.auth.get_role(STRANGER), Role.OPERATOR)
        token = self.login(STRANGER)
        self.ok("person", {"a": "remove", "id": STRANGER})
        self.assertEqual(self.api("status", None, token)[0], 403)   # out at once
        self.refused("person", {"a": "remove", "id": ADMIN}, 409, "no_person")
        for bad in ("7", -1, 0, True, None, 1 << 60):
            self.refused("person", {"a": "add", "id": bad}, 400, "field", "id")

    def test_limits_and_rules(self) -> None:
        self.ok("people", {"user_daily_limit": 5, "users_can_add": False})
        self.refused("people", {"admin_ids": [USER]}, 400, "bad_request")
        self.refused("people", {"user_daily_limit": -1}, 400, "field", "user_daily_limit")
        self.ok("person", {"a": "limits", "id": USER, "limit": 0, "gb": None, "cat": "film"})
        row = next(p for p in self.ok("people")["list"] if p["id"] == USER)
        self.assertEqual((row["limit"], row["gb"], row["cat"]), (0, None, "film"))
        self.refused("person", {"a": "limits", "id": USER, "cat": "yok"}, 400, "bad_category")
        self.refused("person", {"a": "limits", "id": STRANGER, "limit": 1}, 404, "no_person")


class AccessTests(SettingsBase):
    def test_pin(self) -> None:
        self.refused("pinoff", {}, 423, "pin")
        self.unlock()
        self.ok("pinoff", {})
        self.assertFalse(self.router._pin.enabled)
        self.assertFalse(self.ok("secure")["pin"]["on"])

    def test_qbittorrent_connection_is_tried_before_it_is_saved(self) -> None:
        body = {"url": "http://nas:8080/", "user": "ali", "password": "gizli-parola"}
        self.refused("qbtconn", body, 423, "pin")
        self.unlock()
        with mock.patch.object(self.qbt, "test_and_update_credentials", side_effect=QBittorrentAuthError("no")):
            self.refused("qbtconn", body, 400, "qbt_login")
        self.assertNotIn("password", self.saved("qbittorrent"))
        with mock.patch.object(self.qbt, "test_and_update_credentials", return_value="v5") as call:
            self.ok("qbtconn", body)
            call.assert_called_once_with(base_url="http://nas:8080", username="ali", password="gizli-parola")
            self.ok("qbtconn", {**body, "password": ""})
        self.assertEqual(self.saved("qbittorrent")["password"], "gizli-parola")
        self.assertIn("gizli-parola", self.router._secrets)
        self.assertNotIn("gizli-parola", json.dumps(self.ok("secure")))
        self.refused("qbtconn", {**body, "url": "nas"}, 400, "field", "url")

    def test_watchdog_runs_only_allowed_commands(self) -> None:
        self.refused("watchdog", {"cmd": "/bin/rm -rf /", "min": 0}, 423, "pin")
        self.unlock()
        self.refused("watchdog", {"cmd": "/bin/rm -rf /", "min": 0}, 400, "field", "cmd")
        self.refused("watchdog", {"cmd": "", "min": 5}, 400, "field", "cmd")
        self.refused("watchdog", {"cmd": "", "min": 7}, 400, "bad_request")
        with mock.patch("handlers.miniapp.access.safe_command_argv"):
            self.ok("watchdog", {"cmd": "/opt/etc/init.d/S89qbittorrent restart", "min": 10})
        self.assertEqual(self.ok("secure")["dog"]["min"], 10)
        with mock.patch.object(self.router, "_restart_qbt", return_value=(False, "<b>olmadı</b>")):
            code, data = self.api("qbtrestart", {}, self.token)
        self.assertEqual((code, data["msg"]), (409, "olmadı"))

    def test_web_settings_never_leave_the_page_without_an_address(self) -> None:
        body = {"wan": "https://qbot.example.net", "lan": "", "password": "", "ttl": 60, "write": True}
        for change, field in (({"wan": ""}, "wan"), ({"wan": "http://qbot.example.net"}, "wan"), ({"password": "kisa"}, "password"), ({"ttl": 0}, "ttl")):
            self.refused("webset", {**body, **change}, 400, "field", field)
        self.assertTrue(self.cfg["web"]["enabled"])
        self.refused("webset", {**body, "password": "yeni-parola"}, 423, "pin")
        self.assertFalse(self.ok("webset", {**body, "ttl": 90})["restart"])
        with mock.patch.object(self.router, "_web_apply") as apply, mock.patch("handlers.miniapp.access.time.sleep"):
            self.assertTrue(self.ok("webset", {**body, "lan": "192.168.1.1"})["restart"])
            for _ in range(100):
                if apply.called:
                    break
                time.sleep(0.01)
            apply.assert_called_once()
        self.assertEqual(self.saved("web")["lan_url"][:18], "http://192.168.1.1")

    def test_audit_log(self) -> None:
        for i in range(400):
            self.router._audit.record(ADMIN, "deneme", "ok", f"satir {i} " + "x" * 60)
        rows = self.ok("audit")["list"]
        self.assertEqual((rows[0]["a"], rows[0]["d"][:9]), ("deneme", "satir 399"))
        url = self.ok("audit", {})["url"]
        text = self.req("/app/s/" + url.rsplit("/", 1)[1])[2].decode()
        self.assertIn("satir 0 ", text)   # the whole log, not only its end

    def test_servers(self) -> None:
        self.refused("servers", {"a": "add", "name": "NAS"}, 423, "pin")
        self.unlock()
        add = {"a": "add", "name": "NAS", "url": "https://nas:8080", "user": "u", "password": "nas-parolasi", "path": "/mnt/nas"}
        for change, field in (({"name": ""}, "name"), ({"name": "default"}, "name"), ({"url": "nas"}, "url"), ({"user": ""}, "user"), ({"path": "x"}, "path")):
            self.refused("servers", {**add, **change}, 400, "field", field)
        self.ok("servers", add)
        self.assertNotIn("nas-parolasi", json.dumps(self.ok("servers")))
        with mock.patch.object(self.qbt, "test_and_update_credentials", side_effect=QBittorrentAuthError("no")):
            self.refused("servers", {"a": "switch", "name": "NAS"}, 400, "qbt_login")
            self.refused("servers", {"a": "ssl", "name": "default", "on": True}, 400, "qbt_login")
        self.assertFalse(next(p for p in self.ok("servers")["list"] if p["n"] == "default")["ssl"])   # as it was
        self.ok("servers", {"a": "switch", "name": "NAS"})
        self.assertEqual((self.saved("servers")["active"], self.saved("qbittorrent")["password"], self.router._default_save_path), ("NAS", "nas-parolasi", "/mnt/nas"))
        self.refused("servers", {"a": "delete", "name": "NAS"}, 409, "server_active")
        self.ok("servers", {"a": "delete", "name": "default"})
        self.refused("servers", {"a": "delete", "name": "default"}, 404, "no_record")

    def test_general(self) -> None:
        self.refused("general", {"zone": "Mars/Olympus"}, 400, "field", "zone")
        with mock.patch("core.clock.apply", return_value=True):
            self.ok("general", {"zone": "UTC+3"})
        self.assertTrue(self.saved("bot")["timezone"])
        self.ok("general", {"pins": ["torrents", "backup"]})
        self.assertEqual(self.ok("general")["pins"], ["torrents", "backup"])
        self.refused("general", {"pins": ["rm"]}, 400, "bad_request")
        self.refused("general", {"pins": ["torrents"] * 7}, 400, "bad_request")
        self.assertEqual(self.ok("about")["version"], "9.9.9")


class BackupTests(SettingsBase):
    def upload(self, content: bytes, name: str = "y.json") -> tuple[int, Json]:
        return self.api("backupfile?name=" + name, content, self.token)

    def full(self) -> Json:
        return {"telegram": {"bot_token": "123456:" + "A" * 35, "admin_ids": [ADMIN], "allowed_user_ids": []},
                "qbittorrent": {"url": "http://127.0.0.1:8080", "username": "admin", "password": "eski"}}

    def test_downloads(self) -> None:
        for kind in ("masked", "torrents"):
            url = self.ok("backup", {"kind": kind})["url"]
            self.assertEqual(self.req("/app/s/" + url.rsplit("/", 1)[1])[0], 200)
        self.refused("backup", {"kind": "encrypted", "password": "uzunparola"}, 423, "pin")
        self.refused("backup", {"kind": "x"}, 400, "bad_request")
        self.unlock()
        self.refused("backup", {"kind": "encrypted", "password": "kisa"}, 400, "field", "password")
        started = self.ok("backup", {"kind": "encrypted", "password": "uzunparola"})["id"]
        job = self.job()
        self.assertEqual((job["id"], job["did"]), (started, "encrypt"))
        data = self.req("/app/s/" + job["url"].rsplit("/", 1)[1])[2]
        self.assertNotIn(b"uzunparola", data)

    def test_restoring_an_encrypted_backup(self) -> None:
        src = self.base / "eski"
        src.mkdir()
        (src / "config.json").write_text(json.dumps(self.full()), encoding="utf-8")
        (src / "state.json").write_text('{"language": "de"}', encoding="utf-8")
        content = build_encrypted_backup(src / "config.json", src / "state.json", "uzunparola", app_version="2.44.0")[1]
        self.assertEqual(self.upload(b"{}")[1]["error"], "backup_bad")
        self.assertEqual(self.upload(content)[1]["file"]["kind"], "bot_encrypted")
        self.refused("backuprestore", {}, 404, "backup_gone")   # still locked
        self.ok("backupunlock", {"password": "yanlis-parola"})
        self.assertEqual((self.job()["error"], self.job()["left"]), ("backup_password", 4))
        self.ok("backupunlock", {"password": "uzunparola"})
        self.assertTrue(self.job()["ok"])
        self.refused("backuprestore", {}, 423, "pin")
        self.unlock()
        with mock.patch.object(type(self.web.mini), "_restart_self") as restart:
            self.assertTrue(self.ok("backuprestore", {})["restart"])
            time.sleep(0.1)
            restart.assert_called_once()
        self.assertEqual(self.saved("qbittorrent")["password"], "eski")
        self.state.set("language", "tr", durable=True)   # what this run still writes does not replace the restored state
        self.assertEqual(StateStore(self.base / "state.json").get("language"), "de")
        self.refused("backuprestore", {}, 404, "backup_gone")

    def test_a_backup_without_this_admin_is_refused(self) -> None:
        cfg = self.full()
        cfg["telegram"]["admin_ids"] = [99]
        (self.base / "b.json").write_text(json.dumps(cfg), encoding="utf-8")
        before = (self.base / "config.json").read_bytes()
        self.unlock()
        self.assertEqual(self.upload(build_full_bot_backup(self.base / "b.json", self.base / "yok.json", app_version="1", masked=False)[1])[0], 200)
        self.assertEqual(self.api("backuprestore", {}, self.token)[0], 409)
        self.assertEqual((self.base / "config.json").read_bytes(), before)
        self.ok("backuprestore", {"cancel": True})
        self.assertIsNone(self.ok("backup")["file"])

    def test_torrent_list_and_weekly_backup(self) -> None:
        magnet = "magnet:?xt=urn:btih:" + "e" * 40
        doc = {"torrents": [{"name": "A", "hash": "e" * 40, "magnet_uri": magnet}], "exported_at": "2026-12-01T10:00:00"}
        self.assertEqual(self.upload(json.dumps(doc).encode())[1]["file"]["count"], 1)
        with mock.patch.object(self.qbt, "add_magnet", create=True, return_value=True):
            self.ok("backuprestore", {"paused": True})
            self.assertEqual(self.job()["added"], 1)
        self.refused("autobackup", {"enabled": True}, 400, "need_setup")
        self.refused("autobackup", {"password": "uzunparola"}, 423, "pin")
        self.unlock()
        self.ok("autobackup", {"password": "uzunparola"})
        self.assertTrue(self.job()["ok"])
        self.assertNotIn("uzunparola", json.dumps(self.saved("auto_backup")))
        self.ok("autobackup", {"weekday": 1, "time": "04:20"})
        view = self.ok("backup")["auto"]
        self.assertEqual((view["enabled"], view["weekday"], view["time"]), (True, 1, "04:20"))
        self.refused("autobackup", {"key": "x"}, 400, "bad_request")
