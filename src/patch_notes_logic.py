"""Pure helpers for League patch-notes announcements.

Riot has no official patch-notes API. The leagueoflegends.com patch-notes tag page embeds its
article list as Next.js page data (`__NEXT_DATA__`), and each article's HTML opens with a
"Patch Highlights" `<h2>` section holding Riot's overview image. Everything here is
network-free so it can be unit tested against small HTML samples.
"""

import json
import re
from datetime import datetime
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from src.constants import DISCORD_MESSAGE_LIMIT

LEAGUE_SITE_BASE_URL = "https://www.leagueoflegends.com"
DESCRIPTION_MAX_CHARS = 300
SEEN_STATE_MAX_ENTRIES = 50
HIGHLIGHTS_SECTION_TITLE = "patch highlights"
_IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif")

_NEXT_DATA_RE = re.compile(
    r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>',
    re.DOTALL,
)
_PATCH_TITLE_RE = re.compile(r"\bpatch\b", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")


class PatchNotesParseError(Exception):
    """The patch-notes page no longer has the structure we expect (likely a site redesign)."""


def _clean_text(value):
    text = unescape(_TAG_RE.sub(" ", str(value or "")))
    return _WHITESPACE_RE.sub(" ", text).strip()


def _parse_iso_unix(value):
    if not value:
        return None
    try:
        return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def _normalize_url(url, base_url):
    url = str(url or "").strip()
    if not url:
        return ""
    if url.startswith("/"):
        url = f"{base_url}{url}"
    return url if url.endswith("/") else f"{url}/"


def _iter_dicts(node):
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            yield current
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)


def parse_patch_listing(html, *, base_url=LEAGUE_SITE_BASE_URL):
    """Return patch articles from the tag page, newest first.

    Each article: {"id", "url", "title", "description", "published_at"} (published_at in unix
    seconds). Raises PatchNotesParseError when the embedded page data is missing or holds no
    articles, so a redesign surfaces as a worker error instead of silently posting nothing.
    """
    match = _NEXT_DATA_RE.search(html or "")
    if match is None:
        raise PatchNotesParseError("Patch-notes page has no __NEXT_DATA__ payload.")
    try:
        data = json.loads(match.group(1))
    except ValueError as exc:
        raise PatchNotesParseError(f"Patch-notes page data is not valid JSON: {exc}") from exc

    articles = {}
    for node in _iter_dicts(data):
        title = node.get("title")
        published_at = _parse_iso_unix(node.get("publishedAt"))
        action = node.get("action")
        payload = action.get("payload") if isinstance(action, dict) else None
        raw_url = payload.get("url") if isinstance(payload, dict) else None
        if not isinstance(title, str) or published_at is None or not raw_url:
            continue
        if not _PATCH_TITLE_RE.search(title):
            continue
        url = _normalize_url(raw_url, base_url)
        analytics = node.get("analytics") if isinstance(node.get("analytics"), dict) else {}
        article_id = str(analytics.get("contentId") or url)
        description = node.get("description")
        if isinstance(description, dict):
            description = description.get("body")
        articles[article_id] = {
            "id": article_id,
            "url": url,
            "title": _clean_text(title),
            "description": _clean_text(description),
            "published_at": published_at,
        }

    if not articles:
        raise PatchNotesParseError("Patch-notes page data contained no patch articles.")
    return sorted(articles.values(), key=lambda article: article["published_at"], reverse=True)


def _https_url(value, base_url):
    try:
        url = urljoin(f"{base_url}/", str(value or "").strip())
        parsed = urlsplit(url)
    except ValueError:
        return None
    return url if value and parsed.scheme == "https" and parsed.netloc else None


