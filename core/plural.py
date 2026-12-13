"""Plural categories (CLDR rules, whole numbers only) for the bot's 17 languages (v2.31).

Texts with a count can have variants in locales/plural/<lang>.json:
    {"added_magnet": {"one": "…{count} torrent…", "few": "…", "many": "…"}}
Translator.t(key, count=n) picks the variant of n's category and falls back to the normal text
(which serves as "other"). Languages without plural forms after numbers (Turkish, Japanese, …) need
no file at all.
"""

from __future__ import annotations

from typing import Any

# Which categories each language uses besides "other" (for checking the files).
CATEGORIES: dict[str, tuple[str, ...]] = {
    "en": ("one",), "de": ("one",), "es": ("one",), "it": ("one",), "fr": ("one",), "pt": ("one",),
    "ru": ("one", "few", "many"), "uk": ("one", "few", "many"), "pl": ("one", "few", "many"),
    "ar": ("zero", "one", "two", "few", "many"),
}


def category(language: str, value: Any) -> str:
    try:
        n = abs(int(value))
    except (TypeError, ValueError):
        return "other"
    lang = str(language or "").split("-")[0].lower()
    if lang in ("en", "de", "es", "it"):
        return "one" if n == 1 else "other"
    if lang in ("fr", "pt"):
        return "one" if n in (0, 1) else "other"
    if lang in ("ru", "uk"):
        if n % 10 == 1 and n % 100 != 11:
            return "one"
        if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
            return "few"
        return "many"
    if lang == "pl":
        if n == 1:
            return "one"
        if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
            return "few"
        return "many"
    if lang == "ar":
        if n == 0:
            return "zero"
        if n == 1:
            return "one"
        if n == 2:
            return "two"
        if 3 <= n % 100 <= 10:
            return "few"
        if 11 <= n % 100 <= 99:
            return "many"
        return "other"
    return "other"
