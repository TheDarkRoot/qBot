"""Telegram File Manager UI: rendering, navigation, and that destructive actions go through the core."""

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

    def tearDown(self) -> None:
        self._td.cleanup()

    def _cbids(self, markup: dict) -> list[str]:
        return [b["callback_data"] for row in markup["inline_keyboard"] for b in row if "callback_data" in b]


class RenderTests(FmUiBase):
    def test_opens_at_root_lists_entries(self) -> None:
        text, markup = self.r.render_filemanager(100)
        self.assertIn("sub", text)
        self.assertIn("a.txt", text)
        cbs = self._cbids(markup)
        self.assertIn("fm:up", cbs)
        self.assertTrue(any(c.startswith("fm:cd:") for c in cbs))   # the sub dir is enterable

    def test_readonly_hides_write_tools(self) -> None:
        self.r._filemanager = FileManager(roots=[self.root], allow_write=False)
        text, markup = self.r.render_filemanager(100)
        cbs = self._cbids(markup)
        self.assertNotIn("fm:mkd", cbs)       # no "new folder" button
        self.assertIn("🔒", text)             # read-only note shown


class ActionTests(FmUiBase):
    def test_mkdir_and_rename_and_delete_via_input(self) -> None:
        self.r.render_filemanager(100)     # load state at root
        # mkdir
        self.r._input_fm(100, "fm:mkdir", 5, "fresh", {}, cancelled=False)
        self.assertTrue(os.path.isdir(os.path.join(self.root, "fresh")))
        # rename a.txt -> z.txt
        self.r._input_fm(100, "fm:rename", 5, "z.txt", {"path": os.path.join(self.root, "a.txt")}, cancelled=False)
        self.assertTrue(os.path.exists(os.path.join(self.root, "z.txt")))

    def test_delete_entry_by_index(self) -> None:
        self.r.render_filemanager(100)
        st = self.r._fm_get(100)
        idx = next(i for i, e in enumerate(st["entries"]) if e.name == "a.txt")
        self.r._fm_do_delete(100, 5, "cb", idx, recursive=False)
        self.assertFalse(os.path.exists(os.path.join(self.root, "a.txt")))

    def test_move_flow(self) -> None:
        self.r.render_filemanager(100)
        st = self.r._fm_get(100)
        idx = next(i for i, e in enumerate(st["entries"]) if e.name == "a.txt")
        self.r._fm_mark_move(100, 5, "cb", idx)
        self.assertTrue(self.r._fm_get(100)["move_src"].endswith("a.txt"))
        # navigate into sub, then paste
        sidx = next(i for i, e in enumerate(self.r._fm_get(100)["entries"]) if e.name == "sub")
        self.r._fm_enter(100, 5, "cb", sidx)
        self.r._fm_paste(100, 5, "cb")
        self.assertTrue(os.path.exists(os.path.join(self.root, "sub", "a.txt")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "a.txt")))




if __name__ == "__main__":
    unittest.main()
