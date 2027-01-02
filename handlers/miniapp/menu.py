"""The Mini App button next to the message box."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from core import notify_buttons
from handlers.miniapp.base import LOG

if TYPE_CHECKING:
    from handlers.router import BotRouter


def sync_menu_button(router: BotRouter, enabled: bool, public_url: str) -> bool:
    """Put the Mini App on the menu button of everyone who may use the bot, or give the command list back."""
    url = public_url.rstrip("/") + "/app"
    on = enabled and url.startswith("https://")
    if enabled and not on:
        LOG.warning("web.mini_app needs an https:// address in web.public_url; the Mini App button was not set.")
    notify_buttons.set_app_url(url if on else "")
    state = router._state
    if not on and not (state is not None and state.get("mini_app_menu")):
        return False
    button: dict[str, Any] = {"type": "web_app", "text": "qBot", "web_app": {"url": url}} if on else {"type": "commands"}
    done = False
    for uid in [*router._auth.list_admins(), *router._auth.list_operators(), *router._auth.list_users()]:
        try:
            router._tg.set_chat_menu_button(uid, button)
            done = True
        except Exception as exc:   # one person who blocked the bot must not stop the rest
            LOG.warning("Could not set the menu button for %s: %s", uid, exc)
    if done and state is not None:
        state.set("mini_app_menu", on, durable=True)
    return done and on
