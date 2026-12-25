"""File properties helpers (v2.42.0 / v2.43.0, D3): a type label, image dimensions, folder statistics and a
standard-library EXIF/metadata reader that covers JPEG **and HEIC/HEIF**.

Everything is best-effort and from the standard library only (no extra packages on Entware): a malformed or
unsupported file yields an empty result rather than an exception. ``all_metadata`` returns an ordered,
human-readable mapping suitable both for on-screen listing and for a downloadable text dump."""

from __future__ import annotations

import os
import struct
from collections.abc import Iterator
from typing import Any, BinaryIO

IMAGE_EXTS = {"jpg", "jpeg", "png", "gif", "bmp", "webp", "tif", "tiff", "heic", "heif", "avif"}

_TYPE_BY_EXT = {
    "jpg": "JPEG image", "jpeg": "JPEG image", "png": "PNG image", "gif": "GIF image",
    "bmp": "BMP image", "webp": "WebP image", "tif": "TIFF image", "tiff": "TIFF image",
    "heic": "HEIC image", "heif": "HEIF image", "avif": "AVIF image", "svg": "SVG image",
    "mp4": "MP4 video", "mkv": "Matroska video", "avi": "AVI video", "mov": "QuickTime video",
    "webm": "WebM video", "mp3": "MP3 audio", "flac": "FLAC audio", "wav": "WAV audio",
    "ogg": "OGG audio", "m4a": "M4A audio", "pdf": "PDF document", "epub": "EPUB book",
    "txt": "Text file", "log": "Log file", "json": "JSON file", "xml": "XML file", "csv": "CSV file",
    "zip": "ZIP archive", "rar": "RAR archive", "7z": "7-Zip archive", "gz": "gzip archive",
    "tar": "TAR archive", "iso": "Disk image", "torrent": "Torrent file", "sh": "Shell script", "py": "Python script",
}

# EXIF/TIFF tag id -> name, across IFD0, the Exif sub-IFD and the GPS IFD.
_TAGS = {
    0x0100: "ImageWidth", 0x0101: "ImageLength", 0x010F: "Make", 0x0110: "Model",
    0x0112: "Orientation", 0x011A: "XResolution", 0x011B: "YResolution", 0x0128: "ResolutionUnit",
    0x0131: "Software", 0x0132: "DateTime", 0x013B: "Artist", 0x8298: "Copyright",
    0x829A: "ExposureTime", 0x829D: "FNumber", 0x8822: "ExposureProgram", 0x8827: "ISO",
    0x9000: "ExifVersion", 0x9003: "DateTimeOriginal", 0x9004: "DateTimeDigitized",
    0x9010: "OffsetTime", 0x9011: "OffsetTimeOriginal", 0x9201: "ShutterSpeedValue",
    0x9202: "ApertureValue", 0x9203: "BrightnessValue", 0x9204: "ExposureBiasValue",
    0x9205: "MaxApertureValue", 0x9207: "MeteringMode", 0x9208: "LightSource", 0x9209: "Flash",
    0x920A: "FocalLength", 0xA001: "ColorSpace", 0xA002: "PixelXDimension", 0xA003: "PixelYDimension",
    0xA402: "ExposureMode", 0xA403: "WhiteBalance", 0xA404: "DigitalZoomRatio",
    0xA405: "FocalLengthIn35mmFilm", 0xA406: "SceneCaptureType", 0xA420: "ImageUniqueID",
    0xA433: "LensMake", 0xA434: "LensModel",
}
_GPS_TAGS = {
    0x0000: "GPSVersion", 0x0001: "GPSLatitudeRef", 0x0002: "GPSLatitude", 0x0003: "GPSLongitudeRef",
    0x0004: "GPSLongitude", 0x0005: "GPSAltitudeRef", 0x0006: "GPSAltitude", 0x0007: "GPSTimeStamp",
    0x001D: "GPSDateStamp",
}
_EXIF_IFD_PTR = 0x8769
_GPS_IFD_PTR = 0x8825

