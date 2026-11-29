<p align="center"><a href="https://turkhackteam.org"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Banner.png" width="250"></a></p>
<h2 align="center"><b>qBot v2.4.1</b></h2>
<h4 align="center">Zero-dependency Telegram Bot for qBittorrent WebUI API v2 — engineered for routers, NAS &amp; Linux servers.</h4>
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

- Lightweight, zero-dependency Telegram control bot for managing **qBittorrent** remotely via WebUI API v2, optimized for 24/7 operation on memory-constrained devices such as **Keenetic (Entware)**, **OpenWrt**, **Raspberry Pi**, and standard **Linux / Windows** hosts.
- Built using **Python 3 standard library only** (no `pip` packages required) with an ultra-low RAM footprint, thread-safe background workers, atomic state persistence, interactive `setup.py` wizard, and full 9-language localization.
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
[02] > Interactive setup.py wizard: auto-detects Admin ID, qBittorrent port/username/save path & Watchdog service command.
[03] > In-bot /settings & Security panel: update WebUI password, username, URL, Watchdog cmd, save path & seed target with auto-deleted messages and live login verification.
[04] > Role-based access control (Admin & Read-Only User IDs), unauthorized throttling & token/password log redaction.
[05] > Pre-add wizard for magnet links, .torrent files & URLs: pick category, sequential mode (+1st/last piece) & start paused.
[06] > Pre-add free disk space check & duplicate torrent detection before starting any download.
[07] > Selective pre-add file & folder picker with one-tap "Video Only", "Skip Sample/NFO" filters & paginated folder browser.
[08] > Magnet metadata fetcher: auto-pauses new magnet links on arrival so you can choose files before downloading.
[09] > Interactive torrent management: state-colored progress bars, instant Pause/Resume, Force Start <-> Normal Mode, Recheck & double-confirm Delete.
[10] > 3-level active file priority cycling (Skip / Normal / High) & passkey-masked tracker inspection with Reannounce.
[11] > Full torrent timeline: Added date, Completed date, Leech duration, Seed duration (with target progress), Uploaded size & Last activity.
[12] > Live Tracking mode: auto-refreshes a torrent detail card every 8 seconds for 60 seconds without manual tapping.
[13] > Automated alerts: download completion notifications & persistent 150-hour Seed Target (Hit & Run) alerts with quick Pause / Details / Delete buttons.
[14] > Global & per-torrent speed limits, Turtle (Alt Speed) mode toggle & scheduled Day/Night speed profiles (/schedule).
[15] > Fast search (/find), dynamic list sorting (Date, Speed, Size, Progress, Ratio, Seed Time) & status/category batch actions.
[16] > Interactive /sysinfo monitor: OS/uptime/load, SoC temps, RAM/Swap/zRAM, qBot & qBittorrent RSS, storage bars & S.M.A.R.T. disk health/temperature.
[17] > Standby-safe background health watcher: notifies on high disk temperature, low free space & S.M.A.R.T. sector/health warnings.
[18] > qBittorrent Watchdog: alerts after consecutive WebUI failures, notifies on recovery & supports one-tap service restart.
[19] > Built-in maintenance tools: in-memory JSON backup to Telegram (/export), live qBot & qBittorrent log viewer (/logs) & safe orphan/.!qB cleaner (/cleanup).
[20] > 24/7 resilience: power/DSL outage boot retry loop, atomic state.json persistence, single-hash API caching, /rss feed manager & one-click GitHub /update.
```

# Commands

```
/menu         — Main interactive control panel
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
/sysinfo      — System, RAM/Swap, storage & S.M.A.R.T. disk monitor
/export       — Export active torrent list backup (JSON) to Telegram
/logs         — Live qBot & qBittorrent log viewer
/cleanup      — Scan & safely remove orphan files and .!qB leftovers
/rss          — List, add, or remove RSS feeds
/settings     — In-bot Security & General settings (password, URL, path, seed target)
/lang         — Switch bot language live (9 languages)
/update       — Check GitHub version & one-click update (Entware)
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