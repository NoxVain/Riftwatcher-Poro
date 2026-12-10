"""`!championpool`: argument parsing, the pool, the card and its size limit, and the command."""

import asyncio
import contextvars
from datetime import datetime, timedelta, timezone

import pytest

from src.champion_pool import (
    CARD_TEXT_LIMIT,
    MAX_POOL_ROWS,
    MIN_CHAMPION_GAMES,
    MONTHS_ERROR,
    USAGE,
    build_champion_pool,
    format_champion_pool_sections,
    format_champion_row,
    no_pool_text,
    parse_champion_pool_args,
    shown_rows,
)
from src.discord_command_handlers import handle_incoming_message
from tests.test_matchup import FakeChannel, FakeMessage

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
TRACKED = [("NoxVain#EUW", "nox"), ("Not a snake#EUW", "snake")]
YORICK, ZYRA, LUX, VEIGAR, NUNU = 83, 143, 99, 45, 20
NAMES = {YORICK: "Yorick", ZYRA: "Zyra", LUX: "Lux", VEIGAR: "Veigar", NUNU: "Nunu"}
GAME_IDS = iter(range(1, 100_000))


def game(*, champion=YORICK, win=True, queue=420, role="TOP", kills=4, deaths=6, assists=4, cs=219, minutes=30,
         damage=25_950, kp=0.25, gold=-300, ended=None):
    return {
        "match_id": f"EUW1_{next(GAME_IDS)}", "game_end_at": ended, "queue_id": queue, "champion_id": champion,
        "team_position": role, "win": win, "kills": kills, "deaths": deaths, "assists": assists, "cs": cs,
        "duration_seconds": minutes * 60, "damage_share": 0.2, "kill_participation": kp,
        "opponent_champion_id": 1, "opponent_gold_diff": gold, "damage_to_champions": damage,
    }


def games(count, wins, **kwargs):
    return [game(win=index < wins, **kwargs) for index in range(count)]


def sample_rows():
    return (
        games(6, 4)                                                     # Yorick top, 67%
        + games(5, 3, champion=ZYRA, role="UTILITY", cs=45, gold=10)    # Zyra support
        + games(1, 1, champion=ZYRA, role="MIDDLE", cs=45, gold=10)     # one Zyra mid game
        + games(4, 1, champion=LUX, role="UTILITY")
        + games(2, 2, champion=VEIGAR, role="MIDDLE")                   # under 3 games: not listed
        + games(5, 5, champion=VEIGAR, queue=440, role="MIDDLE")        # Flex
        + games(3, 3, queue=450)                                        # ARAM is never counted
    )


def pool_for(rows, *, queue="solo", role=None, months=12, **kwargs):
    return build_champion_pool(riot_id="NoxVain#EUW", rows=rows, champion_names=NAMES, queue=queue, months=months,
                               role=role, **kwargs)


# --- Arguments ------------------------------------------------------------------------


def test_parse_defaults_to_solo_duo_every_role_and_twelve_months():
    assert parse_champion_pool_args("NoxVain") == ("NoxVain", "solo", 12, None)
    assert parse_champion_pool_args("NoxVain mid flex 6") == ("NoxVain", "flex", 6, "MIDDLE")
    assert parse_champion_pool_args("noxvain 3 support solo") == ("noxvain", "solo", 3, "UTILITY")
    assert parse_champion_pool_args("Not a snake jungle") == ("Not a snake", "solo", 12, "JUNGLE")
    # A name on its own is never taken for an option.
    assert parse_champion_pool_args("flex") == ("flex", "solo", 12, None)


@pytest.mark.parametrize("raw, message", [
    ("NoxVain 13", MONTHS_ERROR),
    ("NoxVain 2.5", MONTHS_ERROR),
    ("NoxVain top mid", "Use one role, one queue and one month count, like `!championpool Name mid flex 6`."),
])
def test_parse_errors(raw, message):
    with pytest.raises(ValueError) as error:
        parse_champion_pool_args(raw)
    assert str(error.value) == message


