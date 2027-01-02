"""Everything qBot asks of qBittorrent, against a real one: python3 -m tests.live_qbt ADDRESS USER PASSWORD

Not part of the unit tests. .github/workflows/qbittorrent.yml runs it every week with the newest qBittorrent, so that a
change in its WebAPI is noticed here before a user notices it. It adds a small torrent of its own and removes it again.
"""

from __future__ import annotations

import hashlib
import sys
import time
from collections.abc import Callable
from typing import Any

from api.qbittorrent import QBittorrentAuthError, QBittorrentClient

NAME = "qBot live check"


def benc(value: Any) -> bytes:
    if isinstance(value, int):
        return b"i%de" % value
    if isinstance(value, str):
        value = value.encode()
    if isinstance(value, bytes):
        return b"%d:%s" % (len(value), value)
    if isinstance(value, list):
        return b"l" + b"".join(map(benc, value)) + b"e"
    return b"d" + b"".join(benc(k) + benc(v) for k, v in sorted(value.items())) + b"e"


def torrent() -> tuple[bytes, str]:
    info = {"name": NAME, "piece length": 16384, "pieces": hashlib.sha1(b"x" * 30, usedforsecurity=False).digest(),
            "files": [{"length": 10, "path": ["one.txt"]}, {"length": 20, "path": ["sub", "two.txt"]}]}
    return benc({"announce": "http://127.0.0.1:9/announce", "info": info}), hashlib.sha1(benc(info), usedforsecurity=False).hexdigest()


def soon(check: Callable[[], Any], sec: float = 8.0) -> bool:
    end = time.monotonic() + sec
    while not check():
        if time.monotonic() > end:
            return False
        time.sleep(0.25)
    return True


def main(url: str, user: str, password: str) -> int:
    wrong = QBittorrentClient(url, user, "certainly-not-" + password[:4])
    q, bad = QBittorrentClient(url, user, password), 0
    data, h = torrent()

    def row() -> dict[str, Any]:
        return q.get_torrent(h) or {}

    def refused() -> bool:
        try:
            wrong.login()
        except QBittorrentAuthError:
            return wrong.login_pause()[0] == "wrong_password"
        return False

    def files() -> list[str]:
        return [str(f["name"]) for f in q.get_torrent_files(h)]

    def after(do: Callable[[], Any], check: Callable[[], Any]) -> bool:
        do()
        return soon(check)
    steps: list[tuple[str, Callable[[], Any]]] = [
        ("sign in", lambda: q.login() is None),
        ("a wrong password is told as one", refused),
        ("version", lambda: q.get_app_version().startswith("v") and q.get_webapi_version()),
        ("settings", lambda: "save_path" in q.get_preferences()),
        ("change a setting", lambda: after(lambda: q.set_preferences({"max_active_downloads": 4}), lambda: q.get_preferences()["max_active_downloads"] == 4)),
        ("speeds and limits", lambda: "dl_info_speed" in q.get_transfer_info()),
        ("slow mode", lambda: after(q.toggle_speed_limits_mode, q.get_speed_limits_mode) and after(q.toggle_speed_limits_mode, lambda: not q.get_speed_limits_mode())),
        ("speed limits", lambda: (q.set_global_download_limit(1 << 20), q.set_global_upload_limit(1 << 20), q.set_global_download_limit(0), q.set_global_upload_limit(0))),
        ("log", lambda: isinstance(q.get_main_log(), list)),
        ("add a torrent", lambda: q.add_torrent_file("live.torrent", data, paused=True) and soon(row)),
        ("it is paused", lambda: soon(lambda: str(row().get("state")).startswith(("paused", "stopped")))),
        ("changes since", lambda: h in (q.sync_maindata().get("torrents") or {})),
        ("list of all", lambda: any(t["hash"] == h for t in q.get_torrents())),
        ("files", lambda: len(files()) == 2),
        ("rename a file", lambda: after(lambda: q.rename_file(h, f"{NAME}/one.txt", f"{NAME}/new.txt"), lambda: any(f.endswith("new.txt") for f in files()))),
        ("skip a file", lambda: after(lambda: q.set_file_priority(h, [1], 0), lambda: q.get_torrent_files(h)[1]["priority"] == 0)),
        ("category", lambda: after(lambda: (q.create_category("live"), q.set_category(h, "live")), lambda: row().get("category") == "live" and "live" in q.get_categories())),
        ("change a category", lambda: after(lambda: q.edit_category("live", "/tmp/live"), lambda: q.get_categories()["live"]["savePath"] == "/tmp/live")),
        ("remove a category", lambda: after(lambda: q.remove_categories(["live"]), lambda: "live" not in q.get_categories())),
        ("tags", lambda: after(lambda: q.add_tags(h, ["live"]), lambda: "live" in str(row().get("tags"))) and after(lambda: q.remove_tags(h, ["live"]), lambda: not row().get("tags"))),
        ("sharing limit", lambda: after(lambda: q.set_share_limits(h, 1.5, 90), lambda: row().get("ratio_limit") == 1.5 and row().get("seeding_time_limit") == 90)),
        ("speed limits of a torrent", lambda: after(lambda: (q.set_torrent_download_limit(h, 4096), q.set_torrent_upload_limit(h, 4096)), lambda: row().get("dl_limit") == 4096)),
        ("in order", lambda: after(lambda: q.toggle_sequential(h), lambda: row().get("seq_dl") is True)),
        ("trackers", lambda: after(lambda: q.add_trackers(h, ["http://127.0.0.1:9/two"]), lambda: any(t["url"].endswith("/two") for t in q.get_torrent_trackers(h)))),
        ("remove a tracker", lambda: after(lambda: q.remove_trackers(h, ["http://127.0.0.1:9/two"]), lambda: not any(t["url"].endswith("/two") for t in q.get_torrent_trackers(h)))),
        ("rename", lambda: after(lambda: q.rename_torrent(h, "renamed"), lambda: row().get("name") == "renamed")),
        ("move", lambda: after(lambda: q.set_location(h, "/tmp/live-moved"), lambda: row().get("save_path") == "/tmp/live-moved")),
        ("export", lambda: q.export_torrent(h).startswith(b"d")),
        ("resume", lambda: after(lambda: q.resume_torrents(h), lambda: not str(row().get("state")).startswith(("paused", "stopped")))),
        ("force, check again, announce", lambda: (q.force_start_torrents(h, True), q.recheck_torrents(h), q.reannounce_torrents(h))),
        ("peers", lambda: isinstance(q.get_torrent_peers(h), dict)),
        ("pause", lambda: after(lambda: q.pause_torrents(h), lambda: str(row().get("state")).startswith(("paused", "stopped")))),
        ("RSS rule", lambda: after(lambda: q.set_rss_rule("live", {"enabled": False, "mustContain": "x"}), lambda: "live" in q.get_rss_rules())),
        ("remove an RSS rule", lambda: after(lambda: q.remove_rss_rule("live"), lambda: "live" not in q.get_rss_rules())),
        ("search plugins", lambda: isinstance(q.get_search_plugins(), list)),
        ("delete", lambda: after(lambda: q.delete_torrents(h, delete_files=True), lambda: not row())),
    ]
    for name, step in steps:
        try:
            ok, why = bool(step()), ""
        except Exception as exc:
            ok, why = False, f"  {type(exc).__name__}: {exc}"
        bad += not ok
        print(("ok    " if ok else "FAIL  ") + name + why, flush=True)
    print(f"\nqBittorrent {q.get_app_version()}, WebAPI {q.get_webapi_version()}: {len(steps) - bad} of {len(steps)} passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:4]))
