"""qBittorrent RSS auto-download rule matcher (for previews).

Mimics qBittorrent's behaviour:
  - Regex off: "|" means OR, a space means AND; "*" and "?" are wildcards; case-insensitive.
  - Regex on: "mustContain" / "mustNotContain" are searched as Python regular expressions.
  - An empty "mustContain" accepts every title; a matching "mustNotContain" rejects the title.
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Iterable
from typing import Any


def _wildcard_word(word: str, title: str) -> bool:
    pattern = fnmatch.translate(f"*{word}*")
    return re.match(pattern, title, re.IGNORECASE | re.DOTALL) is not None


def _match_expression(expr: str, title: str, use_regex: bool) -> bool:
    expr = (expr or "").strip()
    if not expr:
        return False
    if use_regex:
        try:
            return re.search(expr, title, re.IGNORECASE) is not None
        except re.error:
            return False
    for group in expr.split("|"):
        words = group.split()
        if words and all(_wildcard_word(w, title) for w in words):
            return True
    return False


def rule_matches(title: str, rule: dict[str, Any]) -> bool:
    use_regex = bool(rule.get("useRegex", False))
    must = str(rule.get("mustContain") or "")
    mnot = str(rule.get("mustNotContain") or "")
    if must.strip() and not _match_expression(must, title, use_regex):
        return False
    if mnot.strip() and _match_expression(mnot, title, use_regex):
        return False
    return True


def preview_rule(titles: Iterable[str], rule: dict[str, Any]) -> tuple[list[str], int]:
    """(matching titles, total number of titles)"""
    uniq: list[str] = []
    seen = set()
    for t in titles:
        key = str(t).strip()
        if key and key not in seen:
            seen.add(key)
            uniq.append(key)
    return [t for t in uniq if rule_matches(t, rule)], len(uniq)


def collect_article_titles(rss_items: Any, limit: int = 300) -> list[str]:
    """Article titles in the /api/v2/rss/items?withData=true tree (newest first)."""
    found: list[tuple[str, str]] = []

    def _walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        articles = node.get("articles")
        if isinstance(articles, list):
            for art in articles:
                if isinstance(art, dict) and art.get("title"):
                    found.append((str(art.get("date") or ""), str(art["title"])))
            return
        for val in node.values():
            _walk(val)

    _walk(rss_items)
    return [title for _date, title in found][: max(1, int(limit))]
