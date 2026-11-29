<p align="center"><a href="https://turkhackteam.org"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Banner.png" width="250"></a></p>
<h2 align="center"><b>qBot v2.6.0</b></h2>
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
- Built using **Python 3 standard library only** (no `pip` packages required) with an ultra-low RAM footprint, thread-safe background workers, atomic persistence, interactive `setup.py` wizard, categorized zero-SSH `/settings` administration, and full 9-language localization (**509 synchronized keys per language**).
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
[02] > Multi-Engine Parallel Torrent Search (/search): searches qBittorrent plugins + APIBay + Torrents-CSV + YTS + Nyaa + Knaben in parallel, deduplicates by info_hash, sorts by seeders & opens the pre-add wizard in 1 tap.
[03] > Clean Chat UX & Customizable /menu: pin up to 4 favorite shortcuts to the main menu, with persistent auto-cleanup that deletes previous command panels (even across restarts & updates).
[04] > Categorized full-coverage /settings (zero config.json editing) with opt-in defaults (all new automations default to OFF):
       • Security & Access — auto-deleted password/user/URL updates, Watchdog cmd, Read-Only User IDs & Multi-Server Profiles (/profiles).
       • Downloads & Automation — /search, /categories CRUD, speed limits, Day/Night scheduler, RSS feeds/rules, Smart Seed/Stalled rules (/rules) & default Seed Auto-Pause.
       • System & Entware — /services manager, /opkg updater, RAM/Swap OOM Guardian, health thresholds & Scheduled Auto Tasks (/autotasks: opkg, monthly S.M.A.R.T., WAN IP).
       • Maintenance & Reports — /backup & /import (torrent export + full config/state backup), live logs, orphan disk cleanup, Digest reports, Quiet Hours (/quiet), /update & /lang.
[05] > Deep Torrent Management: per-torrent Seed Target Auto-Pause, Move Location (setLocation), Rename, Category/Tag editor, Queue priority (Top/Up/Down/Bottom), 1-tap Public Tracker injection & live Peer list with 1-tap IP Ban.
[06] > Full Backup & 1-Tap Restore (/backup, /import): upload any exported .json torrent list or Full Bot Backup (config.json + state.json) directly to Telegram to restore automatically.
[07] > Live Network & System Diagnostics (/sysinfo): zero-subprocess /proc/net/dev RX/TX traffic, WAN IP, RAM/Swap/zRAM, storage bars, S.M.A.R.T. health/temps, 1-tap Disk Standby & detailed S.M.A.R.T. Short Self-Test.
[08] > Quiet Hours (/quiet): silently delivers routine notifications during configured night hours while keeping critical OOM and Watchdog alerts audible.
[09] > Smart Seed & Stalled Rules (/rules): configurable Ratio threshold and stalled (0 B/s) day threshold with Notify-Only or Auto-Pause actions.
[10] > Entware Service Manager (/services) & Package Updater (/opkg): Start/Stop/Restart /opt/etc/init.d/S* services and run 1-tap opkg upgrade with old -> new version reports.
[11] > 1-Click GitHub /update with automatic post-restart version & duration report.
```

# Commands

```
/menu         — Customizable main control panel (auto-cleans previous panels)
/status       — Global speeds, network/DHT status & torrent summary
/list         — Paginated torrent list with filters, sorting & batch actions
/search <q>   — Multi-engine parallel torrent search (6 engines)
/find <word>  — Search local torrents by name, category, or tag
/downloading  — Active downloads (/dl)
/seeding      — Active seeding torrents (/up)
/completed    — Completed torrents (/done)
/paused       — Paused/stopped torrents (/stopped)
/errored      — Torrents with errors (/errors)
/add <link>   — Add magnet link or .torrent URL
/categories   — Create, edit save path, or delete qBittorrent categories
/speed        — Global speed limits & Turtle mode (e.g. /speed dl 2.5)
/turtle       — Toggle alternative speed limits (Turtle mode)
/schedule     — Day/night scheduled speed profiles
/rules        — Smart Seed Ratio & stalled (0 B/s) torrent rules
/pauseall     — Pause all torrents
/resumeall    — Resume all torrents
/sysinfo      — System, live RX/TX network, RAM/Swap, S.M.A.R.T. Short Test & Disk Standby
/services     — Entware /opt/etc/init.d/S* service manager
/opkg         — Check & upgrade Entware packages with old -> new report
/oom          — RAM & Swap OOM Guardian (MB / % thresholds & auto-restart)
/autotasks    — Scheduled opkg check, monthly S.M.A.R.T. test & WAN IP monitor
/digest       — Daily/Weekly scheduled summary report manager
/quiet        — Quiet Hours (silent routine notifications)
/rss          — Interactive RSS feeds & auto-downloading rules manager
/backup       — Export torrents or Full Bot Backup (upload .json to /import)
/export       — Quick JSON export of active torrents
/logs         — Live qBot & qBittorrent log viewer
/cleanup      — Scan & safely remove orphan files and .!qB leftovers
/profiles     — Multi-server qBittorrent profile switcher
/pins         — Pin up to 4 custom shortcuts to /menu
/settings     — Categorized in-bot configuration & security hub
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