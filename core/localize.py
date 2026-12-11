"""Bildirimleri her alicinin kendi dilinde gondermek icin yardimcilar.

Arka plan servisleri (bildirimci, otomasyon, saglik izleyici, zamanlayici) metni bir kez olusturup
tum yoneticilere gonderir. Yoneticiler farkli diller secmis olabilir; bu yuzden "yalnizca mesaj
olusturup gonderen" (yan etkisiz) metotlar `@per_recipient_language` ile isaretlenir. Metot,
alicilar dillerine gore gruplanarak her grup icin bir kez, o dilde calistirilir; icindeki
`_broadcast` yalnizca o gruba gonderir (bkz. `recipients`).
"""

from __future__ import annotations

import functools
import threading
from typing import Any, Callable, Dict, List, TypeVar

_LOCAL = threading.local()
F = TypeVar("F", bound=Callable[..., Any])


def recipients(service: Any) -> List[int]:
    """Su anki dil grubunun alicilari; grup yoksa servisin tum alicilari."""
    override = getattr(_LOCAL, "ids", None)
    if override is not None:
        return list(override)
    return [int(c) for c in getattr(service, "_chat_ids", [])]


def group_by_language(translator: Any, chat_ids: List[int]) -> Dict[str, List[int]]:
    groups: Dict[str, List[int]] = {}
    for cid in chat_ids:
        groups.setdefault(str(translator.user_language(int(cid))), []).append(int(cid))
    return groups


def per_recipient_language(method: F) -> F:
    """Yan etkisiz bir "mesaj olustur ve gonder" metodunu her dil grubu icin bir kez calistir."""

    @functools.wraps(method)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        if getattr(_LOCAL, "ids", None) is not None:  # zaten bir dil grubunun icindeyiz
            return method(self, *args, **kwargs)
        tr = self._tr
        groups = group_by_language(tr, [int(c) for c in getattr(self, "_chat_ids", [])])
        try:
            for lang, ids in groups.items():
                _LOCAL.ids = ids
                with tr.using(lang):
                    method(self, *args, **kwargs)
        finally:
            _LOCAL.ids = None
        return None

    return wrapper  # type: ignore[return-value]
