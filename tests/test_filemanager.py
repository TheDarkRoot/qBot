"""Core FileManager: listing, reads, guarded writes, and the path-safety that both front-ends rely on."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from core.filemanager import (
    ERR_EXISTS,
    ERR_INVALID_NAME,
    ERR_IS_DIR,
    ERR_NOT_ALLOWED,
    ERR_NOT_DIR,
    ERR_NOT_FOUND,
    ERR_TOO_LARGE,
    FileManager,
    FileManagerError,
)


class FileManagerTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._td = TemporaryDirectory()
        self.root = os.path.realpath(self._td.name)
        self.fm = FileManager(roots=[self.root], allow_write=True)
        # root/
        #   a.txt (5 bytes)
        #   sub/ b.txt
        (Path(self.root) / "a.txt").write_text("hello", encoding="utf-8")
        (Path(self.root) / "sub").mkdir()
        (Path(self.root) / "sub" / "b.txt").write_text("world!!", encoding="utf-8")

    def tearDown(self) -> None:
        self._td.cleanup()

    def p(self, *parts: str) -> str:
        return os.path.join(self.root, *parts)


class ListingTests(FileManagerTestBase):
    def test_list_dirs_first_then_files(self) -> None:
        real, entries = self.fm.list_dir(self.root)
        self.assertEqual(real, self.root)
        self.assertEqual([e.name for e in entries], ["sub", "a.txt"])
        a = next(e for e in entries if e.name == "a.txt")
        self.assertFalse(a.is_dir)
        self.assertEqual(a.size, 5)

    def test_list_missing_and_file_as_dir(self) -> None:
        with self.assertRaises(FileManagerError) as c:
            self.fm.list_dir(self.p("nope"))
        self.assertEqual(c.exception.code, ERR_NOT_FOUND)
        with self.assertRaises(FileManagerError) as c:
            self.fm.list_dir(self.p("a.txt"))
        self.assertEqual(c.exception.code, ERR_NOT_DIR)

    def test_parent_never_escapes_root(self) -> None:
        self.assertEqual(self.fm.parent_of(self.p("sub", "b.txt")), self.p("sub"))
        self.assertEqual(self.fm.parent_of(self.p("sub")), self.root)
        self.assertEqual(self.fm.parent_of(self.root), self.root)   # already at root: stays

    def test_default_dir(self) -> None:
        self.assertEqual(self.fm.default_dir(), self.root)
        self.assertEqual(FileManager(roots=["/a", "/b"]).default_dir(), "/")


class PathSafetyTests(FileManagerTestBase):
    def test_traversal_is_blocked(self) -> None:
        with self.assertRaises(FileManagerError) as c:
            self.fm.list_dir(self.p("..", ".."))
        self.assertEqual(c.exception.code, ERR_NOT_ALLOWED)

    @unittest.skipUnless(os.name == "posix", "symlink")
    def test_a_link_is_changed_itself_never_its_target(self) -> None:
        """Entware's commands are mostly links to one program: deleting a link must not take the program."""
        os.symlink(self.p("a.txt"), self.p("link"))
        self.fm.rename(self.p("link"), "link2")
        self.assertTrue(os.path.islink(self.p("link2")) and os.path.isfile(self.p("a.txt")))
        self.fm.move(self.p("link2"), self.p("sub"))
        self.assertTrue(os.path.islink(self.p("sub", "link2")))
        trashed = self.fm.trash(self.p("sub", "link2"))
        self.assertTrue(os.path.islink(trashed) and os.path.isfile(self.p("a.txt")))
        self.fm.restore(trashed)
        self.assertTrue(os.path.islink(self.p("sub", "link2")))
        self.fm.purge(self.fm.trash(self.p("sub", "link2")))
        os.symlink(self.p("a.txt"), self.p("link"))
        self.fm.delete(self.p("link"))
        self.assertTrue(os.path.isfile(self.p("a.txt")) and not os.path.lexists(self.p("link")))

    def test_move_to_another_disk_copies_first(self) -> None:
        import errno
        real_rename = os.rename

        def rename(a: str, b: str) -> None:
            if a == self.p("sub"):
                raise OSError(errno.EXDEV, "other disk")
            real_rename(a, b)
        os.mkdir(self.p("dst"))
        seen: list[int] = []
        with mock.patch("core.filemanager.os.rename", rename):
            self.fm.move(self.p("sub"), self.p("dst"), seen.append)
        self.assertTrue(os.path.isfile(self.p("dst", "sub", "b.txt")) and not os.path.exists(self.p("sub")) and seen)

    def test_no_room_and_folder_into_itself(self) -> None:
        with mock.patch("core.filemanager.shutil.disk_usage", return_value=mock.Mock(free=0)), self.assertRaises(FileManagerError) as ctx:
            self.fm.copy(self.p("a.txt"), self.p("sub"))
        self.assertEqual(ctx.exception.code, "no_space")
        for call in (self.fm.copy, self.fm.move):
            with self.assertRaises(FileManagerError) as ctx:
                call(self.p("sub"), self.p("sub"))
            self.assertEqual(ctx.exception.code, "inside_itself")

    def test_symlink_escape_is_blocked(self) -> None:
        with TemporaryDirectory() as outside:
            (Path(outside) / "secret.txt").write_text("x", encoding="utf-8")
            link = self.p("escape")
            os.symlink(outside, link)
            # The symlink itself is inside the root, but it resolves outside → refused.
            with self.assertRaises(FileManagerError) as c:
                self.fm.list_dir(link)
            self.assertEqual(c.exception.code, ERR_NOT_ALLOWED)

    def test_full_filesystem_root_allows_everything(self) -> None:
        fm = FileManager(roots=["/"], allow_write=False)
        real, _entries = fm.list_dir(self.root)   # any real path is within "/"
        self.assertEqual(real, self.root)


