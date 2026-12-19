"""v2.34.2: running two torrent clients at once (MultiBackend) and the backend selection."""

from __future__ import annotations

import unittest
from typing import Any

from api.qbittorrent import QBittorrentError
from core.backends import QBITTORRENT_CAPS, TRANSMISSION_CAPS, build_backends, enabled_backends
from core.multi_backend import MultiBackend


class FakeClient:
    def __init__(self, name: str, caps: Any, torrents: list[dict[str, Any]]) -> None:
        self.BACKEND_NAME = name
        self.capabilities = caps
        self._torrents = {t["hash"]: t for t in torrents}
        self.calls: list[tuple[str, Any]] = []
        self.added: list[Any] = []
        self.speed = {"dl_info_speed": 10, "up_info_speed": 20, "dl_info_data": 1, "up_info_data": 2,
                      "dht_nodes": 0, "connection_status": "connected"}
        self.logged_in = False

    def login(self) -> None:
        self.logged_in = True

    def get_torrents(self, **kw: Any) -> list[dict[str, Any]]:
        return [dict(t) for t in self._torrents.values()]

    def get_torrent(self, h: str) -> dict[str, Any] | None:
        t = self._torrents.get(h)
        return dict(t) if t else None

    def get_transfer_info(self) -> dict[str, Any]:
        return dict(self.speed)

    def pause_torrents(self, hashes: Any) -> None:
        self.calls.append(("pause", hashes))

    def delete_torrents(self, hashes: Any, delete_files: bool = False) -> None:
        self.calls.append(("delete", (hashes, delete_files)))

    def rename_torrent(self, h: str, name: str) -> None:
        self.calls.append(("rename", (h, name)))

    def add_magnet(self, urls: str, **kw: Any) -> bool:
        self.added.append(urls)
        return True

    def add_torrent_file(self, filename: str, content: bytes, **kw: Any) -> bool:
        self.added.append(filename)
        return True

    def get_app_version(self) -> str:
        return f"{self.BACKEND_NAME}-1.0"

    def get_tags(self) -> list[str]:
        return [self.BACKEND_NAME]

    def get_categories(self) -> dict[str, Any]:
        return {self.BACKEND_NAME: {"savePath": "/x"}}

    def get_torrent_trackers(self, h: str) -> list[dict[str, Any]]:
        self.calls.append(("trackers", h))
        return []

    def get_torrent_files(self, h: str) -> list[dict[str, Any]]:
        self.calls.append(("files", h))
        return []

    def get_torrent_peers(self, h: str) -> dict[str, Any]:
        self.calls.append(("peers", h))
        return {}

    def force_start_torrents(self, hashes: Any, value: bool = True) -> None:
        self.calls.append(("force", (hashes, value)))

    def add_tags(self, hashes: Any, tags: Any) -> None:
        self.calls.append(("addtags", (hashes, tags)))

    def remove_tags(self, hashes: Any, tags: Any) -> None:
        self.calls.append(("rmtags", (hashes, tags)))

    def set_torrent_download_limit(self, hashes: Any, limit: int) -> None:
        self.calls.append(("tdl", (hashes, limit)))

    def set_torrent_upload_limit(self, hashes: Any, limit: int) -> None:
        self.calls.append(("tul", (hashes, limit)))

    def set_file_priority(self, h: str, ids: Any, prio: int) -> None:
        self.calls.append(("fprio", (h, list(ids), prio)))

    def add_trackers(self, h: str, urls: Any) -> None:
        self.calls.append(("addtr", (h, list(urls))))

    def export_torrent(self, h: str) -> bytes:
        self.calls.append(("export", h))
        return b"d"

    def get_speed_limits_mode(self) -> bool:
        return self.BACKEND_NAME == "transmission"

    def toggle_speed_limits_mode(self) -> None:
        self.calls.append(("toggle", None))

    def set_global_download_limit(self, limit: int) -> None:
        self.calls.append(("gdl", limit))

    def set_global_upload_limit(self, limit: int) -> None:
        self.calls.append(("gul", limit))

    @property
    def is_v5(self) -> bool:
        return True


def _multi():
    qb = FakeClient("qbittorrent", QBITTORRENT_CAPS, [{"hash": "q1", "name": "A"}, {"hash": "q2", "name": "B"}])
    tr = FakeClient("transmission", TRANSMISSION_CAPS, [{"hash": "t1", "name": "C"}])
    return MultiBackend({"qbittorrent": qb, "transmission": tr}, primary="qbittorrent"), qb, tr


