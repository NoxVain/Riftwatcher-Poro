import pytest

from src.teammate_alert import TeammateAlert, find_teammate_alerts, format_teammate_alert

ROLES = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")
TRACKED = {"me", "duo"}


def player(puuid, team, role, *, champion="Ahri", kills=5, deaths=3, assists=5, gold=11000):
    return {
        "puuid": puuid, "teamId": team, "teamPosition": role, "championName": champion,
        "kills": kills, "deaths": deaths, "assists": assists, "goldEarned": gold, "win": team == 200,
    }


def match(*overrides, queue_id=420, seconds=31 * 60):
    """Ten players, tracked `me` in mid on team 100; overrides replace players by (team, role)."""
    players = {(team, role): player(f"{team}-{role}", team, role) for team in (100, 200) for role in ROLES}
    players[100, "MIDDLE"] = player("me", 100, "MIDDLE")
    for override in overrides:
        players[override["teamId"], override["teamPosition"]] = override
    return {"info": {"queueId": queue_id, "gameDuration": seconds, "participants": list(players.values())}}


def feeder(puuid="100-BOTTOM", team=100, role="BOTTOM", **kwargs):
    stats = dict(champion="Jhin", kills=2, deaths=14, assists=2, gold=6000)
    stats.update(kwargs)
    return player(puuid, team, role, **stats)


def enemy(role="BOTTOM", gold=16017, team=200):
    return player(f"{team}-{role}", team, role, gold=gold)


def test_flags_the_teammate_far_behind_their_lane():
    alerts = find_teammate_alerts(match(feeder(), enemy()), TRACKED)

    assert alerts == [TeammateAlert("BOTTOM", "Jhin", 2, 14, 2, 10017)]


def test_formats_the_line():
    line = format_teammate_alert(TeammateAlert("BOTTOM", "Belveth", 2, 14, 2, 10017))

    assert line == "-# ⚠️ Inter alert · Bot Bel'Veth · 2/14/2 · −10,017g vs lane"


def test_one_alert_per_team_names_the_worst_lane():
    worse = feeder("100-TOP", role="TOP", champion="Teemo", gold=5000)
    alerts = find_teammate_alerts(match(feeder(), enemy(), worse, enemy("TOP", gold=17000)), TRACKED)

    assert [alert.champion for alert in alerts] == ["Teemo"]


def test_never_names_a_tracked_player():
    assert find_teammate_alerts(match(feeder("duo"), enemy()), TRACKED) == []


def test_ignores_the_enemy_team():
    assert find_teammate_alerts(match(feeder(team=200), enemy(team=100)), TRACKED) == []


def test_each_team_with_a_tracked_player_can_get_one():
    rival = player("duo", 200, "TOP")
    enemy_feeder = feeder("200-JUNGLE", team=200, role="JUNGLE", champion="Belveth")
    alerts = find_teammate_alerts(
        match(feeder(), enemy(), rival, enemy_feeder, enemy("JUNGLE", gold=15000, team=100)), TRACKED
    )

    assert [alert.champion for alert in alerts] == ["Jhin", "Belveth"]


def test_support_needs_less_gold_behind():
    support = feeder("100-UTILITY", role="UTILITY", champion="Pyke", gold=6000)
    assert find_teammate_alerts(match(support, enemy("UTILITY", gold=9500)), TRACKED)
    assert not find_teammate_alerts(match(feeder(gold=6000), enemy(gold=9500)), TRACKED)


def test_support_only_needs_the_flat_gold_gap():
    # 1/10/4 Zyra 3,638 behind an 11,318-gold support: only 32%, which still counts for a support.
    zyra = feeder("100-UTILITY", role="UTILITY", champion="Zyra", kills=1, deaths=10, assists=4, gold=7680)
    alerts = find_teammate_alerts(match(zyra, enemy("UTILITY", gold=11318), seconds=28 * 60 + 51), TRACKED)
    assert alerts == [TeammateAlert("UTILITY", "Zyra", 1, 10, 4, 3638)]
    under = dict(zyra, goldEarned=8900)  # 2,418 behind
    assert find_teammate_alerts(match(under, enemy("UTILITY", gold=11318), seconds=28 * 60 + 51), TRACKED) == []


