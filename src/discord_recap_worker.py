import asyncio
import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import aiohttp
import discord
import requests

from src.arena_static import load_arena_display_names
from src.constants import DISCORD_MESSAGE_LIMIT
from src.champion_icons import (
    CHAMPION_DISPLAY_STATE_KEY,
    DEFAULT_CHAMPION_DISPLAY_MODE,
    RECAP_LOOKUP_BUDGET_SECONDS,
    format_champion_display,
    parse_champion_display_mode,
)
from src.discord_text import (
    ARENA_QUEUE_IDS,
    get_arena_placement,
    get_arena_subteam_id,
    format_recap_player_line,
    format_streak_callout,
    parse_streak_tts_enabled,
    match_recap_state_key,
    streak_callout_state_key,
    streak_tts_enabled_state_key,
)
from src.match_stats import STATS_VERSION, STATS_VERSION_KEY, extract_player_match_rows
from src.recap_cards import (
    RESULT_ACCENTS,
    CardMatch,
    CardPlayer,
    build_card_messages,
    format_card_header,
    match_result,
)
from src.recap_lp import (
    LP_EDIT_LOCK,
    QUEUE_TYPE_BY_QUEUE_ID,
    add_lp_to_content,
    edit_recap_with_lp,
    format_lp_summary,
    register_pending_recap,
    take_lp_event_for_game,
)
from src.records import RECORD_QUEUE_IDS, detect_record_breaks, format_record_break, load_record_book
from src.report_logic import derive_primary_role, get_match_duration_seconds, get_match_end_unix_seconds, get_mode_bucket, is_remake_match
from src.teammate_alert import find_teammate_alerts, format_teammate_alert


async def _attach_stored_lp(
    player_line, *, riot_id, match_id, queue_type, won, end_ts, db_get_state, db_set_state, lp_waiting, log
):
    heading = player_line.split("\n", 1)[0]
    try:
        event = await take_lp_event_for_game(
            db_get_state=db_get_state,
            db_set_state=db_set_state,
            riot_id=riot_id,
            queue_type=queue_type,
            won=won,
            end_ts=end_ts,
            now=time.time(),
        )
    except Exception as exc:
        log(f"[recap] Could not read LP state for {riot_id}: {exc}")
        return player_line
    if event is not None:
        return add_lp_to_content(player_line, heading, format_lp_summary(event)) or player_line
    # The rank worker hasn't seen this game yet; it edits the posted recap when it does.
    lp_waiting.append(
        {
            "riot_id": riot_id,
            "pending": {
                "match_id": match_id,
                "queue_type": queue_type,
                "won": won,
                "end_ts": end_ts,
                "heading": heading,
            },
        }
    )
    return player_line


# Group records and personal bests are optional enrichment: past this, the recap goes out without them.
RECORD_CHECK_TIMEOUT_SECONDS = 10


async def _find_record_breaks(
    record_matches, *, db_iter_record_rows, db_upsert_player_match_stats, db_get_state, log
):
    """Group records and personal bests set by this batch's ranked games: {(match_id, riot_id): [RecordBreak]}.

    Compares against every stored ranked game that ended before the batch, then stores
    the batch's rows, so the next recap compares against these games too (the stats
    sync would only add them on its next pass). Skipped while the stats table rebuilds
    for a new STATS_VERSION, when new columns are only partly filled. Never raises.
    """
    if not record_matches:
        return {}
    record_matches = sorted(record_matches, key=lambda entry: entry[0])
    before = datetime.fromtimestamp(record_matches[0][0], tz=timezone.utc)
    match_ids = [match_id for _end_ts, match_id, _rows in record_matches]

    def check():
        book = load_record_book(db_iter_record_rows, before=before, exclude_match_ids=match_ids)
        stored_games = book.games
        breaks = detect_record_breaks(book, [(match_id, rows) for _end_ts, match_id, rows in record_matches])
        return stored_games, breaks

    breaks = {}
    try:
        built_version = db_get_state(STATS_VERSION_KEY)
        if built_version != str(STATS_VERSION):
            raise RuntimeError(f"player_match_stats is rebuilding (built v{built_version}, need v{STATS_VERSION})")
        stored_games, breaks = await asyncio.wait_for(asyncio.to_thread(check), timeout=RECORD_CHECK_TIMEOUT_SECONDS)
        found = [record for records in breaks.values() for record in records]
        group = [record for record in found if not record.personal]
        personal = [record for record in found if record.personal]

        def details(records):
            text = ", ".join(
                f"{record.category.key} {record.riot_id} {record.value:g} (was {record.previous.value:g})"
                for record in records
            )
            return f" ({text})" if text else ""

        log(
            f"[records] Checked {len(record_matches)} ranked match(es) against {stored_games} stored games: "
            f"new_records={len(group)}{details(group)} personal_bests={len(personal)}{details(personal)}."
        )
    except Exception as exc:
        log(f"[records] Record check skipped; recap posts without it: {type(exc).__name__}: {exc}")
    rows = [row for _end_ts, _match_id, match_rows in record_matches for row in match_rows]
    if rows and db_upsert_player_match_stats is not None:
        try:
            await asyncio.to_thread(db_upsert_player_match_stats, rows)
        except Exception as exc:
            log(f"[records] Could not store recap games in player_match_stats; the stats sync adds them later: {exc}")
    return breaks


