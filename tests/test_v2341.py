"""v2.34.1: the Transmission RPC client — field mapping, state mapping and RPC building.

Network is faked by replacing ``_rpc`` with a recorder, so these tests exercise the mapping and the RPC
arguments the client builds, not a real Transmission.
"""

from __future__ import annotations

import unittest
from typing import Any

from api.qbittorrent import QBittorrentError
from api.transmission import TransmissionClient, _passes_filter


def _client(responses: dict[str, Any] | None = None):
    c = TransmissionClient("http://t.example:9091")
    calls: list[tuple[str, dict]] = []
    resp = responses or {}

    def fake_rpc(method: str, arguments: dict | None = None) -> dict:
        calls.append((method, arguments or {}))
        value = resp.get(method, {})
        return value(arguments or {}) if callable(value) else value

    c._rpc = fake_rpc  # type: ignore[assignment]
    return c, calls


def _raw(**over: Any) -> dict[str, Any]:
    base = {
        "hashString": "abc123", "name": "Movie", "totalSize": 2000, "leftUntilDone": 0, "percentDone": 1.0,
        "status": 6, "rateDownload": 0, "rateUpload": 1500, "uploadRatio": 1.5, "uploadedEver": 3000,
        "addedDate": 1_700_000_000, "activityDate": 1_700_100_000, "doneDate": 1_700_050_000,
        "secondsSeeding": 7200, "secondsDownloading": 3600, "eta": -1, "downloadDir": "/data",
        "labels": ["movies", "hd"], "peersConnected": 4, "peersSendingToUs": 1, "peersGettingFromUs": 3,
        "queuePosition": 2, "isStalled": False, "error": 0, "id": 7,
    }
    base.update(over)
    return base


class MappingTests(unittest.TestCase):
    def test_map_torrent_fields(self) -> None:
        t = TransmissionClient._map_torrent(_raw())
        self.assertEqual(t["hash"], "abc123")
        self.assertEqual(t["name"], "Movie")
        self.assertEqual(t["size"], 2000)
        self.assertEqual(t["progress"], 1.0)
        self.assertTrue(t["completed"])
        self.assertEqual(t["upspeed"], 1500)
        self.assertEqual(t["ratio"], 1.5)
        self.assertEqual(t["uploaded"], 3000)
        self.assertEqual(t["seeding_time"], 7200)
        self.assertEqual(t["time_active"], 10800)
        self.assertEqual(t["save_path"], "/data")
        self.assertEqual(t["category"], "movies")   # first label becomes the category
        self.assertEqual(t["tags"], "movies, hd")

    def test_state_mapping(self) -> None:
        m = TransmissionClient._status_to_state
        self.assertEqual(m(_raw(status=6, rateUpload=1500)), "uploading")
        self.assertEqual(m(_raw(status=6, rateUpload=0)), "stalledUP")
        self.assertEqual(m(_raw(status=4, rateDownload=1500, percentDone=0.5)), "downloading")
        self.assertEqual(m(_raw(status=4, rateDownload=0, percentDone=0.5)), "stalledDL")
        self.assertEqual(m(_raw(status=0, percentDone=1.0)), "pausedUP")
        self.assertEqual(m(_raw(status=0, percentDone=0.3)), "pausedDL")
        self.assertEqual(m(_raw(status=2, percentDone=0.3)), "checkingDL")
        self.assertEqual(m(_raw(status=3)), "queuedDL")
        self.assertEqual(m(_raw(status=5)), "queuedUP")
        self.assertEqual(m(_raw(error=3, errorString="x")), "error")

    def test_eta_infinite_when_negative(self) -> None:
        self.assertEqual(TransmissionClient._map_torrent(_raw(eta=-1))["eta"], 8640000)
        self.assertEqual(TransmissionClient._map_torrent(_raw(eta=120))["eta"], 120)


class ListingTests(unittest.TestCase):
    def test_get_torrents_maps_and_filters(self) -> None:
        torrents = [_raw(hashString="a", status=6, rateUpload=10), _raw(hashString="b", status=4, percentDone=0.4, rateDownload=5)]
        c, _calls = _client({"torrent-get": {"torrents": torrents}})
        allt = c.get_torrents()
        self.assertEqual({t["hash"] for t in allt}, {"a", "b"})
        dl = c.get_torrents(filter_state="downloading")
        self.assertEqual([t["hash"] for t in dl], ["b"])
        seed = c.get_torrents(filter_state="seeding")
        self.assertEqual([t["hash"] for t in seed], ["a"])

    def test_get_torrent_uses_ids(self) -> None:
        c, calls = _client({"torrent-get": {"torrents": [_raw(hashString="xyz")]}})
        t = c.get_torrent("xyz")
        self.assertEqual(t["hash"], "xyz")
        self.assertEqual(calls[0][1]["ids"], ["xyz"])

    def test_files_mapping(self) -> None:
        resp = {"torrent-get": {"torrents": [{
            "files": [{"name": "a.mkv", "length": 100, "bytesCompleted": 50},
                      {"name": "b.nfo", "length": 10, "bytesCompleted": 10}],
            "fileStats": [{"wanted": True, "priority": 1}, {"wanted": False, "priority": 0}],
        }]}}
        c, _ = _client(resp)
        files = c.get_torrent_files("x")
        self.assertEqual(files[0]["name"], "a.mkv")
        self.assertEqual(files[0]["progress"], 0.5)
        self.assertEqual(files[0]["priority"], 7)   # high
        self.assertEqual(files[1]["priority"], 0)   # unwanted

    def test_trackers_mapping(self) -> None:
        resp = {"torrent-get": {"torrents": [{"trackerStats": [
            {"announce": "http://tr/announce", "lastAnnounceSucceeded": True, "lastAnnounceResult": "OK",
             "seederCount": 5, "leecherCount": 2, "tier": 0}]}]}}
        c, _ = _client(resp)
        trs = c.get_torrent_trackers("x")
        self.assertEqual(trs[0]["url"], "http://tr/announce")
        self.assertEqual(trs[0]["num_seeds"], 5)
        self.assertEqual(trs[0]["status"], 2)


