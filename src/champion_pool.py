"""`!championpool Name [role] [solo|flex] [months]`: one player's ranked champion pool as a card.

Pure logic over `player_match_stats` rows (the same rows `!matchup` reads), so it needs no Riot
requests. One row per champion with at least MIN_CHAMPION_GAMES games, most played first:
role, games, win rate, net LP, KDA, CS/min, gold vs lane opponent, damage per minute and kill
participation.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field

import discord

from src.analysis_metrics import ROLE_NAMES
from src.discord_text import player_name
from src.matchup import champion_display_name
from src.player_analysis import MAX_ANALYSIS_MONTHS, QUEUES, ROLE_ARGS
from src.recap_lp import pair_lp_with_games

CHAMPION_POOL_ACCENT = 0x378ADD
DEFAULT_POOL_QUEUE = "solo"
DEFAULT_POOL_MONTHS = 12
MIN_CHAMPION_GAMES = 3
MAX_POOL_ROWS = 20
# Discord's limit for all text in one Components V2 message. Rows are dropped from the bottom
# (and counted in "+N more") if a card would go over it; 20 rows fit even with long names.
CARD_TEXT_LIMIT = 4000
USAGE = (
    "Usage: `!championpool Name [role] [solo|flex] [months]`, like `!championpool NoxVain mid flex 6` "
    f"(last {DEFAULT_POOL_MONTHS} months of Solo/Duo in every role unless you say otherwise; 1-12 months; "
    "role is top, jungle, mid, adc or support)."
)
MONTHS_ERROR = "Choose a whole number of months from 1 to 12, like `!championpool Name 6`."


def parse_champion_pool_args(raw):
    """`"Not a snake mid flex 6"` -> ("Not a snake", "flex", 6, "MIDDLE").

    Role, queue and month count trail the name in any order; the name can contain spaces.
    Raises ValueError with a user-facing message.
    """
    words = raw.split()
    queue, months, role, seen = DEFAULT_POOL_QUEUE, DEFAULT_POOL_MONTHS, None, set()
    while len(words) > 1:
        token = words[-1].casefold()
        if token in QUEUES:
            kind = "queue"
        elif token in ROLE_ARGS:
            kind = "role"
        elif token.lstrip("+-").replace(".", "", 1).isdigit():
            kind = "months"
        else:
            break
        if kind in seen:
            raise ValueError("Use one role, one queue and one month count, like `!championpool Name mid flex 6`.")
        seen.add(kind)
        words.pop()
        if kind == "queue":
            queue = token
        elif kind == "role":
            role = ROLE_ARGS[token]
        elif not token.isdecimal() or not 1 <= int(token) <= MAX_ANALYSIS_MONTHS:
            raise ValueError(MONTHS_ERROR)
        else:
            months = int(token)
    if not words:
        raise ValueError(USAGE)
    return " ".join(words), queue, months, role


@dataclass
class ChampionLine:
    champion_id: int
    champion: str
    role: str | None
    games: int
    wins: int
    kills: float
    deaths: float
    assists: float
    cs_per_min: float | None
    gold_diff: float | None
    damage_per_min: float | None
    kill_participation: float | None
    lp_net: int = 0
    lp_games: int = 0

    @property
    def win_rate(self):
        return self.wins / self.games


@dataclass
class ChampionPool:
    riot_id: str
    queue: str
    months: int
    role: str | None
    games: int = 0
    champions: int = 0
    # Champions with MIN_CHAMPION_GAMES or more games, most played first.
    lines: list = field(default_factory=list)
    lp_since: object = None
    since: object = None


def _mean(values):
    values = [value for value in values if value is not None]
    return sum(values) / len(values) if values else None


def _per_minute(games, key):
    measured = [row for row in games if row.get(key) is not None and row.get("duration_seconds")]
    minutes = sum(row["duration_seconds"] for row in measured) / 60
    return sum(row[key] for row in measured) / minutes if minutes else None


def build_champion_pool(*, riot_id, rows, champion_names, queue, months, role, lp_changes=(), lp_since=None, since=None):
    """The pool from all of one player's ranked games in the window (`rows`, both queues).

    `lp_changes` are the player's one-game LP changes in the window; they're paired with all of
    `rows` (see `pair_lp_with_games`) so a change is never given to a game in the other queue.
    """
    queue_id = QUEUES[queue]["queue_id"]
    games = [
        row for row in rows
        if row.get("queue_id") == queue_id and row.get("champion_id") is not None
        and (role is None or row.get("team_position") == role)
    ]
    pool = ChampionPool(riot_id=riot_id, queue=queue, months=months, role=role, lp_since=lp_since, since=since)
    pool.games = len(games)
    by_champion = defaultdict(list)
    for row in games:
        by_champion[row["champion_id"]].append(row)
    pool.champions = len(by_champion)
    lp_by_match = pair_lp_with_games(lp_changes, rows) if lp_changes else {}
    for champion_id, champ_games in by_champion.items():
        if len(champ_games) < MIN_CHAMPION_GAMES:
            continue
        roles = Counter(row.get("team_position") for row in champ_games if row.get("team_position"))
        paired = [lp_by_match[row["match_id"]] for row in champ_games if row.get("match_id") in lp_by_match]
        count = len(champ_games)
        pool.lines.append(ChampionLine(
            champion_id=champion_id,
            champion=champion_display_name(champion_names.get(champion_id) or f"Champion {champion_id}"),
            role=role or (roles.most_common(1)[0][0] if roles else None),
            games=count,
            wins=sum(1 for row in champ_games if row.get("win")),
            kills=sum(row.get("kills") or 0 for row in champ_games) / count,
            deaths=sum(row.get("deaths") or 0 for row in champ_games) / count,
            assists=sum(row.get("assists") or 0 for row in champ_games) / count,
            cs_per_min=_per_minute(champ_games, "cs"),
            gold_diff=_mean(row.get("opponent_gold_diff") for row in champ_games),
            damage_per_min=_per_minute(champ_games, "damage_to_champions"),
            kill_participation=_mean(row.get("kill_participation") for row in champ_games),
            lp_net=sum(paired),
            lp_games=len(paired),
        ))
    # Most games first; ties go to more wins, then the name, so the order is stable.
    pool.lines.sort(key=lambda line: (-line.games, -line.wins, line.champion))
    return pool


def _scope(pool):
    role = ROLE_NAMES[pool.role].lower() if pool.role else "all roles"
    months = "last month" if pool.months == 1 else f"last {pool.months} months"
    games = f"{pool.games:,} game{'s' if pool.games != 1 else ''}"
    champions = f"{pool.champions} champion{'s' if pool.champions != 1 else ''}"
    return f"{QUEUES[pool.queue]['label']} · {role} · {months} · {games} on {champions}"


def _gold(value):
    sign = "−" if value < 0 else "+"
    return f"{sign}{abs(value) / 1000:.1f}k"


def _lp(value):
    return f"−{abs(value):,} LP" if value < 0 else f"+{value:,} LP"


def format_champion_row(line, icon=None):
    """Two lines: name, role, games, win rate and LP; then KDA, CS/min, GD, DPM and KP."""
    name = f"{icon} **{line.champion}**" if icon else f"**{line.champion}**"
    top = [name]
    if line.role:
        top.append(ROLE_NAMES.get(line.role, line.role.title()))
    top.append(f"{line.games} games")
    top.append(f"**{line.win_rate:.0%}** WR")
    top.append(f"**{_lp(line.lp_net)}**" if line.lp_games else "no LP yet")
    kda = (line.kills + line.assists) / max(1.0, line.deaths)
    bottom = [f"{line.kills:.1f} / {line.deaths:.1f} / {line.assists:.1f} ({kda:.1f})"]
    if line.cs_per_min is not None:
        bottom.append(f"{line.cs_per_min:.1f} CS/m")
    if line.gold_diff is not None:
        bottom.append(f"{_gold(line.gold_diff)} GD")
    if line.damage_per_min is not None:
        bottom.append(f"{line.damage_per_min:,.0f} DPM")
    if line.kill_participation is not None:
        bottom.append(f"{line.kill_participation:.0%} KP")
    return " · ".join(top) + "\n-# " + " · ".join(bottom)


def no_pool_text(pool):
    """The reply when no champion has MIN_CHAMPION_GAMES games in the window."""
    where = f" as {ROLE_NAMES[pool.role].lower()}" if pool.role else ""
    window = "the last month" if pool.months == 1 else f"the last {pool.months} months"
    queue = QUEUES[pool.queue]["label"]
    name = player_name(pool.riot_id)
    if not pool.games:
        return f"{name} has no {queue} games{where} in {window}."
    more = " Try more months, like `!championpool Name 12`." if pool.months < MAX_ANALYSIS_MONTHS else ""
    return (
        f"{name} has {pool.games} {queue} game{'s' if pool.games != 1 else ''}{where} in {window}, but no champion "
        f"with {MIN_CHAMPION_GAMES} or more.{more}"
    )


def _footer(pool, shown):
    parts = [f"Top {shown} by games" if len(pool.lines) > shown else "Most played first"]
    parts.append(f"{MIN_CHAMPION_GAMES}+ games")
    if len(pool.lines) > shown:
        parts.append(f"+{len(pool.lines) - shown} more")
    if pool.lp_since and (pool.since is None or pool.lp_since > pool.since):
        parts.append(f"LP recorded since {pool.lp_since.day} {pool.lp_since:%b %Y}")
    parts.append("GD = gold vs lane opponent at game end")
    return "-# " + " · ".join(parts)


def format_champion_pool_sections(pool, icons=None):
    """[header, rows, footer]; at most MAX_POOL_ROWS rows, fewer if the card would pass CARD_TEXT_LIMIT.

    `icons` is {champion_id: emoji markup}; champions without one show their name only.
    """
    icons = icons or {}
    header = f"📊 **{player_name(pool.riot_id)} · Champion pool**\n-# {_scope(pool)}"
    rows = [format_champion_row(line, icons.get(line.champion_id)) for line in pool.lines[:MAX_POOL_ROWS]]
    while True:
        sections = [header, "\n\n".join(rows), _footer(pool, len(rows))]
        if len(rows) <= 1 or sum(len(section) for section in sections) <= CARD_TEXT_LIMIT:
            return sections
        rows.pop()


def build_champion_pool_view(sections):
    """Components V2 card: header, rows and footer split by separators."""
    view = discord.ui.LayoutView(timeout=None)
    container = discord.ui.Container(accent_colour=CHAMPION_POOL_ACCENT)
    for index, section in enumerate(sections):
        if index:
            container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(discord.ui.TextDisplay(section))
    view.add_item(container)
    return view


def shown_rows(sections):
    """How many champion rows the sections carry."""
    return sections[1].count("\n-# ") if len(sections) > 1 and sections[1] else 0