@dataclass
class _SentBatch:
    """One card message as posted: the card itself, or its plain-text fallback messages."""

    messages: list
    waiting: list
    as_card: bool
    match_ids: list


# Recaps Discord refuses with a rate limit or server error wait here ({match_id: first refusal, unix
# seconds}) and are re-posted on later cycles, until they go out or this long has passed.
RECAP_RETRY_STATE_KEY = "recap_retry_queue"
RECAP_RETRY_MAX_AGE_SECONDS = 3 * 3600


def is_transient_discord_error(exc):
    """A refusal worth retrying: rate limited (429), a Discord server error (5xx), or no connection.

    Anything else (a 400 for a bad card, a 403 for missing permissions) would fail the same way again.
    """
    if isinstance(exc, discord.HTTPException):
        status = getattr(exc, "status", None)
        return status == 429 or (isinstance(status, int) and status >= 500)
    return isinstance(exc, (aiohttp.ClientError, asyncio.TimeoutError))


async def _save_held_back(db_set_state, *, retrying, held_ids, failed_match_ids, now):
    """Store what's still held back: refused this cycle, or held from before and not fetchable this time.

    Held-back matches that were fetched but produced no recap (a remake, no tracked player left) drop out.
    """
    still_held = {match_id: retrying.get(match_id, now) for match_id in held_ids}
    still_held.update({match_id: at for match_id, at in retrying.items() if match_id in failed_match_ids})
    if still_held != retrying:
        await asyncio.to_thread(db_set_state, RECAP_RETRY_STATE_KEY, json.dumps(still_held))


def _load_retry_queue(db_get_state, log):
    try:
        raw = db_get_state(RECAP_RETRY_STATE_KEY)
        queue = json.loads(raw) if raw else {}
        return {str(match_id): float(at) for match_id, at in queue.items()}
    except Exception as exc:
        log(f"[recap] Could not read held-back recaps; continuing without them: {type(exc).__name__}: {exc}")
        return {}


async def _send_recap_card(channel, card_message, section_separator, log):
    """Send one card; if Discord rejects it, send the same recap as plain text.

    The recap cursor is saved before sending, so a failure here can't make the bot
    re-post or retry this batch forever; the fallback keeps the recap from being lost.
    A rate limit or server error is raised instead: the plain text would be refused the
    same way, and the caller holds the recap back for the next cycle.
    """
    try:
        sent = await channel.send(view=card_message.view)
        return _SentBatch([sent], card_message.waiting, as_card=True, match_ids=card_message.match_ids)
    except discord.HTTPException as exc:
        if is_transient_discord_error(exc):
            raise
        log(f"[recap] Discord rejected the recap card (HTTP {getattr(exc, 'status', '?')}); sending it as plain text.")
    sent_messages = []
    for text in _pack_sections_into_messages(card_message.text_sections, section_separator):
        sent_messages.append(await channel.send(text))
    return _SentBatch(sent_messages, card_message.waiting, as_card=False, match_ids=card_message.match_ids)


