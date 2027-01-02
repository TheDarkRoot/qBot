#!/usr/bin/env python3
"""The WebUI's console command, for the first account and for a forgotten password. Telegram is not needed.

    python3 webui.py              make the first account, or set a new password for one
    python3 webui.py off | on     switch the WebUI off or on

A running qBot takes changes over at once; after the very first account it has to be restarted.
"""

from __future__ import annotations

import contextlib
import getpass
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

from core.webui_store import FILE_NAME, WebUiStore, valid_name, valid_password  # noqa: E402

TEXTS = {
    "name": ("User name for the WebUI: ", "WebUI kullanıcı adı: "),
    "bad_name": ("2 to 32 characters without spaces.", "2 ile 32 karakter arasında, boşluksuz olmalı."),
    "password": ("Password (at least 8 characters, not shown): ", "Parola (en az 8 karakter, ekranda görünmez): "),
    "again": ("The same password again: ", "Aynı parola, bir daha: "),
    "bad_password": ("At least 8 characters are needed.", "En az 8 karakter gerekli."),
    "differ": ("The two passwords differ.", "İki parola aynı değil."),
    "made": ("The account is ready. Restart qBot once: /opt/etc/init.d/S99qbot restart", "Hesap hazır. qBot'u bir kez yeniden başlatın: /opt/etc/init.d/S99qbot restart"),
    "which": ("Account ({names}), Enter for {first}: ", "Hesap ({names}), {first} için Enter: "),
    "unknown": ("There is no such account.", "Böyle bir hesap yok."),
    "changed": ("The password is changed and every open session of this account is closed.", "Parola değişti, bu hesabın açık oturumları kapatıldı."),
    "none": ("There is no account yet.", "Henüz hesap yok."),
    "on": ("The WebUI is on.", "WebUI açık."),
    "off": ("The WebUI is off.", "WebUI kapalı."),
}


def say(key: str, **values: str) -> str:
    turkish = os.environ.get("QBOT_LANG", os.environ.get("LANG", "")).lower().startswith("tr") or _saved_language() == "tr"
    return TEXTS[key][1 if turkish else 0].format(**values)


def _saved_language() -> str:
    import json
    with contextlib.suppress(OSError, ValueError, AttributeError):
        return str(json.loads((BASE_DIR / "state.json").read_text(encoding="utf-8")).get("language") or "")
    return ""


def ask_password() -> str:
    while True:
        first = getpass.getpass(say("password"))
        if not valid_password(first):
            print(say("bad_password"))
        elif getpass.getpass(say("again")) != first:
            print(say("differ"))
        else:
            return first


def main(argv: list[str]) -> int:
    config = Path(os.getenv("QBOT_CONFIG_PATH", str(BASE_DIR / "config.json")))
    store = WebUiStore(config.with_name(FILE_NAME))
    if argv and argv[0] not in ("on", "off"):
        print(__doc__)
        return 2
    if argv:
        if store.empty:
            print(say("none"))
            return 1
        store.switch(argv[0] == "on")
        print(say(argv[0]))
        return 0
    if store.empty:
        name = input(say("name")).strip()
        while not valid_name(name):
            print(say("bad_name"))
            name = input(say("name")).strip()
        store.add(name, ask_password())
        print(say("made"))
        return 0
    names = [u["name"] for u in store.users()]
    picked = names[0] if len(names) == 1 else input(say("which", names=", ".join(names), first=names[0])).strip() or names[0]
    user = store.by_name(picked)
    if user is None:
        print(say("unknown"))
        return 1
    print(f"{user['name']}:")
    store.change(user["id"], password=ask_password())
    store.set_step(user["id"], None)   # whoever works on the device itself may also have lost the phone
    store.close_sessions(lambda s: s["uid"] == user["id"])
    print(say("changed"))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except (KeyboardInterrupt, EOFError):
        print()
        raise SystemExit(130) from None
