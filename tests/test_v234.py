"""v2.34.0: the torrent-backend abstraction (foundation for Transmission support).

No behaviour changes: the factory still builds the qBittorrent client by default, and the client now
declares its capabilities. The Transmission capabilities are defined so the later UI work can gate on them.
"""

from __future__ import annotations

import unittest

from core import backends
from core.backends import BackendError, Capabilities, build_backend, capabilities_for, normalize_backend_name
from core.config import DEFAULT_CONFIG


def _cfg(backend: str | None = None) -> dict:
    cfg = {
        "torrent": {"backend": backend} if backend is not None else {},
        "qbittorrent": {"url": "http://127.0.0.1:9080", "username": "admin", "password": "", "verify_ssl": True, "timeout": 15},
    }
    return cfg


class BackendNameTests(unittest.TestCase):
    def test_aliases_normalize(self) -> None:
        for raw in ("", "qbittorrent", "qbt", "QB", "  qBittorrent  "):
            self.assertEqual(normalize_backend_name(raw), "qbittorrent")
        for raw in ("transmission", "tr", "Transmission-Daemon"):
            self.assertEqual(normalize_backend_name(raw), "transmission")

    def test_unknown_name_raises(self) -> None:
        with self.assertRaises(BackendError):
            normalize_backend_name("deluge")


class CapabilityTests(unittest.TestCase):
    def test_qbittorrent_supports_everything_qbot_uses(self) -> None:
        caps = capabilities_for("qbittorrent")
        self.assertIsInstance(caps, Capabilities)
        for flag in ("categories", "native_rss", "native_search", "sequential_download",
                     "per_file_priority", "tracker_edit", "export_torrent", "peer_management"):
            self.assertTrue(getattr(caps, flag), flag)

    def test_transmission_caps_mark_the_gaps(self) -> None:
        caps = capabilities_for("transmission")
        # Things Transmission does not have (qBot hides them or provides its own):
        self.assertFalse(caps.categories)       # labels instead
        self.assertFalse(caps.native_rss)       # qBot's own RSS covers it
        self.assertFalse(caps.native_search)    # qBot's own search covers it
        self.assertFalse(caps.export_torrent)
        self.assertFalse(caps.tracker_edit)
        # Core things it does have:
        for flag in ("reannounce", "set_location", "recheck", "per_file_priority", "alt_speed"):
            self.assertTrue(getattr(caps, flag), flag)


class FactoryTests(unittest.TestCase):
    def test_default_builds_qbittorrent(self) -> None:
        client = build_backend(_cfg())
        self.assertEqual(client.BACKEND_NAME, "qbittorrent")
        self.assertEqual(client.capabilities.name, "qbittorrent")

    def test_explicit_qbittorrent(self) -> None:
        client = build_backend(_cfg("qbittorrent"))
        self.assertEqual(client.capabilities.label, "qBittorrent")

    def test_transmission_builds(self) -> None:
        cfg = _cfg("transmission")
        cfg["transmission"] = {"url": "http://127.0.0.1:9091/transmission/rpc", "username": "", "password": "",
                               "verify_ssl": True, "timeout": 15}
        client = build_backend(cfg)
        self.assertEqual(client.BACKEND_NAME, "transmission")
        self.assertEqual(client.capabilities.name, "transmission")

    def test_unknown_backend_raises(self) -> None:
        with self.assertRaises(BackendError):
            build_backend(_cfg("rtorrent"))


class ConfigTests(unittest.TestCase):
    def test_default_config_has_backend(self) -> None:
        self.assertEqual(DEFAULT_CONFIG["torrent"]["backend"], "qbittorrent")

    def test_both_backends_registered(self) -> None:
        self.assertEqual({c.name for c in (backends.QBITTORRENT_CAPS, backends.TRANSMISSION_CAPS)},
                         {"qbittorrent", "transmission"})


if __name__ == "__main__":
    unittest.main()
