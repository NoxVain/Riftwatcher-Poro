import json

import pytest

from src import patch_notes_logic as logic
from src.patch_notes_logic import PatchNotesParseError

BASE = "https://www.leagueoflegends.com"


def make_item(title, slug, published, content_id=None, description="Blurb."):
    item = {
        "title": title,
        "action": {"type": "weblink", "payload": {"url": f"/en-us/news/game-updates/{slug}"}},
        "publishedAt": published,
        "description": {"type": "html", "body": description},
    }
    if content_id:
        item["analytics"] = {"contentId": content_id}
    return item


def make_listing_html(items):
    data = {
        "props": {
            "pageProps": {
                "page": {
                    "blades": [
                        {"type": "riotbar", "loginLink": {"title": "Sign In", "action": {"payload": {"url": "/x"}}}},
                        {"type": "articleCardGrid", "fragmentId": "news", "items": items},
                    ]
                }
            }
        }
    }
    return (
        "<html><head></head><body>"
        f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'
        "</body></html>"
    )


HIGHLIGHTS_IMAGE = "https://cmsassets.rgpub.io/news_live/overview-1920x1080.png"
ARTICLE_HTML = f"""
<html><body>
<h1>League of Legends Patch 26.21 Notes</h1>
<header><h2 id="patch-mid-patch-updates">Mid-Patch Updates</h2></header>
<p><img src="https://cdn.example/hotfix.png"></p>
<header><h2 id="patch-patch-highlights">Patch Highlights</h2></header>
<div><p><a class="skins cboxElement" href="{HIGHLIGHTS_IMAGE}"><span><img src="https://cmsassets.rgpub.io/thumb.png"></span></a></p>
<p>New skins will be available soon.</p><img src="https://cdn.example/second.png"></div>
<header><h2>Champions</h2></header>
<h3 class="change-title">Azir</h3><img src="https://cdn.example/azir.png">
</body></html>
"""


def test_parse_listing_returns_patch_articles_newest_first():
    html = make_listing_html(
        [
            make_item("League of Legends Patch 26.20 Notes", "patch-26-20-notes", "2026-10-06T18:00:00.000Z", "patchNote.b"),
            make_item("League of Legends Patch 26.21 Notes", "patch-26-21-notes", "2026-10-20T18:00:00.000Z", "patchNote.a"),
            make_item("New Champion Reveal", "champ-reveal", "2026-10-21T18:00:00.000Z", "articles.c"),
        ]
    )

    articles = logic.parse_patch_listing(html, base_url=BASE)

    assert [a["title"] for a in articles] == ["League of Legends Patch 26.21 Notes", "League of Legends Patch 26.20 Notes"]
    first = articles[0]
    assert first["id"] == "patchNote.a"
    assert first["url"] == f"{BASE}/en-us/news/game-updates/patch-26-21-notes/"
    assert first["description"] == "Blurb."
    assert first["published_at"] == 1792519200


def test_parse_listing_falls_back_to_url_id_and_strips_html():
    html = make_listing_html(
        [make_item("Patch 25.S1.1 Notes", "patch-25-s1-1-notes", "2025-01-08T19:00:00Z", description="<p>Big &amp; bold</p>")]
    )

    [article] = logic.parse_patch_listing(html, base_url=BASE)

    assert article["id"] == article["url"]
    assert article["description"] == "Big & bold"


def test_parse_listing_without_page_data_raises():
    with pytest.raises(PatchNotesParseError):
        logic.parse_patch_listing("<html><body>redesigned</body></html>")


def test_parse_listing_without_patch_articles_raises():
    with pytest.raises(PatchNotesParseError):
        logic.parse_patch_listing(make_listing_html([make_item("Cosplay", "cosplay", "2026-10-21T18:00:00Z")]))


def test_highlights_image_prefers_the_linked_full_size_file():
    assert logic.parse_patch_highlights_image(ARTICLE_HTML, base_url=BASE) == HIGHLIGHTS_IMAGE


def test_highlights_image_falls_back_to_the_image_source():
    html = (
        '<h2>Patch Highlights</h2><a href="/en-us/skins/"><img data-src="/img/lazy.jpg" src="/img/blank.gif"></a>'
        '<h2>Champions</h2>'
    )
    assert logic.parse_patch_highlights_image(html, base_url=BASE) == f"{BASE}/img/lazy.jpg"


@pytest.mark.parametrize(
    "html",
    [
        "",
        '<h2>Champions</h2><img src="https://cdn.example/azir.png">',
        '<h2>Patch Highlights</h2><p>No image this time.</p><h2>Items</h2><img src="https://cdn.example/item.png">',
        '<h2>Patch Highlights</h2><img src="http://insecure.example/overview.png">',
    ],
)
def test_highlights_image_is_none_without_a_usable_image(html):
    assert logic.parse_patch_highlights_image(html, base_url=BASE) is None


def test_format_patch_post_full():
    article = {
        "title": "League of Legends Patch 26.21 Notes",
        "url": f"{BASE}/en-us/news/game-updates/patch-26-21-notes/",
        "description": "True Damage has arrived with style!",
        "published_at": 1792519200,
    }

    assert logic.format_patch_post(article).splitlines() == [
        "\U0001F4DC **League of Legends Patch 26.21 Notes**",
        "\U0001F5D3\uFE0F Published <t:1792519200:D>",
        "> True Damage has arrived with style!",
        "",
        f"\U0001F517 {BASE}/en-us/news/game-updates/patch-26-21-notes/",
    ]
    assert logic.format_patch_post(article, link_preview=False).endswith(
        f"\U0001F517 <{BASE}/en-us/news/game-updates/patch-26-21-notes/>"
    )


def test_format_patch_post_without_date_or_blurb():
    article = {"title": "Patch 26.22 Notes", "url": "https://x/", "description": "", "published_at": 0}

    assert logic.format_patch_post(article) == "\U0001F4DC **Patch 26.22 Notes**\n\n\U0001F517 https://x/"


def test_format_patch_post_shortens_long_blurbs():
    article = {"title": "Patch", "url": "https://x/", "description": "d" * 500, "published_at": 1}

    message = logic.format_patch_post(article)

    assert "> " + "d" * 297 + "...\n" in message
    assert len(message) <= logic.DISCORD_MESSAGE_LIMIT


def test_seen_state_round_trip_and_trim():
    assert logic.load_seen_state(None) is None
    assert logic.load_seen_state("not json") is None
    keys = [f"k{i}" for i in range(80)] + ["k79"]
    restored = logic.load_seen_state(logic.dump_seen_state(keys))
    assert len(restored) == logic.SEEN_STATE_MAX_ENTRIES
    assert restored[-1] == "k79"
    assert logic.load_seen_state(logic.dump_seen_state([])) == []


def test_select_new_articles_filters_seen_and_old():
    now = 2_000_000
    articles = [
        {"id": "new2", "url": "u-new2", "published_at": now - 100},
        {"id": "new1", "url": "u-new1", "published_at": now - 200},
        {"id": "moved", "url": "u-seen", "published_at": now - 300},
        {"id": "old", "url": "u-old", "published_at": now - 10_000},
    ]

    to_post = logic.select_new_articles(articles, ["u-seen"], now_unix=now, max_age_seconds=1_000)

    assert [a["id"] for a in to_post] == ["new1", "new2"]


def test_seconds_until_next_check():
    assert logic.seconds_until_next_check(0, now_unix=1000, interval_seconds=600) == 0
    assert logic.seconds_until_next_check(900, now_unix=1000, interval_seconds=600) == 500
    assert logic.seconds_until_next_check(100, now_unix=1000, interval_seconds=600) == 0
