<p align="center"><a href="https://turkhackteam.org"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Banner.png" width="250"></a></p>
<h2 align="center"><b>qBot v2.5.0</b></h2>
<h4 align="center">Zero-dependency Telegram Bot for qBittorrent WebUI API v2 &amp; Entware — engineered for routers, NAS &amp; Linux servers.</h4>
<p align="center">
  <a href="https://t.me/TheDarkRoot"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Telegram.png" width="30"></a>&nbsp;&nbsp;&nbsp;
  <a href="https://instagram.com/TheDarkRoot"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Instagram.png" width="30"></a>&nbsp;&nbsp;&nbsp;
  <a href="https://twitter.com/TDarkRoot"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Twitter.png" width="30"></a>&nbsp;&nbsp;&nbsp;
  <a href="https://github.com/TheDarkRoot"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Github.png" width="30"></a>
</p>
<hr>
<p align="center"><a href="#description">Description</a> &bull; <a href="#features">Features</a> &bull; <a href="#commands">Commands</a> &bull; <a href="#installation">Installation</a> &bull; <a href="#screenshot">Screenshot</a></p>
<hr>

# Description

- Lightweight, zero-dependency Telegram control bot for managing **qBittorrent** and **Entware** remotely via WebUI API v2, optimized for 24/7 operation on memory-constrained devices such as **Keenetic (Entware)**, **OpenWrt**, **Raspberry Pi**, and standard **Linux / Windows** hosts.
- Built using **Python 3 standard library only** (no `pip` packages required) with an ultra-low RAM footprint, thread-safe background workers, atomic persistence, interactive `setup.py` wizard, categorized zero-SSH `/settings` administration, and full 9-language localization (**410 synchronized keys per language**).
- Developer of this software: **[@TheDarkRoot](https://github.com/TheDarkRoot)**
- Official social media accounts: [@Telegram](https://t.me/TheDarkRoot) &bull; [@Instagram](https://instagram.com/TheDarkRoot) &bull; [@Twitter](https://twitter.com/TDarkRoot) &bull; [@Github](https://github.com/TheDarkRoot)

> ***Warning: This project is created for personal automation and remote server administration purposes only. The author of this project is not responsible for any misuse or data loss caused by improper configuration.***

# Features

- [x] Supports **Entware (Keenetic / MIPS / ARM)**, **OpenWrt**, **Linux (systemd)**, and **Windows**.
- [x] Full compatibility with **qBittorrent v4.x** and **v5.x** (automatic WebAPI v2 version detection).
- [x] **9 built-in languages** in native script (endonyms) with first-boot selector &amp; live `/lang` switcher:
  `🇹🇷 Türkçe` &bull; `🇬🇧 English` &bull; `🇩🇪 Deutsch` &bull; `🇫🇷 Français` &bull; `🇮🇹 Italiano` &bull; `🇪🇸 Español` &bull; `🇵🇹 Português` &bull; `🇮🇩 Bahasa Indonesia` &bull; `🇷🇺 Русский`
- [x] Current capabilities:
```
[01] > Zero third-party dependencies — runs purely on Python 3 standard library with minimal RAM usage.
[02] > Interactive setup.py wizard: auto-detects Admin ID, qBittorrent port/username/save path & Watchdog command.
[03] > Clean Chat UX: streamlined 6-button /menu & persistent auto-cleanup that deletes previous command panels (even across restarts & updates) while preserving alerts and reports.
[04] > Categorized full-coverage /settings (zero config.json editing):
       • Security & Access — auto-deleted password/user/URL updates with live login verification, Watchdog cmd & Read-Only User IDs.
       • Downloads & Automation — speed limits, Day/Night scheduler hours & limits, RSS feeds/rules, default save path & Seed Auto-Pause.
       • System & Entware — /services manager, /opkg updater, RAM/Swap OOM Guardian & disk/temp health thresholds.
       • Maintenance & Reports — JSON backup, live logs, orphan disk cleanup, scheduled Digest reports, /update & /lang.
[05] > Pre-add wizard for magnet links, .torrent files & URLs: category, sequential mode, free-space & duplicate checks, selective file/folder picker & Video-Only / Skip-Junk filters.
[06] > Deep Torrent Management: per-torrent Seed Target Auto-Pause toggle, Move Location (setLocation), post-add Category & Tag editor, Queue priority (Top/Up/Down/Bottom) & 1-tap Public Tracker injection.
[07] > Interactive torrent controls: state-colored progress bars, Pause/Resume, Force Start <-> Normal, Recheck, Live Tracking (8s auto-refresh), 3-level file priority & double-confirm Delete.
[08] > Automated completion & persistent 150-hour Seed Target (Hit & Run) alerts with optional per-torrent/global Auto-Pause & quick inline actions.
[09] > Interactive RSS Manager (/rss): manage RSS feeds and create/toggle/delete qBittorrent RSS auto-downloading rules directly from Telegram.
[10] > Entware Service Manager (/services): inspect live status and Start/Stop/Restart any /opt/etc/init.d/S* service remotely.
[11] > Entware Package Updater (/opkg): check opkg list-upgradable, run 1-tap opkg upgrade & receive a full old -> new version report.
[12] > RAM & Swap OOM Guardian (/oom): configurable MB and % thresholds for qBittorrent RSS, System RAM & Swap with optional auto-restart protection.
[13] > Interactive /sysinfo & S.M.A.R.T. Disk Tools: live RAM/Swap/zRAM, storage bars, S.M.A.R.T. health/temps, 1-tap Disk Standby & detailed S.M.A.R.T. Short Self-Test (start/end time, duration, health & sectors).
[14] > Scheduled Digest Reports (/digest): daily or weekly summary reports with custom day/time picker and instant "Send Now" option.
[15] > Built-in maintenance & resilience: fast search (/find), dynamic sorting, batch actions, JSON backup (/export), live logs (/logs), orphan/.!qB cleaner (/cleanup), Watchdog & 1-click GitHub /update with automatic post-restart version report.
```

# Commands

```
/menu         — Streamlined main control panel (auto-cleans previous panels)
/status       — Global speeds, network/DHT status & torrent summary
/list         — Paginated torrent list with filters, sorting & batch actions
/find <word>  — Search torrents by name, category, or tag
/downloading  — Active downloads (/dl)
/seeding      — Active seeding torrents (/up)
/completed    — Completed torrents (/done)
/paused       — Paused/stopped torrents (/stopped)
/errored      — Torrents with errors (/errors)
/add <link>   — Add magnet link or .torrent URL
/speed        — Global speed limits & Turtle mode (e.g. /speed dl 2.5)
/turtle       — Toggle alternative speed limits (Turtle mode)
/schedule     — Day/night scheduled speed profiles
/pauseall     — Pause all torrents
/resumeall    — Resume all torrents
/sysinfo      — System, RAM/Swap, storage, S.M.A.R.T. Short Test & Disk Standby
/services     — Entware /opt/etc/init.d/S* service manager
/opkg         — Check & upgrade Entware packages with old -> new report
/oom          — RAM & Swap OOM Guardian (MB / % thresholds & auto-restart)
/digest       — Daily/Weekly scheduled summary report manager
/rss          — Interactive RSS feeds & auto-downloading rules manager
/export       — Export active torrent list backup (JSON) to Telegram
/logs         — Live qBot & qBittorrent log viewer
/cleanup      — Scan & safely remove orphan files and .!qB leftovers
/settings     — Categorized in-bot configuration & security hub (zero config.json editing)
/lang         — Switch bot language live (9 languages)
/update       — Check GitHub version & 1-click update with post-restart report
/help         — Show command reference
```

# Installation

> ***Entware (Keenetic) — Fresh install (auto-installs `curl` &amp; SSL certificates if missing, then launches `setup.py` wizard):***
```sh
(command -v curl >/dev/null 2>&1 && [ -f /opt/etc/ssl/certs/ca-certificates.crt ] || (opkg update && opkg install curl ca-bundle)) && SSL_CERT_FILE=/opt/etc/ssl/certs/ca-certificates.crt curl -fsSL [https://raw.githubusercontent.com/TheDarkRoot/qBot/main/install.sh](https://raw.githubusercontent.com/TheDarkRoot/qBot/main/install.sh) | sh
```

> ***Entware / OpenWrt / Linux — Standard installer (if `curl` and SSL certificates are already installed):***
```sh
export SSL_CERT_FILE=/opt/etc/ssl/certs/ca-certificates.crt
curl -fsSL [https://raw.githubusercontent.com/TheDarkRoot/qBot/main/install.sh](https://raw.githubusercontent.com/TheDarkRoot/qBot/main/install.sh) | sh
```

> ***Manual installation via Git (Linux / Windows / Termux):***
```sh
git clone [https://github.com/TheDarkRoot/qBot.git](https://github.com/TheDarkRoot/qBot.git)
```
```sh
cd qBot && python3 setup.py
```
```sh
python3 main.py
```

> ***Entware service control (Keenetic routers):***
```sh
/opt/etc/init.d/S99qbot start
```
```sh
/opt/etc/init.d/S99qbot status
```

# Screenshot

[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2001.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2001.png)
[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2002.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2002.png)
[<img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2003.png" width=175>](https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%2003.png)