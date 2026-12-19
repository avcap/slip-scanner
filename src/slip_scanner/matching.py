"""Recognising the same game, player and stat across sources that spell them differently.

Nothing here guesses. Names that do not come out equal are reported, not paired.
"""

import unicodedata
from datetime import date, datetime
from typing import NamedTuple
from zoneinfo import ZoneInfo

NAME_ENDINGS = {"jr", "sr", "ii", "iii", "iv", "v"}
# Letters that Unicode does not split into a plain letter and an accent.
PLAIN_LETTERS = str.maketrans({"đ": "d", "ł": "l", "ø": "o", "ı": "i", "æ": "ae", "ß": "ss"})

# What each source calls the stats that are compared, and the odds providers' market name for each. Kept apart
# by sport: "assists" are tackles in the NFL.
STATS = {
    "basketball_nba": {
        "player_points": "player_points",
        "points": "player_points",
        "Points": "player_points",
        "player_rebounds": "player_rebounds",
        "rebounds": "player_rebounds",
        "Rebounds": "player_rebounds",
        "player_assists": "player_assists",
        "assists": "player_assists",
        "Assists": "player_assists",
        "player_points_rebounds_assists": "player_points_rebounds_assists",
        "pts_rebs_asts": "player_points_rebounds_assists",
        "pts_reb_ast": "player_points_rebounds_assists",
        "Pts+Rebs+Asts": "player_points_rebounds_assists",
        # Underdog's names for the stats below. Sleeper's and PrizePicks' are not mapped yet.
        # Founder, 2026-12-18.
        "player_threes": "player_threes",
        "three_points_made": "player_threes",
        "player_steals": "player_steals",
        "steals": "player_steals",
        "player_blocks": "player_blocks",
        "blocks": "player_blocks",
        "player_points_rebounds": "player_points_rebounds",
        "pts_rebs": "player_points_rebounds",
        "player_points_assists": "player_points_assists",
        "pts_asts": "player_points_assists",
        "player_rebounds_assists": "player_rebounds_assists",
        "rebs_asts": "player_rebounds_assists",
    },
    "americanfootball_nfl": {
        "player_pass_yds": "player_pass_yds",
        "passing_yds": "player_pass_yds",
        "passing_yards": "player_pass_yds",
        "Pass Yards": "player_pass_yds",
        "player_pass_completions": "player_pass_completions",
        "passing_comps": "player_pass_completions",
        "pass_completions": "player_pass_completions",
        "Pass Completions": "player_pass_completions",
        "player_pass_attempts": "player_pass_attempts",
        "passing_att": "player_pass_attempts",
        "passing_attempts": "player_pass_attempts",
        "Pass Attempts": "player_pass_attempts",
        "player_pass_tds": "player_pass_tds",
        "passing_tds": "player_pass_tds",
        "passing_touchdowns": "player_pass_tds",
        "Pass TDs": "player_pass_tds",
        "player_pass_interceptions": "player_pass_interceptions",
        "passing_ints": "player_pass_interceptions",
        "interceptions": "player_pass_interceptions",
        "INT": "player_pass_interceptions",
        "player_rush_yds": "player_rush_yds",
        "rushing_yds": "player_rush_yds",
        "rushing_yards": "player_rush_yds",
        "Rush Yards": "player_rush_yds",
        "player_rush_attempts": "player_rush_attempts",
        "rushing_att": "player_rush_attempts",
        "rushing_attempts": "player_rush_attempts",
        "Rush Attempts": "player_rush_attempts",
        "player_receptions": "player_receptions",
        "receiving_rec": "player_receptions",
        "receptions": "player_receptions",
        "Receptions": "player_receptions",
        "player_reception_yds": "player_reception_yds",
        "receiving_yds": "player_reception_yds",
        "receiving_yards": "player_reception_yds",
        "Receiving Yards": "player_reception_yds",
        "player_field_goals": "player_field_goals",
        "field_goals_made": "player_field_goals",
        "field_goal_made": "player_field_goals",
        "FG Made": "player_field_goals",
    },
}
# The sport of each market. Books are stored under these names, so a saved bet's sport is known from its stat.
SPORT_OF_MARKET = {market: sport for sport, names in STATS.items() for market in names.values()}


class GameKey(NamedTuple):
    """Two teams on one local date. Sources disagree on the tip-off by minutes, and can swap home and away."""

    teams: frozenset[str]
    day: date


def game_key(home_team: str, away_team: str, starts_at: datetime, timezone: ZoneInfo) -> GameKey:
    return GameKey(
        frozenset((team_key(home_team), team_key(away_team))), starts_at.astimezone(timezone).date()
    )


def team_key(name: str) -> str:
    """The last word, which no two NBA or NFL teams share. So "LA Clippers" is "Los Angeles Clippers"."""
    return _plain(name).split()[-1]


def player_key(name: str) -> str:
    """The name without accents, punctuation, capitals, spaces or an ending such as Jr. or III."""
    words = _plain(name).split()
    while len(words) > 2 and words[-1] in NAME_ENDINGS:
        words.pop()
    return "".join(words)


def surname_key(name: str) -> str:
    """The last word of the name, for pointing out names that could be the same player."""
    words = _plain(name).split()
    while len(words) > 2 and words[-1] in NAME_ENDINGS:
        words.pop()
    return words[-1]


def _plain(name: str) -> str:
    letters = unicodedata.normalize("NFKD", name.casefold().translate(PLAIN_LETTERS))
    return "".join(letter for letter in letters if letter.isalnum() or letter.isspace())
