# Changelog

All notable changes to qBot are listed here. Versions follow [Semantic Versioning](https://semver.org/).

## [2.46.0] — 2026-12-25

### Added
- **Mini App:** qBot as an app inside Telegram, in all 17 languages. Torrents, files, system, computers, terminal and every setting, served by your own device. Off until you turn it on (Settings → Security & Access → Security & Connection → Download links → Mini App); it needs an https address such as KeenDNS.
- Home page with live speeds, disks, memory and temperature, an alerts card, and cards you order and hide yourself.
- Photo gallery with thumbnails, full-screen viewer, HEIC photos, video and music, and folder sizes.
- Fingerprint or face instead of the PIN, search across pages, settings and torrents, full screen and a home screen shortcut.
- Memory and temperature of the last 24 hours.
- "Open in the app" button under notifications in private chats.

### Security
- The web server's sign-in form accepts at most 64 KB. Before, a very large request could fill the memory of the device without knowing the password. If your web server is on, please update.
- Silent connections to the web server are closed after two minutes, and an upload that breaks off leaves no half file behind.

## [2.45.0] — 2026-12-23

First release of this repository. What qBot can do is described in the [README](README.md).

### Added
- Speed test with four sources (Cloudflare, Speedtest.net, CacheFly, OVH), use ratings, records and an automatic test.
- Disks & S.M.A.R.T.: self-tests with reports, history, automatic tests, and only the actions a disk really supports.
- File Manager: copy, move, trash with restore, properties, EXIF (also HEIC), and time-limited download links for files and folders.
- Download links over the internet (KeenDNS) or the home network; the web server is set up from Telegram and starts at once.

### Changed
- Shorter main menu: My Computer · System / Terminal · Torrents / File Manager / Refresh · Settings.
- qBot works with qBittorrent only; settings left over from the former Transmission support are removed from `config.json`.

### Removed
- Active Tasks screen and compact mode. The features it listed keep their own panels in Settings and System.

### Fixed
- One unreadable disk no longer takes the whole storage screen down.
- Back buttons return to the screen you came from.