class ControlTests(unittest.TestCase):
    def test_control_rpc_methods(self) -> None:
        c, calls = _client()
        c.pause_torrents("h1|h2")
        c.resume_torrents("h1")
        c.delete_torrents("h1", delete_files=True)
        c.recheck_torrents("h1")
        c.reannounce_torrents("h1")
        by = {m: a for m, a in calls}
        self.assertEqual(by["torrent-stop"]["ids"], ["h1", "h2"])
        self.assertEqual(by["torrent-start"]["ids"], ["h1"])
        self.assertEqual(by["torrent-remove"], {"ids": ["h1"], "delete-local-data": True})
        self.assertIn("torrent-verify", by)
        self.assertIn("torrent-reannounce", by)

    def test_add_magnet_and_file(self) -> None:
        c, calls = _client({"torrent-add": {"torrent-added": {"hashString": "n"}}})
        self.assertTrue(c.add_magnet("magnet:?xt=1", save_path="/d", category="tv", paused=True))
        args = calls[0][1]
        self.assertEqual(args["filename"], "magnet:?xt=1")
        self.assertEqual(args["download-dir"], "/d")
        self.assertEqual(args["labels"], ["tv"])
        self.assertTrue(args["paused"])
        calls.clear()
        self.assertTrue(c.add_torrent_file("x.torrent", b"data"))
        self.assertIn("metainfo", calls[0][1])

    def test_set_limits_convert_to_kb(self) -> None:
        c, calls = _client()
        c.set_torrent_download_limit("h", 1024 * 1024)   # 1 MiB/s -> 1024 KB/s
        self.assertEqual(calls[0][1], {"ids": ["h"], "downloadLimited": True, "downloadLimit": 1024})
        c.set_global_upload_limit(0)
        self.assertEqual(calls[1][1], {"speed-limit-up-enabled": False, "speed-limit-up": 0})

    def test_queue_priority(self) -> None:
        c, calls = _client()
        c.top_priority("h"); c.bottom_priority("h"); c.increase_priority("h"); c.decrease_priority("h")
        self.assertEqual([m for m, _ in calls],
                         ["queue-move-top", "queue-move-bottom", "queue-move-up", "queue-move-down"])

    def test_set_category_sets_labels(self) -> None:
        c, calls = _client()
        c.set_category("h", "movies")
        self.assertEqual(calls[0], ("torrent-set", {"ids": ["h"], "labels": ["movies"]}))

    def test_file_priority_unwanted(self) -> None:
        c, calls = _client()
        c.set_file_priority("h", [0, 1], 0)
        self.assertEqual(calls[0][1], {"ids": ["h"], "files-unwanted": [0, 1]})


class CapabilityGapTests(unittest.TestCase):
    def test_export_raises(self) -> None:
        c, _ = _client()
        with self.assertRaises(QBittorrentError):
            c.export_torrent("h")

    def test_rss_and_search_raise(self) -> None:
        c, _ = _client()
        with self.assertRaises(QBittorrentError):
            c.get_rss_items()
        with self.assertRaises(QBittorrentError):
            c.get_search_plugins()

    def test_peers_empty_and_log_empty(self) -> None:
        c, _ = _client()
        self.assertEqual(c.get_torrent_peers("h"), {})
        self.assertEqual(c.get_main_log(), [])

    def test_capabilities_present(self) -> None:
        c, _ = _client()
        self.assertEqual(c.capabilities.name, "transmission")
        self.assertFalse(c.capabilities.categories)
        self.assertTrue(c.capabilities.reannounce)


class SessionTests(unittest.TestCase):
    def test_transfer_info_and_prefs(self) -> None:
        c, _ = _client({
            "session-stats": {"downloadSpeed": 100, "uploadSpeed": 200, "current-stats": {"downloadedBytes": 5, "uploadedBytes": 6}},
            "session-get": {"download-dir": "/data", "incomplete-dir": "/tmp", "incomplete-dir-enabled": True},
        })
        info = c.get_transfer_info()
        self.assertEqual(info["dl_info_speed"], 100)
        self.assertEqual(info["up_info_speed"], 200)
        prefs = c.get_preferences()
        self.assertEqual(prefs["save_path"], "/data")
        self.assertEqual(prefs["temp_path"], "/tmp")
        self.assertTrue(prefs["temp_path_enabled"])


class FilterHelperTests(unittest.TestCase):
    def test_filter_helper(self) -> None:
        t = TransmissionClient._map_torrent(_raw(status=6, rateUpload=10))
        self.assertTrue(_passes_filter(t, None))
        self.assertTrue(_passes_filter(t, "seeding"))
        self.assertTrue(_passes_filter(t, "completed"))
        self.assertFalse(_passes_filter(t, "downloading"))


if __name__ == "__main__":
    unittest.main()
