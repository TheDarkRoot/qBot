"""The newest version of the Android app (android/) among qBot's releases on GitHub.

Looked for once a day together with qBot's own update check. Every release that has the app attached is a candidate;
the phone itself makes sure that a new version is signed with the same key as the one it has."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from core.net import tls
from core.release_check import version_key

STATE_KEY = "app_release"
_FILE = re.compile(r"qBot-(\d{1,3}\.\d{1,3}\.\d{1,3})\.apk")


def newest(releases: Any, repo: str, beta: bool = False) -> dict[str, str]:
    """{"v", "url"} of the newest app in GitHub's list of releases; empty when there is none."""
    best = {"v": "", "url": ""}
    for rel in releases if isinstance(releases, list) else []:
        if not isinstance(rel, dict) or rel.get("draft") or rel.get("prerelease") and not beta:
            continue
        for asset in rel.get("assets") or []:
            found = _FILE.fullmatch(str(asset.get("name") or "")) if isinstance(asset, dict) else None
            url = str(asset.get("browser_download_url") or "") if found else ""
            if found and re.fullmatch(rf"https://github\.com/{re.escape(repo)}/releases/download/[\w.%+-]+/{re.escape(found[0])}", url, re.IGNORECASE) \
                    and (not best["v"] or version_key(found[1]) > version_key(best["v"])):
                best = {"v": found[1], "url": url}
    return best


class AppRelease:
    def __init__(self) -> None:
        self.on_new: Callable[[], None] | None = None   # the WebUI tells the phones

    def look(self, repo: str, app_version: str, state: Any, beta: bool = False) -> None:
        """Ask GitHub and keep the answer; without one the last answer stays."""
        req = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases?per_page=10",
                                     headers={"User-Agent": f"qbot/{app_version}", "Accept": "application/vnd.github+json"})
        try:
            with urllib.request.urlopen(req, timeout=10, context=tls()) as resp:
                found = newest(json.loads(resp.read(3_000_000)), repo, beta)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            return
        if state is not None and state.get(STATE_KEY) != found:
            state.set(STATE_KEY, found)
        if found["v"] and self.on_new is not None:
            self.on_new()


RELEASE = AppRelease()
