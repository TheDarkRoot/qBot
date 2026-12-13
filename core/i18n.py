from __future__ import annotations

import contextlib
import json
import logging
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from core import plural

SUPPORTED_LANGUAGES: tuple[tuple[str, str, str], ...] = (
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
    ("ja", "🇯🇵", "日本語"),
    ("ko", "🇰🇷", "한국어"),
    ("pl", "🇵🇱", "Polski"),
    ("vi", "🇻🇳", "Tiếng Việt"),
)

_LANG_LABELS: dict[str, str] = {
    code: f"{flag} {name}" for code, flag, name in SUPPORTED_LANGUAGES
}
_VALID_CODES = {code for code, _, _ in SUPPORTED_LANGUAGES}


def get_language_label(code: str) -> str:
    cleaned = str(code or "").strip().lower()
    return _LANG_LABELS.get(cleaned, cleaned.upper() or "EN")


def is_supported_language(code: str) -> bool:
    return str(code or "").strip().lower() in _VALID_CODES


class Translator:
    """Thread-safe JSON locale loader with live language switching and English fallback.

    Two layers of language selection:
      * the bot-wide default (``set_language``), used for logs and for users without a choice;
      * a per-user choice (``set_user_language``) applied with ``for_user(uid)`` / ``using(code)``.
    ``using`` is thread-local, so each Telegram update and each background job renders in the
    language of the person it talks to without affecting other threads.
    """

    def __init__(self, locales_dir: Path, language: str = "tr") -> None:
        self._dir = Path(locales_dir)
        self._lock = threading.RLock()
        self._logger = logging.getLogger("qbot.i18n")
        self._cache: dict[str, dict[str, str]] = {}
        self._plurals: dict[str, dict[str, dict[str, str]]] = {}   # language -> key -> category -> text
        self._fallback: dict[str, str] = self._load_file("en")
        self._cache["en"] = self._fallback
        self._language: str = "en"
        self._messages: dict[str, str] = {}
        self._user_langs: dict[int, str] = {}
        self._local = threading.local()
        self.set_language(language)

    def _load_file(self, code: str) -> dict[str, str]:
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

    def _load_plural_file(self, code: str) -> dict[str, dict[str, str]]:
        path = self._dir / "plural" / f"{code}.json"
        if not path.exists():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            self._logger.warning("Failed to load plural forms '%s': %s", path, exc)
            return {}
        if not isinstance(raw, dict):
            return {}
        return {str(k): {str(c): str(t) for c, t in v.items()} for k, v in raw.items() if isinstance(v, dict)}

    def _plurals_for(self, code: str) -> dict[str, dict[str, str]]:
        with self._lock:
            cached = self._plurals.get(code)
            if cached is None:
                cached = self._plurals[code] = self._load_plural_file(code)
            return cached

    def _messages_for(self, code: str) -> dict[str, str]:
        with self._lock:
            cached = self._cache.get(code)
            if cached is None:
                cached = self._load_file(code) or self._fallback
                self._cache[code] = cached
            return cached

    # ---- Default (bot-wide) language ----

    @property
    def default_language(self) -> str:
        with self._lock:
            return self._language

    @property
    def language(self) -> str:
        """Active language: the one chosen for this thread, otherwise the default."""
        code = getattr(self._local, "lang", None)
        if code:
            return str(code)
        with self._lock:
            return self._language

    @property
    def native_label(self) -> str:
        return get_language_label(self.language)

    def available_languages(self) -> list[tuple[str, str, str]]:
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
            self._cache[code] = loaded
            return self._language

    # ---- Personal language ----

    def load_user_languages(self, mapping: object) -> None:
        """Load the personal languages from persisted state ({"123": "de"}); invalid entries are ignored."""
        clean: dict[int, str] = {}
        if isinstance(mapping, dict):
            for uid, code in mapping.items():
                try:
                    key = int(uid)
                except (TypeError, ValueError):
                    continue
                c = str(code or "").strip().lower()
                if c in _VALID_CODES:
                    clean[key] = c
        with self._lock:
            self._user_langs = clean

    def export_user_languages(self) -> dict[str, str]:
        with self._lock:
            return {str(uid): code for uid, code in sorted(self._user_langs.items())}

    def set_user_language(self, user_id: int, language: str) -> str:
        code = str(language or "").strip().lower()
        if code not in _VALID_CODES:
            code = "en"
        with self._lock:
            self._user_langs[int(user_id)] = code
        return code

    def user_language(self, user_id: int | None, fallback: str = "") -> str:
        """The person's chosen language; without a choice `fallback` (if supported) or the default."""
        with self._lock:
            if user_id is not None:
                chosen = self._user_langs.get(int(user_id))
                if chosen:
                    return chosen
            fb = str(fallback or "").strip().lower()
            return fb if fb in _VALID_CODES else self._language

    def has_user_language(self, user_id: int) -> bool:
        with self._lock:
            return int(user_id) in self._user_langs

    def release_unused(self, keep: Iterable[str] = ()) -> int:
        """Forget the cached languages nobody uses now (they are read again from disk when needed).

        Registering the command menus loads all 17 languages; on a router every MB counts.
        """
        with self._lock:
            wanted = {"en", self._language, *self._user_langs.values(), *(str(k) for k in keep)}
            unused = [code for code in self._cache if code not in wanted]
            for code in unused:
                del self._cache[code]
            for code in [c for c in self._plurals if c not in wanted]:
                del self._plurals[code]
            return len(unused)

    @contextmanager
    def using(self, language: str | None) -> Iterator[None]:
        """Temporarily make t() calls on this thread use `language`."""
        code = str(language or "").strip().lower()
        prev = getattr(self._local, "lang", None)
        self._local.lang = code if code in _VALID_CODES else None
        try:
            yield
        finally:
            self._local.lang = prev

    def for_user(self, user_id: int | None, fallback: str = "") -> contextlib.AbstractContextManager[None]:
        return self.using(self.user_language(user_id, fallback))

    # ---- Ceviri ----

    def t(self, key: str, **kwargs: object) -> str:
        code = getattr(self._local, "lang", None)
        if code:
            messages = self._messages_for(str(code))
        else:
            with self._lock:
                messages = self._messages
        template = messages.get(key)
        if template is None:
            template = self._fallback.get(key, key)
        elif "count" in kwargs:
            # a text with a number: the plural form of the language, when the language has one for it
            lang = str(code) if code else self.default_language
            forms = self._plurals_for(lang).get(key)
            if forms:
                template = forms.get(plural.category(lang, kwargs["count"]), template)

        if not kwargs:
            return template
        try:
            return template.format(**kwargs)
        except (KeyError, ValueError, IndexError):
            return template
