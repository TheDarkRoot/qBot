# Changelog

All notable changes to qBot. Versions follow [semantic versioning](https://semver.org/); every release tag is signed (see [SECURITY.md](SECURITY.md)).

## [2.28.0] — 2026-12

### Added
- **Operator role:** between admin and read-only user, operators get full torrent control (add, pause / resume, delete, priorities, limits, management, batch and global actions, search, speed). They have no access to settings, system pages, terminal, computers or updates. Managed in Settings → Users; each role gets its own Telegram `/` menu.
- **Several computers** (up to six) in My Computer, plus **scheduled wake / shutdown / sleep** (every day, weekdays or weekends) and the `/pc` and `/wake [name]` commands.
- **Category rules:** move a torrent to a folder when it completes. When it reaches the seeding target, the bot offers to delete it with Delete / Keep buttons; nothing is deleted without confirmation.
- **Heartbeat:** pings healthchecks.io / Uptime Kuma while the bot and qBittorrent are healthy, so an outside service alerts you when the router or the bot goes down.
- **Weekly encrypted backup:** sent to the admins' chats. Only a key derived from the password is kept on the router.
- **Disk-full forecast** in Disk Guard, with an optional early warning (12 h – 7 days ahead).

### Changed
- **Encrypted backups use format v2:**
  - key derivation with **scrypt** (N=2¹⁷, r=8, p=1, 128 MiB), stepping down along the OWASP parameter sets to fit the free RAM, or PBKDF2-HMAC-SHA512 with 600,000 iterations;
  - a random 32-byte salt and nonce, HMAC-SHA512 and encrypt-then-MAC over every header field.

  The parameters are bounded on decryption. v1 backups still open.
- **Responsiveness:**
  - chats are handled in parallel (in order within each chat), so the Telegram poll loop never waits for a handler;
  - qBittorrent requests no longer wait for each other: a slow call does not hold up the rest of the bot;
  - buttons that wait for qBittorrent answer immediately;
  - the notifier reads qBittorrent's incremental `/sync/maindata` instead of the full torrent list.
- README restructured into feature tables, with a **Troubleshooting** section; added `SECURITY.md`, this changelog, issue and pull request templates.
- CI actions are pinned by commit SHA and updated by Dependabot. The README banner links to the GitHub profile.

### Fixed
- After a router boot, the OOM Guardian stayed silent for up to 30 minutes (its cooldown was counted from boot time), and the first WAN IP check waited one interval.

### Tests
- 280 tests (was 199); the coverage gate is raised from 68 % to 78 %.
- The whole-bot crawl now also runs with every background service and optional feature on, and as an operator: an operator must be able to control torrents and must not be able to change any setting.
- New tests cover:
  - the qBittorrent and Telegram clients (every endpoint, re-login, retries, rate limits, token redaction);
  - the six search engines;
  - the health watcher, the scheduled automations and the update panel.

## [2.27.0] — 2026-12

### Fixed
- The **seeding target notification and auto-pause** never fired: the check only looked at unfinished torrents. Torrents already past the target when the fix first runs are recorded silently, to avoid a burst of messages.
- Speed schedule: a new night start / end showed an error. New limits only applied after a restart.
- Health monitor thresholds only applied after a restart; the allowed ranges now match the monitor.
- Add wizard ignored invalid file indexes; system info pages are shortened without breaking HTML; the terminal no longer leaks a file descriptor per command.

### Changed
- One module per feature panel, a callback routing table and a central settings store. All settings now go through one path: validated, applied live and persisted atomically.
- `main()` split into steps; message tracking through a Telegram client hook.
- Modern typing, sorted imports and a complexity ceiling in CI; comments, scripts and CI messages in English.

## [2.26.0] — 2026-12

### Added
- **Personal language** for every user: messages, notifications, numbers, units and the Telegram `/` menu all follow it.
- Command registry: `/help`, the command menu and command handling come from one list.

### Changed
- Telegram limits are handled centrally (safe truncation, 429 back-off, retries).
- Corrupt `.torrent` files are rejected clearly.
- The installer and the setup wizard work in English or Turkish.

## [2.25.0]

- Daily "new qBot version" alert (Auto Tasks).
- Whole-bot button crawler and router-simulation tests; coverage gate raised to 60 %.

## [2.24.0]

- Repository recreated; documentation and release notes refreshed.

## [2.23.0]

- **Signed releases:** `/update` verifies Ed25519 / SSH-signed tags (pure Python, RFC 8032) against the keys trusted by the installed version.

## Earlier releases

- **2.19:** autonomous one-command installer and setup wizard.
- **2.18:** PIN-protected Telegram terminal.
- **2.17:** My Computer (Wake-on-LAN, shutdown / sleep / restart over SSH).
- **2.16:** live dashboard and hub pages.
- **2.15:** router split into topic modules.
- **2.14:** notification buttons, auto recovery, magnet / `.torrent` export.
- **2.13:** WAN outage monitor.
- **2.12:** WAN traffic meter.
- **2.10:** Disk Guard.
- **2.8:** security layer (PIN, audit log, command policy).
