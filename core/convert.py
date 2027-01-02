"""Make a video playable elsewhere with ffmpeg from Entware.

"mp4" only changes the box: the picture is copied as it is and the sound becomes AAC, which even a slow router does in
minutes. "720" and "480" compute every picture anew; on a router that can take longer than the film itself, so the
page says so. The program runs with the lowest priority and is the first to go when memory runs out.
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import subprocess
import threading
from collections.abc import Callable
from typing import Any

MODES = ("mp4", "720", "480")
FEW_KB = {"mp4": 80 * 1024, "720": 150 * 1024, "480": 120 * 1024}   # free memory and swap it needs at least
_MP4_VIDEO, _MP4_AUDIO = {"h264", "hevc", "mpeg4", "av1", "vp9"}, {"aac", "mp3"}


class ConvertError(Exception):
    """The message is a code: tool, video, memory, no_space, failed."""


def program() -> str:
    return shutil.which("ffmpeg") or shutil.which("ffmpeg", path="/opt/bin:/opt/sbin") or ""


def _run(args: list[str]) -> str:
    try:
        res = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=40, check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return res.stdout + res.stderr


def can_encode() -> bool:
    tool = program()
    return bool(tool) and " libx264 " in _run([tool, "-hide_banner", "-encoders"])


def free_kb() -> int:
    """Memory that can be used now, swap included."""
    found: dict[str, int] = {}
    try:
        with open("/proc/meminfo", encoding="ascii") as fh:
            for line in fh:
                name, _, rest = line.partition(":")
                found[name] = int(rest.split()[0])
    except (OSError, ValueError, IndexError):
        return 1 << 30
    return found.get("MemAvailable", 1 << 30) + found.get("SwapFree", 0)


def look(path: str) -> dict[str, Any]:
    """Length in seconds and the kinds of the first picture and sound track."""
    tool = program()
    if not tool:
        raise ConvertError("tool")
    text = _run([tool, "-hide_banner", "-i", path])
    length = re.search(r"Duration: (\d+):(\d\d):(\d\d)", text)
    video, audio = re.search(r"Stream #\S+.*?: Video: (\w+)", text), re.search(r"Stream #\S+.*?: Audio: (\w+)", text)
    if video is None:
        raise ConvertError("video")
    return {"secs": int(length[1]) * 3600 + int(length[2]) * 60 + int(length[3]) if length else 0, "video": video[1], "audio": audio[1] if audio else ""}


def command(tool: str, path: str, out: str, mode: str, seen: dict[str, Any]) -> list[str]:
    sound = ["-c:a", "copy"] if mode == "mp4" and seen["audio"] in _MP4_AUDIO else ["-c:a", "aac", "-b:a", "160k", "-ac", "2"]
    if mode == "mp4":
        picture = ["-c:v", "copy", *(["-tag:v", "hvc1"] if seen["video"] == "hevc" else [])]
    else:
        picture = ["-vf", f"scale=-2:'min({mode},ih)'", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-x264-params", "rc-lookahead=8:ref=1:bframes=1",
                   "-threads", "1", "-pix_fmt", "yuv420p"]
    return [tool, "-nostdin", "-hide_banner", "-v", "error", "-progress", "pipe:1", "-y", "-filter_threads", "1", "-threads", "1", "-i", path, "-map", "0:v:0", "-map", "0:a:0?",
            *picture, *sound, "-sn", "-dn", "-movflags", "+faststart", "-f", "mp4", out]


def convert(path: str, mode: str, tick: Callable[[int], None], seen: dict[str, Any]) -> str:
    """Write the new file beside the old one, which stays. `tick` hears of the seconds that are done."""
    tool = program()
    if not tool:
        raise ConvertError("tool")
    if mode == "mp4" and seen["video"] not in _MP4_VIDEO:
        raise ConvertError("video")
    if free_kb() < FEW_KB[mode]:
        raise ConvertError("memory")
    folder = os.path.dirname(path)
    if mode == "mp4" and shutil.disk_usage(folder).free < os.path.getsize(path) * 1.1 + 200 * 1024 * 1024:
        raise ConvertError("no_space")
    part = os.path.join(folder, f".qbot-convert-{secrets.token_hex(4)}")
    args = command(tool, path, part, mode, seen)
    proc = subprocess.Popen(["/bin/sh", "-c", 'echo 1000 > /proc/self/oom_score_adj 2>/dev/null; exec nice -n 19 "$@"', "sh", *args],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace")
    errors: list[str] = []
    if proc.stdout is None or proc.stderr is None:
        raise ConvertError("failed")
    err = proc.stderr
    reader = threading.Thread(target=lambda: errors.extend(line[:200] for line in err), daemon=True)   # a full pipe would stop it
    reader.start()
    try:
        done = 0
        for line in proc.stdout:   # a block about twice a second
            name, _, value = line.strip().partition("=")
            if name == "out_time_us" and value.isdigit():
                now = int(value) // 1_000_000
                tick(max(0, now - done))
                done = max(done, now)
            elif name == "progress":
                tick(0)
        if proc.wait() != 0:
            raise ConvertError("no_space" if any("No space" in e for e in errors) else "failed")
        stem, n = os.path.splitext(path)[0] + (f" {mode}p" if mode != "mp4" else ""), 1
        target = stem + ".mp4"
        while os.path.lexists(target):
            n += 1
            target = f"{stem} ({n}).mp4"
        os.rename(part, target)
        return target
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        reader.join(3)
        proc.stdout.close()
        proc.stderr.close()
        if os.path.exists(part):
            os.unlink(part)
