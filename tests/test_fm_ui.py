"""Telegram File Manager UI (v2.37 redesign): dir view, action menu, trash, move/copy, mkdir/rename."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from core.filemanager import FileManager
from tests.helpers import bare_router


class FmUiBase(unittest.TestCase):
    def setUp(self) -> None:
        self._td = TemporaryDirectory()
        self.root = os.path.realpath(self._td.name)
        (Path(self.root) / "a.txt").write_text("hello", encoding="utf-8")
        (Path(self.root) / "sub").mkdir()
        (Path(self.root) / "sub" / "b.txt").write_text("x", encoding="utf-8")
        self.r = bare_router()
        self.r._filemanager = FileManager(roots=[self.root], allow_write=True)
        self.r._fm_enabled = True
        self.r._fm_load(100, self.root)   # start inside the test root

    def tearDown(self) -> None:
        self._td.cleanup()

    def _cbids(self, markup: dict) -> list[str]:
        return [b["callback_data"] for row in markup["inline_keyboard"] for b in row if "callback_data" in b]

    def _idx_of(self, name: str) -> int:
        entries = self.r._fm_get(100)["entries"]
        return next(i for i, e in enumerate(entries) if e.name == name)


class DirViewTests(FmUiBase):
    def test_two_columns_and_nav(self) -> None:
        _text, mk = self.r._fm_dir_view(100)
        cbs = self._cbids(mk)
        self.assertTrue(any(c.startswith("fm:e:") for c in cbs))   # entries open an action menu
        self.assertIn("fm:up", cbs)
        self.assertIn("fm:m", cbs)          # back -> storages
        self.assertIn("mn:home", cbs)
        # entry rows are two-per-row
        entry_rows = [r for r in mk["inline_keyboard"] if r and r[0].get("callback_data", "").startswith("fm:e:")]
        self.assertTrue(any(len(r) == 2 for r in entry_rows))

    def test_entry_menu_for_file_and_folder(self) -> None:
        _t, mk = self.r._fm_entry_menu(100, self._idx_of("a.txt"))
        cbs = self._cbids(mk)
        self.assertTrue(any(c.startswith("fm:dl:") for c in cbs))   # file: download
        _t2, mk2 = self.r._fm_entry_menu(100, self._idx_of("sub"))
        cbs2 = self._cbids(mk2)
        self.assertTrue(any(c.startswith("fm:op:") for c in cbs2))  # folder: open


class ActionTests(FmUiBase):
    def test_open_folder(self) -> None:
        self.r._fm_open_dir(100, 5, "cb", self._idx_of("sub"))
        self.assertTrue(self.r._fm_get(100)["dir"].endswith("sub"))

    def test_mkdir_and_rename(self) -> None:
        self.r._input_fm(100, "fm:mkdir", 5, "fresh", {}, cancelled=False)
        self.assertTrue(os.path.isdir(os.path.join(self.root, "fresh")))
        self.r._input_fm(100, "fm:rename", 5, "z.txt", {"path": os.path.join(self.root, "a.txt")}, cancelled=False)
        self.assertTrue(os.path.exists(os.path.join(self.root, "z.txt")))

    def test_copy_flow(self) -> None:
        self.r._fm_clip(100, 5, "cb", self._idx_of("a.txt"), "cp")
        self.assertEqual(self.r._fm_get(100)["clip"][1], "cp")
        self.r._fm_open_dir(100, 5, "cb", self._idx_of("sub"))
        self.r._fm_paste(100, 5, "cb")
        self.assertTrue(os.path.exists(os.path.join(self.root, "sub", "a.txt")))
        self.assertTrue(os.path.exists(os.path.join(self.root, "a.txt")))   # copy keeps original

    def test_trash_and_restore(self) -> None:
        self.r._fm_trash_entry(100, 5, "cb", self._idx_of("a.txt"))
        self.assertFalse(os.path.exists(os.path.join(self.root, "a.txt")))
        _t, _mk = self.r._fm_trash_view(100)
        self.assertEqual(len(self.r._fm_get(100)["trash"]), 1)
        self.r._fm_trash_action(100, 5, "cb", 0, restore=True)
        self.assertTrue(os.path.exists(os.path.join(self.root, "a.txt")))


if __name__ == "__main__":
    unittest.main()