class _HighlightsImageParser(HTMLParser):
    """Find the first image under the "Patch Highlights" `<h2>`.

    Riot wraps the displayed image in a link to the full-size file; that link is preferred
    when it points at an image, otherwise the image's own source is used.
    """

    def __init__(self, base_url):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.image_url = None
        self._in_highlights = False
        self._heading = None
        self._links = []

    def handle_starttag(self, tag, attrs):
        if self.image_url:
            return
        attrs = dict(attrs)
        if tag == "h2":
            self._heading, self._in_highlights = [], False
        elif tag == "a":
            self._links.append(attrs.get("href"))
        elif tag == "img" and self._in_highlights:
            linked = _https_url(self._links[-1] if self._links else None, self.base_url)
            if linked and not urlsplit(linked).path.lower().endswith(_IMAGE_EXTENSIONS):
                linked = None
            self.image_url = linked or _https_url(attrs.get("data-src") or attrs.get("src"), self.base_url)

    def handle_endtag(self, tag):
        if tag == "h2" and self._heading is not None:
            self._in_highlights = _clean_text("".join(self._heading)).casefold() == HIGHLIGHTS_SECTION_TITLE
            self._heading = None
        elif tag == "a" and self._links:
            self._links.pop()

    def handle_data(self, data):
        if self._heading is not None:
            self._heading.append(data)


def parse_patch_highlights_image(html, *, base_url=LEAGUE_SITE_BASE_URL):
    """Return the absolute https URL of the article's Patch Highlights image, or None."""
    parser = _HighlightsImageParser(base_url)
    parser.feed(html or "")
    parser.close()
    return parser.image_url


def format_patch_post(article, *, link_preview=True):
    """Render the Discord message for one patch article: title, date, blurb and link.

    With `link_preview=False` the link is wrapped in `<>` so Discord doesn't unfurl it; the
    worker does that when it attaches the highlights image, so the post shows one image.
    """
    lines = [f"\U0001F4DC **{article['title']}**"]
    published_at = article.get("published_at")
    if published_at:
        lines.append(f"\U0001F5D3️ Published <t:{int(published_at)}:D>")
    description = article.get("description") or ""
    if description:
        if len(description) > DESCRIPTION_MAX_CHARS:
            description = description[: DESCRIPTION_MAX_CHARS - 3].rstrip() + "..."
        lines.append(f"> {description}")
    link = article["url"] if link_preview else f"<{article['url']}>"
    lines.extend(("", f"\U0001F517 {link}"))
    return "\n".join(lines)[:DISCORD_MESSAGE_LIMIT]


def load_seen_state(raw_value):
    """Parse the persisted seen-article state. None means "never baselined"."""
    if not raw_value:
        return None
    try:
        data = json.loads(raw_value)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return [str(key) for key in data.get("keys") or []]


def dump_seen_state(keys):
    # Newest keys are appended last; keep only the most recent entries.
    unique = list(dict.fromkeys(keys))
    return json.dumps({"keys": unique[-SEEN_STATE_MAX_ENTRIES:]}, separators=(",", ":"))


def article_keys(article):
    """Both the CMS id and the URL count as identity, so a change to either one doesn't cause a repost."""
    return [key for key in (article.get("id"), article.get("url")) if key]


def select_new_articles(articles, seen_keys, *, now_unix, max_age_seconds):
    """Return unseen articles published within `max_age_seconds`, oldest first.

    Older unseen articles are ignored (not tracked): this keeps the seen-state small and stops
    old patches from being posted after downtime, a state reset, or a CMS id/URL migration.
    """
    seen = set(seen_keys)
    to_post = [
        article
        for article in articles
        if not any(key in seen for key in article_keys(article))
        and now_unix - int(article["published_at"]) <= max_age_seconds
    ]
    to_post.sort(key=lambda article: article["published_at"])
    return to_post


def seconds_until_next_check(last_checked_unix, *, now_unix, interval_seconds):
    """Seconds to wait before the next listing fetch (0 = due now); survives restarts/redeploys."""
    if not last_checked_unix:
        return 0
    return max(0, int(last_checked_unix) + int(interval_seconds) - int(now_unix))