class ReadTests(FileManagerTestBase):
    def test_open_for_download_ok(self) -> None:
        real, size = self.fm.open_for_download(self.p("a.txt"))
        self.assertEqual((real, size), (self.p("a.txt"), 5))

    def test_open_for_download_dir_and_toolarge(self) -> None:
        with self.assertRaises(FileManagerError) as c:
            self.fm.open_for_download(self.p("sub"))
        self.assertEqual(c.exception.code, ERR_IS_DIR)
        with self.assertRaises(FileManagerError) as c:
            self.fm.open_for_download(self.p("a.txt"), max_bytes=4)
        self.assertEqual(c.exception.code, ERR_TOO_LARGE)


class WriteTests(FileManagerTestBase):
    def test_rename(self) -> None:
        self.fm.rename(self.p("a.txt"), "renamed.txt")
        self.assertTrue(os.path.exists(self.p("renamed.txt")))
        self.assertFalse(os.path.exists(self.p("a.txt")))

    def test_rename_rejects_bad_name_and_overwrite(self) -> None:
        for bad in ("../x", "a/b", "", ".."):
            with self.assertRaises(FileManagerError) as c:
                self.fm.rename(self.p("a.txt"), bad)
            self.assertEqual(c.exception.code, ERR_INVALID_NAME)
        (Path(self.root) / "taken.txt").write_text("x", encoding="utf-8")
        with self.assertRaises(FileManagerError) as c:
            self.fm.rename(self.p("a.txt"), "taken.txt")
        self.assertEqual(c.exception.code, ERR_EXISTS)

    def test_move(self) -> None:
        self.fm.move(self.p("a.txt"), self.p("sub"))
        self.assertTrue(os.path.exists(self.p("sub", "a.txt")))

    def test_move_rejects_overwrite_and_nondir(self) -> None:
        (Path(self.root) / "sub" / "a.txt").write_text("x", encoding="utf-8")
        with self.assertRaises(FileManagerError) as c:
            self.fm.move(self.p("a.txt"), self.p("sub"))
        self.assertEqual(c.exception.code, ERR_EXISTS)
        with self.assertRaises(FileManagerError) as c:
            self.fm.move(self.p("sub", "b.txt"), self.p("a.txt"))
        self.assertEqual(c.exception.code, ERR_NOT_DIR)

    def test_make_dir(self) -> None:
        self.fm.make_dir(self.root, "fresh")
        self.assertTrue(os.path.isdir(self.p("fresh")))

    def test_delete_file_and_empty_dir(self) -> None:
        self.fm.delete(self.p("a.txt"))
        self.assertFalse(os.path.exists(self.p("a.txt")))
        self.fm.make_dir(self.root, "empty")
        self.fm.delete(self.p("empty"))
        self.assertFalse(os.path.exists(self.p("empty")))

    def test_delete_nonempty_needs_recursive(self) -> None:
        with self.assertRaises(FileManagerError) as c:
            self.fm.delete(self.p("sub"))
        self.assertEqual(c.exception.code, ERR_IS_DIR)
        self.fm.delete(self.p("sub"), recursive=True)
        self.assertFalse(os.path.exists(self.p("sub")))

    def test_delete_refuses_root(self) -> None:
        with self.assertRaises(FileManagerError) as c:
            self.fm.delete(self.root, recursive=True)
        self.assertEqual(c.exception.code, ERR_NOT_ALLOWED)

    def test_copy_file_and_dir(self) -> None:
        self.fm.copy(self.p("a.txt"), self.p("sub"))
        self.assertTrue(os.path.exists(self.p("sub", "a.txt")))
        self.assertTrue(os.path.exists(self.p("a.txt")))      # original stays
        self.fm.make_dir(self.root, "dst")
        self.fm.copy(self.p("sub"), self.p("dst"))
        self.assertTrue(os.path.exists(self.p("dst", "sub", "b.txt")))

    def test_copy_refuses_overwrite(self) -> None:
        self.fm.copy(self.p("a.txt"), self.p("sub"))          # first copy ok
        with self.assertRaises(FileManagerError) as c:
            self.fm.copy(self.p("a.txt"), self.p("sub"))      # second would overwrite
        self.assertEqual(c.exception.code, ERR_EXISTS)


