"""No language falls back to English unnoticed: a new text must be translated in all 17 files."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

LOCALES = Path(__file__).resolve().parent.parent / "locales"
# Names and abbreviations that are the same everywhere; with them a text may stay as it is in English.
_NAMES = re.compile(r"qbittorrent|qbot|watchdog|entware|prowlarr|jackett|keendns|s\.m\.a\.r\.t\.|torrents?|webui|magnet|exif|zram|swap|admin|"
                    r"operator|router|temp|auto|opkg|system|disks?|software|trackers|usb|flash|ram|rss|url|lan|wan|mac|ssl|ip|pc|seed", re.IGNORECASE)


def _words(text: str) -> list[str]:
    plain = re.sub(r"<[^>]*>|\{[^}]*\}|/\w+|https?://\S+", " ", text)
    return re.findall(r"[^\W\d_]{2,}", _NAMES.sub(" ", plain))


class TranslationTests(unittest.TestCase):
    def test_no_sentence_is_left_in_english(self) -> None:
        texts = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in LOCALES.glob("*.json")}
        english = texts.pop("en")
        self.assertEqual(len(texts), 16)
        for lang, own in sorted(texts.items()):
            same = [key for key, text in english.items() if own[key] == text and len(_words(text)) >= 2]
            self.assertEqual(same, [], f"{lang}: still English")


if __name__ == "__main__":
    unittest.main()