async def _latest_message(channel, message):
    # Re-fetch so an LP edit doesn't overwrite another player's edit made in between.
    fetch_message = getattr(channel, "fetch_message", None)
    return await fetch_message(message.id) if fetch_message is not None else message


async def _register_lp_waiting(sent_batches, channel, *, db_get_state, db_set_state, log):
    for batch in sent_batches:
        for waiting in batch.waiting:
            riot_id = waiting["riot_id"]
            pending = dict(waiting["pending"])
            if batch.as_card:
                message = batch.messages[0]
            else:
                # Plain-text fallback: find the one message holding this player's heading.
                pending.pop("component_id", None)
                marker = f"{pending['heading']}\n"
                holders = [
                    message for message in batch.messages
                    if message is not None and (message.content or "").count(marker) == 1
                ]
                # Ambiguous (same player/champion/result twice): leave without LP.
                message = holders[0] if len(holders) == 1 else None
            if message is None:
                continue
            try:
                event = await register_pending_recap(
                    db_get_state=db_get_state,
                    db_set_state=db_set_state,
                    riot_id=riot_id,
                    pending=dict(pending, message_id=message.id),
                    now=time.time(),
                )
                if event is not None:
                    async with LP_EDIT_LOCK:
                        latest = await _latest_message(channel, message)
                        await edit_recap_with_lp(
                            latest,
                            pending["heading"],
                            format_lp_summary(event),
                            component_id=pending.get("component_id"),
                        )
            except Exception as exc:
                log(f"[recap] Could not track LP for {riot_id} ({pending['match_id']}): {exc}")


async def get_ranked_streak_info(riot_client, puuid, recent_ids, max_matches=20):
    streak_result = None
    streak_count = 0
    for match_id in recent_ids[:max(1, max_matches)]:
        match_info = await riot_client.fetch_match_info(match_id)
        if is_remake_match(match_info):
            continue
        queue_id = int(match_info.get("info", {}).get("queueId", -1))
        if get_mode_bucket(queue_id) is None:
            continue
        participant = riot_client.get_participant(match_info, puuid)
        if participant is None:
            continue
        won = bool(participant.get("win"))
        if streak_result is None:
            streak_result = won
            streak_count = 1
            continue
        if won == streak_result:
            streak_count += 1
            continue
        break
    if streak_result is None:
        return 0, None
    return streak_count, streak_result


def _split_large_section(section, max_len=DISCORD_MESSAGE_LIMIT):
    chunks = []
    lines = section.split("\n\n")
    current_chunk = []
    current_len = 0
    for line in lines:
        if len(line) > max_len:
            sublines = line.split("\n")
            for subline in sublines:
                if len(subline) > max_len:
                    sub_chunks = [subline[i:i+max_len] for i in range(0, len(subline), max_len)]
                    for sc in sub_chunks:
                        if current_chunk:
                            chunks.append("\n".join(current_chunk))
                            current_chunk = []
                            current_len = 0
                        chunks.append(sc)
                else:
                    if current_len + len(subline) + 1 > max_len:
                        if current_chunk:
                            chunks.append("\n".join(current_chunk))
                        current_chunk = [subline]
                        current_len = len(subline)
                    else:
                        current_chunk.append(subline)
                        current_len += len(subline) + 1
            continue

        if current_len + len(line) + 2 > max_len:
            if current_chunk:
                chunks.append("\n\n".join(current_chunk))
            current_chunk = [line]
            current_len = len(line)
        else:
            current_chunk.append(line)
            current_len += len(line) + (2 if len(current_chunk) > 1 else 0)
            
    if current_chunk:
        chunks.append("\n\n".join(current_chunk))
    return chunks


def _pack_sections_into_messages(sections, separator, max_len=DISCORD_MESSAGE_LIMIT):
    messages = []
    current = []
    for section in sections:
        candidate = separator.join(current + [section]) if current else section
        if len(candidate) <= max_len:
            current.append(section)
        elif current:
            messages.append(separator.join(current))
            if len(section) > max_len:
                section_chunks = _split_large_section(section, max_len)
                current = [section_chunks[-1]]
                for chunk in section_chunks[:-1]:
                    messages.append(chunk)
            else:
                current = [section]
        else:
            section_chunks = _split_large_section(section, max_len)
            current = [section_chunks[-1]]
            for chunk in section_chunks[:-1]:
                messages.append(chunk)
    if current:
        messages.append(separator.join(current))
    return messages


