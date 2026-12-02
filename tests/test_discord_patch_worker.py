import asyncio
import json

import pytest

from src import discord_patch_worker as worker
from src.patch_notes_logic import PatchArticleContent, PatchNotesParseError

DEFAULT_CONTENT = PatchArticleContent("https://cdn.example/overview.png", "a" * 64)
NOW = 1_800_000_000
DAY = 24 * 3600


def article(n, age_seconds):
    return {
        "id": f"patchNote.{n}",
        "url": f"https://lol/patch-{n}/",
        "title": f"Patch 26.{n} Notes",
        "description": f"Patch {n} blurb",
        "published_at": NOW - age_seconds,
    }


class FakePatchClient:
    def __init__(self, articles=None, content=DEFAULT_CONTENT, error=None):
        self.articles = articles or []
        self.content = content
        self.error = error
        self.content_requests = []

    async def fetch_articles(self):
        if self.error:
            raise self.error
        return list(self.articles)

    async def fetch_article_content(self, url):
        self.content_requests.append(url)
        return self.content


class FakeChannel:
    def __init__(self, fail=False, reject_image=None):
        self.sent = []
        self.fail = fail
        self.reject_image = reject_image
        self.embeds = []
        self.suppressed = []

    async def send(self, content, *, embed=None, suppress_embeds=False):
        if embed is not None and self.reject_image:
            import discord
            response = type("Response", (), {"status": self.reject_image, "reason": "Rejected"})()
            raise discord.HTTPException(response, "image rejected")
        if self.fail:
            raise RuntimeError("discord down")
        self.sent.append(content)
        self.embeds.append(embed)
        self.suppressed.append(suppress_embeds)


def make_state(initial=None):
    state = dict(initial or {})
    return state, state.get, state.__setitem__


def run_cycle(client, channel, state_get, state_set, **kwargs):
    return asyncio.run(
        worker.process_patch_notes_cycle(
            patch_client=client,
            channel=channel,
            db_get_state=state_get,
            db_set_state=state_set,
            log=lambda _msg: None,
            now_unix=NOW,
            **kwargs,
        )
    )


def seen_keys(state):
    return json.loads(state[worker.PATCH_NOTES_SEEN_STATE_KEY])["keys"]


def test_first_cycle_baselines_without_posting():
    state, get, put = make_state()
    client = FakePatchClient([article(21, DAY), article(20, 15 * DAY)])
    channel = FakeChannel()

    posted = run_cycle(client, channel, get, put)

    assert posted == 0
    assert channel.sent == []
    assert client.content_requests == ["https://lol/patch-21/"]
    assert "patchNote.21" in seen_keys(state) and "patchNote.20" in seen_keys(state)
    assert state[worker.PATCH_NOTES_LAST_CHECKED_STATE_KEY] == str(NOW)


def test_new_article_is_posted_once():
    state, get, put = make_state({worker.PATCH_NOTES_SEEN_STATE_KEY: json.dumps({"keys": ["patchNote.21"]})})
    client = FakePatchClient([article(22, 3600), article(21, 14 * DAY)])
    channel = FakeChannel()

    assert run_cycle(client, channel, get, put) == 1
    assert len(channel.sent) == 1
    assert "**Patch 26.22 Notes**" in channel.sent[0]
    assert "Champions" not in channel.sent[0]
    assert channel.embeds[0].image.url == DEFAULT_CONTENT.highlights_image
    assert client.content_requests == ["https://lol/patch-22/"]
    assert "patchNote.22" in seen_keys(state)

    assert run_cycle(client, channel, get, put) == 0
    assert len(channel.sent) == 1


def test_old_unseen_article_is_not_posted():
    state, get, put = make_state({worker.PATCH_NOTES_SEEN_STATE_KEY: json.dumps({"keys": []})})
    client = FakePatchClient([article(21, 10 * DAY)])
    channel = FakeChannel()

    assert run_cycle(client, channel, get, put) == 0
    assert channel.sent == []


def test_article_fetch_failure_still_posts_fallback():
    state, get, put = make_state({worker.PATCH_NOTES_SEEN_STATE_KEY: json.dumps({"keys": []})})
    client = FakePatchClient([article(22, 60)], content=None)
    channel = FakeChannel()

    assert run_cycle(client, channel, get, put) == 1
    assert "Champions" not in channel.sent[0]
    assert channel.sent[0].endswith("<https://lol/patch-22/>")


def test_listing_failure_raises_and_keeps_state():
    state, get, put = make_state({worker.PATCH_NOTES_SEEN_STATE_KEY: json.dumps({"keys": ["x"]})})
    client = FakePatchClient(error=PatchNotesParseError("redesign"))

    with pytest.raises(PatchNotesParseError):
        run_cycle(client, FakeChannel(), get, put)
    assert worker.PATCH_NOTES_LAST_CHECKED_STATE_KEY not in state
    assert seen_keys(state) == ["x"]


def test_send_failure_raises_and_does_not_mark_seen():
    state, get, put = make_state({worker.PATCH_NOTES_SEEN_STATE_KEY: json.dumps({"keys": []})})
    client = FakePatchClient([article(22, 60)])

    with pytest.raises(RuntimeError):
        run_cycle(client, FakeChannel(fail=True), get, put)
    assert seen_keys(state) == []


