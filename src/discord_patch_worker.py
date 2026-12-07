import asyncio
import time

import discord

from src.patch_notes_logic import (
    article_keys,
    dump_seen_state,
    format_patch_post,
    load_seen_state,
    select_new_articles,
)

PATCH_NOTES_SEEN_STATE_KEY = "patch_notes_seen"
PATCH_NOTES_LAST_CHECKED_STATE_KEY = "patch_notes_last_checked_at"
# Unseen articles older than this are never posted (downtime, state reset, CMS migration).
PATCH_NOTES_MAX_AGE_SECONDS = 7 * 24 * 3600
# Articles recorded on the first (silent) observation.
BASELINE_ARTICLE_COUNT = 10


async def get_last_checked_unix(db_get_state):
    raw = await asyncio.to_thread(db_get_state, PATCH_NOTES_LAST_CHECKED_STATE_KEY)
    try:
        return int(raw) if raw else 0
    except (TypeError, ValueError):
        return 0


async def send_patch_post(channel, article, image_url, log):
    """Post one article, with its highlights image when there is one. Returns True if the image went out.

    If Discord rejects the image (a 4xx such as a bad embed), the same post goes out as text
    with the link preview on. Rate limits and server errors are raised: the text would be
    refused the same way, and the article stays unseen so the next check retries it.
    """
    if image_url:
        try:
            await channel.send(
                format_patch_post(article, link_preview=False),
                embed=discord.Embed().set_image(url=image_url),
            )
            return True
        except discord.HTTPException as exc:
            status = getattr(exc, "status", None)
            if status == 429 or (isinstance(status, int) and status >= 500):
                raise
            log(f"[patch] Discord rejected the highlights image (HTTP {status}); posting text only: {article['title']}.")
    await channel.send(format_patch_post(article))
    return False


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
    """Fetch the patch-notes listing and post any new article. Returns the number posted.

    Raises when the listing can't be fetched/parsed or a Discord send fails, so the worker
    records an error (and the stall watchdog alerts if it keeps failing).
    """
    now_unix = int(now_unix if now_unix is not None else time.time())
    articles = await patch_client.fetch_articles()

    seen_keys = load_seen_state(await asyncio.to_thread(db_get_state, PATCH_NOTES_SEEN_STATE_KEY))
    if seen_keys is None:
        # First observation: record the current articles silently (no backlog post on deploy).
        baseline = articles[:BASELINE_ARTICLE_COUNT]
        keys = [key for article in reversed(baseline) for key in article_keys(article)]
        await asyncio.to_thread(db_set_state, PATCH_NOTES_SEEN_STATE_KEY, dump_seen_state(keys))
        await asyncio.to_thread(db_set_state, PATCH_NOTES_LAST_CHECKED_STATE_KEY, str(now_unix))
        latest = articles[0]["title"] if articles else "none"
        log(f"[patch] Baselined {len(baseline)} patch articles without posting (latest: {latest}).")
        return 0

    to_post = select_new_articles(articles, seen_keys, now_unix=now_unix, max_age_seconds=max_age_seconds)
    posted = 0
    for article in to_post:
        image_url = await patch_client.fetch_highlights_image(article["url"])
        with_image = await send_patch_post(channel, article, image_url, log)
        # Persist after each article so a later failure can't cause a repost.
        seen_keys.extend(article_keys(article))
        await asyncio.to_thread(db_set_state, PATCH_NOTES_SEEN_STATE_KEY, dump_seen_state(seen_keys))
        posted += 1
        log(f"[patch] Posted {article['title']} (highlights image: {'yes' if with_image else 'no'}).")

    await asyncio.to_thread(db_set_state, PATCH_NOTES_LAST_CHECKED_STATE_KEY, str(now_unix))
    if not posted:
        log(f"[patch] No new patch notes (latest: {articles[0]['title']}).")
    return posted
