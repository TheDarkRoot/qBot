"""Find the newest qBot release on GitHub (standard library only).

Used both by the `/update` panel and by the daily background "is there a new version" task.
"""

from __future__ import annotations

import json
import re
import ssl
import urllib.error
import urllib.request

TAG_RE = re.compile(r"^v?\d+\.\d+\.\d+$")                                   # stable releases
PRE_TAG_RE = re.compile(r"^v?\d+\.\d+\.\d+-(alpha|beta|rc)\.?\d+$", re.IGNORECASE)  # test releases (beta channel)
CHANNELS = ("stable", "beta")
_PRE_RANK = {"alpha": 0, "beta": 1, "rc": 2}


def is_release_tag(tag: str | None, allow_pre: bool = False) -> bool:
    tag = str(tag or "")
    return bool(TAG_RE.match(tag) or (allow_pre and PRE_TAG_RE.match(tag)))


def parse_semver(ver: str) -> tuple[int, ...]:
    """'v2.10.3' -> (2, 10, 3). Invalid input becomes (0, 0, 0). A pre-release suffix is ignored here."""
    nums: list[int] = []
    for part in str(ver or "").strip().lstrip("vV").split("-", 1)[0].split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        if digits:
            nums.append(int(digits))
        else:
            break
    return tuple(nums) if nums else (0, 0, 0)


def version_key(ver: str) -> tuple[int, ...]:
    """Sort key that puts 2.30.0-beta.1 < 2.30.0-rc.1 < 2.30.0 < 2.30.1."""
    text = str(ver or "").strip().lstrip("vV")
    base = parse_semver(text)
    base = (base + (0, 0, 0))[:3]
    m = re.search(r"-(alpha|beta|rc)\.?(\d+)$", text, re.IGNORECASE)
    if not m:
        return (*base, 1, 0, 0)
    return (*base, 0, _PRE_RANK[m.group(1).lower()], int(m.group(2)))


def is_newer(latest: str | None, current: str, allow_pre: bool = False) -> bool:
    return is_release_tag(latest, allow_pre) and version_key(str(latest)) > version_key(current)


def fetch_latest_version(repo: str, app_version: str, timeout: int = 10, channel: str = "stable") -> tuple[str | None, str]:
    """Query BOTH the release and the tag lists and return the highest valid version.

    An old "Latest Release" cannot hide a newer tag. The stable channel considers only vX.Y.Z tags;
    the beta channel also vX.Y.Z-beta.N / -rc.N / -alpha.N test releases.
    Returns (version or None, error text).
    """
    allow_pre = channel == "beta"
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
                data = json.loads(resp.read(2_000_000).decode("utf-8"))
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
    valid = [c for c in candidates if is_release_tag(c, allow_pre)]
    if valid:
        return max(valid, key=version_key), ""
    return None, last_err or "No tags/releases found"