_ENUM = {
    "Orientation": {1: "Normal", 2: "Mirror H", 3: "180°", 4: "Mirror V", 5: "Mirror H 270° CW",
                    6: "90° CW", 7: "Mirror H 90° CW", 8: "270° CW"},
    "ResolutionUnit": {1: "None", 2: "inches", 3: "cm"},
    "ExposureProgram": {0: "Not defined", 1: "Manual", 2: "Normal", 3: "Aperture priority",
                        4: "Shutter priority", 5: "Creative", 6: "Action", 7: "Portrait", 8: "Landscape"},
    "MeteringMode": {0: "Unknown", 1: "Average", 2: "Center-weighted", 3: "Spot", 4: "Multi-spot",
                     5: "Pattern", 6: "Partial", 255: "Other"},
    "ExposureMode": {0: "Auto", 1: "Manual", 2: "Auto bracket"},
    "WhiteBalance": {0: "Auto", 1: "Manual"},
    "ColorSpace": {1: "sRGB", 65535: "Uncalibrated"},
    "SceneCaptureType": {0: "Standard", 1: "Landscape", 2: "Portrait", 3: "Night"},
    "Flash": {0: "No flash", 1: "Flash", 5: "Flash, no return", 7: "Flash, return",
              9: "Flash (compulsory)", 16: "No flash (off)", 24: "No flash (auto)", 25: "Flash (auto)"},
    "LightSource": {0: "Unknown", 1: "Daylight", 2: "Fluorescent", 3: "Tungsten", 4: "Flash"},
}


def is_image(path: str) -> bool:
    ext = path.rsplit(".", 1)[-1].lower() if "." in os.path.basename(path) else ""
    return ext in IMAGE_EXTS


def type_label(path: str) -> str:
    ext = path.rsplit(".", 1)[-1].lower() if "." in os.path.basename(path) else ""
    if ext in _TYPE_BY_EXT:
        return _TYPE_BY_EXT[ext]
    return f"{ext.upper()} file" if ext else "File"


def dir_stats(path: str, max_entries: int = 200_000) -> tuple[int, int, int]:
    """Recursively total a folder's bytes and count sub-folders and files (v2.43.0, D3). Bounded by
    ``max_entries`` so a pathological tree can't hang the router; symlinks are not followed."""
    total = n_dirs = n_files = 0
    seen = 0
    try:
        for root, dirs, files in os.walk(path, followlinks=False):
            n_dirs += len(dirs)
            for name in files:
                n_files += 1
                seen += 1
                try:
                    total += os.path.getsize(os.path.join(root, name))
                except OSError:
                    pass
                if seen >= max_entries:
                    return total, n_dirs, n_files
    except OSError:
        pass
    return total, n_dirs, n_files


# ---------------------------------------------------------------- dimensions

