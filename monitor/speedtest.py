"""Zero-dependency internet speed test (download / upload / latency) using the standard library only.

The measurement core is split from the network calls so it can be unit-tested without touching the
internet: _measure_stream and _measure_upload take an opener callable, and run_speedtest wires in a real
urllib opener. Endpoints default to Cloudflare's speed service, which serves arbitrary byte counts and
accepts an upload body, over plain HTTPS with no API key."""

from __future__ import annotations

import http.client
import json
import socket
import time
import urllib.request
from collections.abc import Callable, Iterator
from typing import Any, Protocol
from urllib.parse import urlsplit

from core.net import tls

# Cloudflare's speed endpoints: __down?bytes=N streams N bytes; __up accepts a POST body.
DOWN_URL = "https://speed.cloudflare.com/__down?bytes={n}"
UP_URL = "https://speed.cloudflare.com/__up"
PING_URL = "https://speed.cloudflare.com/__down?bytes=0"

# Several providers so the test does not depend on a single system. "variable" ones accept a byte count in
# the download URL, fixed ones serve a set file, and "resolve" looks the server up first. An empty "up" means
# the provider has no upload endpoint. Tele2 was dropped in v2.43.2: its server no longer answers at all.
OOKLA_LIST_URL = "https://www.speedtest.net/api/js/servers?engine=js&limit=10&https_functional=true"
PROVIDERS: list[dict[str, Any]] = [
    {"name": "Cloudflare", "down": DOWN_URL, "up": UP_URL, "ping": PING_URL, "variable": True},
    {"name": "Speedtest.net", "resolve": "ookla"},
    {"name": "CacheFly", "down": "http://cachefly.cachefly.net/10mb.test", "up": "",
     "ping": "http://cachefly.cachefly.net/", "variable": False},
    {"name": "OVH", "down": "https://proof.ovh.net/files/10Mb.dat", "up": "",
     "ping": "https://proof.ovh.net/files/1Mb.dat", "variable": False},
]
_RENAMED = {"tele2": "cachefly"}   # a saved auto-test choice from an older version


def provider_keys() -> list[str]:
    """Lower-case keys of the known providers, in order."""
    return [str(p["name"]).lower() for p in PROVIDERS]


def resolve_providers(keys: list[str] | None) -> list[dict[str, Any]]:
    """Map source keys to provider dicts (v2.43.0). 'all' or empty selects every provider; unknown keys are
    ignored; the result keeps the PROVIDERS order so a multi-source run is deterministic."""
    if not keys or "all" in keys:
        return list(PROVIDERS)
    wanted = {_RENAMED.get(k.lower(), k.lower()) for k in keys}
    chosen = [p for p in PROVIDERS if str(p["name"]).lower() in wanted]
    return chosen or list(PROVIDERS)


DEFAULT_DOWN_BYTES = 10 * 1024 * 1024   # 10 MB download sample
DEFAULT_UP_BYTES = 4 * 1024 * 1024      # 4 MB upload sample
DEFAULT_TIMEOUT = 20


class _Readable(Protocol):
    def read(self, n: int = ...) -> bytes: ...
    def __enter__(self) -> _Readable: ...
    def __exit__(self, *exc: object) -> None: ...


Opener = Callable[[urllib.request.Request, float], _Readable]
Watch = Callable[[str, float, float], None]   # phase ("find", "down", "ping", "up"), speed now in Mbps, part done 0..1
WATCH_WINDOW_SEC = 1.5
UPLOAD_CHUNK = 32768


class _Meter:
    """The speed of the last moments of a transfer, for a page that shows a needle while it runs."""

    def __init__(self, watch: Watch, phase: str, total: int) -> None:
        self._watch, self._phase, self._total = watch, phase, max(1, total)
        self._marks: list[tuple[float, int]] = [(time.monotonic(), 0)]
        self._told = 0.0

    def at(self, done: int) -> None:
        now = time.monotonic()
        if now - self._told < 0.2:
            return
        self._told = now
        self._marks.append((now, done))
        while len(self._marks) > 2 and now - self._marks[0][0] > WATCH_WINDOW_SEC:
            self._marks.pop(0)
        since, had = self._marks[0]
        self._watch(self._phase, _mbps(done - had, now - since), min(1.0, done / self._total))


