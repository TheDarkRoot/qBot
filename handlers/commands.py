"""Komut kaydi: botun tum metin komutlari icin TEK kaynak.

Ayni liste uc yerde kullanilir; boylece birbirinden kopamazlar:
  * komutlarin islenmesi (`BotRouter._dispatch_command`),
  * Telegram'daki "/" komut menusu (her dil icin, yonetici ve kullaniciya gore),
  * `/help` metni (yalnizca kisinin kullanabildigi komutlar, gruplanmis).
README'deki komut listesi de testlerle bu kayda karsi denetlenir.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from telegram.client import escape_html

_LOG = logging.getLogger("qbot.commands")


@dataclass(frozen=True)
class Command:
    name: str
    group: str
    admin: bool = True
    aliases: Tuple[str, ...] = field(default_factory=tuple)
    usage_key: str = ""
    in_menu: bool = True

    @property
    def desc_key(self) -> str:
        return f"cmd_{self.name}"

    @property
    def handler(self) -> str:
        return f"_cmd_{self.name}"


GROUPS: Tuple[str, ...] = ("general", "torrents", "system", "automation", "settings")

COMMANDS: Tuple[Command, ...] = (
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
    # Ayarlar
    Command("settings", "settings", aliases=("ayarlar",)),
    Command("backup", "settings", aliases=("import",)),
    Command("export", "settings"),
    Command("profiles", "settings", aliases=("servers",)),
    Command("pins", "settings"),
    Command("audit", "settings", aliases=("denetim",)),
)

_BY_NAME: Dict[str, Command] = {}
for _c in COMMANDS:
    for _n in (_c.name, *_c.aliases):
        if _n in _BY_NAME:
            raise ValueError(f"duplicate command name: /{_n}")
        _BY_NAME[_n] = _c


# /help'te gosterilen kisa adlar (digerleri eski surumlerle uyum icin sessizce calisir)
_HELP_ALIASES = frozenset({"all", "dl", "up", "done", "errors", "cats"})


def resolve(text_cmd: str) -> Optional[Command]:
    """'/List@qbot_bot' -> Command('list'); bilinmeyen komut -> None."""
    name = str(text_cmd or "").strip().lstrip("/").split("@")[0].lower()
    return _BY_NAME.get(name)


def visible_commands(is_admin: bool) -> List[Command]:
    return [c for c in COMMANDS if is_admin or not c.admin]


def build_help(tr: Any, is_admin: bool, version: str) -> str:
    """Kisinin kullanabildigi komutlari gruplanmis, cevrilmis olarak listeler."""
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


def menu_payload(tr: Any, is_admin: bool) -> List[Dict[str, str]]:
    """setMyCommands icin [{command, description}] (Telegram: aciklama 1-256 karakter)."""
    out: List[Dict[str, str]] = []
    for c in visible_commands(is_admin):
        if not c.in_menu:
            continue
        desc = str(tr.t(c.desc_key)).strip()[:256] or c.name
        out.append({"command": c.name, "description": desc})
    return out


def plan_menu_registration(
    tr: Any, languages: Iterable[str], admin_ids: Iterable[int], user_languages: Dict[int, str]
) -> List[Tuple[Dict[str, Any], List[Dict[str, str]]]]:
    """Telegram komut menusu icin (kapsam, komutlar) listesi.

    * Varsayilan kapsam: yonetici olmayanlarin komutlari; dil koduyla her dil icin ayri.
    * Her yoneticinin ozel sohbeti: tum komutlar, yoneticinin kendi dilinde.
    * Dilini secmis her kullanici: kendi dilinde, kullanici komutlari.
    """
    plan: List[Tuple[Dict[str, Any], List[Dict[str, str]]]] = []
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


def apply_menu_plan(tg: Any, plan: List[Tuple[Dict[str, Any], List[Dict[str, str]]]]) -> int:
    """Plani Telegram'a yaz; basarili cagri sayisini dondur (hata, digerlerini durdurmaz)."""
    ok = 0
    for opts, commands in plan:
        try:
            tg.set_my_commands(commands, scope=opts.get("scope"), language_code=opts.get("language_code"))
            ok += 1
        except Exception as exc:  # tek bir kapsamdaki hata menunun geri kalanini engellemesin
            _LOG.warning("setMyCommands failed for %s: %s", opts or "default", exc)
    return ok


def plan_signature(plan: List[Tuple[Dict[str, Any], List[Dict[str, str]]]]) -> str:
    raw = json.dumps(plan, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()
