"""Find the newest qBot release on GitHub (standard library only).

Used both by the `/update` panel and by the daily background "is there a new version" task.
"""

from __future__ import annotations

import json
import re
import ssl
import urllib.error
import urllib.request

TAG_RE = re.compile(r"^v?\d+\.\d+\.\d+$")


def parse_semver(ver: str) -> tuple[int, ...]:
    """'v2.10.3' -> (2, 10, 3). Invalid input becomes (0, 0, 0)."""
    nums: list[int] = []
    for part in str(ver or "").strip().lstrip("vV").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        if digits:
            nums.append(int(digits))
        else:
            break
    return tuple(nums) if nums else (0, 0, 0)


def is_newer(latest: str | None, current: str) -> bool:
    return bool(latest) and TAG_RE.match(str(latest)) is not None and parse_semver(str(latest)) > parse_semver(current)


def fetch_latest_version(repo: str, app_version: str, timeout: int = 10) -> tuple[str | None, str]:
    """Query BOTH the release and the tag lists and return the highest valid version.

    An old "Latest Release" cannot hide a newer tag; only vX.Y.Z tags are considered.
    Returns (version or None, error text).
    """
    ctx = ssl.create_default_context()
    headers = {"User-Agent": f"qbot/{app_version}", "Accept": "application/vnd.github+json"}
    candidates: list[str] = []
    last_err = ""
    for url in (
        f"https://api.github.com/repos/{repo}/releases/latest",
        f"https://api.github.com/repos/{repo}/tags?per_page=100",
    ):
        req = urllib.request.Request(url=url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                last_err = f"HTTP {exc.code}"
            continue
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            last_err = str(exc)[:140]
            continue
        if isinstance(data, dict) and data.get("tag_name"):
            candidates.append(str(data["tag_name"]).strip())
        elif isinstance(data, list):
            candidates.extend(str(x.get("name", "")).strip() for x in data if isinstance(x, dict) and x.get("name"))
    valid = [c for c in candidates if TAG_RE.match(c)]
    if valid:
        return max(valid, key=parse_semver), ""
    return None, last_err or "No tags/releases found"
