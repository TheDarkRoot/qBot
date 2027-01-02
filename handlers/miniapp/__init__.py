"""The Telegram Mini App, one module per section of the bot's main menu.

Every request is answered with the role, language, PIN window and audit log the bot itself uses, so the
page can never do more than the same person could do in the chat.
"""

from handlers.miniapp.app import PAGE_DIR, MiniApp, load_page
from handlers.miniapp.menu import sync_menu_button

__all__ = ["PAGE_DIR", "MiniApp", "load_page", "sync_menu_button"]