# --- The pool --------------------------------------------------------------------------


def test_pool_lists_solo_duo_champions_with_three_or_more_games_most_played_first():
    pool = pool_for(sample_rows())
    assert MIN_CHAMPION_GAMES == 3
    assert [(line.champion, line.games, line.wins) for line in pool.lines] == [("Yorick", 6, 4), ("Zyra", 6, 4), ("Lux", 4, 1)]
    # The header counts every Solo/Duo game, Veigar's two included.
    assert (pool.games, pool.champions) == (18, 4)


def test_role_is_the_most_played_one_and_a_role_filter_narrows_the_games():
    pool = pool_for(sample_rows())
    assert [line.role for line in pool.lines] == ["TOP", "UTILITY", "UTILITY"]
    pool = pool_for(sample_rows(), role="UTILITY")
    assert [(line.champion, line.games) for line in pool.lines] == [("Zyra", 5), ("Lux", 4)]


def test_flex_counts_only_flex_games():
    pool = pool_for(sample_rows(), queue="flex")
    assert [(line.champion, line.games, line.wins) for line in pool.lines] == [("Veigar", 5, 5)]


def test_stats_per_champion():
    line = pool_for(games(3, 2, kills=4, deaths=6, assists=4, cs=219, minutes=30, damage=25_950, kp=0.25, gold=-300)
                    + [game(kills=4, deaths=6, assists=4, cs=219, minutes=30, damage=25_950, kp=None, gold=None)]).lines[0]
    assert (line.kills, line.deaths, line.assists) == (4, 6, 4)
    assert line.cs_per_min == pytest.approx(7.3)
    assert line.damage_per_min == pytest.approx(865)
    # Missing values are left out of the averages, not counted as zero.
    assert line.kill_participation == pytest.approx(0.25)
    assert line.gold_diff == pytest.approx(-300)


def test_lp_is_paired_with_the_champions_games():
    rows, changes = [], []
    for index, (champion, win, delta) in enumerate([(YORICK, True, 21), (YORICK, False, -17), (ZYRA, True, 25),
                                                    (YORICK, True, 20), (ZYRA, True, 22), (ZYRA, False, -18)]):
        ended = NOW - timedelta(days=5, hours=index)
        rows.append(game(champion=champion, win=win, ended=ended))
        changes.append({"queue_type": "RANKED_SOLO_5X5", "won": win, "observed_at": ended + timedelta(minutes=3),
                        "lp_delta": delta})
    rows.append(game(champion=ZYRA, win=True, ended=NOW - timedelta(days=90)))  # before LP history
    pool = pool_for(rows, lp_changes=changes)
    assert [(line.champion, line.lp_net, line.lp_games, line.games) for line in pool.lines] == [
        ("Zyra", 29, 3, 4), ("Yorick", 24, 3, 3),
    ]


# --- The card --------------------------------------------------------------------------


def test_row_has_two_lines_like_the_mockup():
    line = pool_for(games(69, 41, cs=219, minutes=30, damage=25_950, kp=0.254, gold=-256)).lines[0]
    line.lp_net, line.lp_games = 299, 40
    assert format_champion_row(line, "<:Yorick:1>") == (
        "<:Yorick:1> **Yorick** · Top · 69 games · **59%** WR · **+299 LP**\n"
        "-# 4.0 / 6.0 / 4.0 (1.3) · 7.3 CS/m · −0.3k GD · 865 DPM · 25% KP"
    )
    line.lp_net = -99
    assert "**−99 LP**" in format_champion_row(line)
    line.lp_games = 0
    assert format_champion_row(line).splitlines()[0] == "**Yorick** · Top · 69 games · **59%** WR · no LP yet"


