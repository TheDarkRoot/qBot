"""File properties, EXIF and the File Manager views."""

from __future__ import annotations

import struct
import unittest
import zlib
from typing import Any
from unittest import mock

from core import fileprops
from core.filemanager import FileManager, FileManagerError
from tests.helpers import _cbs, bare_router, full_router, tmpdir


class FmStoragePercentTests(unittest.TestCase):
    """v2.41.1: File Manager storages view must show real usage %, not 0 for every disk."""

    def test_storage_percent_uses_used_pct(self) -> None:
        r = bare_router()
        fake = [{"label": "USB HDD", "display_path": "/opt", "path": "/opt",
                 "used_pct": 73.4, "free_pct": 26.6, "free": 26_000_000, "total": 100_000_000}]
        with mock.patch.object(r, "_fm_storages", return_value=fake), \
             mock.patch.object(r, "_fm_trash_items", return_value=[]):
            text, mk = r._fm_storages_view(100)
        self.assertIn("%73", text)                     # rounded used_pct, not %0
        labels = [b["text"] for row in mk["inline_keyboard"] for b in row
                  if b.get("callback_data", "").startswith("fm:st:")]
        self.assertTrue(any("%73" in lbl for lbl in labels))
        self.assertNotIn("%0 ", text)


def _tiff(ifd0: dict[int, Any], exif: dict[int, Any], gps: dict[int, Any]) -> bytes:
    """A little-endian TIFF block. A value is a text, a number (SHORT), bytes or a list of (numerator, denominator)."""
    out = bytearray(b"II*\x00" + struct.pack("<I", 8))

    def add_ifd(tags: dict[int, Any]) -> dict[int, int]:
        at: dict[int, int] = {}
        start = len(out)
        out.extend(struct.pack("<H", len(tags)) + bytes(12 * len(tags) + 4))
        for i, (tag, value) in enumerate(sorted(tags.items())):
            pos = start + 2 + 12 * i
            at[tag] = pos + 8
            if isinstance(value, int):
                out[pos:pos + 12] = struct.pack("<HHIHH", tag, 3, 1, value, 0)
                continue
            if isinstance(value, bytes):
                typ, num, raw = 7, len(value), value
            elif isinstance(value, str):
                typ, num, raw = 2, len(value) + 1, value.encode() + b"\x00"
            else:
                typ = 10 if any(n < 0 for n, _d in value) else 5
                num, raw = len(value), b"".join(struct.pack("<ii" if typ == 10 else "<II", *v) for v in value)
            out[pos:pos + 12] = struct.pack("<HHI", tag, typ, num) + (raw.ljust(4, b"\x00") if len(raw) <= 4 else struct.pack("<I", len(out)))
            if len(raw) > 4:
                out.extend(raw)
        return at

    where = add_ifd({**ifd0, 0x8769: 0, 0x8825: 0})
    for pointer, tags in ((0x8769, exif), (0x8825, gps)):
        out[where[pointer]:where[pointer] + 4] = struct.pack("<I", len(out))
        add_ifd(tags)
    return bytes(out)


