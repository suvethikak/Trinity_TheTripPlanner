"""Wikivoyage helper: fetch an article as plain text and return a section by its heading.
Money and Guide both use it. Fixed sections looked up by heading, no semantic search.
Wikivoyage text is CC BY-SA 4.0: cite ARTICLE_URL with every fact taken from it."""

import re

from http_cache import get_json

API = "https://en.wikivoyage.org/w/api.php"
ARTICLE_URL = "https://en.wikivoyage.org/wiki/{}"
LICENSE = "CC BY-SA 4.0"

_HEADING = re.compile(r"^(={2,6})\s*(.+?)\s*\1\s*$", re.MULTILINE)


async def fetch_article(title: str) -> tuple[str, str] | None:
    """The article's resolved title and its plain text, or None if there is no such article."""
    data = await get_json(
        API,
        {
            "action": "query",
            "prop": "extracts",
            "explaintext": 1,
            "redirects": 1,
            "titles": title,
            "format": "json",
            "formatversion": 2,
        },
    )
    page = data["query"]["pages"][0]
    if page.get("missing") or not page.get("extract"):
        return None
    return page["title"], page["extract"]


def find_section(text: str, heading: str) -> str | None:
    """The text under a heading, its subsections included, or None.

    heading is a path from the top level, like "Buy > Money". A level may be skipped in the
    article: "Buy > Tips" also finds Buy > Shopping > Tips. Matching ignores case."""
    path = [part.strip().lower() for part in heading.split(">")]
    headings = [(len(m.group(1)), m.group(2).strip().lower(), m.start(), m.end()) for m in _HEADING.finditer(text)]
    for i, (level, name, start, end) in enumerate(headings):
        if name != path[-1] or not _has_ancestors(headings, i, path[:-1]):
            continue
        stop = next((h[2] for h in headings[i + 1 :] if h[0] <= level), len(text))
        return text[end:stop].strip() or None
    return None


def _has_ancestors(headings: list, i: int, ancestors: list[str]) -> bool:
    """True if heading i sits under the given ancestors, in order (outermost first)."""
    level = headings[i][0]
    wanted = list(ancestors)
    for j in range(i - 1, -1, -1):
        if not wanted:
            break
        if headings[j][0] < level:
            level = headings[j][0]
            if headings[j][1] == wanted[-1]:
                wanted.pop()
    return not wanted


async def get_section(title: str, heading: str) -> str | None:
    """Fetch an article and return one section by heading path, e.g. get_section("France", "Buy > Money")."""
    article = await fetch_article(title)
    return find_section(article[1], heading) if article else None