@pytest.mark.parametrize(
    "gold, opponent_gold, triggers",
    # 2,500 behind is enough for a support at any share: 25%, 21% and 17% of the opponent's gold.
    [(7500, 10000, True), (7501, 10000, False), (9500, 12000, True), (12500, 15000, True),
     (12501, 15000, False)],
)
def test_support_gold_boundaries(gold, opponent_gold, triggers):
    support = feeder(role="UTILITY", gold=gold)
    alerts = find_teammate_alerts(match(support, enemy("UTILITY", gold=opponent_gold)), TRACKED)
    assert bool(alerts) is triggers


@pytest.mark.parametrize("seconds", [15 * 60, 19 * 60 + 59, 20 * 60])
def test_accepts_games_from_fifteen_minutes(seconds):
    assert find_teammate_alerts(match(feeder(deaths=7), enemy(), seconds=seconds), TRACKED)


@pytest.mark.parametrize(
    "kills, deaths, assists, triggers",
    [(1, 7, 3, True), (1, 7, 4, False), (1, 6, 2, False), (2, 10, 4, True), (2, 10, 5, False)],
)
def test_death_and_kda_boundaries(kills, deaths, assists, triggers):
    teammate = feeder(kills=kills, deaths=deaths, assists=assists)
    assert bool(find_teammate_alerts(match(teammate, enemy(), seconds=15 * 60), TRACKED)) is triggers


@pytest.mark.parametrize("gold, opponent_gold, triggers", [(7000, 11000, True), (7001, 11000, False),
                                                       (14000, 20000, True), (14001, 20000, False)])
def test_non_support_gold_boundaries(gold, opponent_gold, triggers):
    assert bool(find_teammate_alerts(match(feeder(gold=gold), enemy(gold=opponent_gold)), TRACKED)) is triggers


@pytest.mark.parametrize(
    "change",
    [
        {"deaths": 6},  # fewer than 7 deaths
        {"kills": 5, "assists": 4},  # KDA above 0.6
        {"gold": 13000},  # 3,017 behind, under 4,000
    ],
)
def test_each_rule_must_hold(change):
    assert find_teammate_alerts(match(feeder(**change), enemy()), TRACKED) == []


def test_gold_behind_must_also_be_a_large_share():
    # 4,500 behind is enough gold, but only 22% of a 20,000-gold opponent.
    assert find_teammate_alerts(match(feeder(gold=15500), enemy(gold=20000)), TRACKED) == []


def test_deaths_must_keep_pace_with_game_length():
    # 14 deaths in 50 minutes is 2.8 per 10 minutes.
    assert find_teammate_alerts(match(feeder(), enemy(), seconds=50 * 60), TRACKED) == []


@pytest.mark.parametrize("queue_id, seconds", [(450, 31 * 60), (400, 31 * 60), (420, 15 * 60 - 1), (420, 200)])
def test_only_ranked_games_of_fifteen_minutes_or_more(queue_id, seconds):
    assert find_teammate_alerts(match(feeder(), enemy(), queue_id=queue_id, seconds=seconds), TRACKED) == []


def test_lanes_without_one_player_per_team_are_skipped():
    game = match(feeder(), enemy())
    game["info"]["participants"].append(player("extra", 200, "BOTTOM"))
    assert find_teammate_alerts(game, TRACKED) == []


def test_bad_or_missing_numbers_are_skipped():
    assert find_teammate_alerts(match(feeder(deaths=None), enemy()), TRACKED) == []
    assert find_teammate_alerts(match(feeder(), enemy(gold=0)), TRACKED) == []
    assert find_teammate_alerts(match(feeder(champion=""), enemy()), TRACKED) == []