def _heic(tiff: bytes) -> bytes:
    """The smallest HEIC container with an Exif item: ftyp, meta (size, iinf, iloc) and the EXIF data in mdat."""
    def box(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", 8 + len(body)) + kind + body

    exif = struct.pack(">I", 6) + b"Exif\x00\x00" + tiff
    ispe = box(b"iprp", box(b"ipco", box(b"ispe", bytes(4) + struct.pack(">II", 4000, 3000))))
    iinf = box(b"iinf", bytes(4) + struct.pack(">H", 1) + box(b"infe", b"\x02\x00\x00\x00" + struct.pack(">HH", 1, 0) + b"Exif\x00"))

    def meta(offset: int) -> bytes:   # iloc version 1: item 1, one extent
        iloc = box(b"iloc", b"\x01\x00\x00\x00\x44\x00" + struct.pack(">HHHHHII", 1, 1, 0, 0, 1, offset, len(exif)))
        return box(b"meta", bytes(4) + iinf + iloc + ispe)

    head = box(b"ftyp", b"heic" + bytes(4) + b"mif1heic")
    return head + meta(len(head) + len(meta(0)) + 8) + box(b"mdat", exif)


# A phone photo: camera, exposure and place.
PHOTO = _tiff(
    {0x010F: "samsung", 0x0110: "Galaxy S24 Ultra", 0x0112: 6, 0x011A: [(72, 1)], 0x011B: [(72, 1)], 0x0128: 2,
     0x0131: "S928B", 0x0132: "2026:07:14 18:30:00"},
    {0x9000: b"0220", 0x927C: b"maker notes", 0x829A: [(1, 120)], 0x829D: [(17, 10)], 0x8822: 2, 0x8827: 50, 0x9003: "2026:07:14 18:30:00",
     0x9004: "2026:07:14 18:30:00", 0x9010: "+03:00", 0x9201: [(6907, 1000)], 0x9202: [(153, 100)], 0x9203: [(5, 2)],
     0x9204: [(-1, 3)], 0x9205: [(153, 100)], 0x9207: 2, 0x9209: 0, 0x920A: [(63, 10)], 0xA001: 1, 0xA002: 4000,
     0xA003: 3000, 0xA402: 0, 0xA403: 0, 0xA404: [(1, 1)], 0xA405: 23, 0xA406: 0},
    {0x0000: bytes([2, 3, 0, 0]), 0x0006: [(125, 1)], 0x0001: "N", 0x0002: [(41, 1), (0, 1), (30, 1)], 0x0003: "W", 0x0004: [(28, 1), (30, 1), (0, 1)]})


def _png(w: int, h: int) -> bytes:
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)

    def chunk(typ: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + typ + data + struct.pack(">I", zlib.crc32(typ + data) & 0xffffffff)
    return sig + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")


class FilePropsTests(unittest.TestCase):
    def test_make_file_and_overwrite_guard(self) -> None:
        d = tmpdir()
        fm = FileManager(roots=[str(d)])
        p = fm.make_file(str(d), "notes.txt")
        self.assertTrue(p.endswith("notes.txt"))
        self.assertTrue((d / "notes.txt").exists())
        with self.assertRaises(FileManagerError):
            fm.make_file(str(d), "notes.txt")

    def test_image_dimensions_and_type(self) -> None:
        d = tmpdir()
        png = d / "a.png"; png.write_bytes(_png(800, 600))
        self.assertEqual(fileprops.image_dimensions(str(png)), (800, 600))
        self.assertEqual(fileprops.type_label(str(png)), "PNG image")
        txt = d / "a.txt"; txt.write_text("hi")
        self.assertIsNone(fileprops.image_dimensions(str(txt)))
        self.assertEqual(fileprops.exif_tags(str(txt)), {})

    def test_bmp_and_jpeg_dimensions(self) -> None:
        d = tmpdir()
        bmp = d / "b.bmp"
        header = b"BM" + b"\x00" * 16 + struct.pack("<ii", 128, 64) + b"\x00" * 8
        bmp.write_bytes(header)
        self.assertEqual(fileprops.image_dimensions(str(bmp)), (128, 64))
        jpg = d / "c.jpg"
        sof = b"\xff\xc0" + struct.pack(">H", 17) + b"\x08" + struct.pack(">HH", 240, 320) + b"\x03" + b"\x00" * 9
        jpg.write_bytes(b"\xff\xd8" + sof + b"\xff\xd9")
        self.assertEqual(fileprops.image_dimensions(str(jpg)), (320, 240))

    def test_jpeg_exif(self) -> None:
        d = tmpdir()
        # Little-endian TIFF with two inline tags: Orientation=1 (SHORT) and Make="A" (ASCII).
        ifd = struct.pack("<H", 2)
        ifd += struct.pack("<HHI", 0x0112, 3, 1) + struct.pack("<I", 1)        # Orientation = Normal
        ifd += struct.pack("<HHI", 0x010F, 2, 2) + b"A\x00\x00\x00"            # Make = "A"
        ifd += struct.pack("<I", 0)                                            # no next IFD
        tiff = b"II" + struct.pack("<H", 0x2A) + struct.pack("<I", 8) + ifd
        body = b"Exif\x00\x00" + tiff
        app1 = b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body
        jpg = d / "e.jpg"; jpg.write_bytes(b"\xff\xd8" + app1 + b"\xff\xd9")
        tags = fileprops.exif_tags(str(jpg))
        self.assertEqual(tags.get("Orientation"), "Normal")
        self.assertEqual(tags.get("Make"), "A")


class FileManagerUITests(unittest.TestCase):
    def setUp(self) -> None:
        self.r = full_router()
        self.r._fm_enabled = True
        self.d = tmpdir()
        (self.d / "pic.png").write_bytes(_png(320, 240))
        self.r._filemanager = FileManager(roots=[str(self.d)], allow_write=True)
        self.r._fm_get(7)["dir"] = str(self.d)
        self.r._fm_load(7, str(self.d))

    def test_new_menu_has_file_button(self) -> None:
        self.r._cb_fm_edit(7, 2, "1", 7, "new", -1)
        self.assertIn("fm:mkf", _cbs(self.r._tg.edits[-1]["markup"]))

    def test_entry_menu_has_properties(self) -> None:
        _t, mk = self.r._fm_entry_menu(7, 0)
        self.assertTrue(any(c.startswith("fm:pr:") for c in _cbs(mk)))

    def test_properties_render(self) -> None:
        # find the pic.png index
        entries = self.r._fm_get(7)["entries"]
        idx = next(i for i, e in enumerate(entries) if e.name == "pic.png")
        text, _mk = self.r._fm_properties(7, idx)
        self.assertIn("320×240", text)
        self.assertIn("pic.png", text)


class FmPropsExifTests(unittest.TestCase):
    def setUp(self) -> None:
        self.r = full_router()
        self.r._update_msg = lambda *a, **k: None
        self.r._fm_enabled = True
        self.d = tmpdir()
        sub = self.d / "sub"
        sub.mkdir()
        (sub / "a.txt").write_text("hello")
        (self.d / "b.txt").write_text("x" * 100)
        self.r._filemanager = FileManager(roots=[str(self.d)], allow_write=True)
        self.r._fm_get(7)["dir"] = str(self.d)
        self.r._fm_load(7, str(self.d))

    def test_folder_properties_show_size_and_content(self) -> None:
        entries = self.r._fm_get(7)["entries"]
        idx = next(i for i, e in enumerate(entries) if e.name == "sub")
        text, _mk = self.r._fm_properties(7, idx)
        self.assertIn("B)", text)          # byte count present
        self.assertRegex(text, r"\d")      # counts present

    def test_heic_exif_listing_and_button(self) -> None:
        (self.d / "photo.heic").write_bytes(_heic(PHOTO))
        self.r._fm_load(7, str(self.d))
        entries = self.r._fm_get(7)["entries"]
        idx = next(i for i, e in enumerate(entries) if e.name == "photo.heic")
        # v2.43.1: entry menu is [download, properties]; EXIF lives inside the Properties screen.
        _t, mk = self.r._fm_entry_menu(7, idx)
        self.assertTrue(any(c == f"fm:pr:{idx}" for c in _cbs(mk)))
        _t2, mk_pr = self.r._fm_properties(7, idx)
        self.assertTrue(any(c.startswith("fm:ex:") for c in _cbs(mk_pr)))
        # EXIF screen lists real camera metadata from the HEIC
        text, _mk3 = self.r._fm_exif(7, idx)
        self.assertIn("samsung", text)
        self.assertIn("Galaxy S24 Ultra", text)

    def test_heic_values_are_readable(self) -> None:
        path = self.d / "values.heic"
        path.write_bytes(_heic(PHOTO))
        tags = fileprops.all_metadata(str(path))
        for name, value in {"Model": "Galaxy S24 Ultra", "Orientation": "90° CW", "ExposureTime": "1/120", "FNumber": "f/1.7",
                            "ISO": "50", "FocalLength": "6.3 mm", "FocalLengthIn35mmFilm": "23 mm",
                            "ShutterSpeedValue": "1/120", "ExposureBiasValue": "-0.3 EV", "BrightnessValue": "2.50",
                            "XResolution": "72", "Resolution": "4000×3000"}.items():
            self.assertEqual(tags.get(name), value, name)
        self.assertIn("41.008333", " ".join(tags.values()))
        self.assertEqual(tags.get("ExifVersion"), "0220")
        self.assertTrue([k for k, v in tags.items() if "ltitude" in k and "125" in v])
        self.assertIn("-28.5", " ".join(tags.values()))   # west is negative

    def test_long_exif_list_has_pages(self) -> None:
        (self.d / "photo.heic").write_bytes(_heic(PHOTO))
        self.r._fm_load(7, str(self.d))
        idx = next(i for i, e in enumerate(self.r._fm_get(7)["entries"]) if e.name == "photo.heic")
        first, mk = self.r._fm_exif(7, idx)
        self.assertIn(f"fm:exp:{idx}:1", _cbs(mk))
        second, mk2 = self.r._fm_exif(7, idx, 1)
        self.assertIn(f"fm:exp:{idx}:0", _cbs(mk2))
        self.assertNotEqual(first, second)


if __name__ == "__main__":
    unittest.main()
