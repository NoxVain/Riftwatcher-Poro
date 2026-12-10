"""`!championpool Name [role] [solo|flex] [months]`: one player's ranked champion pool card.

Read-only: the same indexed `player_match_stats` query as `!matchup`, a small champion-name query
and the player's LP history, so it needs no Riot requests. Portraits come from the recap worker's
champion emojis; the card goes out with names only for any portrait that isn't ready in time.
"""

import asyncio
import time
from datetime import datetime, timezone

import discord

from src.champion_pool import (
    MAX_POOL_ROWS,
    USAGE,
    build_champion_pool,
    build_champion_pool_view,
    format_champion_pool_sections,
    no_pool_text,
    parse_champion_pool_args,
    shown_rows,
)
from src.constants import CHAMPION_POOL_COMMAND
from src.discord_text import format_user_error, split_message_text
from src.player_analysis import ROLE_ARG_NAMES, analysis_start, resolve_tracked_player

# Time the card may spend looking up or uploading portraits; after that only cached ones are used.
PORTRAIT_BUDGET_SECONDS = 5


def _now():
    return datetime.now(timezone.utc)


async def _portraits(champion_icons, champion_ids, log):
    """{champion_id: emoji markup} for the champions with a portrait ready in time."""
    if champion_icons is None:
        return {}
    deadline = time.monotonic() + PORTRAIT_BUDGET_SECONDS
    icons = {}
    for champion_id in champion_ids:
        try:
            icon = await champion_icons.get(champion_id, cached_only=time.monotonic() >= deadline)
        except Exception as exc:
            # Portraits are an extra: the card still goes out with names.
            log(f"[championpool] Portrait lookup failed; using names: {type(exc).__name__}: {exc}")
            return icons
        if icon:
            icons[champion_id] = icon
    return icons


async def handle_champion_pool_commands(ctx):
    prefix = CHAMPION_POOL_COMMAND.casefold()
    if ctx.content_lower != prefix and not ctx.content_lower.startswith(f"{prefix} "):
        return False
    channel = ctx.message.channel
    raw = ctx.content[len(CHAMPION_POOL_COMMAND):].strip()
    if not raw:
        await channel.send(USAGE)
        return True
    if ctx.db_load_matchup_rows is None or ctx.db_load_champion_names is None:
        await channel.send("Champion pools need the database, which isn't configured.")
        return True

    try:
        try:
            name, queue, months, role = parse_champion_pool_args(raw)
        except ValueError as exc:
            await channel.send(str(exc))
            return True
        tracked = [(riot_id, puuid) for riot_id, puuid in await asyncio.to_thread(ctx.db_load_tracked_puuids) if puuid]
        match, error = resolve_tracked_player(name, tracked)
        if error:
            await channel.send(error)
            return True
        riot_id, puuid = match
        now = _now()
        since = analysis_start(now, months)
        rows = await asyncio.to_thread(ctx.db_load_matchup_rows, puuid, since, until=now)
        champion_names = await asyncio.to_thread(ctx.db_load_champion_names)
        lp_changes, lp_since = [], None
        if ctx.db_load_player_lp_changes is not None:
            try:
                lp_changes, lp_since = await asyncio.to_thread(ctx.db_load_player_lp_changes, riot_id, since, now)
            except Exception as exc:
                # LP is an extra: the card still goes out, with "no LP yet" on every row.
                ctx.log(f"[championpool] Could not read LP history; sending without LP: {type(exc).__name__}: {exc}")
        pool = build_champion_pool(
            riot_id=riot_id, rows=rows, champion_names=champion_names, queue=queue, months=months, role=role,
            lp_changes=lp_changes, lp_since=lp_since, since=since,
        )
    except Exception as exc:
        await channel.send(format_user_error("Champion pool lookup failed", exc, ctx.request_id_context.get()))
        ctx.log(f"[championpool] Lookup failed for {raw!r}: {type(exc).__name__}: {exc}")
        return True

    scope = f"queue={queue} months={months} role={ROLE_ARG_NAMES.get(role, 'all')}"
    if not pool.lines:
        await channel.send(no_pool_text(pool))
        ctx.log(f"[championpool] No champion with enough games for {riot_id}: games={pool.games} {scope}.")
        return True
    listed = [line.champion_id for line in pool.lines[:MAX_POOL_ROWS]]
    icons = await _portraits(getattr(ctx, "champion_icons", None), listed, ctx.log)
    sections = format_champion_pool_sections(pool, icons)
    try:
        await channel.send(view=build_champion_pool_view(sections))
    except discord.HTTPException as exc:
        ctx.log(f"[championpool] Discord rejected the champion pool card (HTTP {getattr(exc, 'status', '?')}); sending it as plain text.")
        for chunk in split_message_text("\n\n".join(sections)):
            await channel.send(chunk)
    shown = shown_rows(sections)
    ctx.log(
        f"[championpool] Sent pool for {riot_id}: games={pool.games} {scope} champions={pool.champions} "
        f"listed={len(pool.lines)} shown={shown} portraits={sum(1 for cid in listed[:shown] if cid in icons)}/{shown} "
        f"lp_games={sum(line.lp_games for line in pool.lines)}."
    )
    return True