def image_dimensions(path: str) -> tuple[int, int] | None:
    """(width, height) for PNG/GIF/BMP/JPEG/WebP, or from EXIF for HEIC, else None."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(32)
            if head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR":
                w, h = struct.unpack(">II", head[16:24])
                return int(w), int(h)
            if head[:6] in (b"GIF87a", b"GIF89a"):
                w, h = struct.unpack("<HH", head[6:10])
                return int(w), int(h)
            if head[:2] == b"BM":
                w, h = struct.unpack("<ii", head[18:26])
                return int(w), abs(int(h))
            if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
                return _webp_dimensions(head)
            if head[:2] == b"\xff\xd8":
                return _jpeg_dimensions(fh)
    except (OSError, struct.error, ValueError):
        return None
    # HEIC/HEIF: fall back to the EXIF pixel dimensions
    tags = exif_tags(path)
    w = tags.get("PixelXDimension") or tags.get("ImageWidth")
    h = tags.get("PixelYDimension") or tags.get("ImageLength")
    if isinstance(w, int) and isinstance(h, int):
        return w, h
    return None


def _webp_dimensions(head: bytes) -> tuple[int, int] | None:
    fmt = head[12:16]
    try:
        if fmt == b"VP8 ":
            w, h = struct.unpack("<HH", head[26:30])
            return int(w & 0x3FFF), int(h & 0x3FFF)
        if fmt == b"VP8L":
            bits = int.from_bytes(head[21:25], "little")
            return int((bits & 0x3FFF) + 1), int(((bits >> 14) & 0x3FFF) + 1)
        if fmt == b"VP8X":
            w = int.from_bytes(head[24:27], "little") + 1
            h = int.from_bytes(head[27:30], "little") + 1
            return w, h
    except (struct.error, ValueError):
        return None
    return None


def _jpeg_dimensions(fh: BinaryIO) -> tuple[int, int] | None:
    fh.seek(2)
    while True:
        marker = fh.read(2)
        if len(marker) < 2 or marker[0] != 0xFF:
            return None
        seg = marker[1]
        if 0xC0 <= seg <= 0xCF and seg not in (0xC4, 0xC8, 0xCC):
            fh.read(3)
            hw = fh.read(4)
            if len(hw) < 4:
                return None
            h, w = struct.unpack(">HH", hw)
            return int(w), int(h)
        length_raw = fh.read(2)
        if len(length_raw) < 2:
            return None
        fh.seek(struct.unpack(">H", length_raw)[0] - 2, os.SEEK_CUR)


# ---------------------------------------------------------------- EXIF payload location

def _jpeg_exif_payload(path: str) -> bytes | None:
    """The TIFF block from a JPEG's APP1 Exif segment."""
    with open(path, "rb") as fh:
        if fh.read(2) != b"\xff\xd8":
            return None
        while True:
            marker = fh.read(2)
            if len(marker) < 2 or marker[0] != 0xFF:
                return None
            seg = marker[1]
            length_raw = fh.read(2)
            if len(length_raw) < 2:
                return None
            length = struct.unpack(">H", length_raw)[0]
            body = fh.read(length - 2)
            if seg == 0xE1 and body[:6] == b"Exif\x00\x00":
                return body[6:]
            if seg == 0xDA:
                return None


