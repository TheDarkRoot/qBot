"""PIN korumali Telegram terminali: oturumlar, komut siniflandirma ve guvenli calistirma (v2.18.0).

Korumalar
- Varsayilan kapali; acmak icin PIN tanimli olmali ve her oturum icin PIN yeniden sorulur.
- Yalnizca admin + ozel sohbet; oturum (sohbet, kullanici) cifti icin gecerlidir.
- Islem yapilmazsa `idle_minutes` sonra kapanir.
- Her komutun suresi `command_timeout` ile sinirli; asilirsa surec grubu oldurulur.
- Cikti sinirli okunur (bellek korumasi), ANSI kodlari temizlenir.
- Tehlikeli komutlar ayrica onay ister; etkilesimli programlar calistirilmaz (stdin kapali).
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
from typing import Any, Dict, List, Optional, Tuple

_SEARCH_PATH = os.pathsep.join(["/opt/bin", "/opt/sbin", "/usr/bin", "/bin", "/usr/sbin", "/sbin", os.environ.get("PATH", "")])
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\r")
_CD_RE = re.compile(r"^cd(?:\s+(.+))?$")
_READ_CAP = 512 * 1024  # bu kadardan fazlasi okunup atilir (router bellegi)

# Ek onay isteyen komutlar (geri donusu zor ya da sistemi/botu durdurabilir)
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

# Etkilesimli programlar: (komut, oneri). Oneri None ise "kullanilamaz" mesaji yeter.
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
    opened_at: float
    last: float
    count: int = 0
    proc: Optional[subprocess.Popen] = None
    pending: Dict[str, str] = field(default_factory=dict)
    kill_requested: bool = False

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


def classify(cmd: str) -> Tuple[str, str]:
    """('ok'|'danger'|'interactive'|'empty', oneri)."""
    c = (cmd or "").strip()
    if not c:
        return "empty", ""
    first = os.path.basename(c.split()[0])
    words = c.split()
    if first in _INTERACTIVE:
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


def clean_output(raw: bytes) -> str:
    text = raw.decode("utf-8", errors="replace")
    return _ANSI_RE.sub("", text).replace("\x00", "")


class TerminalManager:
    def __init__(self, cfg: Optional[Dict[str, Any]], home: str = "/opt") -> None:
        c = cfg or {}
        self._lock = threading.RLock()
        self.enabled = bool(c.get("enabled", False))
        self.idle_sec = max(60, int(c.get("idle_minutes", 5) or 5) * 60)
        self.timeout = min(600, max(5, int(c.get("command_timeout", 60) or 60)))
        self.home = home if os.path.isdir(home) else "/"
        self._sessions: Dict[Tuple[int, int], Session] = {}

    # ---- oturumlar ----
    def open(self, chat_id: int, user_id: int) -> Session:
        now = time.monotonic()
        with self._lock:
            s = Session(int(chat_id), int(user_id), self.home, now, now)
            self._sessions[(int(chat_id), int(user_id))] = s
            return s

    def close(self, chat_id: int, user_id: int) -> Optional[Session]:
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

    def get(self, chat_id: int, user_id: int) -> Optional[Session]:
        with self._lock:
            return self._sessions.get((int(chat_id), int(user_id)))

    def expired(self, s: Session) -> bool:
        return not s.busy and time.monotonic() - s.last > self.idle_sec

    def remaining_sec(self, s: Session) -> int:
        return max(0, int(self.idle_sec - (time.monotonic() - s.last)))

    def touch(self, s: Session) -> None:
        s.last = time.monotonic()

    def open_sessions(self) -> List[Session]:
        with self._lock:
            return [s for s in self._sessions.values() if not self.expired(s)]

    def add_pending(self, s: Session, cmd: str) -> str:
        token = secrets.token_hex(4)
        with self._lock:
            if len(s.pending) >= 5:
                s.pending.pop(next(iter(s.pending)))
            s.pending[token] = cmd
        return token

    def pop_pending(self, s: Session, token: str) -> Optional[str]:
        with self._lock:
            return s.pending.pop(token, None)

    # ---- calistirma ----
    @staticmethod
    def _shell() -> str:
        return shutil.which("sh", path=_SEARCH_PATH) or "/bin/sh"

    def _env(self) -> Dict[str, str]:
        env = dict(os.environ)
        env["PATH"] = "/opt/bin:/opt/sbin:" + env.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
        env["TERM"] = "dumb"
        env.setdefault("HOME", self.home)
        for k in ("PAGER", "EDITOR"):
            env[k] = "cat"
        return env

    def change_dir(self, s: Session, arg: Optional[str]) -> Result:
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
        s.proc = proc

        stdout = proc.stdout
        if stdout is None:  # stdout=PIPE ile her zaman dolu; tip denetimi icin
            raise OSError("no stdout pipe")

        def _reader() -> None:
            for chunk in iter(lambda: stdout.read(8192), b""):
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
        s.proc = None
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
