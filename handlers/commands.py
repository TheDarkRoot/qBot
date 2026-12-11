"""Command registry: the SINGLE source for all of the bot's text commands.

The same list is used in three places, so they can never drift apart:
  * handling the commands (`BotRouter._dispatch_command`),
  * Telegram's "/" command menu (per language, for admins and for users),
  * the `/help` text (only the commands the person can use, grouped).
The command list in the README is checked against this registry by the tests as well.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from telegram.client import escape_html

_LOG = logging.getLogger("qbot.commands")


@dataclass(frozen=True)
class Command:
    name: str
    group: str
    admin: bool = True
    aliases: tuple[str, ...] = field(default_factory=tuple)
    usage_key: str = ""
    in_menu: bool = True

    @property
    def desc_key(self) -> str:
        return f"cmd_{self.name}"

    @property
    def handler(self) -> str:
        return f"_cmd_{self.name}"


GROUPS: tuple[str, ...] = ("general", "torrents", "system", "automation", "settings")

COMMANDS: tuple[Command, ...] = (
    # Genel
    Command("menu", "general", admin=False),
    Command("status", "general", admin=False),
    Command("help", "general", admin=False),
    Command("start", "general", admin=False),
    Command("lang", "general", admin=False, aliases=("language",)),
    # Torrentler
    Command("list", "torrents", admin=False, aliases=("all",)),
    Command("downloading", "torrents", admin=False, aliases=("dl",)),
    Command("seeding", "torrents", admin=False, aliases=("up",)),
    Command("completed", "torrents", admin=False, aliases=("done",)),
    Command("paused", "torrents", admin=False, aliases=("stopped",)),
    Command("errored", "torrents", admin=False, aliases=("errors",)),
    Command("find", "torrents", admin=False, usage_key="usage_word"),
    Command("add", "torrents", admin=False, usage_key="usage_link"),
    Command("search", "torrents", usage_key="usage_word_opt"),
    Command("categories", "torrents", aliases=("cats",)),
    Command("speed", "torrents"),
    Command("turtle", "torrents"),
    Command("schedule", "torrents"),
    Command("pauseall", "torrents"),
    Command("resumeall", "torrents"),
    Command("rss", "torrents"),
    # Sistem
    Command("sysinfo", "system"),
    Command("traffic", "system", aliases=("trafik",)),
    Command("outages", "system", aliases=("outage", "kesinti", "kesintiler")),
    Command("services", "system", aliases=("servisler",)),
    Command("opkg", "system"),
    Command("logs", "system"),
    Command("cleanup", "system"),
    Command("update", "system"),
    # Otomasyon
    Command("rules", "automation"),
    Command("autotasks", "automation"),
    Command("oom", "automation"),
    Command("digest", "automation", aliases=("ozet",)),
    Command("quiet", "automation"),
    # Settings
    Command("settings", "settings", aliases=("ayarlar",)),
    Command("backup", "settings", aliases=("import",)),
    Command("export", "settings"),
    Command("profiles", "settings", aliases=("servers",)),
    Command("pins", "settings"),
    Command("audit", "settings", aliases=("denetim",)),
)

_BY_NAME: dict[str, Command] = {}
for _c in COMMANDS:
    for _n in (_c.name, *_c.aliases):
        if _n in _BY_NAME:
            raise ValueError(f"duplicate command name: /{_n}")
        _BY_NAME[_n] = _c


# short names shown in /help (the others keep working silently for older versions)
_HELP_ALIASES = frozenset({"all", "dl", "up", "done", "errors", "cats"})


def resolve(text_cmd: str) -> Command | None:
    """'/List@qbot_bot' -> Command('list'); an unknown command -> None."""
    name = str(text_cmd or "").strip().lstrip("/").split("@")[0].lower()
    return _BY_NAME.get(name)


def visible_commands(is_admin: bool) -> list[Command]:
    return [c for c in COMMANDS if is_admin or not c.admin]


def build_help(tr: Any, is_admin: bool, version: str) -> str:
    """Lists the commands the person can use, grouped and translated."""
    lines = [tr.t("help_title", version=escape_html(version))]
    cmds = visible_commands(is_admin)
    for group in GROUPS:
        items = [c for c in cmds if c.group == group]
        if not items:
            continue
        lines.append("")
        lines.append(tr.t(f"help_grp_{group}"))
        for c in items:
            usage = f" &lt;{escape_html(tr.t(c.usage_key))}&gt;" if c.usage_key else ""
            short = [a for a in c.aliases if a in _HELP_ALIASES]
            alias = (" · " + " · ".join(f"/{a}" for a in short)) if short else ""
            lines.append(f"/{c.name}{usage}{alias} — {escape_html(tr.t(c.desc_key))}")
    lines.append("")
    lines.append(tr.t("help_tip"))
    return "\n".join(lines)


def menu_payload(tr: Any, is_admin: bool) -> list[dict[str, str]]:
    """[{command, description}] for setMyCommands (Telegram: description 1-256 characters)."""
    out: list[dict[str, str]] = []
    for c in visible_commands(is_admin):
        if not c.in_menu:
            continue
        desc = str(tr.t(c.desc_key)).strip()[:256] or c.name
        out.append({"command": c.name, "description": desc})
    return out


def plan_menu_registration(
    tr: Any, languages: Iterable[str], admin_ids: Iterable[int], user_languages: dict[int, str]
) -> list[tuple[dict[str, Any], list[dict[str, str]]]]:
    """(scope, commands) list for Telegram's command menu.

    * Default scope: the non-admin commands; a separate entry per language via language_code.
    * Every admin's private chat: all commands, in that admin's own language.
    * Every user who chose a language: the user commands, in their own language.
    """
    plan: list[tuple[dict[str, Any], list[dict[str, str]]]] = []
    with tr.using(tr.default_language):
        plan.append(({}, menu_payload(tr, False)))
    for code in languages:
        with tr.using(code):
            plan.append(({"language_code": code}, menu_payload(tr, False)))
    admins = {int(a) for a in admin_ids}
    for uid in sorted(admins):
        with tr.using(tr.user_language(uid)):
            plan.append(({"scope": {"type": "chat", "chat_id": uid}}, menu_payload(tr, True)))
    for uid, code in sorted(user_languages.items()):
        if int(uid) in admins:
            continue
        with tr.using(code):
            plan.append(({"scope": {"type": "chat", "chat_id": int(uid)}}, menu_payload(tr, False)))
    return plan


def apply_menu_plan(tg: Any, plan: list[tuple[dict[str, Any], list[dict[str, str]]]]) -> int:
    """Write the plan to Telegram; return the number of successful calls (an error does not stop the rest)."""
    ok = 0
    for opts, commands in plan:
        try:
            tg.set_my_commands(commands, scope=opts.get("scope"), language_code=opts.get("language_code"))
            ok += 1
        except Exception as exc:  # an error in one scope must not block the rest of the menu
            _LOG.warning("setMyCommands failed for %s: %s", opts or "default", exc)
    return ok


def plan_signature(plan: list[tuple[dict[str, Any], list[dict[str, str]]]]) -> str:
    raw = json.dumps(plan, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()
