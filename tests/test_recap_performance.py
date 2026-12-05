"""Conservative tags from match snapshots, never inferred missing values or timelines."""

import copy

import pytest

from src.recap_performance import build_performance_tags, format_performance_tags

ROLES = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")
CHAMPIONS = ("Renekton", "Kayn", "Malzahar", "Jinx", "Leona")
WATCHED = "100-MIDDLE"


def match():
    return {"info": {"queueId": 420, "gameDuration": 1800, "participants": [
        {"puuid": f"{team}-{role}", "teamId": team, "teamPosition": role, "championName": champion,
         "goldEarned": 12000, "kills": 5, "deaths": 3, "assists": 7, "win": team == 200}
        for team in (100, 200) for role, champion in zip(ROLES, CHAMPIONS)
    ]}}


def player(payload, role="TOP", team=100):
    return next(p for p in payload["info"]["participants"] if p["teamPosition"] == role and p["teamId"] == team)


def make_bad(payload, role="TOP", team=100, *, own_gold=9800, enemy_gold=14000):
    actor = player(payload, role, team)
    actor.update(kills=1, deaths=11, assists=2, goldEarned=own_gold)
    player(payload, role, 300 - team)["goldEarned"] = enemy_gold
    return actor


def test_one_extremely_bad_random_adds_role_champion_and_final_gold_deficit():
    payload = match()
    make_bad(payload)
    tags = build_performance_tags(payload, {WATCHED})[WATCHED]
    assert not tags.stinker_alert and tags.teammate.gold_deficit == 4200
    text = format_performance_tags(tags)
    assert text == "-# ⚠️ **Mega lane gap alert** · Top Renekton · **−4,200g at end**"
    assert "peak" not in text and "100-TOP" not in text


def test_largest_qualifying_deficit_wins_not_the_first_random_player():
    payload = match()
    make_bad(payload)
    make_bad(payload, "JUNGLE", own_gold=9000, enemy_gold=15000)
    gap = build_performance_tags(payload, {WATCHED})[WATCHED].teammate
    assert gap.role == "JUNGLE" and gap.gold_deficit == 6000


def test_watched_teammate_is_never_treated_as_a_random():
    payload = match()
    make_bad(payload)
    tags = build_performance_tags(payload, {WATCHED, "100-TOP"})
    assert WATCHED not in tags
    assert tags["100-TOP"].stinker_alert and tags["100-TOP"].teammate is None


def test_a_bad_enemy_is_not_a_teammate_alert_for_the_other_team():
    payload = match()
    make_bad(payload)
    tags = build_performance_tags(payload, {WATCHED, "200-MIDDLE"})
    assert WATCHED in tags and "200-MIDDLE" not in tags


def test_stinker_alert_and_teammate_alert_can_share_one_compact_line():
    payload = match()
    make_bad(payload)
    make_bad(payload, "MIDDLE", own_gold=7000, enemy_gold=12000)
    tags = build_performance_tags(payload, {WATCHED})[WATCHED]
    text = format_performance_tags(tags)
    assert tags.stinker_alert and "Mega lane gap alert" in text
    assert "Stinker alert" in text and "\n" not in text


@pytest.mark.parametrize("queue", [420, 440])
@pytest.mark.parametrize("won", [True, False])
def test_ranked_scope_includes_bad_performances_even_when_the_team_wins(queue, won):
    payload = match()
    payload["info"]["queueId"] = queue
    actor = make_bad(payload, "MIDDLE")
    actor["win"] = won
    assert build_performance_tags(payload, {WATCHED})[WATCHED].stinker_alert


@pytest.mark.parametrize("queue", [400, 430, 450, 1700, 1750, 710, None])
def test_other_queues_are_never_tagged(queue):
    payload = match()
    make_bad(payload, "MIDDLE")
    payload["info"]["queueId"] = queue
    assert build_performance_tags(payload, {WATCHED}) == {}