def _mbps(byte_count: int, seconds: float) -> float:
    """Megabits per second from a byte count and an elapsed time (0 when no time elapsed)."""
    if seconds <= 0:
        return 0.0
    return round((byte_count * 8) / seconds / 1_000_000, 2)


def _measure_download(opener: Opener, url: str, max_bytes: int, timeout: float, meter: _Meter | None = None) -> tuple[int, float]:
    """Stream up to max_bytes and return (bytes_read, seconds). Reading stops at max_bytes or end of stream."""
    req = urllib.request.Request(url, headers={"User-Agent": "qBot-speedtest"})
    start = time.monotonic()
    read = 0
    with opener(req, timeout) as resp:
        while read < max_bytes:
            chunk = resp.read(65536)
            if not chunk:
                break
            read += len(chunk)
            if meter:
                meter.at(read)
    return read, time.monotonic() - start


def _in_chunks(payload: bytes, meter: _Meter) -> Iterator[bytes]:
    for at in range(0, len(payload), UPLOAD_CHUNK):
        yield payload[at:at + UPLOAD_CHUNK]
        meter.at(min(len(payload), at + UPLOAD_CHUNK))


def _measure_upload(opener: Opener, url: str, payload: bytes, timeout: float, meter: _Meter | None = None) -> tuple[int, float]:
    """POST payload and return (bytes_sent, seconds), timing until the server's response headers arrive."""
    headers = {"User-Agent": "qBot-speedtest", "Content-Type": "application/octet-stream", "Content-Length": str(len(payload))}
    data: Any = _in_chunks(payload, meter) if meter else payload
    req = urllib.request.Request(url, data=data, method="POST", headers=headers)
    start = time.monotonic()
    with opener(req, timeout) as resp:
        resp.read(1024)   # drain the small ack so the transfer is really complete
    return len(payload), time.monotonic() - start


def _measure_ping(opener: Opener, url: str, timeout: float, rounds: int = 3) -> float:
    """Lowest round-trip latency in ms over a few tiny requests (best sample, least jitter)."""
    best = -1.0
    for _ in range(max(1, rounds)):
        req = urllib.request.Request(url, headers={"User-Agent": "qBot-speedtest"})
        start = time.monotonic()
        try:
            with opener(req, timeout) as resp:
                resp.read(64)
        except (OSError, ValueError):
            continue
        elapsed = (time.monotonic() - start) * 1000
        if best < 0 or elapsed < best:
            best = elapsed
    return round(best, 1) if best >= 0 else -1.0


def _v4_connect(host: str, port: int, timeout: float | None, source: Any) -> Any:
    """Open a TCP socket over IPv4 only. On a router without an IPv6 route the default connect ends with
    "Network is unreachable" and hides the real IPv4 error (e.g. a timeout)."""
    last: OSError | None = None
    for af, stype, proto, _canon, sa in socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM):
        sock = None
        try:
            sock = socket.socket(af, stype, proto)
            if timeout is not None:
                sock.settimeout(timeout)
            if source:
                sock.bind(source)
            sock.connect(sa)
            return sock
        except OSError as exc:
            last = exc
            if sock is not None:
                sock.close()
    raise last or OSError("no IPv4 address")


class _V4HTTPConnection(http.client.HTTPConnection):
    def connect(self) -> None:
        self.sock = _v4_connect(self.host, self.port, self.timeout, self.source_address)  # type: ignore[attr-defined]
        if self._tunnel_host:  # type: ignore[attr-defined]
            self._tunnel()  # type: ignore[attr-defined]


class _V4HTTPSConnection(http.client.HTTPSConnection):
    def connect(self) -> None:
        sock = _v4_connect(self.host, self.port, self.timeout, self.source_address)  # type: ignore[attr-defined]
        if self._tunnel_host:  # type: ignore[attr-defined]
            self.sock = sock
            self._tunnel()  # type: ignore[attr-defined]
            sock = self.sock
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)  # type: ignore[attr-defined]