def _recap_participant_sort_key(queue_id, row):
    riot_id, participant = row
    if queue_id in ARENA_QUEUE_IDS:
        placement = get_arena_placement(participant)
        subteam_id = get_arena_subteam_id(participant)
        safe_placement = placement if placement is not None else 99
        safe_subteam_id = subteam_id if isinstance(subteam_id, int) else 99
        return (safe_placement, safe_subteam_id, riot_id.casefold())
    return (riot_id.casefold(),)


async def process_recap_cycle(
    *,
    friends,
    riot_client,
    poro_service,
    match_recap_channel_id,
    channel,
    db_get_state,
    db_set_state,
    db_upsert_daily_stats,
    edit_last_report_message,
    edit_last_weekly_report_message=None,
    champion_icons=None,
    db_iter_record_rows=None,
    db_upsert_player_match_stats=None,
    log,
):
    recap_split_spacing_seconds = 3.0
    recap_section_separator = "\n\n---\n\n"
    puuid_by_riot_id = {}
    recent_ids_by_riot_id = {}
    matches_to_report = set()
    pending_latest_match_id_by_riot = {}
    pending_new_match_ids_by_riot = {}
    checked_players = 0
    players_with_recent_ids = 0
    initialized_players = 0
    players_with_new_ids = 0
    for riot_id in friends:
        try:
            checked_players += 1
            puuid = await riot_client.fetch_puuid(riot_id)
            puuid_by_riot_id[riot_id] = puuid
            recent_ids = await riot_client.fetch_recent_match_ids(puuid, count=20, riot_id=riot_id)
            recent_ids_by_riot_id[riot_id] = recent_ids
            if not recent_ids:
                continue

            players_with_recent_ids += 1
            state_key = match_recap_state_key(riot_id)
            last_announced = await asyncio.to_thread(db_get_state, state_key)
            latest_match_id = recent_ids[0]
            if not last_announced:
                await asyncio.to_thread(db_set_state, state_key, latest_match_id)
                initialized_players += 1
                continue

            new_match_ids = poro_service.get_new_match_ids(recent_ids, last_announced)
            if new_match_ids:
                matches_to_report.update(new_match_ids)
                pending_latest_match_id_by_riot[riot_id] = latest_match_id
                pending_new_match_ids_by_riot[riot_id] = set(new_match_ids)
                players_with_new_ids += 1
        except requests.RequestException as exc:
            log(f"[recap] Failed while checking {riot_id}: {exc}")

    # Recaps Discord refused on an earlier cycle go out again with this one.
    held_back_before = await asyncio.to_thread(_load_retry_queue, db_get_state, log)
    now = time.time()
    retrying = {}
    for match_id, first_refused in sorted(held_back_before.items()):
        if now - first_refused > RECAP_RETRY_MAX_AGE_SECONDS:
            log(
                f"[recap] Gave up re-posting {match_id}: Discord kept refusing it for "
                f"{RECAP_RETRY_MAX_AGE_SECONDS // 3600} hours."
            )
        else:
            retrying[match_id] = first_refused
            matches_to_report.add(match_id)
    if len(retrying) != len(held_back_before):
        await asyncio.to_thread(db_set_state, RECAP_RETRY_STATE_KEY, json.dumps(retrying))

    if not matches_to_report:
        log(
            "[recap] No new matches to post: "
            f"checked_players={checked_players} players_with_recent_ids={players_with_recent_ids} "
            f"initialized_players={initialized_players} players_with_new_ids={players_with_new_ids}."
        )
        return

    puuid_to_riot_id = {puuid: riot_id for riot_id, puuid in puuid_by_riot_id.items()}
    # A tracked player whose PUUID didn't resolve this cycle would look like a random
    # teammate, so teammate alerts wait for a cycle where every PUUID resolved.
    unresolved_players = len(set(friends) - set(puuid_by_riot_id))
    if unresolved_players:
        log(f"[recap] Skipping teammate alerts this cycle: {unresolved_players} tracked player(s) unresolved.")
    alert_lines_by_match = {}
    match_entries = []
    # (end_ts, match_id, stats rows with riot_id) for ranked games: checked for group records.
    record_matches = []
    failed_match_ids = set()
    skipped_no_tracked_participants = 0
    skipped_remakes = 0
    for match_id in matches_to_report:
        try:
            match_info = await riot_client.fetch_match_info(match_id)
        except requests.RequestException as exc:
            failed_match_ids.add(match_id)
            log(f"[recap] Failed fetching match {match_id}: {exc}")
            continue

        participants = match_info.get("info", {}).get("participants", [])
        tracked_participants = []
        for participant in participants:
            riot_id = puuid_to_riot_id.get(participant.get("puuid"))
            if riot_id:
                tracked_participants.append((riot_id, participant))
        if not tracked_participants:
            skipped_no_tracked_participants += 1
            continue

        end_ts = get_match_end_unix_seconds(match_info)
        queue_id = int(match_info.get("info", {}).get("queueId", -1))
        if is_remake_match(match_info):
            skipped_remakes += 1
            continue
        duration_seconds = get_match_duration_seconds(match_info)
        match_entries.append((end_ts, match_id, queue_id, duration_seconds, tracked_participants))
        alerts = [] if unresolved_players else find_teammate_alerts(match_info, set(puuid_to_riot_id))
        if alerts:
            alert_lines_by_match[match_id] = [format_teammate_alert(alert) for alert in alerts]
            log(
                f"[recap] Teammate alert for {match_id}: "
                + ", ".join(f"{alert.role} {alert.champion} -{alert.gold_behind}g" for alert in alerts)
                + "."
            )
        if queue_id in RECORD_QUEUE_IDS and db_iter_record_rows is not None:
            stats_rows = extract_player_match_rows(match_info, set(puuid_to_riot_id))
            for row in stats_rows:
                row["riot_id"] = puuid_to_riot_id[row["puuid"]]
            if stats_rows:
                record_matches.append((end_ts, match_id, stats_rows))

    log(
        "[recap] Match scan summary: "
        f"candidate_matches={len(matches_to_report)} prepared_matches={len(match_entries)} "
        f"failed_fetches={len(failed_match_ids)} skipped_no_tracked={skipped_no_tracked_participants} "
        f"skipped_remakes={skipped_remakes} held_back_retries={len(retrying)}."
    )

    match_entries.sort(key=lambda row: row[0])
    record_breaks = await _find_record_breaks(
        record_matches,
        db_iter_record_rows=db_iter_record_rows,
        db_upsert_player_match_stats=db_upsert_player_match_stats,
        db_get_state=db_get_state,
        log=log,
    )
    champion_display_mode = DEFAULT_CHAMPION_DISPLAY_MODE
    if champion_icons is not None:
        try:
            champion_display_mode = parse_champion_display_mode(
                await asyncio.to_thread(db_get_state, CHAMPION_DISPLAY_STATE_KEY)
            )
        except Exception as exc:
            log(f"[recap] Could not read champion display setting: {exc}")
    icon_lookup_deadline = time.monotonic() + RECAP_LOOKUP_BUDGET_SECONDS
    lp_waiting = []
    card_matches = []
    arena_display_names = None
    for end_ts, match_id, queue_id, duration_seconds, tracked_participants in match_entries:
        participants = [participant for _riot_id, participant in tracked_participants]
        result = match_result(queue_id, participants)
        header = format_card_header(queue_id, duration_seconds, result)
        card_players = []
        if queue_id in ARENA_QUEUE_IDS and arena_display_names is None:
            arena_display_names = await asyncio.to_thread(load_arena_display_names)
        augment_names = (arena_display_names or {}).get("augment_names", {})
        item_names = (arena_display_names or {}).get("item_names", {})
        ordered_participants = sorted(tracked_participants, key=lambda row: _recap_participant_sort_key(queue_id, row))
        for riot_id, participant in ordered_participants:
            champion_icon = None
            if champion_icons is not None and champion_display_mode != "name":
                champion_icon = await champion_icons.get(
                    participant.get("championId"),
                    cached_only=time.monotonic() >= icon_lookup_deadline,
                )
            player_line = format_recap_player_line(
                riot_id,
                participant,
                duration_seconds,
                queue_id=queue_id,
                augment_names=augment_names,
                item_names=item_names,
                champion_display=format_champion_display(
                    participant.get("championName", "Unknown"), champion_display_mode, champion_icon
                ),
                show_result=result == "Mixed results",
            )
            waiting_before = len(lp_waiting)
            lp_queue_type = QUEUE_TYPE_BY_QUEUE_ID.get(queue_id)
            if lp_queue_type is not None:
                player_line = await _attach_stored_lp(
                    player_line,
                    riot_id=riot_id,
                    match_id=match_id,
                    queue_type=lp_queue_type,
                    won=bool(participant.get("win")),
                    end_ts=end_ts,
                    db_get_state=db_get_state,
                    db_set_state=db_set_state,
                    lp_waiting=lp_waiting,
                    log=log,
                )
            # One line per record after the stats, group records first, then small personal-best
            # lines; LP edits only touch the heading line.
            for record_break in record_breaks.get((match_id, riot_id), []):
                player_line += f"\n{format_record_break(record_break)}"
            # _attach_stored_lp queued this player if LP will be edited in later.
            pending = lp_waiting[-1]["pending"] if len(lp_waiting) > waiting_before else None
            card_players.append(CardPlayer(riot_id, player_line, pending))
        # Teammate alerts go once per team at the bottom of the card, never under each duo partner.
        if match_id in alert_lines_by_match and card_players:
            card_players[-1].text += "\n\n" + "\n".join(alert_lines_by_match[match_id])
        card_matches.append(
            CardMatch(
                header=header,
                accent=RESULT_ACCENTS[result],
                players=card_players,
                match_id=match_id,
            )
        )
        log(f"[recap] Prepared new match recap for {match_id} in channel {match_recap_channel_id}.")

    card_messages = build_card_messages(card_matches)

    for riot_id, latest_match_id in pending_latest_match_id_by_riot.items():
        failed_for_player = False
        for match_id in pending_new_match_ids_by_riot.get(riot_id, set()):
            if match_id in failed_match_ids:
                failed_for_player = True
                break
        if failed_for_player:
            log(
                f"[recap] Keeping previous recap state for {riot_id}; "
                "will retry due to fetch failures in this cycle."
            )
            continue
        state_key = match_recap_state_key(riot_id)
        await asyncio.to_thread(db_set_state, state_key, latest_match_id)

    affected_riot_ids = set()
    for _end_ts, _match_id, _queue_id, _duration_seconds, tracked_participants in match_entries:
        for riot_id, _participant in tracked_participants:
            affected_riot_ids.add(riot_id)
    if not affected_riot_ids:
        await _save_held_back(
            db_set_state, retrying=retrying, held_ids=[], failed_match_ids=failed_match_ids, now=now
        )
        return

    streak_sections = []
    pending_streak_state_updates = []
    for riot_id in sorted(affected_riot_ids, key=str.casefold):
        puuid = puuid_by_riot_id.get(riot_id)
        recent_ids = recent_ids_by_riot_id.get(riot_id, [])
        if puuid is None or not recent_ids:
            continue
        try:
            streak_count, is_win_streak = await get_ranked_streak_info(riot_client, puuid, recent_ids)
            state_key = streak_callout_state_key(riot_id)
            if streak_count < 3 or is_win_streak is None:
                await asyncio.to_thread(db_set_state, state_key, "none")
                continue

            streak_token = f"{'W' if is_win_streak else 'L'}:{streak_count}"
            last_token = await asyncio.to_thread(db_get_state, state_key)
            if last_token == streak_token:
                continue
            streak_sections.append(format_streak_callout(riot_id, streak_count, is_win_streak))
            pending_streak_state_updates.append((state_key, streak_token, riot_id))
        except requests.RequestException as exc:
            log(f"[recap] Could not build streak callout for {riot_id}: {exc}")
        except Exception as exc:
            log(f"[recap] Streak callout skipped for {riot_id}: {exc}")

    sent_batches = []
    held_back = []
    refusal = None
    for index, card_message in enumerate(card_messages):
        if refusal is not None:
            # Discord already refused this cycle; don't keep hitting it with the rest.
            held_back.append(card_message)
            continue
        try:
            sent_batches.append(await _send_recap_card(channel, card_message, recap_section_separator, log))
        except Exception as exc:
            if not is_transient_discord_error(exc):
                raise
            refusal = f"HTTP {exc.status}" if isinstance(exc, discord.HTTPException) else type(exc).__name__
            held_back.append(card_message)
            continue
        if index < len(card_messages) - 1:
            await asyncio.sleep(recap_split_spacing_seconds)

    posted_ids = {match_id for batch in sent_batches for match_id in batch.match_ids}
    # A match split over two messages counts as posted once any part went out, so a retry can't repeat it.
    held_ids = list(dict.fromkeys(
        match_id for message in held_back for match_id in message.match_ids if match_id not in posted_ids
    ))
    if sent_batches:
        log(
            f"[recap] Posted recap batch in channel {match_recap_channel_id}: "
            f"matches={len(posted_ids)} messages={len(sent_batches)}."
        )
    reposted = [match_id for match_id in retrying if match_id in posted_ids]
    if reposted:
        log(f"[recap] Re-posted {len(reposted)} held-back recap(s): {', '.join(reposted)}.")
    if held_ids:
        log(
            f"[recap] Discord refused the recap ({refusal}); holding back {len(held_ids)} match(es) "
            f"for the next cycle: {', '.join(held_ids)}."
        )
    await _save_held_back(
        db_set_state, retrying=retrying, held_ids=held_ids, failed_match_ids=failed_match_ids, now=now
    )

    # A streak callout waits for its player's held-back recap, which works it out again.
    held_set = set(held_ids)
    held_riot_ids = {
        riot_id
        for _end_ts, match_id, _queue_id, _duration_seconds, tracked_participants in match_entries
        if match_id in held_set
        for riot_id, _participant in tracked_participants
    }
    if held_riot_ids:
        kept = [
            (section, update) for section, update in zip(streak_sections, pending_streak_state_updates)
            if update[2] not in held_riot_ids
        ]
        streak_sections = [section for section, _update in kept]
        pending_streak_state_updates = [update for _section, update in kept]
    if lp_waiting:
        await _register_lp_waiting(
            sent_batches, channel, db_get_state=db_get_state, db_set_state=db_set_state, log=log
        )

    streak_tts_enabled = True
    try:
        raw_tts_state = await asyncio.to_thread(db_get_state, streak_tts_enabled_state_key())
        streak_tts_enabled = parse_streak_tts_enabled(raw_tts_state, default=True)
    except Exception as exc:
        log(f"[recap] Could not read streak TTS setting: {exc}")

    for streak_message in streak_sections:
        await channel.send(streak_message, tts=streak_tts_enabled)
    if streak_sections:
        log(
            f"[recap] Posted streak callout batch in channel {match_recap_channel_id}: "
            f"streaks={len(streak_sections)} tts={str(streak_tts_enabled).lower()}."
        )
    for state_key, streak_token, riot_id in pending_streak_state_updates:
        await asyncio.to_thread(db_set_state, state_key, streak_token)
        log(f"[recap] Posted streak callout for {riot_id} ({streak_token}).")


    try:
        cycle_key = poro_service.get_cycle_key()

        for riot_id in sorted(affected_riot_ids, key=str.casefold):
            mode_records, performance_totals = await riot_client.get_today_mode_records(riot_id)
            primary_role = derive_primary_role(performance_totals)
            await asyncio.to_thread(
                db_upsert_daily_stats,
                cycle_key,
                riot_id,
                mode_records,
                performance_totals,
                primary_role,
            )

        await edit_last_report_message()
        if edit_last_weekly_report_message is not None:
            await edit_last_weekly_report_message()
        log(
            f"[recap] Synced daily report after posting new match recap(s). "
            f"affected_players={len(affected_riot_ids)}"
        )
    except Exception as exc:
        log(f"[recap] Failed to sync daily report after recap: {exc}")
