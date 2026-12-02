import asyncio
import time

import discord

from src.patch_notes_logic import (
    article_keys,
    dump_seen_state,
    format_patch_post,
    format_patch_update,
    load_article_versions,
    load_seen_state,
    select_new_articles,
)

PATCH_NOTES_SEEN_STATE_KEY = "patch_notes_seen"
PATCH_NOTES_LAST_CHECKED_STATE_KEY = "patch_notes_last_checked_at"
# Unseen articles older than this are never posted (downtime, state reset, CMS migration).
PATCH_NOTES_MAX_AGE_SECONDS = 7 * 24 * 3600
# Articles recorded on the first (silent) observation.
BASELINE_ARTICLE_COUNT = 10
POST_SPACING_SECONDS = 2.0


async def get_last_checked_unix(db_get_state):
    raw = await asyncio.to_thread(db_get_state, PATCH_NOTES_LAST_CHECKED_STATE_KEY)
    try:
        return int(raw) if raw else 0
    except (TypeError, ValueError):
        return 0


async def process_patch_notes_cycle(
    *,
    patch_client,
    channel,
    db_get_state,
    db_set_state,
    log,
    now_unix=None,
    max_age_seconds=PATCH_NOTES_MAX_AGE_SECONDS,
):
    """Post new articles with an overview, and text-only updates to the latest article.

    Raises when the listing can't be fetched/parsed or a Discord send fails, so the worker
    records an error (and the stall watchdog alerts if it keeps failing).
    """
    now_unix = int(now_unix if now_unix is not None else time.time())
    articles = await patch_client.fetch_articles()

    raw_state = await asyncio.to_thread(db_get_state, PATCH_NOTES_SEEN_STATE_KEY)
    seen_keys = load_seen_state(raw_state)
    versions = load_article_versions(raw_state)
    content_cache = {}

    async def read_content(article):
        url = article["url"]
        if url not in content_cache:
            content_cache[url] = await patch_client.fetch_article_content(url)
        return content_cache[url]

    async def save_seen():
        await asyncio.to_thread(db_set_state, PATCH_NOTES_SEEN_STATE_KEY, dump_seen_state(seen_keys, versions))

    if seen_keys is None:
        # First observation: record the current articles silently (no backlog post on deploy).
        baseline = articles[:BASELINE_ARTICLE_COUNT]
        seen_keys = [key for article in reversed(baseline) for key in article_keys(article)]
        if articles:
            content = await read_content(articles[0])
            if content:
                versions[articles[0]["url"]] = content.fingerprint
        await save_seen()
        await asyncio.to_thread(db_set_state, PATCH_NOTES_LAST_CHECKED_STATE_KEY, str(now_unix))
        latest = articles[0]["title"] if articles else "none"
        log(f"[patch] Baselined {len(baseline)} patch articles without posting (latest: {latest}).")
        return 0

    to_post = select_new_articles(articles, seen_keys, now_unix=now_unix, max_age_seconds=max_age_seconds)
    posted = 0
    for article in to_post:
        content = await read_content(article)
        image = content.highlights_image if content else None
        messages = format_patch_post(article)
        for index, message in enumerate(messages):
            if index > 0:
                await asyncio.sleep(POST_SPACING_SECONDS)
            if index == 0 and image:
                embed = discord.Embed().set_image(url=image)
                try:
                    await channel.send(message, embed=embed)
                except discord.HTTPException as exc:
                    if exc.status not in (400, 403):
                        raise
                    log(f"[patch] Highlights image rejected (HTTP {exc.status}); posting text only: {article['title']}.")
                    await channel.send(message)
            else:
                await channel.send(message)
        # Persist after each article so a later failure can't cause a repost.
        seen_keys.extend(article_keys(article))
        if content:
            versions[article["url"]] = content.fingerprint
        await save_seen()
        posted += 1
        log(
            f"[patch] Posted {article['title']} ({len(messages)} message(s), "
            f"highlights_image={bool(image)})."
        )

    # Only the current patch needs recurring page reads. Reuse a new article's
    # fetch above, and initialize old installations without announcing old edits.
    if articles and articles[0] not in to_post:
        latest = articles[0]
        content = await read_content(latest)
        if content:
            previous = versions.get(latest["url"])
            if previous and previous != content.fingerprint:
                await channel.send(format_patch_update(latest), suppress_embeds=True)
                posted += 1
                log(f"[patch] Posted hotfix/update for {latest['title']}.")
            elif previous is None:
                log(f"[patch] Initialized update tracking without posting: {latest['title']}.")
            if previous != content.fingerprint:
                versions[latest["url"]] = content.fingerprint
                await save_seen()

    await asyncio.to_thread(db_set_state, PATCH_NOTES_LAST_CHECKED_STATE_KEY, str(now_unix))
    if not posted:
        log(f"[patch] No new patch announcements (latest: {articles[0]['title'] if articles else 'none'}).")
    return posted
