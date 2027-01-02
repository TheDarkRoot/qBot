"""Prowlarr / Jackett."""

from __future__ import annotations

import json
import unittest
import urllib.error
import urllib.parse
from typing import Any
from unittest import mock


class _Resp:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def read(self, n: int = -1) -> bytes:
        return self.body if n < 0 else self.body[:n]

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *a: Any) -> None:
        pass


class IndexerTests(unittest.TestCase):
    H = "0123456789abcdef0123456789abcdef01234567"

    def test_prowlarr_answer(self) -> None:
        from core import indexers
        raw = json.dumps([
            {"title": "Ubuntu", "size": 100, "seeders": 5, "leechers": 1, "infoHash": self.H, "magnetUrl": f"magnet:?xt=urn:btih:{self.H}",
             "indexer": "Private", "protocol": "torrent"},
            {"title": "Arch", "size": 50, "seeders": 9, "downloadUrl": "http://p:9696/1/download?apikey=SECRET", "indexer": "Pub"},
            {"title": "Usenet", "protocol": "usenet", "downloadUrl": "http://x"},
            {"title": "", "magnetUrl": "magnet:?xt=urn:btih:" + self.H},
        ]).encode()
        res = indexers.parse_answer("prowlarr", raw)
        self.assertEqual([r["title"] for r in res], ["Arch", "Ubuntu"], "sorted by seeders, usenet left out")
        self.assertEqual(res[0]["link"], "http://p:9696/1/download?apikey=SECRET")
        self.assertEqual(res[0]["magnet"], "")
        self.assertEqual(res[1]["source"], "Prowlarr: Private")
        self.assertEqual(res[1]["info_hash"], self.H)

    def test_jackett_answer_and_magnet_from_hash(self) -> None:
        from core import indexers
        raw = json.dumps({"Results": [{"Title": "Debian", "Size": 7, "Seeders": 3, "Peers": 4, "InfoHash": self.H.upper(),
                                       "MagnetUri": None, "Link": "http://j/dl?apikey=K", "Tracker": "T"}]}).encode()
        res = indexers.parse_answer("jackett", raw)
        self.assertTrue(res[0]["magnet"].startswith(f"magnet:?xt=urn:btih:{self.H}"))
        self.assertEqual(res[0]["link"], "", "a magnet link is preferred")
        self.assertEqual(res[0]["leechers"], 1, "v2.31: Jackett's Peers include the seeders")

    def test_requests_urls_and_errors(self) -> None:
        from core import indexers
        req = indexers.build_request("prowlarr", "http://h:9696/", "KEY", "a b", 20)
        self.assertEqual(req.full_url, "http://h:9696/api/v1/search?query=a+b&type=search&limit=20&indexerIds=-2")
        self.assertEqual(req.get_header("X-api-key"), "KEY")
        self.assertIn("/api/v2.0/indexers/all/results?apikey=K&Query=a+b", indexers.build_request("jackett", "https://h", "K", "a b").full_url)
        for bad in ("ftp://h", "h:9696", "http://h/?x=1", ""):
            with self.assertRaises(ValueError):
                indexers.validate_url(bad)
        cfg = {"indexer_kind": "prowlarr", "indexer_url": "http://h:9696", "indexer_key": "k" * 20}
        opener = mock.Mock()
        opener.open.side_effect = urllib.error.HTTPError("u", 401, "no", {}, None)  # type: ignore[arg-type]
        with self.assertRaisesRegex(RuntimeError, "API key"):
            indexers.search(cfg, "x", opener=opener)
        opener.open.side_effect = None
        opener.open.return_value = _Resp(b"<html>")
        with self.assertRaisesRegex(RuntimeError, "unexpected"):
            indexers.search(cfg, "x", opener=opener)
        with self.assertRaises(RuntimeError):
            indexers.search({}, "x")

    def test_engine_is_used_only_when_set_up(self) -> None:
        import core.search_engines as S
        calls: list[str] = []

        def fake(cfg: Any, q: str, limit: int = 50, timeout: int = 15) -> list[dict[str, Any]]:
            calls.append(q)
            return [{"title": "T", "magnet": "", "link": "http://x/dl", "info_hash": "", "size": 1, "seeders": 1, "leechers": 0,
                     "source": "Prowlarr: X"}]
        others = {name: mock.patch.object(S, name, return_value=[]) for name in dir(S)
                  if name.startswith("_search_") and callable(getattr(S, name))}
        for p in others.values():
            p.start()
            self.addCleanup(p.stop)
        with mock.patch.object(S.indexers, "search", fake):
            res = S.search_torrents("ubuntu", engines=["indexer"], indexer={})
            self.assertEqual(calls, [], "not set up: the other engines are used instead")
            res = S.search_torrents("ubuntu", engines=["indexer"],
                                    indexer={"indexer_url": "http://h", "indexer_key": "k" * 20})
        self.assertEqual(calls, ["ubuntu"])
        self.assertEqual(res["results"][0]["link"], "http://x/dl")


class IndexerKeyAndCategoryTests(unittest.TestCase):
    def test_jackett_key_goes_in_the_url_only(self) -> None:
        from core import indexers
        req = indexers.build_request("jackett", "http://h:9117", "KEY", "a b", categories=[2000, "5000", 1234, 2000])
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query)
        self.assertEqual(query["apikey"], ["KEY"])
        self.assertEqual(query["Query"], ["a b"])
        self.assertEqual(query["Category[]"], ["2000", "5000"], "unknown and repeated categories are dropped")
        self.assertIsNone(req.get_header("X-api-key"))

    def test_prowlarr_asks_torrent_indexers_with_categories(self) -> None:
        from core import indexers
        req = indexers.build_request("prowlarr", "http://h:9696", "KEY", "x", 30, categories=[5000])
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query)
        self.assertEqual((query["indexerIds"], query["categories"], query["limit"]), (["-2"], ["5000"], ["30"]))
        self.assertNotIn("apikey", query)
        self.assertEqual(req.get_header("X-api-key"), "KEY")

    def test_categories_are_normalized_and_passed_on(self) -> None:
        from core import indexers
        self.assertEqual(indexers.normalize_categories(["2000", 3000, "x", None, 9999, 3000]), [2000, 3000])
        self.assertEqual(indexers.normalize_categories("2000"), [])
        seen: list[str] = []

        class _Opener:
            def open(self, req: Any, timeout: int = 0) -> Any:
                seen.append(req.full_url)
                raise urllib.error.URLError("offline")
        cfg = {"indexer_kind": "prowlarr", "indexer_url": "http://h", "indexer_key": "k" * 20, "indexer_categories": [7000]}
        with self.assertRaises(RuntimeError):
            indexers.search(cfg, "book", opener=_Opener())
        self.assertIn("categories=7000", seen[0])


if __name__ == "__main__":
    unittest.main()
