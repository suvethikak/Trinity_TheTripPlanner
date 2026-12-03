"""Wikivoyage helper: fetch an article as plain text and return a section by its heading.
Money and Guide both use it. Fixed sections looked up by heading, no semantic search.
Wikivoyage text is CC BY-SA 4.0: cite ARTICLE_URL with every fact taken from it."""

import asyncio
import re

from http_cache import get_json

API = "https://en.wikivoyage.org/w/api.php"
ARTICLE_URL = "https://en.wikivoyage.org/wiki/{}"
LICENSE = "CC BY-SA 4.0"

_HEADING = re.compile(r"^(={2,6})\s*(.+?)\s*\1\s*$", re.MULTILINE)


# Articles fetched in this process, by title: Money and Guide both read the country article, often
# at the same moment, and Wikivoyage rate-limits repeat requests. Concurrent callers share one
# fetch; an error is not kept, so the next call tries again.
_articles: dict[str, asyncio.Task] = {}


async def fetch_article(title: str) -> tuple[str, str] | None:
    """The article's resolved title and its plain text, or None if there is no such article."""
    task = _articles.get(title)
    if task is None or (task.done() and task.exception() is not None):
        task = _articles[title] = asyncio.ensure_future(_fetch_article(title))
    if task.done():
        return task.result()
    try:
        return await asyncio.shield(task)
    except Exception:
        if _articles.get(title) is task:
            del _articles[title]
        raise


async def _fetch_article(title: str) -> tuple[str, str] | None:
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


def _headings(text: str) -> list[tuple[int, str, int, int]]:
    """Every heading as (level, name, start, end), in order. Level 2 is == Top ==."""
    return [(len(m.group(1)), m.group(2).strip(), m.start(), m.end()) for m in _HEADING.finditer(text)]


def _span_end(text: str, headings: list, i: int) -> int:
    """Where heading i's section ends: at the next heading of the same or a higher level."""
    return next((h[2] for h in headings[i + 1 :] if h[0] <= headings[i][0]), len(text))


def _find(headings: list, heading: str) -> int | None:
    """Index of the first heading matching a path like "Buy > Money", or None."""
    path = [part.strip().lower() for part in heading.split(">")]
    for i, h in enumerate(headings):
        if h[1].lower() == path[-1] and _has_ancestors(headings, i, path[:-1]):
            return i
    return None


def find_section(text: str, heading: str) -> str | None:
    """The text under a heading, its subsections included, or None.

    heading is a path from the top level, like "Buy > Money". A level may be skipped in the
    article: "Buy > Tips" also finds Buy > Shopping > Tips. Matching ignores case."""
    headings = _headings(text)
    i = _find(headings, heading)
    if i is None:
        return None
    return text[headings[i][3] : _span_end(text, headings, i)].strip() or None


def find_subsections(text: str, parent: str, keywords: tuple[str, ...], skip: tuple[str, ...] = ()) -> dict[str, str]:
    """Every subsection under parent, at any depth, whose heading has a word starting with one of
    keywords (case ignored), as {heading: text}, in article order.

    A match nested in an earlier match is left out (its text is already there), and so is anything
    inside a subsection of parent named in skip. Example: find_subsections(text, "Buy", ("card",))
    finds Buy > Shopping > Credit and debit cards, but not the rest of Shopping."""
    headings = _headings(text)
    p = _find(headings, parent)
    if p is None:
        return {}
    pattern = re.compile(r"\b(" + "|".join(re.escape(k) for k in keywords) + ")", re.IGNORECASE)
    skipped = {s.lower() for s in skip}
    found, covered_until = {}, -1
    for i in range(p + 1, len(headings)):
        level, name, start, end = headings[i]
        if level <= headings[p][0]:
            break
        if start < covered_until:
            continue
        if name.lower() in skipped:
            covered_until = _span_end(text, headings, i)
        elif pattern.search(name):
            covered_until = _span_end(text, headings, i)
            body = text[end:covered_until].strip()
            if body:
                found[name] = body
    return found


def _has_ancestors(headings: list, i: int, ancestors: list[str]) -> bool:
    """True if heading i sits under the given ancestors, in order (outermost first)."""
    level = headings[i][0]
    wanted = list(ancestors)
    for j in range(i - 1, -1, -1):
        if not wanted:
            break
        if headings[j][0] < level:
            level = headings[j][0]
            if headings[j][1].lower() == wanted[-1]:
                wanted.pop()
    return not wanted


async def get_section(title: str, heading: str) -> str | None:
    """Fetch an article and return one section by heading path, e.g. get_section("France", "Buy > Money")."""
    article = await fetch_article(title)
    return find_section(article[1], heading) if article else None
