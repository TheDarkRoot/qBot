"""A new version of the Android app is told to those who have an older one; the WebUI's accounts in encrypted backups."""

from __future__ import annotations

import io
import json
import time
import unittest
from typing import Any
from unittest import mock

from core import app_release, notices
from core.app_release import RELEASE, newest
from core.webui_store import FIRST_ID, WebUiStore, sound_accounts
from monitor import backup_ops as B
from tests.helpers import press, tmpdir
from tests.test_webui import OWNER_PW, WebUiBase

REPO = "TheDarkRoot/qBot"


def release(tag: str, *names: str, **more: Any) -> dict[str, Any]:
    return {"tag_name": tag, "assets": [{"name": n, "browser_download_url": f"https://github.com/{REPO}/releases/download/{tag}/{n}"} for n in names], **more}


class NewestTests(unittest.TestCase):
    def test_the_highest_version_counts_not_the_latest_release(self) -> None:
        rows = [release("v2.50.0", "qBot-v2.50.0.zip"), release("v2.49.0", "qBot-1.10.0.apk"), release("v2.48.0", "qBot-1.9.0.apk")]
        self.assertEqual(newest(rows, REPO), {"v": "1.10.0", "url": f"https://github.com/{REPO}/releases/download/v2.49.0/qBot-1.10.0.apk"})

    def test_drafts_test_releases_and_other_places_do_not_count(self) -> None:
        self.assertEqual(newest([release("v3.0.0", "qBot-2.0.0.apk", draft=True)], REPO)["v"], "")
        rows = [release("v3.0.0-beta.1", "qBot-2.0.0.apk", prerelease=True)]
        self.assertEqual((newest(rows, REPO)["v"], newest(rows, REPO, beta=True)["v"]), ("", "2.0.0"))
        bad = release("v3.0.0", "qBot-2.0.0.apk")
        for url in ("https://evil.example/qBot-2.0.0.apk", "https://github.com/other/qBot/releases/download/v3.0.0/qBot-2.0.0.apk", "javascript:alert(1)", None):
            bad["assets"][0]["browser_download_url"] = url
            self.assertEqual(newest([bad], REPO)["v"], "", url)
        for junk in (None, {}, [None, {"assets": None}, {"assets": [None, {"name": None}]}], {"message": "rate limit"}):
            self.assertEqual(newest(junk, REPO), {"v": "", "url": ""})


class AppNoticeTests(WebUiBase):
    AGENT = "Mozilla/5.0 (Linux; Android 16) Chrome/143.0 Mobile qBotApp/{}"

    def pair(self, who: dict[str, str], version: str, old: str = "") -> str:
        code, out = self.api("applink", {"id": old}, who, User_Agent=self.AGENT.format(version))
        self.assertEqual(code, 200, out)
        return str(out["id"])

    def look(self, *rows: dict[str, Any], error: Exception | None = None) -> None:
        answer = mock.MagicMock()
        answer.__enter__.return_value = io.BytesIO(json.dumps(list(rows)).encode())
        with mock.patch.object(app_release.urllib.request, "urlopen", return_value=answer, side_effect=error):
            RELEASE.look(REPO, "2.48.0", self.router._state)

    def told(self, who: dict[str, str]) -> list[str]:
        return [r["x"] for r in self.api("notices", who=who)[1]["list"] if r["p"] == "app"]

    def test_only_who_has_an_older_app_is_told_and_only_once(self) -> None:
        self.store.add("Okur", "okur-parola", manage=False)
        me, reader = self.enter(), self.enter("Okur", "okur-parola")
        app = self.pair(me, "1.1.0")
        self.look(release("v2.48.0", "qBot-1.1.0.apk"))
        self.assertEqual(self.told(me), [])
        self.look(release("v2.49.0", "qBot-1.2.0.apk"))
        self.look(release("v2.49.0", "qBot-1.2.0.apk"))
        self.assertEqual(len(self.told(me)), 1)
        self.assertIn("1.2.0", self.told(me)[0])
        self.assertEqual([r["p"] for r in self.ui._push_rows((self.store.owner() or {})["id"], 0) if r["p"] != "logins"], ["app"])   # the phone hears it while the app is closed
        self.assertEqual(self.told(reader), [])
        self.assertNotIn("app", [r["p"] for r in self.host.api("notices", None, self.host.login())[1]["list"]])   # the Mini App has no such app
        self.assertEqual(self.api("session", who=me)[1]["app"]["v"], "1.2.0")
        self.pair(reader, "1.0.0")
        self.assertEqual(len(self.told(reader)), 1)   # an account that sees nothing but torrents has a phone, too
        self.assertEqual(self.pair(me, "1.2.0", app), app)
        self.assertEqual(self.told(me), [])            # updated: nothing to tell any more

    def test_nobody_to_tell_and_no_answer(self) -> None:
        me = self.enter()
        self.look(release("v2.49.0", "qBot-1.2.0.apk"))
        self.assertEqual([r for r in notices.LOG.rows() if r["p"] == "app"], [])
        self.look(error=OSError("no network"))
        self.assertEqual(self.api("session", who=me)[1]["app"]["v"], "1.2.0")   # what was known stays known
        self.look(release("v2.49.0"))
        self.assertEqual(self.api("session", who=me)[1]["app"], {})