class TrashTests(FileManagerTestBase):
    def test_trash_then_restore(self) -> None:
        self.fm.trash(self.p("a.txt"))
        self.assertFalse(os.path.exists(self.p("a.txt")))       # gone from its place
        items = self.fm.list_trash()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["display"], "a.txt")
        self.assertEqual(items[0]["original"], self.p("a.txt"))
        self.fm.restore(items[0]["path"])
        self.assertTrue(os.path.exists(self.p("a.txt")))        # back where it was
        self.assertEqual(self.fm.list_trash(), [])

    def test_trash_hidden_from_listing(self) -> None:
        self.fm.trash(self.p("a.txt"))
        _real, entries = self.fm.list_dir(self.root)
        self.assertNotIn(".qbot_trash", [e.name for e in entries])

    def test_purge_and_empty(self) -> None:
        self.fm.trash(self.p("a.txt"))
        self.fm.trash(self.p("sub"))
        self.assertEqual(len(self.fm.list_trash()), 2)
        removed = self.fm.empty_trash()
        self.assertEqual(removed, 2)
        self.assertEqual(self.fm.list_trash(), [])

    def test_restore_refuses_when_original_exists(self) -> None:
        self.fm.trash(self.p("a.txt"))
        (Path(self.root) / "a.txt").write_text("new", encoding="utf-8")   # recreate at the original path
        with self.assertRaises(FileManagerError) as c:
            self.fm.restore(self.fm.list_trash()[0]["path"])
        self.assertEqual(c.exception.code, ERR_EXISTS)


class ReadOnlyWriteTests(FileManagerTestBase):
    def test_readonly_blocks_writes(self) -> None:
        ro = FileManager(roots=[self.root], allow_write=False)
        for op in (lambda: ro.rename(self.p("a.txt"), "z.txt"),
                   lambda: ro.delete(self.p("a.txt")),
                   lambda: ro.move(self.p("a.txt"), self.p("sub")),
                   lambda: ro.make_dir(self.root, "z")):
            with self.assertRaises(FileManagerError) as c:
                op()
            self.assertEqual(c.exception.code, ERR_NOT_ALLOWED)
        self.assertTrue(os.path.exists(self.p("a.txt")))   # nothing changed


if __name__ == "__main__":
    unittest.main()
