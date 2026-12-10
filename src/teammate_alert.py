"""Inter alert: a rare recap line for an untracked teammate who had a very bad ranked game.

Pure logic on the match payload the recap worker already fetched (no extra Riot requests).
Thresholds loosened on 2026-12-10 (games of 15+ minutes, 7+ deaths, KDA 0.6, 30% behind);
a 90-day replay of tracked ranked games flagged 35 of 654 (5.4%), up from 9. Supports
only need MIN_SUPPORT_GOLD_BEHIND, without the share rule (2026-12-07). These are
end-of-game numbers, not proof of why a lane went wrong.
"""

from collections import defaultdict
from dataclasses import dataclass

import discord

from src.discord_text import format_recap_role
from src.matchup import champion_display_name
from src.report_logic import get_match_duration_seconds, is_remake_match

RANKED_QUEUE_IDS = (420, 440)
LANE_ROLES = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")
MIN_GAME_SECONDS = 15 * 60
MIN_DEATHS = 7
MIN_DEATHS_PER_TEN_MINUTES = 3
MAX_KDA = 0.6
MIN_GOLD_BEHIND = 4000
MIN_SUPPORT_GOLD_BEHIND = 2500
MIN_GOLD_BEHIND_SHARE = 0.30


@dataclass(frozen=True)
class TeammateAlert:
    role: str
    champion: str
    kills: int
    deaths: int
    assists: int
    gold_behind: int


def _count(participant, key):
    value = participant.get(key)
    return value if type(value) is int and value >= 0 else None


def _gold_behind(player, opponent, seconds):
    """Gold behind the lane opponent when every rule holds, else None."""
    kills, deaths, assists, gold = (_count(player, key) for key in ("kills", "deaths", "assists", "goldEarned"))
    enemy_gold = _count(opponent, "goldEarned")
    if None in (kills, deaths, assists, gold) or not enemy_gold:
        return None
    if deaths < MIN_DEATHS or deaths * 600 < seconds * MIN_DEATHS_PER_TEN_MINUTES:
        return None
    if (kills + assists) / deaths > MAX_KDA:
        return None
    behind = enemy_gold - gold
    if player.get("teamPosition") == "UTILITY":
        # Supports earn little gold, so the share would almost always ask for more than
        # MIN_SUPPORT_GOLD_BEHIND; the death and KDA rules already keep support alerts rare.
        return behind if behind >= MIN_SUPPORT_GOLD_BEHIND else None
    if behind < MIN_GOLD_BEHIND or behind < MIN_GOLD_BEHIND_SHARE * enemy_gold:
        return None
    return behind


def find_teammate_alerts(match_info, tracked_puuids):
    """At most one alert per team with a tracked player: the teammate furthest behind their lane.

    Tracked players are never named. Lanes Riot didn't assign to exactly one player per team
    are skipped.
    """
    info = match_info.get("info") or {}
    if info.get("queueId") not in RANKED_QUEUE_IDS or is_remake_match(match_info):
        return []
    seconds = get_match_duration_seconds(match_info)
    if seconds < MIN_GAME_SECONDS:
        return []
    participants = info.get("participants") or []
    by_lane = defaultdict(list)
    for participant in participants:
        if participant.get("teamPosition") in LANE_ROLES:
            by_lane[participant.get("teamId"), participant.get("teamPosition")].append(participant)
    tracked_teams = {participant.get("teamId") for participant in participants if participant.get("puuid") in tracked_puuids}

    alerts = []
    for team in sorted(tracked_teams & {100, 200}):
        worst = None
        for role in LANE_ROLES:
            own, enemy = by_lane[team, role], by_lane[300 - team, role]
            if len(own) != 1 or len(enemy) != 1:
                continue
            player = own[0]
            champion = player.get("championName")
            if player.get("puuid") in tracked_puuids or not isinstance(champion, str) or not champion.strip():
                continue
            behind = _gold_behind(player, enemy[0], seconds)
            if behind is not None and (worst is None or behind > worst.gold_behind):
                worst = TeammateAlert(role, champion, player["kills"], player["deaths"], player["assists"], behind)
        if worst is not None:
            alerts.append(worst)
    return alerts


def format_teammate_alert(alert):
    """`-# ⚠️ Inter alert · Bot Jhin · 2/14/2 · −10,017g vs lane`"""
    role = format_recap_role({"teamPosition": alert.role})
    champion = discord.utils.escape_markdown(champion_display_name(alert.champion))
    kda = f"{alert.kills}/{alert.deaths}/{alert.assists}"
    return f"-# ⚠️ Inter alert · {role} {champion} · {kda} · −{alert.gold_behind:,}g vs lane"