def test_get_last_checked_unix_handles_bad_values():
    assert asyncio.run(worker.get_last_checked_unix(lambda _key: None)) == 0
    assert asyncio.run(worker.get_last_checked_unix(lambda _key: "garbage")) == 0
    assert asyncio.run(worker.get_last_checked_unix(lambda _key: "123")) == 123


def test_legacy_seen_state_initializes_updates_silently_then_posts_text_only_once():
    latest = article(23, 15 * DAY)  # Updates remain relevant even beyond the new-article age cap.
    state, get, put = make_state({worker.PATCH_NOTES_SEEN_STATE_KEY: json.dumps({"keys": [latest["id"]]})})
    client, channel = FakePatchClient([latest]), FakeChannel()
    assert run_cycle(client, channel, get, put) == 0
    assert channel.sent == []
    client.content = PatchArticleContent("https://cdn.example/new-image.png", "b" * 64)
    assert run_cycle(client, channel, get, put) == 1
    assert "Hotfix/update: Patch 26.23 Notes" in channel.sent[0]
    assert channel.embeds == [None] and channel.suppressed == [True]
    assert run_cycle(client, channel, get, put) == 0
    assert len(channel.sent) == 1
    assert len(client.content_requests) == 3  # One current-article fetch per cycle.


def test_first_install_tracks_current_version_without_announcing_historical_edits():
    state, get, put = make_state()
    latest = article(23, DAY)
    client, channel = FakePatchClient([latest]), FakeChannel()
    assert run_cycle(client, channel, get, put) == 0
    client.content = PatchArticleContent(None, "b" * 64)
    assert run_cycle(client, channel, get, put) == 1
    assert "Hotfix/update" in channel.sent[0]


def test_restart_does_not_repeat_an_already_announced_update():
    latest = article(23, DAY)
    raw = json.dumps({"keys": [latest["id"]], "article_versions": {latest["url"]: "a" * 64}})
    state, get, put = make_state({worker.PATCH_NOTES_SEEN_STATE_KEY: raw})
    client = FakePatchClient([latest], content=PatchArticleContent(None, "b" * 64))
    assert run_cycle(client, FakeChannel(), get, put) == 1
    restored = make_state(json.loads(json.dumps(state)))
    fresh_client = FakePatchClient([latest], content=client.content)
    channel = FakeChannel()
    assert run_cycle(fresh_client, channel, restored[1], restored[2]) == 0
    assert channel.sent == []


def test_failed_content_read_does_not_erase_fingerprint_or_announce_a_change():
    latest = article(23, DAY)
    raw = json.dumps({"keys": [latest["id"]], "article_versions": {latest["url"]: "a" * 64}})
    state, get, put = make_state({worker.PATCH_NOTES_SEEN_STATE_KEY: raw})
    client, channel = FakePatchClient([latest], content=None), FakeChannel()
    assert run_cycle(client, channel, get, put) == 0
    assert state[worker.PATCH_NOTES_SEEN_STATE_KEY] == raw and channel.sent == []
    client.content = PatchArticleContent(None, "b" * 64)
    assert run_cycle(client, channel, get, put) == 1


def test_failed_update_send_does_not_advance_version_and_retries():
    latest = article(23, DAY)
    raw = json.dumps({"keys": [latest["id"]], "article_versions": {latest["url"]: "a" * 64}})
    state, get, put = make_state({worker.PATCH_NOTES_SEEN_STATE_KEY: raw})
    client = FakePatchClient([latest], content=PatchArticleContent(None, "b" * 64))
    with pytest.raises(RuntimeError):
        run_cycle(client, FakeChannel(fail=True), get, put)
    assert state[worker.PATCH_NOTES_SEEN_STATE_KEY] == raw
    assert run_cycle(client, FakeChannel(), get, put) == 1


@pytest.mark.parametrize("status", [400, 403])
def test_rejected_highlights_embed_falls_back_to_text_and_marks_article_seen(status):
    state, get, put = make_state({worker.PATCH_NOTES_SEEN_STATE_KEY: json.dumps({"keys": []})})
    client, channel = FakePatchClient([article(23, 60)]), FakeChannel(reject_image=status)
    assert run_cycle(client, channel, get, put) == 1
    assert channel.embeds == [None] and "Patch 26.23 Notes" in channel.sent[0]
    assert "patchNote.23" in seen_keys(state)


def test_transient_discord_error_does_not_fall_back_and_mark_article_seen():
    import discord

    state, get, put = make_state({worker.PATCH_NOTES_SEEN_STATE_KEY: json.dumps({"keys": []})})
    with pytest.raises(discord.HTTPException):
        run_cycle(FakePatchClient([article(23, 60)]), FakeChannel(reject_image=503), get, put)
    assert seen_keys(state) == []


def test_only_latest_article_is_rechecked_for_updates():
    latest, old = article(23, DAY), article(22, 15 * DAY)
    raw = json.dumps({"keys": [latest["id"], old["id"]],
                      "article_versions": {latest["url"]: "a" * 64, old["url"]: "b" * 64}})
    state, get, put = make_state({worker.PATCH_NOTES_SEEN_STATE_KEY: raw})
    client, channel = FakePatchClient([latest, old]), FakeChannel()
    assert run_cycle(client, channel, get, put) == 0 and channel.sent == []
    assert client.content_requests == [latest["url"]]
