"""PIN-protected Telegram terminal: sessions, command classification and safe execution (v2.18.0).

Safeguards
- Off by default; enabling it requires a PIN, and the PIN is asked again for every session.
- Admins in a private chat only; a session belongs to one (chat, user) pair.
- Closes after `idle_minutes` without activity.
- Every command is limited by `command_timeout`; when exceeded, its process group is killed.
- Output is read up to a cap (memory protection) and ANSI codes are removed.
- Dangerous commands need an extra confirmation; interactive programs are not run (stdin is closed).
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any

_SEARCH_PATH = os.pathsep.join(["/opt/bin", "/opt/sbin", "/usr/bin", "/bin", "/usr/sbin", "/sbin", os.environ.get("PATH", "")])
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\r")
_CD_RE = re.compile(r"^cd(?:\s+(.+))?$")
_READ_CAP = 512 * 1024  # anything beyond this is read and discarded (router memory)

# Commands that need an extra confirmation (hard to undo, or may stop the system/bot)
_DANGER_PATTERNS = [
    r"\brm\s+(-\S*[rRf]|.*[*?])",
    r"\b(mkfs\S*|fdisk|parted|sgdisk|wipefs|mkswap)\b",
    r"\bdd\b",
    r"\b(reboot|poweroff|halt|shutdown)\b",
    r"\b(kill|killall|pkill)\b",
    r"\bopkg\s+(remove|install|upgrade|flag)\b",
    r">\s*/dev/(sd|mmc|mtd|nvme)",
    r"\b(mtd|flash_erase|nvram)\b",
    r"\bch(mod|own)\s+(-\S*R|.*\s/(\s|$))",
    r"\bmv\s+\S+\s+/dev/null|\bmv\s+/(opt|etc|bin|sbin|usr|lib)\b",
    r"\bS\d\d\w+\s+(stop|restart)\b",
    r"\bcrontab\s+-r\b",
    r":\s*\(\s*\)\s*\{",
    r"\btruncate\b|>\s*/opt/",
    r"\bumount\b|\bswapoff\b",
]
_DANGER_RE = re.compile("|".join(_DANGER_PATTERNS), re.IGNORECASE)

# Interactive programs: (command, suggestion). With a None suggestion the "not available" message is enough.
_INTERACTIVE = {
    "vi": None, "vim": None, "nano": None, "mc": None, "less": "cat", "more": "cat", "man": None,
    "top": "top -bn1 | head -n 25", "htop": "top -bn1 | head -n 25", "watch": None,
    "ssh": None, "telnet": None, "ftp": None, "screen": None, "tmux": None,
    "passwd": None, "su": None, "sudo": None, "login": None,
}
_SHELLS_NEED_ARGS = {"sh", "ash", "bash", "python", "python3", "lua", "node", "mysql", "sqlite3"}


@dataclass
class Session:
    chat_id: int
    user_id: int
    cwd: str
    last: float
    count: int = 0
    proc: subprocess.Popen | None = None
    pending: dict[str, str] = field(default_factory=dict)
    kill_requested: bool = False
    live: bytearray | None = None   # what the running command has printed so far (the Mini App shows it)

    @property
    def busy(self) -> bool:
        return self.proc is not None


@dataclass
class Result:
    rc: int
    output: str
    secs: float
    timed_out: bool = False
    killed: bool = False
    truncated: bool = False
    cwd: str = ""


def classify(cmd: str) -> tuple[str, str]:
    """('ok'|'danger'|'interactive'|'empty', suggestion)."""
    c = (cmd or "").strip()
    if not c:
        return "empty", ""
    first = os.path.basename(c.split()[0])
    words = c.split()
    if first in _INTERACTIVE and not (first == "top" and re.search(r"\s-\w*b", c)):   # "top -b" prints and ends
        return "interactive", _INTERACTIVE[first] or ""
    if first in _SHELLS_NEED_ARGS and len(words) == 1:
        return "interactive", ""
    if first == "tail" and re.search(r"\s-\S*[fF]", c):
        return "interactive", re.sub(r"\s-\S*[fF]\S*", " -n 50", c, count=1)
    if first == "ping" and not re.search(r"\s-\S*c", c):
        return "interactive", c.replace("ping", "ping -c 4", 1)
    if _DANGER_RE.search(c):
        return "danger", ""
    return "ok", ""


def complete(line: str, cwd: str, limit: int = 40) -> tuple[str, list[str]]:
    """Tab completion: the line with everything the matches share filled in, and the matching names."""
    word = line.rsplit(" ", 1)[-1]
    head, dirname, base = line[: len(line) - len(word)], os.path.dirname(word), os.path.basename(word)
    names: set[str] = set()
    if not head.strip() and "/" not in word:   # the first word is a command
        if not word:
            return line, []
        for folder in dict.fromkeys(_SEARCH_PATH.split(os.pathsep)):
            try:
                names.update(n for n in os.listdir(folder or ".") if n.startswith(base))
            except OSError:
                continue
        found = sorted(names)
    else:
        folder = os.path.join(cwd, os.path.expanduser(dirname) if dirname else ("/" if word.startswith("/") else ""))
        try:
            with os.scandir(folder) as entries:
                names = {e.name + ("/" if e.is_dir() else "") for e in entries
                         if e.name.startswith(base) and (base.startswith(".") or not e.name.startswith("."))}
        except OSError:
            return line, []
        found = sorted(names)
    if not found:
        return line, []
    common = found[0]
    while any(not name.startswith(common) for name in found):
        common = common[:-1]
    if len(found) == 1 and not common.endswith("/"):
        common += " "
    prefix = word[: len(word) - len(base)]
    return head + prefix + (common if " " not in common.strip() else base), found[:limit]


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text).replace("\x00", "")


def clean_output(raw: bytes) -> str:
    return strip_ansi(raw.decode("utf-8", errors="replace"))


class TerminalManager:
    def __init__(self, cfg: dict[str, Any] | None, home: str = "/opt") -> None:
        c = cfg or {}
        self._lock = threading.RLock()
        self.enabled = False
        self.idle_sec = 5 * 60
        self.timeout = 60
        self.update_config(**{k: c[k] for k in ("enabled", "idle_minutes", "command_timeout") if k in c})
        self.home = home if os.path.isdir(home) else "/"
        self._sessions: dict[tuple[int, int], Session] = {}

    def update_config(self, **changes: Any) -> dict[str, Any]:
        """Apply terminal settings live and return the effective (clamped) values."""
        with self._lock:
            if "enabled" in changes:
                self.enabled = bool(changes["enabled"])
            if "idle_minutes" in changes:
                self.idle_sec = max(60, int(changes["idle_minutes"] or 5) * 60)
            if "command_timeout" in changes:
                self.timeout = min(600, max(5, int(changes["command_timeout"] or 60)))
            return {"enabled": self.enabled, "idle_minutes": self.idle_sec // 60, "command_timeout": self.timeout}

    # ---- sessions ----
    def open(self, chat_id: int, user_id: int) -> Session:
        now = time.monotonic()
        with self._lock:
            s = Session(int(chat_id), int(user_id), self.home, now)
            self._sessions[(int(chat_id), int(user_id))] = s
            return s

    def close(self, chat_id: int, user_id: int) -> Session | None:
        with self._lock:
            s = self._sessions.pop((int(chat_id), int(user_id)), None)
        if s is not None:
            self.kill(s)
        return s

    def close_all(self) -> int:
        with self._lock:
            keys = list(self._sessions)
        for k in keys:
            self.close(*k)
        return len(keys)

    def get(self, chat_id: int, user_id: int) -> Session | None:
        with self._lock:
            return self._sessions.get((int(chat_id), int(user_id)))

    def expired(self, s: Session) -> bool:
        return not s.busy and time.monotonic() - s.last > self.idle_sec

    def remaining_sec(self, s: Session) -> int:
        return max(0, int(self.idle_sec - (time.monotonic() - s.last)))

    def touch(self, s: Session) -> None:
        s.last = time.monotonic()

    def open_sessions(self) -> list[Session]:
        with self._lock:
            return [s for s in self._sessions.values() if not self.expired(s)]

    def add_pending(self, s: Session, cmd: str) -> str:
        token = secrets.token_hex(4)
        with self._lock:
            if len(s.pending) >= 5:
                s.pending.pop(next(iter(s.pending)))
            s.pending[token] = cmd
        return token

    def pop_pending(self, s: Session, token: str) -> str | None:
        with self._lock:
            return s.pending.pop(token, None)

    # ---- execution ----
    @staticmethod
    def _shell() -> str:
        return shutil.which("sh", path=_SEARCH_PATH) or "/bin/sh"

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["PATH"] = "/opt/bin:/opt/sbin:" + env.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
        env["TERM"] = "dumb"
        env.setdefault("HOME", self.home)
        for k in ("PAGER", "EDITOR"):
            env[k] = "cat"
        return env

    def change_dir(self, s: Session, arg: str | None) -> Result:
        target = (arg or "").strip().strip("'\"") or self.home
        target = os.path.expanduser(target)
        path = os.path.normpath(target if os.path.isabs(target) else os.path.join(s.cwd, target))
        if not os.path.isdir(path):
            return Result(1, f"cd: {target}: No such directory", 0.0, cwd=s.cwd)
        s.cwd = path
        return Result(0, "", 0.0, cwd=path)

    def run(self, s: Session, cmd: str) -> Result:
        cmd = cmd.strip()
        m = _CD_RE.match(cmd)
        if m:
            self.touch(s)
            s.count += 1
            return self.change_dir(s, m.group(1))
        start = time.monotonic()
        buf = bytearray()
        state = {"truncated": False}
        cwd = s.cwd if os.path.isdir(s.cwd) else self.home
        s.kill_requested = False
        proc = subprocess.Popen(
            [self._shell(), "-c", cmd], cwd=cwd, env=self._env(),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        s.proc, s.live = proc, buf

        stdout = proc.stdout
        if stdout is None:  # always set with stdout=PIPE; checked for the type checker
            raise OSError("no stdout pipe")

        def _reader() -> None:
            with stdout:  # closed by the reader itself once every writer has gone (no fd leak)
                for chunk in iter(lambda: os.read(stdout.fileno(), 8192), b""):   # what is there now, for live output
                    if len(buf) < _READ_CAP:
                        buf.extend(chunk[: _READ_CAP - len(buf)])
                    else:
                        state["truncated"] = True

        reader = threading.Thread(target=_reader, name="qbot-sh-read", daemon=True)
        reader.start()
        timed_out = False
        try:
            rc = proc.wait(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            self._killpg(proc)
            rc = proc.wait(timeout=5)
        reader.join(timeout=3)
        killed = s.kill_requested
        s.proc = s.live = None
        s.count += 1
        self.touch(s)
        return Result(rc, clean_output(bytes(buf)), time.monotonic() - start, timed_out, killed and not timed_out,
                      state["truncated"], cwd)

    @staticmethod
    def _killpg(proc: subprocess.Popen) -> None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.kill()
            except OSError:
                pass

    def kill(self, s: Session) -> bool:
        proc = s.proc
        if proc is None or proc.poll() is not None:
            return False
        s.kill_requested = True
        self._killpg(proc)
        return True