def _iter_boxes(fh: BinaryIO, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    """Yield (box_type, payload_start, payload_end) for ISO-BMFF boxes in [start, end)."""
    pos = start
    while pos + 8 <= end:
        fh.seek(pos)
        header = fh.read(8)
        if len(header) < 8:
            return
        size = struct.unpack(">I", header[:4])[0]
        btype = header[4:8]
        hdr = 8
        if size == 1:
            ext = fh.read(8)
            if len(ext) < 8:
                return
            size = struct.unpack(">Q", ext)[0]
            hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr:
            return
        yield btype, pos + hdr, pos + size
        pos += size


def _heic_exif_payload(path: str) -> bytes | None:
    """Locate the Exif item in a HEIF/HEIC file (meta → iinf/iloc) and return its TIFF block."""
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        fsize = fh.tell()
        meta_range = None
        for btype, p0, p1 in _iter_boxes(fh, 0, fsize):
            if btype == b"meta":
                meta_range = (p0 + 4, p1)   # meta is a FullBox: skip 4 bytes of version/flags
                break
        if not meta_range:
            return None
        exif_item_id = None
        iloc_range = None
        for btype, p0, p1 in _iter_boxes(fh, meta_range[0], meta_range[1]):
            if btype == b"iinf":
                exif_item_id = _heic_find_exif_item(fh, p0, p1)
            elif btype == b"iloc":
                iloc_range = (p0, p1)
        if exif_item_id is None or iloc_range is None:
            return None
        loc = _heic_item_location(fh, iloc_range[0], iloc_range[1], exif_item_id)
        if loc is None:
            return None
        offset, length = loc
        if offset <= 0 or length <= 0 or offset + length > fsize:
            return None
        fh.seek(offset)
        data = fh.read(min(length, 256 * 1024))
    return _strip_exif_prefix(data)


def _heic_find_exif_item(fh: BinaryIO, start: int, end: int) -> int | None:
    fh.seek(start)
    ver_flags = fh.read(4)
    if len(ver_flags) < 4:
        return None
    version = ver_flags[0]
    cnt_size = 2 if version == 0 else 4
    fh.read(cnt_size)   # entry_count (we just scan the infe children instead)
    for btype, p0, p1 in _iter_boxes(fh, start + 4 + cnt_size, end):
        if btype != b"infe":
            continue
        fh.seek(p0)
        payload = fh.read(p1 - p0)
        if len(payload) < 4:
            continue
        iver = payload[0]
        if iver < 2:
            continue
        if iver == 2:
            item_id = struct.unpack(">H", payload[4:6])[0]
            item_type = payload[8:12]
        else:
            item_id = struct.unpack(">I", payload[4:8])[0]
            item_type = payload[10:14]
        if item_type == b"Exif":
            return int(item_id)
    return None


def _heic_item_location(fh: BinaryIO, start: int, end: int, want_id: int) -> tuple[int, int] | None:
    fh.seek(start)
    data = fh.read(end - start)
    if len(data) < 8:
        return None
    version = data[0]
    offset_size = data[4] >> 4
    length_size = data[4] & 0x0F
    base_offset_size = data[5] >> 4
    pos = 6
    if version < 2:
        item_count = struct.unpack(">H", data[pos:pos + 2])[0]
        pos += 2
    else:
        item_count = struct.unpack(">I", data[pos:pos + 4])[0]
        pos += 4

    def rd(size: int) -> int:
        nonlocal pos
        val = int.from_bytes(data[pos:pos + size], "big") if size else 0
        pos += size
        return val

    for _ in range(item_count):
        item_id = rd(2) if version < 2 else rd(4)
        if version in (1, 2):
            rd(2)   # construction_method
        rd(2)       # data_reference_index
        base_offset = rd(base_offset_size)
        extent_count = rd(2)
        extent = None
        for _e in range(extent_count):
            if version in (1, 2):
                rd(0)   # extent_index size here is index_size (0 in practice)
            ext_off = rd(offset_size)
            ext_len = rd(length_size)
            if extent is None:
                extent = (base_offset + ext_off, ext_len)
        if item_id == want_id and extent is not None:
            return extent
    return None


def _strip_exif_prefix(data: bytes) -> bytes | None:
    """From a HEIC Exif item payload, return the TIFF block (II.. / MM..)."""
    # Skip the 4-byte exif_tiff_header_offset, then an optional "Exif\0\0", then find the TIFF magic.
    for probe in (data[4:], data):
        idx = probe.find(b"Exif\x00\x00")
        cand = probe[idx + 6:] if idx != -1 else probe
        if cand[:2] in (b"II", b"MM"):
            return cand
    pos = data.find(b"MM\x00\x2a")
    if pos == -1:
        pos = data.find(b"II\x2a\x00")
    return data[pos:] if pos != -1 else None


# ---------------------------------------------------------------- TIFF parsing

def _rational(num: int, den: int) -> float:
    return num / den if den else 0.0


def _fmt_tag(name: str, value: Any) -> str:
    if name in _ENUM and isinstance(value, int):
        return _ENUM[name].get(value, str(value))
    if name in ("ExposureTime", "ShutterSpeedValue") and isinstance(value, tuple):
        n, d = value
        if name == "ShutterSpeedValue" and d:
            secs = 2 ** (-(n / d))
            return f"1/{round(1 / secs)}" if secs and secs < 1 else f"{secs:.1f}s"
        return f"1/{round(d / n)}" if n else "0"
    if name == "FNumber" and isinstance(value, tuple):
        return f"f/{_rational(*value):.1f}"
    if name in ("FocalLength",) and isinstance(value, tuple):
        return f"{_rational(*value):.1f} mm"
    if name == "FocalLengthIn35mmFilm":
        return f"{value} mm"
    if name == "ExposureBiasValue" and isinstance(value, tuple):
        return f"{_rational(*value):+.1f} EV"
    if name in ("ApertureValue", "MaxApertureValue", "BrightnessValue", "DigitalZoomRatio") and isinstance(value, tuple):
        return f"{_rational(*value):.2f}"
    if isinstance(value, tuple):
        n, d = value
        return f"{_rational(n, d):g}" if d not in (0, 1) else str(n)
    return str(value)


def _read_ifd(tiff: bytes, offset: int, end: str, tag_map: dict[int, str],
              out: dict[str, Any], pointers: dict[int, int]) -> None:
    if offset <= 0 or offset + 2 > len(tiff):
        return
    count = struct.unpack(end + "H", tiff[offset:offset + 2])[0]
    for i in range(count):
        base = offset + 2 + i * 12
        if base + 12 > len(tiff):
            break
        tag, typ, num = struct.unpack(end + "HHI", tiff[base:base + 8])
        raw = tiff[base + 8:base + 12]
        if tag in (_EXIF_IFD_PTR, _GPS_IFD_PTR):
            pointers[tag] = struct.unpack(end + "I", raw)[0]
            continue
        name = tag_map.get(tag)
        if not name:
            continue
        out[name] = _decode(tiff, typ, num, raw, end)


def _decode(tiff: bytes, typ: int, num: int, raw: bytes, end: str) -> Any:
    sizes = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 9: 4, 10: 8}
    unit = sizes.get(typ, 1)
    total = unit * num
    data = raw if total <= 4 else tiff[struct.unpack(end + "I", raw)[0]:][:total]
    if typ == 2:   # ASCII
        return data.split(b"\x00", 1)[0].decode("ascii", "replace").strip()
    if typ in (1, 7):   # BYTE / UNDEFINED
        if num <= 8:
            return "".join(chr(b) if 32 <= b < 127 else "" for b in data) or " ".join(str(b) for b in data[:8])
        return f"({num} bytes)"
    if typ == 3:   # SHORT
        vals = [struct.unpack(end + "H", data[j * 2:j * 2 + 2])[0] for j in range(min(num, total // 2))]
        return vals[0] if len(vals) == 1 else vals
    if typ == 4:   # LONG
        vals = [struct.unpack(end + "I", data[j * 4:j * 4 + 4])[0] for j in range(min(num, total // 4))]
        return vals[0] if len(vals) == 1 else vals
    if typ in (5, 10):   # RATIONAL / SRATIONAL
        fmt = "II" if typ == 5 else "ii"
        rs = [struct.unpack(end + fmt, data[j * 8:j * 8 + 8]) for j in range(min(num, total // 8))]
        return rs[0] if len(rs) == 1 else rs
    return struct.unpack(end + "H", data[:2])[0] if len(data) >= 2 else ""


def _parse_tiff(tiff: bytes) -> dict[str, Any]:
    """Parse the full TIFF: IFD0 + Exif sub-IFD + GPS IFD, returning readable name->value."""
    if tiff[:2] == b"II":
        end = "<"
    elif tiff[:2] == b"MM":
        end = ">"
    else:
        return {}
    out: dict[str, Any] = {}
    pointers: dict[int, int] = {}
    try:
        ifd0 = struct.unpack(end + "I", tiff[4:8])[0]
        _read_ifd(tiff, ifd0, end, _TAGS, out, pointers)
        if _EXIF_IFD_PTR in pointers:
            _read_ifd(tiff, pointers[_EXIF_IFD_PTR], end, _TAGS, out, pointers)
        if _GPS_IFD_PTR in pointers:
            gps: dict[str, Any] = {}
            _read_ifd(tiff, pointers[_GPS_IFD_PTR], end, _GPS_TAGS, gps, {})
            out.update(gps)
    except (struct.error, ValueError):
        return out
    return out


def embedded_thumbnail(path: str, max_bytes: int = 80 * 1024) -> tuple[bytes, int] | None:
    """(small JPEG, EXIF orientation 1-8) that a camera put into its JPEG; only the head of the file is read."""
    try:
        tiff = _jpeg_exif_payload(path)
        if not tiff or tiff[:2] not in (b"II", b"MM"):
            return None
        end = "<" if tiff[:2] == b"II" else ">"
        found: list[dict[int, int]] = []
        at = struct.unpack(end + "I", tiff[4:8])[0]
        for _ifd in range(2):   # the picture itself, then its thumbnail
            tags: dict[int, int] = {}
            if not 0 < at <= len(tiff) - 2:
                return None
            count = struct.unpack(end + "H", tiff[at:at + 2])[0]
            for i in range(count):
                tag, typ, _num = struct.unpack(end + "HHI", tiff[at + 2 + i * 12:at + 10 + i * 12])
                raw = tiff[at + 10 + i * 12:at + 14 + i * 12]
                tags[tag] = struct.unpack(end + "H", raw[:2])[0] if typ == 3 else struct.unpack(end + "I", raw)[0]
            found.append(tags)
            at = struct.unpack(end + "I", tiff[at + 2 + count * 12:at + 6 + count * 12])[0]
    except (OSError, struct.error):
        return None
    start, size = found[1].get(0x0201, 0), found[1].get(0x0202, 0)
    data = tiff[start:start + size]
    if not 0 < size <= max_bytes or len(data) != size or data[:2] != b"\xff\xd8":
        return None
    turn = found[0].get(0x0112, 1)
    return data, turn if 1 <= turn <= 8 else 1


def exif_tags(path: str) -> dict[str, Any]:
    """Readable EXIF tags for a JPEG or HEIC (name->value). Empty when there are none."""
    try:
        ext = path.rsplit(".", 1)[-1].lower() if "." in os.path.basename(path) else ""
        if ext in ("heic", "heif", "avif"):
            tiff = _heic_exif_payload(path)
        else:
            tiff = _jpeg_exif_payload(path)
        if not tiff:
            return {}
        raw = _parse_tiff(tiff)
    except (OSError, struct.error, ValueError):
        return {}
    # Map the enum-coded tags to text for callers that read exif_tags directly.
    out: dict[str, Any] = {}
    for name, val in raw.items():
        out[name] = _ENUM[name].get(val, val) if (name in _ENUM and isinstance(val, int)) else val
    return out


# ---------------------------------------------------------------- GPS helpers

def _gps_decimal(coord: Any, ref: str) -> float | None:
    try:
        d, m, s = ((c[0] / c[1]) if isinstance(c, tuple) and c[1] else float(c) for c in coord)
        val = d + m / 60 + s / 3600
        if str(ref).upper() in ("S", "W"):
            val = -val
        return round(val, 6)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


# ---------------------------------------------------------------- full readable metadata

_ORDER = [
    "Make", "Model", "LensModel", "Software", "DateTimeOriginal", "DateTime", "DateTimeDigitized",
    "OffsetTime", "Orientation", "PixelXDimension", "PixelYDimension", "ImageWidth", "ImageLength",
    "FNumber", "ExposureTime", "ISO", "FocalLength", "FocalLengthIn35mmFilm", "ExposureProgram",
    "ExposureMode", "MeteringMode", "WhiteBalance", "Flash", "BrightnessValue", "ExposureBiasValue",
    "ApertureValue", "MaxApertureValue", "DigitalZoomRatio", "SceneCaptureType", "ColorSpace",
    "XResolution", "YResolution", "ResolutionUnit", "Artist", "Copyright", "ImageUniqueID",
]


def all_metadata(path: str) -> dict[str, str]:
    """An ordered, readable metadata mapping for an image (v2.43.0): type, dimensions, every EXIF tag we can
    decode, and GPS as decimal coordinates. Suitable for on-screen listing and a downloadable dump."""
    if not is_image(path):
        return {}
    out: dict[str, str] = {"FileType": type_label(path)}
    dims = image_dimensions(path)
    if dims:
        out["Resolution"] = f"{dims[0]}×{dims[1]}"
        out["Megapixels"] = f"{dims[0] * dims[1] / 1_000_000:.1f} MP"
    raw = exif_tags(path)
    if not raw and "Resolution" not in out:
        return out if len(out) > 1 else {}
    ordered = _ORDER + [k for k in raw if k not in _ORDER and not k.startswith("GPS")]
    for name in ordered:
        if name in raw:
            out[name] = _fmt_tag(name, raw[name])
    lat = _gps_decimal(raw.get("GPSLatitude"), str(raw.get("GPSLatitudeRef") or "N")) if raw.get("GPSLatitude") else None
    lon = _gps_decimal(raw.get("GPSLongitude"), str(raw.get("GPSLongitudeRef") or "E")) if raw.get("GPSLongitude") else None
    if lat is not None and lon is not None:
        out["GPS"] = f"{lat}, {lon}"
        out["GPSMap"] = f"https://maps.google.com/?q={lat},{lon}"
    alt = raw.get("GPSAltitude")
    if isinstance(alt, tuple):
        out["GPSAltitude"] = f"{_rational(*alt):.0f} m"
    return out