class EnabledBackendsTests(unittest.TestCase):
    def test_default_single(self) -> None:
        self.assertEqual(enabled_backends({"torrent": {}}), ["qbittorrent"])

    def test_legacy_single(self) -> None:
        self.assertEqual(enabled_backends({"torrent": {"backend": "transmission"}}), ["transmission"])

    def test_list_and_primary_order(self) -> None:
        cfg = {"torrent": {"backends": ["qbittorrent", "transmission"], "primary": "transmission"}}
        self.assertEqual(enabled_backends(cfg), ["transmission", "qbittorrent"])

    def test_dedupe(self) -> None:
        cfg = {"torrent": {"backends": ["qbt", "qbittorrent", "tr"]}}
        self.assertEqual(enabled_backends(cfg), ["qbittorrent", "transmission"])


class BuildBackendsTests(unittest.TestCase):
    def _cfg(self, backends: list[str]) -> dict:
        return {"torrent": {"backends": backends, "primary": backends[0]},
                "qbittorrent": {"url": "http://127.0.0.1:9080", "username": "a", "password": "", "verify_ssl": True, "timeout": 15},
                "transmission": {"url": "http://127.0.0.1:9091/transmission/rpc", "username": "", "password": "", "verify_ssl": True, "timeout": 15}}

    def test_single_returns_plain_client(self) -> None:
        client = build_backends(self._cfg(["qbittorrent"]))
        self.assertEqual(client.BACKEND_NAME, "qbittorrent")
        self.assertFalse(isinstance(client, MultiBackend))

    def test_multiple_returns_multibackend(self) -> None:
        client = build_backends(self._cfg(["qbittorrent", "transmission"]))
        self.assertIsInstance(client, MultiBackend)
        self.assertEqual(client.sources, ["qbittorrent", "transmission"])


class MultiBackendTests(unittest.TestCase):
    def test_listing_merges_and_tags_source(self) -> None:
        m, _qb, _tr = _multi()
        items = m.get_torrents()
        self.assertEqual({t["hash"] for t in items}, {"q1", "q2", "t1"})
        by = {t["hash"]: t["source"] for t in items}
        self.assertEqual(by["q1"], "qbittorrent")
        self.assertEqual(by["t1"], "transmission")

    def test_get_torrent_routes_and_tags(self) -> None:
        m, _qb, _tr = _multi()
        t = m.get_torrent("t1")
        self.assertEqual(t["source"], "transmission")

    def test_control_is_routed_per_source(self) -> None:
        m, qb, tr = _multi()
        m.get_torrents()                       # builds the hash->source index
        m.pause_torrents("q1|t1")              # one hash on each client
        self.assertEqual(qb.calls, [("pause", ["q1"])])
        self.assertEqual(tr.calls, [("pause", ["t1"])])

    def test_delete_routed_with_flag(self) -> None:
        m, qb, tr = _multi()
        m.get_torrents()
        m.delete_torrents("t1", delete_files=True)
        self.assertEqual(tr.calls, [("delete", (["t1"], True))])
        self.assertEqual(qb.calls, [])         # not sent to the other client

    def test_single_hash_op_routes(self) -> None:
        m, qb, tr = _multi()
        m.get_torrents()
        m.rename_torrent("q2", "new")
        self.assertEqual(qb.calls, [("rename", ("q2", "new"))])

    def test_add_uses_source_or_primary(self) -> None:
        m, qb, tr = _multi()
        m.add_magnet("magnet:a")                       # default -> primary
        m.add_magnet("magnet:b", source="transmission")
        self.assertEqual(qb.added, ["magnet:a"])
        self.assertEqual(tr.added, ["magnet:b"])

    def test_transfer_info_aggregates(self) -> None:
        m, _qb, _tr = _multi()
        info = m.get_transfer_info()
        self.assertEqual(info["dl_info_speed"], 20)    # 10 + 10
        self.assertEqual(info["up_info_speed"], 40)    # 20 + 20
        self.assertEqual(info["connection_status"], "connected")

    def test_login_connects_all(self) -> None:
        m, qb, tr = _multi()
        m.login()
        self.assertTrue(qb.logged_in and tr.logged_in)

    def test_getattr_forwards_to_primary(self) -> None:
        m, _qb, _tr = _multi()
        self.assertEqual(m.get_app_version(), "qbittorrent-1.0")

    def test_sync_maindata_is_withheld(self) -> None:
        m, _qb, _tr = _multi()
        self.assertFalse(hasattr(m, "sync_maindata"))

    def test_tags_merge(self) -> None:
        m, _qb, _tr = _multi()
        self.assertEqual(m.get_tags(), ["qbittorrent", "transmission"])

    def test_source_caps(self) -> None:
        m, _qb, _tr = _multi()
        m.get_torrents()
        self.assertTrue(m.source_caps("q1").native_search)       # qBittorrent
        self.assertFalse(m.source_caps("t1").native_search)      # Transmission


class MultiBackendRoutingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.m, self.qb, self.tr = _multi()
        self.m.get_torrents()   # populate the hash->source index

    def test_capabilities_is_primary(self) -> None:
        self.assertIs(self.m.capabilities, QBITTORRENT_CAPS)
        self.assertIs(self.m.caps_for("transmission"), TRANSMISSION_CAPS)
        self.assertTrue(self.m.is_v5)

    def test_detail_reads_route(self) -> None:
        self.m.get_torrent_trackers("t1")
        self.m.get_torrent_files("t1")
        self.m.get_torrent_peers("q1")
        self.assertIn(("trackers", "t1"), self.tr.calls)
        self.assertIn(("files", "t1"), self.tr.calls)
        self.assertIn(("peers", "q1"), self.qb.calls)

    def test_tag_and_limit_ops_route(self) -> None:
        self.m.force_start_torrents("q1")
        self.m.add_tags("t1", "x")
        self.m.remove_tags("t1", "x")
        self.m.set_torrent_download_limit("q2", 1000)
        self.m.set_torrent_upload_limit("q2", 500)
        self.assertIn(("force", (["q1"], True)), self.qb.calls)
        self.assertIn(("addtags", (["t1"], "x")), self.tr.calls)
        self.assertIn(("rmtags", (["t1"], "x")), self.tr.calls)
        self.assertIn(("tdl", (["q2"], 1000)), self.qb.calls)
        self.assertIn(("tul", (["q2"], 500)), self.qb.calls)

    def test_file_tracker_export_route(self) -> None:
        self.m.set_file_priority("t1", [0, 1], 7)
        self.m.add_trackers("q1", ["udp://x"])
        self.assertEqual(self.m.export_torrent("t1"), b"d")
        self.assertIn(("fprio", ("t1", [0, 1], 7)), self.tr.calls)
        self.assertIn(("addtr", ("q1", ["udp://x"])), self.qb.calls)
        self.assertIn(("export", "t1"), self.tr.calls)

    def test_add_torrent_file_routes(self) -> None:
        self.m.add_torrent_file("a.torrent", b"d", source="transmission")
        self.assertIn("a.torrent", self.tr.added)

    def test_global_speed_ops(self) -> None:
        self.assertTrue(self.m.get_speed_limits_mode())   # transmission turtle on
        self.m.toggle_speed_limits_mode()
        self.m.set_global_download_limit(2000)
        self.m.set_global_upload_limit(1000)
        self.assertIn(("toggle", None), self.qb.calls)
        self.assertIn(("toggle", None), self.tr.calls)
        self.assertIn(("gdl", 2000), self.qb.calls)
        self.assertIn(("gul", 1000), self.tr.calls)

    def test_categories_merge(self) -> None:
        cats = self.m.get_categories()
        self.assertEqual(set(cats), {"qbittorrent", "transmission"})

    def test_unknown_hash_falls_back_to_primary(self) -> None:
        m2, qb2, _tr2 = _multi()          # fresh, empty index
        m2.rename_torrent("ghost", "z")   # not in any client
        self.assertIn(("rename", ("ghost", "z")), qb2.calls)

    def test_login_all_fail_raises(self) -> None:
        def boom() -> None:
            raise QBittorrentError("down")
        self.qb.login = boom       # type: ignore[method-assign]
        self.tr.login = boom       # type: ignore[method-assign]
        with self.assertRaises(QBittorrentError):
            self.m.login()


class SourceTagTests(unittest.TestCase):
    def test_source_tag_only_for_known_sources(self) -> None:
        from handlers.router_parts.torrents import _source_tag
        self.assertIn("🔵", _source_tag("qbittorrent"))
        self.assertIn("🟠", _source_tag("transmission"))
        self.assertEqual(_source_tag(None), "")
        self.assertEqual(_source_tag(""), "")


if __name__ == "__main__":
    unittest.main()
