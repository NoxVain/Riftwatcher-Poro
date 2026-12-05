"""Rare recap labels from existing match payloads; no network or database access.

These are end-of-game performance heuristics, not evidence of intentional feeding
or the moment a lane was lost. Unknown or ambiguous matchups produce no label.
"""

import math
from collections import defaultdict
from dataclasses import dataclass

import discord

from src.discord_text import format_recap_role
from src.report_logic import get_match_duration_seconds, is_remake_match

RANKED_QUEUES = (420, 440)
ROLES = frozenset({"TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"})
MIN_GAME_SECONDS = 15 * 60
MIN_DEATHS = 8
MIN_DEATHS_PER_TEN = 3
MAX_KDA = 0.75
MIN_GOLD_DEFICIT = 3000
MIN_SUPPORT_GOLD_DEFICIT = 2000
MIN_GOLD_DEFICIT_PERCENT = 30


@dataclass(frozen=True)
class LaneGap:
    role: str
    champion: str
    gold_deficit: int


@dataclass(frozen=True)
class PerformanceTags:
    stinker_alert: bool
    teammate: LaneGap | None


def _number(participant: dict, key: str) -> int | float | None:
    value = participant.get(key)
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        return None
    return value


def _severe_deficit(player: dict, opponent: dict, seconds: int) -> int | None:
    values = [_number(player, key) for key in ("kills", "deaths", "assists", "goldEarned")]
    enemy_gold = _number(opponent, "goldEarned")
    if any(value is None for value in values) or enemy_gold is None or enemy_gold <= 0:
        return None
    kills, deaths, assists, gold = values
    if deaths < MIN_DEATHS or deaths * 600 < seconds * MIN_DEATHS_PER_TEN:
        return None
    if (kills + assists) / deaths > MAX_KDA:
        return None
    deficit = enemy_gold - gold
    minimum = (
        MIN_SUPPORT_GOLD_DEFICIT
        if player.get("teamPosition") == "UTILITY" else MIN_GOLD_DEFICIT
    )
    if deficit < minimum or 100 * deficit < MIN_GOLD_DEFICIT_PERCENT * enemy_gold:
        return None
    return int(deficit)


def build_performance_tags(
    match_info: dict, watched_puuids: set[str], *, complete_watchlist: bool = True,
) -> dict[str, PerformanceTags]:
    """One per-player result; teammate labels exclude watched players and their roles.

    If any watched identity was unresolved this cycle, suppress teammate labels:
    an unresolved watched player must never accidentally be blamed as a random.
    """
    watched_puuids = {puuid for puuid in watched_puuids if isinstance(puuid, str) and puuid}
    info = match_info.get("info", {})
    if info.get("queueId") not in RANKED_QUEUES:
        return {}
    seconds = get_match_duration_seconds(match_info)
    if seconds < MIN_GAME_SECONDS or is_remake_match(match_info):
        return {}
    participants = info.get("participants") or []
    by_team_role = defaultdict(list)
    for player in participants:
        role, team = player.get("teamPosition"), player.get("teamId")
        if role in ROLES and team in (100, 200):
            by_team_role[team, role].append(player)

    def deficit_for(player: dict) -> int | None:
        role, team = player.get("teamPosition"), player.get("teamId")
        if role not in ROLES or team not in (100, 200):
            return None
        own = by_team_role[team, role]
        enemy = by_team_role[300 - team, role]
        if len(own) != 1 or len(enemy) != 1:
            return None
        return _severe_deficit(player, enemy[0], seconds)

    watched = [player for player in participants if player.get("puuid") in watched_puuids]
    watched_roles = {(player.get("teamId"), player.get("teamPosition")) for player in watched}
    gaps_by_team = defaultdict(list)
    if complete_watchlist:
        for player in participants:
            puuid, team, role = player.get("puuid"), player.get("teamId"), player.get("teamPosition")
            if not puuid or puuid in watched_puuids or (team, role) in watched_roles:
                continue
            champion = player.get("championName")
            if not isinstance(champion, str) or not champion.strip():
                continue
            deficit = deficit_for(player)
            if deficit is not None:
                gaps_by_team[team].append(LaneGap(role, champion, deficit))
    tags = {}
    for player in watched:
        if type(player.get("win")) is not bool:
            continue
        candidates = gaps_by_team[player.get("teamId")]
        teammate = (
            min(candidates, key=lambda gap: (-gap.gold_deficit, gap.role, gap.champion))
            if candidates else None
        )
        stinker = deficit_for(player) is not None
        if stinker or teammate:
            tags[player["puuid"]] = PerformanceTags(stinker, teammate)
    return tags


def format_performance_tags(tags: PerformanceTags) -> str:
    labels = []
    if tags.stinker_alert:
        labels.append("🚨 **Stinker alert**")
    if tags.teammate:
        gap = tags.teammate
        role = format_recap_role({"teamPosition": gap.role})
        champion = discord.utils.escape_markdown(gap.champion)
        labels.append(
            f"⚠️ **Mega lane gap alert** · {role} {champion} · "
            f"**−{gap.gold_deficit:,}g at end**"
        )
    return "-# " + " | ".join(labels) if labels else ""
