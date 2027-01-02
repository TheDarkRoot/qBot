"""What accounts of the WebUI other than the owner's can reach, and the PIN on the bot's own files."""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from core import file_scope
from handlers.webui.app import OWNER_ONLY, WebUi
from tests.helpers import tmpdir
from tests.test_webui import WebUiBase


class ScopeTests(unittest.TestCase):
    def test_folders_are_known_by_what_they_are_not_by_name(self) -> None:
        top = tmpdir()
        bot = top / "disk" / "share" / "qbot"
        bot.mkdir(parents=True)
        (top / "disk" / "Films").mkdir()
        (top / "alias").symlink_to(top / "disk")
        self.assertTrue(file_scope.touches(str(top / "alias" / "share" / "qbot" / "config.json"), str(bot)))
        self.assertTrue(file_scope.touches(str(top / "disk"), str(bot)))        # it holds the bot
        self.assertFalse(file_scope.touches(str(top / "disk" / "Films"), str(bot)))
        got = file_scope.open_folders([str(top / "disk"), str(top / "disk" / "Films"), str(top / "alias" / "Films"), str(bot), "/", "/etc", "", str(top / "no")], str(bot))
        self.assertEqual(got, [os.path.realpath(top / "disk" / "Films")])


class LimitedAccountTests(WebUiBase):
    PIN = "482913"

    def setUp(self) -> None:
        super().setUp()
        self.base = Path(str(self.host.router._settings.path)).parent
        self.disk = tmpdir()
        for name in ("Films", "Private"):
            (self.disk / name).mkdir()
            (self.disk / name / "a.txt").write_text(name)
        (self.disk / "Films" / "out").symlink_to(self.base)
        self.host.router._filemanager._roots = ["/"]
        disks = [{"path": str(self.disk), "total": 1, "used": 0, "free": 1}, {"path": str(self.base), "total": 1, "used": 0, "free": 1}]
        patch = mock.patch.object(type(self.host.router), "_fm_storages", return_value=disks)
        patch.start()
        self.addCleanup(patch.stop)
        self.owner = self.enter()

    def account(self, sections: list[str], dirs: list[str] | None = None, manage: bool = True) -> dict[str, str]:
        self.store.add("Konuk", "baska-parola", manage, sections, dirs)
        self.ui.sync()
        return self.enter("Konuk", "baska-parola")

    def refused(self, name: str, body: Any, who: dict[str, str]) -> None:
        code, out = self.api(name, body, who)
        self.assertIn(code, (400, 403), (name, body, out))

    def test_only_disks_without_the_system(self) -> None:
        me = self.account(["files"])
        self.assertEqual([d["p"] for d in self.api("drives", who=me)[1]["list"]], [os.path.realpath(self.disk)])
        self.assertEqual(self.api("filetext?path=" + str(self.disk / "Films" / "a.txt"), who=me)[1]["text"], "Films")
        for path in ("/", "/etc", "/opt", str(self.base), str(self.base / "config.json"), str(self.disk / "Films" / "out" / "webui.json"), str(self.disk) + "/../x"):
            self.refused("files?path=" + path, None, me)
            self.refused("filetext?path=" + path, None, me)
            self.refused("filelink", {"path": path}, me)
            self.refused("files", {"a": "mkdir", "path": path, "name": "x"}, me)
        self.refused("filejob", {"a": "copy", "paths": [str(self.disk / "Films" / "a.txt")], "dest": str(self.base)}, me)

    def test_chosen_folders(self) -> None:
        me = self.account(["files"], [str(self.disk / "Films")])
        self.assertEqual([d["n"] for d in self.api("drives", who=me)[1]["list"]], ["Films"])
        self.assertEqual(self.api("files", who=me)[1]["dir"], os.path.realpath(self.disk / "Films"))
        self.refused("files?path=" + str(self.disk / "Private"), None, me)
        self.refused("files?path=" + str(self.disk), None, me)
        self.assertEqual(self.api("files", {"a": "trash", "paths": [str(self.disk / "Films" / "a.txt")]}, me)[1]["done"], 1)
        self.assertEqual(len(self.api("trash", who=me)[1]["list"]), 1)

    def test_every_door_to_the_rest_is_the_owners(self) -> None:
        me = self.account(["files", "sys", "pc", "term", "set"])
        self.assertNotIn("term", self.api("session", who=me)[1]["sec"])
        for method, name in sorted(OWNER_ONLY | {k for k in WebUi.ROUTES if k[1] == "term"}):
            if (method, name) in WebUi.ROUTES:
                self.assertEqual(self.api(name, {} if method == "POST" else None, me)[0], 403, name)
        self.assertEqual(self.api("catrules", {"category": "x", "move_to": "/opt/etc/init.d"}, me), (403, {"error": "file", "code": "not_allowed"}))
        self.assertEqual(self.api("torrent", {"h": "a" * 40, "a": "move", "path": "/opt/etc"}, me)[0], 403)

    def test_a_folder_of_the_system_cannot_be_given(self) -> None:
        self.assertEqual(self.api("pin", {"pin": self.PIN}, self.owner)[0], 200)
        good = {"a": "add", "name": "Yeni", "password": "baska-parola", "sections": ["files"]}
        for bad in ("/", str(self.base)):
            self.assertEqual(self.api("accounts", {**good, "dirs": [bad]}, self.owner), (400, {"error": "field", "field": "dirs"}))
        self.assertEqual(self.api("accounts", {**good, "dirs": [str(self.disk / "Films")]}, self.owner)[0], 200)
        seen = self.api("accounts", who=self.owner)[1]
        self.assertEqual(seen["list"][1]["dirs"], [os.path.realpath(self.disk / "Films")])
        self.assertEqual(sorted(f["n"] for f in seen["folders"]), ["Films", "Private"])

    def test_one_disk_for_everything_offers_its_other_folders(self) -> None:
        (self.base.parent / "Diziler").mkdir(exist_ok=True)
        with mock.patch.object(type(self.host.router), "_fm_storages", return_value=[{"path": str(self.base.parent), "total": 1, "used": 0, "free": 1}]):
            names = [f["n"] for f in self.api("accounts", who=self.owner)[1]["folders"]]
        self.assertIn("Diziler", names)
        self.assertNotIn(self.base.name, names)

    def test_the_owner_needs_the_pin_for_the_bots_files_and_to_empty_the_trash(self) -> None:
        conf = str(self.base / "config.json")
        for name, body in ((f"filetext?path={conf}", None), ("filelink", {"path": conf}), ("filelink", {"path": str(self.base.parent)}),
                           ("files", {"a": "trash", "paths": [conf]}), ("trash", {"a": "empty"})):
            self.assertEqual(self.api(name, body, self.owner), (423, {"error": "pin"}), name)
        self.assertEqual(self.api("pin", {"pin": self.PIN}, self.owner)[0], 200)
        self.assertIn("web", json.loads(self.api(f"filetext?path={conf}", who=self.owner)[1]["text"]))
        self.assertEqual(self.api("trash", {"a": "empty"}, self.owner)[0], 200)


if __name__ == "__main__":
    unittest.main()
