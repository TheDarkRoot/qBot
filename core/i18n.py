from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Dict, List, Tuple

SUPPORTED_LANGUAGES: Tuple[Tuple[str, str, str], ...] = (
    ("tr", "🇹🇷", "Türkçe"),
    ("en", "🇬🇧", "English"),
    ("de", "🇩🇪", "Deutsch"),
    ("fr", "🇫🇷", "Français"),
    ("it", "🇮🇹", "Italiano"),
    ("es", "🇪🇸", "Español"),
    ("pt", "🇵🇹", "Português"),
    ("id", "🇮🇩", "Bahasa Indonesia"),
    ("ru", "🇷🇺", "Русский"),
    ("uk", "🇺🇦", "Українська"),
    ("fa", "🇮🇷", "فارسی"),
    ("ar", "🇸🇦", "العربية"),
    ("zh", "🇨🇳", "简体中文"),
)

_LANG_LABELS: Dict[str, str] = {
    code: f"{flag} {name}" for code, flag, name in SUPPORTED_LANGUAGES
}
_VALID_CODES = {code for code, _, _ in SUPPORTED_LANGUAGES}


def get_language_label(code: str) -> str:
    cleaned = str(code or "").strip().lower()
    return _LANG_LABELS.get(cleaned, cleaned.upper() or "EN")


def is_supported_language(code: str) -> bool:
    return str(code or "").strip().lower() in _VALID_CODES


class Translator:
    """Thread-safe JSON locale loader with live language switching and English fallback."""

    def __init__(self, locales_dir: Path, language: str = "tr") -> None:
        self._dir = Path(locales_dir)
        self._lock = threading.RLock()
        self._logger = logging.getLogger("qbot.i18n")
        self._fallback: Dict[str, str] = self._load_file("en")
        self._language: str = "en"
        self._messages: Dict[str, str] = {}
        self.set_language(language)

    def _load_file(self, code: str) -> Dict[str, str]:
        path = self._dir / f"{code}.json"
        if not path.exists():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {str(k): str(v) for k, v in raw.items()}
        except (OSError, json.JSONDecodeError) as exc:
            self._logger.warning("Failed to load locale '%s': %s", path, exc)
        return {}

    @property
    def language(self) -> str:
        with self._lock:
            return self._language

    @property
    def native_label(self) -> str:
        with self._lock:
            return get_language_label(self._language)

    def available_languages(self) -> List[Tuple[str, str, str]]:
        """Return supported languages in fixed display order."""
        return list(SUPPORTED_LANGUAGES)

    def set_language(self, language: str) -> str:
        code = str(language or "").strip().lower()
        if code not in _VALID_CODES:
            code = "en"

        loaded = self._load_file(code)
        if not loaded and code != "en":
            self._logger.warning(
                "Locale file '%s.json' missing or empty; falling back to 'en'.", code
            )
            code = "en"
            loaded = dict(self._fallback)

        with self._lock:
            self._language = code
            self._messages = loaded
            return self._language

    def t(self, key: str, **kwargs: object) -> str:
        with self._lock:
            template = self._messages.get(key)
            if template is None:
                template = self._fallback.get(key, key)

        if not kwargs:
            return template
        try:
            return template.format(**kwargs)
        except (KeyError, ValueError, IndexError):
            return template