@pytest.mark.parametrize("change", [{"kills": 7, "assists": 8}, {"deaths": 7},
                                  {"goldEarned": 11500}, {"deaths": 10, "assists": 7}])
def test_several_severe_signs_are_required_not_just_deaths_or_gold(change):
    payload = match()
    actor = make_bad(payload, "MIDDLE")
    actor.update(change)
    assert build_performance_tags(payload, {WATCHED}) == {}


def test_death_rate_protects_long_games_and_short_games_are_skipped():
    payload = match()
    make_bad(payload, "MIDDLE")
    payload["info"]["gameDuration"] = 60 * 60
    assert build_performance_tags(payload, {WATCHED}) == {}
    payload["info"]["gameDuration"] = 899
    assert build_performance_tags(payload, {WATCHED}) == {}
    payload["info"]["gameDuration"] = 900
    assert build_performance_tags(payload, {WATCHED})[WATCHED].stinker_alert
    player(payload, "MIDDLE")["gameEndedInEarlySurrender"] = True
    assert build_performance_tags(payload, {WATCHED}) == {}


def test_both_absolute_and_relative_gold_deficits_are_required_at_boundaries():
    payload = match()
    actor = make_bad(payload, "MIDDLE", own_gold=7000, enemy_gold=10000)
    actor.update(kills=0, assists=9, deaths=12)  # Exactly the maximum KDA.
    assert build_performance_tags(payload, {WATCHED})[WATCHED].stinker_alert
    actor["goldEarned"] = 7001
    assert build_performance_tags(payload, {WATCHED}) == {}
    player(payload, "MIDDLE", 200)["goldEarned"] = 10001  # 3,000g, but below 30%.
    assert build_performance_tags(payload, {WATCHED}) == {}


def test_supports_have_a_lower_absolute_gold_threshold_and_need_no_cs_check():
    payload = match()
    make_bad(payload, "UTILITY", own_gold=4000, enemy_gold=6000)
    tags = build_performance_tags(payload, {"100-UTILITY"})
    assert tags["100-UTILITY"].stinker_alert
    assert "Mega lane gap alert" not in format_performance_tags(tags["100-UTILITY"])


@pytest.mark.parametrize("key", ["kills", "deaths", "assists", "goldEarned"])
def test_missing_stats_are_not_zeroes(key):
    payload = match()
    actor = make_bad(payload, "MIDDLE")
    del actor[key]
    assert build_performance_tags(payload, {WATCHED}) == {}


@pytest.mark.parametrize("value", [None, -1, float("nan"), float("inf"), True, "9800"])
def test_invalid_stat_values_do_not_create_an_alert(value):
    payload = match()
    make_bad(payload, "MIDDLE")["goldEarned"] = value
    assert build_performance_tags(payload, {WATCHED}) == {}


def test_missing_or_ambiguous_opponent_roles_are_skipped():
    payload = match()
    make_bad(payload)
    enemy = player(payload, "TOP", 200)
    payload["info"]["participants"].remove(enemy)
    assert build_performance_tags(payload, {WATCHED}) == {}
    payload["info"]["participants"].extend([enemy, copy.deepcopy(enemy)])
    assert build_performance_tags(payload, {WATCHED}) == {}


def test_incomplete_watchlist_suppresses_teammate_tags_but_retains_own_alert():
    payload = match()
    make_bad(payload)
    make_bad(payload, "MIDDLE")
    tags = build_performance_tags(payload, {WATCHED}, complete_watchlist=False)
    assert tags[WATCHED].stinker_alert and tags[WATCHED].teammate is None


def test_champion_markdown_is_escaped_and_random_player_names_are_not_shown():
    payload = match()
    actor = make_bad(payload)
    actor.update(championName="A_test", riotIdGameName="PrivateName", riotIdTagline="TAG")
    text = format_performance_tags(build_performance_tags(payload, {WATCHED})[WATCHED])
    assert "A\\_test" in text and "PrivateName" not in text and "TAG" not in text