def test_card_sections_header_rows_and_footer():
    pool = pool_for(sample_rows(), since=NOW - timedelta(days=365), lp_since=datetime(2026, 10, 26, tzinfo=timezone.utc))
    header, rows, footer = format_champion_pool_sections(pool, {YORICK: "<:Yorick:1>"})
    assert header == "📊 **NoxVain · Champion pool**\n-# Solo/Duo · all roles · last 12 months · 18 games on 4 champions"
    assert rows.startswith("<:Yorick:1> **Yorick** · Top · 6 games") and "\n\n**Zyra** · Support" in rows
    assert footer == (
        "-# Most played first · 3+ games · LP recorded since 26 Oct 2026 · GD = gold vs lane opponent at game end"
    )
    # LP history older than the window: no date.
    pool = pool_for(sample_rows(), since=NOW - timedelta(days=30), lp_since=datetime(2026, 10, 26, tzinfo=timezone.utc))
    assert "LP recorded" not in format_champion_pool_sections(pool)[2]


def _big_pool(champions, name="Nunu"):
    rows = []
    names = {}
    for index in range(champions):
        champion_id = 1000 + index
        names[champion_id] = name
        rows += games(999 if index == 0 else 30 + champions - index, 15, champion=champion_id, role="UTILITY",
                      kills=10, deaths=11, assists=14, damage=40_000, gold=-12_300, kp=1.0)
    return build_champion_pool(riot_id="Abcdefghijklmnop#EUW", rows=rows, champion_names=names, queue="solo",
                               months=12, role=None), {1000 + index: f"<:{name}:1234567890123456789>" for index in range(champions)}


def test_card_shows_at_most_twenty_rows_and_says_how_many_more():
    pool, icons = _big_pool(24)
    sections = format_champion_pool_sections(pool, icons)
    assert shown_rows(sections) == MAX_POOL_ROWS == 20
    assert sections[2].startswith("-# Top 20 by games · 3+ games · +4 more")
    assert sum(map(len, sections)) <= CARD_TEXT_LIMIT


def test_rows_are_dropped_from_the_bottom_before_the_card_passes_discords_limit():
    pool, icons = _big_pool(24, name="A" * 60)
    sections = format_champion_pool_sections(pool, icons)
    assert sum(map(len, sections)) <= CARD_TEXT_LIMIT
    shown = shown_rows(sections)
    assert shown < MAX_POOL_ROWS and f"+{24 - shown} more" in sections[2]


def test_no_pool_text():
    assert no_pool_text(pool_for([])) == "NoxVain has no Solo/Duo games in the last 12 months."
    assert no_pool_text(pool_for(games(2, 1), role="TOP", months=3)) == (
        "NoxVain has 2 Solo/Duo games as top in the last 3 months, but no champion with 3 or more. "
        "Try more months, like `!championpool Name 12`."
    )


# --- The command -----------------------------------------------------------------------


class FakeIcons:
    def __init__(self, fail=False):
        self.fail = fail
        self.calls = []

    async def get(self, champion_id, *, cached_only=False):
        self.calls.append(champion_id)
        if self.fail:
            raise RuntimeError("emoji list failed")
        return f"<:{NAMES[champion_id]}:1>" if champion_id != LUX else None


