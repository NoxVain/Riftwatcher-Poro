"""Pure helpers for League patch-notes announcements.

Riot has no official patch-notes API. The leagueoflegends.com patch-notes tag page embeds its
article list as Next.js page data (`__NEXT_DATA__`). Article parsing extracts the main
highlights image and fingerprints visible patch text to detect updates. Helpers are
network-free and tested against small HTML samples.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from src.constants import DISCORD_MESSAGE_LIMIT

LEAGUE_SITE_BASE_URL = "https://www.leagueoflegends.com"
DESCRIPTION_MAX_CHARS = 300
SEEN_STATE_MAX_ENTRIES = 50

ARTICLE_VERSIONS_MAX_ENTRIES = 10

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


@dataclass(frozen=True)
class PatchArticleContent:
    highlights_image: str | None
    fingerprint: str


class _ArticleContentParser(HTMLParser):
    """Read patch sections, excluding navigation, scripts, authors and related articles."""

    def __init__(self, base_url):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.highlights_image = None
        self.parts = []
        self.recognized = False
        self.active = False
        self.in_highlights = False
        self.heading = None
        self.heading_id = ""
        self.ignored = None
        self.links = []
        self.finished = False
        self.has_text = False

    def _image_url(self, value):
        try:
            url = urljoin(self.base_url, value or "")
            parsed = urlsplit(url)
        except ValueError:
            return None
        return url if value and parsed.scheme == "https" and parsed.netloc else None

    def handle_starttag(self, tag, attrs):
        if self.finished or self.ignored:
            return
        if tag in ("script", "style", "noscript"):
            self.ignored = tag
            return
        attrs = dict(attrs)
        if tag == "h2":
            self.heading, self.heading_id = [], attrs.get("id") or ""
            self.in_highlights = False
        elif tag == "a":
            self.links.append(attrs.get("href"))
        elif tag == "img" and self.in_highlights and self.highlights_image is None:
            # Riot links the full-sized overview around its displayed image.
            linked = self.links[-1] if self.links else None
            linked = self._image_url(linked)
            if linked and not urlsplit(linked).path.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
                linked = None
            for value in (linked, attrs.get("data-src"), attrs.get("src")):
                if url := self._image_url(value):
                    self.highlights_image = url
                    break
        elif self.active and tag in ("p", "li", "br", "hr", "blockquote", "h3", "h4", "tr"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.ignored:
            if tag == self.ignored:
                self.ignored = None
            return
        if self.finished:
            return
        if tag == "h2" and self.heading is not None:
            title = _clean_text("".join(self.heading))
            self.heading = None
            if title.casefold() == "related articles":
                self.finished = True
            elif title:
                known = self.heading_id.startswith("patch-") or title.casefold() in (
                    "patch highlights", "mid-patch updates", "champions", "items",
                )
                if not self.active and not known:
                    return
                self.active = True
                self.in_highlights = title.casefold() == "patch highlights" or self.heading_id == "patch-patch-highlights"
                self.recognized |= known
                self.parts.extend(("\n", title, "\n"))
        elif tag == "a" and self.links:
            self.links.pop()
        elif self.active and tag in ("p", "li", "blockquote", "h3", "h4", "tr"):
            self.parts.append("\n")

    def handle_data(self, data):
        if self.ignored or self.finished:
            return
        if self.heading is not None:
            self.heading.append(data)
        elif self.active:
            self.parts.append(data)
            self.has_text |= bool(data.strip())


def parse_patch_article_content(html, *, base_url=LEAGUE_SITE_BASE_URL):
    """Main overview URL and visible-section text digest; never hash the entire page."""
    match = _NEXT_DATA_RE.search(html or "")
    if match:
        data = json.loads(match.group(1))
        bodies = [node["body"] for node in _iter_dicts(data)
                  if node.get("type") == "html" and isinstance(node.get("body"), str)
                  and "<h2" in node["body"]]
        if bodies:
            html = max(bodies, key=len)
    parser = _ArticleContentParser(base_url)
    parser.feed(html or "")
    parser.close()
    if not parser.recognized or not (parser.has_text or parser.highlights_image):
        raise PatchNotesParseError("Article has no recognizable patch content.")
    text = _WHITESPACE_RE.sub(" ", "".join(parser.parts)).strip()
    return PatchArticleContent(parser.highlights_image, hashlib.sha256(text.encode("utf-8")).hexdigest())


def format_patch_update(article):
    return f"🛠️ **Hotfix/update: {article['title']}**\nThe patch notes have been updated.\n🔗 <{article['url']}>"


def _pack_lines(lines, max_len=DISCORD_MESSAGE_LIMIT):
    messages = []
    current = ""
    for line in lines:
        line = line[:max_len]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) <= max_len:
            current = candidate
            continue
        if current.strip():
            messages.append(current)
        current = line
    if current.strip():
        messages.append(current)
    return messages


def format_patch_post(article):
    """Title, date, blurb and link; the worker attaches the main highlights image."""
    lines = [f"\U0001F4DC **{article['title']}**"]
    published_at = article.get("published_at")
    if published_at:
        lines.append(f"\U0001F5D3\uFE0F Published <t:{int(published_at)}:D>")
    description = article.get("description") or ""
    if description:
        if len(description) > DESCRIPTION_MAX_CHARS:
            description = description[: DESCRIPTION_MAX_CHARS - 3].rstrip() + "..."
        lines.append(f"> {description}")

    lines.append("")
    lines.append(f"\U0001F517 <{article['url']}>")
    return _pack_lines(lines)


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


def dump_seen_state(keys, article_versions=None):
    # Newest keys are appended last; keep only the most recent entries.
    unique = list(dict.fromkeys(keys))
    state = {"keys": unique[-SEEN_STATE_MAX_ENTRIES:]}
    if article_versions is not None:
        state["article_versions"] = dict(list(article_versions.items())[-ARTICLE_VERSIONS_MAX_ENTRIES:])
    return json.dumps(state, separators=(",", ":"))


def load_article_versions(raw_value):
    """Old seen-state records have no digests; initialize them silently."""
    try:
        state = json.loads(raw_value) if raw_value else {}
    except (TypeError, ValueError):
        return {}
    versions = state.get("article_versions") if isinstance(state, dict) else None
    if not isinstance(versions, dict):
        return {}
    return {url: digest for url, digest in list(versions.items())[-ARTICLE_VERSIONS_MAX_ENTRIES:]
            if isinstance(digest, str) and len(digest) == 64}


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
