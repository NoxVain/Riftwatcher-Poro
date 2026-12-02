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


ARTICLE_HTML = """
<html><body>
<h1>League of Legends Patch 26.21 Notes</h1>
<img src="https://cdn.example/banner.jpg">
<h2>Mid-Patch Updates</h2>
<header><h2 id="patch-patch-highlights">Patch Highlights</h2></header>
<a href="https://cdn.example/overview.png"><span><img src="https://cdn.example/thumbnail.png"></span></a>
<h2>Champions</h2>
<h3 class="change-title">Azir</h3>
<h3 class="change-title"><a href="#">Nunu &amp; Willump</a></h3>
<h3 class="change-title">Azir</h3>
<h3 class="something-else">Not a change</h3>
<h2>Items</h2>
<h3 class="change-title">Hubris</h3>
<h2>ARAM: Mayhem</h2><img src="https://cdn.example/aram.png">
<h2>Bugfixes &amp; QoL Changes</h2>
<h2>Upcoming Skins &amp; Chromas</h2>
<h2>Related Articles</h2>
<script>var x = "<h2>Hidden</h2>";</script>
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


def test_parse_article_extracts_only_full_sized_main_overview():
    content = logic.parse_patch_article_content(ARTICLE_HTML)
    assert content.highlights_image == "https://cdn.example/overview.png"
    assert len(content.fingerprint) == 64


def test_body_digest_detects_hotfixes_including_new_mid_patch_section():
    original = logic.parse_patch_article_content(ARTICLE_HTML)
    for changed in (ARTICLE_HTML.replace("Hubris", "Hubris: damage 100 to 90"),
                    ARTICLE_HTML.replace("<h2>Mid-Patch Updates</h2>",
                                         "<h2>Mid-Patch Updates</h2><p>11/18 Hotfix: Azir buff reverted.</p>")):
        updated = logic.parse_patch_article_content(changed)
        assert updated.fingerprint != original.fingerprint
        assert updated.highlights_image == original.highlights_image


def test_digest_ignores_markup_image_urls_authors_navigation_and_related_content():
    original = logic.parse_patch_article_content(ARTICLE_HTML)
    changed = ARTICLE_HTML.replace("<body>", "<body><h2>Navigation</h2><p>New menu</p>")
    changed = changed.replace("Azir</h3>", "<strong>Azir</strong></h3>")
    changed = changed.replace("overview.png", "overview-new-cdn-url.png")
    changed = changed.replace("<h1>", "<span>Author renamed</span><h1>")
    changed = changed.replace("<h2>Related Articles</h2>", "<h2>Related Articles</h2><p>New article carousel</p>")
    changed = changed.replace("<h2>Items</h2>", "\n<h2 class='new-style'>Items</h2>\n")
    assert logic.parse_patch_article_content(changed).fingerprint == original.fingerprint


def test_embedded_article_body_is_used_without_hashing_site_metadata():
    def page(extra):
        data = {"article": {"type": "html", "body": ARTICLE_HTML}, "navigation": extra}
        payload = json.dumps(data).replace("<", "\\u003c")
        return f'<script id="__NEXT_DATA__">{payload}</script><h2>Champions</h2><p>{extra}</p>'
    one = logic.parse_patch_article_content(page("old menu"))
    two = logic.parse_patch_article_content(page("new menu"))
    assert one == two and one.highlights_image == "https://cdn.example/overview.png"


def test_only_first_highlights_image_is_used_and_mode_image_never_substituted():
    html = '<h2>Patch Highlights</h2><img src="/main.png"><img src="/extra.png"><h2>ARAM</h2><img src="/aram.png">'
    assert logic.parse_patch_article_content(html).highlights_image.endswith("/main.png")
    without_main = '<h2>Patch Highlights</h2><h2>Champions</h2><p>Azir buff.</p><h2>ARAM</h2><img src="/aram.png">'
    assert logic.parse_patch_article_content(without_main).highlights_image is None


@pytest.mark.parametrize("src", ["javascript:alert(1)", "data:image/png;base64,abcd", "http://x/image.png", "https://[broken"])
def test_unsafe_or_malformed_image_urls_are_ignored(src):
    html = f'<h2>Patch Highlights</h2><img src="{src}"><h2>Champions</h2><p>Azir buff.</p>'
    assert logic.parse_patch_article_content(html).highlights_image is None


def test_lazy_relative_image_urls_are_resolved_and_entities_decoded():
    html = '<h2>Patch Highlights</h2><img src="data:image/gif;base64,a" data-src="/main.png?a=1&amp;b=2">'
    assert logic.parse_patch_article_content(html).highlights_image == f"{BASE}/main.png?a=1&b=2"


def test_unrecognized_body_is_not_treated_as_a_changed_patch():
    with pytest.raises(PatchNotesParseError):
        logic.parse_patch_article_content("<h2>Unavailable</h2><p>Try again later</p>")


def test_old_state_version_state_and_size_caps_are_compatible():
    assert logic.load_article_versions('{"keys":["old"]}') == {}
    assert logic.load_article_versions("invalid") == {}
    assert logic.load_article_versions('{"article_versions":[]}') == {}
    versions = {f"https://lol/{n}": "a" * 64 for n in range(30)}
    raw = logic.dump_seen_state(["old"], versions)
    assert logic.load_seen_state(raw) == ["old"]
    assert len(logic.load_article_versions(raw)) == logic.ARTICLE_VERSIONS_MAX_ENTRIES
    assert "https://lol/29" in logic.load_article_versions(raw)


def test_format_patch_post_uses_title_blurb_date_and_link_without_change_lists():
    article = {"title": "Patch 26.21 Notes", "url": "https://lol/patch/",
               "description": "Blurb", "published_at": 1792519200}
    [message] = logic.format_patch_post(article)
    assert message.splitlines() == [
        "\U0001F4DC **Patch 26.21 Notes**", "\U0001F5D3\uFE0F Published <t:1792519200:D>",
        "> Blurb", "", "\U0001F517 <https://lol/patch/>",
    ]
    assert "Champions" not in message and "Items" not in message and "Also in this patch" not in message


def test_format_patch_post_caps_description_and_handles_missing_optional_fields():
    article = {"title": "Patch", "url": "https://x/", "description": "d" * 500, "published_at": 1}
    [message] = logic.format_patch_post(article)
    assert "d" * 297 + "..." in message and len(message) <= logic.DISCORD_MESSAGE_LIMIT
    assert logic.format_patch_post({"title": "Patch", "url": "https://x/"}) == [
        "\U0001F4DC **Patch**\n\n\U0001F517 <https://x/>"
    ]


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