def run_command(content, *, rows=None, fail=False, channel=None, icons=None, lp_fail=False, with_loader=True):
    import src.commands.champion_pool_handlers as handlers

    channel = channel or FakeChannel()
    calls, logs = [], []
    real_now, handlers._now = handlers._now, lambda: NOW

    def load_rows(puuid, since, *, until):
        calls.append((puuid, since, until))
        if fail:
            raise RuntimeError("connection to server at 10.0.0.1 failed")
        return sample_rows() if rows is None else rows

    def load_lp(riot_id, since, until):
        if lp_fail:
            raise RuntimeError("lp read failed")
        return [], None

    try:
        asyncio.run(handle_incoming_message(
            message=FakeMessage(content, channel),
            channel_id=777,
            friends=[],
            riot_client=None,
            poro_service=None,
            report_timezone_name="UTC",
            report_day_start_hour=6,
            start_monotonic=0.0,
            daily_request_lock=asyncio.Lock(),
            request_id_context=contextvars.ContextVar("request_id", default=None),
            create_request_id=lambda _prefix: "cmd-1",
            get_or_create_report_message=None,
            remember_report_message=None,
            normalize_riot_id=lambda riot_id: riot_id,
            db_upsert_player=None,
            log=logs.append,
            events_channel_id=999,
            db_load_tracked_puuids=lambda: TRACKED,
            db_load_matchup_rows=load_rows if with_loader else None,
            db_load_champion_names=lambda: NAMES,
            db_load_player_lp_changes=load_lp,
            champion_icons=icons,
        ))
    finally:
        handlers._now = real_now
    return channel, calls, logs


def test_command_sends_the_card_with_portraits_for_the_last_twelve_months():
    icons = FakeIcons()
    channel, calls, logs = run_command("!championpool NoxVain", icons=icons)
    assert len(channel.sent) == 1 and channel.sent[0].startswith("📊 **NoxVain · Champion pool**")
    assert "<:Yorick:1> **Yorick** · Top" in channel.sent[0] and "\n\n**Lux** · Support" in channel.sent[0]
    (puuid, since, until), = calls
    assert puuid == "nox" and until == NOW and since == datetime(2025, 12, 10, 12, 0, tzinfo=timezone.utc)
    assert icons.calls == [YORICK, ZYRA, LUX]
    assert logs[-1] == (
        "[championpool] Sent pool for NoxVain#EUW: games=18 queue=solo months=12 role=all champions=4 "
        "listed=3 shown=3 portraits=2/3 lp_games=0."
    )


def test_command_options_and_replies():
    assert run_command("!championpool")[0].sent == [USAGE]
    assert run_command("!championpool Nobody")[0].sent == ["`Nobody` isn't a tracked player."]
    assert run_command("!championpool NoxVain 0")[0].sent == [MONTHS_ERROR]
    _channel, calls, _logs = run_command("!championpool NoxVain flex 3")
    assert calls[0][1] == datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    channel, _calls, logs = run_command("!championpool NoxVain jungle")
    assert channel.sent == ["NoxVain has no Solo/Duo games as jungle in the last 12 months."]
    assert logs[-1] == "[championpool] No champion with enough games for NoxVain#EUW: games=0 queue=solo months=12 role=jungle."


def test_command_still_sends_the_card_when_portraits_or_lp_fail():
    channel, _calls, logs = run_command("!championpool NoxVain", icons=FakeIcons(fail=True), lp_fail=True)
    assert channel.sent[0].startswith("📊 **NoxVain · Champion pool**") and "\n**Yorick** · Top" in channel.sent[0]
    assert "[championpool] Portrait lookup failed; using names: RuntimeError: emoji list failed" in logs
    assert "[championpool] Could not read LP history; sending without LP: RuntimeError: lp read failed" in logs


def test_command_hides_database_errors_and_falls_back_to_text_for_a_rejected_card():
    channel, _calls, logs = run_command("!championpool NoxVain", fail=True)
    assert len(channel.sent) == 1 and "10.0.0.1" not in channel.sent[0]
    assert logs[-1].startswith("[championpool] Lookup failed for 'NoxVain': RuntimeError")

    channel, _calls, logs = run_command("!championpool NoxVain", channel=FakeChannel(reject_views=True))
    assert channel.sent[0].startswith("📊 **NoxVain · Champion pool**")
    assert any("sending it as plain text" in line for line in logs)


def test_command_without_the_loader_says_the_database_is_needed():
    assert run_command("!championpool NoxVain", with_loader=False)[0].sent == [
        "Champion pools need the database, which isn't configured."
    ]
