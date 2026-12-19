"""v2.34.3: the dual-client interface — source picker on add, per-source settings, services badge,
notification source labels and capability gating."""

from __future__ import annotations

import unittest
from typing import Any

from core.backends import QBITTORRENT_CAPS, TRANSMISSION_CAPS, source_icon, source_label
from core.multi_backend import MultiBackend
from tests.helpers import bare_router
from tests.test_v2342 import FakeClient


def _multi() -> MultiBackend:
    qb = FakeClient("qbittorrent", QBITTORRENT_CAPS, [{"hash": "q1", "name": "A"}])
    tr = FakeClient("transmission", TRANSMISSION_CAPS, [{"hash": "t1", "name": "C"}])
    m = MultiBackend({"qbittorrent": qb, "transmission": tr}, primary="qbittorrent")
    m.get_torrents()   # populate the index
    return m


class SourceDisplayTests(unittest.TestCase):
    def test_icon_and_label(self) -> None:
        self.assertEqual(source_label("qbittorrent"), "qBittorrent")
        self.assertEqual(source_label("transmission"), "Transmission")
        self.assertTrue(source_icon("qbittorrent"))
        self.assertEqual(source_icon("nope"), "")
        self.assertEqual(source_label("custom"), "custom")   # unknown: echoes the name


class PerSourceSpeedTests(unittest.TestCase):
    def test_source_limits_route_to_one_client(self) -> None:
        m = _multi()
        m.source_set_download_limit("transmission", 5000)
        m.source_set_upload_limit("qbittorrent", 3000)
        self.assertIn(("gdl", 5000), m._clients["transmission"].calls)
        self.assertNotIn(("gdl", 5000), m._clients["qbittorrent"].calls)
        self.assertIn(("gul", 3000), m._clients["qbittorrent"].calls)

    def test_source_turtle_and_transfer(self) -> None:
        m = _multi()
        self.assertTrue(m.source_speed_limits_mode("transmission"))    # fake: transmission turtle on
        self.assertFalse(m.source_speed_limits_mode("qbittorrent"))
        m.source_toggle_speed_limits_mode("qbittorrent")
        self.assertIn(("toggle", None), m._clients["qbittorrent"].calls)
        self.assertEqual(m.source_transfer_info("qbittorrent")["dl_info_speed"], 10)


class ServiceBadgeTests(unittest.TestCase):
    def test_backend_detection(self) -> None:
        from handlers.features.services import _service_backend
        self.assertEqual(_service_backend("S88transmission"), "transmission")
        self.assertEqual(_service_backend("S87qbittorrent-nox"), "qbittorrent")
        self.assertEqual(_service_backend("S80samba"), "")

    def test_badge_marks_active_backend(self) -> None:
        r = bare_router()
        r._qbt = _multi()
        self.assertIn("⭐", r._service_badge("S88transmission"))   # active backend
        self.assertTrue(r._service_badge("S87qbittorrent-nox"))
        self.assertEqual(r._service_badge("S80samba"), "")         # unrecognized

    def test_single_client_badge(self) -> None:
        r = bare_router()
        r._qbt = FakeClient("qbittorrent", QBITTORRENT_CAPS, [])
        # qBittorrent is the only client: its own service is still starred, transmission is not active.
        self.assertIn("⭐", r._service_badge("S87qbittorrent-nox"))
        self.assertNotIn("⭐", r._service_badge("S88transmission"))


class CapabilityGateTests(unittest.TestCase):
    def test_cap_helper(self) -> None:
        r = bare_router()
        self.assertTrue(r._cap(QBITTORRENT_CAPS, "export_torrent"))
        self.assertFalse(r._cap(TRANSMISSION_CAPS, "export_torrent"))
        self.assertFalse(r._cap(TRANSMISSION_CAPS, "peer_management"))
        self.assertTrue(r._cap(None, "anything"))                  # unknown caps: allow (single client)

    def test_caps_for_torrent_resolves_source(self) -> None:
        r = bare_router()
        r._qbt = _multi()
        self.assertFalse(r._caps_for_torrent({"hash": "t1"}).export_torrent)   # transmission torrent
        self.assertTrue(r._caps_for_torrent({"hash": "q1"}).export_torrent)    # qbittorrent torrent

    def test_multi_accessor(self) -> None:
        r = bare_router()
        r._qbt = FakeClient("qbittorrent", QBITTORRENT_CAPS, [])
        self.assertIsNone(r._multi())
        r._qbt = _multi()
        self.assertIsNotNone(r._multi())


class SpeedPanelScopeTests(unittest.TestCase):
    def test_multi_shows_scope_row(self) -> None:
        r = bare_router()
        r._qbt = _multi()
        _text, markup = r._render_speed_panel(admin=True, scope="*")
        flat = [b["callback_data"] for row in markup["inline_keyboard"] for b in row if "callback_data" in b]
        self.assertIn("sp:m", flat)                       # "All" scope
        self.assertIn("sp:m:transmission", flat)          # per-source scope button
        self.assertTrue(any(c.startswith("sp:dl:") for c in flat))

    def test_scoped_presets_carry_source(self) -> None:
        r = bare_router()
        r._qbt = _multi()
        _text, markup = r._render_speed_panel(admin=True, scope="transmission")
        flat = [b["callback_data"] for row in markup["inline_keyboard"] for b in row if "callback_data" in b]
        self.assertTrue(any(c.startswith("sp:dl:") and c.endswith(":transmission") for c in flat))
        self.assertIn("sp:tu:transmission", flat)

    def test_single_client_no_scope_row(self) -> None:
        r = bare_router()
        r._qbt = FakeClient("qbittorrent", QBITTORRENT_CAPS, [])
        _text, markup = r._render_speed_panel(admin=True)
        flat = [b["callback_data"] for row in markup["inline_keyboard"] for b in row if "callback_data" in b]
        self.assertNotIn("sp:m:qbittorrent", flat)
        self.assertIn("sp:dl:0", flat)                    # plain presets, no source suffix


class PreaddSourceTests(unittest.TestCase):
    def _router(self) -> Any:
        r = bare_router()
        r._qbt = _multi()
        return r

    def test_sources_and_primary(self) -> None:
        r = self._router()
        self.assertEqual(r._torrent_sources(), ["qbittorrent", "transmission"])
        self.assertEqual(r._primary_source(), "qbittorrent")

    def test_source_kwarg_only_multi(self) -> None:
        r = self._router()
        self.assertEqual(r._source_kwarg({"source": "transmission"}), {"source": "transmission"})
        r._qbt = FakeClient("qbittorrent", QBITTORRENT_CAPS, [])
        self.assertEqual(r._source_kwarg({"source": "qbittorrent"}), {})   # single client: no kwarg

    def test_cycle_source(self) -> None:
        from handlers.router_parts.preadd import _PreaddCall
        r = self._router()
        item = {"source": "qbittorrent"}
        call = _PreaddCall("cb", 1, 2, "pid", item)
        r._preadd_cycle_source(call, [])
        self.assertEqual(item["source"], "transmission")
        r._preadd_cycle_source(call, [])
        self.assertEqual(item["source"], "qbittorrent")    # wraps around


if __name__ == "__main__":
    unittest.main()