class _V4HTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req: urllib.request.Request) -> Any:
        return self.do_open(_V4HTTPConnection, req)


class _V4HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req: urllib.request.Request) -> Any:
        return self.do_open(_V4HTTPSConnection, req, context=self._context)  # type: ignore[attr-defined]


def _real_opener(req: urllib.request.Request, timeout: float) -> Any:
    ctx = tls()
    opener = urllib.request.build_opener(_V4HTTPHandler(), _V4HTTPSHandler(context=ctx))
    return opener.open(req, timeout=timeout)


def os_info() -> str:
    """A short OS/distribution label for the record (v2.42, B7): /etc/os-release PRETTY_NAME when present,
    else a platform string. Best-effort; never raises."""
    import platform
    try:
        from pathlib import Path
        rel = Path("/etc/os-release")
        if rel.is_file():
            for line in rel.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("PRETTY_NAME="):
                    name = line.split("=", 1)[1].strip().strip('"')
                    if name:
                        return f"{name} ({platform.machine()})"
    except OSError:
        pass
    try:
        return f"{platform.system()} {platform.release()} ({platform.machine()})"
    except Exception:
        return "unknown"


def quality_scores(down: float, up: float, ping: float) -> dict[str, int]:
    """Rate common uses 0–3 (0 poor … 3 excellent) from Mbps + ping (v2.42, B4/B5). ping < 0 means unknown."""
    p = ping if ping >= 0 else 9999.0

    def tier(value: float, thresholds: tuple[float, float, float]) -> int:
        poor, fair, good = thresholds
        if value >= good:
            return 3
        if value >= fair:
            return 2
        if value >= poor:
            return 1
        return 0

    def ping_tier(thresholds: tuple[float, float, float]) -> int:
        good, fair, poor = thresholds   # lower is better
        if p <= good:
            return 3
        if p <= fair:
            return 2
        if p <= poor:
            return 1
        return 0

    browsing = min(tier(down, (2, 5, 15)), ping_tier((120, 250, 500)))
    streaming = tier(down, (5, 15, 25))                       # HD / 1080p / 4K
    gaming = min(ping_tier((40, 80, 150)), tier(down, (3, 5, 10)))
    videocall = min(tier(up, (1, 3, 6)), tier(down, (2, 5, 10)), ping_tier((80, 150, 300)))
    return {"browsing": browsing, "streaming": streaming, "gaming": gaming, "videocall": videocall}