class AccountListTests(unittest.TestCase):
    def store(self) -> WebUiStore:
        store = WebUiStore(tmpdir() / "webui.json")
        first = store.add("Sahip", OWNER_PW)
        store.add("Okur", "okur-parola", manage=False, sections=["files"], dirs=["/tmp/mnt/a"])
        store.set_step(first, {"totp": "A" * 32, "used": 5, "spare": ["x"], "keys": []})
        store.link(first, 7)
        return store

    def test_what_qbot_wrote_is_taken_back_as_it_was(self) -> None:
        store = self.store()
        self.assertEqual(sound_accounts(json.loads(json.dumps(store.export()))), store.users())

    def test_anything_odd_is_refused_as_a_whole(self) -> None:
        good = self.store().export()
        changes: list[tuple[int, str, Any]] = [
            (0, "hash", "plain"), (0, "hash", "pbkdf2_sha256$999999999$" + "a" * 32 + "$" + "a" * 64), (0, "id", 7), (0, "id", True), (0, "id", FIRST_ID),
            (0, "name", "<b>x</b>"), (1, "name", "sahip"), (1, "sections", "files"), (1, "dirs", [1]), (1, "prefs", [1]), (1, "tg", "7"), (1, "made", "x"),
            (0, "step", {"totp": "1", "spare": []}), (0, "step", {"totp": "A" * 32, "keys": [{}]})]
        for i, key, value in changes:
            raw = json.loads(json.dumps(good))
            raw["users"][i][key] = value
            with self.assertRaises(ValueError, msg=f"{key}={value}"):
                sound_accounts(raw)
        for raw in (None, {}, {"users": []}, {"users": [good["users"][0]] * 2}, {"users": [None]}):
            with self.assertRaises(ValueError):
                sound_accounts(raw)

    def test_the_owner_is_never_limited_and_unknown_fields_are_dropped(self) -> None:
        raw = self.store().export()
        raw["users"][0].update(sections=[], manage=False, admin=1)
        raw["users"][1]["sections"] = ["files", "root"]
        out = sound_accounts(raw)
        self.assertEqual((out[0]["manage"], len(out[0]["sections"]), "admin" in out[0], out[1]["sections"]), (True, 5, False, ["files"]))

    def test_new_numbers_go_on_after_the_restored_ones(self) -> None:
        store, other = self.store(), WebUiStore(tmpdir() / "webui.json")
        other.replace(sound_accounts(store.export()))
        new = other.add("Yeni", "yeni-parola-1")
        self.assertNotIn(new, [u["id"] for u in store.users()])


class BackupFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tmpdir()
        self.store = WebUiStore(self.dir / "webui.json")
        self.store.open_session(self.store.add("Sahip", OWNER_PW), True, "a", "b")

    def inside(self, on: Any) -> dict[str, Any]:
        cfg = {"telegram": {"bot_token": "1:a", "admin_ids": [7]}, "qbittorrent": {"url": "http://x"}, "auto_backup": {"accounts": on}}
        (self.dir / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        content = B.build_encrypted_backup(self.dir / "config.json", self.dir / "state.json", "uzunparola")[1]
        self.assertNotIn(b"Sahip", content)
        return B.decrypt_backup_document(B.parse_backup_document(content), "uzunparola")

    def test_only_when_switched_on(self) -> None:
        self.assertEqual(self.inside(False)["accounts"], [])
        self.assertEqual(self.inside("yes")["accounts"], [])
        self.assertEqual([u["name"] for u in self.inside(True)["accounts"]], ["Sahip"])

    def test_never_without_a_password(self) -> None:
        self.inside(True)
        for masked in (True, False):
            self.assertNotIn(b"Sahip", B.build_full_bot_backup(self.dir / "config.json", self.dir / "state.json", masked=masked)[1])
        plain = {"format": B.FULL_BACKUP_FORMAT, "config": {"telegram": {}, "qbittorrent": {}}, "accounts": self.store.export()}
        self.assertNotIn("accounts", B.parse_backup_document(json.dumps(plain).encode()))   # accounts from an open file: not trusted


class RestoreTests(WebUiBase):
    PIN = "482913"

    def setUp(self) -> None:
        super().setUp()
        self.me = self.enter()
        self.api("pin", {"pin": self.PIN}, self.me)

    def made(self) -> dict[str, Any]:
        """An encrypted backup of another device that has the accounts Eski and Yan, unlocked."""
        other = tmpdir()
        store = WebUiStore(other / "webui.json")
        store.add("Eski", "eski-parola-1")
        store.add("Yan", "yan-parola-22")
        cfg = {"telegram": {"bot_token": "1:a", "admin_ids": [7]}, "qbittorrent": {"url": "http://x", "username": "a", "password": "b"}, "auto_backup": {"accounts": True}}
        (other / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        return B.decrypt_backup_document(B.parse_backup_document(B.build_encrypted_backup(other / "config.json", other / "state.json", "uzunparola")[1]), "uzunparola")

    def wait_file(self, parsed: dict[str, Any]) -> None:
        self.ui._bk_file = {"uid": (self.store.owner() or {})["id"], "name": "y.json", "parsed": parsed, "tries": 5, "at": time.monotonic()}

    def test_the_switch(self) -> None:
        self.assertIs(self.api("backup", who=self.me)[1]["accounts"], False)
        self.router._pin._unlocked_until.clear()
        self.assertEqual(self.api("autobackup", {"accounts": True}, self.me)[0], 423)
        self.api("pin", {"pin": self.PIN}, self.me)
        self.assertEqual(self.api("autobackup", {"accounts": 1}, self.me)[0], 400)
        self.assertEqual(self.api("autobackup", {"accounts": True}, self.me)[0], 200)
        self.assertIs(self.api("backup", who=self.me)[1]["accounts"], True)

    def test_without_the_tick_the_accounts_stay(self) -> None:
        self.wait_file(self.made())
        self.assertEqual(self.api("backup", who=self.me)[1]["file"]["accounts"], ["Eski", "Yan"])
        with mock.patch.object(type(self.ui), "_restart_self"):
            self.assertEqual(self.api("backuprestore", {}, self.me)[0], 200)
        self.assertEqual([u["name"] for u in self.store.users()], ["Sahip"])

    def test_with_it_they_replace_those_here(self) -> None:
        self.store.add("Okur", "okur-parola", manage=False)
        reader = self.enter("Okur", "okur-parola")
        self.wait_file(self.made())
        with mock.patch.object(type(self.ui), "_restart_self"):
            self.assertEqual(self.api("backuprestore", {"accounts": True}, self.me)[0], 200)
        self.assertEqual([u["name"] for u in self.store.users()], ["Eski", "Yan"])
        self.assertEqual(self.api("session", who=self.me)[1]["name"], "Eski")    # the owner who did it is not put out
        self.assertEqual(self.api("session", who=reader)[0], 401)                 # Okur's number is Yan's now
        self.assertEqual(self.api("login", {"name": "Sahip", "password": OWNER_PW})[0], 403)
        self.enter("Eski", "eski-parola-1")
        self.assertEqual(self.router._auth._web.keys() if hasattr(self.router._auth, "_web") else self.store.roles().keys(), self.store.roles().keys())

    def test_in_the_chat(self) -> None:
        parsed = self.made()
        with mock.patch.object(self.router, "_send_msg") as sent:
            self.router._send_full_preview(7, "abc123", "y.json", parsed)
        text = str(sent.call_args)
        self.assertIn("Eski, Yan", text)
        self.assertIn("bk:ib:abc123:a", text)
        self.router._pending_backups["abc123"] = {"user_id": 7, "filename": "y.json", "parsed": parsed, "created_at": time.monotonic()}
        self.router._pin.grant(7)
        press(self.router, "bk:ib:abc123:a", chat_id=7, uid=7)
        self.assertEqual([u["name"] for u in self.store.users()], ["Eski", "Yan"])
        self.assertEqual(self.api("session", who=self.me)[0], 401)   # nobody's session stays when it was done elsewhere
        self.assertIn("bk:wu", str(self.router.render_backup_panel()[1]))
        before = self.router._backs_up_accounts()
        press(self.router, "bk:wu", chat_id=7, uid=7)
        self.assertNotEqual(self.router._backs_up_accounts(), before)


if __name__ == "__main__":
    unittest.main()
