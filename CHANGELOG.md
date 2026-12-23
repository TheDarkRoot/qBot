# Changelog

All notable changes to qBot are listed here. Versions follow [Semantic Versioning](https://semver.org/).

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