def _tcp_ping(url: str, timeout: float = 4.0, rounds: int = 4) -> float:
    """Best TCP connect time to the URL's host in ms, or -1. One connect is one round trip; timing a whole
    HTTPS request instead added the TLS handshake, which takes hundreds of ms on a slow router CPU."""
    parts = urlsplit(url)
    if not parts.hostname:
        return -1.0
    port = parts.port or (443 if parts.scheme == "https" else 80)
    best = -1.0
    try:
        addr = socket.getaddrinfo(parts.hostname, port, socket.AF_INET, socket.SOCK_STREAM)[0][4]
    except OSError:
        return -1.0
    for _ in range(max(1, rounds)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            start = time.monotonic()
            try:
                sock.connect(addr)
            except OSError:
                if best < 0:
                    return -1.0   # do not wait for the timeout again and again
                continue
            elapsed = (time.monotonic() - start) * 1000
        if best < 0 or elapsed < best:
            best = elapsed
    return round(best, 1) if best >= 0 else -1.0


Pinger = Callable[[str], float]


def _resolve_ookla(opener: Opener, pinger: Pinger, timeout: float) -> dict[str, Any]:
    """Pick the best nearby speedtest.net server: ask for the list, ping the closest ones, use the fastest."""
    req = urllib.request.Request(OOKLA_LIST_URL, headers={"User-Agent": "Mozilla/5.0 (qBot-speedtest)"})
    with opener(req, timeout) as resp:
        raw = resp.read(200_000)
    servers = json.loads(raw.decode("utf-8", errors="replace"))
    if not isinstance(servers, list):
        raise ValueError("speedtest.net: unexpected server list")
    ranked: list[tuple[float, str, dict[str, Any]]] = []
    for srv in [x for x in servers if isinstance(x, dict) and x.get("host")][:5]:
        base = f"http://{srv['host']}/speedtest"
        ms = pinger(base)
        if ms >= 0:
            ranked.append((ms, base, srv))
    if not ranked:
        raise ValueError("speedtest.net: no nearby server answered")
    _ms, base, srv = min(ranked, key=lambda item: item[0])
    where = ", ".join(str(srv[k]) for k in ("sponsor", "name") if srv.get(k))
    return {"name": f"Speedtest.net ({where})" if where else "Speedtest.net", "down": f"{base}/random2000x2000.jpg",
            "up": f"{base}/upload.php", "ping": base, "variable": False}


def run_speedtest(down_bytes: int = DEFAULT_DOWN_BYTES, up_bytes: int = DEFAULT_UP_BYTES,
                  timeout: int = DEFAULT_TIMEOUT, opener: Opener | None = None,
                  providers: list[dict[str, Any]] | None = None, pinger: Pinger | None = None,
                  watch: Watch | None = None) -> dict[str, Any]:
    """Run download, upload and latency against the first provider that answers.

    Keys: ok, download_mbps, upload_mbps, ping_ms, bytes_down, bytes_up, server, os, scores, error."""
    use: Opener = opener or _real_opener
    if pinger is None:
        pinger = _tcp_ping if opener is None else (lambda url: _measure_ping(use, url, timeout))
    result: dict[str, Any] = {"ok": False, "download_mbps": 0.0, "upload_mbps": 0.0, "ping_ms": -1.0,
                              "bytes_down": 0, "bytes_up": 0, "server": "", "os": os_info(),
                              "scores": {}, "error": ""}

    def tell(phase: str) -> None:
        if watch:
            watch(phase, 0.0, 0.0)

    def failed(name: str, exc: Exception) -> None:
        reason = getattr(exc, "reason", None) or exc
        result["error"] = result["error"] or f"{name}: {reason}"[:160]

    ready: list[dict[str, Any]] = []
    chosen: dict[str, Any] | None = None
    for entry in (providers if providers is not None else PROVIDERS):
        prov = entry
        tell("find")
        try:
            if entry.get("resolve") == "ookla":
                prov = {**entry, **_resolve_ookla(use, pinger, timeout)}
            ready.append(prov)
            down_url = prov["down"].format(n=down_bytes) if prov.get("variable") else prov["down"]
            tell("down")
            n, secs = _measure_download(use, down_url, down_bytes, timeout, _Meter(watch, "down", down_bytes) if watch else None)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            failed(str(entry["name"]), exc)
            continue
        if n > 0:
            chosen = prov
            result["server"] = prov["name"]
            result["bytes_down"], result["download_mbps"] = n, _mbps(n, secs)
            break
    # A download-only outage still yields a latency and an upload reading.
    ping_prov = chosen or next((p for p in ready if p.get("ping")), None)
    if ping_prov is not None and ping_prov.get("ping"):
        tell("ping")
        result["ping_ms"] = pinger(ping_prov["ping"])
    up_prov = chosen or next((p for p in ready if p.get("up")), None)
    if up_prov is not None and up_prov.get("up"):
        result["server"] = result["server"] or up_prov["name"]
        try:
            tell("up")
            un, usecs = _measure_upload(use, up_prov["up"], b"\0" * up_bytes, timeout, _Meter(watch, "up", up_bytes) if watch else None)
            result["bytes_up"], result["upload_mbps"] = un, _mbps(un, usecs)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            failed(str(up_prov["name"]), exc)
    result["ok"] = result["download_mbps"] > 0 or result["upload_mbps"] > 0
    if result["ok"]:
        result["scores"] = quality_scores(result["download_mbps"], result["upload_mbps"], result["ping_ms"])
        if not result["bytes_up"]:
            result["scores"].pop("videocall")   # it depends on the upload speed, which was not measured
    return result
