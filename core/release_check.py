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


# --- "What's new" (v2.30): the CHANGELOG.md section of a release, shown on the update panel -------------

MAX_CHANGELOG_BYTES = 512 * 1024
_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")


def _plain(line: str) -> str:
    line = _MD_LINK.sub(r"\1", line)
    return re.sub(r"\s+", " ", line.replace("**", "").replace("`", "")).strip()


def _short(text: str, limit: int) -> str:
    sentence = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    if len(sentence) <= limit:
        return sentence
    return sentence[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def changelog_highlights(markdown: str, tag: str, max_items: int = 6, limit: int = 110) -> list[str]:
    """The first bullets of the `## [X.Y.Z]` section ("Added" first), as short plain-text lines."""
    version = str(tag or "").strip().lstrip("vV")
    items: list[str] = []
    inside = False
    for raw in markdown.splitlines():
        line = raw.rstrip()
        if line.startswith("## "):
            if inside:
                break
            inside = bool(re.match(rf"\[?{re.escape(version)}\]?(\s|$)", line[3:].strip()))
            continue
        if inside and line.startswith("- "):
            text = _plain(line[2:])
            if text:
                items.append(_short(text, limit))
            if len(items) >= max_items:
                break
    return items


def changelog_highlights_since(markdown: str, current: str, latest: str, max_items: int = 8,
                               per_version: int = 4) -> list[tuple[str, list[str]]]:
    """Highlights of every release after `current` up to `latest`, newest first: [(version, items)].
    One version gets up to max_items bullets; several share them (at most per_version each)."""
    lo, hi = version_key(current), version_key(latest)
    versions: list[str] = []
    for raw in markdown.splitlines():
        m = re.match(r"##\s+\[?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?)\]?(\s|$)", raw.strip())
        if m and lo < version_key(m.group(1)) <= hi and m.group(1) not in versions:
            versions.append(m.group(1))
    if not versions:
        return []
    each = max_items if len(versions) == 1 else per_version
    out: list[tuple[str, list[str]]] = []
    left = max_items
    for ver in versions:
        if left <= 0:
            break
        items = changelog_highlights(markdown, ver, max_items=min(each, left))
        if items:
            out.append((ver, items))
            left -= len(items)
    return out


def fetch_changelog(repo: str, tag: str, app_version: str, timeout: int = 8) -> str | None:
    """CHANGELOG.md of `tag` from GitHub (None when it cannot be read)."""
    if not is_release_tag(tag, allow_pre=True) or not re.fullmatch(r"[\w.-]+/[\w.-]+", str(repo or "")):
        return None
    url = f"https://raw.githubusercontent.com/{repo}/{tag}/CHANGELOG.md"
    req = urllib.request.Request(url=url, headers={"User-Agent": f"qbot/{app_version}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()) as resp:
            raw = resp.read(MAX_CHANGELOG_BYTES)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None
    return raw.decode("utf-8", errors="replace")


def fetch_whats_new(repo: str, tag: str, app_version: str, timeout: int = 8,
                    max_items: int = 8) -> list[tuple[str, list[str]]]:
    """What changed between the running version and `tag` ([] when the changelog cannot be read)."""
    text = fetch_changelog(repo, tag, app_version, timeout)
    return changelog_highlights_since(text, app_version, tag, max_items=max_items) if text else []
